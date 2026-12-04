# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""主臂关节角 → 从臂动作。三种方式:

  raw    不映射: 直接输出主臂 7 轴连续角 (默认, 用户自己的程序/机器人插件再处理)
  joint  关节映射: 从臂每个关节取主臂某一轴, 乘方向/比例、加偏置、限位
  ik     逆解 (Poinsot): 主臂关节 → 末端位姿 → 从臂关节, 主从可以是不同构型

joint / ik 先算出从臂各关节角 (度), 再按每个键输出:
  - 默认: 按 unit 输出度或弧度
  - normalize: 很多 LeRobot 从臂插件收的是归一化值, 把 [lo, hi] 度线性映射到 -100..100 或 0..100
  - fixed: 不来自主臂的键 (例如暂时没有扳机时的夹爪), 每拍输出固定值
映射文件 (JSON) 每侧一段, 见 README "映射文件"。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

LEADER_AXES = 7
MODES = ("raw", "joint", "ik")
UNITS = ("deg", "rad")
NORM_TARGETS = {"m100_100": (-100.0, 100.0), "0_100": (0.0, 100.0)}


@dataclass
class JointRule:
    source: Optional[int]           # 主臂轴 1..7; None 表示固定值 offset
    sign: float = 1.0
    scale: float = 1.0
    offset: float = 0.0             # 度
    lo: float = -math.inf           # 度
    hi: float = math.inf

    def apply(self, leader_deg: Sequence[float]) -> float:
        base = 0.0 if self.source is None else leader_deg[self.source - 1]
        return min(max(self.sign * self.scale * base + self.offset, self.lo), self.hi)


@dataclass
class Normalize:
    lo: float                       # 从臂该轴行程 (度), 对应目标区间两端
    hi: float
    target: str = "m100_100"

    def forward(self, deg: float) -> float:
        a, b = NORM_TARGETS[self.target]
        t = (min(max(deg, self.lo), self.hi) - self.lo) / (self.hi - self.lo)
        return a + t * (b - a)

    def inverse(self, value: float) -> float:
        a, b = NORM_TARGETS[self.target]
        return self.lo + (value - a) / (b - a) * (self.hi - self.lo)


@dataclass
class ArmMapping:
    side: str
    keys: List[str]                                   # 由主臂算出的从臂动作键 (与 joints / Poinsot 从臂关节一一对应)
    rules: List[JointRule] = field(default_factory=list)          # joint 模式
    poinsot_config: Optional[Path] = None                         # ik 模式
    engage_deg: Optional[List[float]] = None                      # ik: 从臂起始关节角 (选逆解分支)
    leader_signs: List[float] = field(default_factory=lambda: [1.0] * LEADER_AXES)
    leader_offsets_deg: List[float] = field(default_factory=lambda: [0.0] * LEADER_AXES)
    normalize: Dict[str, Normalize] = field(default_factory=dict)
    fixed: Dict[str, float] = field(default_factory=dict)

    @property
    def all_keys(self) -> List[str]:
        return self.keys + [k for k in self.fixed if k not in self.keys]


@dataclass
class Mapping:
    mode: str
    unit: str
    arms: Dict[str, ArmMapping]

    @classmethod
    def raw(cls, sides: Sequence[str], unit: str = "deg") -> "Mapping":
        prefix = len(sides) > 1
        arms = {s: ArmMapping(s, [f"{s}_joint_{i}.pos" if prefix else f"joint_{i}.pos"
                                  for i in range(1, LEADER_AXES + 1)]) for s in sides}
        return cls("raw", unit, arms)

    @classmethod
    def load(cls, path: Path, sides: Sequence[str]) -> "Mapping":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        mode = data.get("mode", "joint")
        unit = data.get("unit", "deg")
        if mode not in MODES or unit not in UNITS:
            raise ValueError(f"{path}: mode 应为 {MODES}, unit 应为 {UNITS}")
        arms = {}
        for side in sides:
            block = data.get("arms", {}).get(side)
            if block is None:
                raise ValueError(f"{path}: 缺少 arms.{side}")
            arms[side] = _parse_arm(side, block, mode, path.parent)
        keys = [k for arm in arms.values() for k in arm.all_keys]
        duplicated = sorted({k for k in keys if keys.count(k) > 1})
        if duplicated:
            raise ValueError(f"{path}: 动作键重复 {duplicated} (双臂请加 left_/right_ 前缀)")
        return cls(mode, unit, arms)

    @property
    def keys(self) -> List[str]:
        return [k for arm in self.arms.values() for k in arm.all_keys]


