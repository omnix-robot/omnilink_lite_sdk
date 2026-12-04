// Copyright 2026 OmniX Robotics
// SPDX-License-Identifier: BSD-3-Clause
#include <omnilink/sdk.hpp>

#include <chrono>
#include <iostream>

int main(int argc, char* argv[]) {
    using namespace std::chrono_literals;
    try {
        omnilink::Client device(argc > 1 ? argv[1] : "127.0.0.1", argc > 2 ? argv[2] : "8790");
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
