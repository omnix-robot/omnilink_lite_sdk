import asyncio
import ipaddress
import json
import os
import zipfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from omnilink.errors import SDKTimeoutError
from omnilink.kinematics import forward_kinematics
from omnilink.models import MODEL_FILE
from omnilink.samples import SampleHistoryError
from pydantic import BaseModel, Field, FiniteFloat

from .binary_feedback import BinaryFeedback
from .device import DeviceManager, ZeroWriteUnconfirmed
from .error_log import ErrorLog, LOG_LIMIT, VISIBLE_LIMIT, default_path
from .journal_sync import sync_journal
from .self_update import register_self_update
from .model_updates import ModelUpdates
from .local_package import receive_package
from .release_catalog import with_notes
from . import esp32_upgrade
from .upgrade import UpgradeManager

WORKBENCH_RATE_HZ = 60


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host or "")
        return address.is_loopback
    except ValueError:
        return False


def local_control(request: Request):
    return bool(request.client and is_loopback(request.client.host) and is_loopback(request.url.hostname))


class ConnectBody(BaseModel):
    port: str = Field(min_length=1, max_length=256)


class WifiConnectBody(BaseModel):
    address: ipaddress.IPv4Address


class ZeroBody(BaseModel):
    mask: int = Field(ge=1, le=127)
    undo_token: str | None = Field(default=None, max_length=64)


class SessionOpen(BaseModel):
    port: str | None = None
    address: ipaddress.IPv4Address | None = None


class JointAngles(BaseModel):
    angles_deg: list[FiniteFloat] = Field(min_length=7, max_length=7)


class ModelInstall(BaseModel):
    channel: Literal["stable"] = "stable"
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def default_frontend() -> Path | None:
    service_dir = Path(__file__).resolve().parent
    for candidate in (service_dir / "workbench", service_dir.parents[1] / "web" / "dist"):
        if (candidate / "index.html").is_file():
            return candidate
    return None


