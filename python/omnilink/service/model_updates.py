"""Validate and activate OmniLink Lite model releases."""

import gzip
import filecmp
import hashlib
import json
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Lock
from xml.etree import ElementTree

from omnilink.kinematics import _chain
from omnilink.models import MODEL_FILE, cache_directory, current_model, release_dir, sync

from .release_catalog import download_artifact, latest, version_parts

_MAX_MODEL_BYTES = 512 * 1024 * 1024
_MAX_DESCRIPTION_BYTES = 1024 * 1024
_PATH_PART = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_PACKAGE = "package://omnix_assembly_description/"
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{prefix}{i}" for prefix in ("COM", "LPT") for i in range(10))}
_LOCK = Lock()


def asset_path(name: str) -> PurePosixPath:
    parts = name.split("/")
    if not all(_PATH_PART.fullmatch(part) and not part.endswith(".") and
               part.split(".", 1)[0].upper() not in _WINDOWS_RESERVED for part in parts):
        raise ValueError("模型资源路径无效。")
    return PurePosixPath(*parts)


def _model_assets(folder: Path) -> set[str]:
    description = folder / MODEL_FILE
    with description.open("rb") as stream:
        xml = stream.read(_MAX_DESCRIPTION_BYTES + 1)
    if len(xml) > _MAX_DESCRIPTION_BYTES or b"<!DOCTYPE" in xml.upper() or b"\x00" in xml:
        raise ValueError("URDF 文件格式无效。")
    try:
        robot = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ValueError("URDF 文件无法解析。") from exc
    if robot.tag != "robot" or any(node.tag in {"texture", "include"} for node in robot.iter()):
        raise ValueError("URDF 包含不支持的模型资源。")
    references = {MODEL_FILE}
    for mesh in robot.iter("mesh"):
        url = mesh.get("filename", "")
        if not url.startswith(_PACKAGE):
            raise ValueError("URDF 模型必须引用包内资源。")
        path = asset_path(url[len(_PACKAGE):])
        if path.suffix.lower() != ".stl" or not (folder / path).is_file():
            raise ValueError(f"缺少 URDF 引用的网格 {path}。")
        references.add(path.as_posix())
    if len(references) == 1:
        raise ValueError("URDF 没有可显示的网格。")
    return references


def _validate(folder: Path, files: dict[str, str]) -> None:
    assets = _model_assets(folder)
    if assets != files.keys():
        raise ValueError("模型清单与 URDF 引用不一致。")
    for name in assets - {MODEL_FILE}:
        path = folder / name
        with path.open("rb") as stream:
            header = stream.read(84)
        facets = int.from_bytes(header[80:84], "little")
        if not (len(header) == 84 and facets > 0 and path.stat().st_size == 84 + 50 * facets
                or header.startswith(b"solid ") and path.stat().st_size > 84):
            raise ValueError(f"模型网格 {name} 的 STL 格式无效。")
    try:
        for side in ("left", "right"):
            _chain(side, folder / MODEL_FILE)
    except (AttributeError, KeyError, ValueError, ZeroDivisionError) as exc:
        raise ValueError("URDF 双臂运动学链无效。") from exc


