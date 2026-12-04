import asyncio
import hashlib
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError

import pytest

from omnilink.device import OmniLink
from omnilink.protocol import crc16
from omnilink.service import release_catalog as catalog
from omnilink.service.upgrade import UpgradeManager


def manifest():
    root = catalog.directory("controller", "rev1", "stable")
    return dict(product="omnilink-lite", component="controller", target="rev1",
                channel="stable", version="1.10.0", path="controller.bin", size=3,
                sha256=hashlib.sha256(b"abc").hexdigest(), url=root + "/1.10.0/controller.bin")


@pytest.mark.parametrize("changes", [
    {"target": "rev2"}, {"channel": "beta"}, {"version": "01.10.0"},
    {"path": "../controller.bin"}, {"url": "https://example.org/file"}, {"size": True},
])
def test_release_must_match_requested_device_and_immutable_location(changes):
    with pytest.raises(ValueError):
        catalog.validate({**manifest(), **changes}, "controller", "rev1", "stable")


@pytest.mark.parametrize("body", [b"ab", b"abd", b"abcd", b"abc"])
def test_verified_download_keeps_old_copy_on_failure(monkeypatch, tmp_path, body):
    src = BytesIO(body)
    src.headers = {}
    monkeypatch.setattr(catalog, "_open", lambda url: src)
    dest = tmp_path / "artifact"
    dest.write_bytes(b"previous")
    if body == b"abc":
        catalog.download_artifact(manifest(), dest)
        assert dest.read_bytes() == body
    else:
        with pytest.raises(ValueError):
            catalog.download_artifact(manifest(), dest)
        assert dest.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize("code", [404, 503])
def test_only_missing_manifest_means_unpublished(monkeypatch, code):
    def error(url):
        raise HTTPError(url, code, "status", {}, None)
    monkeypatch.setattr(catalog, "_open", error)
    if code == 404:
        assert catalog.latest("sdk", "windows-x64", "stable") is None
    else:
        with pytest.raises(HTTPError):
            catalog.latest("sdk", "windows-x64", "stable")


@pytest.mark.parametrize("current,channel,status", [
    ("1.9.9", "stable", "available"), ("1.10.0", "beta", "available"),
    ("1.10.0", "stable", "current"), ("1.11.0", "beta", "current"),
])
def test_controller_version_order(monkeypatch, current, channel, status):
    monkeypatch.setattr(catalog, "latest", lambda *args: manifest())
    identity = dict(firmware_version=current, firmware_target="rev1", firmware_channel=channel)
    assert UpgradeManager(None, None).release("esp32", "stable", identity)["status"] == status


@pytest.mark.parametrize("revision,channel,expected", [
    (1, 0, ("rev1", "stable")), (1, 1, ("rev1", "beta")),
    (0, 0, (None, None)), (8, 0, (None, None)), (16, 1, (None, None)),
])
def test_controller_release_identity_uses_board_revision(revision, channel, expected):
    device = OmniLink(None)
    frame = bytearray(64)
    frame[:4] = b"ID\x01\x40"
    frame[43], frame[52] = revision, channel
    frame[62:] = crc16(frame[:62]).to_bytes(2, "little")
    device._dispatch(bytes(frame))
    assert device.firmware_release_identity() == expected


@pytest.mark.parametrize("component,target,channel", [
    ("controller", "rev1", "stable"),
    ("urdf", "", "stable"), ("sdk", "windows-x64", "stable"),
])
def test_release_notes_use_exact_component_channel_and_numeric_version(monkeypatch, component, target, channel):
    catalog._release_notes.cache_clear()
    calls = []
    def notes(url, *, timeout):
        calls.append(url)
        stream = BytesIO("改进模型\n更快连接".encode())
        stream.headers = Message()
        stream.headers["Content-Type"] = "text/plain; charset=utf-8"
        return stream

    monkeypatch.setattr(catalog, "_open", notes)
    info = dict(target=target, channel=channel, version="1.2.0b0" if channel == "beta" else "1.2.0",
                status="current")
    for _ in range(2):
        checked = asyncio.run(catalog.with_notes(info, component, "1.2.0"))
        assert checked == {**info, "release_notes": "改进模型\n更快连接"}
    assert calls == [catalog.directory(component, target, channel) + "/1.2.0/release-notes.txt"]


@pytest.mark.parametrize("body", [None, b"x" * 4097, b"\xff"])
def test_missing_or_invalid_notes_do_not_change_update_availability(monkeypatch, body):
    catalog._release_notes.cache_clear()
    def unavailable(url, *, timeout):
        if body is None:
            raise HTTPError(url, 404, "Not Found", {}, None)
        stream = BytesIO(body)
        stream.headers = Message()
        stream.headers["Content-Type"] = "text/plain"
        return stream
    monkeypatch.setattr(catalog, "_open", unavailable)
    info = dict(target="rev1", channel="beta", status="available")
    assert asyncio.run(catalog.with_notes(info, "controller", "2.0.0")) == {**info, "release_notes": None}


def test_private_update_components_are_rejected():
    for component in ("encoder", "handle"):
        with pytest.raises(ValueError, match="Unsupported component"):
            UpgradeManager(None, None).release(component, "stable", {})


def test_beta_is_not_a_public_download_channel():
    with pytest.raises(ValueError):
        catalog.directory("sdk", "windows-x64", "beta")
