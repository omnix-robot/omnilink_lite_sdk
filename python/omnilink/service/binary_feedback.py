"""Request/reply feedback over a persistent IPv4 loopback connection."""

import asyncio
import ipaddress
import secrets
import struct
import time
from contextlib import suppress

from omnilink.errors import ZeroCommandError
from omnilink.protocol import SIDES
from omnilink.samples import SampleHistoryError
from .device import ZeroWriteUnconfirmed
from .motion import MotionSession


_REQUEST = struct.Struct("<4sBI")
_HEADER = struct.Struct("<4sBBHQQQ")
_ARM = struct.Struct("<6B2x4I2Q7H7h4x")
_SIZE = _HEADER.size + len(SIDES) * _ARM.size
_MAX_WAIT_MS = 60_000
_WIFI_QUERY, _WIFI_CONFIGURE = 2, 3
_SERIAL_NUMBER_QUERY = 4
_CONNECT_USB, _CONNECT_WIFI, _DISCONNECT, _ZERO = range(5, 9)
_WIFI_HEADER = struct.Struct("<4sBBH")
_WIFI_STATUS = struct.Struct("<BBhHHH32s16s")
_WIFI_STATES = {"idle": 0, "connecting": 1, "connected": 2, "failed": 3}
_SERIAL_NUMBER = struct.Struct("<4sBBH32s")
_ZERO_REQUEST = struct.Struct("<BBB32s")
_ZERO_RESULT = struct.Struct("<BBBB32s")
_ZERO_OPERATIONS = ("query", "set", "restore", "undo")
_READ_SAMPLES = 9
_SAMPLE_QUERY = struct.Struct("<BHQq")
_SAMPLE_HEADER = struct.Struct("<4sBBHQqQH6x")
_SAMPLE = struct.Struct("<4I7H7h5B3x")
_SAMPLE_ERRORS = {409: 5, 422: 2, 501: 6, 502: 7, 503: 3, 504: 1}
_MOTION = 10
_SET_FINE_RATE = 11
_ATTACH, _DISCOVER, _READER, _SAVE_PROFILE = range(12, 16)
_SELECTOR = struct.Struct("<BH")  # auto, USB, Wi-Fi, serial number + UTF-8 byte count
_DEVICE = struct.Struct("<B256s64s")
_READER_REQUEST = struct.Struct("<BBdd")  # command, key or side, reach ratio, local target (0 = device)
_SAVED_PROFILE = struct.Struct("<QIBB")
_FINE_RATE_REQUEST = struct.Struct("<QIB")  # boot, expected revision, integer percent
_MOTION_QUERY = struct.Struct("<BBB")  # side mask, align, previously engaged mask
_MOTION_RESULT = struct.Struct("<QI2B2x14d")  # boot, revision, fine %, clutch, padded to 16, then right and left J1-J7


def _joint_mask(mask):
    return sum((mask >> slot & 1) << (6 - slot) for slot in range(7))


