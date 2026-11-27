// Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
// SPDX-License-Identifier: Apache-2.0
#include "serial.hpp"

#include <algorithm>
#include <cmath>
#include <random>

namespace omnilink {
namespace {

constexpr Milliseconds heartbeat_period{500};
using Payload = std::array<std::uint8_t, 64>;
using Packet = std::array<std::uint8_t, Payload{}.size() + 1>;
using WirePacket = std::array<std::uint8_t, Packet{}.size() + 1>;

std::uint16_t u16(const Payload& bytes, std::size_t offset) noexcept {
    return static_cast<std::uint16_t>(bytes[offset] | (bytes[offset + 1] << 8));
}

std::uint32_t u32(const Payload& bytes, std::size_t offset) noexcept {
    return u16(bytes, offset) | (std::uint32_t{u16(bytes, offset + 2)} << 16);
}

constexpr auto make_crc_table() {
    std::array<std::uint16_t, 256> table{};
    for (std::size_t i = 0; i < table.size(); ++i) {
        auto crc = static_cast<std::uint16_t>(i << 8);
        for (int bit = 0; bit < 8; ++bit) {
            crc = static_cast<std::uint16_t>((crc << 1) ^ (crc & 0x8000 ? 0x1021 : 0));
        }
        table[i] = crc;
    }
    return table;
}

std::uint16_t crc16(const Payload& bytes) noexcept {
    constexpr auto table = make_crc_table();
    std::uint16_t crc = 0xffff;
    for (std::size_t i = 0; i < 62; ++i) {
        crc = static_cast<std::uint16_t>((crc << 8) ^ table[(crc >> 8) ^ bytes[i]]);
    }
    return crc;
}

// A 64-byte payload always occupies 65 COBS bytes plus the zero delimiter.
bool decode(const Packet& encoded, Payload& decoded) noexcept {
    std::size_t read = 0;
    std::size_t written = 0;
    while (read < encoded.size()) {
        const std::size_t count = encoded[read++] - 1;
        if (count > encoded.size() - read || count > decoded.size() - written) {
            return false;
        }
        std::copy_n(encoded.data() + read, count, decoded.data() + written);
        read += count;
        written += count;
        if (read < encoded.size()) {
            if (written == decoded.size()) {
                return false;
            }
            decoded[written++] = 0;
        }
    }
    return written == decoded.size();
}

WirePacket encode_zero(Side side, ZeroOperation operation, std::uint8_t mask, std::uint32_t id) noexcept {
    Payload bytes{'Z', 'C', static_cast<std::uint8_t>(side == Side::left ? 2 : 1), 64};
    for (unsigned i = 0; i < 4; ++i) {
        bytes[4 + i] = static_cast<std::uint8_t>(id >> (8 * i));
    }
    bytes[8] = static_cast<std::uint8_t>(operation);
    bytes[9] = mask;
    const auto crc = crc16(bytes);
    bytes[62] = static_cast<std::uint8_t>(crc);
    bytes[63] = static_cast<std::uint8_t>(crc >> 8);
    WirePacket wire{};
    std::size_t code_index = 0;
    for (std::size_t i = 0; i < bytes.size(); ++i) {
        if (bytes[i] == 0) {
            wire[code_index] = static_cast<std::uint8_t>(i + 1 - code_index);
            code_index = i + 1;
        } else {
            wire[i + 1] = bytes[i];
        }
    }
    wire[code_index] = static_cast<std::uint8_t>(wire.size() - 1 - code_index);
    return wire;
}

std::size_t side_index(Side side) {
    if (side == Side::right) {
        return 0;
    }
    if (side == Side::left) {
        return 1;
    }
    throw std::invalid_argument("Invalid OMNILINK arm side");
}

std::optional<AngleFrame> decode_angle(const Payload& bytes) noexcept {
    const bool left = bytes[2] == 4;
    if ((bytes[2] != 3 && !left) || u32(bytes, 20) != static_cast<unsigned>(left)) {
        return std::nullopt;
    }
    AngleFrame frame{};
    frame.side = left ? Side::left : Side::right;
    frame.usb_sequence = u32(bytes, 4);
    frame.device_time_us = u32(bytes, 8);
    frame.zero_revision = u32(bytes, 12);
    frame.snapshot_sequence = u32(bytes, 16);
    frame.snapshot_time_us = u32(bytes, 24);
    for (std::size_t i = 0; i < axes; ++i) {
        frame.raw16[i] = u16(bytes, 28 + 2 * i);
        const int raw = u16(bytes, 42 + 2 * i);
        const int angle = raw < 32768 ? raw : raw - 65536;
        if (angle < -18000 || angle >= 18000) {
            return std::nullopt;
        }
        frame.angle_cdeg[i] = static_cast<std::int16_t>(angle);
    }
    frame.zero_active_mask = bytes[56];
    frame.valid_mask = bytes[57];
    frame.storage_flags = bytes[58];
    frame.nack_mask = bytes[59];
    frame.bus_error_mask = bytes[61];
    return frame;
}

ZeroStatus decode_zero(const Payload& bytes) noexcept {
    return {bytes[2] == 2 ? Side::left : Side::right, u32(bytes, 4),
            static_cast<ZeroOperation>(bytes[8]), bytes[9], bytes[10], bytes[11],
            u32(bytes, 12), u32(bytes, 16), bytes[56], bytes[57], u32(bytes, 58)};
}

Milliseconds remaining(Clock::time_point deadline) noexcept {
    return std::max(Milliseconds::zero(), std::chrono::ceil<Milliseconds>(deadline - Clock::now()));
}

}  // namespace

const char* to_string(ErrorCode code) noexcept {
    switch (code) {
        case ErrorCode::serial_open_failed: return "SERIAL_OPEN_FAILED";
        case ErrorCode::serial_io_error: return "SERIAL_IO_ERROR";
        case ErrorCode::serial_closed: return "SERIAL_CLOSED";
        case ErrorCode::no_angle_data: return "NO_ANGLE_DATA";
        case ErrorCode::stale_angle_data: return "STALE_ANGLE_DATA";
        case ErrorCode::angle_data_timeout: return "ANGLE_DATA_TIMEOUT";
        case ErrorCode::encoder_nack: return "ENCODER_NACK";
        case ErrorCode::encoder_bus_error: return "ENCODER_BUS_ERROR";
        case ErrorCode::encoder_invalid: return "ENCODER_INVALID";
        case ErrorCode::zero_storage_unavailable: return "ZERO_STORAGE_UNAVAILABLE";
        case ErrorCode::zero_storage_load_error: return "ZERO_STORAGE_LOAD_ERROR";
        case ErrorCode::zero_reply_timeout: return "ZERO_REPLY_TIMEOUT";
        case ErrorCode::zero_command_failed: return "ZERO_COMMAND_FAILED";
    }
    return "UNKNOWN_ERROR";
}

Error::Error(ErrorCode code, const std::string& message) : std::runtime_error(message), code_(code) {}

ZeroCommandError::ZeroCommandError(const ZeroStatus& status)
    : Error(ErrorCode::zero_command_failed, "Zero command rejected (status " + std::to_string(status.status) + ")"),
      status_(status) {}

Angles AngleFrame::angles_deg() const noexcept {
    Angles angles{};
    for (std::size_t i = 0; i < axes; ++i) {
        if (valid_mask & (1u << i)) {
            angles[i] = angle_cdeg[i] / 100.0;
        }
    }
    return angles;
}

Angles Unwrapper::update(const AngleFrame& frame) noexcept {
    if (side_ != frame.side || revision_ != frame.zero_revision) {
        last_ = {};
        side_ = frame.side;
        revision_ = frame.zero_revision;
    }
    const auto wrapped = frame.angles_deg();
    for (std::size_t i = 0; i < axes; ++i) {
        if (!wrapped[i]) {
            continue;
        }
        if (!last_[i]) {
            last_[i] = wrapped[i];
            continue;
        }
        double delta = std::fmod(*wrapped[i] - *last_[i] + 180.0, 360.0);
        if (delta < 0.0) {
            delta += 360.0;
        }
        *last_[i] += delta - 180.0;
    }
    return last_;
}

void Unwrapper::reset() noexcept {
    last_ = {};
    side_.reset();
}

class Device::Impl {
public:
    explicit Impl(const std::string& port) : serial(port), request_id(std::random_device{}()) {}