def _read_index(folder: Path | None) -> dict:
    if folder is None:
        return {}
    try:
        value = json.loads((folder / ".hashes").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _release(channel: str) -> tuple[dict | None, dict[str, dict], str]:
    release = latest("urdf", "", channel)
    if release is None:
        return None, {}, ""
    assets = {}
    casefolded = set()
    for entry in release["files"]:
        path = asset_path(entry["path"])
        if path.suffix != ".gz":
            raise ValueError("模型清单包含不支持的压缩格式。")
        name = asset_path(path.with_suffix("").as_posix()).as_posix()
        folded = name.casefold()
        if folded in casefolded or (name != MODEL_FILE and Path(name).suffix.lower() != ".stl"):
            raise ValueError("模型清单包含重复或不支持的资源。")
        assets[name] = entry
        casefolded.add(folded)
    if MODEL_FILE not in assets:
        raise ValueError("模型清单缺少 URDF 文件。")
    proof = sorted((name, entry["sha256"], entry["size"]) for name, entry in assets.items())
    checksum = hashlib.sha256(json.dumps(proof, separators=(",", ":")).encode()).hexdigest()
    return release, assets, checksum


def _unpack(compressed: Path, destination: Path, limit: int) -> int:
    total = 0
    try:
        with gzip.open(compressed, "rb") as source, destination.open("xb") as output:
            while chunk := source.read(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise ValueError("模型解压后超出允许大小。")
                output.write(chunk)
    except (gzip.BadGzipFile, EOFError) as exc:
        raise ValueError("模型资源压缩文件无效。") from exc
    return total


def _stage_assets(temporary: Path, assets: dict, previous_dir: Path | None) -> Path:
    stage = temporary / "assets"
    stage.mkdir()
    previous = _read_index(previous_dir)
    remaining = _MAX_MODEL_BYTES
    for name, entry in assets.items():
        destination = stage / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        limit = min(remaining, _MAX_DESCRIPTION_BYTES) if name == MODEL_FILE else remaining
        if previous_dir is not None and previous.get(name) == entry["sha256"] and \
                (previous_dir / name).is_file() and (previous_dir / name).stat().st_size <= limit:
            shutil.copyfile(previous_dir / name, destination)
            remaining -= destination.stat().st_size
            continue
        compressed = temporary / "asset.gz"
        download_artifact(entry, compressed)
        remaining -= _unpack(compressed, destination, limit)
        compressed.unlink()
    _validate(stage, assets)
    return stage


def _activate(temporary: Path, cache: Path, final: Path, channel: str, version: str) -> None:
    pointer = temporary / "pointer"
    pointer.write_text(version, encoding="ascii")
    pointer.replace(final.parent / "current")
    pointer.write_text(json.dumps({"channel": channel, "version": version}), encoding="utf-8")
    pointer.replace(cache / "active-model.json")


class ModelUpdates:
    def __init__(self, fallback: Path | None):
        self.fallback = fallback
        self.cache = cache_directory()

    def descriptor(self) -> dict:
        active = current_model(self.cache)
        if active:
            channel, version, _ = active
            return {"version": version, "channel": channel,
                    "url": f"/urdf-releases/{channel}/{version}/{MODEL_FILE}"}
        return {"version": None, "channel": None, "url": f"/urdf/{MODEL_FILE}"}

    def model_file(self) -> Path | None:
        active = current_model(self.cache)
        return active[2] / MODEL_FILE if active else self.fallback

    def ensure_renderable(self) -> None:
        if current_model(self.cache) is None and (self.fallback is None or not (self.fallback.parent / "meshes").is_dir()):
            sync(update=False)

    def asset(self, name: str, channel: str | None = None, version: str | None = None) -> Path:
        path = asset_path(name)
        if name != MODEL_FILE and path.suffix.lower() != ".stl":
            raise ValueError("模型资源不存在。")
        if channel is not None and version is not None:
            folder = release_dir(self.cache, channel, version)
        else:
            model = self.model_file()
            if model is None:
                raise FileNotFoundError(name)
            folder = model.parent
        result = (folder / path).resolve()
        if not result.is_relative_to(folder.resolve()) or not result.is_file():
            raise FileNotFoundError(name)
        return result

    def check(self, channel: str) -> dict:
        release, files, checksum = _release(channel)
        active = current_model(self.cache)
        info = {"status": "unpublished", "current_version": active[1] if active else None,
                "version": None, "size": None, "sha256": None, "channel": channel, "target": ""}
        if release is not None:
            status = "current" if active and active[0] == channel and \
                version_parts(active[1]) >= version_parts(release["version"]) else "available"
            info.update(status=status, version=release["version"], sha256=checksum,
                        size=sum(entry["size"] for entry in files.values()))
        return info

    def download_archive(self, temporary: Path) -> Path:
        release, assets, _ = _release("stable")
        if release is None:
            raise FileNotFoundError("暂无可下载的 URDF。")
        version = release["version"]
        folder = release_dir(self.cache, "stable", version)
        index = {name: entry["sha256"] for name, entry in assets.items()}
        if _read_index(folder) == index:
            _validate(folder, assets)
        else:
            active = current_model(self.cache)
            folder = _stage_assets(temporary, assets, active[2] if active else None)

        archive = temporary / f"OmniLink-Lite-URDF-{version}.zip"
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=1) as output:
            output.write(Path(__file__).resolve().parents[1] / "model.LICENSE", "LICENSE")
            for name in sorted(assets):
                file = (folder / name).resolve()
                if not file.is_relative_to(folder.resolve()):
                    raise ValueError("模型资源路径无效。")
                output.write(file, f"omnix_assembly_description/{name}")
        return archive

    def install(self, channel: str, expected: str) -> dict:
        with _LOCK:
            release, assets, checksum = _release(channel)
            if release is None or checksum != expected:
                raise ValueError("模型版本已变化，请重新检查更新。")
            version = release["version"]
            active = current_model(self.cache)
            if active and active[0] == channel and version_parts(active[1]) > version_parts(version):
                raise ValueError("当前模型版本较新。")
            final = release_dir(self.cache, channel, version)
            expected_index = {name: entry["sha256"] for name, entry in assets.items()}
            self.cache.mkdir(parents=True, exist_ok=True)
            final.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".model-", dir=self.cache) as directory:
                temporary = Path(directory)
                if not final.is_dir():
                    stage = _stage_assets(temporary, assets, active[2] if active else None)
                    (stage / ".hashes").write_text(json.dumps(expected_index), encoding="utf-8")
                    try:
                        stage.rename(final)
                    except OSError:
                        if not final.is_dir():
                            raise
                if _read_index(final) != expected_index:
                    raise ValueError("缓存中的同版本模型与已发布清单不同。")
                _validate(final, expected_index)
                _activate(temporary, self.cache, final, channel, version)
            return self.descriptor()

    def install_archive(self, archive: Path, filename: str) -> dict:
        match = re.fullmatch(r"OmniLink-Lite-URDF-([0-9.]+)\.zip", filename, re.IGNORECASE)
        if not match:
            raise ValueError("请选择 OmniLink-Lite-URDF-X.Y.Z.zip 模型包。")
        version = match[1]
        target_version = version_parts(version)
        final = release_dir(self.cache, "stable", version)
        self.cache.mkdir(parents=True, exist_ok=True)
        with _LOCK, TemporaryDirectory(prefix=".model-", dir=self.cache) as directory:
            active = current_model(self.cache)
            if active and active[0] == "stable" and version_parts(active[1]) > target_version:
                raise ValueError("当前模型版本较新。")
            temporary = Path(directory)
            stage = temporary / "assets"
            stage.mkdir()
            names = set()
            remaining = _MAX_MODEL_BYTES
            with zipfile.ZipFile(archive) as bundle:
                for entry in bundle.infolist():
                    if entry.is_dir() or entry.filename == "LICENSE":
                        continue
                    name = entry.filename.removeprefix("omnix_assembly_description/")
                    path = asset_path(name)
                    if name != MODEL_FILE and path.suffix.lower() != ".stl":
                        raise ValueError("模型包包含不支持的资源。")
                    if name.casefold() in names or entry.file_size > remaining or (
                            name == MODEL_FILE and entry.file_size > _MAX_DESCRIPTION_BYTES):
                        raise ValueError("模型资源重复或超出允许大小。")
                    names.add(name.casefold())
                    remaining -= entry.file_size
                    destination = stage / path
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(entry) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output)
            files = {p.relative_to(stage).as_posix(): "" for p in stage.rglob("*") if p.is_file()}
            if MODEL_FILE not in files:
                raise ValueError("模型包缺少 URDF 文件。")
            _validate(stage, files)
            try:
                stage.rename(final)
            except OSError:
                if not final.is_dir():
                    raise
                if _model_assets(final) != files.keys() or not all(
                        filecmp.cmp(stage / name, final / name, shallow=False) for name in files):
                    raise ValueError("同版本模型的内容与已安装的模型不同。")
            _activate(temporary, self.cache, final, "stable", version)
            return self.descriptor()
