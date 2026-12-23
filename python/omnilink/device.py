# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""OMNILINK LITE 设备连接: 后台读取线程 + 心跳 + 零位命令。Windows / Linux / macOS 通用 (pyserial)。"""
from __future__ import annotations

import http.client
import secrets
import queue
import socket
import struct
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Callable, Dict, Iterable, List, Optional, Tuple, TypeVar

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as connect_websocket

from . import protocol as p
from . import wifi_protocol as wifi
from . import journal, samples
from .motion import MotionTracker
from .errors import Diagnostic, ErrorCode, LinkError, SDKTimeoutError, ZeroCommandError

#: ESP32-S3 原生 USB Serial/JTAG。1001 为应用运行时, 4001 为部分 ROM/驱动下报告的 ID。
USB_IDS = ((0x303A, 0x1001), (0x303A, 0x4001))
WifiReply = TypeVar("WifiReply", wifi.WifiStatus, wifi.WifiScanResult)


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
    dev.exclusive = True
    dev.dtr = False
    dev.rts = False
    dev.port = port
    dev.open()
    return dev


class _WifiTransport:
    in_waiting = 4096
    boot: int | None = None
    _header = struct.Struct("<4sQIQ")

    def __init__(self, address):
        self.address = address
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self._socket.connect((address, 9000))
        except OSError:
            self._socket.close()
            raise
        self._socket.settimeout(0.2)
        self._last_receive_ns = time.perf_counter_ns()
        self._retired_boots: set[int] = set()
        self._stats_lock = threading.Lock()
        self._previous_sequence = 0
        self._previous_sent_us = 0
        self._high_sequence = 0
        self._stall_times = deque()
        self._events = deque(maxlen=64)
        self._last_event_id = 0

    def read(self, size):
        try:
            data = self._socket.recv(size)
        except socket.timeout:
            data = b""
        received_ns = time.perf_counter_ns()
        if len(data) > self._header.size + 1 and data.endswith(b"\0"):
            magic, boot, sequence, sent_us = self._header.unpack_from(data)
            if magic == b"OLU2" and boot and boot not in self._retired_boots:
                self._record_datagram(boot, sequence, sent_us, received_ns)
                return data[self._header.size:]
        if received_ns - self._last_receive_ns > 2_000_000_000:
            raise ConnectionError("Wi-Fi 设备反馈超时")
        return b""

    def _record_datagram(self, boot, sequence, sent_us, received_ns):
        with self._stats_lock:
            if boot != self.boot:
                if self.boot is not None:
                    self._retired_boots.add(self.boot)
                self.boot = boot
                self._high_sequence = sequence
            else:
                advance = (sequence - self._high_sequence) & 0xFFFFFFFF
                elapsed = received_ns - self._last_receive_ns
                if elapsed >= 100_000_000:
                    step = (sequence - self._previous_sequence) & 0xFFFFFFFF
                    if step == 0:
                        order = "duplicate"
                    elif self._previous_sequence != self._high_sequence or not 0 < advance < 0x80000000:
                        order = "reordered"
                    else:
                        order = "in_order" if step == 1 else "forward_gap"
                    self._last_event_id += 1
                    self._events.append({
                        "id": self._last_event_id, "boot": f"{boot:016x}", "received_ns": received_ns,
                        "sent_us": sent_us, "previous_sequence": self._previous_sequence, "sequence": sequence,
                        "host_interval_ms": elapsed / 1e6, "send_interval_ms": (sent_us - self._previous_sent_us) / 1000,
                        "order": order, "skipped": step - 1 if order in ("in_order", "forward_gap") else None,
                    })
                    self._expire_stalls(received_ns)
                    self._stall_times.append(received_ns)
                if 0 < advance < 0x80000000:
                    self._high_sequence = sequence
            self._previous_sequence = sequence
            self._previous_sent_us = sent_us
            self._last_receive_ns = received_ns

    def _expire_stalls(self, now_ns):
        cutoff = now_ns - 3_600_000_000_000
        while self._stall_times and self._stall_times[0] <= cutoff:
            self._stall_times.popleft()

    def diagnostics(self, after_id):
        with self._stats_lock:
            self._expire_stalls(time.perf_counter_ns())
            return {"boot": f"{self.boot:016x}" if self.boot is not None else None,
                    "stalls_1h": len(self._stall_times), "last_event_id": self._last_event_id,
                    "events": [] if after_id is None else [dict(e) for e in self._events if e["id"] > after_id]}

    def write(self, payload):
        rate_request = len(payload) == 4 and payload.startswith(b"WR") and payload[-1] == 0
        delta_heartbeat = payload == p.DELTA_HEARTBEAT
        clock = len(payload) == p.FRAME_LEN and payload.startswith(b"LC\x01\x40")
        if payload != p.HEARTBEAT and not rate_request and not delta_heartbeat and not clock:
            raise ValueError("Wi-Fi 连接用于读取设备反馈")
        self._socket.sendall(payload)

    def close(self):
        self._socket.close()


