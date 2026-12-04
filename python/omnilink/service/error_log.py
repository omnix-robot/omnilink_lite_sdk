import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from omnilink.journal import JournalEvent
from omnilink.protocol import AXES


LOG_LIMIT = 10_000
VISIBLE_LIMIT = 200
DEVICE_CODES = {
    "ENCODER_BUS_ERROR", "ENCODER_NACK", "ENCODER_INVALID",
    "ENCODER_MAGNET_HIGH", "ENCODER_MAGNET_LOW", "ZERO_STORAGE_LOAD_ERROR",
    "STALE_ANGLE_DATA", "SERIAL_IO_ERROR",
}
WARNING_CODES = {
    "ENCODER_VERSION_MISMATCH", "ENCODER_MAGNET_HIGH", "ENCODER_MAGNET_LOW",
    "ENCODER_CRC_ERROR", "STALE_ANGLE_DATA", "BUS_RESET", "LOG_DROPPED",
    "WIFI_DISCONNECTED", "WIFI_IP_LOST", "UDP_SEND_FAILED", "UDP_BACKLOG_SKIPPED",
    "USB_LINK_INTERRUPTED", "WIFI_LINK_INTERRUPTED", "USB_FEEDBACK_DELAY", "WIFI_FEEDBACK_DELAY",
    "USB_PORT_MISSING", "WIFI_UDP_STALL",
}
INFO_CODES = {"BOOT", "ZERO_CHANGE", "WIFI_CONNECTED", "USB_LINK_RESTORED", "WIFI_LINK_RESTORED", "USB_PORT_REAPPEARED"}
FLASH_CODES = {
    1: ("BOOT", "设备启动"),
    2: ("ENCODER_NACK", "编码器无应答"),
    3: ("ENCODER_BUS_ERROR", "编码器总线错误"),
    4: ("ENCODER_CRC_ERROR", "编码器 CRC 校验错误"),
    5: ("STALE_ANGLE_DATA", "角度数据过期"),
    6: ("ENCODER_MAGNET_HIGH", "磁场过强"),
    7: ("ENCODER_MAGNET_LOW", "磁场过弱"),
    8: ("BUS_RESET", "总线复位"),
    9: ("ZERO_STORAGE_FAILURE", "零位存储失败"),
    10: ("ZERO_CHANGE", "零位变更"),
    11: ("ENCODER_INVALID", "编码器样本无效"),
    12: ("LOG_DROPPED", "设备日志队列溢出"),
    13: ("WIFI_DISCONNECTED", "设备 Wi-Fi 断开"),
    14: ("WIFI_CONNECTED", "设备 Wi-Fi 已获取 IP"),
    15: ("WIFI_IP_LOST", "设备 Wi-Fi 丢失 IP"),
    16: ("UDP_SEND_FAILED", "设备 UDP 发送失败"),
    17: ("UDP_BACKLOG_SKIPPED", "设备为发送最新姿态跳过积压样本"),
}
RESET_REASONS = {
    1: "上电", 2: "外部复位", 3: "软件重启", 4: "系统异常",
    5: "中断看门狗", 6: "任务看门狗", 7: "其他看门狗", 8: "深度睡眠唤醒",
    9: "欠压", 10: "SDIO", 11: "USB", 12: "JTAG", 13: "eFuse",
    14: "电源毛刺", 15: "CPU 锁死",
}
ZERO_OPERATIONS = {1: "设零", 2: "清除零偏", 3: "撤销"}


def flash_message(event: JournalEvent) -> tuple[str, str]:
    code, message = FLASH_CODES.get(event.code, (f"EVENT_{event.code}", "设备事件"))
    if event.code == 1:
        message += f" · {RESET_REASONS.get(event.detail, f'复位原因 {event.detail}')} · 固件指纹 {event.auxiliary:08x}"
    elif event.code == 10:
        before = str(event.auxiliary & 0xFFFF) if event.flags & 0x100 else "未设置"
        after = str(event.auxiliary >> 16) if event.flags & 0x200 else "未设置"
        message += f" · {ZERO_OPERATIONS.get(event.detail & 0xFF, '零位操作')} · 零偏原始计数 {before} → {after}"
    elif event.flags & 2:
        message += f"恢复 · 持续 {event.detail} ms · {event.auxiliary} 次检测"
    elif event.code in (8, 9, 12):
        message += f" · {event.detail}"
    elif event.code in (13, 14):
        rssi = event.auxiliary - (1 << 32) if event.auxiliary >= (1 << 31) else event.auxiliary
        label = "断开原因码" if event.code == 13 else "信道"
        message += f" · {label} {event.detail} · RSSI {rssi} dBm"
    elif event.code == 16:
        reason = "ENOMEM，发送资源暂时不足" if event.detail == 12 else f"errno {event.detail}"
        message += f" · {reason} · {event.auxiliary} 个数据报"
    elif event.code == 17:
        message += f" · 本统计段跳过 {event.detail} 个样本 · 最近一次跳过后发送批次的下一序号 {event.auxiliary}"
    return "CONTROLLER_" + code, message


