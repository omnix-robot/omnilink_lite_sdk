# OMNILINK LITE SDK

<p align="center"><strong>USB host SDK for the OMNILINK LITE dual-arm leader</strong></p>

<p align="center"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#python-api">Python API</a> ·
  <a href="#c-integration">C++ integration</a> ·
  <a href="#lerobot-example">LeRobot example</a> ·
  <a href="#error-codes">Error codes</a>
</p>

The SDK reads joint angles and per-axis diagnostics for both seven-axis arms from the OMNILINK LITE firmware. It can also query, set and restore the device zero position.

| SDK | Entry point | Requirements | Platforms |
| --- | --- | --- | --- |
| [**Python**](python/) | `import omnilink` | Python 3.8+, pyserial 3.5+ | Windows · Linux · macOS |
| [**C++**](cpp/) | `omnilink::sdk` | C++17, CMake 3.16+ | Windows · Linux |

## Quick start

Connect the device over USB and replace `COM12` in the commands below with your port. On Linux it is usually `/dev/ttyACM0`; on macOS, `/dev/cu.usbmodem*`.

```bash
git clone https://github.com/omnix-robot/omnilink_lite_sdk.git
cd omnilink_lite_sdk
```

### 1. Run the Python monitor

Install the SDK from the repository root. The monitor lists devices, shows angles, and sets or restores the zero position for each side. [Python monitor](python/omnilink/cli.py)

```sh
python -m pip install ./python
omnilink-monitor --list
omnilink-monitor --port COM12
```

### 2. Run the C++ monitor

Build from the repository root. The monitor shows live angles, error codes and joint masks for both arms. [C++ monitor](cpp/examples/monitor.cpp)

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --config Release
```

| Build environment | Start the monitor |
| --- | --- |
| Windows · Visual Studio | `./build/Release/omnilink-monitor-cpp.exe COM12` |
| Linux | `./build/omnilink-monitor-cpp /dev/ttyACM0` |

## Python API

`OmniLink.open()` finds a single connected device automatically. Pass a port explicitly when more than one device is connected.

```python
from omnilink import OmniLink

with OmniLink.open("COM12") as device:
    device.wait_for_data()
    for side in ("left", "right"):
        reading, issues = device.get_with_diagnostics(side)
        if reading is not None:
            print(side, reading.frame.angles_deg())
        for issue in issues:
            print(side, issue.code.value, f"axis_mask=0x{issue.axis_mask:02x}")
```

## C++ integration

Place this repository in your project as `omnilink_lite_sdk` and link the SDK to your target.

```cmake
add_subdirectory(omnilink_lite_sdk)
target_link_libraries(your_app PRIVATE omnilink::sdk)
```

```cpp
#include <omnilink/sdk.hpp>
#include <iostream>

int main() {
    using namespace std::chrono_literals;
    using omnilink::Side;

    try {
        omnilink::Device device("COM12");
        device.wait_for_data(3s);
        const auto result = device.read(Side::right);
        if (result.reading) {
            for (const auto angle : result.reading->frame.angles_deg()) {
                if (angle) std::cout << *angle << " ";
                else std::cout << "-- ";
            }
            std::cout << '\n';
        }
        for (std::size_t i = 0; i < result.diagnostic_count; ++i) {
            std::cout << omnilink::to_string(result.diagnostics[i].code) << '\n';
        }
    } catch (const omnilink::Error& error) {
        std::cerr << omnilink::to_string(error.code()) << " " << error.what() << '\n';
        return 1;
    }
}
```

For continuous capture, call `device.poll(50ms)` in a loop on one thread and read the latest frame for each arm. `poll()` also keeps the USB heartbeat alive. [C++ public header](cpp/include/omnilink/sdk.hpp)

## Data and zero position

| Field | Meaning |
| --- | --- |
| `angles_deg()` | J1–J7 for each arm, in order. The device outputs single-turn angles after zero correction, in `[-180°, 180°)` with 0.01° resolution. Invalid axes are `None` in Python and an empty `std::optional` in C++ |
| `raw16` | The seven raw encoder values sent by the firmware |
| `valid_mask` | Bits 0–6 indicate whether J1–J7 are valid |
| `usb_sequence` | Per-side USB frame counter. Dropped-frame counts are available from the device object |
| `device_time_us` / `snapshot_time_us` | Frame send time and sample time in microseconds, from the lower 32 bits of the device timer |
| `zero_revision` | Zero-position revision, used to detect a change of the zero reference |

Each arm has its own sample counter and timestamps. For continuous angles, use one `Unwrapper` per side. In Python, call `reset()` when the zero revision changes; in C++, `Unwrapper::update(frame)` resets automatically.

### Zero position

| Operation | Python | C++ |
| --- | --- | --- |
| Query the right-arm zero | `device.query_zero("right")` | `device.query_zero(Side::right)` |
| Set the current pose of right-arm J1 as zero | `device.zero("right", mask=0x01)` | `device.zero(Side::right, 0x01)` |
| Clear the zero offset of right-arm J1 | `device.restore_zero("right", mask=0x01)` | `device.restore_zero(Side::right, 0x01)` |

The zero position is stored on the device. By default all seven axes of the side are selected. If setting or restoring times out, query the device state before retrying.

## Error codes

| Per-axis error code | Meaning |
| --- | --- |
| `ENCODER_BUS_ERROR` | Bus error |
| `ENCODER_NACK` | Encoder did not respond |
| `ENCODER_INVALID` | Invalid data |

Each axis reports at most one error code per frame, with priority in the order of the table. Bits 0–6 of `axis_mask` correspond to J1–J7. [Python error codes](python/omnilink/errors.py) · [C++ error codes](cpp/include/omnilink/sdk.hpp)

## LeRobot example

The repository includes an `omnilink` teleoperator plugin. It reads the leader through the Python SDK and supports raw joint angles, joint mapping and Poinsot inverse kinematics. [Installation and usage](examples/lerobot/README.md)

```bash
python -m pip install ./python ./examples/lerobot
```

## Development

```sh
python -m pip install -e "./python[dev]"
python -m pytest python/tests
```

Python tests use a simulated serial port and fixed protocol frames. [USB protocol](docs/protocol.md) · [Poinsot inverse kinematics](https://github.com/omnix-robot/poinsot)

## License

Licensed under the Apache License 2.0. [LICENSE](LICENSE) · [NOTICE](NOTICE)

Copyright © 2026 OmniX Robotics (全为具身科技有限公司)
