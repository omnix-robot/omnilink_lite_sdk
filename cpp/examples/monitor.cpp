// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause
#include <omnilink/device.hpp>

#include <chrono>
#include <iostream>

int main(int argc, char* argv[]) {
    using namespace std::chrono_literals;
    try {
        const auto port = argc > 1 ? std::stoi(argv[1]) : omnilink::default_service_port;
        if (argc > 2 || port <= 0 || port > 65535)
            throw std::invalid_argument("Usage: omnilink-monitor-cpp [local-http-port]");
        auto device = omnilink::Device::open(static_cast<std::uint16_t>(port));
        auto next_display = std::chrono::steady_clock::now();
        for (;;) {
            const auto sample = device.read_feedback();
            const auto now = std::chrono::steady_clock::now();
            if (now < next_display) {
                continue;
            }
            next_display = now + 100ms;
            const auto& arms = sample.at("arms");
            std::cout << sample.at("state").get<std::string>()
                      << "  left=" << arms.at("left").at("angles")
                      << "  right=" << arms.at("right").at("angles") << std::endl;
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