    std::size_t consume(const std::uint8_t* data, std::size_t length) {
        std::size_t accepted = 0;
        for (std::size_t i = 0; i < length; ++i) {
            const auto byte = data[i];
            if (byte == 0) {
                if (packet_size == packet.size()) {
                    accepted += dispatch();
                }
                packet_size = 0;
            } else if (packet_size < packet.size()) {
                packet[packet_size++] = byte;
            } else {
                packet_size = packet.size() + 1;
            }
        }
        return accepted;
    }

    void require_open() const {
        if (link_error) {
            throw Error(*link_error, *link_error == ErrorCode::serial_closed ? "Serial closed" : "Serial I/O failed");
        }
    }

    void fail_link() noexcept {
        serial.close();
        link_error = ErrorCode::serial_io_error;
    }

    struct Arm {
        std::optional<ArmReading> latest;
        ArmStats stats;
        std::optional<ZeroStatus> zero_state;
    };

    detail::Serial serial;
    std::array<Arm, 2> arms;
    Clock::time_point next_heartbeat{Clock::now()};
    std::optional<ErrorCode> link_error;
    std::uint32_t request_id;
    std::optional<ZeroStatus> expected_reply;
    std::optional<ZeroStatus> reply;

private:
    std::size_t dispatch() {
        Payload bytes;
        if (!decode(packet, bytes) || bytes[3] != bytes.size() || crc16(bytes) != u16(bytes, 62)) {
            return 0;
        }
        if (bytes[0] == 0x5a && bytes[1] == 0xa5) {
            const auto parsed = decode_angle(bytes);
            if (!parsed) {
                return 0;
            }
            auto& arm = arms[side_index(parsed->side)];
            if (arm.latest && parsed->usb_sequence - arm.latest->frame.usb_sequence != 1) {
                ++arm.stats.sequence_gaps;
            }
            arm.latest = ArmReading{*parsed, Clock::now()};
            ++arm.stats.angle_frames;
            return 1;
        }
        if (bytes[0] == 'Z' && bytes[1] == 'S' && (bytes[2] == 1 || bytes[2] == 2)) {
            const auto status = decode_zero(bytes);
            if (status.request_id == 0) {
                arms[side_index(status.side)].zero_state = status;
            } else if (expected_reply && status.request_id == expected_reply->request_id &&
                       status.side == expected_reply->side && status.operation == expected_reply->operation &&
                       status.requested_mask == expected_reply->requested_mask) {
                reply = status;
            }
        }
        return 0;
    }

