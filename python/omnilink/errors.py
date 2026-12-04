# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""Stable SDK codes for serial, angle-data and zero-command errors."""
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .protocol import ZeroStatus


class ErrorCode(str, Enum):
    DEVICE_NOT_FOUND = "DEVICE_NOT_FOUND"
    MULTIPLE_DEVICES = "MULTIPLE_DEVICES"
    SERIAL_OPEN_FAILED = "SERIAL_OPEN_FAILED"
    SERIAL_IO_ERROR = "SERIAL_IO_ERROR"
    SERIAL_CLOSED = "SERIAL_CLOSED"
    NO_ANGLE_DATA = "NO_ANGLE_DATA"
    STALE_ANGLE_DATA = "STALE_ANGLE_DATA"
    ANGLE_DATA_TIMEOUT = "ANGLE_DATA_TIMEOUT"
    ENCODER_NACK = "ENCODER_NACK"
    ENCODER_BUS_ERROR = "ENCODER_BUS_ERROR"
    ENCODER_INVALID = "ENCODER_INVALID"
    ENCODER_MAGNET_HIGH = "ENCODER_MAGNET_HIGH"
    ENCODER_MAGNET_LOW = "ENCODER_MAGNET_LOW"
    ZERO_STORAGE_UNAVAILABLE = "ZERO_STORAGE_UNAVAILABLE"
    ZERO_STORAGE_LOAD_ERROR = "ZERO_STORAGE_LOAD_ERROR"
    ZERO_REPLY_TIMEOUT = "ZERO_REPLY_TIMEOUT"
    ZERO_COMMAND_FAILED = "ZERO_COMMAND_FAILED"


@dataclass(frozen=True)
class Diagnostic:
    code: ErrorCode
    message: str
    axis_mask: int = 0        # bit 0..6 = J1..J7; 0 means the issue has no axis mask


class LinkError(ConnectionError):
    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code


class SDKTimeoutError(TimeoutError):
    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code


class ZeroCommandError(RuntimeError):
    def __init__(self, status: "ZeroStatus"):
        super().__init__(f"{status.side} 零位命令失败: {status.text}")
        self.code = ErrorCode.ZERO_COMMAND_FAILED
        self.status = status
