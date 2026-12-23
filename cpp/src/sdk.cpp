// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause

#include <omnilink/sdk.hpp>

#include <boost/asio/ip/tcp.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>
#include <boost/beast/websocket.hpp>

#include <algorithm>
#include <chrono>
#include <stdexcept>
#include <utility>

namespace omnilink {
namespace {

namespace net = boost::asio;
namespace beast = boost::beast;
namespace http = beast::http;
namespace websocket = beast::websocket;
using tcp = net::ip::tcp;
using Json = nlohmann::json;
using namespace std::chrono_literals;
using Socket = websocket::stream<beast::tcp_stream>;

std::string zero_path(Side side) {
    return side == Side::left ? "/api/zero/left" : "/api/zero/right";
}

std::string kinematics_path(Side side) {
    return side == Side::left ? "/api/kinematics/left" : "/api/kinematics/right";
}

std::uint8_t reverse_axis_mask(std::uint8_t mask) {
    std::uint8_t reversed = 0;
    for (int slot = 0; slot < 7; ++slot) {
        reversed |= ((mask >> slot) & 1) << (6 - slot);
    }
    return reversed;
}

std::uint8_t usb_mask(std::uint8_t joint_mask) {
    if (!joint_mask || joint_mask > all_axes_mask) {
        throw std::invalid_argument("Expected a nonzero seven-joint mask");
    }
    return reverse_axis_mask(joint_mask);
}

void reverse_mask_fields(Json& object, std::initializer_list<const char*> fields) {
    for (const auto* field : fields) {
        auto value = object.find(field);
        if (value != object.end()) {
            *value = reverse_axis_mask(value->get<std::uint8_t>());
        }
    }
}

Json joint_snapshot(Json snapshot) {
    for (auto& arm : snapshot.at("arms")) {
        for (const auto* field : {"angles", "raw16", "angle_cdeg"}) {
            auto values = arm.find(field);
            if (values != arm.end()) {
                std::reverse(values->begin(), values->end());
            }
        }
        reverse_mask_fields(arm, {"valid_mask", "zero_mask", "nack_mask", "bus_error_mask"});
        for (auto& issue : arm.at("diagnostics")) {
            reverse_mask_fields(issue, {"mask"});
        }
    }
    return snapshot;
}

Json joint_zero(Json result) {
    reverse_mask_fields(result, {"requested_mask", "active_mask", "valid_mask"});
    auto undo = result.find("undo");
    if (undo != result.end() && undo->is_object()) {
        reverse_mask_fields(*undo, {"mask"});
    }
    return result;
}

}  // namespace

class Client::Impl {
public:
    Impl(std::string host, std::string port, std::string token)
        : host_(std::move(host)), port_(std::move(port)), token_(std::move(token)) {}

    std::string authority() const {
        return (host_.find(':') == std::string::npos ? host_ : "[" + host_ + "]") + ":" + port_;
    }

    Json request(const std::string& path, const Json& body = nullptr) const {
        net::io_context io;
        tcp::resolver resolver(io);
        beast::tcp_stream connection(io);
        connection.connect(resolver.resolve(host_, port_));
        http::request<http::string_body> req{body.is_null() ? http::verb::get : http::verb::post, path, 11};
        req.set(http::field::host, authority());
        if (!token_.empty()) {
            req.set(http::field::authorization, "Bearer " + token_);
        }
        if (!body.is_null()) {
            req.set(http::field::content_type, "application/json");
            req.body() = body.dump();
            req.prepare_payload();
        }
        http::write(connection, req);
        beast::flat_buffer buffer;
        http::response<http::string_body> response;
        beast::error_code failure;
        connection.expires_after(15s);
        http::async_read(connection, buffer, response,
                         [&](beast::error_code error, std::size_t) { failure = error; });
        io.run();
        if (failure) {
            throw boost::system::system_error(failure);
        }
        auto result = Json::parse(response.body());
        if (response.result_int() >= 400) {
            const auto detail = result.value("detail", Json{});
            throw std::runtime_error("OmniLink HTTP " + std::to_string(response.result_int()) + " " + detail.dump());
        }
        return result;
    }

    Json read_feedback() { return exchange(socket_, "/ws/feedback"); }

    Json motion(unsigned mask, unsigned align = 0) {
        // A request obtains a fresh snapshot even after a long pause between calls.
        const Json query = {{"mask", mask}, {"align", int(align)}, {"engaged", engaged_}};
        auto result = exchange(motion_socket_, "/ws/motion", query);
        if (result.contains("error")) {
            throw std::runtime_error(result.at("error").get<std::string>());
        }
        engaged_ |= mask;
        return result;
    }

    JointAngles joints(Side side, unsigned align) {
        if (side != Side::left && side != Side::right) {
            throw std::invalid_argument("Expected left or right");
        }
        const bool right = side == Side::right;
        return motion(right ? 1 : 2, align).at("arms").at(right ? "right" : "left").get<JointAngles>();
    }

