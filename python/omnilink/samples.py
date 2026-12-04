"""Per-arm sample history and the ESP32 history control protocol."""

import secrets
import struct
import threading
import time

from . import protocol as p


WINDOW = 2048
DEVICE_PAGE = 16
UINT32 = 0xFFFFFFFF


class SampleHistoryError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


def validate_cursor(side, generation, after, limit):
    if side not in p.SIDES or type(limit) is not int or not 1 <= limit <= 128:
        raise SampleHistoryError(422, "Expected left/right and a sample limit from 1 to 128")
    if (generation is None) != (after is None):
        raise SampleHistoryError(422, "Supply both generation and after, or neither")
    if generation is not None and (type(generation) is not int or not 0 < generation < 2**63 or
                                   type(after) is not int or not -1 <= after < 2**63):
        raise SampleHistoryError(422, "Invalid sample cursor")


def request(request_id, side, start, count, boot):
    frame = bytearray(64)
    struct.pack_into("<4sIBB2xIQ", frame, 0, b"HQ\x01\x40", request_id, p.SIDES.index(side), count, start, boot)
    struct.pack_into("<H", frame, 62, p.crc16(frame[:62]))
    return p.frame_wire(frame)


def decode_page(data, request_id, side, start, count, boot):
    if len(data) < 64 or data[:4] != b"HR\x01\x40" or not p._crc_ok(data[:64]):
        raise SampleHistoryError(502, "Invalid device history header")
    echoed, arm, status, returned, first, actual_boot, oldest, newest, capacity, stored = struct.unpack_from(
        "<IBBBxIQIIHH", data, 4)
    if ((echoed, arm, first) != (request_id, p.SIDES.index(side), start) or status > 4 or
            returned > count or len(data) != 64 * (1 + returned) or not actual_boot or
            not capacity or stored > capacity or (stored and ((newest - oldest) & UINT32) + 1 != stored)):
        raise SampleHistoryError(502, "Inconsistent device history reply")
    if actual_boot != boot or status == 3:
        raise SampleHistoryError(409, "Device restarted while reading samples")
    if status:
        ahead = (oldest - start) & UINT32
        if returned or (status == 1 and not (stored and 0 < ahead < 2**31)):
            raise SampleHistoryError(502, "Invalid device history bounds")
        if status != 1:
            raise SampleHistoryError(503, "Requested device history is not available yet")
        return oldest, []
    if (not stored or not returned or ((start - oldest) & UINT32) >= stored or
            returned > ((newest - start) & UINT32) + 1):
        raise SampleHistoryError(502, "Invalid device history range")
    frames = []
    for i in range(returned):
        frame = p.parse_angle(data[(1 + i) * 64:(2 + i) * 64])
        if frame is None or frame.side != side or frame.usb_sequence != ((start + i) & UINT32):
            raise SampleHistoryError(502, "Invalid angle frame in device history")
        frames.append(frame)
    return oldest, frames


def sample_dict(frame):
    def joint_mask(mask):
        return sum(1 << (p.AXES - 1 - slot) for slot in range(p.AXES) if mask & (1 << slot))

    return {"sequence": frame.usb_sequence, "device_time_us": frame.device_time_us,
            "snapshot_sequence": frame.snapshot_sequence, "snapshot_time_us": frame.snapshot_time_us,
            "raw16": frame.raw16[::-1], "angle_cdeg": frame.angle_cdeg[::-1],
            "zero_mask": joint_mask(frame.zero_active_mask), "valid_mask": joint_mask(frame.valid_mask),
            "nack_mask": joint_mask(frame.nack_mask), "bus_error_mask": joint_mask(frame.bus_error_mask),
            "storage_flags": frame.storage_flags}


class ArmWindow:
    def __init__(self):
        self.slots = [None] * WINDOW
        self.oldest = None
        self.newest = None
        self.device_floor = None

    def put(self, frame, *, allow_backfill=True):
        seq = frame.usb_sequence
        if self.newest is None:
            self.oldest = seq
        else:
            delta = (seq - self.newest) & UINT32
            seq = self.newest + (delta if delta < 2**31 else delta - 2**32)
        fresh = self.newest is None or seq > self.newest
        if not fresh and (not allow_backfill or self.get(seq) is not None):
            return False
        if fresh:
            self.newest = seq
            self.oldest = max(self.oldest, seq - WINDOW + 1)
        if seq >= self.oldest:
            self.slots[seq % WINDOW] = (seq, frame)
        return fresh

    def get(self, seq):
        slot = self.slots[seq % WINDOW]
        return slot[1] if slot and slot[0] == seq else None


