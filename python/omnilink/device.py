# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: Apache-2.0

"""OMNILINK LITE 设备连接: 后台读取线程 + 心跳 + 零位命令。Windows / Linux / macOS 通用 (pyserial)。"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import protocol as p
from .errors import Diagnostic, ErrorCode, LinkError, SDKTimeoutError, ZeroCommandError

#: ESP32-S3 原生 USB Serial/JTAG。1001 为应用运行时, 4001 为部分 ROM/驱动下报告的 ID。
USB_IDS = ((0x303A, 0x1001), (0x303A, 0x4001))


def find_ports() -> List[str]:
    """列出看起来是 OMNILINK LITE 的串口 (按 USB VID/PID)。"""
    from serial.tools import list_ports
    ports = list(list_ports.comports())
    for vid_pid in USB_IDS:
        found = [x.device for x in ports if (x.vid, x.pid) == vid_pid]
        if found:
            return sorted(found)
    return []


def open_serial(port: str):
    """打开串口。先把 DTR/RTS 置低再打开: 拉高它们可能让 ESP32-S3 复位进下载模式。"""
    import serial
    dev = serial.Serial(port=None, baudrate=921600, timeout=0.05, write_timeout=1)
    dev.dtr = False
    dev.rts = False
    dev.port = port
    dev.open()
    return dev


@dataclass(frozen=True)
class ArmReading:
    frame: p.AngleFrame
    received_at: float              # 主机 time.monotonic() 收到该帧的时刻

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at


@dataclass
class LinkStats:
    angle_frames: Dict[str, int] = field(default_factory=lambda: {"right": 0, "left": 0})
    sequence_gaps: Dict[str, int] = field(default_factory=lambda: {"right": 0, "left": 0})
    other_frames: int = 0


class OmniLink:
    """
        with OmniLink.open() as dev:          # 自动找端口; 也可 OmniLink.open("COM5") / ("/dev/ttyACM0")
            dev.wait_for_data()
            r = dev.get("right")              # ArmReading 或 None
            print(r.frame.angles_deg())
            dev.zero("right")                 # 当前姿态设为零位 (存设备 NVS, 掉电保留)
    """

    def __init__(self, transport, heartbeat_s: float = 0.5):
        self._io = transport
        self._splitter = p.FrameSplitter()
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._latest: Dict[str, ArmReading] = {}
        self._zero_state: Dict[str, p.ZeroStatus] = {}
        self._pending: Dict[int, "_Pending"] = {}
        self._listeners: Tuple[Callable[[p.AngleFrame], None], ...] = ()
        self.stats = LinkStats()
        self._error: Optional[BaseException] = None
        self._stop = threading.Event()
        self._heartbeat_s = heartbeat_s
        self._reader = threading.Thread(target=self._read_loop, name="omnilink-rx", daemon=True)
        self._reader.start()
        self._beater = threading.Thread(target=self._heartbeat_loop, name="omnilink-hb", daemon=True)
        self._beater.start()

    # ------------------------------------------------------------------ 连接
    @classmethod
    def open(cls, port: Optional[str] = None, **kwargs) -> "OmniLink":
        if port is None:
            ports = find_ports()
            if not ports:
                raise LinkError(ErrorCode.DEVICE_NOT_FOUND, "未找到 OMNILINK LITE (USB 303A:1001)。请确认已插好, 或手动指定端口")
            if len(ports) > 1:
                raise LinkError(ErrorCode.MULTIPLE_DEVICES, f"找到多个设备 {ports}, 请指定端口")
            port = ports[0]
        try:
            transport = open_serial(port)
        except OSError as exc:
            raise LinkError(ErrorCode.SERIAL_OPEN_FAILED, f"无法打开串口 {port}: {exc}") from exc
        return cls(transport, **kwargs)

    def close(self) -> None:
        self._stop.set()
        for t in (self._reader, self._beater):
            if t is not threading.current_thread():
                t.join(timeout=1)
        try:
            self._io.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @property
    def is_open(self) -> bool:
        return not self._stop.is_set() and self._error is None

    @property
    def error(self) -> Optional[BaseException]:
        """读取线程遇到的致命错误 (如 USB 被拔出); 正常为 None。"""
        return self._error

    # ------------------------------------------------------------------ 数据
    def get(self, side: str) -> Optional[ArmReading]:
        """该侧最新一帧; 还没收到过为 None。"""
        with self._lock:
            return self._latest.get(side)

    def get_with_diagnostics(
        self, side: str, *, max_age: float = 0.2
    ) -> Tuple[Optional[ArmReading], Tuple[Diagnostic, ...]]:
        """返回该侧最新一帧和诊断。串口异常、关闭、无帧或数据过期时首项为 None。"""
        error = self.error
        if error is not None:
            return None, (Diagnostic(ErrorCode.SERIAL_IO_ERROR, f"串口通信失败: {error}"),)
        if self._stop.is_set():
            return None, (Diagnostic(ErrorCode.SERIAL_CLOSED, "串口已关闭"),)
        reading = self.get(side)
        if reading is None:
            return None, (Diagnostic(ErrorCode.NO_ANGLE_DATA, "尚未收到角度帧"),)
        age = reading.age
        if age > max_age:
            return None, (Diagnostic(ErrorCode.STALE_ANGLE_DATA, f"{age * 1000:.0f} ms 未更新"),)
        return reading, reading.frame.diagnostics()

    def wait_for_data(self, sides: Iterable[str] = p.SIDES, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        sides = tuple(sides)
        while time.monotonic() < deadline:
            self._raise_if_failed()
            with self._lock:
                if all(s in self._latest for s in sides):
                    return
            time.sleep(0.01)
        missing = [s for s in sides if self.get(s) is None]
        raise SDKTimeoutError(ErrorCode.ANGLE_DATA_TIMEOUT, f"{timeout:.1f} s 内没有收到 {missing} 的角度帧")

    def add_listener(self, callback: Callable[[p.AngleFrame], None]) -> None:
        """每收到一帧角度在读取线程里回调一次; 回调要快, 不要阻塞。"""
        with self._lock:
            self._listeners += (callback,)

    def zero_state(self, side: str) -> Optional[p.ZeroStatus]:
        """设备每秒主动发送的零位状态 (最近一次)。"""
        with self._lock:
            return self._zero_state.get(side)

    # ------------------------------------------------------------------ 零位
    def zero(self, side: str, mask: int = p.ALL_AXES_MASK, timeout: float = 5.0) -> p.ZeroStatus:
        """把该侧所选轴的当前位置设为 0° 并存入设备 NVS。失败抛出 RuntimeError。"""
        return self._checked(self.zero_command(side, p.ZERO_SET, mask, timeout))

    def restore_zero(self, side: str, mask: int = p.ALL_AXES_MASK, timeout: float = 5.0) -> p.ZeroStatus:
        """清除所选轴的零偏 (恢复原始角度)。"""
        return self._checked(self.zero_command(side, p.ZERO_RESTORE, mask, timeout))

    def query_zero(self, side: str, timeout: float = 5.0) -> p.ZeroStatus:
        return self.zero_command(side, p.ZERO_QUERY, 0, timeout)

    def zero_command(self, side: str, operation: int, mask: int, timeout: float = 5.0) -> p.ZeroStatus:
        """发送一条零位命令并等待对应回复。超时不会自动重发 (设零不是幂等操作): 先 query_zero() 再决定。"""
        self._raise_if_failed()
        request_id = secrets.randbelow(0xFFFFFFFF) + 1
        wire = p.zero_command(request_id, operation, mask, side)
        pending = _Pending()
        with self._lock:
            self._pending[request_id] = pending
        try:
            try:
                self._write(wire)
            except OSError as exc:
                raise LinkError(ErrorCode.SERIAL_IO_ERROR, f"串口写入失败: {exc}") from exc
            if not pending.event.wait(timeout):
                self._raise_if_failed()
                raise SDKTimeoutError(
                    ErrorCode.ZERO_REPLY_TIMEOUT, "设备没有确认零位命令; 不要直接重发, 先调用 query_zero() 查看当前状态"
                )
            return pending.status
        finally:
            with self._lock:
                self._pending.pop(request_id, None)

    @staticmethod
    def _checked(status: p.ZeroStatus) -> p.ZeroStatus:
        if not status.ok:
            raise ZeroCommandError(status)
        return status

    # ------------------------------------------------------------------ 线程
    def _write(self, data: bytes) -> None:
        with self._write_lock:
            self._io.write(data)

    def _raise_if_failed(self) -> None:
        error = self.error
        if error is not None:
            raise LinkError(ErrorCode.SERIAL_IO_ERROR, f"串口通信失败: {error}") from error
        if self._stop.is_set():
            raise LinkError(ErrorCode.SERIAL_CLOSED, "串口已关闭")

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self._heartbeat_s):
            if self._error is not None:
                return
            try:
                self._write(p.HEARTBEAT)
            except Exception as exc:  # noqa: BLE001
                self._error = exc
                return

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                waiting = getattr(self._io, "in_waiting", 0) or 1
                data = self._io.read(min(waiting, 4096))
            except Exception as exc:  # noqa: BLE001  (拔线时 pyserial 抛 SerialException/OSError)
                if not self._stop.is_set():
                    self._error = exc
                return
            if data:
                for frame in self._splitter.feed(data):
                    self._dispatch(frame)

    def _dispatch(self, frame: bytes) -> None:
        angle = p.parse_angle(frame)
        if angle is not None:
            now = time.monotonic()
            with self._lock:
                previous = self._latest.get(angle.side)
                if previous is not None and (angle.usb_sequence - previous.frame.usb_sequence) & 0xFFFFFFFF != 1:
                    self.stats.sequence_gaps[angle.side] += 1
                self._latest[angle.side] = ArmReading(angle, now)
                self.stats.angle_frames[angle.side] += 1
                listeners = self._listeners
            for callback in listeners:
                callback(angle)
            return
        status = p.parse_zero_status(frame)
        if status is not None:
            with self._lock:
                if status.request_id == 0:
                    self._zero_state[status.side] = status
                    return
                pending = self._pending.get(status.request_id)
            if pending is not None and pending.status is None:
                pending.status = status
                pending.event.set()
            return
        self.stats.other_frames += 1


class _Pending:
    def __init__(self):
        self.event = threading.Event()
        self.status: Optional[p.ZeroStatus] = None