class BinaryFeedback:
    def __init__(self, manager):
        self.manager = manager
        self.server = None
        self.clients = {}
        self.session = secrets.randbits(64)
        self.identity = None
        self.packet = None
        self.changed = asyncio.Event()
        self.references = {}

    @property
    def port(self):
        return self.server.sockets[0].getsockname()[1]

    async def start(self, port):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", port)

    async def close(self):
        self.server.close()
        clients = tuple(self.clients)
        for task in clients:
            task.cancel()
        await asyncio.gather(*clients, return_exceptions=True)
        await self.server.wait_closed()

    async def tick(self):
        """Refresh demo samples, device state and stale readings."""
        loop = asyncio.get_running_loop()
        next_tick = loop.time()
        while True:
            self.refresh()
            if self.manager.demo:
                elapsed = time.monotonic() - self.manager.started
                next_tick = loop.time() + 0.04 - elapsed % 0.04 + 0.001
            else:
                next_tick = max(next_tick + 0.04, loop.time())
            await asyncio.sleep(max(0, next_tick - loop.time()))

    def refresh(self):
        if self.clients:
            self._publish()

    def _publish(self):
        manager = self.manager
        device = manager.device
        generation = manager.generation
        state = 0
        if manager.port:
            state = 1 if manager.demo or (device is not None and device.is_open) else 2

        records = []
        keys = []
        now = time.perf_counter_ns()
        demo = manager.snapshot() if state == 1 and manager.demo else None
        for side in SIDES:
            record = None
            if demo is not None:
                arm = demo["arms"][side]
                sequence = arm["sequence"]
                revision = manager.demo_revisions[side]
                keys.append((sequence, revision))
                stamp = (sequence * 40_000) & 0xFFFFFFFF
                record = (1, 127, _joint_mask(arm["zero_mask"]), manager._demo_zero_info(side)["storage_flags"],
                          0, 0, sequence & 0xFFFFFFFF, sequence & 0xFFFFFFFF, stamp, stamp, now,
                          *([0] * 7), *(round(value * 100) for value in reversed(arm["angles"])))
            else:
                reading = device.get(side) if state == 1 else None
                if reading is not None and reading.age <= 0.2:
                    frame = reading.frame
                    revision = frame._zero_revision
                    received = reading._received_at_ns
                    if received is None:
                        received = now - round(reading.age * 1e9)
                    keys.append((received, revision))
                    record = (1, _joint_mask(frame.valid_mask), _joint_mask(frame.zero_active_mask),
                              frame.storage_flags, _joint_mask(frame.nack_mask), _joint_mask(frame.bus_error_mask),
                              frame.usb_sequence, frame.snapshot_sequence, frame.device_time_us,
                              frame.snapshot_time_us, received, *reversed(frame.raw16), *reversed(frame.angle_cdeg))
                else:
                    keys.append(None)
            records.append((record, revision if record is not None else None))

        # A boot change can occur on the reader thread between arm reads.
        # Never label data from a new generation with the old generation.
        if manager.generation != generation:
            generation = manager.generation
            keys = [None] * len(SIDES)
            records = [(None, None)] * len(SIDES)
        identity = (generation, state, *keys)
        if identity == self.identity:
            return
        arms = []
        for side, (record, revision) in zip(SIDES, records):
            if record is None:
                arms.append(bytes(_ARM.size))
                continue
            # An opaque reference identity survives skipped samples without exposing a firmware revision.
            old_identity, token = self.references.get(side, (None, 0))
            reference = (generation, revision)
            if reference != old_identity:
                token += 1
                self.references[side] = (reference, token)
            arms.append(_ARM.pack(*record[:11], token, *record[11:]))
        self.packet = _HEADER.pack(b"OLF1", 0, state, _SIZE, self.session,
                                   generation, time.perf_counter_ns()) + b"".join(arms)
        self.identity = identity
        self.changed.set()
        self.changed = asyncio.Event()

    async def _serve(self, reader, writer):
        task = asyncio.current_task()
        self.clients[task] = writer
        previous = None
        motion = MotionSession(self.manager)
        try:
            while True:
                magic, operation, timeout = _REQUEST.unpack(await reader.readexactly(_REQUEST.size))
                if magic != b"OLQ1" or timeout > _MAX_WAIT_MS:
                    break
                if operation in (_WIFI_QUERY, _WIFI_CONFIGURE) and timeout == 0:
                    writer.write(await self._wifi_request(reader, operation))
                    await asyncio.wait_for(writer.drain(), timeout=1)
                    continue
                if operation == _SERIAL_NUMBER_QUERY and timeout == 0:
                    serial_number = (self.manager.serial_number or "").encode("ascii")
                    writer.write(_SERIAL_NUMBER.pack(b"OLS1", 0, 0, _SERIAL_NUMBER.size, serial_number))
                    await asyncio.wait_for(writer.drain(), timeout=1)
                    continue
                if _ATTACH <= operation <= _SAVE_PROFILE and timeout == 0:
                    writer.write(await self._local_request(reader, operation, motion))
                    await asyncio.wait_for(writer.drain(), timeout=1)
                    continue
                if (_CONNECT_USB <= operation <= _ZERO or operation == _SET_FINE_RATE) and timeout == 0:
                    writer.write(await self._control_request(reader, operation))
                    await asyncio.wait_for(writer.drain(), timeout=1)
                    continue
                if operation == _READ_SAMPLES and timeout == 0:
                    writer.write(await self._read_samples(reader))
                    await asyncio.wait_for(writer.drain(), timeout=1)
                    continue
                if operation == _MOTION:
                    request = await asyncio.wait_for(reader.readexactly(_MOTION_QUERY.size), 1)
                    writer.write(await self._wait_motion(motion, request, timeout))
                    await asyncio.wait_for(writer.drain(), timeout=1)
                    continue
                if operation > 1:
                    break
                self._publish()
                deadline = asyncio.get_running_loop().time() + timeout / 1000
                if operation:
                    # Ignore the initial empty snapshot. Subsequent state changes are observable.
                    if previous is None and all(key is None for key in self.identity[2:]):
                        previous = self.identity
                    while self.identity == previous:
                        remaining = deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            break
                        try:
                            await asyncio.wait_for(self.changed.wait(), remaining)
                        except asyncio.TimeoutError:
                            break
                if operation and self.identity == previous:
                    writer.write(_HEADER.pack(b"OLF1", 1, 0, _HEADER.size, 0, 0, 0))
                else:
                    writer.write(self.packet)
                    previous = self.identity
                await asyncio.wait_for(writer.drain(), timeout=1)
        except (asyncio.IncompleteReadError, OSError, asyncio.TimeoutError):
            pass
        finally:
            self.clients.pop(task)
            writer.close()
            with suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), timeout=1)

    async def _wait_motion(self, motion, request, timeout_ms):
        # Wait only for initial engagement. Never retry or conceal a stale active arm.
        mask, _, engaged = _MOTION_QUERY.unpack(request)
        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            reply = self._motion_request(motion, request)
            remaining = deadline - time.monotonic()
            if reply[4] != 1 or mask & engaged or remaining <= 0:
                return reply
            # Profile-only changes need not publish a new OLF1 packet.
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.changed.wait(), min(remaining, .02))

    @staticmethod
    def _motion_request(motion, request):
        payload = b""
        try:
            result = motion.query(*_MOTION_QUERY.unpack(request))
        except TimeoutError:
            status = 1
        except ValueError:
            status = 2
        except ConnectionError:
            status = 3 if motion.generation is not None else 4
        else:
            status = 0
            p = result["profile"]
            arms = result["arms"]
            payload = _MOTION_RESULT.pack(int(p["boot"]), p["revision"], p["fine"], p["clutch_mask"],
                                          *(q for side in SIDES for q in arms.get(side, (0,) * 7)))
        return _WIFI_HEADER.pack(b"OLC1", status, 0, _WIFI_HEADER.size + len(payload)) + payload

    async def _read_samples(self, reader):
        side, limit, generation, after = _SAMPLE_QUERY.unpack(
            await asyncio.wait_for(reader.readexactly(_SAMPLE_QUERY.size), timeout=1)
        )
        status = 2
        if side < len(SIDES) and 1 <= limit <= 128 and after >= -1 and (0 < generation < 2**63 or (
                generation == 0 and after == -1)):
            try:
                page = await self.manager.read_samples(SIDES[side], generation or None,
                                                       after if generation else None, limit)
            except SampleHistoryError as exc:
                status = _SAMPLE_ERRORS.get(exc.status, 4)
            else:
                records = page["samples"]
                payload = b"".join(_SAMPLE.pack(
                    record["sequence"], record["device_time_us"], record["snapshot_sequence"], record["snapshot_time_us"],
                    *record["raw16"], *record["angle_cdeg"], record["valid_mask"], record["zero_mask"],
                    record["nack_mask"], record["bus_error_mask"], record["storage_flags"],
                ) for record in records)
                return _SAMPLE_HEADER.pack(b"OLH1", 0, side, _SAMPLE_HEADER.size + len(payload),
                                           page["generation"], page["next_after"], page["missing"], len(records)) + payload
        return _SAMPLE_HEADER.pack(b"OLH1", status, side, _SAMPLE_HEADER.size, 0, -1, 0, 0)

    async def _local_request(self, reader, operation, motion):
        """Extensions for local Device handles. Legacy OLF1 and motion replies stay unchanged."""
        async def read(layout):
            return layout.unpack(await asyncio.wait_for(reader.readexactly(layout.size), 1))

        status, payload = 0, b""
        try:
            if operation == _ATTACH:
                kind, size = await read(_SELECTOR)
                name = (await asyncio.wait_for(reader.readexactly(size), 1)).decode()
                if kind > 3 or size > 256 or bool(kind) != bool(size) or motion.generation is not None:
                    raise ValueError("Invalid device selector")
                args = {("port", "address", "serial_number")[kind - 1]: name} if kind else {}
                motion.generation = await self.manager.attach(**args)
                payload = struct.pack("<QQ", self.session, motion.generation)
            elif operation == _DISCOVER:
                records = []
                for item in await asyncio.to_thread(self.manager.discover):
                    mode = {"usb": 1, "wifi": 2, "demo": 4}[item["mode"]]
                    port, serial = item["port"].encode(), (item["serial_number"] or "").encode()
                    if len(records) >= 128 or len(port) > 256 or len(serial) > 64:
                        raise RuntimeError("Discovery response exceeds wire limits")
                    records.append(_DEVICE.pack(mode, port, serial))
                payload = b"".join(records)
            elif operation == _READER:
                motion.configure(*await read(_READER_REQUEST))
            elif operation == _SAVE_PROFILE:
                boot, revision, percent = await read(_FINE_RATE_REQUEST)
                if not boot or not revision or not 10 <= percent <= 100:
                    raise ValueError("Invalid precision rate request")
                motion.check_generation()
                profile = await self.manager.set_fine_rate(percent, boot, revision)
                payload = _SAVED_PROFILE.pack(profile.boot, profile.revision, profile.fine, profile.clutch_mask)
        except TimeoutError:
            status = 1
        except ValueError:
            status = 2
        except OSError:
            status = 3
        except RuntimeError:
            status = 4
        return _WIFI_HEADER.pack(b"OLC1", status, 0, _WIFI_HEADER.size + len(payload)) + payload

    async def _control_request(self, reader, operation):
        payload = b""
        status = 0
        try:
            if operation == _SET_FINE_RATE:
                boot, revision, percent = _FINE_RATE_REQUEST.unpack(
                    await asyncio.wait_for(reader.readexactly(_FINE_RATE_REQUEST.size), 1)
                )
                if not boot or not revision or not 10 <= percent <= 100:
                    raise ValueError("Invalid precision rate request")
                await self.manager.set_fine_rate(percent, boot, revision)
            elif operation == _ZERO:
                side, op, mask, token = _ZERO_REQUEST.unpack(
                    await asyncio.wait_for(reader.readexactly(_ZERO_REQUEST.size), 1)
                )
                if side >= len(SIDES) or op >= len(_ZERO_OPERATIONS) or mask > 127 or (op == 0) != (mask == 0):
                    raise ValueError("Invalid zero command")
                undo_token = token.rstrip(b"\0").decode("ascii") if op == 3 else None
                state = await self.manager.zero(SIDES[side], _ZERO_OPERATIONS[op], _joint_mask(mask), undo_token)
                undo = state["undo"]
                payload = _ZERO_RESULT.pack(
                    _joint_mask(state["active_mask"]), _joint_mask(state["valid_mask"]),
                    state["storage_flags"], _joint_mask(undo["mask"]) if undo else 0,
                    undo["token"].encode("ascii") if undo else b"",
                )
            elif operation == _DISCONNECT:
                await self.manager.disconnect()
            else:
                size = int.from_bytes(await asyncio.wait_for(reader.readexactly(2), 1), "little")
                if not 1 <= size <= 256:
                    raise ValueError("Invalid address length")
                target = (await asyncio.wait_for(reader.readexactly(size), 1)).decode("utf-8")
                if "\0" in target:
                    raise ValueError("Invalid device address")
                if operation == _CONNECT_WIFI:
                    await self.manager.connect(str(ipaddress.IPv4Address(target)), mode="wifi")
                else:
                    await self.manager.connect(target, mode="usb")
        except (TimeoutError, ZeroWriteUnconfirmed):
            status = 1
        except (ValueError, ZeroCommandError, RuntimeError):
            status = 4
        except OSError:
            status = 3
        return _WIFI_HEADER.pack(b"OLC1", status, 0, _WIFI_HEADER.size + len(payload)) + payload

    async def _wifi_request(self, reader, operation):
        # Keep provisioning on the same loopback listener as the feedback API.
        # The manager serializes changes with other device commands.
        credentials = None
        if operation == _WIFI_CONFIGURE:
            ssid_size, password_size = await asyncio.wait_for(reader.readexactly(2), 1)
            credentials = await asyncio.wait_for(reader.readexactly(ssid_size + password_size), 1)

        try:
            if credentials is None:
                status = await self.manager.wifi_status()
            else:
                ssid = credentials[:ssid_size].decode("utf-8")
                password = credentials[ssid_size:].decode("utf-8")
                status = await self.manager.configure_wifi(ssid, password)
        except TimeoutError:
            result = 1
        except ValueError:
            result = 2
        except ConnectionError:
            result = 3
        except RuntimeError:
            result = 4
        else:
            flags = (
                int(status.radio_enabled)
                | int(status.recovering) << 1
                | int(status.dhcp_failed) << 2
                | int(status.failed_dhcp) << 3
                | int(status.rssi is not None) << 4
            )
            ssid = status.ssid.encode("utf-8")[:32].decode("utf-8", errors="ignore").encode("utf-8")
            payload = _WIFI_STATUS.pack(
                _WIFI_STATES[status.state], flags, status.rssi or 0,
                status.reason, status.failed_reason, status.retries, ssid,
                (status.address or "").encode("ascii"),
            )
            return _WIFI_HEADER.pack(b"OLW1", 0, 0, _WIFI_HEADER.size + len(payload)) + payload
        return _WIFI_HEADER.pack(b"OLW1", result, 0, _WIFI_HEADER.size)
