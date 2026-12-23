"""Shared controller setting across service, WebSocket control, and USB."""
import asyncio
import struct
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from fake_device import FakeDevice
from omnilink import MotionProfile, ServiceError, protocol as p
from omnilink.device import OmniLink, _WifiTransport
from omnilink.service.binary_feedback import BinaryFeedback
from omnilink.service.device import DeviceManager
from test_motion import BOOT, device, publish, status


def answer(packet, *, result=0, fine=None, boot=BOOT):
    assert packet[:4] == b"MC\x02\x40" and p._crc_ok(packet)
    assert packet[8] == 1 and packet[13] == 0
    assert struct.unpack_from("<IQ", packet, 16) == (1, BOOT)
    frame = bytearray(status(2, packet[10] if fine is None else fine, boot, clutch=1))
    frame[4:8], frame[9] = packet[4:8], result
    struct.pack_into("<H", frame, 62, p.crc16(frame[:62]))
    return bytes(frame)


@pytest.fixture
def source():
    with OmniLink(FakeDevice(identify=False), heartbeat_s=10) as link:
        link._observe_boot(True, BOOT)
        link._dispatch(status())
        yield link


@pytest.mark.parametrize("value", [10, 30, 100])
def test_usb_service_and_public_api(source, device, value, monkeypatch):
    manager = DeviceManager(False)
    manager.device = source
    publish(device, source.motion_snapshot())
    original = device.motion_profile()
    writes = []

    def write(wire):
        packet, = p.FrameSplitter().feed(wire)
        writes.append(packet)
        source._io._push(p.frame_wire(status()) + p.frame_wire(answer(packet)))

    def request(path, body):
        assert path == "/api/device/motion/fine"
        assert body == dict(boot=str(BOOT), revision=1, fine=value)
        asyncio.run(manager.set_fine_rate(value, BOOT, 1))
        snapshot = source.motion_snapshot()
        publish(device, snapshot)
        return snapshot

    monkeypatch.setattr(source._io, "write", write)
    monkeypatch.setattr(device, "_request", request)
    saved = device.set_fine_rate(value, expected=original)
    assert saved == device.motion_profile() == MotionProfile(BOOT, 2, value, 1)
    with pytest.raises(ServiceError):
        device.set_fine_rate(44, expected=original)
    assert len(writes) == 1


@pytest.mark.parametrize("value", [0, 9, 101, 300, 30.5, 30., True, "30", None])
def test_reject_out_of_range_or_non_integer(device, value):
    with pytest.raises(ValueError):
        device.set_fine_rate(value)
    with pytest.raises(ValueError):
        p.fine_rate_command(1, value, BOOT, 1)


@pytest.mark.parametrize("result", [1, 2, 3])
def test_rejection_refreshes_profile_without_replaying(source, monkeypatch, result):
    def write(wire):
        packet, = p.FrameSplitter().feed(wire)
        source._io._push(p.frame_wire(answer(packet, result=result, fine=55)))
    send = Mock(side_effect=write)
    monkeypatch.setattr(source._io, "write", send)
    with pytest.raises(RuntimeError):
        source.set_fine_rate(40, BOOT, 1)
    assert source.motion_snapshot()["fine"] == 55
    with pytest.raises(RuntimeError):
        source.set_fine_rate(40, BOOT, 1)
    send.assert_called_once()


def test_broadcast_is_not_confirmation_and_timeout_does_not_replay(source, monkeypatch):
    send = Mock(side_effect=lambda wire: source._dispatch(status(2, 80)))
    monkeypatch.setattr(source._io, "write", send)
    with pytest.raises(TimeoutError):
        source.set_fine_rate(80, BOOT, 1, timeout=.01)
    send.assert_called_once()
    assert source.motion_snapshot()["fine"] == 80


def test_wifi_raw_control_and_crc(monkeypatch):
    transport = Mock(spec=_WifiTransport, address="192.168.0.21", boot=BOOT, in_waiting=4096)
    transport.read.side_effect = FakeDevice(identify=False).read
    ws = Mock()
    connect = Mock(return_value=nullcontext(ws))
    monkeypatch.setattr("omnilink.device.connect_websocket", connect)
    with OmniLink(transport, heartbeat_s=10) as source:
        source._observe_boot(True, BOOT)
        source._dispatch(status())
        ws.recv.return_value = status()[:-2] + b"\0\0"
        with pytest.raises(TimeoutError):
            source.set_fine_rate(65, BOOT, 1)
        ws.recv.side_effect = lambda timeout: answer(ws.send.call_args.args[0])
        assert source.set_fine_rate(65, BOOT, 1).fine == 65
        assert source.motion_snapshot()["fine"] == 65
        assert connect.call_args.args[0] == "ws://192.168.0.21:9001/ws/workbench"
        assert ws.send.call_count == 2


def test_native_write(source, monkeypatch):
    async def run():
        manager = DeviceManager(False)
        manager.device = source
        server = BinaryFeedback(manager)
        reader = asyncio.StreamReader()
        reader.feed_data(struct.pack("<QIB", BOOT, 1, 64))
        return await server._control_request(reader, 11)

    send = Mock(return_value=MotionProfile(BOOT, 2, 64))
    monkeypatch.setattr(source, "set_fine_rate", send)
    assert asyncio.run(run()) == struct.pack("<4sBBH", b"OLC1", 0, 0, 8)
    send.assert_called_once_with(64, BOOT, 1)
