// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause
#pragma once

#include <array>
#include <cstdint>

namespace omnilink {

enum class Side { left, right };
inline constexpr std::uint8_t all_axes_mask = 0x7f;
using JointAngles = std::array<double, 7>;
struct ArmAngles {
    JointAngles right, left;
};

}  // namespace omnilink
