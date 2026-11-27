# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass

from lerobot.teleoperators.config import TeleoperatorConfig


@TeleoperatorConfig.register_subclass("omnilink")
@dataclass
class OmniLinkTeleopConfig(TeleoperatorConfig):
    """OMNILINK LITE 双臂主臂。

    --teleop.type=omnilink
    --teleop.port=COM12 | /dev/ttyACM0     省略则按 USB ID 自动查找
    --teleop.arms=both | left | right
    --teleop.mapping=映射文件.json          省略则输出主臂原始 7 轴角 (raw)
    """

    port: str | None = None
    arms: str = "both"
    mapping: str | None = None
    # raw 模式 (未给映射文件) 的输出单位; 映射文件里自带 unit
    unit: str = "deg"
    # 某侧最新数据超过这个时长视为断线, get_action() 报错 (秒)
    stale_timeout_s: float = 0.25
    connect_timeout_s: float = 5.0
