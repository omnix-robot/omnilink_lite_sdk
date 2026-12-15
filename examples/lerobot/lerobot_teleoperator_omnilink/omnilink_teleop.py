# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""LeRobot 遥操作器: OMNILINK LITE 双臂主臂 (每侧 7 轴)。"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from lerobot.teleoperators.teleoperator import Teleoperator

import omnilink
from omnilink import ALL_AXES_MASK, Unwrapper

from .config_omnilink import OmniLinkTeleopConfig
from .mapping import UNITS, ArmMapper, Mapping

logger = logging.getLogger(__name__)
ARMS = {"both": ("left", "right"), "left": ("left",), "right": ("right",)}


class OmniLinkTeleop(Teleoperator):
    config_class = OmniLinkTeleopConfig
    name = "omnilink"

    def __init__(self, config: OmniLinkTeleopConfig):
        super().__init__(config)
        self.config = config
        if config.arms not in ARMS:
            raise ValueError(f"arms 应为 {tuple(ARMS)}")
        if config.unit not in UNITS:
            raise ValueError(f"unit 应为 {UNITS}")
        self.sides = ARMS[config.arms]
        self.mapping = (Mapping.load(Path(config.mapping), self.sides) if config.mapping
                        else Mapping.raw(self.sides, config.unit))
        if config.device_scale and self.mapping.mode == "raw":
            raise ValueError("使用缩放后的输出需要 joint 或 ik 映射，raw 保留实测角度")
        self._dev: Optional[omnilink.Client] = None
        self._mappers: Dict[str, ArmMapper] = {}
        self._unwrap = {s: Unwrapper(omnilink.AXES) for s in self.sides}
        self._previous_reading: Dict[str, omnilink.ArmReading] = {}
        self._scaled_actions: Dict[str, tuple[List[float], Dict[str, float]]] = {}
        self._warned_invalid: Dict[str, float] = {}

    # ---------------------------------------------------------------- 接口描述
    @property
    def action_features(self) -> dict:
        return {k: float for k in self.mapping.keys}

    @property
    def feedback_features(self) -> dict:
        # ik 模式接收从臂当前关节角, 用于接合时选逆解分支
        return {k: float for k in self.mapping.keys} if self.mapping.mode == "ik" else {}

    # ---------------------------------------------------------------- 连接
    @property
    def is_connected(self) -> bool:
        return self._dev is not None and self._dev.is_open

    def connect(self, calibrate: bool = True) -> None:
        if self.is_connected:
            raise RuntimeError(f"{self} 已连接")
        self._dev = omnilink.Client(self.config.service_url)
        try:
            self._dev.wait_for_data(self.sides, timeout=self.config.connect_timeout_s)
            if not self.is_calibrated and calibrate:
                self.calibrate()
            self.configure()
            if self.config.device_scale:
                self._dev.read_scaled_arms(self.sides, timeout=self.config.connect_timeout_s,
                                           max_age=self.config.stale_timeout_s)
        except BaseException:
            self.disconnect()
            raise
        logger.info(f"{self} connected")

    def disconnect(self) -> None:
        if self._dev is not None:
            self._dev.close()
            self._dev = None

    # ---------------------------------------------------------------- 标定 = 设备零位
    @property
    def is_calibrated(self) -> bool:
        """两侧 7 轴都已在设备上设过零位 (零位存在设备 NVS 里, 换电脑不用重标)。"""
        if self._dev is None:
            return False
        readings = [self._dev.get(s) for s in self.sides]
        return all(r is not None and r.frame.zero_active_mask == ALL_AXES_MASK for r in readings)

    def calibrate(self) -> None:
        """把主臂摆到 URDF 零位姿态 (双臂自然下垂) 后, 当前位置设为各轴 0°。"""
        input(f"\n{self}: 把主臂{'/'.join(self.sides)}摆到零位姿态 (双臂自然下垂), 按回车设零 ...")
        for side in self.sides:
            self._dev.zero(side, ALL_AXES_MASK)
            logger.info(f"{side} 零位已保存到设备")
        self._dev.wait_for_data(self.sides, timeout=self.config.connect_timeout_s)

    def configure(self) -> None:
        self._previous_reading.clear()
        self._scaled_actions.clear()
        for unwrap in self._unwrap.values():
            unwrap.reset()
        self._mappers = {s: ArmMapper(self.mapping, s) for s in self.sides}

    # ---------------------------------------------------------------- 数据
    def get_action(self, *, align_held: bool = False) -> Dict[str, float]:
        """Use align_held each tick to blend the scaled input without resetting IK."""
        if not self.is_connected:
            raise ConnectionError(f"{self} 未连接" + (f": {self._dev.error}" if self._dev and self._dev.error else ""))
        action: Dict[str, float] = {}
        if align_held and not self.config.device_scale:
            raise ValueError("平滑对齐需要启用 device_scale")
        if self.config.device_scale:
            read = self._dev.smooth_align_arms_to_real if align_held else self._dev.read_scaled_arms
            leaders = read(self.sides, timeout=0, max_age=self.config.stale_timeout_s)
            for side, leader in leaders.items():
                # Avoid iterating the IK solver on an unchanged input, including gain-only changes.
                cached = self._scaled_actions.get(side)
                if cached is None or cached[0] != leader:
                    self._scaled_actions[side] = (leader, self._mappers[side](leader))
                action.update(self._scaled_actions[side][1])
            return action
        for side in self.sides:
            action.update(self._mappers[side](self._leader_deg(side)))
        return action

    def send_feedback(self, feedback: Dict[str, Any]) -> None:
        for mapper in self._mappers.values():
            mapper.set_follower_state(feedback)

    def align_to_real(self) -> Dict[str, List[float]]:
        """暂停跟随后将所选各臂的缩放输出对齐真实姿态，返回 J1–J7 角度（度）。"""
        if not self.config.device_scale:
            raise ValueError("对齐缩放后的输出需要启用 device_scale")
        if not self.is_connected:
            raise ConnectionError("请先连接设备")
        angles = self._dev.align_arms_to_real(self.sides, timeout=0, max_age=self.config.stale_timeout_s)
        self._scaled_actions.clear()
        for mapper in self._mappers.values():
            mapper.reengage()
        return angles

    def reengage(self) -> None:
        """暂停跟随后显式重新接合，按当前姿态重新建立缩放起点和逆解分支。"""
        self._scaled_actions.clear()
        for side, mapper in self._mappers.items():
            if self.config.device_scale and self._dev is not None:
                self._dev.reset_scaled_joints(side)
            mapper.reengage()

    def _leader_deg(self, side: str) -> List[float]:
        reading = self._dev.get(side)
        if reading is None or reading.age > self.config.stale_timeout_s:
            age = "无数据" if reading is None else f"{reading.age * 1000:.0f} ms 未更新"
            raise TimeoutError(f"{self}: {side} 主臂{age}")
        frame = reading.frame
        previous = self._previous_reading.get(side)
        if previous is not None and reading.reference_changed_since(previous):
            # 设备上重新设了零位: 坐标系变了, 不是机械运动, 展开和逆解都从头开始
            self._unwrap[side].reset()
            self._mappers[side].reengage()
        self._previous_reading[side] = reading
        q = self._unwrap[side](frame.angles_deg())
        missing = [i + 1 for i, v in enumerate(q) if v is None]
        if missing:
            raise RuntimeError(f"{self}: {side} 主臂关节 {missing} 没有有效数据 (编码器离线?)")
        if frame.valid_mask != ALL_AXES_MASK:
            now = time.monotonic()
            if now - self._warned_invalid.get(side, 0.0) > 1.0:
                bad = [i + 1 for i in range(omnilink.AXES) if not frame.valid(i)]
                logger.warning(f"{self}: {side} 关节 {bad} 本帧无效, 沿用上一次的值")
                self._warned_invalid[side] = now
        return q
