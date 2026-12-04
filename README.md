# OMNILINK LITE SDK

<p align="center"><strong>USB host SDK for the OMNILINK LITE dual-arm leader</strong></p>

The SDK 1.0.7 wheels for Windows x64 and Linux x64 and the URDF 1.0.0 archive are available on the [release page](https://github.com/omnix-robot/omnilink_lite_sdk/releases/tag/v1.0.7). The [URDF and STL meshes](models/omnix_assembly_description/) use the same BSD-3-Clause license as the SDK.

<p align="center"><strong>English</strong> · <a href="README.zh-CN.md">简体中文</a></p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#python-api">Python API</a> ·
  <a href="#c-integration">C++ integration</a> ·
  <a href="#lerobot-example">LeRobot example</a> ·
  <a href="#error-codes">Error codes</a>
</p>

OmniLink Lite publishes its USB serial protocol. The official SDK is a reference implementation with runnable examples.

- **Implement the protocol** in your own language to read joint angles and magnetic diagnostics or work with joint offsets. A complete wire frame and expected angles are included for offline verification. [USB protocol](docs/protocol.md) · [Standalone USB reader](examples/portable_usb/omnilink_usb.py)
- **Use the official SDK** to read angles, record ordered samples, or share a device with the workbench. [First reading](examples/read_joints.py)

| SDK | Entry point | Requirements | Platforms |
| --- | --- | --- | --- |
| [**Python**](python/) | `import omnilink` | Python 3.10+ | Windows · Linux · macOS |
| [**C**](python/native/) | `omnilink::c` | C11, CMake 3.16+ | Windows · Linux |
| [**C++**](cpp/) | `omnilink::sdk` | C++17, CMake 3.16+ | Windows · Linux |
| [**Web workbench**](python/web/) | `omnilink-service` | Python 3.10+ and a browser | USB host and LAN clients |

## Quick start

Connect the arm over USB. Extract the Windows x64 development bundle and run `python read_joints.py` with 64-bit Python 3.12 from the extracted directory.

```python
from omnilink import Device

with Device.open() as arm:
    print(arm.read_joints("right"))
```

The list contains J1–J7 in degrees. Use `"left"` for the left arm. An invalid joint is `None`. The script and web workbench share one local collector. Either can close while the other continues receiving frames. The collector releases the device after its last user leaves and a short idle period expires. [Example](examples/read_joints.py) · [Architecture (Chinese)](docs/sdk-design.zh-CN.md)

### Open the workbench on your LAN

Run the following command on the computer connected to the arm. With the offline bundle, run it from the extracted directory.

```sh
python -m omnilink.service.cli --host 0.0.0.0 --port 8792
```

Open `http://127.0.0.1:8792/` on that computer. On a phone or another computer on the same LAN, open `http://<computer-LAN-IP>:8792/`. Use the computer’s address for the web page. The controller’s Wi-Fi address selects the device when using wireless feedback.

### Device firmware updates

Select Controller, URDF, or SDK in the update panel. Check for a release to see its version, download size and release notes. When up to date, the panel shows a single status message. Keep both arms stationary during firmware installation. Controller updates select the board model automatically. Local firmware files are also supported.

Existing controllers need one initial USB installation of the matching base firmware and bootloader. After that, a controller connected to Wi-Fi can check for updates from its own screen. URDF updates refresh the model used by the workbench and Python kinematics. The standalone C kinematics function uses the reference model compiled into its library.

Install SDK updates on the computer running the service. The service updates its Python package and restarts, then the browser reloads. Windows x64 and Linux x64 are supported. [Release notes](CHANGELOG.md)


## Python API

Use `Device.discover()` to list devices. Select a serial port with `Device.open(port="COM13")` or connect an arm already on Wi-Fi with `Device.open(address="192.168.1.50")`. On an open handle, `read_joints(side)` reads the latest pose and `read_state(side)` also returns the frame sequence, validity mask and timestamps. Existing applications can continue to use `Client`. [Python user guide (Chinese)](docs/sdk-usage.zh-CN.md)

At limited Wi-Fi rates the workbench plots the live preview. Recording clients can still retrieve ordered samples over a shared, persistent HTTP recovery connection. `device.status()["wifi_udp_stalls_1h"]` counts receive gaps of at least 100 ms during the last hour of the current wireless connection. Each `WIFI_UDP_STALL` log entry includes packet sequence numbers and the intervals measured by the device and host in its `udp` field. Compare the intervals within each clock domain.

## C API

Launch `omnilink-service` once. C clients use loopback TCP port 8791 by default. With a custom HTTP port, set `--feedback-port` or query `/api/feedback` for the binary port.

```sh
cmake -S python/native -B build/c-sdk -DOMNILINK_BUILD_C_EXAMPLE=ON
cmake --build build/c-sdk --config Release
```

Link `omnilink::c` and use `omnilink_read_latest()` or `omnilink_wait_next()` for feedback. Serialize calls on each handle. `omnilink_forward_kinematics()` uses the bundled URDF. [sdk.h](python/native/include/omnilink/sdk.h) ? [monitor.c](python/native/examples/monitor.c)

With the device connected over USB, call `omnilink_configure_wifi(client, ssid, password, &info)` to join an existing network. Poll `omnilink_wifi_status(client, &info)` for `OMNILINK_WIFI_CONNECTED` and the device's IPv4 address. Both calls use the same SDK handle.

Select the service's target with `omnilink_connect_usb()` or `omnilink_connect_wifi()`. Call `omnilink_zero()` with the corresponding operation to query, set, restore, or undo zero offsets. Query uses a zero mask. Undo uses the returned `undo_mask` and `undo_token`. Read the current zero state if a write times out.

To read the device serial number, pass a `char sn[OMNILINK_SERIAL_NUMBER_CAPACITY]` buffer to `omnilink_serial_number(client, sn)`. On success, an empty string indicates that the serial number is currently unavailable.

For trajectory recording, zero-initialize an `omnilink_sample_cursor` for each arm and call `omnilink_read_samples(client, side, &cursor, samples, capacity, &batch)` with capacity 1–128. A successful call advances the cursor. Inspect `batch.count` and `batch.missing`. Start a new segment with a fresh cursor after `OMNILINK_STALE_CURSOR`.

## C++ integration

Build with C++17, CMake 3.16+, Boost 1.74+ and nlohmann/json 3.10+. Link to `omnilink::sdk`.

Call `Client::serial_number()` to read the connected device's serial number. It returns `std::nullopt` when the serial number is currently unavailable.

```cpp
#include <omnilink/sdk.hpp>

omnilink::Client device("127.0.0.1", "8790");
auto frame = device.read_feedback();
auto angles = frame.at("arms").at("right").at("angles");
```

`read_feedback()` waits for a service snapshot. The native client uses local HTTP and WebSocket connections. [Public C++ header](cpp/include/omnilink/sdk.hpp)

## Data and zero position

| Field | Meaning |
| --- | --- |
| `angles_deg()` | J1–J7 for each arm, in order. The device outputs single-turn angles after zero correction, in `[-180°, 180°)` with 0.01° resolution. Invalid axes are `None` in Python and `null` in C++ JSON |
| `raw16` | The seven raw encoder values sent by the firmware |
| `valid_mask` | Bits 0–6 indicate whether J1–J7 are valid |
| `usb_sequence` | Per-side USB frame counter. Dropped-frame counts are available from the device object |
| `device_time_us` / `snapshot_time_us` | Frame send time and sample time in microseconds, from the lower 32 bits of the device timer |

Each arm has its own sample counter and timestamps. In Python, use one `Unwrapper` per side and call `reset()` when `reading.reference_changed_since(previous)` reports a change.

### Cartesian pose

`forward_kinematics("right", angles_deg)` computes the terminal link pose in the URDF `base_link` frame. Pass seven angles in J1–J7 order in degrees. The result gives XYZ in meters as `position_m` and the quaternion as `orientation_xyzw`.

Python and C++ clients also provide `cartesian_pose(side)` for current feedback and `cartesian_pose(side, angles_deg)` for explicit joint angles. A live pose requires seven valid axes.

### Zero position

| Operation | Python | C++ |
| --- | --- | --- |
| Query the right-arm zero | `device.query_zero("right")` | `device.query_zero(omnilink::Side::right)` |
| Set the current pose of right-arm J1 as zero | `device.zero("right", mask=0x01)` | `device.zero(omnilink::Side::right, 0x01)` |
| Clear the zero offset of right-arm J1 | `device.restore_zero("right", mask=0x01)` | `device.restore_zero(omnilink::Side::right, 0x01)` |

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

Building from source requires Node.js 20.19+ or 22.12+ and a C compiler on Windows and Linux. To build a wheel with the web workbench included, run the following command. Wheel users need Python and a browser.

```sh
python -m pip wheel --no-deps ./python --wheel-dir python/dist
```

To build the workbench and run it from an editable SDK checkout, use:

```sh
python -m pip install -e "./python[service,dev]"
npm --prefix python/web ci
npm --prefix python/web run build
omnilink-service --demo
```

```sh
python -m pip install -e "./python[dev]"
python -m pytest python/tests
```

Python tests use a simulated serial port and fixed protocol frames. [USB protocol](docs/protocol.md) · [Poinsot inverse kinematics](https://github.com/omnix-robot/poinsot)

## License

Licensed under the BSD-3-Clause. [LICENSE](LICENSE) · [NOTICE](NOTICE)

Copyright © 2026 OmniX Robotics (全为具身科技有限公司)
