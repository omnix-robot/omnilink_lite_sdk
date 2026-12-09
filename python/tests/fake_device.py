# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""按固件 angle_stream.c / zero_protocol.h 的布局模拟 OMNILINK LITE, 供测试用。"""
from __future__ import annotations

import struct
import threading
import time

from omnilink import protocol as p


def angle_payload(side, seq, cdeg, valid=0x7F, zero_rev=0, zero_mask=0, snap_seq=None, raw16=None,
                  *, storage_flags=3, nack=0, bus_error=0, extended_mask=0):
    raw16 = raw16 or [0] * 7
    body = struct.pack("<2sBBII4I7H7h6B", p.ANGLE_SYNC, p.ANGLE_VERSION[side], 64, seq,
                       int(time.monotonic() * 1e6) & 0xFFFFFFFF, zero_rev,
                       seq if snap_seq is None else snap_seq, 1 if side == "left" else 0, 0,
                       *raw16, *cdeg, zero_mask, valid, storage_flags, nack, extended_mask, bus_error)
    return body + struct.pack("<H", p.crc16(body))


def zero_status_payload(side, request_id, operation, status, mask, active, revision, *, storage_error=0):
    out = bytearray(64)
    out[:4] = b"ZS\x02\x40" if side == "left" else b"ZS\x01\x40"
    struct.pack_into("<I", out, 4, request_id)
    out[8], out[9], out[10], out[11] = operation, status, mask, active
    struct.pack_into("<I", out, 12, revision)
    out[56] = 0x7F
    struct.pack_into("<I", out, 58, storage_error)
    struct.pack_into("<H", out, 62, p.crc16(out[:62]))
    return bytes(out)


class FakeDevice:
    """串口替身: read()/write()/close()/in_waiting。zero() 后续角度相对新零位输出。"""

    def __init__(self, angles=None, answer_zero=True, *, identify=True):
        self.angles = {"right": [0] * 7, "left": [0] * 7} if angles is None else angles
        self.valid = {"right": 0x7F, "left": 0x7F}
        self.offset = {"right": [0] * 7, "left": [0] * 7}
        self.revision = {"right": 0, "left": 0}
        self.zero_mask = {"right": 0, "left": 0}
        self.seq = {"right": 0, "left": 0}
        self.answer_zero = answer_zero
        self.received = bytearray()
        self._out = bytearray()
        self._cond = threading.Condition()
        self._closed = False
        if identify:
            identity = bytearray(64)
            identity[:4] = b"ID\x01\x40"
            struct.pack_into("<H", identity, 62, p.crc16(identity[:62]))
            self._push(p.frame_wire(identity))

    # 测试驱动
    def emit(self, side, wire_garbage=b""):
        rel = [((a - o + 18000) % 36000) - 18000 for a, o in zip(self.angles[side], self.offset[side])]
        payload = angle_payload(side, self.seq[side], rel, self.valid[side], self.revision[side],
                                self.zero_mask[side])
        self.seq[side] += 1
        self._push(wire_garbage + p.frame_wire(payload))

    def emit_both(self):
        self.emit("right")
        self.emit("left")

    def _push(self, data):
        with self._cond:
            self._out += data
            self._cond.notify_all()

    # 串口接口
    @property
    def in_waiting(self):
        return len(self._out)

    def read(self, n):
        with self._cond:
            if not self._out and not self._closed:
                self._cond.wait(0.02)
            if self._closed:
                raise OSError("closed")
            data, self._out[:] = bytes(self._out[:n]), self._out[n:]
            return data

    def write(self, data):
        self.received += data
        for frame in p.FrameSplitter().feed(bytes(data)):
            if frame[:2] == b"ZC" and self.answer_zero:
                self._answer(frame)
        return len(data)

    def _answer(self, frame):
        side = "left" if frame[2] == 2 else "right"
        request_id = struct.unpack_from("<I", frame, 4)[0]
        op, mask = frame[8], frame[9]
        if op == p.ZERO_SET:
            for i in range(7):
                if mask >> i & 1:
                    self.offset[side][i] = self.angles[side][i]
            self.zero_mask[side] |= mask
            self.revision[side] += 1
        elif op == p.ZERO_RESTORE:
            for i in range(7):
                if mask >> i & 1:
                    self.offset[side][i] = 0
            self.zero_mask[side] &= ~mask
            self.revision[side] += 1
        self._push(p.frame_wire(zero_status_payload(side, request_id, op, 0, mask,
                                                     self.zero_mask[side], self.revision[side])))

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()
