"""Check acquisition, skipped frames between calls, and per-reader scaled output."""

import struct

import pytest

from fake_device import FakeDevice, angle_payload
from omnilink import Client, Device, MotionProfile, protocol as p
from omnilink.device import OmniLink
from omnilink.motion import MotionTracker
from omnilink.service.binary_feedback import BinaryFeedback
from omnilink.service.motion import MotionSession


BOOT = 2**63 + 17


def status(revision=1, mode=1, fine=30, boot=BOOT, clutch=None):
    frame = bytearray(64)
    frame[:4] = b"MS\x01\x40"
    frame[10:13] = bytes((100, fine, mode))
    if clutch is not None:
        frame[2], frame[13] = 2, clutch
        struct.pack_into("<I", frame, 28, 1)
    struct.pack_into("<IQ", frame, 16, revision, boot)
    struct.pack_into("<H", frame, 62, p.crc16(frame[:62]))
    return bytes(frame)


def angle(value, side="right", seq=1, **kw):
    return angle_payload(side, seq, [700, 600, 500, 400, 300, 200, value], **kw)


@pytest.fixture
def device(monkeypatch):
    # Keep the public Client parsing/locking path, but feed WS snapshots deterministically.
    monkeypatch.setattr(Client, "_start_feedback", lambda self: None)
    with Device() as client:
        client._generation = 5
        yield client


def publish(client, motion, generation=5):
    arms = {side: {"diagnostics": [], "age_ms": None} for side in p.SIDES}
    client._update({"state": "connected", "generation": generation, "error": None,
                    "motion": motion, "arms": arms})


def test_malformed_or_out_of_order_profile():
    assert p.parse_motion(status()) == MotionProfile(BOOT, 1, 100, 30, 1)
    for frame in (status(0), status(boot=0), status(mode=2), status(fine=9), status(fine=101),
                  status()[:-1], status()[:-2] + b"\0\0"):
        assert p.parse_motion(frame) is None
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status(0xFFFFFFFF)), 0)
    tracker.update(p.parse_motion(status(1, 0)), 1)
    tracker.update(p.parse_motion(status(0xFFFFFFFE)), 2)
    tracker.update(p.parse_motion(status(1, 1)), 3)
    assert tracker.profile.scale == 1
    assert tracker.snapshot(3.5) is None


def test_scale_is_applied_at_acquisition_and_raw_angles_are_intact(device):
    with OmniLink(FakeDevice(identify=False)) as source, Client() as second:
        source._observe_boot(True, BOOT)
        source._dispatch(status(boot=1))
        assert source.motion_snapshot() is None
        source._dispatch(status())
        source._dispatch(angle(6000))
        publish(device, source.motion_snapshot())
        assert device.read_scaled_joints() == [60, 2, 3, 4, 5, 6, 7]
        assert device.motion_profile().boot == BOOT
        source._dispatch(angle(7000, seq=2))
        source._dispatch(status(2, 0))
        source._dispatch(angle(-1000, seq=2))  # duplicate sequence
        publish(second, source.motion_snapshot())
        assert second.read_scaled_joints()[0] == 70
        source._dispatch(angle(7500, seq=3))
        for reader in (device, second):
            publish(reader, source.motion_snapshot())
        assert source.get("right").frame.angles_deg()[-1] == 75
        assert device.read_scaled_joints()[0] == 68
        assert device.read_scaled_joints()[0] == 68
        assert second.read_scaled_joints()[0] == 75
        assert device.motion_profile().scale == 1
        source._observe_boot(True, BOOT + 1)
        assert source.motion_snapshot() is None


def test_two_arms_and_wrap(device):
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)
    for index, (r, l) in enumerate([(17900, -17900), (-17900, 17900)]):
        now = index * .01
        for side, value in (("right", r), ("left", l)):
            tracker.add(p.parse_angle(angle(value, side, index)), now)
        publish(device, tracker.snapshot(now))
        pair = device.read_scaled_arms()
        assert pair["right"][0] == 179 + .6 * index
        assert pair["left"][0] == -179 - .6 * index
    device.reset_scaled_joints("left")
    assert device.read_scaled_joints("left")[0] == 179
    assert device.read_scaled_joints("right")[0] == 179.6


