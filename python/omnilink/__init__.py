# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""OMNILINK LITE 本地服务的客户端 SDK。

    import omnilink
    with omnilink.Client() as dev:
        dev.wait_for_data()
        print(dev.get("right").frame.angles_deg())
"""
from .client import Client, Feedback, ServiceError, ZeroResult, ZeroUndo
from .public_device import Device, JointState
from .device import ArmReading
from .errors import Diagnostic, ErrorCode, LinkError, SDKTimeoutError, ZeroCommandError
from .kinematics import forward_kinematics
from .cartesian import CartesianScaler
from .fine import FineMode
from .protocol import (ALL_AXES_MASK, AXES, SIDES, AngleFrame, MotionProfile, ZeroStatus,
                       parse_angle, parse_motion, parse_zero_status)
from .unwrap import Unwrapper

__all__ = ["Device", "JointState", "Client", "Feedback", "ServiceError", "ZeroResult", "ZeroUndo", "ArmReading", "AngleFrame", "forward_kinematics",
           "CartesianScaler", "FineMode", "MotionProfile", "parse_motion", "ZeroStatus", "parse_angle", "parse_zero_status", "Unwrapper", "AXES", "SIDES",
           "ALL_AXES_MASK", "Diagnostic", "ErrorCode", "LinkError", "SDKTimeoutError", "ZeroCommandError"]
__version__ = "1.0.10"
