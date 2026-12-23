// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause
#pragma once

#include <array>
#include <cstdint>
#include <nlohmann/json.hpp>
#include <omnilink/sdk.h>

#include <algorithm>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace omnilink {

enum class Side { right = OMNILINK_RIGHT, left = OMNILINK_LEFT };
inline constexpr std::uint8_t all_axes_mask = 0x7f;
using JointAngles = std::array<double, 7>;
struct ArmAngles {
    JointAngles right, left;
};

inline constexpr std::uint16_t default_service_port = 8790;

// Invalid axes in measured output are empty optionals.
using MeasuredAngles = std::array<std::optional<double>, OMNILINK_AXES>;
struct JointState {
    MeasuredAngles angles_deg;
    std::uint8_t valid_mask;
    std::uint32_t sequence, snapshot_sequence, snapshot_time_us, sent_at_us;
    std::uint64_t received_at_ns;
    std::uint32_t device_time_us;  // compatibility alias for snapshot_time_us
};
struct JointStates { JointState right, left; };
struct MeasuredArms { MeasuredAngles right, left; };
struct SamplePage {
    std::vector<omnilink_sample> samples;
    std::uint64_t missing;
    omnilink_sample_cursor next;
};

class DeviceError : public std::runtime_error {
public:
    explicit DeviceError(int status, const std::string& detail = {})
        : std::runtime_error(detail.empty() ? "OmniLink device request failed (" + std::to_string(status) + ")"
                                            : detail), code(status) {}
    int code;
};
struct TimeoutError : DeviceError { TimeoutError() : DeviceError(OMNILINK_TIMEOUT) {} };
struct ConnectionError : DeviceError {
    explicit ConnectionError(int status, const std::string& detail = {}) : DeviceError(status, detail) {}
};

// One reader per instance. All timeouts are milliseconds, excluding transport overhead.
// The local SDK service must already be running. close() releases this reader only.
class Device {
public:
    // All factories take the HTTP port. Resolve the matching local binary listener once.
    static Device open(std::uint16_t port = default_service_port) {
        return Device(port, OMNILINK_AUTO, nullptr);
    }
    static Device open_usb(const std::string& name, std::uint16_t port = default_service_port) {
        return selected(port, OMNILINK_USB, name);
    }
    static Device open_wifi(const std::string& address, std::uint16_t port = default_service_port) {
        return selected(port, OMNILINK_WIFI, address);
    }
    static Device open_serial(const std::string& sn, std::uint16_t port = default_service_port) {
        return selected(port, OMNILINK_SERIAL_NUMBER, sn);
    }
    static std::vector<omnilink_device_info> discover(std::uint16_t port = default_service_port);
    ~Device();
    Device(Device&&) noexcept;
    Device& operator=(Device&&) noexcept;
    Device(const Device&) = delete;
    Device& operator=(const Device&) = delete;
    void close() noexcept;

    // A queued WebSocket message may be older than the current snapshot.
    nlohmann::json read_feedback();
    nlohmann::json status() const;
    nlohmann::json device_info() const;
    nlohmann::json errors(int limit = 200) const;
    nlohmann::json ports() const;

    // Explicit service-wide changes. Unlike open_usb/open_wifi these can replace
    // the device used by other readers. Reopen readers after a switch.
    nlohmann::json connect_device(const std::string& name);
    nlohmann::json connect_wifi(const std::string& address);
    nlohmann::json disconnect_device();
    nlohmann::json wifi_status() const;
    nlohmann::json configure_wifi(const std::string& ssid, const std::string& password = "") const;
    nlohmann::json query_zero(Side side) const;
    nlohmann::json zero(Side side, std::uint8_t mask = all_axes_mask) const;
    nlohmann::json restore_zero(Side side, std::uint8_t mask = all_axes_mask) const;
    nlohmann::json undo_zero(Side side, std::uint8_t mask, const std::string& token) const;
    nlohmann::json cartesian_pose(Side side) const;
    nlohmann::json cartesian_pose(Side side, const JointAngles& angles_deg) const;

