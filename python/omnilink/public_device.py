"""Local device API. Device handles subscribe to the shared acquisition process."""
import ipaddress
import math
import time
from dataclasses import dataclass

from ._collector import ensure_collector
from .client import Client
from .protocol import SIDES


@dataclass(frozen=True)
class JointState:
    angles_deg: tuple
    valid_mask: int
    sequence: int
    device_time_us: int
    received_at_ns: int


class Device(Client):
    @staticmethod
    def discover():
        from serial.tools import list_ports
        from .device import USB_IDS
        from ._collector import lookup
        devices = [{"port": p.device, "serial_number": p.serial_number, "mode": "usb"}
                   for p in list_ports.comports() if (p.vid, p.pid) in USB_IDS]
        endpoint = lookup()
        if endpoint:
            with Client(endpoint[0], _feedback_port=endpoint[1]) as client:
                status = client.status()
                if status["state"] == "connected":
                    devices = [d for d in devices if d["port"] != status["port"]
                               and not (status["serial_number"] and d["serial_number"] == status["serial_number"])]
                    devices.insert(0, {key: status[key] for key in ("port", "serial_number", "mode")})
        return devices

    @classmethod
    def open(cls, *, port=None, address=None, serial_number=None, timeout=8):
        if sum(x is not None for x in (port, address, serial_number)) > 1:
            raise ValueError("请选择一种连接方式。")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        if address is not None:
            address = str(ipaddress.IPv4Address(address))
        if serial_number is not None:
            matches = [d for d in cls.discover() if d["serial_number"] and
                       d["serial_number"].casefold() == serial_number.casefold()]
            if len(matches) != 1:
                raise ConnectionError("未能唯一匹配设备 SN。")
            if matches[0]["mode"] == "wifi":
                address = matches[0]["port"]
            else:
                port = matches[0]["port"]
        url, feedback_port = ensure_collector(timeout=timeout)
        device = cls(url, _feedback_port=feedback_port)
        try:
            device.read_latest()  # The binary connection holds the session until close or process exit.
            opened = device._request("/api/session/open", {"port": port, "address": address})
            device._generation = opened["generation"]
            return device
        except BaseException:
            device.close()
            raise

    def read_state(self, side, timeout=5):
        if side not in SIDES or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("Expected left or right and a nonnegative finite timeout")
        deadline = time.monotonic() + timeout
        feedback = self.read_latest()
        while True:
            if feedback.state != "connected" or feedback.generation != self._generation:
                raise ConnectionError("设备连接已变更，请重新打开设备。")
            reading = feedback.get(side)
            if reading is not None and reading.age <= 0.2:
                frame = reading.frame
                return JointState(frame.angles_deg(), frame.valid_mask, frame.usb_sequence,
                                  frame.snapshot_time_us, reading._received_at_ns)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"等待 {side} 角度反馈超时。")
            feedback = self.wait_next(min(remaining, 60)) or self.read_latest()

    def read_joints(self, side="right", timeout=5):
        return list(self.read_state(side, timeout).angles_deg)
