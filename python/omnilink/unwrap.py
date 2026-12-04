# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""角度展开: 设备输出单圈 [-180, 180), 逆解与机器人控制需要连续角 (不在 ±180° 处跳)。"""
from __future__ import annotations

from typing import List, Optional, Sequence


class Unwrapper:
    """逐轴把单圈角度展开成连续角。零位版本变化 (坐标系改变) 时调用 reset()。"""

    def __init__(self, axes: int):
        self._last: List[Optional[float]] = [None] * axes

    def reset(self) -> None:
        self._last = [None] * len(self._last)

    def __call__(self, wrapped_deg: Sequence[Optional[float]]) -> List[Optional[float]]:
        out: List[Optional[float]] = []
        for i, value in enumerate(wrapped_deg):
            last = self._last[i]
            if value is None:
                out.append(last)            # 无效轴沿用上一次的连续角 (从未有效则为 None)
                continue
            if last is None:
                cont = value
            else:
                delta = (value - last + 180.0) % 360.0 - 180.0
                cont = last + delta
            self._last[i] = cont
            out.append(cont)
        return out
