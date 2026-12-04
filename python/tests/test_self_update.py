import sysconfig
import zipfile

import pytest
from packaging.tags import Tag

from omnilink.service import self_update as update


@pytest.mark.parametrize("installed,channel,expected,status", [
    ("1.0.0b0", "stable", "1.0.0", "available"),
    ("1.0.0", "beta", "1.0.0b0", "current"),
    ("0.9.10", "beta", "1.0.0b0", "available"),
])
def test_sdk_channel_comparison(monkeypatch, installed, channel, expected, status):
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(update, "sys_tags", lambda: iter([Tag("py3", "none", "win_amd64")]))
    monkeypatch.setattr(update.metadata, "version", lambda _: installed)
    def manifest(component, target, selected):
        assert (component, target, selected) == ("sdk", "windows-x64", channel)
        return {"path": f"omnilink_sdk-{expected}-py3-none-win_amd64.whl", "version": "1.0.0",
                "size": 100, "sha256": "0" * 64}
    monkeypatch.setattr(update.release_catalog, "latest", manifest)
    result, _ = update.check(channel)
    assert (result["current_version"], result["version"], result["status"]) == (installed, expected, status)


def test_missing_sdk_release_and_unsupported_abi(monkeypatch):
    monkeypatch.setattr(update.metadata, "version", lambda _: "1.0.0")
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "linux-x86_64")
    monkeypatch.setattr(update.release_catalog, "latest", lambda *args: None)
    assert update.check("stable")[0]["status"] == "unpublished"
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "linux-aarch64")
    assert update.check("beta")[0]["status"] == "unsupported"


@pytest.mark.parametrize("inner_version,inner_tag,valid", [
    ("1.1.0", "py3-none-win_amd64", True),
    ("1.0.0", "py3-none-win_amd64", False),
    ("1.1.0", "py3-none-linux_x86_64", False),
])
def test_wheel_contents_must_match_release(tmp_path, monkeypatch, inner_version, inner_tag, valid):
    monkeypatch.setattr(sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(update, "sys_tags", lambda: iter([Tag("py3", "none", "win_amd64")]))
    path = tmp_path / "omnilink_sdk-1.1.0-py3-none-win_amd64.whl"
    prefix = "omnilink_sdk-1.1.0.dist-info/"
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr(prefix + "WHEEL", f"Tag: {inner_tag}\n")
        wheel.writestr(prefix + "METADATA", f"Name: omnilink-sdk\nVersion: {inner_version}\n")
        wheel.writestr("omnilink/omnilink_c.dll", b"MZ")
        wheel.writestr("omnilink/service/workbench/index.html", "<html/>")
    if valid:
        update.validate_wheel(path, "1.1.0")
    else:
        with pytest.raises(ValueError):
            update.validate_wheel(path, "1.1.0")
