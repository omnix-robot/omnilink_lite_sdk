import asyncio
import struct
import time
from types import SimpleNamespace

from fake_device import FakeDevice
from omnilink import protocol
from omnilink import journal
from omnilink.device import OmniLink
from omnilink.service.error_log import ErrorLog
from omnilink.service.journal_sync import sync_journal


MAC = b"\x02\x11\x22\x33\x44\x55"
EPOCH = 0x923456789ABCDEF0


def test_wireless_stall_report_keeps_both_clocks_and_packet_order(tmp_path):
    log = ErrorLog(tmp_path / "wifi.sqlite3")
    log.open()
    try:
        event = {"id": 1, "boot": "1234567890abcdef", "previous_sequence": 77, "sequence": 76,
                 "received_ns": time.perf_counter_ns(), "sent_us": 45_000, "order": "reordered",
                 "skipped": None, "host_interval_ms": 118.25, "send_interval_ms": -6.05}
        log.append_udp_stalls({"port": "192.0.2.1", "serial_number": "123ABC"}, [event])
        row = log.latest()[0]
        assert (row["code"], row["severity"]) == ("WIFI_UDP_STALL", "warning")
        assert "乱序" in row["message"]
        assert row["udp"] == {**event, "address": "192.0.2.1", "serial_number": "123ABC"}
    finally:
        log.close()


def frame(tag, layout, *values):
    payload = bytearray(64)
    payload[:4] = tag + b"\x01\x40"
    struct.pack_into(layout, payload, 4, *values)
    struct.pack_into("<H", payload, 62, protocol.crc16(payload[:62]))
    return protocol.frame_wire(payload)


class JournalSerial(FakeDevice):
    def __init__(self):
        super().__init__()
        self.incomplete = False
        self.epoch = EPOCH
        self.sequences = [3, 4]
        self.event_utc_ms = None
        self.host_utc_ms = None

    def write(self, data):
        for payload in protocol.FrameSplitter().feed(data):
            if payload[:4] != b"LQ\x01\x40":
                continue
            request_id, after, count = struct.unpack_from("<IQB", payload, 4)
            self.host_utc_ms = struct.unpack_from("<Q", payload, 18)[0]
            sequences = [sequence for sequence in self.sequences if sequence > after][:count]
            self._push(frame(b"LH", "<IBB6sQQQI", request_id, 0, len(sequences),
                             MAC, self.epoch, self.sequences[0], self.sequences[-1], 0))
            if not self.incomplete:
                for sequence in sequences:
                    timed = payload[17] and self.event_utc_ms is not None
                    self._push(frame(b"LT" if timed else b"LE", "<I6sBBQQQQHHII",
                                     request_id, MAC, 1, 1, self.event_utc_ms if timed else self.epoch,
                                     sequence, 1, 1200, 2, 1, 0, 0))
        return len(data)


def test_read_page_waits_for_all_records():
    serial = JournalSerial()
    with OmniLink(serial) as device:
        serial.incomplete = True
        assert device.read_journal(0, timeout=0.05) is None
        serial.incomplete = False
        header, events = device.read_journal(0)
        assert (header.oldest, header.newest, header.epoch) == (3, 4, EPOCH)
        assert [(entry.sequence, entry.side, entry.mask) for entry in events] == [(3, "left", 1), (4, "left", 1)]


def test_utc_event_timestamp_survives_import(tmp_path):
    serial = JournalSerial()
    serial.event_utc_ms = 1735689600123
    with OmniLink(serial) as device:
        _, events = device.read_journal(0)
        assert all(event.epoch == EPOCH and event.utc_ms == serial.event_utc_ms for event in events)
        assert journal.MIN_UTC_MS <= serial.host_utc_ms < journal.MAX_UTC_MS
    store = ErrorLog(tmp_path / "timed.sqlite3")
    store.open()
    try:
        store.append_device(events)
        event = store.latest()[0]
        assert event["timestamp"] == "2025-01-01T00:00:00.123+00:00"
        assert event["device"]["synchronized_at"] != event["timestamp"]
        assert event["device"]["uptime_us"] == 1200
    finally:
        store.close()


def test_import_resume_dedup_and_new_host(tmp_path):
    def copy(serial, path, expected):
        async def run():
            store = ErrorLog(path)
            store.open()
            with OmniLink(serial) as link:
                manager = SimpleNamespace(device=link, lock=asyncio.Lock(), mode="usb", upgrading=False,
                                          connection_changed=asyncio.Event())
                task = asyncio.create_task(sync_journal(manager, store))
                try:
                    for _ in range(80):
                        await asyncio.sleep(0.02)
                        if store.device_cursor(MAC.hex(), serial.epoch) == expected:
                            break
                    assert store.device_cursor(MAC.hex(), serial.epoch) == expected
                    return store.latest()
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    store.close()
        return asyncio.run(run())

    path = tmp_path / "primary.sqlite3"
    first = copy(JournalSerial(), path, 4)
    assert len(first) == 2
    assert first[0]["device"]["sequence"] == "0000000000000004"
    assert first[0]["mask"] == 0x40
    assert first[1]["device"]["missed_before"] == 2
    serial = JournalSerial()
    serial.sequences.append(5)
    assert len(copy(serial, path, 5)) == 3
    assert len(copy(JournalSerial(), tmp_path / "other.sqlite3", 4)) == 2
    store = ErrorLog(path)
    store.open()
    try:
        assert store.clear() == 3
        assert store.device_cursor(MAC.hex(), EPOCH) == 5
    finally:
        store.close()
    serial = JournalSerial()
    serial.sequences.extend((5, 6))
    assert len(copy(serial, path, 6)) == 1


def test_connect_wakes_journal_during_previous_link_backoff(tmp_path):
    async def run():
        store = ErrorLog(tmp_path / "reconnect.sqlite3")
        store.open()
        probed = asyncio.Event()
        loop = asyncio.get_running_loop()

        def unavailable(*args):
            loop.call_soon_threadsafe(probed.set)
            return None

        manager = SimpleNamespace(device=SimpleNamespace(read_journal=unavailable, is_open=True),
                                  lock=asyncio.Lock(), mode="wifi", upgrading=False,
                                  connection_changed=asyncio.Event())
        task = asyncio.create_task(sync_journal(manager, store))
        try:
            await asyncio.wait_for(probed.wait(), 1)
            with OmniLink(JournalSerial()) as new_device:
                async with manager.lock:
                    manager.device = new_device
                    manager.mode = "usb"
                    manager.connection_changed.set()
                for _ in range(50):
                    if store.device_cursor(MAC.hex(), EPOCH) == 4:
                        break
                    await asyncio.sleep(.02)
                assert store.device_cursor(MAC.hex(), EPOCH) == 4
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            store.close()

    asyncio.run(run())