    ArmAngles arms(unsigned align) {
        auto values = motion(3, align).at("arms");
        return {values.at("right").get<JointAngles>(), values.at("left").get<JointAngles>()};
    }

private:
    Json exchange(std::unique_ptr<Socket>& socket, const char* path, const Json& query = nullptr) {
        if (!socket) {
            auto connection = std::make_unique<Socket>(io_);
            tcp::resolver resolver(io_);
            beast::get_lowest_layer(*connection).connect(resolver.resolve(host_, port_));
            auto options = websocket::stream_base::timeout::suggested(beast::role_type::client);
            options.idle_timeout = 2s;
            options.keep_alive_pings = false;
            connection->set_option(options);
            connection->handshake(authority(), path);
            socket = std::move(connection);
        }
        beast::flat_buffer buffer;
        beast::error_code failure;
        const auto start = std::chrono::steady_clock::now();
        if (!query.is_null()) {
            const auto command = query.dump();
            socket->text(true);
            socket->write(net::buffer(command), failure);
            if (failure) {
                socket.reset();
                throw boost::system::system_error(failure);
            }
        }
        bool completed = false;
        io_.restart();
        socket->async_read(buffer, [&](beast::error_code error, std::size_t) {
            failure = error;
            completed = true;
        });
        while (!completed) {
            io_.run_one();
        }
        if (failure) {
            socket.reset();
            throw boost::system::system_error(failure);
        }
        if (!query.is_null() && std::chrono::steady_clock::now() - start > 200ms) {
            socket.reset();
            throw std::runtime_error("Motion reply timed out");
        }
        return Json::parse(beast::buffers_to_string(buffer.data()));
    }

    std::string host_;
    std::string port_;
    std::string token_;
    net::io_context io_;
    std::unique_ptr<Socket> socket_, motion_socket_;
    unsigned engaged_ = 0;
};

Client::Client(std::string host, std::string port, std::string token)
    : impl_(std::make_unique<Impl>(std::move(host), std::move(port), std::move(token))) {}
Client::~Client() = default;

Json Client::read_feedback() { return joint_snapshot(impl_->read_feedback()); }
Json Client::motion_profile() { return impl_->motion(0).at("profile"); }
Json Client::set_fine_rate(int percent) {
    if (percent < 10 || percent > 100)
        throw std::invalid_argument("Expected a precision rate from 10 to 100");
    const auto profile = motion_profile();
    return impl_->request("/api/device/motion/fine", {{"boot", profile.at("boot")},
                         {"revision", profile.at("revision")}, {"fine", percent}});
}
JointAngles Client::read_scaled_joints(Side side) { return impl_->joints(side, false); }
ArmAngles Client::read_scaled_arms() { return impl_->arms(false); }
JointAngles Client::align_to_real(Side side) { return impl_->joints(side, true); }
ArmAngles Client::align_arms_to_real() { return impl_->arms(true); }
JointAngles Client::smooth_align_to_real(Side side) { return impl_->joints(side, 2); }
ArmAngles Client::smooth_align_arms_to_real() { return impl_->arms(2); }
Json Client::status() const { return joint_snapshot(impl_->request("/api/status")); }
Json Client::device_info() const { return impl_->request("/api/device/info"); }
std::optional<std::string> Client::serial_number() const {
    auto value = device_info().at("serial_number");
    if (value.is_null()) {
        return std::nullopt;
    }
    return value.get<std::string>();
}
Json Client::errors() const {
    auto events = impl_->request("/api/errors").at("events");
    for (auto& event : events) {
        reverse_mask_fields(event, {"mask"});
    }
    return events;
}
Json Client::ports() const { return impl_->request("/api/ports").at("ports"); }
Json Client::connect_device(const std::string& port) const {
    return joint_snapshot(impl_->request("/api/device/connect", {{"port", port}}));
}
Json Client::connect_wifi(const std::string& address) const {
    return joint_snapshot(impl_->request("/api/device/connect/wifi", {{"address", address}}));
}
Json Client::disconnect_device() const {
    return joint_snapshot(impl_->request("/api/device/disconnect", Json::object()));
}
Json Client::wifi_status() const { return impl_->request("/api/device/wifi"); }
Json Client::configure_wifi(const std::string& ssid, const std::string& password) const {
    return impl_->request("/api/device/wifi", {{"ssid", ssid}, {"password", password}});
}
Json Client::query_zero(Side side) const { return joint_zero(impl_->request(zero_path(side))); }
Json Client::zero(Side side, std::uint8_t mask) const {
    return joint_zero(impl_->request(zero_path(side) + "/set", {{"mask", usb_mask(mask)}}));
}
Json Client::restore_zero(Side side, std::uint8_t mask) const {
    return joint_zero(impl_->request(zero_path(side) + "/restore", {{"mask", usb_mask(mask)}}));
}
Json Client::undo_zero(Side side, std::uint8_t mask, const std::string& undo_token) const {
    return joint_zero(impl_->request(zero_path(side) + "/undo", {{"mask", usb_mask(mask)}, {"undo_token", undo_token}}));
}
Json Client::cartesian_pose(Side side) const {
    return impl_->request(kinematics_path(side));
}
Json Client::cartesian_pose(Side side, const std::array<double, 7>& angles_deg) const {
    return impl_->request(kinematics_path(side), {{"angles_deg", angles_deg}});
}

}  // namespace omnilink