    Packet packet{};
    std::size_t packet_size{};
};

Device::Device(const std::string& port) : impl_(std::make_unique<Impl>(port)) {}
Device::~Device() = default;

void Device::close() noexcept {
    impl_->serial.close();
    impl_->link_error = ErrorCode::serial_closed;
}

bool Device::is_open() const noexcept {
    return !impl_->link_error;
}

std::size_t Device::poll(Milliseconds timeout) {
    impl_->require_open();
    try {
        if (Clock::now() >= impl_->next_heartbeat) {
            constexpr std::uint8_t heartbeat = 0;
            impl_->serial.write(&heartbeat, 1);
            impl_->next_heartbeat = Clock::now() + heartbeat_period;
        }
        std::array<std::uint8_t, 4096> buffer;
        timeout = std::clamp(timeout, Milliseconds::zero(), remaining(impl_->next_heartbeat));
        const auto size = impl_->serial.read(buffer.data(), buffer.size(), timeout);
        return impl_->consume(buffer.data(), size);
    } catch (const Error&) {
        impl_->fail_link();
        throw;
    }
}

void Device::wait_for_data(Milliseconds timeout) {
    impl_->require_open();
    const auto deadline = Clock::now() + timeout;
    while (!impl_->arms[0].latest || !impl_->arms[1].latest) {
        const auto wait = remaining(deadline);
        if (wait == Milliseconds::zero()) {
            throw Error(ErrorCode::angle_data_timeout, "Timed out waiting for both arms");
        }
        poll(wait);
    }
}

ReadResult Device::read(Side side, Milliseconds max_age) const {
    const auto& reading = impl_->arms[side_index(side)].latest;
    ReadResult result;
    const auto add = [&result](ErrorCode code, std::uint8_t mask = 0) {
        result.diagnostics[result.diagnostic_count++] = {code, mask};
    };
    if (impl_->link_error) {
        add(*impl_->link_error);
    } else if (!reading) {
        add(ErrorCode::no_angle_data);
    } else if (Clock::now() - reading->received_at > max_age) {
        add(ErrorCode::stale_angle_data);
    } else {
        result.reading = reading;
        const auto& frame = reading->frame;
        const auto bus_error = static_cast<std::uint8_t>(frame.bus_error_mask & all_axes_mask);
        const auto nack = static_cast<std::uint8_t>(frame.nack_mask & all_axes_mask & ~bus_error);
        const auto invalid = static_cast<std::uint8_t>(all_axes_mask & ~(frame.valid_mask | nack | bus_error));
        if (nack) {
            add(ErrorCode::encoder_nack, nack);
        }
        if (bus_error) {
            add(ErrorCode::encoder_bus_error, bus_error);
        }
        if (invalid) {
            add(ErrorCode::encoder_invalid, invalid);
        }
        if (!(frame.storage_flags & 0x01)) {
            add(ErrorCode::zero_storage_unavailable);
        }
        if (frame.storage_flags & 0x04) {
            add(ErrorCode::zero_storage_load_error);
        }
    }
    return result;
}

ArmStats Device::stats(Side side) const {
    return impl_->arms[side_index(side)].stats;
}

std::optional<ZeroStatus> Device::zero_state(Side side) const {
    return impl_->arms[side_index(side)].zero_state;
}

ZeroStatus Device::query_zero(Side side, Milliseconds timeout) {
    return zero_command(side, ZeroOperation::query, 0, timeout);
}

ZeroStatus Device::zero(Side side, std::uint8_t mask, Milliseconds timeout) {
    return zero_command(side, ZeroOperation::set, mask, timeout);
}

ZeroStatus Device::restore_zero(Side side, std::uint8_t mask, Milliseconds timeout) {
    return zero_command(side, ZeroOperation::restore, mask, timeout);
}

ZeroStatus Device::zero_command(Side side, ZeroOperation operation, std::uint8_t mask, Milliseconds timeout) {
    side_index(side);
    if ((operation != ZeroOperation::query && mask == 0) || mask > all_axes_mask) {
        throw std::invalid_argument("Invalid zero command axis mask");
    }
    impl_->require_open();
    if (++impl_->request_id == 0) {
        ++impl_->request_id;
    }
    const auto packet = encode_zero(side, operation, mask, impl_->request_id);
    try {
        impl_->serial.write(packet.data(), packet.size());
    } catch (const Error&) {
        impl_->fail_link();
        throw;
    }
    impl_->expected_reply = ZeroStatus{side, impl_->request_id, operation, 0, mask};
    impl_->reply.reset();
    const auto deadline = Clock::now() + timeout;
    while (!impl_->reply) {
        const auto wait = remaining(deadline);
        if (wait == Milliseconds::zero()) {
            impl_->expected_reply.reset();
            throw Error(ErrorCode::zero_reply_timeout, "Timed out waiting for zero reply. Query the zero state before retrying.");
        }
        poll(wait);
    }
    impl_->expected_reply.reset();
    const auto status = *impl_->reply;
    if (operation != ZeroOperation::query && !status.ok()) {
        throw ZeroCommandError(status);
    }
    return status;
}

}  // namespace omnilink
