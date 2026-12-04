"""Read the OmniLink publisher's immutable, component-specific HTTPS releases."""
import asyncio
import hashlib
import json
import os
import re
import tempfile
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener


ORIGIN = "https://ota.omnix-robot.cn"
ROOTS = {"controller": "firmware/omnilink-lite/controller",
         "sdk": "sdk/omnilink-lite", "urdf": "urdf/omnilink-lite"}
TARGETS = {"controller": ("rev1",),
           "sdk": ("windows-x64", "linux-x64"), "urdf": ("",)}
LIMIT = 512 * 1024 * 1024
MANIFEST_LIMIT = 8 * 1024 * 1024
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def version_parts(version):
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("发布版本必须为 X.Y.Z。")
    return tuple(map(int, version.split(".")))


def directory(component, target, channel):
    if target not in TARGETS.get(component, ()) or channel != "stable":
        raise ValueError("不支持的发布组件、板型或渠道。")
    return "/".join(filter(None, (ORIGIN, ROOTS[component], target)))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("发布服务返回了意外的重定向。")


def _open(url, *, timeout=15):
    return build_opener(_NoRedirect()).open(url, timeout=timeout)


@lru_cache(maxsize=128)
def _release_notes(component, target, channel, version):
    version_parts(version)
    url = f"{directory(component, target, channel)}/{version}/release-notes.txt"
    with _open(url, timeout=2) as response:
        if response.headers.get_content_type() != "text/plain":
            raise ValueError("Unexpected release notes format")
        content = response.read(4097)
    if len(content) > 4096:
        raise ValueError("Release notes are too large")
    return content.decode("utf-8-sig").strip()


async def with_notes(info, component, version):
    """Add optional release notes to check responses; installation only reads the manifest."""
    notes = None
    if version is not None:
        try:
            fetch = asyncio.to_thread(_release_notes, component, info["target"], info["channel"], version)
            notes = await asyncio.wait_for(fetch, timeout=2)
        except HTTPError as exc:
            exc.close()
        except (asyncio.TimeoutError, OSError, ValueError, HTTPException):
            pass
    return {**info, "release_notes": notes}


def validate(data, component, target, channel):
    base = directory(component, target, channel)
    identity = dict(product="omnilink-lite", component=component, target=target, channel=channel)
    if not isinstance(data, dict) or any(data.get(k) != v for k, v in identity.items()):
        raise ValueError("清单与请求的产品、组件、目标或渠道不一致。")
    version = data.get("version")
    version_parts(version)
    entries = data.get("files") if component == "urdf" else [data]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 4096:
        raise ValueError("发布清单文件列表无效。")
    seen = set()
    total = 0
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("发布清单文件条目无效。")
        name, size, sha = (item.get(k) for k in ("path", "size", "sha256"))
        if (not isinstance(name, str) or len(name) > 512 or name.casefold() in seen
                or not all(LABEL.fullmatch(part) for part in name.split("/"))
                or name == "release.json" or (component != "urdf" and "/" in name)
                or item.get("url") != f"{base}/{version}/{name}"):
            raise ValueError("发布文件路径或下载地址无效。")
        if type(size) is not int or size <= 0 or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("发布文件的长度或 SHA-256 无效。")
        seen.add(name.casefold())
        total += size
    if total > {"controller": 4 * 1024 * 1024}.get(component, LIMIT):
        raise ValueError("发布文件超过组件容量限制。")
    return data


def latest(component, target, channel):
    url = directory(component, target, channel) + "/latest.json"
    try:
        with _open(url) as response:
            raw = response.read(MANIFEST_LIMIT + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        raise
    if len(raw) > MANIFEST_LIMIT:
        raise ValueError("发布清单过大。")
    return validate(json.loads(raw), component, target, channel)


def download_artifact(item, destination):
    """Stream one previously validated file to a sibling temporary file, then commit."""
    url, size, sha = (item[k] for k in ("url", "size", "sha256"))
    if not url.startswith(ORIGIN + "/") or not 0 < size <= LIMIT:
        raise ValueError("下载地址或长度无效。")
    destination = Path(destination)
    pending = None
    try:
        with _open(url) as source, tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as out:
            pending = Path(out.name)
            length = source.headers.get("Content-Length")
            if length is not None and int(length) != size:
                raise ValueError("下载长度与发布清单不符。")
            digest = hashlib.sha256()
            remaining = size
            while remaining:
                chunk = source.read(min(128 * 1024, remaining))
                if not chunk:
                    raise ValueError("下载意外中断。")
                out.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            if source.read(1) or digest.hexdigest() != sha:
                raise ValueError("下载文件的长度或 SHA-256 与清单不符。")
        os.replace(pending, destination)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
