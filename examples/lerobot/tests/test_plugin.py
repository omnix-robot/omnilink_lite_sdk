# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

import json
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "python" / "tests"))
from fake_device import FakeDevice  # noqa: E402

import omnilink  # noqa: E402
from omnilink.device import OmniLink  # noqa: E402
from lerobot_teleoperator_omnilink import OmniLinkTeleop, OmniLinkTeleopConfig  # noqa: E402
from lerobot_teleoperator_omnilink.mapping import Mapping  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    dev = FakeDevice()
    for side in ("left", "right"):
        dev.zero_mask[side] = 0x7F
    monkeypatch.setattr(omnilink, "Client", lambda url: OmniLink(dev))
    return dev


def _teleop(tmp_path, fake, **kw):
    t = OmniLinkTeleop(OmniLinkTeleopConfig(id="t", calibration_dir=tmp_path, **kw))
    fake.emit_both()
    t.connect(calibrate=False)
    return t


def _settle(fake):
    fake.emit_both()
    time.sleep(0.05)


def test_plugin_is_discoverable_by_lerobot():
    from lerobot.teleoperators.config import TeleoperatorConfig
    from lerobot.teleoperators.utils import make_teleoperator_from_config
    from lerobot.utils.import_utils import register_third_party_plugins
    register_third_party_plugins()
    cfg = TeleoperatorConfig.get_choice_class("omnilink")(id="x")
    assert type(make_teleoperator_from_config(cfg)).__name__ == "OmniLinkTeleop"


def test_raw_keys_follow_lerobot_bimanual_convention(tmp_path, fake):
    t = _teleop(tmp_path, fake)
    keys = list(t.action_features)
    assert keys[0] == "left_joint_1.pos" and keys[-1] == "right_joint_7.pos" and len(keys) == 14
    single = OmniLinkTeleop(OmniLinkTeleopConfig(id="s", arms="right", calibration_dir=tmp_path))
    assert list(single.action_features)[0] == "joint_1.pos"
    t.disconnect()


def test_raw_action_unwraps_across_180(tmp_path, fake):
    fake.angles["right"][0] = 17900
    t = _teleop(tmp_path, fake, unit="deg")
    assert t.get_action()["right_joint_1.pos"] == pytest.approx(179.0)
    fake.angles["right"][0] = -17900                 # 实际转过 2°, 单圈值跳了 358°
    _settle(fake)
    assert t.get_action()["right_joint_1.pos"] == pytest.approx(181.0)
    t.disconnect()


def test_rad_unit(tmp_path, fake):
    fake.angles["left"][2] = 9000
    t = _teleop(tmp_path, fake, unit="rad")
    assert t.get_action()["left_joint_3.pos"] == pytest.approx(1.5707963, rel=1e-6)
    t.disconnect()


def test_joint_mapping_file(tmp_path, fake):
    mapping = {"mode": "joint", "unit": "deg", "arms": {"right": {
        "keys": ["a.pos", "b.pos", "c.pos"],
        "joints": [{"from": 2, "sign": -1, "offset": 5}, {"from": 4, "max": 30}, {"from": None, "offset": 7}]}}}
    path = tmp_path / "m.json"
    path.write_text(json.dumps(mapping))
    fake.angles["right"][1], fake.angles["right"][3] = 1000, 4500
    t = _teleop(tmp_path, fake, arms="right", mapping=str(path))
    assert t.get_action() == pytest.approx({"a.pos": -5.0, "b.pos": 30.0, "c.pos": 7.0})
    t.disconnect()


def test_mapping_file_errors_are_explicit(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"mode": "joint", "arms": {"right": {"keys": ["a.pos"], "joints": [{"from": 9}]}}}))
    with pytest.raises(ValueError, match="from"):
        Mapping.load(bad, ["right"])
    with pytest.raises(ValueError, match="arms.left"):
        Mapping.load(bad, ["left"])
    dup = tmp_path / "dup.json"
    arm = {"keys": ["joint_1.pos"], "joints": [{"from": 1}]}
    dup.write_text(json.dumps({"mode": "joint", "arms": {"left": arm, "right": arm}}))
    with pytest.raises(ValueError, match="重复"):
        Mapping.load(dup, ["left", "right"])
    examples = Path(__file__).resolve().parents[1] / "examples"
    assert len(Mapping.load(examples / "joint_mapping_6dof.json", ["right"]).keys) == 6


def test_stale_data_raises(tmp_path, fake):
    t = _teleop(tmp_path, fake, stale_timeout_s=0.05)
    time.sleep(0.1)                                   # 设备不再发帧
    with pytest.raises(TimeoutError):
        t.get_action()
    t.disconnect()


def test_invalid_axis_holds_last_value(tmp_path, fake):
    fake.angles["left"][6] = 1234
    t = _teleop(tmp_path, fake)
    assert t.get_action()["left_joint_7.pos"] == pytest.approx(12.34)
    fake.valid["left"] = 0x3F                         # 第 7 轴掉线
    fake.angles["left"][6] = 9999
    _settle(fake)
    assert t.get_action()["left_joint_7.pos"] == pytest.approx(12.34)
    t.disconnect()


