import asyncio
from http.client import HTTPException as DeviceHTTPError
from pathlib import Path
from tempfile import TemporaryDirectory

from . import app_ota, esp32_upgrade, release_catalog


class UpgradeManager:
    def __init__(self, device, error_log):
        self.device = device
        self.error_log = error_log
        self.task = None
        self.job = None

    def release(self, kind, channel, identity):
        if kind != "esp32":
            raise ValueError("Unsupported component")
        target = identity.get("firmware_target")
        current = identity.get("firmware_version")
        result = dict(target=target, channel=channel, current_version=current, version=None,
                      size=None, sha256=None, status="unsupported", message="")
        if (target not in release_catalog.TARGETS["controller"]
                           or identity.get("firmware_channel") not in ("stable", "beta")):
            return dict(result, message="当前固件不支持在线升级")
        release = release_catalog.latest("controller", target, channel)
        if release is None:
            return dict(result, status="unpublished", message="此渠道暂无发布。")
        result.update(release, status="available")
        candidate = release_catalog.version_parts(release["version"])
        try:
            previous = release_catalog.version_parts(current)
        except ValueError:
            return dict(result, status="unsupported", message="当前固件不支持在线升级")
        if (candidate, channel == "stable") <= (previous, identity["firmware_channel"] == "stable"):
            return dict(result, status="current", message="当前控制器已是此版本或更高版本。")
        return result

    def online_image(self, kind, channel, identity, confirmed_sha):
        release = self.release(kind, channel, identity)
        if release["status"] != "available" or release["sha256"] != confirmed_sha:
            raise ValueError("发布或设备状态已变更，请重新检查并确认。")
        return self.download_image(release)

    @staticmethod
    def download_image(release):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "firmware.bin"
            release_catalog.download_artifact(release, file)
            image = file.read_bytes()
        info = esp32_upgrade.image_info(image)
        if info["version"] != release["version"] or info["target"] != release["target"]:
            raise ValueError("控制器镜像与清单的版本或板型不一致。")
        return image, info

    async def start(self, source, generation, image, release_sha, channel="stable"):
        manager = self.device
        async with manager.lock:
            if manager.sdk_restarting:
                raise ValueError("SDK 服务正在重启。")
            if manager.upgrading:
                raise ValueError("已有设备升级任务在运行。")
            if (not manager.port or manager.generation != generation
                    or (not manager.demo and (manager.device is None or not manager.device.is_open))):
                raise ValueError("设备连接已变更，请重新检查当前设备。")
            if not manager.demo and not manager.device.supports_app_ota:
                raise ValueError("请先通过 USB 安装对应型号的基础固件。")
            manager.upgrading = True
            port = manager.port
            self.job = {"kind": "esp32", "source": source, "state": "running", "phase": "准备固件",
                        "progress": 0, "results": [], "error": None, "port": port, "demo": manager.demo}
            self.task = asyncio.create_task(self.run(source, port, image, release_sha, channel, generation, manager.device_info()))
            return self.job

    def progress(self, phase, percent):
        self.job.update(phase=phase, progress=max(self.job["progress"], percent))

    async def run(self, source, port, image, release_sha, channel, generation, identity):
        manager = self.device
        try:
            if source == "online":
                self.progress("下载固件", 2)
                image, info = await asyncio.to_thread(self.online_image, "esp32", channel, identity, release_sha)
            else:
                self.progress("校验固件", 5)
                info = await asyncio.to_thread(esp32_upgrade.image_info, image)
            if not manager.demo and info["target"] != identity.get("firmware_target"):
                raise ValueError("无法确认固件与当前控制器匹配。请通过 USB 安装对应的基础固件。")
            if not manager.demo and (not manager.device.is_open or manager.generation != generation
                                     or manager.serial_number != identity["serial_number"]):
                raise ValueError("设备连接已变更，请重新检查当前设备。")
            if manager.demo:
                await self.simulate()
            else:
                await self.flash_main(port, image, info, identity["serial_number"])
            self.job.update(state="done", phase="升级完成", progress=100)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            self.job.update(state="failed", phase="升级失败", error=message)
            self.error_log.append("FIRMWARE_UPGRADE_FAILED", message)
        finally:
            manager.upgrading = False

    async def simulate(self):
        for stage, percent in (("传输固件", 25), ("写入固件", 65), ("校验结果", 95)):
            self.progress(stage, percent)
            await asyncio.sleep(0.18)
    async def flash_main(self, port, image, info, serial_number):
        manager = self.device
        mode = manager.mode

        def upload():
            with app_ota.open_link(manager.device, mode, port) as link:
                return app_ota.upload(link, image, progress)

        def probe():
            with app_ota.open_link(manager.device, mode, port) as link:
                return app_ota.transact(link, app_ota.STATUS, attempts=1)

        loop = asyncio.get_running_loop()

        def progress(phase, percent):
            loop.call_soon_threadsafe(self.progress, phase, percent)

        try:
            previous_boot = await asyncio.to_thread(upload)
        except (OSError, DeviceHTTPError) as exc:
            raise ConnectionError("无法完成 OTA 传输。请确认设备已安装支持 OTA 的固件，再重试同一文件。") from exc
        self.progress("等待重启并确认固件", 95)
        async with manager.lock:
            await manager._close()
            manager.reconnect = True

        deadline = loop.time() + 30
        while loop.time() < deadline:
            try:
                await manager.connect(port, mode=mode, reconnect=True, after_upgrade=True)
                if manager.device is not None and manager.device.is_open:
                    status = await asyncio.to_thread(probe)
                    if status.boot_nonce != previous_boot and status.confirmed:
                        if status.elf_sha256 != info["elf_sha256"]:
                            raise ValueError("设备重启后运行的镜像与上传固件不一致，可能已回退。")
                        if serial_number and manager.serial_number and serial_number != manager.serial_number:
                            raise ValueError("升级后连接到不同的设备。")
                        if (not serial_number or manager.serial_number == serial_number) and any(manager.device.get(side) is not None for side in ("left", "right")):
                            return
                if manager.device is not None and not manager.device.is_open:
                    async with manager.lock:
                        await manager._close()
                        manager.reconnect = True
            except (OSError, DeviceHTTPError):
                pass
            await asyncio.sleep(0.4)
        raise TimeoutError("设备未报告已启动并确认新固件，请检查连接和设备状态。")
