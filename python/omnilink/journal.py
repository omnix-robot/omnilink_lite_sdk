"""USB frames for the ESP32's persistent diagnostic history."""

import struct
from dataclasses import dataclass

from .protocol import FRAME_LEN, SIDES, _crc_ok, crc16, frame_wire

PAGE_SIZE = 8
MIN_UTC_MS = 1704067200000  # 2024-01-01 UTC
MAX_UTC_MS = 4102444800000  # 2100-01-01 UTC
_HEADER = struct.Struct("<IBB6sQQQI")
_EVENT = struct.Struct("<I6sBBQQQQHHII")


@dataclass(frozen=True)
class JournalHeader:
    request_id: int
    status: int
    count: int
    device_id: str
    epoch: int
    oldest: int
    newest: int
    dropped: int


@dataclass(frozen=True)
class JournalEvent:
    request_id: int
    device_id: str
    side: str | None
    mask: int
    epoch: int
    sequence: int
    boot: int
    uptime_us: int
    code: int
    flags: int
    detail: int
    auxiliary: int
    utc_ms: int | None = None


def clock_frame(utc_ms: int) -> bytes:
    payload = bytearray(FRAME_LEN)
    payload[:4] = b"LC\x01\x40"
    struct.pack_into("<Q", payload, 4, utc_ms)
    struct.pack_into("<H", payload, 62, crc16(payload[:62]))
    return bytes(payload)


def request(request_id: int, after: int, count: int, utc_ms: int = 0) -> bytes:
    if not 1 <= count <= PAGE_SIZE or not 0 < request_id <= 0xFFFFFFFF or not 0 <= after < 2**64:
        raise ValueError("Invalid journal request")
    payload = bytearray(FRAME_LEN)
    payload[:4] = b"LQ\x01\x40"
    struct.pack_into("<IQB", payload, 4, request_id, after, count)
    payload[17] = 1  # Accept timestamped events.
    if MIN_UTC_MS <= utc_ms < MAX_UTC_MS:
        struct.pack_into("<Q", payload, 18, utc_ms)
    struct.pack_into("<H", payload, 62, crc16(payload[:62]))
    return frame_wire(payload)


def parse(frame: bytes) -> JournalHeader | JournalEvent | None:
    if frame[:4] not in (b"LH\x01\x40", b"LE\x01\x40", b"LT\x01\x40") or not _crc_ok(frame):
        return None
    if frame[:2] == b"LH":
        request_id, status, count, mac, epoch, oldest, newest, dropped = _HEADER.unpack_from(frame, 4)
        if (status not in (0, 1, 2) or count > PAGE_SIZE or oldest > newest or
                bool(oldest) != bool(newest) or (count and (status or not oldest))):
            return None
        return JournalHeader(request_id, status, count, mac.hex(), epoch, oldest, newest, dropped)
    request_id, mac, side, mask, epoch, *event = _EVENT.unpack_from(frame, 4)
    if side not in (0, 1, 255) or mask > 127:
        return None
    utc_ms = None
    if frame[:2] == b"LT":
        if not MIN_UTC_MS <= epoch < MAX_UTC_MS:
            return None
        utc_ms, epoch = epoch, 0  # The page header supplies the epoch.
    return JournalEvent(request_id, mac.hex(), None if side == 255 else SIDES[side], mask, epoch, *event, utc_ms)
