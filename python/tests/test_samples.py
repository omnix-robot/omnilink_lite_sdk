import asyncio
import concurrent.futures
import http.client
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from fake_device import FakeDevice, angle_payload
from omnilink import protocol as p
from omnilink import samples
from omnilink.client import Client
from omnilink.device import OmniLink, _WifiTransport
from omnilink.service.device import DeviceManager
from omnilink.service.binary_feedback import BinaryFeedback


def raw(seq, side="left"):
    return angle_payload(side, seq & samples.UINT32, list(range(7)), valid=1, nack=2)


def identity(boot):
    frame = bytearray(b"ID\x01\x40" + bytes(60))
    frame[42] = 8
    struct.pack_into("<Q", frame, 44, boot)
    struct.pack_into("<H", frame, 62, p.crc16(frame[:62]))
    return bytes(frame)


def device_reply(wire, *, oldest=1, newest=24, boot=8):
    assert p._crc_ok(wire)
    request_id, arm, count, start, expected = struct.unpack_from("<IBB2xIQ", wire, 4)
    status = 3 if boot != expected else 1 if start < oldest else 0
    data = b"" if status else b"".join(raw(seq, p.SIDES[arm]) for seq in range(start, min(start + count, newest + 1)))
    header = bytearray(64)
    struct.pack_into("<4sIBBBxIQIIHH", header, 0, b"HR\x01\x40", request_id, arm, status, len(data) // 64,
                     start, boot, oldest, newest, 256, newest - oldest + 1)
    struct.pack_into("<H", header, 62, p.crc16(header[:62]))
    return bytes(header) + data


class HistorySerial(FakeDevice):
    def __init__(self):
        super().__init__(identify=False)

    def write(self, wire):
        if wire.endswith(b"\0") and p.cobs_decode(wire[:-1]).startswith(b"HQ"):
            self._push(p.frame_wire(device_reply(p.cobs_decode(wire[:-1]))))
        return len(wire)


def test_j2_continuous_angles_reach_live_feedback_and_chart_samples():
    with OmniLink(HistorySerial(), heartbeat_s=10) as device:
        device._dispatch(identity(8))
        expected = {
            "left": (17999, 18000, 18001),
            "right": (-17999, -18000, -18001),
        }
        for side, trajectory in expected.items():
            for seq, angle in enumerate(trajectory, 1):
                wrapped = (angle + 18000) % 36000 - 18000
                joints = (0, 0, 0, 0, 0, wrapped, 0)
                packet = angle_payload(side, seq, joints, extended_mask=0x20 if angle != wrapped else 0)
                device._dispatch(packet)
                assert device.get(side).frame.angles_deg()[5] == angle / 100
            result = device.read_samples(side)
            assert [sample["angle_cdeg"][1] for sample in result["samples"]] == list(trajectory)


def test_usb_recovers_ordered_pages_and_delayed_frame_cannot_rewind_latest():
    with OmniLink(HistorySerial(), heartbeat_s=10) as device:
        device._dispatch(raw(600))
        assert device.get("left") is None
        device._dispatch(identity(8))
        device._dispatch(raw(1))
        device._dispatch(raw(24))
        device._dispatch(raw(7))
        seen = []
        device.add_listener(seen.append)
        result = device.read_samples("left")
        assert [frame["sequence"] for frame in result["samples"]] == list(range(1, 25))
        assert result["missing"] == 0 and result["next_after"] == 24
        assert 0 < result["generation"] < 2**52
        assert result["samples"][0]["angle_cdeg"] == tuple(reversed(range(7)))
        assert result["samples"][0]["valid_mask"] == 64 and result["samples"][0]["nack_mask"] == 32
        assert not seen and device.get("left").frame.usb_sequence == 24
        assert device.read_samples("left", result["generation"], 23)["samples"] == result["samples"][-1:]
        device._dispatch(identity(9))
        device._dispatch(raw(0))
        assert device.get("left").frame.usb_sequence == 0
        with pytest.raises(samples.SampleHistoryError) as error:
            device.read_samples("left", result["generation"], 23)
        assert error.value.status == 409


def test_wifi_control_response_expired_then_resume_at_device_floor():
    class OfflineWifi(FakeDevice, _WifiTransport):
        pass

    transport = OfflineWifi(identify=False)
    with OmniLink(transport) as device:
        device._dispatch(identity(8))
        device._dispatch(raw(2))
        device._dispatch(raw(24))
        def wifi_control(path, wire, response_limit, timeout):
            assert path == "/history" and timeout <= 0.6
            reply = device_reply(p.cobs_decode(wire[:-1]), oldest=16)
            assert len(reply) <= response_limit
            return 200, reply
        with patch.object(device, "_wifi_control", wifi_control):
            result = device.read_samples("left")
        assert [f["sequence"] for f in result["samples"]] == [2, *range(16, 25)]
        assert result["missing"] == 13


