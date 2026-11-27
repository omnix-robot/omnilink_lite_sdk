// Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <omnilink/sdk.hpp>

namespace omnilink::detail {

class Serial {
public:
    explicit Serial(const std::string& port);
    ~Serial();
    Serial(const Serial&) = delete;
    Serial& operator=(const Serial&) = delete;

    void close() noexcept;
    std::size_t read(std::uint8_t* data, std::size_t size, Milliseconds timeout);
    void write(const std::uint8_t* data, std::size_t size);

private:
#ifdef _WIN32
    void* handle_{};
    Milliseconds read_timeout_{-1};
#else
    int fd_{-1};
#endif
};

}  // namespace omnilink::detail