def test_rezero_resets_unwrap(tmp_path, fake):
    fake.angles["right"][0] = 17900
    t = _teleop(tmp_path, fake)
    assert t.get_action()["right_joint_1.pos"] == pytest.approx(179.0)
    fake.angles["right"][0] = -17900
    _settle(fake)
    assert t.get_action()["right_joint_1.pos"] == pytest.approx(181.0)
    t._dev.zero("right")                             # 当前位置设为 0
    _settle(fake)
    assert t.get_action()["right_joint_1.pos"] == pytest.approx(0.0)
    t.disconnect()


def test_calibrate_zeroes_device(tmp_path, monkeypatch):
    dev = FakeDevice()
    monkeypatch.setattr(omnilink, "Client", lambda url: OmniLink(dev))
    monkeypatch.setattr("builtins.input", lambda *_: "")
    dev.angles["left"] = [500] * 7
    t = OmniLinkTeleop(OmniLinkTeleopConfig(id="c", calibration_dir=tmp_path))
    dev.emit_both()
    threading_emit = _Emitter(dev)
    t.connect()                                       # 未标定 → 自动走 calibrate()
    threading_emit.stop()
    assert dev.zero_mask == {"left": 0x7F, "right": 0x7F}
    _settle(dev)
    assert t.is_calibrated
    assert t.get_action()["left_joint_1.pos"] == pytest.approx(0.0)
    t.disconnect()


class _Emitter:
    """后台持续发帧, 模拟设备 (calibrate 之后要等新帧)。"""

    def __init__(self, dev):
        import threading
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, args=(dev,), daemon=True)
        self._t.start()

    def _run(self, dev):
        while not self._stop.wait(0.01):
            dev.emit_both()

    def stop(self):
        self._stop.set()
        self._t.join()


class _FakeIK:
    n = 2

    def __init__(self):
        self.calls, self.engaged = [], False

    def engage(self, qm, seed):
        self.calls.append(("engage", None if seed is None else [round(s, 6) for s in seed]))
        self.engaged = True
        return [qm[0], qm[1]]

    def step(self, qm):
        self.calls.append(("step", None))
        return [qm[0], qm[1]]


def test_ik_engage_step_and_reengage_on_rezero(tmp_path, fake, monkeypatch):
    import math
    from lerobot_teleoperator_omnilink import mapping as m
    ik = _FakeIK()
    monkeypatch.setattr(m, "_load_poinsot", lambda path: ik)
    cfg = {"mode": "ik", "unit": "rad", "arms": {"right": {
        "keys": ["a.pos", "b.pos"], "poinsot": "x.json", "engage_deg": [10, 20],
        "leader_signs": [-1, 1, 1, 1, 1, 1, 1], "leader_offsets_deg": [5, 0, 0, 0, 0, 0, 0]}}}
    path = tmp_path / "ik.json"
    path.write_text(json.dumps(cfg))
    fake.angles["right"][0] = 1000
    t = _teleop(tmp_path, fake, arms="right", mapping=str(path))
    assert t.feedback_features == {"a.pos": float, "b.pos": float}
    a = t.get_action()
    assert a["a.pos"] == pytest.approx(math.radians(-10 + 5))           # 主臂方向/偏置先于逆解
    assert ik.calls[0] == ("engage", [round(math.radians(10), 6), round(math.radians(20), 6)])
    t.get_action()
    assert ik.calls[-1][0] == "step"
    t.send_feedback({"a.pos": 0.5, "b.pos": -0.5})                       # 从臂当前姿态 (rad)
    t._dev.zero("right")                                                 # 重新设零 → 重新接合
    _settle(fake)
    t.get_action()
    assert ik.calls[-1] == ("engage", [0.5, -0.5])
    t.disconnect()