@dataclass(frozen=True)
class ArmReading:
    frame: p.AngleFrame
    received_at: float              # 主机 time.monotonic() 收到该帧的时刻
    _received_at_ns: Optional[int] = field(default=None, repr=False, compare=False, kw_only=True)
    _reference: object = field(default=None, repr=False, compare=False, kw_only=True)
    _frame_count: Optional[int] = field(default=None, repr=False, compare=False, kw_only=True)

    def reference_changed_since(self, previous: "ArmReading") -> bool:
        """Check whether the same arm is using a different calibration reference."""
        if self.frame.side != previous.frame.side:
            raise ValueError("Compare readings from the same arm")
        return (self._reference is not previous._reference
                or self.frame._zero_revision != previous.frame._zero_revision)

    @property
    def age(self) -> float:
        if self._received_at_ns is not None:
            return (time.perf_counter_ns() - self._received_at_ns) / 1_000_000_000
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

    def __init__(self, transport, heartbeat_s: float = 0.5, *, angle_pairs: bool = False):
        self._io = transport
        self._splitter = p.FrameSplitter()
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._latest: Dict[str, ArmReading] = {}
        self._samples = samples.SampleHistory()
        self._motion = MotionTracker()
        self._motion_reply: tuple[int, queue.Queue] | None = None
        self._history_http: http.client.HTTPConnection | None = None
        self._sample_replies = None
        self._sample_reference = object()
        self._feedback_delays: dict[str, tuple[int, float, float, int, int]] = {}
        self._serial_number: str | None = None
        self._firmware_version: str | None = None
        self._release_identity: tuple[str | None, str | None] = (None, None)
        self._encoder_versions: dict[str, tuple[str | None, ...]] = {}
        self._wifi_network_info: wifi.WifiStatus | None = None
        self._magnetic: Dict[str, Tuple[int, Tuple[Diagnostic, ...]]] = {}
        self._zero_state: Dict[str, p.ZeroStatus] = {}
        self._pending: Dict[int, "_Pending"] = {}
        self._wifi_replies: dict[int, queue.Queue] = {}
        self._upgrade_replies: queue.Queue | None = None
        self._journal_replies: tuple[int, queue.Queue] | None = None
        self._listeners: Tuple[Callable[[p.AngleFrame], None], ...] = ()
        self.stats = LinkStats()
        self._error: Optional[BaseException] = None
        self._stop = threading.Event()
        self._angle_pairs = angle_pairs
        self._peer_supports_pairs = False
        self._supports_app_ota = False
        self._supports_host_clock = False
        self._last_angle_pair = float("-inf")
        self._heartbeat_s = heartbeat_s
        self._reader = threading.Thread(target=self._read_loop, name="omnilink-rx", daemon=True)
        self._reader.start()
        self._beater = threading.Thread(target=self._heartbeat_loop, name="omnilink-hb", daemon=True)
        self._beater.start()

    # ------------------------------------------------------------------ 连接
    @classmethod
    def open_wifi(cls, address: str) -> "OmniLink":
        device = cls(_WifiTransport(address), angle_pairs=True)
        try:
            device._write(p.HEARTBEAT)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if any(device.get(side) is not None for side in p.SIDES):
                    return device
                device._raise_if_failed()
                time.sleep(0.02)
            raise ConnectionError("未收到 Wi-Fi UDP 角度数据")
        except BaseException:
            device.close()
            raise

    @property
    def wifi_transport(self) -> str | None:
        if isinstance(self._io, _WifiTransport):
            return "udp"
        return None

    def angle_pair_stats(self) -> tuple[int, int, bool]:
        with self._lock:
            return (self._splitter.angle_pair_packets, self._splitter.angle_pair_wire_bytes,
                    time.monotonic() - self._last_angle_pair < 1)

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
        with self._lock:
            self._close_history_http()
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

    def motion_snapshot(self):
        with self._lock:
            return self._motion.snapshot(time.monotonic()) if self.is_open else None

    def set_fine_rate(self, percent: int, boot: int, revision: int, timeout: float = 2.5) -> p.MotionProfile:
        """Write once against the caller's snapshot. Only the matching MS reply confirms a save."""
        self._raise_if_failed()
        request_id = secrets.randbelow(0xFFFFFFFF) + 1
        packet = p.fine_rate_command(request_id, percent, boot, revision)
        current = self.motion_snapshot()
        if current is None or (int(current["boot"]), current["revision"]) != (boot, revision):
            raise RuntimeError("设备速率或连接已变化，请重新读取设置")
        if isinstance(self._io, _WifiTransport):
            # Feedback continues over UDP. Use the controller's existing workbench control channel.
            host = f"{self._io.address}:9001"
            try:
                with connect_websocket(f"ws://{host}/ws/workbench", origin=f"http://{host}",
                                       open_timeout=timeout, close_timeout=.2, compression=None, proxy=None) as ws:
                    ws.send(packet)
                    reply = ws.recv(timeout=timeout)
            except (OSError, WebSocketException) as exc:
                raise TimeoutError("设备未确认精细速率，请读取设备状态") from exc
        else:
            replies = queue.Queue(maxsize=1)
            with self._lock:
                if self._motion_reply is not None:
                    raise RuntimeError("精细速率正在保存")
                self._motion_reply = request_id, replies
            try:
                self._write(p.frame_wire(packet))
                reply = replies.get(timeout=timeout)
            except queue.Empty:
                self._raise_if_failed()
                raise TimeoutError("设备未确认精细速率，请读取设备状态") from None
            finally:
                with self._lock:
                    self._motion_reply = None
        profile = p.parse_motion(reply) if isinstance(reply, bytes) else None
        if profile is None or int.from_bytes(reply[4:8], "little") != request_id:
            raise TimeoutError("设备未确认精细速率，请读取设备状态")
        with self._lock:
            if self._samples.boot != boot or profile.boot != boot:
                raise ConnectionError("设备连接已变更，请重新读取设置")
            if isinstance(self._io, _WifiTransport):
                self._motion.update(profile, time.monotonic())
        if reply[9] == 2:
            raise RuntimeError("设备设置已变化，请核对精细速率后重试")
        if reply[9] or profile.fine != percent:
            raise RuntimeError("设备未能保存精细速率")
        return profile

    def _recent_feedback_delays(self):
        with self._lock:
            return self._feedback_delays.copy()

    def wifi_datagram_diagnostics(self, *, after_id=None):
        """Receive gaps >=100 ms on this Wi-Fi connection. Return buffered events newer than after_id."""
        return self._io.diagnostics(after_id) if isinstance(self._io, _WifiTransport) else None

    def get_with_diagnostics(
        self, side: str, *, max_age: float = 0.2
    ) -> Tuple[Optional[ArmReading], Tuple[Diagnostic, ...]]:
        """返回该侧最新一帧和诊断。串口异常、关闭、无帧或数据过期时首项为 None。"""
        error = self.error
        if error is not None:
            return None, (Diagnostic(ErrorCode.SERIAL_IO_ERROR, f"串口通信失败: {error}"),)
        if self._stop.is_set():
            return None, (Diagnostic(ErrorCode.SERIAL_CLOSED, "串口已关闭"),)
        with self._lock:
            reading = self._latest.get(side)
            magnetic = self._magnetic.get(side)
        if reading is None:
            return None, (Diagnostic(ErrorCode.NO_ANGLE_DATA, "尚未收到角度帧"),)
        age = reading.age
        if age > max_age:
            return None, (Diagnostic(ErrorCode.STALE_ANGLE_DATA, f"{age * 1000:.0f} ms 未更新"),)
        issues = reading.frame.diagnostics()
        if magnetic is not None and time.perf_counter_ns() - magnetic[0] <= 200_000_000:
            issues += magnetic[1]
        return reading, issues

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

    @property
    def serial_number(self) -> str | None:
        with self._lock:
            return self._serial_number

    def firmware_versions(self) -> tuple[str | None, dict[str, tuple[str | None, ...]]]:
        with self._lock:
            return self._firmware_version, self._encoder_versions.copy()

    def firmware_release_identity(self) -> tuple[str | None, str | None]:
        """Compiled controller target and release channel from the device ID frame."""
        with self._lock:
            return self._release_identity

    @property
    def supports_app_ota(self) -> bool:
        with self._lock:
            return self._supports_app_ota

    def wifi_status(self) -> wifi.WifiStatus:
        """Read the device's station status over the active USB connection."""
        return self._wifi_request(wifi.request_status, wifi.WifiStatus)

    def wifi_network_info(self) -> wifi.WifiStatus | None:
        with self._lock:
            return self._wifi_network_info

    def set_wifi_feedback_rate(self, hz: int) -> wifi.WifiStatus:
        if type(hz) is not int or hz not in wifi.FEEDBACK_RATES:
            raise ValueError("请选择 15、25、40、50 Hz 或最大速度")
        if self.wifi_transport is None:
            raise ConnectionError("当前连接不支持调整无线反馈速率")
        wire_rate = wifi.UNLIMITED_WIRE_RATE if hz == 0 else hz
        request = b"WR" + bytes((wire_rate, 0))
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            self._raise_if_failed()
            self._write(request)
            for _ in range(5):
                status = self.wifi_network_info()
                if status is not None and status.feedback_hz == hz:
                    return status
                time.sleep(.05)
        raise TimeoutError("设备尚未确认新的无线反馈速率")

    def configure_wifi(self, ssid: str, password: str) -> wifi.WifiStatus:
        """Ask the device to join an existing network using its USB connection."""
        return self._wifi_request(lambda request_id: wifi.request_credentials(request_id, ssid, password), wifi.WifiStatus)

    def start_wifi_scan(self) -> None:
        self._wifi_request(wifi.request_scan, wifi.WifiStatus)

    def connect_saved_wifi(self, ssid: str) -> wifi.WifiStatus:
        return self._wifi_request(lambda request_id: wifi.request_saved(request_id, ssid), wifi.WifiStatus)

    def wifi_scan_result(self, index: int) -> wifi.WifiScanResult:
        result = self._wifi_request(lambda request_id: wifi.request_scan_result(request_id, index), wifi.WifiScanResult)
        if result.index != index:
            raise ConnectionError("设备返回了错误的 Wi-Fi 扫描条目")
        return result

    def _wifi_request(self, build: Callable[[int], bytes], response: type[WifiReply]) -> WifiReply:
        self._raise_if_failed()
        request_id = secrets.randbelow(0xFFFFFFFF) + 1
        wire = build(request_id)
        replies = queue.Queue(maxsize=1)
        with self._lock:
            if self._upgrade_replies is not None or self._wifi_replies:
                raise RuntimeError("设备正在处理其他操作，请稍后重试")
            self._wifi_replies[request_id] = replies
        try:
            try:
                self._write(wire)
            except OSError as exc:
                raise ConnectionError("通过 USB 发送 Wi-Fi 请求失败") from exc
            try:
                result, status = replies.get(timeout=1.2)
            except queue.Empty:
                self._raise_if_failed()
                raise TimeoutError("设备未回复 Wi-Fi 请求，请检查固件是否支持 USB 配网") from None
        finally:
            with self._lock:
                self._wifi_replies.pop(request_id, None)
        if result == 1:
            raise ConnectionError("设备 Wi-Fi 功能当前不可用")
        if result == 2:
            raise ValueError("设备拒绝了 Wi-Fi 参数")
        if result == 3:
            raise RuntimeError("设备未能执行 Wi-Fi 请求")
        if result == 4:
            raise RuntimeError("设备正在处理其他请求，请稍后重试")
        if not isinstance(status, response):
            raise ConnectionError("设备返回了错误类型的 Wi-Fi 响应")
        return status

    # ------------------------------------------------------------------ 零位
    def zero(self, side: str, mask: int = p.ALL_AXES_MASK, timeout: float = 5.0) -> p.ZeroStatus:
        """把该侧所选轴的当前位置设为 0° 并存入设备 NVS。失败抛出 RuntimeError。"""
        return self._checked(self.zero_command(side, p.ZERO_SET, mask, timeout))

    def restore_zero(self, side: str, mask: int = p.ALL_AXES_MASK, timeout: float = 5.0) -> p.ZeroStatus:
        """清除所选轴的零偏 (恢复原始角度)。"""
        return self._checked(self.zero_command(side, p.ZERO_RESTORE, mask, timeout))

    def query_zero(self, side: str, timeout: float = 5.0) -> p.ZeroStatus:
        return self.zero_command(side, p.ZERO_QUERY, 0, timeout)

    def undo_zero(self, side: str, mask: int, timeout: float = 5.0) -> p.ZeroStatus:
        """Restore the state before the latest calibration on firmware supporting undo."""
        return self._checked(self.zero_command(side, p.ZERO_UNDO, mask, timeout))

    def zero_command(self, side: str, operation: int, mask: int, timeout: float = 5.0) -> p.ZeroStatus:
        """发送一条零位命令并等待对应回复。超时不会自动重发 (设零不是幂等操作): 先 query_zero() 再决定。"""
        self._raise_if_failed()
        request_id = secrets.randbelow(0xFFFFFFFF) + 1
        wire = p.zero_command(request_id, operation, mask, side)
        if isinstance(self._io, _WifiTransport):
            try:
                code, reply = self._wifi_control("/zero", wire, p.FRAME_LEN, timeout)
            except (OSError, http.client.HTTPException):
                code, reply = None, b""
            if code == 404:
                raise LinkError(ErrorCode.ZERO_REPLY_TIMEOUT, "请更新固件以使用 Wi-Fi 零位功能")
            status = p.parse_zero_status(reply)
            if status is None or (status.request_id, status.side, status.operation, status.requested_mask) != (
                request_id, side, operation, mask
            ):
                raise SDKTimeoutError(ErrorCode.ZERO_REPLY_TIMEOUT, "设备未确认零位命令，请先查询零位状态")
            return status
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

    def _wifi_control(self, path: str, wire: bytes, response_limit: int, timeout: float):
        payload = p.cobs_decode(wire[:-1])
        if path == "/history":
            return self._wifi_history(payload, response_limit, timeout)
        connection = http.client.HTTPConnection(self._io.address, 9001, timeout=timeout)
        try:
            connection.request("POST", path, payload, {"Content-Type": "application/octet-stream"})
            with connection.getresponse() as response:
                return response.status, response.read(response_limit + 1) if response.status == 200 else b""
        finally:
            connection.close()

    def _close_history_http(self):
        # Caller holds _lock. A checked-out socket is released by its reader.
        if self._history_http is not None:
            self._history_http.close()
            self._history_http = None

    def _wifi_history(self, payload, response_limit, timeout):
        # SampleHistory serializes device history reads across readers/arms. No
        # socket I/O holds the receive lock or a control-command connection.
        boot = int.from_bytes(payload[16:24], "little")
        deadline = time.perf_counter() + timeout
        with self._lock:
            connection, self._history_http = self._history_http, None
        attempts = 2 if connection is not None else 1
        for attempt in range(attempts):
            try:
                if self._stop.is_set():
                    raise ConnectionError("Device connection closed during history read")
                budget = deadline - time.perf_counter()
                if budget <= 0:
                    raise TimeoutError("Device history request timed out")
                if connection is None:
                    connection = http.client.HTTPConnection(self._io.address, 9001, timeout=budget)
                if connection.sock is not None:
                    connection.sock.settimeout(budget)
                connection.request("POST", "/history", payload, {"Content-Type": "application/octet-stream"})
                with connection.getresponse() as response:
                    status = response.status
                    data = response.read(response_limit + 1) if status == 200 else b""
                    reusable = status == 200 and response.isclosed() and len(data) <= response_limit
                if reusable and connection.sock is not None:
                    with self._lock:
                        if self.is_open and self._samples.boot == boot:
                            self._history_http, connection = connection, None
                return status, data
            except (OSError, http.client.HTTPException):
                # A previously idle keep-alive may have expired on the ESP32.
                if attempt + 1 == attempts:
                    raise
            finally:
                if connection is not None:
                    connection.close()
                    connection = None

    @staticmethod
    def _assemble_journal_page(request_id, after, count, next_entry):
        header = next_entry()
        if not isinstance(header, journal.JournalHeader) or header.request_id != request_id or header.count > count:
            return None
        events = []
        previous = after if header.oldest <= after <= header.newest else 0
        for _ in range(header.count):
            event = next_entry()
            if isinstance(event, journal.JournalEvent) and event.utc_ms is not None:
                event = replace(event, epoch=header.epoch)
            if (not isinstance(event, journal.JournalEvent) or event.request_id != request_id or
                    event.device_id != header.device_id or event.epoch != header.epoch or
                    not header.oldest <= event.sequence <= header.newest or event.sequence <= previous):
                return None
            events.append(event)
            previous = event.sequence
        return header, events

    def read_samples(self, side, generation=None, after=None, limit=64, *, start_latest=False):
        return self._samples.read(side, generation, after, limit, self._read_sample_page, start_latest=start_latest)

    @property
    def sample_generation(self):
        with self._lock:
            return self._samples.generation

    def _read_sample_page(self, side, start, count, boot, timeout):
        request_id = secrets.randbelow(0xFFFFFFFF) + 1
        wire = samples.request(request_id, side, start, count, boot)
        try:
            if isinstance(self._io, _WifiTransport):
                status, data = self._wifi_control("/history", wire, (1 + count) * p.FRAME_LEN, timeout)
                if status != 200:
                    raise samples.SampleHistoryError(501 if status == 404 else 502, f"Device history HTTP {status}")
            else:
                replies = queue.Queue(maxsize=1)
                with self._lock:
                    self._sample_replies = (request_id, replies)
                try:
                    self._write(wire)
                    data = replies.get(timeout=timeout)
                finally:
                    with self._lock:
                        self._sample_replies = None
        except (queue.Empty, TimeoutError) as exc:
            raise samples.SampleHistoryError(504, "Timed out reading device sample history") from exc
        except (OSError, http.client.HTTPException) as exc:
            raise samples.SampleHistoryError(503, "Device history transport unavailable") from exc
        return samples.decode_page(data, request_id, side, start, count, boot)

    # ------------------------------------------------------------------ 线程
    def read_journal(self, after: int, count: int = journal.PAGE_SIZE, timeout: float = 0.6):
        """Read one page of committed device events. Return None on an incomplete reply."""
        self._raise_if_failed()
        request_id = secrets.randbelow(0xFFFFFFFF) + 1
        wire = journal.request(request_id, after, count, time.time_ns() // 1_000_000)
        if isinstance(self._io, _WifiTransport):
            try:
                code, reply = self._wifi_control("/journal", wire, (1 + count) * p.FRAME_LEN, timeout)
            except (OSError, http.client.HTTPException):
                return None
            if code != 200 or len(reply) % p.FRAME_LEN or not 0 < len(reply) <= (1 + count) * p.FRAME_LEN:
                return None
            entries = iter(journal.parse(reply[i:i+p.FRAME_LEN]) for i in range(0, len(reply), p.FRAME_LEN))
            page = self._assemble_journal_page(request_id, after, count, lambda: next(entries, None))
            return page if page is not None and len(reply) == (1 + page[0].count) * p.FRAME_LEN else None
        replies: queue.Queue = queue.Queue(maxsize=1 + journal.PAGE_SIZE)
        with self._lock:
            if self._journal_replies is not None:
                raise RuntimeError("设备日志读取正在进行。")
            self._journal_replies = (request_id, replies)
        try:
            self._write(wire)
            deadline = time.monotonic() + timeout
            return self._assemble_journal_page(
                request_id, after, count, lambda: replies.get(timeout=max(0, deadline - time.monotonic()))
            )
        except queue.Empty:
            return None
        finally:
            with self._lock:
                self._journal_replies = None

    @contextmanager
    def upgrade_transport(self):
        replies = queue.Queue(maxsize=32)
        with self._lock:
            if self._upgrade_replies is not None:
                raise RuntimeError("固件升级已占用当前连接。")
            self._upgrade_replies = replies
        try:
            yield self._write, replies
        finally:
            with self._lock:
                self._upgrade_replies = None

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
        next_clock = 0.0
        while not self._stop.wait(self._heartbeat_s):
            if self._error is not None:
                return
            try:
                heartbeat = p.DELTA_HEARTBEAT if self._angle_pairs and self._peer_supports_pairs else p.HEARTBEAT
                self._write(heartbeat)
                now = time.monotonic()
                if self._supports_host_clock and now >= next_clock:
                    utc_ms = time.time_ns() // 1_000_000
                    if journal.MIN_UTC_MS <= utc_ms < journal.MAX_UTC_MS:
                        packet = journal.clock_frame(utc_ms)
                        self._write(packet if self.wifi_transport == "udp" else p.frame_wire(packet))
                    next_clock = now + 5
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
                if isinstance(self._io, _WifiTransport) and self._io.boot != self._samples.boot:
                    self._observe_boot(True, self._io.boot)
                before = self._splitter.angle_pair_packets
                for frame in self._splitter.feed(data, decoded_pairs=True):
                    self._dispatch(frame)
                if self._splitter.angle_pair_packets != before:
                    with self._lock:
                        self._last_angle_pair = time.monotonic()

    def _observe_boot(self, supported, boot):
        with self._lock:
            if self._samples.identify(supported, boot):
                self._close_history_http()
                self._latest.clear()
                self._motion = MotionTracker()
                self._feedback_delays.clear()
                self._zero_state.clear()
                self._magnetic.clear()
                self._encoder_versions.clear()
                self._firmware_version = None
                self._release_identity = (None, None)
                self._supports_app_ota = self._supports_host_clock = self._peer_supports_pairs = False
                self._sample_reference = object()

    def _dispatch(self, frame: bytes | p.AngleFrame) -> None:
        if isinstance(frame, bytes) and frame[:4] == b"HR\x01\x40":
            with self._lock:
                pending = self._sample_replies
            if pending is not None and int.from_bytes(frame[4:8], "little") == pending[0]:
                try:
                    pending[1].put_nowait(frame)
                except queue.Full:
                    pass
            return
        angle = frame if isinstance(frame, p.AngleFrame) else p.parse_angle(frame)
        if angle is not None:
            if self._samples.supported is None:
                # A port opened between periodic IDs can still have unlabelled USB data queued.
                return
            tagged = isinstance(self._io, _WifiTransport) and self._io.boot is not None
            if not self._samples.add(angle, tagged=tagged):
                return
            now_ns = time.perf_counter_ns()
            now = time.monotonic()
            with self._lock:
                previous = self._latest.get(angle.side)
                if previous is not None:
                    if (angle.usb_sequence - previous.frame.usb_sequence) & 0xFFFFFFFF != 1:
                        self.stats.sequence_gaps[angle.side] += 1
                    if previous._received_at_ns is not None:
                        interval_ms = (now_ns - previous._received_at_ns) / 1e6
                        if interval_ms >= 100:
                            device_delta = (angle.device_time_us - previous.frame.device_time_us) & 0xFFFFFFFF
                            self._feedback_delays[angle.side] = (
                                now_ns, interval_ms, device_delta / 1000, previous.frame.usb_sequence, angle.usb_sequence,
                            )
                self.stats.angle_frames[angle.side] += 1
                self._motion.add(angle, now)
                self._latest[angle.side] = ArmReading(
                    angle, now, _received_at_ns=now_ns, _frame_count=self.stats.angle_frames[angle.side],
                    _reference=self._sample_reference)
                listeners = self._listeners
            for callback in listeners:
                callback(angle)
            return
        profile = p.parse_motion(frame)
        if profile is not None:
            with self._lock:
                if profile.boot == self._samples.boot:
                    self._motion.update(profile, time.monotonic())
                pending = self._motion_reply
                if pending and int.from_bytes(frame[4:8], "little") == pending[0] and pending[1].empty():
                    pending[1].put_nowait(frame)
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
        magnetic = p.parse_magnetic(frame)
        if magnetic is not None:
            side, issues = magnetic
            with self._lock:
                self._magnetic[side] = (time.perf_counter_ns(), issues)
            return
        if frame[:4] in (b"BS\x01\x40", b"OR\x01\x40"):
            with self._lock:
                replies = self._upgrade_replies
            if replies is not None:
                try:
                    replies.put_nowait(frame)
                except queue.Full:
                    pass
                return
        entry = journal.parse(frame)
        if entry is not None:
            with self._lock:
                pending_journal = self._journal_replies
                if isinstance(entry, journal.JournalHeader) and entry.status == 0 and self._serial_number is None:
                    self._serial_number = entry.device_id.upper()
            if pending_journal is not None and pending_journal[0] == entry.request_id:
                try:
                    pending_journal[1].put_nowait(entry)
                except queue.Full:
                    pass
            return
        if frame[:4] == b"ID\x01\x40" and p._crc_ok(frame):
            supported = bool(frame[42] & 8)
            boot = int.from_bytes(frame[44:52], "little") if supported else None
            if isinstance(self._io, _WifiTransport) and self._io.boot is not None and boot != self._io.boot:
                return
            self._observe_boot(supported and bool(boot), boot)
            with self._lock:
                self._serial_number = frame[4:10].hex().upper()
                self._firmware_version = frame[10:42].split(b"\0", 1)[0].decode("ascii", errors="replace") or None
                self._release_identity = (
                    "rev1" if frame[43] == 1 else None,
                    {0: "stable", 1: "beta"}.get(frame[52]) if frame[43] == 1 else None,
                )
                self._peer_supports_pairs = bool(frame[42] & 1)
                self._supports_app_ota = bool(frame[42] & 2)
                self._supports_host_clock = bool(frame[42] & 4)
            return
        if frame[:4] == b"FV\x01\x40" and p._crc_ok(frame):
            versions = {}
            for side_index, side in enumerate(p.SIDES):
                joints = []
                for slot in reversed(range(p.AXES)):
                    major_offset = 6 + (side_index * p.AXES + slot) * 2
                    minor, major = frame[major_offset:major_offset + 2]
                    joints.append(f"{major}.{minor}" if frame[4 + side_index] & (1 << slot) else None)
                versions[side] = tuple(joints)
            with self._lock:
                self._encoder_versions = versions
            return
        wifi_status = wifi.parse_status(frame) or wifi.parse_scan(frame)
        if wifi_status is not None:
            request_id, result, info = wifi_status
            with self._lock:
                if request_id == 0 and result == 0 and isinstance(info, wifi.WifiStatus):
                    self._wifi_network_info = info
                wifi_replies = self._wifi_replies.get(request_id)
            if wifi_replies is not None:
                try:
                    wifi_replies.put_nowait((result, info))
                except queue.Full:
                    pass
            return
        self.stats.other_frames += 1


class _Pending:
    def __init__(self):
        self.event = threading.Event()
        self.status: Optional[p.ZeroStatus] = None
