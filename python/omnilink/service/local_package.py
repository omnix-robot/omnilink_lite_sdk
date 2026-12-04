"""Receive a local upgrade package into a private staging directory."""

import hashlib
from pathlib import Path

from fastapi import HTTPException, Request

from .release_catalog import LIMIT


async def receive_package(request: Request, destination: Path) -> str:
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "请选择本地安装包。")
    size = 0
    digest = hashlib.sha256()
    with destination.open("xb") as output:
        async for chunk in request.stream():
            size += len(chunk)
            if size > LIMIT:
                raise HTTPException(413, "安装包超过允许大小。")
            output.write(chunk)
            digest.update(chunk)
    if not size:
        raise HTTPException(422, "安装包为空。")
    return digest.hexdigest()
