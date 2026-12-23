// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause
#pragma once

// For local measured snapshots and per-reader keys see <omnilink/device.hpp>.
#include "types.hpp"
#include <memory>
#include <optional>
#include <string>

#include <nlohmann/json.hpp>

namespace omnilink {

// One instance per calling thread. The serial port belongs to omnilink-service.
class Client {
public:
    explicit Client(std::string host = "127.0.0.1", std::string port = "8790", std::string token = {});
    ~Client();
    Client(const Client&) = delete;
    Client& operator=(const Client&) = delete;

    // Wait for the next feedback snapshot. Throws on timeout or connection loss.
    nlohmann::json read_feedback();
    // Controller settings include scale, fine, clutch_mask and clutch_held.
    nlohmann::json motion_profile();
    nlohmann::json set_fine_rate(int percent);
    // J1–J7 in degrees, anchored independently per client. Throws on stale data.
    JointAngles read_scaled_joints(Side side = Side::right);
    ArmAngles read_scaled_arms();
    // Pause following first. Returns measured angles and retains the current gain.
    JointAngles align_to_real(Side side = Side::right);
    ArmAngles align_arms_to_real();
    // Call each tick while held. Switch to scaled reads on release. Enforce follower limits.
    JointAngles smooth_align_to_real(Side side = Side::right);
    ArmAngles smooth_align_arms_to_real();
    nlohmann::json status() const;
    nlohmann::json device_info() const;
    // Returns std::nullopt until the connected device has reported its identifier.
    std::optional<std::string> serial_number() const;
    nlohmann::json errors() const;
    nlohmann::json ports() const;
    nlohmann::json connect_device(const std::string& port) const;
    nlohmann::json connect_wifi(const std::string& address) const;
    // Explicit service-wide disconnect. Destroying this client only releases its streams.
    nlohmann::json disconnect_device() const;
    nlohmann::json wifi_status() const;
    nlohmann::json configure_wifi(const std::string& ssid, const std::string& password = "") const;
    nlohmann::json query_zero(Side side) const;
    nlohmann::json zero(Side side, std::uint8_t mask = all_axes_mask) const;
    nlohmann::json restore_zero(Side side, std::uint8_t mask = all_axes_mask) const;
    nlohmann::json undo_zero(Side side, std::uint8_t mask, const std::string& undo_token) const;
    // Terminal link pose in base_link. Supplied angles are J1–J7 in degrees.
    nlohmann::json cartesian_pose(Side side) const;
    nlohmann::json cartesian_pose(Side side, const std::array<double, 7>& angles_deg) const;

private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace omnilink