def test_wrap_eviction_and_invalid_cursor():
    history = samples.SampleHistory()
    def fetch(*args):
        pytest.fail(f"Unexpected recovery {args}")
    for seq in range(0xFFFFFFFA, 0x100000003):
        history.add(p.parse_angle(raw(seq)))
    first = history.read("left", None, None, 6, fetch)
    second = history.read("left", first["generation"], first["next_after"], 3, fetch)
    assert [f["sequence"] for f in second["samples"]] == [0, 1, 2]
    assert second["next_after"] == 0x100000002 and second["missing"] == 0
    for i in range(3, samples.WINDOW + 5):
        history.add(p.parse_angle(raw(i)))
    page = history.read("left", second["generation"], second["next_after"], 2, fetch)
    assert page["missing"] == 2 and [r["sequence"] for r in page["samples"]] == [5, 6]
    with pytest.raises(samples.SampleHistoryError) as err:
        history.read("left", first["generation"], 2**50, 2, fetch)
    assert err.value.status == 422


def test_concurrent_readers_share_one_backfill_and_event_loop_receives_live_frames():
    history = samples.SampleHistory()
    history.identify(True, 8)
    for n in (1, 3):
        history.add(p.parse_angle(raw(n)))
    started, finish = threading.Event(), threading.Event()
    requests = []
    def fetch(side, start, count, boot, timeout):
        requests.append(start)
        started.set()
        assert finish.wait(1)
        return 1, [p.parse_angle(raw(2))]
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        first = pool.submit(history.read, "left", None, None, 3, fetch)
        assert started.wait(1)
        second = pool.submit(history.read, "left", None, None, 3, fetch)
        assert history.add(p.parse_angle(raw(4)))
        finish.set()
        assert first.result(2) == second.result(2)
    assert requests == [2]


def test_invalid_reply_crc_and_errors_preserve_cursor():
    query = p.cobs_decode(samples.request(5, "left", 2, 1, 8)[:-1])
    damaged = bytearray(device_reply(query))
    damaged[-1] ^= 0xff
    with pytest.raises(samples.SampleHistoryError) as err:
        samples.decode_page(damaged, 5, "left", 2, 1, 8)
    assert err.value.status == 502
    history = samples.SampleHistory()
    history.identify(False, None)
    for n in (1, 3):
        history.add(p.parse_angle(raw(n)))
    with pytest.raises(samples.SampleHistoryError) as err:
        history.read("left", None, None, 3, None)
    assert err.value.status == 501
    history.identify(True, 8)
    def timeout(*_args):
        raise samples.SampleHistoryError(504, "timeout")
    with pytest.raises(samples.SampleHistoryError) as err:
        history.read("left", None, None, 3, timeout)
    assert err.value.status == 504
    def verified(*_args):
        return 1, [p.parse_angle(raw(2))]
    assert history.read("left", None, None, 3, verified)["missing"] == 0


def test_old_boot_slots_cannot_be_rewritten_by_unidentified_late_packets():
    first = p.parse_angle(raw(1))
    history = samples.SampleHistory()
    history.identify(True, 8)
    history.add(first)
    history.add(p.parse_angle(raw(3)))
    for seq in (1, 2):
        assert not history.add(p.parse_angle(angle_payload("left", seq, [1234] * 7)))
    fetched = []
    def verified(side, start, count, boot, timeout):
        fetched.append((start, count, boot))
        return 1, [p.parse_angle(raw(2))]
    page = history.read("left", None, None, 3, verified)
    assert fetched == [(2, 1, 8)]
    assert all(frame["angle_cdeg"] == tuple(reversed(range(7))) for frame in page["samples"])


def test_udp_reboot_before_identity_and_reordered_datagrams_over_loopback():
    def packet(boot, seq, *frames):
        return struct.pack("<4sQIQ", b"OLU2", boot, seq, seq * 6000) + b"".join(map(p.frame_wire, frames))
    def wait_for(device, seq):
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            reading = device.get("left")
            if reading and reading.frame.usb_sequence == seq:
                return reading
            time.sleep(0.005)
        pytest.fail(f"Missing sample {seq}")

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as peer:
        peer.bind(("127.0.0.1", 0))
        transport = _WifiTransport("127.0.0.1")
        transport._socket.connect(peer.getsockname())
        target = transport._socket.getsockname()
        with OmniLink(transport, heartbeat_s=10) as device:
            peer.sendto(packet(8, 501, identity(8), raw(501)), target)
            previous = wait_for(device, 501)
            cursor = device.read_samples("left")["generation"]
            manager = DeviceManager(False)
            manager.device, manager.port, manager.mode = device, "127.0.0.1", "wifi"
            binary = BinaryFeedback(manager)
            binary._publish()
            reference = binary.references["left"][1]
            assert manager.snapshot()["generation"] == binary.identity[0] == cursor
            peer.sendto(packet(9, 1, raw(1)), target)
            assert wait_for(device, 1).reference_changed_since(previous)
            binary._publish()
            assert binary.references["left"][1] != reference
            assert manager.snapshot()["generation"] == binary.identity[0] != cursor
            with pytest.raises(samples.SampleHistoryError) as err:
                device.read_samples("left", cursor, 501)
            assert err.value.status == 409
            peer.sendto(packet(8, 502, identity(8), raw(502)), target)
            peer.sendto(packet(9, 3, identity(8), raw(3)), target)
            peer.sendto(p.frame_wire(raw(100)), target)
            peer.sendto(packet(9, 2, raw(2)), target)
            peer.sendto(packet(9, 4, identity(9), raw(4)), target)
            wait_for(device, 4)
            recovered = device.read_samples("left")
            assert [f["sequence"] for f in recovered["samples"]] == [1, 2, 3, 4]
            assert recovered["generation"] != cursor and transport.boot == 9


