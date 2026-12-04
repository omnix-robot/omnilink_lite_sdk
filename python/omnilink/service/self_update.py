"""Check and install the SDK and its bundled workbench from the release catalog."""

import asyncio
import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import uuid
import zipfile
from email.parser import BytesParser
from importlib import metadata
from pathlib import Path
from typing import Literal

from fastapi import Depends, HTTPException, Request
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import parse_tag, sys_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version
from pydantic import BaseModel, Field

from . import release_catalog
from . import update_worker
from .local_package import receive_package

PROJECT = "omnilink-sdk"
Channel = Literal["stable"]
PLATFORMS = {"win-amd64": ("windows-x64", "win_amd64", "omnilink_c.dll", b"MZ"),
             "linux-x86_64": ("linux-x64", "linux_x86_64", "libomnilink_c.so", b"\x7fELF")}


class InstallRequest(BaseModel):
    channel: Channel
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def compatible_filename(filename, expected, platform_tag):
    if not isinstance(filename, str) or Path(filename).name != filename or any(c in filename for c in "/\\:"):
        raise ValueError("SDK 清单中的 wheel 文件名无效。")
    name, version, _, tags = parse_wheel_filename(filename)
    if (name != PROJECT or version != expected or not tags.intersection(sys_tags())
            or any(tag.platform != platform_tag for tag in tags)):
        raise ValueError("SDK wheel 的包名、版本或运行平台与清单不符。")
    return tags


def check(channel):
    try:
        installed = metadata.version(PROJECT)
    except metadata.PackageNotFoundError:
        installed = None
    platform = PLATFORMS.get(sysconfig.get_platform())
    info = dict(status="unsupported", current_version=installed, version=None, channel=channel,
                target=platform[0] if platform else None, sha256=None, size=None)
    if platform is None or installed is None:
        return info, None
    release = release_catalog.latest("sdk", platform[0], channel)
    if release is None:
        info["status"] = "unpublished"
        return info, None
    expected = Version(release["version"] + ("b0" if channel == "beta" else ""))
    compatible_filename(release["path"], expected, platform[1])
    info.update(status="available" if expected > Version(installed) else "current", version=str(expected),
                sha256=release["sha256"], size=release["size"])
    return info, release


def validate_wheel(path, expected):
    _, platform_tag, library, magic = PLATFORMS[sysconfig.get_platform()]
    tags = compatible_filename(path.name, Version(expected), platform_tag)
    with zipfile.ZipFile(path) as wheel:
        if sum(entry.file_size for entry in wheel.infolist()) > release_catalog.LIMIT:
            raise ValueError("SDK 安装包解压后超过允许大小。")
        entries = wheel.namelist()
        meta, = [name for name in entries if name.count("/") == 1 and name.endswith(".dist-info/METADATA")]
        wheel_meta = meta.removesuffix("METADATA") + "WHEEL"
        if (len(entries) != len(set(entries)) or "omnilink/service/workbench/index.html" not in entries
                or any(name.startswith(("/", "\\")) or "\\" in name or ":" in name or ".." in name.split("/") for name in entries)
                or wheel.testzip() is not None):
            raise ValueError("SDK wheel 损坏或缺少工作台。")
        with wheel.open(f"omnilink/{library}") as binary:
            if binary.read(len(magic)) != magic:
                raise ValueError("SDK wheel 的本机运行库与平台不符。")
        metadata_fields = BytesParser().parsebytes(wheel.read(meta))
        declared_tags = BytesParser().parsebytes(wheel.read(wheel_meta)).get_all("Tag", [])
        if (canonicalize_name(metadata_fields.get("Name", "")) != PROJECT
                or Version(metadata_fields.get("Version", "")) != Version(expected)
                or tags != {tag for value in declared_tags for tag in parse_tag(value)}):
            raise ValueError("SDK wheel 内部的包名、版本或平台与清单不符。")
        python_version = ".".join(map(str, sys.version_info[:3]))
        if not SpecifierSet(metadata_fields.get("Requires-Python", "")).contains(python_version):
            raise ValueError(f"新版 SDK 不支持 Python {python_version}。")
        for entry in metadata_fields.get_all("Requires-Dist", []):
            requirement = Requirement(entry)
            if requirement.marker and not requirement.marker.evaluate():
                continue
            try:
                version = metadata.version(requirement.name)
            except metadata.PackageNotFoundError:
                version = None
            if version is None or not requirement.specifier.contains(version, prereleases=True):
                raise ValueError(f"请先在当前 Python 环境安装依赖 {entry}。")


def backup_wheel(staging):
    """Repack the installed SDK so a failed restart can restore even an offline installation."""
    dist = metadata.distribution(PROJECT)
    info = dist.files or []
    wheel_path = next((p for p in info if len(p.parts) == 2 and p.parts[0].endswith(".dist-info")
                       and p.name == "WHEEL"), None)
    if wheel_path is None:
        raise ValueError("当前 Python 环境缺少已安装 SDK 的 wheel 元数据。")
    descriptor = BytesParser().parsebytes(Path(dist.locate_file(wheel_path)).read_bytes())
    tag = descriptor["Tag"]
    package_dir = wheel_path.parts[0]
    output = staging / f"omnilink_sdk-{dist.version}-{tag}.whl"
    parse_wheel_filename(output.name)
    rows = []
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as wheel:
        for item in info:
            if item.parts[0] not in ("omnilink", package_dir) or item.suffix == ".pyc":
                continue
            if item.parts[0] == package_dir and item.name in ("RECORD", "INSTALLER", "REQUESTED", "direct_url.json"):
                continue
            name = item.as_posix()
            wheel.write(dist.locate_file(item), name)
            digest = f"{item.hash.mode}={item.hash.value}" if item.hash else ""
            rows.append((name, digest, item.size))
        if not any(row[0] == "omnilink/service/cli.py" for row in rows):
            raise ValueError("当前 SDK 是可编辑源码安装，请使用该环境的包管理器更新。")
        record = package_dir + "/RECORD"
        rows.append((record, "", ""))
        buffer = io.StringIO(newline="")
        csv.writer(buffer).writerows(rows)
        wheel.writestr(record, buffer.getvalue())
    return output