def test_scaled_ik_preserves_branch_and_does_not_iterate_on_gain_change(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from lerobot_teleoperator_omnilink import mapping as m

    ik = _FakeIK()
    monkeypatch.setattr(m, "_load_poinsot", lambda path: ik)
    path = tmp_path / "ik.json"
    path.write_text(json.dumps({"mode": "ik", "unit": "deg", "arms": {"right": {
        "keys": ["a", "b"], "poinsot": "pair.json", "leader_signs": [-1, 1, 1, 1, 1, 1, 1],
        "leader_offsets_deg": [5, 0, 0, 0, 0, 0, 0]}}}))
    dev = Mock(is_open=True)
    dev.read_scaled_arms.return_value = {"right": [60] + [0] * 6}
    monkeypatch.setattr(omnilink, "Client", lambda url: dev)
    t = OmniLinkTeleop(OmniLinkTeleopConfig(id="scaled", arms="right", calibration_dir=tmp_path,
                                            mapping=str(path), device_scale=True))
    t.connect(calibrate=False)
    try:
        for value in (60, 63, 63, 68):
            dev.read_scaled_arms.return_value = {"right": [value] + [0] * 6}
            assert t.get_action()["a"] == pytest.approx(-value + 5)
        assert [call[0] for call in ik.calls] == ["engage", "step", "step"]
        dev.smooth_align_arms_to_real.return_value = {"right": [69] + [0] * 6}
        assert t.get_action(align_held=True)["a"] == pytest.approx(-64)
        dev.smooth_align_arms_to_real.assert_called_once_with(t.sides, timeout=0, max_age=t.config.stale_timeout_s)
        dev.read_scaled_arms.return_value = dev.smooth_align_arms_to_real.return_value
        assert t.get_action()["a"] == pytest.approx(-64)
        assert [call[0] for call in ik.calls] == ["engage", "step", "step", "step"]
        dev.read_scaled_arms.side_effect = TimeoutError()
        with pytest.raises(TimeoutError):
            t.get_action()
        dev.read_scaled_arms.side_effect = None
        t.reengage()
        dev.reset_scaled_joints.assert_called_once_with("right")
        t.get_action()
        assert ik.calls[-1][0] == "engage"
        dev.align_arms_to_real.return_value = {"right": [75] + [0] * 6}
        assert t.align_to_real()["right"][0] == 75
        dev.align_arms_to_real.assert_called_once_with(t.sides, timeout=0, max_age=t.config.stale_timeout_s)
        dev.read_scaled_arms.return_value = dev.align_arms_to_real.return_value
        assert t.get_action()["a"] == pytest.approx(-70)
        assert ik.calls[-1][0] == "engage"
        dev.reset_scaled_joints.assert_called_once_with("right")
    finally:
        t.disconnect()


def test_scaled_raw_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="raw"):
        OmniLinkTeleop(OmniLinkTeleopConfig(id="raw", calibration_dir=tmp_path, device_scale=True))


def test_normalize_and_fixed_keys(tmp_path, fake):
    mapping = {"mode": "joint", "arms": {"right": {
        "keys": ["joint1.pos", "joint2.pos"],
        "joints": [{"from": 1}, {"from": 2}],
        "normalize": {"joint1.pos": {"range": [-150, 150]}, "joint2.pos": {"range": [0, 180], "to": "0_100"}},
        "fixed": {"gripper.pos": 0}}}}
    path = tmp_path / "n.json"
    path.write_text(json.dumps(mapping))
    fake.angles["right"][0], fake.angles["right"][1] = 7500, -3000      # 75°, -30° (低于行程, 夹到 0)
    t = _teleop(tmp_path, fake, arms="right", mapping=str(path))
    assert list(t.action_features) == ["joint1.pos", "joint2.pos", "gripper.pos"]
    assert t.get_action() == pytest.approx({"joint1.pos": 50.0, "joint2.pos": 0.0, "gripper.pos": 0.0})
    t.disconnect()


def test_normalize_inverse_feeds_ik_seed(tmp_path, fake, monkeypatch):
    from lerobot_teleoperator_omnilink import mapping as m
    ik = _FakeIK()
    monkeypatch.setattr(m, "_load_poinsot", lambda path: ik)
    cfg = {"mode": "ik", "arms": {"right": {"keys": ["a.pos", "b.pos"], "poinsot": "x.json",
           "normalize": {"a.pos": {"range": [-150, 150]}}, "fixed": {"gripper.pos": 30}}}}
    path = tmp_path / "ik.json"
    path.write_text(json.dumps(cfg))
    t = _teleop(tmp_path, fake, arms="right", mapping=str(path))
    t.send_feedback({"a.pos": 50.0, "b.pos": 10.0, "gripper.pos": 30})  # a: 归一化 50 → 75°
    t.get_action()
    import math
    assert ik.calls[0] == ("engage", [round(math.radians(75), 6), round(math.radians(10), 6)])
    t.disconnect()


def test_fixed_key_cannot_shadow_computed_key(tmp_path):
    bad = tmp_path / "b.json"
    bad.write_text(json.dumps({"mode": "joint", "arms": {"right": {
        "keys": ["a.pos"], "joints": [{"from": 1}], "fixed": {"a.pos": 1}}}}))
    with pytest.raises(ValueError, match="fixed"):
        Mapping.load(bad, ["right"])


def test_six_axis_preset_action_keys_and_normalization():
    preset = Path(__file__).resolve().parents[1] / "followers" / "six_axis"
    expected = [f"joint{i}.pos" for i in range(1, 7)] + ["gripper.pos"]
    for name in ("joint.json", "ik.json"):
        for side in ("left", "right"):
            m = Mapping.load(preset / name, [side])
            assert m.keys == expected                       # send_action 需要全部 7 个键
            arm = m.arms[side]
            assert arm.normalize["joint1.pos"].forward(150) == pytest.approx(100.0)
            assert arm.normalize["joint3.pos"].forward(-170) == pytest.approx(-100.0)
