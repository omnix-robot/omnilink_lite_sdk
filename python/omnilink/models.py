"""Locate the installed OmniLink Lite URDF, used by the SDK."""

import json
import os
import re
from pathlib import Path

MODEL_FILE = "omnilink_lite.urdf"
BUNDLED_URDF = Path(__file__).resolve().with_name(MODEL_FILE)
CHANNELS = ("stable", "beta")
VERSION = re.compile(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}")


def cache_directory() -> Path:
    return Path(os.environ.get("OMNILINK_MODEL_CACHE") or Path.home() / ".cache" / "omnilink" / "models")


def release_dir(cache: Path, channel: str, version: str) -> Path:
    if channel not in CHANNELS or not VERSION.fullmatch(version):
        raise ValueError("无效的模型版本或渠道。")
    return (cache if channel == "stable" else cache / channel) / version


def current_model(cache: Path | None = None) -> tuple[str, str, Path] | None:
    cache = cache if cache is not None else cache_directory()
    channel = "stable"
    try:
        metadata = json.loads((cache / "active-model.json").read_text(encoding="utf-8"))
        channel, version = metadata["channel"], metadata["version"]
    except FileNotFoundError:
        if channel not in CHANNELS:
            return None
        try:
            version = ((cache if channel == "stable" else cache / channel) / "current").read_text(encoding="ascii").strip()
        except (OSError, ValueError):
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        folder = release_dir(cache, channel, version)
    except (ValueError, TypeError):
        return None
    return (channel, version, folder) if (folder / MODEL_FILE).is_file() else None


def current() -> Path | None:
    active = current_model()
    return active[2] if active else None


def sync(update: bool = True) -> Path:
    """Install the selected channel, or reuse a cached model for offline use."""
    from .service.model_updates import ModelUpdates

    if not update and (cached := current()) is not None:
        return cached
    channel = "stable"
    models = ModelUpdates(None)
    release = models.check(channel)
    if release["status"] == "unpublished":
        raise FileNotFoundError("当前渠道尚未发布 URDF 模型。")
    if release["status"] == "available":
        models.install(channel, release["sha256"])
    installed = current()
    if installed is None:
        raise FileNotFoundError("URDF 模型尚未安装。")
    return installed


def main():
    print(sync())
