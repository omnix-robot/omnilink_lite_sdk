// Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <array>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>

namespace omnilink {

inline constexpr std::size_t axes = 7;
inline constexpr std::uint8_t all_axes_mask = 0x7f;
using Milliseconds = std::chrono::milliseconds;
using Clock = std::chrono::steady_clock;
using Angles = std::array<std::optional<double>, axes>;

enum class Side : std::uint8_t { right, left };
enum class ErrorCode {
    serial_open_failed, serial_io_error, serial_closed, no_angle_data, stale_angle_data,
    angle_data_timeout, encoder_nack, encoder_bus_error, encoder_invalid,
    zero_storage_unavailable, zero_storage_load_error, zero_reply_timeout, zero_command_failed
};

const char* to_string(ErrorCode code) noexcept;

struct Diagnostic {
    ErrorCode code{};
    std::uint8_t axis_mask{};  // Bit 0 through 6 select J1 through J7.
};

struct AngleFrame {
    Side side{};
    std::uint32_t usb_sequence{};
    std::uint32_t device_time_us{};
    std::uint32_t zero_revision{};
    std::uint32_t snapshot_sequence{};
    std::uint32_t snapshot_time_us{};
    std::array<std::uint16_t, axes> raw16{};
    std::array<std::int16_t, axes> angle_cdeg{};
    std::uint8_t zero_active_mask{};
    std::uint8_t valid_mask{};
    std::uint8_t storage_flags{};
    std::uint8_t nack_mask{};
    std::uint8_t bus_error_mask{};

    [[nodiscard]] Angles angles_deg() const noexcept;
};

struct ArmReading {
    AngleFrame frame;
    Clock::time_point received_at;
};

struct ReadResult {
    std::optional<ArmReading> reading;
    std::array<Diagnostic, 5> diagnostics{};
    std::size_t diagnostic_count{};
};

struct ArmStats {
    std::uint64_t angle_frames{};
    std::uint64_t sequence_gaps{};
};

enum class ZeroOperation : std::uint8_t { query, set, restore };

struct ZeroStatus {
    Side side{};
    std::uint32_t request_id{};
    ZeroOperation operation{};
    std::uint8_t status{};
    std::uint8_t requested_mask{};
    std::uint8_t active_mask{};
    std::uint32_t revision{};
    std::uint32_t first_usb_sequence{};
    std::uint8_t valid_mask{};
    std::uint8_t storage_flags{};
    std::uint32_t storage_error{};

    [[nodiscard]] bool ok() const noexcept { return status == 0; }
};

class Error : public std::runtime_error {
public:
    Error(ErrorCode code, const std::string& message);
    [[nodiscard]] ErrorCode code() const noexcept { return code_; }

private:
    ErrorCode code_;
};

class ZeroCommandError : public Error {
public:
    explicit ZeroCommandError(const ZeroStatus& status);
    [[nodiscard]] const ZeroStatus& status() const noexcept { return status_; }

private:
    ZeroStatus status_;
};

// Each instance tracks one arm and resets when its zero revision changes.
class Unwrapper {
public:
    [[nodiscard]] Angles update(const AngleFrame& frame) noexcept;
    void reset() noexcept;

private:
    Angles last_{};
    std::optional<Side> side_;
    std::uint32_t revision_{};
};

// One calling thread owns each device. poll() services both input and heartbeat.
class Device {
public:
    explicit Device(const std::string& port);
    ~Device();
    Device(const Device&) = delete;
    Device& operator=(const Device&) = delete;

    void close() noexcept;
    [[nodiscard]] bool is_open() const noexcept;
    std::size_t poll(Milliseconds timeout = Milliseconds{50});
    void wait_for_data(Milliseconds timeout = Milliseconds{3000});
    [[nodiscard]] ReadResult read(Side side, Milliseconds max_age = Milliseconds{200}) const;
    [[nodiscard]] ArmStats stats(Side side) const;
    [[nodiscard]] std::optional<ZeroStatus> zero_state(Side side) const;

    ZeroStatus query_zero(Side side, Milliseconds timeout = Milliseconds{5000});
    ZeroStatus zero(Side side, std::uint8_t mask = all_axes_mask, Milliseconds timeout = Milliseconds{5000});
    ZeroStatus restore_zero(Side side, std::uint8_t mask = all_axes_mask, Milliseconds timeout = Milliseconds{5000});

private:
    class Impl;
    std::unique_ptr<Impl> impl_;

    ZeroStatus zero_command(Side side, ZeroOperation operation, std::uint8_t mask, Milliseconds timeout);
};

}  // namespace omnilink
