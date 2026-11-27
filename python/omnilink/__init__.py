# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: Apache-2.0

"""OMNILINK LITE 上位机 SDK (只依赖 pyserial)。

    import omnilink
    with omnilink.OmniLink.open() as dev:
        dev.wait_for_data()
        print(dev.get("right").frame.angles_deg())
"""
from .device import ArmReading, LinkStats, OmniLink, find_ports, open_serial
from .errors import Diagnostic, ErrorCode, LinkError, SDKTimeoutError, ZeroCommandError
from .protocol import (ALL_AXES_MASK, AXES, SIDES, AngleFrame, ZeroStatus, parse_angle,
                       parse_zero_status)
from .unwrap import Unwrapper

__all__ = ["OmniLink", "ArmReading", "LinkStats", "find_ports", "open_serial", "AngleFrame",
           "ZeroStatus", "parse_angle", "parse_zero_status", "Unwrapper", "AXES", "SIDES",
           "ALL_AXES_MASK", "Diagnostic", "ErrorCode", "LinkError", "SDKTimeoutError", "ZeroCommandError"]
__version__ = "0.1.0"