def event_severity(code: str, device: dict | None) -> str:
    if device is not None:
        code = code.removeprefix("CONTROLLER_").removeprefix("ESP32_")
        if device.get("flags", 0) & 2 or code.startswith("EVENT_"):
            return "info"
    if code in INFO_CODES:
        return "info"
    if code in WARNING_CODES:
        return "warning"
    return "error"


def default_path():
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return root / "OmniLinkLite" / "errors.sqlite3"


class ErrorLog:
    def __init__(self, path):
        self.path = path
        self.db = None
        self.active = set()
        self.generation = None
        self.link = None
        self.link_interrupted = None
        self.usb_missing = False
        self.last_delays = {}

    def open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS errors (
                    id INTEGER PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    code TEXT NOT NULL,
                    message TEXT NOT NULL,
                    side TEXT,
                    mask INTEGER NOT NULL
                )"""
            )
            columns = {row["name"] for row in self.db.execute("PRAGMA table_info(errors)")}
            if "device" not in columns:
                self.db.execute("ALTER TABLE errors ADD COLUMN device TEXT")
            if "udp" not in columns:
                self.db.execute("ALTER TABLE errors ADD COLUMN udp TEXT")
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS device_log_cursor (
                    device_id TEXT NOT NULL,
                    epoch TEXT NOT NULL,
                    sequence TEXT NOT NULL,
                    PRIMARY KEY (device_id, epoch)
                )"""
            )

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        self.active.clear()
        self.link = None
        self.link_interrupted = None
        self.usb_missing = False
        self.last_delays.clear()

    def append(self, code, message, side=None, mask=0):
        self._write([(code, message, side, mask)])

    def _write(self, events):
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with self.db:
            self.db.executemany(
                "INSERT INTO errors (timestamp, code, message, side, mask) VALUES (?, ?, ?, ?, ?)",
                [(stamp, code, message[:600], side, mask) for code, message, side, mask in events],
            )
            self._prune(device=False)

    def _prune(self, *, device: bool):
        condition = "device IS NOT NULL" if device else "device IS NULL"
        self.db.execute(
            f"DELETE FROM errors WHERE {condition} AND id <= "
            f"(SELECT id FROM errors WHERE {condition} ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (LOG_LIMIT,),
        )

    def append_udp_stalls(self, snapshot, events):
        serial = snapshot.get("serial_number")
        host = snapshot.get("port")
        wall_offset_ns = time.time_ns() - time.perf_counter_ns()
        rows = []
        for event in events:
            stamp = datetime.fromtimestamp((event["received_ns"] + wall_offset_ns) / 1e9,
                                           tz=timezone.utc).isoformat(timespec="milliseconds")
            order = event["order"]
            if order == "forward_gap":
                detail = f"中间跳过 {event['skipped']} 个包序号"
            else:
                detail = {"in_order": "包序连续", "duplicate": "重复包", "reordered": "乱序包"}[order]
            message = (f"Wi-Fi {host} · SN {serial or '未知'} · 主机收包间隔 {event['host_interval_ms']:.1f} ms"
                       f" · 设备发送时刻差 {event['send_interval_ms']:.1f} ms"
                       f" · 包序号 {event['previous_sequence']} → {event['sequence']}（{detail}）")
            metadata = json.dumps({**event, "serial_number": serial, "address": host}, separators=(",", ":"))
            rows.append((stamp, message, metadata))
        with self.db:
            self.db.executemany(
                "INSERT INTO errors (timestamp, code, message, mask, udp) VALUES (?, 'WIFI_UDP_STALL', ?, 0, ?)",
                rows)
            self._prune(device=False)

    def device_cursor(self, device_id: str, epoch: int) -> int:
        row = self.db.execute(
            "SELECT sequence FROM device_log_cursor WHERE device_id = ? AND epoch = ?",
            (device_id, f"{epoch:016x}"),
        ).fetchone()
        return int(row["sequence"], 16) if row else 0

    def append_device(self, events: list[JournalEvent]):
        if not events:
            return
        first = events[0]
        identity = (first.device_id, f"{first.epoch:016x}")
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            sequence = self.device_cursor(first.device_id, first.epoch)
            rows = []
            for event in events:
                if event.sequence <= sequence:
                    continue
                code, message = flash_message(event)
                missed = event.sequence - sequence - 1
                if missed:
                    message += f" · 此前 {missed} 条设备记录不可读"
                # The shared API keeps USB slot order. Python and the web both reverse it for callers.
                mask = sum(1 << (AXES - 1 - axis) for axis in range(AXES) if event.mask & (1 << axis))
                sequence = event.sequence
                metadata = json.dumps({
                    "id": identity[0], "epoch": identity[1], "sequence": f"{sequence:016x}",
                    "boot": f"{event.boot:016x}", "uptime_us": event.uptime_us,
                    "code": event.code, "flags": event.flags, "detail": event.detail, "auxiliary": event.auxiliary,
                    "missed_before": missed,
                    "synchronized_at": timestamp,
                    "utc_ms": event.utc_ms,
                })
                occurred_at = (
                    (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=event.utc_ms))
                    .isoformat(timespec="milliseconds")
                    if event.utc_ms is not None else timestamp
                )
                rows.append((occurred_at, code, message, event.side, mask, metadata))
            if not rows:
                return
            self.db.executemany(
                "INSERT INTO errors (timestamp, code, message, side, mask, device) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            self.db.execute(
                """INSERT INTO device_log_cursor VALUES (?, ?, ?)
                   ON CONFLICT (device_id, epoch) DO UPDATE SET sequence = excluded.sequence""",
                (*identity, f"{sequence:016x}"),
            )
            self._prune(device=True)

    def observe(self, snapshot, delays=None, usb_port_present=None):
        if self.generation != snapshot["generation"]:
            self.active.clear()
            self.last_delays.clear()
            self.generation = snapshot["generation"]
        self._observe_link(snapshot, delays or {}, usb_port_present)
        conditions = {}
        if snapshot["state"] == "connected":
            versions = {}
            for readings in snapshot.get("encoder_versions", {}).values():
                for version in readings:
                    if version:
                        versions[version] = versions.get(version, 0) + 1
            if len(versions) > 1:
                summary = "、".join(f"{version}（{count} 轴）" for version, count in sorted(versions.items()))
                conditions[("ENCODER_VERSION_MISMATCH", None, 0)] = f"编码器固件版本不一致。{summary}"
        for side, arm in snapshot["arms"].items():
            for issue in arm["diagnostics"]:
                if issue["code"] in DEVICE_CODES:
                    conditions[(issue["code"], side, issue["mask"])] = issue["message"]
        new_events = [
            (code, message, side, mask)
            for (code, side, mask), message in conditions.items()
            if (code, side, mask) not in self.active
        ]
        if new_events:
            self._write(new_events)
        self.active = set(conditions)

    def _observe_link(self, snapshot, delays, usb_port_present):
        mode, port = snapshot.get("mode"), snapshot.get("port")
        if mode not in ("usb", "wifi") or not port or snapshot.get("upgrading"):
            self.link = None
            self.link_interrupted = None
            self.usb_missing = False
            return
        state = snapshot["state"]
        transport = mode.upper()
        link_key = (mode, port)
        serial = snapshot.get("serial_number")
        if self.link and self.link[0] != link_key:
            self.link = None
            self.link_interrupted = None
            self.usb_missing = False
        serial = serial or (self.link[1] if self.link else None)
        identity = f"{transport} {port}" + (f" · SN {serial}" if serial else "")
        now = snapshot["host_time_ns"]
        if state == "reconnecting" and self.link and self.link_interrupted is None:
            self.link_interrupted = now
            self.append(f"{transport}_LINK_INTERRUPTED", f"{identity} · {snapshot['error'] or '连接已断开'}")
        if usb_port_present is False and not self.usb_missing:
            self.usb_missing = True
            self.append("USB_PORT_MISSING", f"{identity} · 系统枚举不到此串口")
        elif usb_port_present is True and self.usb_missing:
            self.usb_missing = False
            self.append("USB_PORT_REAPPEARED", f"{identity} · 系统再次枚举到此串口")
        if state != "connected":
            return
        self.link = (link_key, serial)
        if self.link_interrupted is not None:
            duration = (now - self.link_interrupted) / 1e6
            self.append(f"{transport}_LINK_RESTORED", f"{identity} · {duration:.0f} ms 后重新连接")
            self.link_interrupted = None

        events = []
        sides = []
        for side, (stamp, interval, device_interval, first, last) in delays.items():
            if stamp <= self.last_delays.get(side, 0):
                continue
            self.last_delays[side] = stamp
            if now - stamp > 1_000_000_000:
                continue
            sides.append(side)
            name = "左臂" if side == "left" else "右臂"
            events.append(f"{name} · 主机收帧间隔 {interval:.1f} ms · 设备帧间隔 {device_interval:.1f} ms · 帧序号 {first} → {last}")
        if events:
            self.append(f"{transport}_FEEDBACK_DELAY", f"{identity} · " + " / ".join(events),
                        sides[0] if len(sides) == 1 else None)

    def latest(self, limit: int = VISIBLE_LIMIT):
        events = []
        for row in self.db.execute("SELECT * FROM errors ORDER BY id DESC LIMIT ?", (limit,)):
            event = dict(row)
            metadata = event.pop("device")
            if metadata is not None:
                event["device"] = json.loads(metadata)
                if event["code"].startswith("ESP32_"):
                    event["code"] = "CONTROLLER_" + event["code"][6:]
            udp = event.pop("udp")
            if udp is not None:
                event["udp"] = json.loads(udp)
            event["severity"] = event_severity(event["code"], event.get("device"))
            events.append(event)
        return events

    def clear(self):
        with self.db:
            return self.db.execute("DELETE FROM errors").rowcount
