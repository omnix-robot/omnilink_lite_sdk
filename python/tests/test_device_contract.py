"""Local selectors and failure semantics. Never enumerate or open real devices."""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from omnilink import Device
from omnilink._selection import select, with_active
from omnilink.service.binary_feedback import BinaryFeedback
from omnilink.service.device import DeviceManager
from omnilink.service.motion import MotionSession


def test_discovery_merges_active_and_matches_exactly_one_serial():
    a = dict(port="A", serial_number="abc", mode="usb")
    b = dict(port="B", serial_number="DEF", mode="usb")
    entries = with_active([a, b], "192.0.2.1", "ABC", "wifi")
    assert entries == [dict(port="192.0.2.1", serial_number="ABC", mode="wifi"), b]
    assert select(None, None, "abc", lambda: entries) == (None, "192.0.2.1")
    assert select(None, None, "def", lambda: entries) == ("B", None)
    for sn in ("unknown", "AbC"):
        with pytest.raises(ConnectionError):
            select(None, None, sn, lambda: [a, *entries])


@pytest.mark.parametrize("kwargs", [{"port": " "}, {"address": "224.1.2.3"}, {"address": "0.0.0.0"},
                                    {"serial_number": ""}, {"port": "A", "serial_number": "abc"}])
def test_invalid_selector_does_not_start_collector(kwargs):
    with patch("omnilink.public_device.ensure_collector") as start:
        with pytest.raises(ValueError):
            Device.open(**kwargs)
        start.assert_not_called()


def test_attach_only_selects_a_unique_idle_port_and_never_replaces_a_reader():
    async def exercise():
        manager = DeviceManager(False)
        source = SimpleNamespace(is_open=True, sample_generation=123, serial_number="ABC")
        manager.ports = Mock(return_value=["A", "B"])
        with patch("omnilink.device.OmniLink.open", return_value=source) as usb, \
                patch("omnilink.device.OmniLink.open_wifi", return_value=source) as wifi:
            with pytest.raises(ConnectionError):
                await manager.attach()
            usb.assert_not_called()
            manager.ports.return_value = ["A"]
            assert await manager.attach() == 123
            assert await manager.attach(port="A") == 123
            with pytest.raises(ConnectionError):
                await manager.attach(address="192.0.2.1")
            usb.assert_called_once_with("A")
            wifi.assert_not_called()
            source.is_open = False
            with pytest.raises(ConnectionError):
                await manager.attach()
            with pytest.raises(ConnectionError):
                _attached_session(manager, 123).query(0, 0, 0)
            source.is_open = True
            wireless = DeviceManager(False)
            assert await wireless.attach(address="192.0.2.1") == 123
            wifi.assert_called_once_with("192.0.2.1")
            assert wireless.mode == "wifi"
    asyncio.run(exercise())


def _attached_session(manager, generation):
    session = MotionSession(manager)
    session.generation = generation
    return session


def test_initial_wait_is_not_used_to_mask_an_interruption():
    async def exercise():
        manager = DeviceManager(False)
        manager.port = "A"
        data = dict(boot="1", revision=1, fine=30, clutch_mask=0, arms={})
        source = SimpleNamespace(is_open=True, sample_generation=1, motion_snapshot=Mock(return_value=None))
        manager.device = source
        server = BinaryFeedback(manager)
        session = _attached_session(manager, 1)
        loop = asyncio.get_running_loop()
        loop.call_later(.005, setattr, source.motion_snapshot, "return_value", data)
        loop.call_later(.005, server.changed.set)
        assert (await server._wait_motion(session, bytes((0, 0, 0)), 500))[4] == 0
        session.reader.anchors["right"] = object()
        source.motion_snapshot.reset_mock()
        assert (await server._wait_motion(session, bytes((1, 0, 1)), 500))[4] == 1
        source.motion_snapshot.assert_called_once()
        assert "right" in session.reader.interrupted
    asyncio.run(exercise())
