import asyncio
import math
import secrets
import time

from omnilink.device import OmniLink, find_ports
from omnilink._selection import select, usb_devices, with_active
from omnilink.errors import LinkError, SDKTimeoutError, ZeroCommandError
from omnilink.protocol import ZERO_UNDO_AVAILABLE, ZERO_UNDO_SUPPORTED
from omnilink.samples import SampleHistoryError
from omnilink.wifi_protocol import WifiNetwork, WifiStatus


SIDES = ("left", "right")
DEMO_PORT = "DEMO"
DEMO_BASE = {
    "left": (-12.84, 34.57, -8.62, 71.24, -15.36, 22.08, 4.91),
    "right": (14.21, -31.48, 10.35, 68.72, 17.04, -20.12, 5.63),
}


class ZeroWriteUnconfirmed(RuntimeError):
    pass


class DeviceManager:
    def __init__(self, demo: bool, on_frame=None):
        self.demo = demo
        self.mode = "demo" if demo else "usb"
        self.on_frame = on_frame
        self.port = DEMO_PORT if demo else None
        self.device = None
        self.lock = asyncio.Lock()
        self.connection_changed = asyncio.Event()
        self.wifi_scan_lock = asyncio.Lock()
        self._wifi_feedback_rate: int | None = None
        self._wifi_rate_pending = False
        self.started = time.monotonic()
        self.demo_offsets = {side: [None] * 7 for side in SIDES}
        self.demo_revisions = dict.fromkeys(SIDES, 0)
        self.unknown_zero = set()
        self.zero_undo = {}
        self.demo_previous_offsets = {}
        self.reconnect = False
        self.upgrading = False
        self.sdk_restarting = False
        self.last_error = None
        self._idle_generation = 0
        self.usb_port_present: bool | None = None

    def ports(self):
        return [DEMO_PORT] if self.demo else find_ports()

    @property
    def generation(self):
        device = self.device
        return device.sample_generation if device is not None else self._idle_generation

    @property
    def serial_number(self) -> str | None:
        device = self.device
        return device.serial_number if device is not None and device.is_open else None

    def device_info(self) -> dict:
        device = self.device
        if device is None or not device.is_open:
            return {"serial_number": None, "firmware_version": None, "encoder_versions": {},
                    "firmware_target": None, "firmware_channel": None}
        version, encoders = device.firmware_versions()
        target, channel = device.firmware_release_identity()
        return {"serial_number": device.serial_number, "firmware_version": version, "encoder_versions": encoders,
                "firmware_target": target, "firmware_channel": channel}

    async def read_samples(self, side, generation=None, after=None, limit=64, *, start_latest=False):
        device = self.device
        if self.upgrading or device is None or not device.is_open:
            raise SampleHistoryError(503, "Sample history requires a connected device")
        try:
            result = await asyncio.to_thread(device.read_samples, side, generation, after, limit,
                                             start_latest=start_latest)
        finally:
            if self.device is not device or self.upgrading or not device.is_open:
                raise SampleHistoryError(409, "Device connection changed while reading samples")
        return result

    def discover(self):
        devices = [] if self.demo else usb_devices()
        if self.demo or (self.device and self.device.is_open):
            return with_active(devices, self.port, self.serial_number, self.mode)
        return devices

    async def attach(self, port=None, address=None, serial_number=None):
        """Subscribe to the active device or open a unique match. Never replace it."""
        if serial_number is None:
            port, address = select(port, address, None, self.discover)
        else:
            port, address = await asyncio.to_thread(select, port, address, serial_number, self.discover)
        target = address or port
        mode = "wifi" if address else "usb"
        if not target and not self.port:
            ports = await asyncio.to_thread(self.ports)
            if len(ports) != 1:
                raise ConnectionError(f"请选择 USB 设备。可用串口：{ports}")
            target = ports[0]
        await self.connect(target, mode=mode, attach=True)
        return self.generation

    async def connect(self, port: str, *, mode="usb", reconnect=False, after_upgrade=False, attach=False):
        async with self.lock:
            if self.upgrading and not after_upgrade:
                if reconnect:
                    return
                raise ValueError("设备升级中，请等待升级完成。")
            if attach:
                if self.port:
                    if port and (port != self.port or (not self.demo and mode != self.mode)):
                        raise ConnectionError("正在采集另一台设备，请先关闭该设备会话。")
                    if not self.demo and not (self.device and self.device.is_open):
                        raise ConnectionError("设备正在重连。")
                    return
                if not port:
                    raise ConnectionError("设备连接已变更，请重新打开设备。")
            if reconnect and (not self.reconnect or self.port != port or (not self.demo and self.mode != mode)):
                return
            if self.port == port and (self.demo or (self.mode == mode and self.device and self.device.is_open)):
                return
            if self.demo and (port != DEMO_PORT or mode == "wifi"):
                raise ValueError("演示模式仅提供模拟串口。")
            # Keep the existing USB connection until the wireless endpoint returns angles.
            wifi_device = await asyncio.to_thread(OmniLink.open_wifi, port) if mode == "wifi" else None
            if wifi_device is not None and reconnect and self._wifi_feedback_rate is not None:
                try:
                    await asyncio.to_thread(wifi_device.set_wifi_feedback_rate, self._wifi_feedback_rate)
                except OSError:
                    pass
            await self._close()
            self.port = None
            self.reconnect = False
            try:
                if not self.demo:
                    self.device = wifi_device if wifi_device is not None else await asyncio.to_thread(OmniLink.open, port)
                    if self.on_frame is not None:
                        self.device.add_listener(self.on_frame)
            except Exception:
                if reconnect:
                    self.port = port
                    self.reconnect = True
                raise
            self.port = port
            self.mode = "demo" if self.demo else mode
            self.usb_port_present = True if self.mode == "usb" else None
            if not reconnect:
                self._wifi_feedback_rate = None
            self._idle_generation = self.generation if self.device is not None else self._idle_generation + 1
            self.connection_changed.set()
            self.last_error = None

    async def disconnect(self):
        async with self.lock:
            if self.upgrading:
                raise ValueError("设备升级中，请等待升级完成。")
            await self._close()
            self.reconnect = False
            self.port = None
            self.usb_port_present = None
            self.mode = "demo" if self.demo else "usb"
            self.last_error = None

    async def wifi_status(self) -> WifiStatus:
        async with self.lock:
            if self.mode == "wifi" and self.device is not None and self.device.is_open:
                info = self.device.wifi_network_info()
                if info is None:
                    raise ConnectionError("正在等待设备上报 Wi-Fi 状态")
                return info
            return await asyncio.to_thread(self._usb_for_wifi().wifi_status)

    async def configure_wifi(self, ssid: str, password: str) -> WifiStatus:
        async with self.lock:
            return await asyncio.to_thread(self._usb_for_wifi().configure_wifi, ssid, password)

    async def set_wifi_feedback_rate(self, hz: int) -> WifiStatus:
        async with self.lock:
            if self.mode != "wifi" or self.device is None or not self.device.is_open:
                raise ConnectionError("请先建立 Wi-Fi 数据连接")
            self._wifi_rate_pending = True
            try:
                status = await asyncio.to_thread(self.device.set_wifi_feedback_rate, hz)
            finally:
                self._wifi_rate_pending = False
            self._wifi_feedback_rate = hz
            return status

    async def connect_saved_wifi(self, ssid: str) -> WifiStatus:
        async with self.lock:
            return await asyncio.to_thread(self._usb_for_wifi().connect_saved_wifi, ssid)

    async def scan_wifi(self) -> list[WifiNetwork]:
        async with self.wifi_scan_lock:
            async with self.lock:
                device = self._usb_for_wifi()
                await asyncio.to_thread(device.start_wifi_scan)
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline:
                await asyncio.sleep(0.25)
                async with self.lock:
                    if device is not self._usb_for_wifi():
                        raise ConnectionError("扫描期间设备已切换")
                    result = await asyncio.to_thread(device.wifi_scan_result, 0)
                    if result.scanning:
                        continue
                    if not result.ready:
                        raise RuntimeError("设备扫描 Wi-Fi 失败")
                    networks = [result.network] if result.network and result.network.ssid else []
                    for index in range(1, result.total):
                        entry = await asyncio.to_thread(device.wifi_scan_result, index)
                        if entry.scanning or not entry.ready or entry.total != result.total:
                            raise RuntimeError("设备 Wi-Fi 扫描结果已变化，请刷新")
                        if entry.network and entry.network.ssid:
                            networks.append(entry.network)
                    strongest = {}
                    for network in sorted(networks, key=lambda item: item.rssi, reverse=True):
                        strongest.setdefault((network.ssid, network.secure), network)
                    return list(strongest.values())
            raise TimeoutError("等待设备扫描 Wi-Fi 超时")

    def _usb_for_wifi(self) -> OmniLink:
        if self.upgrading:
            raise RuntimeError("设备升级中，请等待升级完成")
        if self.mode != "usb" or self.device is None or not self.device.is_open:
            raise ConnectionError("请先通过 USB 连接设备")
        return self.device

    async def _close(self):
        device, self.device = self.device, None
        self.connection_changed.set()
        self.zero_undo.clear()
        self.demo_previous_offsets.clear()
        if device is not None:
            await asyncio.to_thread(device.close)

    async def maintain(self):
        while True:
            await asyncio.sleep(1)
            if self.demo:
                continue
            async with self.lock:
                if self.upgrading:
                    continue
                if self.device is not None and not self.device.is_open:
                    self.last_error = str(self.device.error or "设备连接已断开")
                    self.reconnect = True
                    await self._close()
                port = self.port if self.reconnect else None
                mode = self.mode
            if port is None:
                continue
            try:
                if mode == "usb":
                    present = port in await asyncio.to_thread(self.ports)
                    if self.reconnect and self.port == port and self.mode == mode:
                        self.usb_port_present = present
                    if not present:
                        continue
                await self.connect(port, mode=mode, reconnect=True)
            except Exception as exc:
                if self.reconnect and self.port == port:
                    self.last_error = str(exc)

    def _demo_angles(self, side: str, elapsed: float):
        phase = 0 if side == "left" else 1.1
        return [
            base + amplitude * math.sin(elapsed * (0.48 + axis * 0.13) + axis * 0.7 + phase)
            + 0.28 * amplitude * math.sin(elapsed * 1.8 + axis + phase)
            for axis, (base, amplitude) in enumerate(zip(DEMO_BASE[side], (17, 15, 9, 8, 12, 9, 7)))
        ]

    def _demo_zero_info(self, side: str):
        return {
            "active_mask": sum(1 << axis for axis, value in enumerate(self.demo_offsets[side]) if value is not None),
            "valid_mask": 127,
            "storage_flags": 3 if any(value is not None for value in self.demo_offsets[side]) else 1,
        }

    async def set_fine_rate(self, percent: int, boot: int, revision: int):
        async with self.lock:
            device = self.device
            if self.upgrading or device is None or not device.is_open:
                raise ConnectionError("请连接设备并等待升级结束")
            return await asyncio.to_thread(device.set_fine_rate, percent, boot, revision)

    async def zero(self, side: str, operation: str, mask: int, undo_token: str | None = None):
        async with self.lock:
            if self.upgrading:
                raise ValueError("设备升级中，请等待升级完成。")
            if not self.port or (not self.demo and (self.device is None or not self.device.is_open)):
                raise ValueError("请先连接设备。")
            if self.demo:
                if operation == "undo":
                    self._require_undo(side, mask, undo_token, self.demo_revisions[side])
                    self.demo_offsets[side] = self.demo_previous_offsets.pop(side)
                    self.demo_revisions[side] += 1
                    self.zero_undo.pop(side, None)
                elif operation != "query":
                    self.demo_previous_offsets[side] = self.demo_offsets[side].copy()
                    angles = self._demo_angles(side, time.monotonic() - self.started)
                    for axis in range(7):
                        if mask & (1 << axis):
                            self.demo_offsets[side][axis] = angles[axis] if operation == "set" else None
                    self.demo_revisions[side] += 1
                    self._record_undo(side, mask, self.demo_revisions[side], "demo")
                return {**self._demo_zero_info(side), "undo": self._public_undo(side)}

            key = (self.port, side)
            if operation != "query" and key in self.unknown_zero:
                raise ValueError("上一条写入的结果待确认。请先查询零位。")
            result = await asyncio.to_thread(self.device.query_zero, side)
            if not result.ok:
                raise ZeroCommandError(result)
            self._validate_undo(side, result)
            if operation != "query":
                before = result
                if operation == "undo":
                    self._require_undo(side, mask, undo_token, before._revision)
                    write = self.device.undo_zero
                else:
                    write = self.device.zero if operation == "set" else self.device.restore_zero
                try:
                    result = await asyncio.to_thread(write, side, mask)
                except (SDKTimeoutError, LinkError) as exc:
                    self.unknown_zero.add(key)
                    raise ZeroWriteUnconfirmed("设备未确认写入结果。请先查询零位再操作。") from exc
                if operation == "undo":
                    self.zero_undo.pop(side, None)
                elif result._revision != before._revision:
                    self.zero_undo.pop(side, None)
                    undo_flags = ZERO_UNDO_SUPPORTED | ZERO_UNDO_AVAILABLE
                    if result.storage_flags & undo_flags == undo_flags:
                        self._record_undo(side, mask, result._revision, "firmware")
            self.unknown_zero.discard(key)
            return {
                "active_mask": result.active_mask, "valid_mask": result.valid_mask,
                "storage_flags": result.storage_flags, "undo": self._public_undo(side),
            }

    def _public_undo(self, side):
        undo = self.zero_undo.get(side)
        return {"token": undo["token"], "mask": undo["mask"]} if undo else None

    def _validate_undo(self, side, status):
        undo = self.zero_undo.get(side)
        if undo and (undo["revision"] != status._revision or (
            undo["method"] == "firmware" and not status.storage_flags & ZERO_UNDO_AVAILABLE
        )):
            self.zero_undo.pop(side, None)

    def _record_undo(self, side, mask, revision, method):
        self.zero_undo[side] = {"token": secrets.token_urlsafe(24), "mask": mask, "revision": revision, "method": method}

    def _require_undo(self, side, mask, token, revision):
        undo = self.zero_undo.get(side)
        if not undo or undo["token"] != token or undo["mask"] != mask or undo["revision"] != revision:
            raise ValueError("零位已变更或没有可撤销的设置，请重新查询。")
        return undo

    def snapshot(self, reference_revisions=None):
        now = time.monotonic()
        generation = self.generation
        pair_packets, pair_wire_bytes, pair_active = self.device.angle_pair_stats() if self.device is not None else (0, 0, False)
        elapsed = now - self.started
        state = "disconnected"
        if self.port and (self.demo or (self.device and self.device.is_open)):
            state = "connected"
        elif self.port:
            state = "reconnecting"
        arms = {}
        for side in SIDES:
            revision = None
            if self.demo and state == "connected":
                angles = self._demo_angles(side, elapsed)
                zero = self._demo_zero_info(side)
                arms[side] = {
                    "angles": [
                        round((angle - (offset or 0) + 180) % 360 - 180, 2)
                        for angle, offset in zip(angles, self.demo_offsets[side])
                    ],
                    "valid_mask": 127, "zero_mask": zero["active_mask"],
                    "sequence": int(elapsed * 25), "device_time_us": int(elapsed * 1e6) & 0xFFFFFFFF,
                    "snapshot_time_us": int(elapsed * 1e6) & 0xFFFFFFFF, "age_ms": 0, "gap_events": 0,
                    "diagnostics": [],
                }
                revision = self.demo_revisions[side]
            elif self.device is not None and state == "connected":
                reading, issues = self.device.get_with_diagnostics(side)
                data = {
                    "angles": [None] * 7, "valid_mask": 0, "age_ms": None,
                    "received_frames": self.device.stats.angle_frames[side],
                    "gap_events": self.device.stats.sequence_gaps[side],
                    "diagnostics": [{"code": item.code.value, "message": item.message, "mask": item.axis_mask} for item in issues],
                }
                if reading is not None:
                    frame = reading.frame
                    revision = frame._zero_revision
                    if reading._frame_count is not None:
                        data["received_frames"] = reading._frame_count
                    data.update(angles=frame.angles_deg(), valid_mask=frame.valid_mask,
                                zero_mask=frame.zero_active_mask,
                                sequence=frame.usb_sequence, device_time_us=frame.device_time_us,
                                snapshot_time_us=frame.snapshot_time_us, snapshot_sequence=frame.snapshot_sequence,
                                raw16=frame.raw16, angle_cdeg=frame.angle_cdeg, storage_flags=frame.storage_flags,
                                nack_mask=frame.nack_mask, bus_error_mask=frame.bus_error_mask,
                                age_ms=round(reading.age * 1000, 3))
                arms[side] = data
            else:
                arms[side] = {"angles": [None] * 7, "valid_mask": 0, "age_ms": None, "gap_events": 0, "diagnostics": []}
            if reference_revisions is not None and revision is not None:
                reference = (generation, revision)
                arms[side]["reference_changed"] = reference_revisions.get(side, reference) != reference
                reference_revisions[side] = reference
        wifi_device = self.device if self.mode == "wifi" and state == "connected" else None
        wifi_info = wifi_device.wifi_network_info() if wifi_device and not self._wifi_rate_pending else None
        udp = wifi_device.wifi_datagram_diagnostics() if wifi_device else None
        return {
            "mode": self.mode, "state": state, "port": self.port,
            "error": self.last_error, "generation": generation, "arms": arms, "upgrading": self.upgrading,
            **self.device_info(),
            "app_ota_supported": self.device.supports_app_ota if self.device is not None else False,
            "wifi_transport": self.device.wifi_transport if self.device is not None else None,
            "wifi_feedback_hz": wifi_info.feedback_hz if wifi_info is not None else None,
            "wifi_udp_stalls_1h": udp["stalls_1h"] if udp else None,
            "angle_pair_packets": pair_packets, "angle_pair_wire_bytes": pair_wire_bytes,
            "angle_pair_active": pair_active,
            "time_ms": round(now * 1000), "host_time_ns": time.perf_counter_ns(), "rate_hz": 25,
        }
