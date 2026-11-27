// Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
// SPDX-License-Identifier: Apache-2.0
#include <omnilink/sdk.hpp>

#include <iomanip>
#include <iostream>

int main(int argc, char* argv[]) {
    using namespace std::chrono_literals;
    using omnilink::Side;
    if (argc != 2) {
        std::cerr << "Usage: omnilink-monitor-cpp <COM12|/dev/ttyACM0>\n";
        return 2;
    }
    try {
        omnilink::Device device(argv[1]);
        device.wait_for_data();
        auto next_display = omnilink::Clock::now();
        std::cout << std::fixed << std::setprecision(2);
        for (;;) {
            device.poll(50ms);
            const auto now = omnilink::Clock::now();
            if (now < next_display) {
                continue;
            }
            next_display = now + 100ms;
            for (auto side : {Side::left, Side::right}) {
                const auto result = device.read(side);
                std::cout << (side == Side::left ? "left " : "right");
                if (result.reading) {
                    for (const auto angle : result.reading->frame.angles_deg()) {
                        if (angle) {
                            std::cout << ' ' << *angle;
                        } else {
                            std::cout << " --";
                        }
                    }
                }
                for (std::size_t i = 0; i < result.diagnostic_count; ++i) {
                    const auto& issue = result.diagnostics[i];
                    std::cout << "  " << omnilink::to_string(issue.code);
                    if (issue.axis_mask) {
                        std::cout << "[0x" << std::hex << unsigned{issue.axis_mask} << std::dec << ']';
                    }
                }
                std::cout << "  ";
            }
            std::cout << '\n' << std::flush;
        }
    } catch (const omnilink::Error& error) {
        std::cerr << omnilink::to_string(error.code()) << ' ' << error.what() << '\n';
        return 1;
    }
}
