# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

from dataclasses import dataclass

from lerobot.teleoperators.config import TeleoperatorConfig


@TeleoperatorConfig.register_subclass("omnilink")
@dataclass
class OmniLinkTeleopConfig(TeleoperatorConfig):
    """OMNILINK LITE 双臂主臂。

    --teleop.type=omnilink
    --teleop.service_url=http://127.0.0.1:8790
    --teleop.arms=both | left | right
    --teleop.mapping=映射文件.json          省略则输出主臂原始 7 轴角 (raw)
    """

    service_url: str = "http://127.0.0.1:8790"
    arms: str = "both"
    mapping: str | None = None
    # joint / ik 映射可选用 SDK 缩放后的输出，raw 始终保留实测值。
    device_scale: bool = False
    # raw 模式 (未给映射文件) 的输出单位; 映射文件里自带 unit
    unit: str = "deg"
    # 某侧最新数据超过这个时长视为断线, get_action() 报错 (秒)
    stale_timeout_s: float = 0.25
    connect_timeout_s: float = 5.0