def test_client_and_manager_use_same_cursor_contract():
    manager = DeviceManager(False)
    client = object.__new__(Client)
    with patch.object(client, "_request", side_effect=lambda path: path):
        assert client.read_samples("right", limit=3) == "/api/samples/right?limit=3"
        assert client.read_samples("right", generation=123, after=44) == "/api/samples/right?limit=64&generation=123&after=44"
    with pytest.raises(samples.SampleHistoryError) as err:
        asyncio.run(manager.read_samples("right"))
    assert err.value.status == 503


def test_datagram_stall_pairs_are_wrap_aware_and_expire_after_an_hour():
    transport = _WifiTransport("127.0.0.1")
    start = time.perf_counter_ns()
    try:
        for boot, seq, sent_us, offset_ms in [
            (8, 0xFFFFFFFF, 10_000, 0), (8, 0, 16_000, 100), (8, 3, 34_000, 220),
            (8, 2, 28_000, 350), (8, 2, 28_000, 500), (9, 0, 200, 750),
        ]:
            transport._record_datagram(boot, seq, sent_us, start + offset_ms * 1_000_000)
        with patch("omnilink.device.time.perf_counter_ns", return_value=start + 750_000_000):
            stats = transport.diagnostics(0)
            assert stats["stalls_1h"] == 4 and not transport.diagnostics(None)["events"]
            assert [(e["order"], e["skipped"], e["send_interval_ms"]) for e in stats["events"]] == [
                ("in_order", 0, 6), ("forward_gap", 2, 18), ("reordered", None, -6), ("duplicate", None, 0),
            ]
            assert [e["host_interval_ms"] for e in stats["events"]] == [100, 120, 130, 150]
            assert [e["id"] for e in transport.diagnostics(2)["events"]] == [3, 4]
            assert stats["events"][0]["boot"] != stats["boot"]
        with patch("omnilink.device.time.perf_counter_ns", return_value=start + 3_600_220_000_000):
            assert transport.diagnostics(None)["stalls_1h"] == 2
    finally:
        transport.close()


def test_wifi_history_reuses_one_connection_and_recovers_an_expired_socket():
    requests = []
    class HistoryHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            assert self.path == "/history"
            query = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(self.client_address)
            if len(requests) == 3:
                # The persistent TCP session was lost before this read was acknowledged.
                self.close_connection = True
                return
            body = device_reply(query)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), HistoryHandler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            connection_type = http.client.HTTPConnection
            def local_connection(address, port, *, timeout):
                assert (address, port) == ("127.0.0.1", 9001)
                return connection_type(*httpd.server_address, timeout=timeout)
            with patch("http.client.HTTPConnection", side_effect=local_connection), \
                    OmniLink(_WifiTransport("127.0.0.1"), heartbeat_s=10) as device:
                device._dispatch(identity(8))
                for start in (1, 2, 3):
                    _, frames = device._read_sample_page("left", start, 1, 8, .6)
                    assert [f.usb_sequence for f in frames] == [start]
                assert len(requests) == 4
                assert requests[0] == requests[1] == requests[2] != requests[3]
                checked_in = device._history_http
                device._dispatch(identity(9))
                assert checked_in.sock is None and device._history_http is None
        finally:
            httpd.shutdown()
            worker.join(2)


def test_switching_from_preview_gets_unwrapped_tail_without_repair():
    history = samples.SampleHistory()
    history.identify(True, 42)
    history.add(p.parse_angle(raw(0xFFFFFFFD)))
    history.add(p.parse_angle(raw(1)))
    tail = history.read("left", None, None, 64, None, start_latest=True)
    assert not tail["samples"] and tail["missing"] == 0
    assert tail["next_after"] == 2**32 + 1
    history.add(p.parse_angle(raw(2)))
    page = history.read("left", tail["generation"], tail["next_after"], 64, None)
    assert [sample["sequence"] for sample in page["samples"]] == [2]
