"""ESP32 application OTA over USB or reliable HTTP, with device ACKs on both links."""

import hashlib
import http.client
import queue
import secrets
import struct
import time
import zlib
from contextlib import contextmanager
from dataclasses import dataclass

from omnilink.protocol import crc16, frame_wire


STATUS, BEGIN, DATA, VERIFY, REBOOT = range(5)
CHUNK_SIZE = 1024
MAX_BATCH_FRAMES = 32
ERRORS = {
    1: "升级请求或镜像参数无效。",
    2: "设备已有一个升级会话，请用相同固件继续或等待 120 秒。",
    3: "设备升级会话已失效，请重新选择固件。",
    4: "设备拒绝固件块偏移或内容。",
    5: "设备写入固件失败。",
    6: "备用分区读回的固件 SHA-256 不匹配。",
    7: "固件镜像与设备型号或分区不匹配，或镜像校验失败。",
}


@dataclass(frozen=True)
class Reply:
    state: int
    confirmed: bool
    offset: int
    boot_nonce: int
    elf_sha256: bytes
    batch_frames: int = 0


def request_frame(op, transaction, argument, payload):
    body = struct.pack("<2sBB8sII", b"OU", 1, op, transaction, argument, len(payload)) + payload
    return body + struct.pack("<I", zlib.crc32(body))


def decode_reply(packet, op, transaction, argument, *, error_arguments=()):
    if len(packet) != 64 or packet[:4] != b"OR\x01\x40" or packet[4] != op:
        return None
    if crc16(packet[:62]) != struct.unpack_from("<H", packet, 62)[0]:
        return None
    echoed, echoed_arg, offset, nonce = struct.unpack_from("<8sIII", packet, 8)
    if echoed != transaction:
        return None
    if echoed_arg != argument and not (packet[5] and echoed_arg in error_arguments):
        return None
    if packet[5]:
        raise ValueError(ERRORS.get(packet[5], f"设备升级错误 {packet[5]}"))
    batch_frames = struct.unpack_from("<H", packet, 60)[0] if op == STATUS else 0
    return Reply(packet[6], bool(packet[7]), offset, nonce, packet[28:60], batch_frames)


class UsbLink:
    def __init__(self, write, replies):
        self.write = write
        self.replies = replies

    def exchange(self, packet, decode, timeout):
        self.write(frame_wire(packet))
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                reply = decode(self.replies.get(timeout=remaining))
            except queue.Empty:
                break
            if reply is not None:
                return reply
        raise TimeoutError("设备未确认固件数据。")


class HttpLink:
    def __init__(self, address):
        self.address = address
        self.connection = None

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def exchange(self, packet, decode, timeout, *, path="/update"):
        if self.connection is None:
            self.connection = http.client.HTTPConnection(self.address, 9001, timeout=timeout)
        else:
            self.connection.timeout = timeout
            if self.connection.sock is not None:
                self.connection.sock.settimeout(timeout)
        try:
            self.connection.request("POST", path, packet, {"Content-Type": "application/octet-stream"})
            with self.connection.getresponse() as response:
                reply = response.read(65)
                if path == "/update/batch" and 400 <= response.status < 500:
                    raise ValueError(f"设备拒绝批量升级请求（HTTP {response.status}）。")
                if response.status != 200:
                    raise ConnectionError(f"设备升级接口返回 HTTP {response.status}。")
            decoded = decode(reply)
            if decoded is not None:
                return decoded
            raise ConnectionError("设备的升级回复无法校验。")
        except (OSError, http.client.HTTPException, ValueError):
            self.close()
            raise

    def write_batch(self, transaction, image, start, end):
        offsets = range(start, end, CHUNK_SIZE)
        packet = b"".join(request_frame(DATA, transaction, offset, image[offset:min(offset + CHUNK_SIZE, end)])
                          for offset in offsets)

        def decode(data):
            return decode_reply(data, DATA, transaction, offsets[-1], error_arguments=offsets)

        return self.exchange(packet, decode, timeout=8, path="/update/batch")


@contextmanager
def open_link(device, mode, port):
    if mode == "wifi":
        link = HttpLink(port)
        try:
            yield link
        finally:
            link.close()
    else:
        with device.upgrade_transport() as (write, replies):
            yield UsbLink(write, replies)


def transact(link, op, transaction=b"\0" * 8, argument=0, payload=b"", *, attempts=5):
    packet = request_frame(op, transaction, argument, payload)
    timeout = 8 if op == VERIFY else 1.5
    return exchange_with_retry(link, packet, lambda data: decode_reply(data, op, transaction, argument),
                               timeout, attempts)


def exchange_with_retry(link, packet, decode, timeout, attempts):
    for attempt in range(attempts):
        try:
            return link.exchange(packet, decode, timeout)
        except (OSError, http.client.HTTPException):
            if attempt + 1 == attempts:
                raise
            time.sleep(min(0.2 * (attempt + 1), 0.8))


def upload(link, image, progress):
    status = transact(link, STATUS, attempts=3)
    if not status.confirmed:
        raise ValueError("设备尚未完成启动确认。")
    digest = hashlib.sha256(image).digest()
    transaction = digest[:8]
    reply = transact(link, BEGIN, transaction, len(image), digest)
    offset = reply.offset
    if offset > len(image) or reply.boot_nonce != status.boot_nonce:
        raise ValueError("设备返回了错误的固件续传偏移。")
    batch_frames = min(status.batch_frames, MAX_BATCH_FRAMES) if isinstance(link, HttpLink) else 0
    stalled_attempts = 0
    while offset < len(image):
        end = min(len(image), offset + (batch_frames or 1) * CHUNK_SIZE)
        if batch_frames:
            try:
                reply = link.write_batch(transaction, image, offset, end)
            except (OSError, http.client.HTTPException):
                stalled_attempts += 1
                if stalled_attempts >= 5:
                    raise
                time.sleep(min(0.2 * stalled_attempts, 0.8))
                # A TCP failure can occur after any frame was written, including the final ACK.
                resume = transact(link, BEGIN, transaction, len(image), digest)
                if (resume.boot_nonce != status.boot_nonce or not offset <= resume.offset <= end or
                        (resume.offset != end and (resume.offset - offset) % CHUNK_SIZE)):
                    raise ValueError("设备报告的续传位置与当前升级批次不一致。")
                if resume.offset > offset:
                    stalled_attempts = 0
                    offset = resume.offset
                    progress("传输并写入固件", 10 + offset * 75 // len(image))
                continue
        else:
            reply = transact(link, DATA, transaction, offset, image[offset:end], attempts=10)
        if reply.offset != end or reply.boot_nonce != status.boot_nonce:
            raise ValueError("设备确认的写入偏移与文件不一致。")
        offset = end
        stalled_attempts = 0
        progress("传输并写入固件", 10 + offset * 75 // len(image))
    progress("读回校验固件", 87)
    reply = transact(link, VERIFY, transaction)
    if reply.offset != len(image) or reply.state != 2:
        raise ValueError("设备未确认完整固件的校验结果。")
    try:
        transact(link, REBOOT, transaction, attempts=2)
    except (OSError, http.client.HTTPException):
        # On USB or Wi-Fi the restart can tear the connection down before its ACK arrives.
        pass
    return status.boot_nonce
