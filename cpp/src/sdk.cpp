// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause

#include <omnilink/device.hpp>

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
    if (side != Side::left && side != Side::right) throw std::invalid_argument("Expected left or right");
    return side == Side::left ? "/api/zero/left" : "/api/zero/right";
}

std::string kinematics_path(Side side) {
    if (side != Side::left && side != Side::right) throw std::invalid_argument("Expected left or right");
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

struct Device::Transport {
    explicit Transport(std::uint16_t port) : port_(std::to_string(port)) {
        if (!port) throw std::invalid_argument("Expected a service port");
    }

    std::string authority() const { return "127.0.0.1:" + port_; }

    std::uint16_t feedback_port() const try {
        const auto endpoint = request("/api/feedback");
        const auto port = endpoint.at("port").get<std::int64_t>();
        if (endpoint.at("version") != 1 || !endpoint.at("port").is_number_integer() ||
                port < 1 || port > 65535) throw DeviceError(OMNILINK_PROTOCOL_ERROR);
        return static_cast<std::uint16_t>(port);
    } catch (const Json::exception& error) {
        throw DeviceError(OMNILINK_PROTOCOL_ERROR, error.what());
    }

    Json request(const std::string& path, const Json& body = nullptr) const try {
        net::io_context io;
        tcp::resolver resolver(io);
        beast::tcp_stream connection(io);
        connection.connect(resolver.resolve(host_, port_));
        http::request<http::string_body> req{body.is_null() ? http::verb::get : http::verb::post, path, 11};
        req.set(http::field::host, authority());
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
            const auto message = "OmniLink HTTP " + std::to_string(response.result_int()) + " " + detail.dump();
            if (response.result_int() == 422) throw std::invalid_argument(message);
            if (response.result_int() == 504) throw TimeoutError();
            throw ConnectionError(response.result_int() == 409 ? OMNILINK_DEVICE_REJECTED : OMNILINK_UNAVAILABLE,
                                  message);
        }
        return result;
    } catch (const boost::system::system_error& error) {
        if (error.code() == beast::error::timeout) throw TimeoutError();
        throw ConnectionError(OMNILINK_UNAVAILABLE, error.what());
    } catch (const Json::exception& error) {
        throw DeviceError(OMNILINK_PROTOCOL_ERROR, error.what());
    }

    Json read_feedback() try {
        if (!socket_) {
            auto socket = std::make_unique<Socket>(io_);
            tcp::resolver resolver(io_);
            beast::get_lowest_layer(*socket).connect(resolver.resolve(host_, port_));
            auto options = websocket::stream_base::timeout::suggested(beast::role_type::client);
            options.idle_timeout = 2s;
            options.keep_alive_pings = false;
            socket->set_option(options);
            socket->handshake(authority(), "/ws/feedback");
            socket_ = std::move(socket);
        }
        beast::flat_buffer buffer;
        beast::error_code failure;
        io_.restart();
        bool completed = false;
        socket_->async_read(buffer, [&](beast::error_code error, std::size_t) {
            failure = error;
            completed = true;
        });
        while (!completed) io_.run_one();
        if (failure) {
            socket_.reset();
            throw boost::system::system_error(failure);
        }
        return joint_snapshot(Json::parse(beast::buffers_to_string(buffer.data())));
    } catch (const boost::system::system_error& error) {
        if (error.code() == beast::error::timeout) throw TimeoutError();
        throw ConnectionError(OMNILINK_UNAVAILABLE, error.what());
    } catch (const Json::exception& error) {
        throw DeviceError(OMNILINK_PROTOCOL_ERROR, error.what());
    }

private:
    const std::string host_ = "127.0.0.1";
    std::string port_;
    net::io_context io_;
    std::unique_ptr<Socket> socket_;
};

Device::Device(std::uint16_t port, unsigned kind, const char* target)
    : transport_(std::make_unique<Transport>(port)), handle_(allocate(transport_->feedback_port())) {
    check(omnilink_attach(handle(), kind, target));
}
Device::~Device() = default;
Device::Device(Device&&) noexcept = default;
Device& Device::operator=(Device&&) noexcept = default;

void Device::close() noexcept {
    transport_.reset();
    handle_.reset();
}

Device::Transport& Device::transport() const {
    if (!transport_) throw ConnectionError(OMNILINK_UNAVAILABLE);
    return *transport_;
}

std::vector<omnilink_device_info> Device::discover(std::uint16_t port) {
    auto client = allocate(Transport(port).feedback_port());
    std::vector<omnilink_device_info> devices(OMNILINK_MAX_DEVICES);
    std::uint32_t count;
    check(omnilink_discover(client.get(), devices.data(), &count));
    devices.resize(count);
    return devices;
}

Json Device::read_feedback() { return transport().read_feedback(); }
Json Device::status() const { return joint_snapshot(transport().request("/api/status")); }
Json Device::device_info() const { return transport().request("/api/device/info"); }
Json Device::errors(int limit) const {
    if (limit < 1 || limit > 20000) throw std::invalid_argument("Expected a limit from 1 to 20000");
    auto events = transport().request("/api/errors?limit=" + std::to_string(limit)).at("events");
    for (auto& event : events) {
        reverse_mask_fields(event, {"mask"});
    }
    return events;
}
Json Device::ports() const { return transport().request("/api/ports").at("ports"); }
Json Device::connect_device(const std::string& name) {
    auto result = joint_snapshot(transport().request("/api/device/connect", {{"port", name}}));
    close();
    return result;
}
Json Device::connect_wifi(const std::string& address) {
    auto result = joint_snapshot(transport().request("/api/device/connect/wifi", {{"address", address}}));
    close();
    return result;
}
Json Device::disconnect_device() {
    auto result = joint_snapshot(transport().request("/api/device/disconnect", Json::object()));
    close();
    return result;
}
Json Device::wifi_status() const { return transport().request("/api/device/wifi"); }
Json Device::configure_wifi(const std::string& ssid, const std::string& password) const {
    return transport().request("/api/device/wifi", {{"ssid", ssid}, {"password", password}});
}
Json Device::query_zero(Side side) const { return joint_zero(transport().request(zero_path(side))); }
Json Device::zero(Side side, std::uint8_t mask) const {
    return joint_zero(transport().request(zero_path(side) + "/set", {{"mask", usb_mask(mask)}}));
}
Json Device::restore_zero(Side side, std::uint8_t mask) const {
    return joint_zero(transport().request(zero_path(side) + "/restore", {{"mask", usb_mask(mask)}}));
}
Json Device::undo_zero(Side side, std::uint8_t mask, const std::string& undo_token) const {
    return joint_zero(transport().request(zero_path(side) + "/undo", {{"mask", usb_mask(mask)}, {"undo_token", undo_token}}));
}
Json Device::cartesian_pose(Side side) const {
    return transport().request(kinematics_path(side));
}
Json Device::cartesian_pose(Side side, const std::array<double, 7>& angles_deg) const {
    return transport().request(kinematics_path(side), {{"angles_deg", angles_deg}});
}

}  // namespace omnilink
