# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: Apache-2.0

"""OMNILINK LITE 线上协议: COBS 分帧 + CRC16/CCITT-FALSE, 每帧 64 字节。

帧定义与固件一致, 见 docs/protocol.md:
  - ANGLE v3 (右臂) / v4 (左臂): 同步头 5A A5
  - ZC 零位命令 (主机 → 设备), ZS 零位状态 (设备 → 主机)
其他帧 (DG/IS/ER/AF 诊断) 本模块识别同步头后忽略。
"""
from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass
from typing import Optional, Tuple

from .errors import Diagnostic, ErrorCode

FRAME_LEN = 64
AXES = 7
SIDES = ("right", "left")

ANGLE_SYNC = b"\x5a\xa5"
ANGLE_VERSION = {"right": 3, "left": 4}
_ANGLE = struct.Struct("<2sBBII4I7H7h6BH")

ZERO_QUERY, ZERO_SET, ZERO_RESTORE = 0, 1, 2
ZERO_STATUS_TEXT = {
    0: "成功",
    1: "命令无效",
    2: "轴掩码无效",
    3: "所选轴离线、无效或数据过期",
    4: "NVS 保存失败, 本次未更新运行零位",
    5: "请求编号冲突",
}
ALL_AXES_MASK = (1 << AXES) - 1


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, 不反射。"""
    return binascii.crc_hqx(data, 0xFFFF)


def cobs_encode(data: bytes) -> bytes:
    out = bytearray(b"\x00")
    code_index, code = 0, 1
    for value in data:
        if value == 0:
            out[code_index] = code
            code_index, code = len(out), 1
            out.append(0)
        else:
            out.append(value)
            code += 1
            if code == 0xFF:
                out[code_index] = code
                code_index, code = len(out), 1
                out.append(0)
    out[code_index] = code
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        code = data[i]
        if code == 0:
            raise ValueError("zero byte inside COBS packet")
        i += 1
        end = i + code - 1
        if end > len(data):
            raise ValueError("truncated COBS packet")
        out += data[i:end]
        i = end
        if code != 0xFF and i < len(data):
            out.append(0)
    return bytes(out)


def frame_wire(payload: bytes) -> bytes:
    """64 字节载荷 → 线上字节 (COBS + 00 分隔符)。"""
    return cobs_encode(payload) + b"\x00"


def _crc_ok(frame: bytes) -> bool:
    return len(frame) == FRAME_LEN and crc16(frame[:62]) == struct.unpack_from("<H", frame, 62)[0]


@dataclass(frozen=True)
class AngleFrame:
    """一侧 7 轴的一次采集快照 (ANGLE v3/v4)。"""

    side: str                       # "right" / "left"
    usb_sequence: int               # 该侧 USB 角度帧序号, 跳号 = 丢帧
    device_time_us: int             # 设备发送时刻, 微秒低 32 位
    zero_revision: int              # 零位版本, 变化表示坐标系改变 (不是机械运动)
    snapshot_sequence: int          # 采集轮次序号
    snapshot_time_us: int           # 采集轮次时刻
    raw16: Tuple[int, ...]          # 7 轴输入原始值
    angle_cdeg: Tuple[int, ...]     # 7 轴零位校正角度, 0.01°, [-18000, 18000)
    zero_active_mask: int
    valid_mask: int
    storage_flags: int
    nack_mask: int
    bus_error_mask: int

    def valid(self, axis: int) -> bool:
        return bool(self.valid_mask >> axis & 1)

    def angles_deg(self) -> Tuple[Optional[float], ...]:
        """有效轴给出角度 (度), 无效轴为 None。"""
        if self.valid_mask == ALL_AXES_MASK:
            return tuple(angle / 100.0 for angle in self.angle_cdeg)
        return tuple(self.angle_cdeg[i] / 100.0 if self.valid(i) else None for i in range(AXES))

    def diagnostics(self) -> Tuple[Diagnostic, ...]:
        """报告本帧的编码器和零位存储异常。"""
        bus_error = self.bus_error_mask & ALL_AXES_MASK
        nack = self.nack_mask & ALL_AXES_MASK & ~bus_error
        invalid = ALL_AXES_MASK & ~(self.valid_mask | nack | bus_error)
        storage_available = self.storage_flags & 0x01
        storage_load_error = self.storage_flags & 0x04
        if not (nack or bus_error or invalid or storage_load_error) and storage_available:
            return ()
        issues = []
        if nack:
            issues.append(Diagnostic(ErrorCode.ENCODER_NACK, "编码器未应答", nack))
        if bus_error:
            issues.append(Diagnostic(ErrorCode.ENCODER_BUS_ERROR, "编码器总线错误", bus_error))
        if invalid:
            issues.append(Diagnostic(ErrorCode.ENCODER_INVALID, "编码器数据无效", invalid))
        if not storage_available:
            issues.append(Diagnostic(ErrorCode.ZERO_STORAGE_UNAVAILABLE, "零位存储不可用"))
        if storage_load_error:
            issues.append(Diagnostic(ErrorCode.ZERO_STORAGE_LOAD_ERROR, "加载零位记录异常"))
        return tuple(issues)


def parse_angle(frame: bytes) -> Optional[AngleFrame]:
    if len(frame) != FRAME_LEN or frame[:2] != ANGLE_SYNC or frame[3] != FRAME_LEN:
        return None
    if frame[2] not in (3, 4) or not _crc_ok(frame):
        return None
    # f: 0 同步头, 1 版本, 2 长度, 3 USB 序号, 4 发送时刻, 5 零位版本, 6 采集序号, 7 侧别,
    #    8 采集时刻, 9..15 raw16, 16..22 角度, 23 零偏掩码, 24 有效, 25 NVS, 26 NACK, 27 保留, 28 总线错误
    f = _ANGLE.unpack(frame)
    side = "left" if f[1] == 4 else "right"
    if f[7] != (1 if side == "left" else 0):    # 偏移 20: 侧别字段, 与版本号互相校验
        return None
    angles = f[16:23]
    if min(angles) < -18000 or max(angles) >= 18000:
        return None
    return AngleFrame(side=side, usb_sequence=f[3], device_time_us=f[4], zero_revision=f[5],
                      snapshot_sequence=f[6], snapshot_time_us=f[8], raw16=f[9:16],
                      angle_cdeg=angles, zero_active_mask=f[23], valid_mask=f[24],
                      storage_flags=f[25], nack_mask=f[26], bus_error_mask=f[28])


def zero_command(request_id: int, operation: int, mask: int, side: str) -> bytes:
    """ZC 命令 (线上字节)。查询时 mask 必须为 0, 设零/恢复时为 1..127。"""
    if side not in SIDES:
        raise ValueError(f"side must be one of {SIDES}")
    if not 0 < request_id <= 0xFFFFFFFF or operation not in (ZERO_QUERY, ZERO_SET, ZERO_RESTORE):
        raise ValueError("invalid request id / operation")
    if (operation == ZERO_QUERY) != (mask == 0) or not 0 <= mask <= ALL_AXES_MASK:
        raise ValueError("invalid axis mask")
    payload = bytearray(FRAME_LEN)
    payload[:4] = b"ZC\x02\x40" if side == "left" else b"ZC\x01\x40"
    struct.pack_into("<I", payload, 4, request_id)
    payload[8], payload[9] = operation, mask
    struct.pack_into("<H", payload, 62, crc16(payload[:62]))
    return frame_wire(bytes(payload))


@dataclass(frozen=True)
class ZeroStatus:
    side: str
    request_id: int                 # 0 = 设备每秒主动发送的周期状态
    operation: int
    status: int
    requested_mask: int
    active_mask: int
    revision: int
    first_usb_sequence: int
    valid_mask: int
    storage_flags: int
    storage_error: int

    @property
    def ok(self) -> bool:
        return self.status == 0

    @property
    def text(self) -> str:
        return ZERO_STATUS_TEXT.get(self.status, f"未知结果 {self.status}")


def parse_zero_status(frame: bytes) -> Optional[ZeroStatus]:
    if len(frame) != FRAME_LEN or frame[:2] != b"ZS" or frame[2] not in (1, 2) or frame[3] != FRAME_LEN:
        return None
    if not _crc_ok(frame):
        return None
    u32 = lambda o: struct.unpack_from("<I", frame, o)[0]  # noqa: E731
    return ZeroStatus(side="left" if frame[2] == 2 else "right", request_id=u32(4),
                      operation=frame[8], status=frame[9], requested_mask=frame[10],
                      active_mask=frame[11], revision=u32(12), first_usb_sequence=u32(16),
                      valid_mask=frame[56], storage_flags=frame[57], storage_error=u32(58))


#: 心跳: 单字节 00 是 COBS 分隔符, 设备据此判定上位机在线, 不会干扰零位命令。
HEARTBEAT = b"\x00"


class FrameSplitter:
    """把串口字节流切成已解码的 64 字节帧; 损坏数据在下一个 00 处自动重新同步。"""

    def __init__(self, limit: int = 4096):
        self._buffer = bytearray()
        self._limit = limit

    def feed(self, data: bytes):
        self._buffer += data
        while True:
            end = self._buffer.find(0)
            if end < 0:
                if len(self._buffer) > self._limit:
                    self._buffer.clear()
                return
            packet = bytes(self._buffer[:end])
            del self._buffer[:end + 1]
            if not packet:
                continue
            try:
                frame = cobs_decode(packet)
            except ValueError:
                continue
            if len(frame) == FRAME_LEN:
                yield frame