class SampleHistory:
    def __init__(self):
        self.lock = threading.Lock()
        self.io_lock = threading.Lock()
        self.boot = None
        self.supported = None
        self.reset()

    def reset(self):
        self.generation = secrets.randbelow(2**52 - 1) + 1
        self.windows = {side: ArmWindow() for side in p.SIDES}

    def identify(self, supported, boot):
        with self.lock:
            restarted = self.boot is not None and self.boot != boot
            if restarted:
                self.reset()
            self.boot = boot
            self.supported = supported
            return restarted

    def add(self, frame, *, tagged=False):
        with self.lock:
            # Boot-tagged UDP can arrive out of order. Untagged USB uses ordered
            # input; use the boot-validated history page for holes in that stream.
            return self.windows[frame.side].put(frame, allow_backfill=tagged or not self.supported)

    def read(self, side, generation, after, limit, fetch, *, start_latest=False):
        validate_cursor(side, generation, after, limit)
        deadline = time.monotonic() + 1.5
        frames = []
        missing = 0
        with self.lock:
            if generation is not None and self.generation != generation:
                raise SampleHistoryError(409, "Sample cursor belongs to a previous connection")
            generation = self.generation
            window = self.windows[side]
            newest = window.newest
            if start_latest:
                if after is not None:
                    raise SampleHistoryError(422, "Supply a cursor or start at the latest sample")
                return {"generation": generation, "next_after": newest if newest is not None else -1,
                        "missing": 0, "samples": []}
            if after is not None and after > (newest if newest is not None else -1):
                raise SampleHistoryError(422, "Sample cursor is ahead of this arm")
            cursor = after if after is not None and after >= 0 else (window.oldest or 0) - 1

        while newest is not None and cursor < newest and len(frames) < limit:
            with self.lock:
                if self.generation != generation:
                    raise SampleHistoryError(409, "Device changed while reading samples")
                seq = cursor + 1
                if seq < window.oldest:
                    skipped = min(newest + 1, window.oldest) - seq
                    missing += skipped
                    cursor += skipped
                    continue
                frame = window.get(seq)
                if frame is not None:
                    frames.append(frame)
                    cursor = seq
                    continue
                if window.device_floor is not None and seq < window.device_floor:
                    missing += 1
                    cursor = seq
                    continue
                if self.supported is None:
                    raise SampleHistoryError(503, "Awaiting device identity for history recovery")
                if not self.supported:
                    raise SampleHistoryError(501, "Device firmware does not support sample recovery")
                boot = self.boot
                count = min(DEVICE_PAGE, newest - seq + 1, limit - len(frames))
                for i in range(1, count):
                    if window.get(seq + i) is not None:
                        count = i
                        break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.io_lock.acquire(timeout=remaining):
                raise SampleHistoryError(504, "Timed out waiting for sample recovery")
            try:
                with self.lock:
                    if self.generation != generation:
                        raise SampleHistoryError(409, "Device changed while reading samples")
                    if window.get(seq) is not None or seq < window.oldest or (
                            window.device_floor is not None and seq < window.device_floor):
                        continue
                timeout = min(0.6, deadline - time.monotonic())
                if timeout <= 0:
                    raise SampleHistoryError(504, "Sample recovery deadline reached")
                oldest, recovered = fetch(side, seq & UINT32, count, boot, timeout)
                with self.lock:
                    if self.generation != generation:
                        raise SampleHistoryError(409, "Device changed while recovering samples")
                    if recovered:
                        for frame in recovered:
                            window.put(frame)
                    else:
                        window.device_floor = seq + ((oldest - seq) & UINT32)
            finally:
                self.io_lock.release()
        with self.lock:
            if self.generation != generation:
                raise SampleHistoryError(409, "Device changed while reading samples")
        return {"generation": generation, "next_after": cursor, "missing": missing,
                "samples": [sample_dict(frame) for frame in frames]}
