"""OmniLink Lite Windows USB reader. Requires only Python's standard library."""
import binascii
import ctypes
import os
import re
import struct
import subprocess
import threading
import time
from ctypes import wintypes


def _find_port():
    # Query present USB devices once, when opening the connection.
    query = (
        "Get-CimInstance Win32_SerialPort | Where-Object {"
        " $_.PNPDeviceID -match '^USB\\\\VID_303A&PID_(1001|4001)' "
        "} | ForEach-Object { $_.DeviceID }"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", query],
                            capture_output=True, check=True, timeout=10, text=True)
    ports = result.stdout.split()
    if not ports:
        raise ConnectionError("没有发现主臂，请检查 USB 连接。")
    if len(ports) != 1:
        raise ConnectionError(f"找到多个设备 {ports}，请用 Device.open(port=...) 指定串口。")
    return ports[0]


def _configure_serial(stream):
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
    # Win32 DCB has a fixed 28-byte layout. Let Windows fill its bit fields.
    dcb = ctypes.create_string_buffer(28)
    struct.pack_into("<I", dcb, 0, ctypes.sizeof(dcb))
    options = "baud=921600 parity=n data=8 stop=1 dtr=off rts=off octs=off odsr=off xon=off"
    timeouts = (wintypes.DWORD * 5)(1, 0, 5, 0, 500)
    if not (kernel.GetCommState(handle, dcb)
            and kernel.BuildCommDCBW(options, dcb)
            and kernel.SetCommState(handle, dcb)
            and kernel.SetCommTimeouts(handle, timeouts)
            and kernel.PurgeComm(handle, 8)):  # PURGE_RXCLEAR
        raise ctypes.WinError(ctypes.get_last_error())


def _angles(packet):
    if len(packet) != 65:  # COBS-encoded 64-byte angle frame
        return None
    frame = bytearray()
    start = 0
    while start < len(packet):
        end = start + packet[start]
        if end > len(packet):
            return None
        frame.extend(packet[start + 1:end])
        if end < len(packet):
            frame.append(0)
        start = end
    if frame[:2] != b"\x5a\xa5" or frame[2] not in (3, 4) or frame[3] != 64:
        return None
    side_id = frame[2] - 3
    if int.from_bytes(frame[20:24], "little") != side_id:
        return None
    if binascii.crc_hqx(frame[:62], 0xFFFF) != int.from_bytes(frame[62:], "little"):
        return None
    values = struct.unpack_from("<7h", frame, 42)
    if any(v < -18000 or v >= 18000 for v in values):
        return None
    values = tuple(
        value + (36000 if value < 0 else -36000) if frame[60] & (1 << slot) else value
        for slot, value in enumerate(values)
    )
    if any(v < -32768 or v > 32767 for v in values):
        return None
    # USB slots run from handle to base. Public joint order is J1 through J7.
    joints = tuple(values[i] / 100 if frame[57] & (1 << i) else None for i in reversed(range(7)))
    return ("left" if side_id else "right"), joints


class Device:
    @classmethod
    def open(cls, port=None):
        """Discover one controller or explicitly select e.g. port='COM13'."""
        if os.name != "nt":
            raise OSError("此便携版支持 Windows USB。")
        port = port if port is not None else _find_port()
        if not isinstance(port, str) or not re.fullmatch(r"COM[1-9][0-9]*", port, re.I):
            raise ValueError("请指定有效的 COM 串口名。")
        stream = open("\\\\.\\{}".format(port), "r+b", buffering=0)
        try:
            _configure_serial(stream)
            return cls(stream)
        except BaseException:
            stream.close()
            raise

    def __init__(self, stream):
        self._stream = stream
        self._condition = threading.Condition()
        self._stop = threading.Event()
        self._error = None
        self._latest = {}
        self._thread = threading.Thread(target=self._receive, name="OmniLink USB", daemon=True)
        self._thread.start()

    def _receive(self):
        partial = b""
        heartbeat = 0
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= heartbeat:
                    self._stream.write(b"\0")
                    heartbeat = now + 0.5
                block = self._stream.read(4096)
                if not block:
                    continue
                packets = (partial + block).split(b"\0")
                partial = packets.pop()
                if len(partial) > 65:
                    partial = b""
                updates = {}
                for packet in packets:
                    decoded = _angles(packet)
                    if decoded is not None:
                        side, joints = decoded
                        updates[side] = time.monotonic(), joints
                if updates:
                    with self._condition:
                        self._latest.update(updates)
                        self._condition.notify_all()
        except OSError as exc:
            with self._condition:
                self._error = exc
                self._condition.notify_all()

    def read_joints(self, side="right", timeout=5):
        """Return the latest seven angles in degrees. Invalid joints are None."""
        if side not in ("left", "right"):
            raise ValueError("side 应为 'left' 或 'right'。")
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                if self._stop.is_set():
                    raise ConnectionError("USB 连接已关闭。")
                if self._error is not None:
                    raise ConnectionError("USB 通信中断。") from self._error
                sample = self._latest.get(side)
                now = time.monotonic()
                if sample and now - sample[0] <= 0.2:
                    return list(sample[1])
                if now >= deadline:
                    raise TimeoutError(f"未收到 {side} 的最新角度。")
                self._condition.wait(deadline - now)

    def close(self):
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        self._thread.join()
        self._stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def read_right_joints():
    """Convenience for existing single-read scripts."""
    with Device.open() as device:
        return device.read_joints("right")