def prepare(release, expected, staging):
    wheel = staging / release["path"]
    release_catalog.download_artifact(release, wheel)
    validate_wheel(wheel, expected)
    return wheel, backup_wheel(staging)


def register_self_update(app, manager, local_control, require_same_origin, state_dir):
    instance = uuid.uuid4().hex
    environment_id = hashlib.sha256(os.fsencode(os.path.normcase(sys.prefix))).hexdigest()[:16]
    status_file = state_dir.resolve() / f"sdk-update-{environment_id}.json"
    lock = asyncio.Lock()

    def host_can_upload(request):
        # The CLI disables proxy headers. Match the peer, bound socket and URL
        # so a browser on the service host can use its own LAN address.
        server = request.scope.get("server")
        return local_control(request) or bool(server and request.client and
            request.client.host == server[0] == request.url.hostname)

    @app.get("/api/updates/sdk")
    async def sdk_release(request: Request, channel: Channel = "stable"):
        try:
            info, release = await asyncio.to_thread(check, channel)
            info = await release_catalog.with_notes(info, "sdk", release["version"] if release else None)
        except (ValueError, OSError) as exc:
            raise HTTPException(502, str(exc)) from exc
        return {**info, "local_control": local_control(request)}

    @app.get("/api/updates/sdk/status")
    def sdk_status(request: Request):
        try:
            state = json.loads(status_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"state": "idle", "version": None, "error": None}
        try:
            installed = metadata.version(PROJECT)
        except metadata.PackageNotFoundError:
            installed = None
        return {**state, "instance": instance, "current_version": installed,
                "local_install": host_can_upload(request) and hasattr(app.state, "restart_args")}

    @app.post("/api/updates/sdk", status_code=202, dependencies=[Depends(require_same_origin)])
    async def install_sdk(body: InstallRequest, request: Request):
        if not local_control(request):
            raise HTTPException(403, "请在运行 SDK 的电脑上打开本机工作台更新。")
        return await start_install(request, body=body)

    @app.post("/api/updates/sdk/local", status_code=202, dependencies=[Depends(require_same_origin)])
    async def install_local_sdk(request: Request, filename: str):
        if not host_can_upload(request):
            raise HTTPException(403, "请在运行 SDK 的电脑上打开本工作台以安装。")
        return await start_install(request, filename=filename)

    async def start_install(request, *, body=None, filename=None):
        if not hasattr(app.state, "restart_args"):
            raise HTTPException(409, "请通过 omnilink-service 启动工作台以安装更新。")
        if lock.locked() or manager.upgrading or getattr(manager, "sdk_restarting", False):
            raise HTTPException(409, "升级任务正在运行。")
        async with lock:
            staging = None
            try:
                staging = Path(tempfile.mkdtemp(prefix="omnilink-sdk-update-"))
                if body is not None:
                    info, release = await asyncio.to_thread(check, body.channel)
                    if info["status"] != "available" or info["sha256"] != body.sha256:
                        raise HTTPException(409, "发布版本已变更或当前没有更新，请重新检查。")
                    version, digest = info["version"], info["sha256"]
                    wheel, previous = await asyncio.to_thread(prepare, release, version, staging)
                else:
                    platform = PLATFORMS.get(sysconfig.get_platform())
                    if platform is None:
                        raise HTTPException(422, "当前平台不支持 SDK 安装。")
                    _, parsed, _, _ = parse_wheel_filename(filename)
                    compatible_filename(filename, parsed, platform[1])
                    version = str(parsed)
                    release_catalog.version_parts(version)
                    if parsed <= Version(metadata.version(PROJECT)):
                        raise HTTPException(409, "请选择比当前版本更新的 SDK 安装包。")
                    wheel = staging / filename
                    digest = await receive_package(request, wheel)
                    await asyncio.to_thread(validate_wheel, wheel, version)
                    previous = await asyncio.to_thread(backup_wheel, staging)
                async with manager.lock:
                    if manager.upgrading:
                        raise HTTPException(409, "设备正在升级，请在设备升级完成后重试。")
                    plan = dict(wheel=str(wheel), previous=str(previous), version=version,
                                sha256=digest, status=str(status_file), pid=os.getpid(),
                                cwd=os.getcwd(), **app.state.restart_args)
                    await asyncio.to_thread(launch_worker, staging, plan)
                    manager.sdk_restarting = True
                    staging = None  # The worker now owns its temporary directory.
                    app.state.request_shutdown()
                return {"status": "restarting", "version": version, "instance": instance}
            except (ValueError, OSError, KeyError, zipfile.BadZipFile, RuntimeError) as exc:
                raise HTTPException(502 if body is not None else 422, str(exc)) from exc
            finally:
                if staging is not None:
                    await asyncio.to_thread(shutil.rmtree, staging, True)


def launch_worker(staging, plan):
    helper = staging / "update_worker.py"
    shutil.copyfile(update_worker.__file__, helper)
    (staging / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    command = [sys.executable, "-I", str(helper)]
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, **update_worker.detached())
    with process.stdout as pipe:
        reply = pipe.readline().decode("utf-8", errors="replace").strip()
    if reply != "READY":
        raise RuntimeError(reply or "无法启动 SDK 更新进程。")
