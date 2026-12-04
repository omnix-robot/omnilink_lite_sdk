"""USB commands for configuring the ESP32's station connection."""

import ipaddress
import struct
from dataclasses import dataclass
from typing import Literal

from . import protocol as p


WIFI_QUERY = b"WQ\x01\x40"
WIFI_STATUS = b"WS\x01\x40"
WIFI_SCAN = b"WX\x01\x40"
_STATES = ("idle", "connecting", "connected", "failed")
FEEDBACK_RATES = (15, 25, 40, 50, 0)
UNLIMITED_WIRE_RATE = 0xFF


@dataclass(frozen=True)
class WifiStatus:
    state: Literal["idle", "connecting", "connected", "failed"]
    ssid: str
    address: str | None
    rssi: int | None
    radio_enabled: bool
    recovering: bool
    dhcp_failed: bool
    failed_dhcp: bool
    reason: int
    failed_reason: int
    retries: int
    mac: str | None = None
    feedback_hz: int | None = None


@dataclass(frozen=True)
class WifiNetwork:
    ssid: str
    rssi: int
    channel: int
    secure: bool
    saved: bool


@dataclass(frozen=True)
class WifiScanResult:
    index: int
    total: int
    scanning: bool
    ready: bool
    network: WifiNetwork | None


def _request(request_id: int, operation: int, payload: bytes = b"") -> bytes:
    frame = bytearray(p.FRAME_LEN)
    struct.pack_into("<4sIB", frame, 0, WIFI_QUERY, request_id, operation)
    frame[9:9 + len(payload)] = payload
    struct.pack_into("<H", frame, 62, p.crc16(frame[:62]))
    return p.frame_wire(frame)


def request_status(request_id: int) -> bytes:
    return _request(request_id, 0)


def request_scan(request_id: int) -> bytes:
    return _request(request_id, 3)


def request_scan_result(request_id: int, index: int) -> bytes:
    return _request(request_id, 4, bytes([index]))


def request_saved(request_id: int, ssid: str) -> bytes:
    if not isinstance(ssid, str):
        raise ValueError("网络名称必须为文本")
    name = ssid.encode("utf-8")
    if not 1 <= len(name) <= 32 or b"\0" in name:
        raise ValueError("网络名称须为 1 至 32 字节")
    return _request(request_id, 5, bytes([len(name)]) + name)


def parse_scan(frame: bytes) -> tuple[int, int, WifiScanResult] | None:
    if frame[:4] != WIFI_SCAN or not p._crc_ok(frame):
        return None
    request_id, result, index, total, flags, rssi, channel, _, length = struct.unpack_from("<IBBBBbBBB", frame, 4)
    if not request_id or result > 4 or total > 20 or length > 32:
        return None
    network = None
    if flags & 4:
        ssid = frame[16:16 + length].decode("utf-8", errors="replace")
        network = WifiNetwork(ssid, rssi, channel, bool(flags & 8), bool(flags & 16))
    return request_id, result, WifiScanResult(index, total, bool(flags & 1), bool(flags & 2), network)


def request_credentials(request_id: int, ssid: str, password: str) -> bytes:
    if not isinstance(ssid, str) or not isinstance(password, str):
        raise ValueError("网络名称和密码必须为文本")
    try:
        name, key = ssid.encode("utf-8"), password.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("网络名称和密码须可编码为 UTF-8") from None
    if not 1 <= len(name) <= 32 or b"\0" in name:
        raise ValueError("网络名称须为 1 至 32 字节")
    if (key and not 8 <= len(key) <= 63) or b"\0" in key:
        raise ValueError("密码须为 8 至 63 字节，开放网络可留空")
    credentials = name + key
    return (_request(request_id, 1, bytes([len(name), len(key)]) + credentials[:51])
            + _request(request_id, 2, credentials[51:]))


def parse_status(frame: bytes) -> tuple[int, int, WifiStatus] | None:
    if frame[:4] != WIFI_STATUS or not p._crc_ok(frame):
        return None
    request_id, result, state, flags, rssi, reason, retries = struct.unpack_from("<IBBBbBB", frame, 4)
    ssid_length = frame[18]
    if result > 4 or state >= len(_STATES) or ssid_length > 32:
        return None
    address = ipaddress.IPv4Address(frame[14:18])
    status = WifiStatus(
        state=_STATES[state],
        ssid=frame[19:19 + ssid_length].decode("utf-8", errors="replace"),
        address=str(address) if state == 2 and int(address) else None,
        rssi=rssi if state == 2 else None,
        radio_enabled=bool(flags & 1),
        recovering=bool(flags & 2),
        dhcp_failed=bool(flags & 4),
        failed_dhcp=bool(flags & 8),
        reason=reason,
        failed_reason=frame[51],
        retries=retries,
        mac=frame[52:58].hex(":").upper() if any(frame[52:58]) else None,
        feedback_hz=0 if frame[58] == UNLIMITED_WIRE_RATE else (frame[58] or None),
    )
    return request_id, result, status
