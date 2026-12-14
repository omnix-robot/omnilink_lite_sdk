"""Service adapter for a local collector. Persistent streams are released on disconnect."""
import asyncio
import http.client
from contextlib import suppress
from urllib.parse import urlsplit

from fastapi import WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .._collector import ensure_collector


async def _until_closed(*operations):
    tasks = [asyncio.create_task(operation) for operation in operations]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class SharedCollector:
    def __init__(self, serial, log_path):
        self.serial = serial
        self.log_path = log_path
        self.server = None

    async def endpoint(self):
        return await asyncio.to_thread(ensure_collector, serial=self.serial, log_path=self.log_path)

    async def start(self, port):
        self.server = await asyncio.start_server(self._binary, "127.0.0.1", port)

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def _binary(self, reader, writer):
        async def copy(source, target):
            while data := await source.read(65536):
                target.write(data)
                await target.drain()

        remote = None
        try:
            _, port = await self.endpoint()
            upstream, remote = await asyncio.open_connection("127.0.0.1", port)
            await _until_closed(copy(reader, remote), copy(upstream, writer))
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            for stream in (remote, writer):
                if stream:
                    stream.close()
                    with suppress(OSError):
                        await stream.wait_closed()

    @property
    def port(self):
        return self.server.sockets[0].getsockname()[1]

    async def websocket(self, socket, path):
        await socket.accept()
        try:
            url, _ = await self.endpoint()
            async with connect("ws://" + urlsplit(url).netloc + path, proxy=None,
                               max_queue=1, compression=None) as stream:
                async def send_frames():
                    async for message in stream:
                        await socket.send_text(message)

                async def receive_frames():
                    while True:
                        message = await socket.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        if path == "/ws/motion" and message.get("text") is not None:
                            await stream.send(message["text"])

                await _until_closed(send_frames(), receive_frames())
        except (OSError, WebSocketException, WebSocketDisconnect):
            pass
        finally:
            with suppress(RuntimeError, OSError, WebSocketDisconnect):
                await socket.close()

    async def http(self, request, call_next):
        path = request.url.path
        hardware = ("/api/device/", "/api/zero/", "/api/samples/", "/api/upgrade")
        if not (path in ("/api/status", "/api/ports", "/api/errors", "/api/errors/clear")
                or path.startswith(hardware) or (request.method == "GET" and path.startswith("/api/kinematics/"))):
            return await call_next(request)
        origin = request.headers.get("origin")
        if request.method != "GET" and origin:
            try:
                parsed = urlsplit(origin)
                allowed = parsed.scheme in ("http", "https") and parsed.netloc.lower() == request.headers.get("host", "").lower()
            except ValueError:
                allowed = False
            if not allowed:
                return JSONResponse({"detail": "请求来源与本机服务不匹配。"}, 403)
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > 4 * 1024 * 1024:
                return JSONResponse({"detail": "请求超过允许大小。"}, 413)
            content.extend(chunk)
        def forward(url):
            connection = http.client.HTTPConnection("127.0.0.1", urlsplit(url).port, timeout=120)
            try:
                target = path + ("?" + request.url.query if request.url.query else "")
                connection.request(request.method, target, body=content,
                                   headers={"Content-Type": request.headers.get("content-type", "application/json")})
                reply = connection.getresponse()
                return Response(reply.read(), status_code=reply.status,
                                media_type=reply.getheader("Content-Type", "application/json"))
            finally:
                connection.close()
        try:
            url, _ = await self.endpoint()
            return await asyncio.to_thread(forward, url)
        except (OSError, http.client.HTTPException):
            return JSONResponse({"detail": "本机采集连接已中断。"}, 503)
