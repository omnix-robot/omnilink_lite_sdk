// Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
// SPDX-License-Identifier: Apache-2.0
#include "serial.hpp"

#include <system_error>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <cerrno>
#include <fcntl.h>
#include <poll.h>
#include <termios.h>
#include <unistd.h>
#endif

namespace omnilink::detail {
namespace {

[[noreturn]] void fail(ErrorCode code, const std::string& action, int error) {
    throw Error(code, action + ": " + std::system_category().message(error));
}

}  // namespace

#ifdef _WIN32

Serial::Serial(const std::string& port) {
    const std::string path = port.rfind(R"(\\.\)", 0) == 0 ? port : R"(\\.\)" + port;
    const HANDLE handle = CreateFileA(path.c_str(), GENERIC_READ | GENERIC_WRITE, 0,
                                      nullptr, OPEN_EXISTING, 0, nullptr);
    if (handle == INVALID_HANDLE_VALUE) {
        fail(ErrorCode::serial_open_failed, "Open " + port, static_cast<int>(GetLastError()));
    }
    handle_ = handle;
    DCB config{};
    config.DCBlength = sizeof(config);
    if (!GetCommState(handle_, &config)) {
        const auto error = GetLastError();
        close();
        fail(ErrorCode::serial_open_failed, "Read serial settings for " + port, static_cast<int>(error));
    }
    config.BaudRate = 921600;
    config.ByteSize = 8;
    config.Parity = NOPARITY;
    config.StopBits = ONESTOPBIT;
    config.fBinary = TRUE;
    config.fParity = FALSE;
    config.fOutxCtsFlow = FALSE;
    config.fOutxDsrFlow = FALSE;
    config.fDsrSensitivity = FALSE;
    config.fInX = FALSE;
    config.fOutX = FALSE;
    config.fErrorChar = FALSE;
    config.fNull = FALSE;
    config.fAbortOnError = FALSE;
    config.fDtrControl = DTR_CONTROL_DISABLE;
    config.fRtsControl = RTS_CONTROL_DISABLE;
    if (!SetCommState(handle_, &config)) {
        const auto error = GetLastError();
        close();
        fail(ErrorCode::serial_open_failed, "Configure " + port, static_cast<int>(error));
    }
    COMMTIMEOUTS timeouts{};
    timeouts.ReadIntervalTimeout = MAXDWORD;
    timeouts.WriteTotalTimeoutConstant = 1000;
    if (!SetCommTimeouts(handle_, &timeouts)) {
        const auto error = GetLastError();
        close();
        fail(ErrorCode::serial_open_failed, "Set timeouts for " + port, static_cast<int>(error));
    }
    read_timeout_ = Milliseconds{0};
}

void Serial::close() noexcept {
    if (handle_) {
        CloseHandle(handle_);
        handle_ = nullptr;
    }
}

std::size_t Serial::read(std::uint8_t* data, std::size_t size, Milliseconds timeout) {
    if (timeout != read_timeout_) {
        COMMTIMEOUTS timeouts{};
        timeouts.ReadIntervalTimeout = MAXDWORD;
        timeouts.ReadTotalTimeoutMultiplier = timeout.count() ? MAXDWORD : 0;
        timeouts.ReadTotalTimeoutConstant = static_cast<DWORD>(timeout.count());
        timeouts.WriteTotalTimeoutConstant = 1000;
        if (!SetCommTimeouts(handle_, &timeouts)) {
            fail(ErrorCode::serial_io_error, "Set serial timeout", static_cast<int>(GetLastError()));
        }
        read_timeout_ = timeout;
    }
    DWORD received = 0;
    if (!ReadFile(handle_, data, static_cast<DWORD>(size), &received, nullptr)) {
        fail(ErrorCode::serial_io_error, "Read serial", static_cast<int>(GetLastError()));
    }
    return received;
}

void Serial::write(const std::uint8_t* data, std::size_t size) {
    DWORD written = 0;
    if (!WriteFile(handle_, data, static_cast<DWORD>(size), &written, nullptr)) {
        fail(ErrorCode::serial_io_error, "Write serial", static_cast<int>(GetLastError()));
    }
    if (written != size) {
        throw Error(ErrorCode::serial_io_error, "Serial write timed out");
    }
}

#else

Serial::Serial(const std::string& port) {
    fd_ = ::open(port.c_str(), O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
    if (fd_ < 0) {
        fail(ErrorCode::serial_open_failed, "Open " + port, errno);
    }
    termios config{};
    if (tcgetattr(fd_, &config) == 0) {
        cfmakeraw(&config);
        config.c_cflag |= CLOCAL | CREAD;
        config.c_cflag &= ~(CSTOPB | CRTSCTS);
        config.c_iflag &= ~(IXON | IXOFF | IXANY);
        if (cfsetspeed(&config, B921600) == 0 && tcsetattr(fd_, TCSANOW, &config) == 0) {
            return;
        }
    }
    const int error = errno;
    close();
    fail(ErrorCode::serial_open_failed, "Configure " + port, error);
}

void Serial::close() noexcept {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

std::size_t Serial::read(std::uint8_t* data, std::size_t size, Milliseconds timeout) {
    pollfd descriptor{fd_, POLLIN, 0};
    const int ready = ::poll(&descriptor, 1, static_cast<int>(timeout.count()));
    if (ready < 0 && errno != EINTR) {
        fail(ErrorCode::serial_io_error, "Wait for serial input", errno);
    }
    if (ready <= 0) {
        return 0;
    }
    if (descriptor.revents & (POLLERR | POLLHUP | POLLNVAL)) {
        throw Error(ErrorCode::serial_io_error, "Serial device disconnected");
    }
    const auto received = ::read(fd_, data, size);
    if (received >= 0) {
        return static_cast<std::size_t>(received);
    }
    if (errno == EAGAIN || errno == EINTR) {
        return 0;
    }
    fail(ErrorCode::serial_io_error, "Read serial", errno);
}

void Serial::write(const std::uint8_t* data, std::size_t size) {
    const auto deadline = Clock::now() + Milliseconds{1000};
    while (size != 0) {
        const auto written = ::write(fd_, data, size);
        if (written > 0) {
            data += written;
            size -= static_cast<std::size_t>(written);
            continue;
        }
        if (written < 0 && errno != EAGAIN && errno != EINTR) {
            fail(ErrorCode::serial_io_error, "Write serial", errno);
        }
        const auto remaining = std::chrono::ceil<Milliseconds>(deadline - Clock::now());
        if (remaining <= Milliseconds::zero()) {
            throw Error(ErrorCode::serial_io_error, "Serial write timed out");
        }
        pollfd descriptor{fd_, POLLOUT, 0};
        const int ready = ::poll(&descriptor, 1, static_cast<int>(remaining.count()));
        if (ready < 0 && errno != EINTR) {
            fail(ErrorCode::serial_io_error, "Wait for serial output", errno);
        }
        if (ready > 0 && (descriptor.revents & (POLLERR | POLLHUP | POLLNVAL))) {
            throw Error(ErrorCode::serial_io_error, "Serial device disconnected");
        }
    }
}

#endif

Serial::~Serial() {
    close();
}

}  // namespace omnilink::detail
