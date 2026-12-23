from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as connect_websocket

from .device import ArmReading
from ._local_service import DEFAULT_URL, ensure_service, feedback_port
from ._native import Feedback, NativeFeedback, library
from .motion import ANGLE_TIMEOUT, PROFILE_TIMEOUT, ScaledReader
from .protocol import ALL_AXES_MASK, AXES, SIDES, AngleFrame, MotionProfile
from .samples import validate_cursor

class ServiceError(ConnectionError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ZeroUndo:
    token: str
    mask: int


@dataclass(frozen=True)
class ZeroResult:
    active_mask: int
    valid_mask: int
    storage_flags: int
    undo: ZeroUndo | None = None


def _reverse_axis_mask(mask: int) -> int:
    # The service reports USB slots in handle-to-base order.
    return sum(((mask >> slot) & 1) << (AXES - 1 - slot) for slot in range(AXES))


def _snapshot_in_joint_order(snapshot: dict) -> dict:
    for arm in snapshot["arms"].values():
        for field in ("angles", "raw16", "angle_cdeg"):
            if field in arm:
                arm[field].reverse()
        for field in ("valid_mask", "zero_mask", "nack_mask", "bus_error_mask"):
            if field in arm:
                arm[field] = _reverse_axis_mask(arm[field])
        for issue in arm["diagnostics"]:
            issue["mask"] = _reverse_axis_mask(issue["mask"])
    return snapshot


def _reading(side: str, arm: dict, now_ns: int, transit_ns: int, reference: object) -> ArmReading | None:
    age_ms = arm.get("age_ms")
    if age_ms is None:
        return None
    frame = AngleFrame(
        side=side, usb_sequence=arm["sequence"], device_time_us=arm["device_time_us"],
        snapshot_sequence=arm.get("snapshot_sequence", 0),
        snapshot_time_us=arm["snapshot_time_us"], raw16=tuple(arm.get("raw16", [0] * 7)),
        angle_cdeg=tuple(arm.get("angle_cdeg") or [round((angle or 0) * 100) for angle in arm["angles"]]),
        zero_active_mask=arm["zero_mask"], valid_mask=arm["valid_mask"],
        storage_flags=arm.get("storage_flags", 1), nack_mask=arm.get("nack_mask", 0),
        bus_error_mask=arm.get("bus_error_mask", 0),
    )
    age_ns = round(age_ms * 1_000_000) + transit_ns
    return ArmReading(frame, time.monotonic() - age_ns / 1e9,
                      _received_at_ns=now_ns - age_ns, _reference=reference)


class Client:
    """Subscribe to the service. Closing the client releases only its subscription."""

    def __init__(self, url: str = DEFAULT_URL, *, token: str | None = None,
                 _feedback_port: int | None = None):
        address = urlsplit(url)
        if address.scheme not in ("http", "https") or not address.hostname or address.path not in ("", "/") or address.query or address.fragment:
            raise ValueError("Expected an HTTP service URL, e.g. http://127.0.0.1:8790")
        self.url = url.rstrip("/")
        scheme = "wss" if address.scheme == "https" else "ws"
        self._ws_url = urlunsplit((scheme, address.netloc, "/ws/feedback", "", ""))
        self._local = address.hostname in ("localhost", "127.0.0.1", "::1")
        self._headers = {"Authorization": "Bearer " + token} if token else {}
        self._stop = threading.Event()
        self._condition = threading.Condition()
        self._snapshot: dict | None = None
        self._snapshot_time_ns = 0
        self._scaled = ScaledReader()
        self._readings: dict[str, ArmReading | None] = {}
        self._references = {side: object() for side in SIDES}
        self.error: Exception | str | None = None
        self._native = NativeFeedback(_feedback_port) if _feedback_port is not None else None
        self._native_lock = threading.Lock()
        self._worker = None
        if self._native is None:
            self._start_feedback()

    def _start_feedback(self):
        # Native clients only need this subscription for motion metadata.
        # Leave their fixed-size OLF1 connection and its lifetime unchanged.
        if self._worker is None and not self._stop.is_set():
            self._worker = threading.Thread(target=self._receive, name="omnilink-client", daemon=True)
            self._worker.start()

    @classmethod
    def local(cls, url: str | None = None, *, serial: str | None = None, demo: bool = False,
              startup_timeout: float = 8.0) -> Client:
        """Find a connected local device service or start a service. An explicit URL pins the endpoint."""
        if not math.isfinite(startup_timeout) or startup_timeout <= 0:
            raise ValueError("startup_timeout must be positive and finite")
        try:
            library()
            url, port = ensure_service(url, timeout=startup_timeout, serial=serial, demo=demo)
            return cls(url, _feedback_port=port)
        except OSError as exc:
            raise ServiceError(str(exc)) from exc

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        if self._worker is not None:
            self._worker.join(timeout=2.0)
        if self._native is not None:
            with self._native_lock:
                self._native.close()

    def _read_binary(self, timeout_ms: int | None) -> Feedback | None:
        if self._native is None:
            raise ServiceError("Binary feedback requires Client.local()")
        with self._native_lock:
            if self._stop.is_set():
                raise ServiceError("OmniLink client is closed")
            try:
                try:
                    result = self._native.read(timeout_ms)
                except OSError:
                    # Nondefault HTTP ports can advertise a new binary port after service restart.
                    port = feedback_port(self.url)
                    if port is None:
                        raise
                    if port != self._native.port:
                        updated = NativeFeedback(port)
                        self._native.close()
                        self._native = updated
                    result = self._native.read(timeout_ms)
            except OSError as exc:
                error = ServiceError(str(exc))
                self.error = error
                raise error from exc
            self.error = None
            return result

    def read_latest(self) -> Feedback:
        """Read the service's current snapshot over local binary feedback."""
        return self._read_binary(None)

    def wait_next(self, timeout: float = 3.0) -> Feedback | None:
        """Wait for newer local feedback or a state change. Return None on timeout."""
        if not math.isfinite(timeout) or not 0 <= timeout <= 60:
            raise ValueError("timeout must be between 0 and 60 seconds")
        return self._read_binary(math.ceil(timeout * 1000))

    @property
    def is_open(self) -> bool:
        if self._native is not None:
            try:
                return self.read_latest().state == "connected"
            except ServiceError:
                return False
        with self._condition:
            return not self._stop.is_set() and self._snapshot is not None and self._snapshot["state"] == "connected"

    def _receive(self):
        while not self._stop.is_set():
            try:
                with connect_websocket(self._ws_url, additional_headers=self._headers, open_timeout=1,
                                       close_timeout=0.2, proxy=None) as socket:
                    while not self._stop.is_set():
                        try:
                            message = socket.recv(timeout=0.2)
                        except TimeoutError:
                            raise ServiceError("OmniLink service feedback timed out")
                        if not self._stop.is_set():
                            self._update(json.loads(message))
            except (OSError, WebSocketException, ValueError, KeyError, TypeError) as exc:
                with self._condition:
                    self.error = exc
                    self._snapshot = None
                    self._readings.clear()
                    self._condition.notify_all()
                self._stop.wait(0.5)

    def _update(self, snapshot: dict):
        snapshot = _snapshot_in_joint_order(snapshot)
        now = time.perf_counter_ns()
        sent = snapshot.get("host_time_ns") if self._local else None
        transit = max(0, now - sent) if sent is not None else 0
        with self._condition:
            same_session = self._snapshot and snapshot["generation"] == self._snapshot["generation"]
            readings = {}
            for side in SIDES:
                arm = snapshot["arms"][side]
                if not same_session or arm.get("reference_changed"):
                    self._references[side] = object()
                readings[side] = _reading(side, arm, now, transit, self._references[side])
            self._snapshot = snapshot
            self._snapshot_time_ns = now - transit
            self._readings = readings
            self.error = snapshot["error"]
            self._condition.notify_all()

    def _motion_data(self):
        """Caller holds _condition. Device.open pins the collector generation."""
        if self._stop.is_set():
            raise ServiceError("OmniLink client is closed")
        snapshot = self._snapshot
        if snapshot is None:
            return None, 0.0
        if hasattr(self, "_generation") and (
                snapshot["generation"] != self._generation or snapshot["state"] != "connected"):
            raise ServiceError("设备连接已变更，请重新打开设备。")
        elapsed = (time.perf_counter_ns() - self._snapshot_time_ns) / 1e9
        data = snapshot.get("motion")
        if (snapshot["state"] != "connected" or data is None
                or elapsed > ANGLE_TIMEOUT or data["age"] + elapsed >= PROFILE_TIMEOUT):
            return None, elapsed
        return data, elapsed

    def motion_profile(self, timeout: float = 0) -> MotionProfile | None:
        """Return fresh controller settings or None if unavailable by the deadline."""
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("Expected a nonnegative finite timeout")
        deadline = time.monotonic() + timeout
        with self._condition:
            self._start_feedback()
            while True:
                data, _ = self._motion_data()
                if data is not None:
                    return MotionProfile(int(data["boot"]), data["revision"], data["fine"], data["clutch_mask"])
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._condition.wait(remaining)

    def set_fine_rate(self, percent: int, *, expected: MotionProfile | None = None) -> MotionProfile:
        """Save the shared 10–100% rate. Pass the profile from the start of an edit to detect conflicts."""
        if type(percent) is not int or not 10 <= percent <= 100:
            raise ValueError("Expected an integer precision rate from 10 to 100")
        current = self.motion_profile(timeout=2.5)
        if current is None:
            raise TimeoutError("未收到精细速率和离合状态")
        if expected is not None and current != expected:
            raise ServiceError("设备设置已变化，请重新读取精细速率", 409)
        data = self._request("/api/device/motion/fine", {
            "boot": str(current.boot), "revision": current.revision, "fine": percent,
        })
        saved = MotionProfile(int(data["boot"]), data["revision"], data["fine"], data["clutch_mask"])
        if saved.boot != current.boot or saved.fine != percent:
            raise ServiceError("设备未确认精细速率，请读取设备状态")
        # The HTTP acknowledgement can precede the next feedback tick. Keep the
        # original sample totals intact until the collector publishes the change.
        if saved.revision != current.revision:
            with self._condition:
                def updated():
                    motion, _ = self._motion_data()
                    return motion is None or motion["revision"] != current.revision
                self._condition.wait_for(updated, timeout=ANGLE_TIMEOUT)
        return saved

    def enable_fine_mode(self, *, reach_ratio=1., target=None):
        """Follow the device rate while pressed, unless given a local target override."""
        with self._condition:
            self._scaled.enable_fine_mode(reach_ratio=reach_ratio, target=target)

    def set_fine_pressed(self, pressed: bool):
        """Set the momentary input. Release on key-up or loss of focus."""
        with self._condition:
            self._scaled.set_fine_pressed(pressed)

    def set_clutch_pressed(self, pressed: bool):
        """Hold this reader's virtual arms. Release rebases the next sample."""
        with self._condition:
            self._scaled.set_clutch_pressed(pressed)

    def read_scaled_joints(self, side="right", timeout=5) -> list[float]:
        """读取缩放后的输出，按 J1–J7 排列，单位为度。首次读取以当前真实角度为起点。"""
        return self.read_scaled_arms((side,), timeout=timeout)[side]

    def read_scaled_arms(self, sides=SIDES, *, timeout=5, max_age=ANGLE_TIMEOUT) -> dict[str, list[float]]:
        """Read one collector snapshot. Wait only for initial engagement, fail closed on interruptions."""
        return self._scaled_output(sides, timeout, max_age, align=False)

    def align_to_real(self, side="right", timeout=5, *, max_age=ANGLE_TIMEOUT) -> list[float]:
        """立即将本句柄该侧缩放输出对齐实测角，返回本次对齐的 J1–J7 角度（度）。请先暂停跟随。"""
        return self.align_arms_to_real((side,), timeout=timeout, max_age=max_age)[side]

    def align_arms_to_real(self, sides=SIDES, *, timeout=5, max_age=ANGLE_TIMEOUT) -> dict[str, list[float]]:
        """Align the requested arms together from a single fresh snapshot, or change neither."""
        return self._scaled_output(sides, timeout, max_age, align=True)

    def smooth_align_to_real(self, side="right", timeout=0, *, max_age=ANGLE_TIMEOUT) -> list[float]:
        """Call each tick while held. Resume read_scaled_joints on release to retain progress."""
        return self.smooth_align_arms_to_real((side,), timeout=timeout, max_age=max_age)[side]

    def smooth_align_arms_to_real(self, sides=SIDES, *, timeout=0, max_age=ANGLE_TIMEOUT) -> dict[str, list[float]]:
        """Advance a synchronized correction while held. An ordinary scaled read stops it."""
        return self._scaled_output(sides, timeout, max_age, align=False, smooth=True)

    def _scaled_output(self, sides, timeout, max_age, *, align, smooth=False):
        sides = tuple(sides)
        if not sides or any(side not in SIDES for side in sides) or len(set(sides)) != len(sides):
            raise ValueError("Expected left or right")
        if not math.isfinite(timeout) or timeout < 0 or not math.isfinite(max_age) or max_age <= 0:
            raise ValueError("Invalid timeout or max_age")
        deadline = time.monotonic() + timeout
        with self._condition:
            self._start_feedback()
            while True:
                data, elapsed = self._motion_data()
                if data is not None and all(
                    s in data["arms"] and data["arms"][s]["age"] + elapsed <= min(max_age, ANGLE_TIMEOUT)
                    for s in sides
                ):
                    break
                remaining = deadline - time.monotonic()
                if any(s in self._scaled.anchors for s in sides) or remaining <= 0:
                    if not align:
                        self._scaled.interrupt(sides)
                    raise TimeoutError("没有新鲜的倍率或完整七轴反馈，请检查设备、固件和采集服务。")
                self._condition.wait(remaining)

            try:
                return self._scaled.output(data, sides, self._references, align=align, smooth=smooth)
            except ConnectionError as exc:
                raise ServiceError(str(exc)) from exc

    def reset_scaled_joints(self, side="right"):
        """Forget this reader's anchor while disengaged. Next read starts at measured angles."""
        if side not in SIDES:
            raise ValueError("Expected left or right")
        with self._condition:
            self._scaled.forget(side)

    def get(self, side: str) -> ArmReading | None:
        if self._native is not None:
            if self._stop.is_set() or side not in SIDES:
                return None
            try:
                return self.read_latest().get(side)
            except ServiceError:
                return None
        with self._condition:
            reading = self._readings.get(side)
            return reading if not self._stop.is_set() and reading is not None else None

    def wait_for_data(self, sides=SIDES, timeout: float = 3.0):
        sides = tuple(sides)
        if any(side not in SIDES for side in sides):
            raise ValueError("Expected left or right")
        if self._native is not None:
            deadline = time.monotonic() + timeout
            snapshot = self.read_latest()
            while not all(snapshot.get(side) is not None for side in sides):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out waiting for OmniLink feedback ({', '.join(sides)})")
                snapshot = self.wait_next(min(60, remaining)) or snapshot
            return
        with self._condition:
            ready = self._condition.wait_for(
                lambda: self._stop.is_set() or all(self._readings.get(side) is not None for side in sides), timeout)
            if not ready or self._stop.is_set():
                raise TimeoutError(f"Timed out waiting for OmniLink feedback ({', '.join(sides)})")

    def _request(self, path: str, body: dict | None = None, *, timeout: float = 15):
        headers = dict(self._headers)
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        try:
            with urlopen(Request(self.url + path, data, headers), timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            try:
                detail = json.load(exc).get("detail")
            except (ValueError, AttributeError):
                detail = None
            raise ServiceError(str(detail or exc.reason), exc.code) from exc
        except (OSError, URLError) as exc:
            raise ServiceError(str(exc)) from exc

    def status(self) -> dict:
        return _snapshot_in_joint_order(self._request("/api/status"))

    def check_update(self, component: str, channel: str = "stable") -> dict:
        """Check controller, urdf, or sdk. Pass the result to install_update after confirmation."""
        if component not in ("controller", "urdf", "sdk") or channel != "stable":
            raise ValueError("Unsupported component or channel")
        firmware = "esp32" if component == "controller" else None
        path = f"/api/upgrade/{firmware}/release" if firmware else f"/api/updates/{component}"
        return {**self._request(f"{path}?channel={channel}", timeout=30), "component": component}

    def install_update(self, checked: dict) -> dict:
        """Install a confirmed release. Call firmware_update_status() to follow device jobs."""
        if checked.get("status") != "available":
            raise ValueError("Check for an available release before installing")
        component = checked["component"]
        pins = {"channel": checked["channel"], "sha256": checked["sha256"]}
        if component in ("sdk", "urdf"):
            return self._request(f"/api/updates/{component}", pins, timeout=600)
        if component != "controller":
            raise ValueError("Unsupported component")
        firmware = "esp32"
        query = urlencode({**pins, "source": "online", "generation": checked["generation"]})
        return self._request(f"/api/upgrade/{firmware}?{query}", {})

    def firmware_update_status(self) -> dict | None:
        """Return the latest controller update job."""
        return self._request("/api/upgrade")["job"]

    def read_samples(self, side: str, *, generation: int | None = None, after: int | None = None,
                     limit: int = 64) -> dict:
        """Read up to 128 ordered J1–J7 samples. Pass the returned generation and next_after to continue."""
        validate_cursor(side, generation, after, limit)
        path = f"/api/samples/{side}?limit={limit}"
        if generation is not None:
            path += f"&generation={generation}&after={after}"
        page = self._request(path)
        if hasattr(self, "_generation") and page["generation"] != self._generation:
            raise ServiceError("设备连接已变更，请重新打开设备。", 409)
        return page

    def ports(self) -> list[str]:
        return self._request("/api/ports")["ports"]

    def errors(self, limit: int = 200) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 20_000:
            raise ValueError("Expected a log limit from 1 to 20000")
        path = "/api/errors" if limit == 200 else f"/api/errors?limit={limit}"
        events = self._request(path)["events"]
        for event in events:
            event["mask"] = _reverse_axis_mask(event["mask"])
        return events

    def cartesian_pose(self, side: str, angles_deg=None) -> dict:
        """Compute the terminal link pose from supplied J1–J7 angles or live feedback."""
        if side not in SIDES:
            raise ValueError("Expected left or right")
        body = None if angles_deg is None else {"angles_deg": list(angles_deg)}
        return self._request(f"/api/kinematics/{side}", body)

    def connect_device(self, port: str) -> dict:
        return _snapshot_in_joint_order(self._request("/api/device/connect", {"port": port}))

    def connect_wifi(self, address: str) -> dict:
        """Connect the SDK service to the device's Wi-Fi IPv4 address."""
        return _snapshot_in_joint_order(self._request("/api/device/connect/wifi", {"address": address}))

    def disconnect_device(self) -> dict:
        """Disconnect the service's device for all clients. close() only releases this client."""
        return _snapshot_in_joint_order(self._request("/api/device/disconnect", {}))

    def wifi_status(self) -> dict:
        """Read the device's Wi-Fi status using its active USB connection."""
        return self._request("/api/device/wifi")

    def set_wifi_feedback_rate(self, hz: int) -> dict:
        """Select 15, 25, 40 or 50 Hz on the active Wi-Fi connection. Pass 0 for unlimited."""
        return self._request("/api/device/wifi/rate", {"hz": hz})

    def serial_number(self) -> str | None:
        """Read the connected device's stable identifier, if available."""
        return self.device_info()["serial_number"]

    def device_info(self) -> dict:
        """Read the device SN and controller and encoder firmware versions."""
        return self._request("/api/device/info")

    def scan_wifi(self) -> list[dict]:
        """Return nearby Wi-Fi networks detected by the USB-connected ESP32."""
        return self._request("/api/device/wifi/scan", {})["networks"]

    def connect_saved_wifi(self, ssid: str) -> dict:
        """Ask the USB-connected ESP32 to join a previously saved network."""
        return self._request("/api/device/wifi/saved", {"ssid": ssid})

    def configure_wifi(self, ssid: str, password: str = "") -> dict:
        """Start joining an existing network while retaining the service's USB connection."""
        return self._request("/api/device/wifi", {"ssid": ssid, "password": password})

    def _zero(self, side: str, operation: str, body: dict | None = None) -> ZeroResult:
        if side not in SIDES:
            raise ValueError("Expected left or right")
        path = "/api/zero/" + side
        if body is not None:
            mask = body["mask"]
            if not isinstance(mask, int) or not 0 < mask <= ALL_AXES_MASK:
                raise ValueError("Expected a nonzero seven-joint mask")
            body = {**body, "mask": _reverse_axis_mask(mask)}
        result = self._request(path) if body is None else self._request(f"{path}/{operation}", body)
        undo = result.get("undo")
        return ZeroResult(
            _reverse_axis_mask(result["active_mask"]),
            _reverse_axis_mask(result["valid_mask"]), result["storage_flags"],
            ZeroUndo(undo["token"], _reverse_axis_mask(undo["mask"])) if undo else None,
        )

    def query_zero(self, side: str) -> ZeroResult:
        return self._zero(side, "query")

    def zero(self, side: str, mask: int = ALL_AXES_MASK) -> ZeroResult:
        return self._zero(side, "set", {"mask": mask})

    def restore_zero(self, side: str, mask: int = ALL_AXES_MASK) -> ZeroResult:
        return self._zero(side, "restore", {"mask": mask})

    def undo_zero(self, side: str, undo: ZeroUndo) -> ZeroResult:
        return self._zero(side, "undo", {"mask": undo.mask, "undo_token": undo.token})