def _parse_arm(side: str, block: dict, mode: str, base_dir: Path) -> ArmMapping:
    keys = list(block.get("keys") or [])
    if not keys:
        raise ValueError(f"arms.{side}.keys 不能为空 (填从臂机器人插件的动作键, 如 joint_1.pos)")
    arm = ArmMapping(side, keys,
                     leader_signs=_vector(block.get("leader_signs", [1.0] * LEADER_AXES), f"{side}.leader_signs"),
                     leader_offsets_deg=_vector(block.get("leader_offsets_deg", [0.0] * LEADER_AXES),
                                                f"{side}.leader_offsets_deg"))
    if mode == "joint":
        joints = block.get("joints")
        if not isinstance(joints, list) or len(joints) != len(keys):
            raise ValueError(f"arms.{side}.joints 应为与 keys 等长的列表")
        for j, rule in enumerate(joints):
            source = rule.get("from")
            if source is not None and not 1 <= int(source) <= LEADER_AXES:
                raise ValueError(f"arms.{side}.joints[{j}].from 应为 1..{LEADER_AXES} 或 null")
            arm.rules.append(JointRule(None if source is None else int(source),
                                       float(rule.get("sign", 1)), float(rule.get("scale", 1)),
                                       float(rule.get("offset", 0)),
                                       float(rule.get("min", -math.inf)), float(rule.get("max", math.inf))))
    elif mode == "ik":
        if "poinsot" not in block:
            raise ValueError(f"arms.{side}.poinsot: 需要 Poinsot 主从配置文件 (teleop.json)")
        arm.poinsot_config = (base_dir / block["poinsot"]).resolve()
        if "engage_deg" in block:
            arm.engage_deg = [float(v) for v in block["engage_deg"]]
            if len(arm.engage_deg) != len(keys):
                raise ValueError(f"arms.{side}.engage_deg 应与 keys 等长")
    for key, spec in (block.get("normalize") or {}).items():
        if key not in keys:
            raise ValueError(f"arms.{side}.normalize.{key}: 不在 keys 里")
        lo, hi = _range(spec.get("range"), f"arms.{side}.normalize.{key}.range")
        target = spec.get("to", "m100_100")
        if target not in NORM_TARGETS:
            raise ValueError(f"arms.{side}.normalize.{key}.to 应为 {tuple(NORM_TARGETS)}")
        arm.normalize[key] = Normalize(lo, hi, target)
    for key, value in (block.get("fixed") or {}).items():
        if key in keys:
            raise ValueError(f"arms.{side}.fixed.{key}: 已在 keys 里 (由主臂计算), 不能同时固定")
        arm.fixed[key] = float(value)
    return arm


def _range(values, name: str) -> Tuple[float, float]:
    if not isinstance(values, list) or len(values) != 2 or float(values[0]) >= float(values[1]):
        raise ValueError(f"{name} 应为 [下限, 上限] (度, 下限 < 上限)")
    return float(values[0]), float(values[1])


def _vector(values, name: str) -> List[float]:
    if len(values) != LEADER_AXES:
        raise ValueError(f"{name} 应有 {LEADER_AXES} 个数")
    return [float(v) for v in values]


class ArmMapper:
    """一侧的映射执行器。leader_deg 为该侧主臂 7 轴连续角 (度)。"""

    def __init__(self, mapping: Mapping, side: str):
        self.mode, self.unit = mapping.mode, mapping.unit
        self.arm = mapping.arms[side]
        self._ik = None
        self._need_engage = True
        self._seed_deg: Optional[List[float]] = self.arm.engage_deg
        if self.mode == "ik":
            self._ik = _load_poinsot(self.arm.poinsot_config)
            if self._ik.n != len(self.arm.keys):
                raise ValueError(f"{side}: Poinsot 从臂 {self._ik.n} 轴, keys 有 {len(self.arm.keys)} 个"
                                 " (夹爪等不由逆解算的键放到 fixed)")

    def set_follower_state(self, follower: Dict[str, float]) -> None:
        """从臂当前状态 (动作键 → 值, 与动作同单位/归一化)。下次接合时用来选逆解分支。"""
        if all(k in follower for k in self.arm.keys):
            self._seed_deg = [self._to_deg(k, float(follower[k])) for k in self.arm.keys]

    def reengage(self) -> None:
        """坐标系改变 (重新设零) 或用户请求时调用: 下一拍重新接合。"""
        self._need_engage = True

    def __call__(self, leader_deg: Sequence[float]) -> Dict[str, float]:
        keys = self.arm.keys
        if self.mode == "raw":
            return {k: self._from_deg(k, v) for k, v in zip(keys, leader_deg)}
        if self.mode == "joint":
            follower_deg = [rule.apply(leader_deg) for rule in self.arm.rules]
        else:
            follower_deg = [math.degrees(float(v)) for v in self._solve(leader_deg)]
        out = {k: self._from_deg(k, v) for k, v in zip(keys, follower_deg)}
        out.update(self.arm.fixed)
        return out

    def _solve(self, leader_deg: Sequence[float]):
        qm = [math.radians(s * v + o) for v, s, o in
              zip(leader_deg, self.arm.leader_signs, self.arm.leader_offsets_deg)]
        if self._need_engage or not self._ik.engaged:
            seed = None if self._seed_deg is None else [math.radians(v) for v in self._seed_deg]
            q = self._ik.engage(qm, seed)
            self._need_engage = False
            return q
        return self._ik.step(qm)

    def _from_deg(self, key: str, deg: float) -> float:
        norm = self.arm.normalize.get(key)
        if norm is not None:
            return norm.forward(deg)
        return math.radians(deg) if self.unit == "rad" else deg

    def _to_deg(self, key: str, value: float) -> float:
        norm = self.arm.normalize.get(key)
        if norm is not None:
            return norm.inverse(value)
        return math.degrees(value) if self.unit == "rad" else value


def _load_poinsot(path: Path):
    try:
        import poinsot
    except ImportError as exc:
        raise ImportError("ik 模式需要 Poinsot 逆解库: pip install 'lerobot_teleoperator_omnilink[ik]'") from exc
    try:
        from poinsot.cbackend import PoinsotC
        return PoinsotC.from_config(str(path))        # C 后端可用时更快, 结果与 Python 一致
    except Exception:  # noqa: BLE001  (没有编译 libpoinsot 时退回 Python 实现)
        return poinsot.Poinsot.from_config(str(path))
