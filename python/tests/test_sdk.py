# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: Apache-2.0

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fake_device import FakeDevice, angle_payload, zero_status_payload  # noqa: E402

from omnilink import ErrorCode, OmniLink, Unwrapper, ZeroCommandError  # noqa: E402
from omnilink import device  # noqa: E402
from omnilink import protocol as p  # noqa: E402

ANGLE_FIXTURES = {
    "right": "5aa503402a000000582b560a030000000700000000000000000000000100020003000400050006000700"
             "640038ff4f46b0b900009411d8dc7f5f0300000031b2",
    "left": "5aa504402a000000582b560a030000000700000001000000000000000100020003000400050006000700"
            "640038ff4f46b0b900009411d8dc7f5f030000006c64",
}


def test_cobs_roundtrip():
    for data in (bytes(64), bytes(range(256)) * 2, b"\x01\x00\x02"):
        assert p.cobs_decode(p.cobs_encode(data)) == data


def test_angle_frame_matches_firmware_layout():
    cdeg = [100, -200, 17999, -18000, 0, 4500, -9000]
    for side, payload in ANGLE_FIXTURES.items():
        f = p.parse_angle(bytes.fromhex(payload))
        assert f.side == side and f.usb_sequence == 42
        assert f.zero_revision == 3 and f.snapshot_sequence == 7
        assert list(f.angle_cdeg) == cdeg
        assert f.valid_mask == 0x5F
        assert f.angles_deg()[5] is None and f.angles_deg()[0] == 1.0


def test_parse_rejects_bad_crc_and_side_mismatch():
    payload = bytearray(angle_payload("right", 1, [0] * 7))
    payload[30] ^= 1
    assert p.parse_angle(bytes(payload)) is None
    payload = bytearray(angle_payload("right", 1, [0] * 7))
    payload[2] = 4                                   # 版本说左臂, 侧别字段说右臂
    payload[62:] = p.crc16(bytes(payload[:62])).to_bytes(2, "little")
    assert p.parse_angle(bytes(payload)) is None


def test_zero_command_matches_firmware_layout():
    for side, version, crc in [("right", "01", "24e1"), ("left", "02", "d43c")]:
        expected = bytes.fromhex(f"075a43{version}4034120103017f" + "01" * 51 + "03" + crc + "00")
        assert p.zero_command(0x1234, p.ZERO_SET, 0x7F, side) == expected
    with pytest.raises(ValueError):
        p.zero_command(1, p.ZERO_QUERY, 1, "right")


def test_splitter_resyncs_after_garbage():
    s = p.FrameSplitter()
    good = angle_payload("left", 5, [1] * 7)
    frames = list(s.feed(b"\x07\x01\x02" + b"\x00" + p.frame_wire(good)))
    assert frames == [good]


def test_device_reads_both_sides_and_counts_gaps():
    fake = FakeDevice()
    with OmniLink(fake, heartbeat_s=0.05) as dev:
        fake.emit_both()
        dev.wait_for_data(timeout=1)
        fake.seq["right"] += 3                       # 丢 3 帧
        fake.angles["right"][0] = 1234
        fake.emit("right")
        _wait(lambda: dev.get("right").frame.angle_cdeg[0] == 1234)
        assert dev.stats.sequence_gaps["right"] == 1
        time.sleep(0.15)
    assert b"\x00" in fake.received                  # 心跳


def test_diagnostics_for_no_data_stale_and_encoder_faults():
    fake = FakeDevice()
    with OmniLink(fake) as dev:
        reading, (issue,) = dev.get_with_diagnostics("left")
        assert reading is None and issue.code == ErrorCode.NO_ANGLE_DATA
        fake._push(p.frame_wire(angle_payload(
            "left", 1, [100] * 7, valid=0x78, storage_flags=5, nack=0x03, bus_error=0x02
        )))
        dev.wait_for_data(("left",), timeout=1)
        reading, issues = dev.get_with_diagnostics("left", max_age=1)
        assert reading.frame.nack_mask == 0x03
        assert reading.frame.angles_deg() == (None, None, None, 1.0, 1.0, 1.0, 1.0)
        assert [(issue.code, issue.axis_mask) for issue in issues] == [
            (ErrorCode.ENCODER_NACK, 0x01),
            (ErrorCode.ENCODER_BUS_ERROR, 0x02),
            (ErrorCode.ENCODER_INVALID, 0x04),
            (ErrorCode.ZERO_STORAGE_LOAD_ERROR, 0),
        ]
        _wait(lambda: reading.age > 0)
        reading, (issue,) = dev.get_with_diagnostics("left", max_age=0)
        assert reading is None and issue.code == ErrorCode.STALE_ANGLE_DATA
        fake.emit("left")
        _wait(lambda: dev.get("left").frame.usb_sequence == 0)
        assert dev.get_with_diagnostics("left")[1] == ()


