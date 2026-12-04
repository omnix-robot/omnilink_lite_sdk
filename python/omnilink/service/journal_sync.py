"""Copy the device journal into the host log without interrupting telemetry."""

import asyncio
import logging
import sqlite3

from omnilink.errors import LinkError
from omnilink.journal import PAGE_SIZE

from .device import DeviceManager
from .error_log import ErrorLog

logger = logging.getLogger(__name__)


async def sync_journal(manager: DeviceManager, error_log: ErrorLog):
    link = None
    identity = None
    after = 0
    while True:
        manager.connection_changed.clear()
        delay = 0.5
        async with manager.lock:
            if manager.device is not link:
                link = manager.device
                after = 0
                identity = None
            reply = None
            if link is not None and manager.mode in ("usb", "wifi") and not manager.upgrading and link.is_open:
                try:
                    reply = await asyncio.to_thread(link.read_journal, after, 1 if identity is None else PAGE_SIZE)
                except (OSError, LinkError):
                    pass
        if manager.device is not link:
            continue
        if reply is not None:
            header, events = reply
            if header.status == 0:
                current = (header.device_id, header.epoch)
                try:
                    if identity != current:
                        stored = error_log.device_cursor(*current)
                        identity = current
                        if after or stored:
                            after = stored
                            continue
                    error_log.append_device(events)
                except sqlite3.Error:
                    logger.exception("Could not import the device journal")
                else:
                    if events:
                        after = events[-1].sequence
                    if after < header.newest:
                        delay = 0.025
        elif link is not None:
            delay = 10 if identity is None else 2
        try:
            await asyncio.wait_for(manager.connection_changed.wait(), delay if link is not None else None)
        except asyncio.TimeoutError:
            pass
