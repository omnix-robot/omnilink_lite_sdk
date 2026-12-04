import hashlib
import struct
import zlib

import pytest

from omnilink.service import app_ota, esp32_upgrade


class DeviceLink:
    def __init__(self, image, resume_at=0, reject_hash=False):
        self.image = image
        self.flash = bytearray(image[:resume_at])
        self.lost_reply = False
        self.reject_hash = reject_hash
        self.writes = []
        self.rebooted = False
        self.verified = False

    def exchange(self, packet, decode, timeout):
        magic, version, op, transaction, argument, size = struct.unpack_from("<2sBB8sII", packet)
        data = packet[20:-4]
        assert (magic, version, size) == (b"OU", 1, len(data))
        assert struct.unpack_from("<I", packet, len(packet) - 4)[0] == zlib.crc32(packet[:-4])
        error = 0
        if op == app_ota.BEGIN:
            assert data == hashlib.sha256(self.image).digest()
            assert argument == len(self.image)
        elif op == app_ota.DATA:
            if argument < len(self.flash):
                assert self.flash[argument:argument + size] == data
            else:
                assert argument == len(self.flash)
                self.flash.extend(data)
                self.writes.append(argument)
                if not self.lost_reply:
                    self.lost_reply = True
                    raise ConnectionResetError("simulated ACK loss after the device wrote the block")
        elif op == app_ota.VERIFY:
            assert self.flash == self.image
            error = 6 if self.reject_hash else 0
            self.verified = error == 0
        elif op == app_ota.REBOOT:
            assert self.verified
            self.rebooted = True

        reply = bytearray(64)
        struct.pack_into("<4sBBBB8sIII", reply, 0, b"OR\x01\x40", op, error, 2 if self.verified else 1,
                         1, transaction, argument, len(self.flash), 73)
        struct.pack_into("<H", reply, 62, app_ota.crc16(reply[:62]))
        return decode(reply)


class BatchHttpDevice(app_ota.HttpLink):
    def __init__(self, image, *, capacity=32, disconnect_after=None, bad_ack=False, reject_at=None):
        self.device = DeviceLink(image)
        self.device.lost_reply = True
        self.capacity = capacity
        self.disconnect_after = disconnect_after
        self.bad_ack = bad_ack
        self.reject_at = reject_at
        self.batches = []
        self.resume_positions = []

    def exchange(self, packet, decode, timeout, *, path="/update"):
        if path == "/update":
            reply = self.device.exchange(packet, bytearray, timeout)
            if packet[3] == app_ota.STATUS:
                struct.pack_into("<H", reply, 60, self.capacity)
            if packet[3] == app_ota.BEGIN:
                self.resume_positions.append(len(self.device.flash))
        else:
            assert path == "/update/batch"
            position = 0
            starts = []
            self.batches.append(starts)
            while position < len(packet):
                start, size = struct.unpack_from("<II", packet, position + 12)
                assert 0 < size <= 1024
                starts.append(start)
                frame_size = 24 + size
                frame = packet[position:position + frame_size]
                assert frame[3] == app_ota.DATA
                assert frame[4:12] == hashlib.sha256(self.device.image).digest()[:8]
                reply = self.device.exchange(frame, bytearray, timeout)
                if start == self.reject_at:
                    reply[5] = 5
                    break
                if self.disconnect_after == len(self.device.writes):
                    self.disconnect_after = None
                    raise ConnectionResetError("disconnected after writing a frame")
                position += frame_size
            if self.bad_ack:
                struct.pack_into("<I", reply, 20, len(self.device.flash) + 1)
        struct.pack_into("<H", reply, 62, app_ota.crc16(reply[:62]))
        return decode(reply)


@pytest.mark.parametrize("disconnect_after", [3, 32, 35])
def test_http_batch_resumes_at_confirmed_frame_after_disconnect(monkeypatch, disconnect_after):
    monkeypatch.setattr(app_ota.time, "sleep", lambda _: None)
    image = bytes(range(256)) * 139 + b"last"
    link = BatchHttpDevice(image, capacity=64, disconnect_after=disconnect_after)
    app_ota.upload(link, image, lambda *_: None)

    assert link.resume_positions == [0, min(disconnect_after * 1024, len(image))]
    assert max(map(len, link.batches)) <= 32
    assert link.device.writes == list(range(0, len(image), 1024))
    assert link.device.flash == image
    assert link.device.rebooted


def test_http_uses_advertised_batch_size_and_preserves_legacy_transfer():
    image = bytes(7 * 1024 + 1)
    link = BatchHttpDevice(image, capacity=3)
    app_ota.upload(link, image, lambda *_: None)
    assert [len(batch) for batch in link.batches] == [3, 3, 2]
    legacy = BatchHttpDevice(image, capacity=0)
    app_ota.upload(legacy, image, lambda *_: None)
    assert not legacy.batches and legacy.device.rebooted


@pytest.mark.parametrize(("fault", "message"), [({"bad_ack": True}, "偏移"), ({"reject_at": 1024}, "写入固件失败")])
def test_batch_rejects_wrong_extent_and_reports_intermediate_flash_error(fault, message):
    link = BatchHttpDevice(bytes(4096), **fault)
    with pytest.raises(ValueError, match=message):
        app_ota.upload(link, link.device.image, lambda *_: None)
    assert not link.device.verified
    assert not link.device.rebooted


def test_upload_resumes_and_retries_a_lost_write_ack(monkeypatch):
    monkeypatch.setattr(app_ota.time, "sleep", lambda _: None)
    image = bytes(range(256)) * 12 + b"last"
    device = DeviceLink(image, resume_at=1024)

    assert app_ota.upload(device, image, lambda *_: None) == 73
    assert device.writes == [1024, 2048, 3072]
    assert device.lost_reply
    assert device.flash == image
    assert device.rebooted


def test_failed_readback_does_not_request_reboot(monkeypatch):
    monkeypatch.setattr(app_ota.time, "sleep", lambda _: None)
    image = bytes(1400)
    device = DeviceLink(image, reject_hash=True)

    with pytest.raises(ValueError, match="SHA-256"):
        app_ota.upload(device, image, lambda *_: None)
    assert not device.rebooted


def controller_image(project=b"omnilink-lite-rev1", size_code=4):
    header = bytearray(24)
    header[0:2] = b"\xe9\x01"
    header[3] = size_code << 4
    header[12] = 9
    header[23] = 1
    app = bytearray(256)
    struct.pack_into("<I", app, 0, esp32_upgrade.APP_MAGIC)
    app[16:20] = b"test"
    app[48:48 + len(project)] = project
    app[144:176] = bytes(range(32))
    data = header + struct.pack("<II", 0x3c000020, len(app)) + app
    checksum = 0xef
    for byte in app:
        checksum ^= byte
    data += bytes(15) + bytes([checksum])
    data += hashlib.sha256(data).digest()
    return data


def test_image_info_validates_segment_and_hash():
    data = controller_image()
    info = esp32_upgrade.image_info(data)
    assert info["target"] == "rev1"
    assert info["version"] == "test"
    assert info["elf_sha256"] == bytes(range(32))
    data[80] ^= 1
    with pytest.raises(ValueError):
        esp32_upgrade.image_info(data)


@pytest.mark.parametrize("project,capacity", [(b"other-controller", 4), (b"omnilink-lite-rev1", 3)])
def test_controller_revision_and_physical_capacity_must_both_match(project, capacity):
    with pytest.raises(ValueError):
        esp32_upgrade.image_info(controller_image(project, capacity))