def test_open_errors_have_codes(monkeypatch):
    monkeypatch.setattr(device, "find_ports", lambda: [])
    with pytest.raises(ConnectionError) as caught:
        OmniLink.open()
    assert caught.value.code == ErrorCode.DEVICE_NOT_FOUND
    monkeypatch.setattr(device, "find_ports", lambda: ["COM1", "COM2"])
    with pytest.raises(ConnectionError) as caught:
        OmniLink.open()
    assert caught.value.code == ErrorCode.MULTIPLE_DEVICES

    def busy(port):
        raise OSError("port busy")

    monkeypatch.setattr(device, "open_serial", busy)
    with pytest.raises(ConnectionError) as caught:
        OmniLink.open("COM1")
    assert caught.value.code == ErrorCode.SERIAL_OPEN_FAILED


def test_zero_roundtrip():
    fake = FakeDevice()
    fake.angles["left"] = [1000] * 7
    with OmniLink(fake) as dev:
        st = dev.zero("left")
        assert st.ok and st.active_mask == 0x7F and st.revision == 1
        fake.emit("left")
        _wait(lambda: dev.get("left") is not None)
        assert dev.get("left").frame.angles_deg() == (0.0,) * 7


def test_zero_error_preserves_firmware_status():
    class StorageFailure(FakeDevice):
        def _answer(self, frame):
            request_id = int.from_bytes(frame[4:8], "little")
            payload = zero_status_payload("right", request_id, p.ZERO_SET, 4, 0x7F, 0, 0, storage_error=0x1102)
            self._push(p.frame_wire(payload))

    with OmniLink(StorageFailure()) as dev, pytest.raises(ZeroCommandError) as caught:
        dev.zero("right")
    assert caught.value.code == ErrorCode.ZERO_COMMAND_FAILED
    assert caught.value.status.status == 4
    assert caught.value.status.storage_error == 0x1102


def test_zero_timeout_does_not_retry():
    fake = FakeDevice(answer_zero=False)
    with OmniLink(fake) as dev:
        with pytest.raises(TimeoutError) as caught:
            dev.wait_for_data(timeout=0.01)
        assert caught.value.code == ErrorCode.ANGLE_DATA_TIMEOUT
        with pytest.raises(TimeoutError) as caught:
            dev.zero("right", timeout=0.2)
        assert caught.value.code == ErrorCode.ZERO_REPLY_TIMEOUT
    assert fake.received.count(b"\x00") >= 1
    zc = [f for f in p.FrameSplitter().feed(bytes(fake.received)) if f[:2] == b"ZC"]
    assert len(zc) == 1


def test_disconnect_surfaces_error():
    fake = FakeDevice()
    dev = OmniLink(fake)
    fake.close()                                     # 模拟拔线
    _wait(lambda: dev.error is not None)
    with pytest.raises(ConnectionError) as caught:
        dev.wait_for_data(timeout=0.1)
    assert caught.value.code == ErrorCode.SERIAL_IO_ERROR
    _, (issue,) = dev.get_with_diagnostics("right")
    assert issue.code == ErrorCode.SERIAL_IO_ERROR
    dev.close()


def test_unwrap_crosses_180():
    u = Unwrapper(1)
    assert u([179.0]) == [179.0]
    assert u([-179.0]) == [181.0]
    assert u([None]) == [181.0]
    assert u([-170.0]) == [190.0]
    u.reset()
    assert u([-170.0]) == [-170.0]


def _wait(cond, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.005)
    raise AssertionError("condition not met")