def create_app(*, frontend: Path | None = None, demo: bool | None = None,
               serial_port: str | None = None, log_path: Path | None = None,
               feedback_port: int = 0, collector: bool = False, shared: bool = False) -> FastAPI:
    if frontend is None:
        frontend = default_frontend()
    demo = os.getenv("OMNILINK_DEMO") == "1" if demo is None else demo
    serial_port = serial_port or os.getenv("OMNILINK_SERIAL_PORT")
    loop = None
    feedback_updated = None
    feedback_clients = 0
    stream_clients = 0
    workbench_task = None
    workbench_clients = 0
    workbench_frame = None
    workbench_updated = asyncio.Event()

    def notify_feedback():
        nonlocal feedback_updated
        if feedback_updated is not None:
            feedback_updated.set()
        feedback_updated = asyncio.Event()

    def dispatch_feedback():
        if feedback_clients:
            notify_feedback()
        binary.refresh()

    def on_frame(_frame):
        running_loop = loop
        if running_loop is not None and (feedback_clients or binary.clients):
            with suppress(RuntimeError):
                running_loop.call_soon_threadsafe(dispatch_feedback)

    async def publish_workbench():
        nonlocal workbench_frame, workbench_updated
        running_loop = asyncio.get_running_loop()
        interval = 1 / WORKBENCH_RATE_HZ
        next_tick = running_loop.time()
        references = {}
        reference_epochs = {"left": 0, "right": 0}
        while True:
            snapshot = manager.snapshot(references)
            snapshot["rate_hz"] = WORKBENCH_RATE_HZ
            for side, arm in snapshot["arms"].items():
                if arm.pop("reference_changed", False):
                    reference_epochs[side] += 1
                arm["reference_epoch"] = reference_epochs[side]
            workbench_frame = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
            workbench_updated.set()
            workbench_updated = asyncio.Event()
            next_tick = max(next_tick + interval, running_loop.time() + interval / 2)
            await asyncio.sleep(max(0.0, next_tick - running_loop.time()))

    async def send_workbench(socket):
        nonlocal workbench_task, workbench_clients, workbench_frame
        workbench_clients += 1
        if workbench_task is None:
            workbench_task = asyncio.create_task(publish_workbench())
        previous = None
        try:
            while True:
                current = workbench_frame
                if current is None or current is previous:
                    await workbench_updated.wait()
                    continue
                previous = current
                await asyncio.wait_for(socket.send_text(current), timeout=2)
        finally:
            workbench_clients -= 1
            if workbench_clients == 0:
                task, workbench_task = workbench_task, None
                workbench_frame = None
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    manager = DeviceManager(demo, on_frame)
    from .shared import SharedWorkbench
    gateway = SharedWorkbench(serial_port, log_path) if shared else None
    binary = BinaryFeedback(manager)
    error_log = ErrorLog(log_path or Path(os.getenv("OMNILINK_ERROR_LOG") or default_path()))
    upgrade = UpgradeManager(manager, error_log)

    def same_origin(connection):
        origin = connection.headers.get("origin")
        if origin is None:
            return True
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return False
        return parsed.scheme in ("http", "https") and parsed.netloc.lower() == connection.headers.get("host", "").lower()


    def require_same_origin(request: Request):
        if not same_origin(request):
            raise HTTPException(403, "请从当前工作台页面发起操作。")


    async def collect_errors():
        previous_device = None
        udp_cursor = 0
        while True:
            device = manager.device
            if device is not previous_device:
                previous_device, udp_cursor = device, 0
            delays = device._recent_feedback_delays() if device is not None else {}
            snapshot = manager.snapshot()
            error_log.observe(snapshot, delays, manager.usb_port_present)
            if device is not None and manager.mode == "wifi":
                udp = device.wifi_datagram_diagnostics(after_id=udp_cursor)
                if udp is not None:
                    if not manager.upgrading and udp["events"]:
                        error_log.append_udp_stalls(snapshot, udp["events"])
                    udp_cursor = udp["last_event_id"]
            await asyncio.sleep(0.04)


    @asynccontextmanager
    async def lifespan(app):
        nonlocal loop, feedback_updated, workbench_updated
        if gateway:
            await gateway.start(feedback_port)
            try:
                yield
            finally:
                await gateway.stop()
            return
        loop = asyncio.get_running_loop()
        feedback_updated = asyncio.Event()
        workbench_updated = asyncio.Event()
        error_log.open()
        tasks = ()
        try:
            await binary.start(feedback_port)
            tasks = (
                asyncio.create_task(manager.maintain()),
                asyncio.create_task(collect_errors()),
                asyncio.create_task(sync_journal(manager, error_log)),
                asyncio.create_task(binary.tick()),
            )
            if collector:
                tasks += (asyncio.create_task(reap_idle()),)
            if not demo and (serial_port or os.getenv("OMNILINK_AUTO_CONNECT") == "1"):
                try:
                    ports = [serial_port] if serial_port else await asyncio.to_thread(manager.ports)
                    if len(ports) == 1:
                        await manager.connect(ports[0])
                except Exception as exc:
                    if serial_port:
                        manager.port = serial_port
                        manager.reconnect = True
                        manager.last_error = str(exc)
                    error_log.append("SERIAL_OPEN_FAILED", str(exc))
            yield
        finally:
            loop = None
            if binary.server is not None:
                await binary.close()
            if upgrade.task is not None:
                await asyncio.shield(upgrade.task)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await manager.disconnect()
            finally:
                error_log.close()


    async def reap_idle():
        clock = asyncio.get_running_loop().time
        deadline = clock() + 8
        while True:
            await asyncio.sleep(0.2)
            if binary.clients or stream_clients or manager.upgrading or active_http:
                deadline = clock() + 2
            elif clock() >= max(deadline, last_request + 2):
                app.state.draining = True
                app.state.request_shutdown()
                return

    active_http = 0
    last_request = 0.0
    app = FastAPI(title="OmniLink Lite", lifespan=lifespan)
    if gateway:
        app.middleware("http")(gateway.http)
    if collector:
        from fastapi.responses import JSONResponse
        app.state.draining = False

        @app.middleware("http")
        async def active_request(request, call_next):
            nonlocal active_http, last_request
            if app.state.draining:
                return JSONResponse({"detail": "采集进程正在退出"}, 503)
            active_http += 1
            try:
                return await call_next(request)
            finally:
                active_http -= 1
                last_request = asyncio.get_running_loop().time()
    app.state.device = manager


    @app.get("/api/status")
    async def get_status():
        return manager.snapshot()

    @app.get("/api/feedback")
    async def binary_endpoint(request: Request):
        if not local_control(request) or not same_origin(request):
            raise HTTPException(403, "Binary feedback is available on the service host.")
        return {"version": 1, "port": gateway.port if gateway else binary.port, "collector": int(collector)}

    @app.get("/api/samples/{side}")
    async def read_samples(side: Literal["left", "right"], generation: int | None = None,
                           after: int | None = None, limit: int = 64, start: Literal["latest"] | None = None):
        try:
            return await manager.read_samples(side, generation, after, limit, start_latest=start == "latest")
        except SampleHistoryError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    urdf = frontend / "urdf" / MODEL_FILE if frontend is not None else None
    models = ModelUpdates(urdf if urdf is not None and urdf.is_file() else None)

    @app.get("/api/model")
    async def model_info():
        return models.descriptor()

    @app.get("/api/model/download")
    def download_model():
        temporary = TemporaryDirectory(prefix="omnilink-urdf-")
        try:
            archive = models.download_archive(Path(temporary.name))
            return FileResponse(archive, filename=archive.name, media_type="application/zip",
                                background=BackgroundTask(temporary.cleanup))
        except (ValueError, OSError) as exc:
            temporary.cleanup()
            raise HTTPException(502, str(exc)) from exc

    @app.get("/api/updates/urdf")
    async def model_release(channel: Literal["stable"] = "stable"):
        try:
            result = await asyncio.to_thread(models.check, channel)
            return await with_notes(result, "urdf", result["version"])
        except (ValueError, OSError) as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/api/updates/urdf", dependencies=[Depends(require_same_origin)])
    async def install_model(body: ModelInstall):
        try:
            return await asyncio.to_thread(models.install, body.channel, body.sha256)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/api/updates/urdf/local", dependencies=[Depends(require_same_origin)])
    async def install_local_model(request: Request, filename: str):
        with TemporaryDirectory(prefix="omnilink-urdf-") as directory:
            archive = Path(directory) / "model.zip"
            await receive_package(request, archive)
            try:
                return await asyncio.to_thread(models.install_archive, archive, filename)
            except (ValueError, zipfile.BadZipFile, RuntimeError, EOFError, FileExistsError) as exc:
                raise HTTPException(422, f"模型包无效：{exc}") from exc

    def model_asset(name, channel=None, version=None):
        try:
            path = models.asset(name, channel, version)
        except (ValueError, OSError) as exc:
            raise HTTPException(404, "模型资源不存在，请在工作台检查并安装 URDF 模型。") from exc
        headers = {"Cache-Control": "public, max-age=31536000, immutable" if version is not None else "no-cache"}
        return FileResponse(path, headers=headers)

    @app.get("/urdf/{name:path}", include_in_schema=False)
    async def current_model_asset(name: str):
        if name == MODEL_FILE:
            try:
                await asyncio.to_thread(models.ensure_renderable)
            except (ValueError, OSError) as exc:
                raise HTTPException(503, "模型包暂时不可用，请在工作台检查并安装 URDF 模型。") from exc
        return model_asset(name)

    @app.get("/urdf-releases/{channel}/{version}/{name:path}", include_in_schema=False)
    async def versioned_model_asset(channel: Literal["stable", "beta"], version: str, name: str):
        return model_asset(name, channel, version)

    @app.get("/api/kinematics/{side}")
    async def live_pose(side: Literal["left", "right"]):
        arm = manager.snapshot()["arms"][side]
        if arm["valid_mask"] != 0x7F:
            raise HTTPException(409, "计算实时笛卡尔位姿需要七轴有效反馈。")
        return forward_kinematics(side, arm["angles"][::-1], urdf=models.model_file())

    @app.post("/api/kinematics/{side}")
    async def calculate_pose(side: Literal["left", "right"], body: JointAngles):
        return forward_kinematics(side, body.angles_deg, urdf=models.model_file())


    @app.get("/api/ports")
    async def get_ports():
        return {"ports": await asyncio.to_thread(manager.ports)}

    if collector:
        attach_lock = asyncio.Lock()

        @app.post("/api/session/open", dependencies=[Depends(require_same_origin)], include_in_schema=False)
        async def open_session(body: SessionOpen):
            if body.address and (body.address.is_multicast or body.address.is_unspecified or str(body.address) == "255.255.255.255"):
                raise HTTPException(422, "请输入设备的 Wi-Fi IPv4 地址。")
            async with attach_lock:
                target = str(body.address) if body.address else body.port
                mode = "wifi" if body.address else "usb"
                if manager.port:
                    if target and (target != manager.port or mode != manager.mode):
                        raise HTTPException(409, "正在采集另一台设备，请先关闭该设备会话。")
                    if not manager.device or not manager.device.is_open:
                        raise HTTPException(409, "设备正在重连。")
                else:
                    if not target:
                        ports = await asyncio.to_thread(manager.ports)
                        if len(ports) != 1:
                            raise HTTPException(409, f"请选择 USB 设备。可用串口：{ports}")
                        target = ports[0]
                    try:
                        await manager.connect(target, mode=mode)
                    except (ValueError, OSError) as exc:
                        raise HTTPException(409, str(exc)) from exc
                return {"generation": manager.generation}


    @app.get("/api/errors")
    async def get_errors(limit: int = VISIBLE_LIMIT):
        if not 1 <= limit <= LOG_LIMIT * 2:
            raise HTTPException(422, f"日志条数必须介于 1 和 {LOG_LIMIT * 2}。")
        return {"events": error_log.latest(limit)}

    @app.post("/api/errors/clear", dependencies=[Depends(require_same_origin)])
    async def clear_errors():
        return {"deleted": error_log.clear()}



    @app.post("/api/device/connect", dependencies=[Depends(require_same_origin)])
    async def connect(body: ConnectBody):
        try:
            await manager.connect(body.port.strip())
        except Exception as exc:
            error_log.append("SERIAL_OPEN_FAILED", str(exc))
            raise HTTPException(409, str(exc)) from exc
        return manager.snapshot()


    @app.post("/api/device/connect/wifi", dependencies=[Depends(require_same_origin)])
    async def connect_wifi(body: WifiConnectBody):
        address = str(body.address)
        if body.address.is_multicast or body.address.is_unspecified or address == "255.255.255.255":
            raise HTTPException(422, "请输入设备屏幕显示的 Wi-Fi 地址。")
        try:
            await manager.connect(address, mode="wifi")
        except (ValueError, OSError) as exc:
            error_log.append("WIFI_OPEN_FAILED", str(exc))
            raise HTTPException(409, f"无法连接 {address}: {exc}") from exc
        return manager.snapshot()

    async def wifi_result(operation, *arguments):
        try:
            return await operation(*arguments)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(504, str(exc)) from exc
        except (ConnectionError, RuntimeError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/device/wifi")
    async def wifi_status():
        return await wifi_result(manager.wifi_status)

    @app.post("/api/device/wifi/rate", dependencies=[Depends(require_same_origin)])
    async def set_wifi_feedback_rate(body: dict):
        return await wifi_result(manager.set_wifi_feedback_rate, body.get("hz"))

    @app.get("/api/device/info")
    async def device_info():
        return manager.device_info()

    @app.post("/api/device/wifi/scan", dependencies=[Depends(require_same_origin)])
    async def scan_wifi():
        return {"networks": await wifi_result(manager.scan_wifi)}

    @app.post("/api/device/wifi/saved", dependencies=[Depends(require_same_origin)])
    async def connect_saved_wifi(body: dict):
        return await wifi_result(manager.connect_saved_wifi, body.get("ssid"))

    @app.post("/api/device/wifi", dependencies=[Depends(require_same_origin)])
    async def configure_wifi(request: Request):
        try:
            credentials = await request.json()
        except ValueError:
            raise HTTPException(422, "请提供 Wi-Fi 网络名称和密码") from None
        if not isinstance(credentials, dict):
            raise HTTPException(422, "请提供 Wi-Fi 网络名称和密码")
        return await wifi_result(manager.configure_wifi, credentials.get("ssid"), credentials.get("password", ""))

    @app.post("/api/device/disconnect", dependencies=[Depends(require_same_origin)])
    async def disconnect():
        try:
            await manager.disconnect()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return manager.snapshot()


    @app.get("/api/upgrade")
    async def upgrade_status():
        return {"job": upgrade.job, "online": True}


    @app.get("/api/upgrade/esp32/release")
    async def upgrade_release(channel: Literal["stable"] = "stable"):
        generation = manager.generation
        try:
            release = await asyncio.to_thread(upgrade.release, "esp32", channel, manager.device_info())
            release = await with_notes(release, "controller", release["version"])
        except (ValueError, OSError, RuntimeError) as exc:
            raise HTTPException(502, str(exc)) from exc
        if manager.generation != generation:
            raise HTTPException(409, "设备连接已变更，请重新检查。")
        return {**release, "generation": generation}


    @app.post("/api/upgrade/esp32", status_code=202, dependencies=[Depends(require_same_origin)])
    async def start_upgrade(request: Request,
                            generation: int, source: Literal["local", "online"] = "local",
                            sha256: str = "", channel: Literal["stable"] = "stable"):
        if source == "online" and (len(sha256) != 64 or any(ch not in "0123456789abcdef" for ch in sha256)):
            raise HTTPException(422, "请先检查在线版本。")
        if manager.upgrading:
            raise HTTPException(409, "已有设备升级任务在运行。")
        image = None
        if source == "local":
            limit = esp32_upgrade.IMAGE_MAX
            content = bytearray()
            async for chunk in request.stream():
                if len(chunk) > limit - len(content):
                    raise HTTPException(413, "固件文件超过允许大小。")
                content.extend(chunk)
            if not content:
                raise HTTPException(422, "请选择固件文件。")
            image = bytes(content)
        try:
            return await upgrade.start(source, generation, image, sha256, channel)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc


    @app.get("/api/zero/{side}")
    async def query_zero(side: Literal["left", "right"]):
        return await zero_operation(side, "query", 0)


    @app.post("/api/zero/{side}/{operation}", dependencies=[Depends(require_same_origin)])
    async def write_zero(side: Literal["left", "right"], operation: Literal["set", "restore", "undo"], body: ZeroBody):
        return await zero_operation(side, operation, body.mask, body.undo_token)


    async def zero_operation(side, operation, mask, undo_token=None):
        try:
            return await manager.zero(side, operation, mask, undo_token)
        except ZeroWriteUnconfirmed as exc:
            error_log.append("ZERO_TIMEOUT", str(exc), side, mask)
            raise HTTPException(504, str(exc)) from exc
        except SDKTimeoutError as exc:
            message = "查询零位超时。请检查设备连接。"
            error_log.append("ZERO_TIMEOUT", message, side, mask)
            raise HTTPException(503, message) from exc
        except Exception as exc:
            error_log.append("ZERO_COMMAND_FAILED", str(exc), side, mask)
            raise HTTPException(409, str(exc)) from exc


    @app.websocket("/ws/telemetry")
    async def telemetry(socket: WebSocket):
        await stream(socket, fast=False)

    @app.websocket("/ws/feedback")
    async def feedback(socket: WebSocket):
        await stream(socket, fast=True)

    @app.websocket("/ws/workbench")
    async def workbench(socket: WebSocket):
        await stream(socket, fast=False, shared=True)

    async def stream(socket: WebSocket, *, fast: bool, shared: bool = False):
        nonlocal feedback_clients, stream_clients
        if not same_origin(socket):
            await socket.close(code=1008)
            return
        if gateway:
            await gateway.websocket(socket, socket.url.path)
            return
        await socket.accept()
        stream_clients += 1
        if fast:
            feedback_clients += 1

        async def send():
            if shared:
                await send_workbench(socket)
                return
            loop = asyncio.get_running_loop()
            next_tick = loop.time()
            reference_revisions = {}
            while True:
                updated = feedback_updated
                await asyncio.wait_for(socket.send_json(manager.snapshot(reference_revisions)), timeout=2)
                if fast and updated is not None:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(updated.wait(), timeout=0.04)
                else:
                    next_tick = max(next_tick + 0.04, loop.time())
                    await asyncio.sleep(max(0.0, next_tick - loop.time()))

        async def wait_for_disconnect():
            while (await socket.receive())["type"] != "websocket.disconnect":
                pass

        tasks = {asyncio.create_task(send()), asyncio.create_task(wait_for_disconnect())}
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, OSError, TimeoutError):
            pass
        finally:
            stream_clients -= 1
            if fast:
                feedback_clients -= 1
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                await socket.close()


    register_self_update(app, manager, local_control, require_same_origin, default_path().parent)

    if not collector and frontend is not None and frontend.is_dir():
        @app.get("/", include_in_schema=False)
        async def index():
            return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})

        app.mount("/", StaticFiles(directory=frontend), name="frontend")

    return app
