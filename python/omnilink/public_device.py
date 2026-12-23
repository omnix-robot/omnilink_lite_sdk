"""Local device API. Device handles subscribe to the shared acquisition process."""
import math
import time
from dataclasses import dataclass

from ._collector import ensure_collector
from .client import Client
from ._selection import select, usb_devices, with_active
from .protocol import SIDES


@dataclass(frozen=True)
class JointState:
    angles_deg: tuple
    valid_mask: int
    sequence: int
    device_time_us: int
    received_at_ns: int
    snapshot_sequence: int = 0
    sent_at_us: int | None = None

    @property
    def snapshot_time_us(self):
        """Sample time. The original JointState.device_time_us has always meant sample time."""
        return self.device_time_us


class Device(Client):
    @staticmethod
    def discover():
        from ._collector import lookup
        devices = usb_devices()
        endpoint = lookup()
        if endpoint:
            with Client(endpoint[0], _feedback_port=endpoint[1]) as client:
                status = client.status()
                if status["state"] == "connected":
                    return with_active(devices, status["port"], status["serial_number"], status["mode"])
        return devices

    @classmethod
    def open(cls, *, port=None, address=None, serial_number=None, timeout=8):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be positive and finite")
        port, address = select(port, address, serial_number, cls.discover)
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

    def _states(self, sides, timeout):
        if any(side not in SIDES for side in sides) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("Expected left or right and a nonnegative finite timeout")
        deadline = time.monotonic() + timeout
        feedback = self.read_latest()
        while True:
            if feedback.state != "connected" or feedback.generation != self._generation:
                raise ConnectionError("设备连接已变更，请重新打开设备。")
            readings = {side: feedback.get(side) for side in sides}
            if all(r is not None and r.age <= 0.2 for r in readings.values()):
                return {s: JointState(r.frame.angles_deg(), r.frame.valid_mask, r.frame.usb_sequence,
                                      r.frame.snapshot_time_us, r._received_at_ns,
                                      getattr(r.frame, "snapshot_sequence", 0),
                                      getattr(r.frame, "device_time_us", None))
                        for s, r in readings.items()}
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"等待 {', '.join(sides)} 角度反馈超时。")
            updated = self.wait_next(min(remaining, 60))
            if updated is not None:
                feedback = updated
            elif time.monotonic() >= deadline:
                raise TimeoutError(f"等待 {', '.join(sides)} 角度反馈超时。")

    def read_state(self, side, timeout=5):
        return self._states((side,), timeout)[side]

    def read_states(self, timeout=5):
        """Both measured arms from one snapshot. Each retains its own sample clock."""
        return self._states(SIDES, timeout)

    def read_joints(self, side="right", timeout=5):
        return list(self.read_state(side, timeout).angles_deg)

    def read_arms(self, timeout=5):
        """Measured J1–J7 in degrees, with None for each invalid axis."""
        return {s: list(state.angles_deg) for s, state in self.read_states(timeout).items()}