def test_align_samples_now_and_keeps_other_arms_and_readers_independent(device):
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)
    with Client() as other:
        def move(i, q):
            for side in p.SIDES:
                tracker.add(p.parse_angle(angle(q, side, i)), i / 100)
            for client in (device, other):
                publish(client, tracker.snapshot(i / 100))

        move(1, 6000)
        assert device.read_scaled_arms()["right"][0] == other.read_scaled_joints()[0] == 60
        move(2, 7000)
        assert device.read_scaled_joints()[0] == 63
        assert device.align_to_real() == [70, 2, 3, 4, 5, 6, 7]
        move(3, 7500)  # do not read at 70 again, the anchor must already be set
        pair = device.read_scaled_arms()
        assert pair["right"][0] == 71.5
        assert pair["left"][0] == other.read_scaled_joints()[0] == 64.5
        assert device.align_arms_to_real() == {s: [75, 2, 3, 4, 5, 6, 7] for s in p.SIDES}
        assert device.motion_profile().scale == .3


@pytest.mark.parametrize("fault", ["held", "mask", "missing", "stale", "profile"])
def test_failed_alignment_preserves_both_anchors(device, fault):
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)
    for i, q in enumerate((6000, 7000)):
        for side in p.SIDES:
            tracker.add(p.parse_angle(angle(q, side, i)), i / 100)
        publish(device, tracker.snapshot(i / 100))
        device.read_scaled_arms()
    data = tracker.snapshot(.02)
    if fault == "held":
        data["arms"]["left"]["clutch_held"] = True
    elif fault == "mask":
        data["clutch_mask"] = 1
    elif fault == "missing":
        del data["arms"]["left"]
    elif fault == "stale":
        data["arms"]["left"]["age"] = .21
    else:
        data["age"] = 2.5
    publish(device, data)
    with pytest.raises(ConnectionError if fault in ("held", "mask") else TimeoutError):
        device.align_arms_to_real(timeout=0)
    publish(device, tracker.snapshot(.03))
    assert [q[0] for q in device.read_scaled_arms().values()] == [63, 63]


def test_clutch_with_delayed_status_releases_without_catchup(device):
    assert p.parse_motion(status(clutch=4)) is None
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status(clutch=0)), 0)
    def pair(i, q, flags):
        for side in p.SIDES:
            frame = p.parse_angle(angle(q, side, i, storage_flags=flags | 3))
            assert frame.storage_flags == 3
            tracker.add(frame, i / 100)
        publish(device, tracker.snapshot(i / 100))
        return [v[0] for v in device.read_scaled_arms().values()]

    assert pair(1, 6000, 0) == [60, 60]
    assert pair(2, 7000, 0) == [63, 63]
    assert pair(3, 300, 128) == [63, 63]  # marker arrives before status
    tracker.update(p.parse_motion(status(2, mode=0, clutch=3)), .04)
    assert pair(4, -5500, 128) == [63, 63]
    assert device.motion_profile().clutch_held
    assert pair(5, -6000, 8) == [63, 63]  # first free sample
    assert pair(6, -5700, 8) == [66, 66]
    tracker.update(p.parse_motion(status(3, mode=0, clutch=0)), .07)
    assert pair(8, 15000, 16) == [66, 66]  # all held samples skipped
    assert pair(9, 15100, 16) == [67, 67]
    assert not device.motion_profile().clutch_held


def test_new_reader_cannot_engage_while_held(device):
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status(clutch=2)), 0)
    tracker.add(p.parse_angle(angle(1000, storage_flags=131)), 0)
    publish(device, tracker.snapshot(0))
    with pytest.raises(ConnectionError, match="离合"):
        device.read_scaled_joints()
    tracker.update(p.parse_motion(status(2, clutch=0)), .01)
    tracker.add(p.parse_angle(angle(4000, seq=2, storage_flags=11)), .01)
    publish(device, tracker.snapshot(.01))
    assert device.read_scaled_joints()[0] == 40