    omnilink_feedback read_latest() {
        omnilink_feedback result;
        check(omnilink_read_latest(handle(), &result));
        return result;
    }
    std::optional<omnilink_feedback> wait_next(std::uint32_t timeout_ms = 3000) {
        omnilink_feedback result;
        int rc = omnilink_wait_next(handle(), timeout_ms, &result);
        if (rc == OMNILINK_TIMEOUT) return std::nullopt;
        check(rc);
        return result;
    }
    JointState read_state(Side side, std::uint32_t timeout_ms = 5000) {
        omnilink_joint_state result;
        check(omnilink_read_state(handle(), index(side), timeout_ms, &result));
        return state(result);
    }
    JointStates read_states(std::uint32_t timeout_ms = 5000) {
        omnilink_joint_state result[2];
        check(omnilink_read_states(handle(), timeout_ms, result));
        return {state(result[OMNILINK_RIGHT]), state(result[OMNILINK_LEFT])};
    }
    MeasuredAngles read_joints(Side side = Side::right, std::uint32_t timeout_ms = 5000) {
        return read_state(side, timeout_ms).angles_deg;
    }
    MeasuredArms read_arms(std::uint32_t timeout_ms = 5000) {
        auto both = read_states(timeout_ms);
        return {both.right.angles_deg, both.left.angles_deg};
    }
    SamplePage read_samples(Side side, omnilink_sample_cursor cursor = {}, std::uint32_t limit = 64) {
        if (!limit || limit > OMNILINK_MAX_SAMPLES) throw std::invalid_argument("Invalid sample limit");
        SamplePage page{{}, 0, cursor};
        page.samples.resize(limit);
        omnilink_sample_batch batch;
        check(omnilink_read_samples(handle(), index(side), &page.next, page.samples.data(), limit, &batch));
        page.samples.resize(batch.count);
        page.missing = batch.missing;
        return page;
    }
    std::optional<std::string> serial_number() {
        char value[OMNILINK_SERIAL_NUMBER_CAPACITY];
        check(omnilink_serial_number(handle(), value));
        if (!value[0]) return std::nullopt;
        return std::string(value);
    }
    std::optional<omnilink_motion_profile> motion_profile(std::uint32_t timeout_ms = 0) {
        omnilink_motion_profile result;
        int rc = omnilink_wait_motion_profile(handle(), timeout_ms, &result);
        if (rc == OMNILINK_TIMEOUT) return std::nullopt;
        check(rc);
        return result;
    }
    omnilink_motion_profile set_fine_rate(int percent, const omnilink_motion_profile* expected = nullptr) {
        omnilink_motion_profile saved;
        check(omnilink_save_fine_rate(handle(), percent, expected, &saved));
        return saved;
    }
    void enable_fine_mode(double reach_ratio = 1., std::optional<double> target = std::nullopt) {
        if (target && *target == 0.) throw std::invalid_argument("Expected a positive target");
        check(omnilink_enable_fine_mode(handle(), reach_ratio, target.value_or(0.)));
    }
    void set_fine_pressed(bool pressed) { check(omnilink_set_fine_pressed(handle(), pressed)); }
    void set_clutch_pressed(bool pressed) { check(omnilink_set_clutch_pressed(handle(), pressed)); }
    void reset_scaled_joints(Side side = Side::right) {
        check(omnilink_reset_scaled_joints(handle(), index(side)));
    }
    JointAngles read_scaled_joints(Side side = Side::right, std::uint32_t timeout_ms = 5000) {
        JointAngles output;
        check(omnilink_wait_scaled_joints(handle(), index(side), timeout_ms, output.data()));
        return output;
    }
    JointAngles align_to_real(Side side = Side::right) { return single(side, omnilink_align_to_real); }
    JointAngles smooth_align_to_real(Side side = Side::right) { return single(side, omnilink_smooth_align_to_real); }
    ArmAngles read_scaled_arms(std::uint32_t timeout_ms = 5000) {
        return both([timeout_ms](auto* client, auto* data) {
            return omnilink_wait_scaled_arms(client, timeout_ms, data);
        });
    }
    ArmAngles align_arms_to_real() { return both(omnilink_align_arms_to_real); }
    ArmAngles smooth_align_arms_to_real() { return both(omnilink_smooth_align_arms_to_real); }

private:
    using Handle = std::unique_ptr<omnilink_client, decltype(&omnilink_close)>;
    struct Transport;
    std::unique_ptr<Transport> transport_;
    Transport& transport() const;
    Handle handle_;
    static void check(int rc) {
        if (rc == OMNILINK_OK) return;
        if (rc == OMNILINK_INVALID_ARGUMENT) throw std::invalid_argument("Invalid OmniLink argument");
        if (rc == OMNILINK_TIMEOUT) throw TimeoutError();
        if (rc == OMNILINK_UNAVAILABLE || rc == OMNILINK_DEVICE_REJECTED) throw ConnectionError(rc);
        throw DeviceError(rc);
    }
    static Handle allocate(std::uint16_t port) {
        omnilink_client* raw = nullptr;
        check(omnilink_open(port, &raw));
        return Handle(raw, omnilink_close);
    }
    Device(std::uint16_t port, unsigned kind, const char* target);
    static Device selected(std::uint16_t port, unsigned kind, const std::string& name) {
        if (name.find(char(0)) != std::string::npos) throw std::invalid_argument("Embedded NUL");
        return Device(port, kind, name.c_str());
    }
    omnilink_client* handle() {
        if (!handle_) throw ConnectionError(OMNILINK_UNAVAILABLE);
        return handle_.get();
    }
    static unsigned index(Side side) {
        if (side == Side::right) return OMNILINK_RIGHT;
        if (side == Side::left) return OMNILINK_LEFT;
        throw std::invalid_argument("Expected left or right");
    }
    static JointState state(const omnilink_joint_state& s) {
        JointState value{{}, s.valid_mask, s.sequence, s.snapshot_sequence, s.snapshot_time_us,
                         s.sent_at_us, s.received_at_ns, s.device_time_us};
        for (unsigned i = 0; i < OMNILINK_AXES; ++i)
            if (s.valid_mask & (1u << i)) value.angles_deg[i] = s.angles_deg[i];
        return value;
    }
    template<class Function> JointAngles single(Side side, Function read) {
        JointAngles output;
        check(read(handle(), index(side), output.data()));
        return output;
    }
    template<class Function> ArmAngles both(Function read) {
        double data[2][OMNILINK_AXES];
        check(read(handle(), data));
        ArmAngles result;
        std::copy_n(data[OMNILINK_RIGHT], OMNILINK_AXES, result.right.begin());
        std::copy_n(data[OMNILINK_LEFT], OMNILINK_AXES, result.left.begin());
        return result;
    }
};

}  // namespace omnilink
