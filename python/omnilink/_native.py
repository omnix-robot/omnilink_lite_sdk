"""ctypes bindings for the standalone OmniLink C library."""

import ctypes as ct
import sys
import threading
import time
import weakref
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .device import ArmReading
from .protocol import AngleFrame


@dataclass(frozen=True)
class Feedback:
    state: str
    session_id: int
    generation: int
    published_at_ns: int
    right: ArmReading | None
    left: ArmReading | None

    def get(self, side: str) -> ArmReading | None:
        if side == "right":
            return self.right
        if side == "left":
            return self.left
        raise ValueError("Expected left or right")


class _Arm(ct.Structure):
    _fields_ = [(field, ct.c_uint8) for field in
                ("present", "valid_mask", "zero_mask", "storage_flags", "nack_mask", "bus_error_mask")]
    _fields_ += [("_reserved0", ct.c_uint8 * 2)]
    _fields_ += [(field, ct.c_uint32) for field in
                 ("usb_sequence", "snapshot_sequence", "device_time_us", "snapshot_time_us")]
    _fields_ += [
        ("received_at_ns", ct.c_uint64), ("reference_id", ct.c_uint64),
        ("raw16", ct.c_uint16 * 7), ("angle_cdeg", ct.c_int16 * 7),
        ("_reserved1", ct.c_uint8 * 4),
    ]


class _Feedback(ct.Structure):
    _fields_ = [
        ("state", ct.c_uint8), ("_reserved", ct.c_uint8 * 7),
        ("session_id", ct.c_uint64), ("generation", ct.c_uint64), ("published_at_ns", ct.c_uint64),
        ("arms", _Arm * 2),
    ]


class _Pose(ct.Structure):
    _fields_ = [("position", ct.c_double * 3), ("orientation", ct.c_double * 4)]


@lru_cache(maxsize=1)
def library():
    filename = "omnilink_c.dll" if sys.platform == "win32" else "libomnilink_c.so"
    lib = ct.CDLL(str(Path(__file__).with_name(filename)))
    lib.omnilink_abi_version.argtypes = []
    lib.omnilink_abi_version.restype = ct.c_uint32
    if lib.omnilink_abi_version() != 1 or ct.sizeof(_Feedback) != 176:
        raise OSError("Incompatible OmniLink C SDK ABI")
    lib.omnilink_open.argtypes = [ct.c_uint16, ct.POINTER(ct.c_void_p)]
    lib.omnilink_open.restype = ct.c_int32
    lib.omnilink_close.argtypes = [ct.c_void_p]
    lib.omnilink_close.restype = None
    lib.omnilink_read_latest.argtypes = [ct.c_void_p, ct.POINTER(_Feedback)]
    lib.omnilink_read_latest.restype = ct.c_int32
    lib.omnilink_wait_next.argtypes = [ct.c_void_p, ct.c_uint32, ct.POINTER(_Feedback)]
    lib.omnilink_wait_next.restype = ct.c_int32
    lib.omnilink_forward_kinematics.argtypes = [ct.c_uint32, ct.POINTER(ct.c_double), ct.POINTER(_Pose)]
    lib.omnilink_forward_kinematics.restype = ct.c_int32
    return lib


def forward_pose(lib, side, angles):
    pose = _Pose()
    status = lib.omnilink_forward_kinematics(side == "left", (ct.c_double * 7)(*angles), ct.byref(pose))
    if status != 0:
        raise ValueError("Expected seven finite joint angles in degrees")
    return tuple(pose.position), tuple(pose.orientation)


class NativeFeedback:
    def __init__(self, port):
        self._library = library()
        self._client = ct.c_void_p()
        self._lock = threading.Lock()
        self._references = {}
        self.port = port
        if self._library.omnilink_open(port, ct.byref(self._client)):
            raise OSError("Could not initialize the OmniLink C SDK")
        self._close = weakref.finalize(self, self._library.omnilink_close, self._client)

    def close(self):
        with self._lock:
            self._close()

    def read(self, timeout_ms=None):
        with self._lock:
            if not self._close.alive:
                raise OSError("OmniLink client is closed")
            raw = _Feedback()
            if timeout_ms is None:
                status = self._library.omnilink_read_latest(self._client, ct.byref(raw))
            else:
                status = self._library.omnilink_wait_next(self._client, timeout_ms, ct.byref(raw))
            if status == 1:
                return None
            if status != 0:
                raise OSError("OmniLink binary feedback connection failed" if status == -1
                              else f"OmniLink binary feedback failed ({status})")
            now_ns = time.perf_counter_ns()
            now = time.monotonic()
            right, left = (
                self._reading(side, raw.arms[index], raw.session_id, now, now_ns)
                for index, side in enumerate(("right", "left"))
            )
            return Feedback(("disconnected", "connected", "reconnecting")[raw.state],
                            raw.session_id, raw.generation, raw.published_at_ns, right, left)

    def _reading(self, side, arm, session, now, now_ns):
        if not arm.present:
            return None
        key = (session, arm.reference_id)
        old_key, reference = self._references.get(side, (None, None))
        if old_key != key:
            reference = object()
            self._references[side] = (key, reference)
        frame = AngleFrame(
            side=side, usb_sequence=arm.usb_sequence, snapshot_sequence=arm.snapshot_sequence,
            device_time_us=arm.device_time_us, snapshot_time_us=arm.snapshot_time_us,
            raw16=tuple(arm.raw16), angle_cdeg=tuple(arm.angle_cdeg), zero_active_mask=arm.zero_mask,
            valid_mask=arm.valid_mask, storage_flags=arm.storage_flags, nack_mask=arm.nack_mask,
            bus_error_mask=arm.bus_error_mask,
        )
        return ArmReading(frame, now - (now_ns - arm.received_at_ns) / 1e9,
                          _received_at_ns=arm.received_at_ns, _reference=reference)