@pytest.mark.parametrize("interruption", ["invalid", "zero", "gap", "profile"])
def test_interruptions_require_new_anchor(device, interruption):
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)
    tracker.add(p.parse_angle(angle(6000)), 0)
    publish(device, tracker.snapshot(0))
    assert device.read_scaled_joints()[0] == 60
    now = 0.02
    if interruption == "invalid":
        tracker.add(p.parse_angle(angle(1234, valid=0)), .01)
    elif interruption == "gap":
        now = .3
    elif interruption == "profile":
        now = 3
        tracker.update(p.parse_motion(status()), now)
    tracker.add(p.parse_angle(angle(0, seq=2, zero_rev=int(interruption == "zero"))), now)
    publish(device, tracker.snapshot(now))
    with pytest.raises(ConnectionError):
        device.read_scaled_joints()
    assert device.align_to_real()[0] == 0
    assert device.read_scaled_joints()[0] == 0


def test_reader_timeout_requires_reset_even_if_collector_keeps_running(device):
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)
    tracker.add(p.parse_angle(angle(100)), 0)
    publish(device, tracker.snapshot(0))
    assert device.read_scaled_joints()[0] == 1
    publish(device, tracker.snapshot(.06))
    with pytest.raises(TimeoutError):
        device.read_scaled_arms(("right",), max_age=.05)
    tracker.add(p.parse_angle(angle(200, seq=2)), .07)
    publish(device, tracker.snapshot(.07))
    with pytest.raises(ConnectionError):
        device.read_scaled_joints()
    device.reset_scaled_joints()
    assert device.read_scaled_joints()[0] == 2


def test_missing_profile_stale_angles_and_wrong_generation(device):
    publish(device, None)
    assert device.motion_profile() is None
    with pytest.raises(TimeoutError):
        device.read_scaled_joints(timeout=0)
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)
    tracker.add(p.parse_angle(angle(100)), 0)
    publish(device, tracker.snapshot(.21))
    with pytest.raises(TimeoutError):
        device.read_scaled_joints(timeout=0)
    publish(device, tracker.snapshot(.01), generation=6)
    with pytest.raises(ConnectionError):
        device.read_scaled_joints()


def test_native_sessions_do_not_realign_on_reconnect_or_loss():
    tracker = MotionTracker()
    tracker.update(p.parse_motion(status()), 0)

    class Source:
        is_open = True
        now = 0

        def motion_snapshot(self):
            return tracker.snapshot(self.now)

    class Manager:
        generation = 7
        device = Source()

    session = MotionSession(Manager)
    assert session.query(0, 0, 0)["profile"]["scale"] == .3
    for i, value in enumerate((6000, 7000)):
        Manager.device.now = i / 100
        for side in p.SIDES:
            q = value if side == "right" else -value
            tracker.add(p.parse_angle(angle(q, side, i)), Manager.device.now)
        response = BinaryFeedback._motion_request(session, bytes((3, 0, 3 if i else 0)))
        header = struct.unpack_from("<4sBBH", response)
        assert header == (b"OLC1", 0, 0, 136)
        angles = struct.unpack_from("<14d", response, 24)
        assert angles[0] == 60 + 3*i and angles[7] == -angles[0]
    new_session = MotionSession(Manager)
    with pytest.raises(ConnectionError):
        new_session.query(3, 0, 3)
    assert new_session.query(1, 1, 3)["arms"]["right"][0] == 70
    with pytest.raises(ConnectionError):
        new_session.query(2, 0, 3)
    assert session.query(1, 0, 3)["arms"]["right"][0] == 63
    Manager.generation += 1
    assert BinaryFeedback._motion_request(session, bytes((1, 0, 3)))[4] == 4
    assert session.query(3, 1, 3)["arms"]["left"][0] == -70
    Manager.device.now = .25
    assert BinaryFeedback._motion_request(session, bytes((3, 0, 3)))[4] == 1
    assert BinaryFeedback._motion_request(session, bytes((0, 1, 3)))[4] == 2
