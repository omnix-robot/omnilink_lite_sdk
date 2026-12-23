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

OmniLink Lite publishes its USB serial protocol. The official SDK is a reference implementation with runnable examples.

- **Implement the protocol** in your own language to read joint angles and magnetic diagnostics or work with joint offsets. A complete wire frame and expected angles are included for offline verification. [USB protocol](docs/protocol.md) · [Standalone USB reader](examples/portable_usb/omnilink_usb.py)
- **Use the official SDK** to read angles, record ordered samples or share a device among SDK clients. [First reading](examples/read_joints.py)

| SDK | Entry point | Requirements | Platforms |
| --- | --- | --- | --- |
| [**Python**](python/) | `import omnilink` | Python 3.10+ | Windows · Linux · macOS |
| [**C**](python/native/) | `omnilink::c` | C11, CMake 3.16+ | Windows · Linux |
| [**C++**](cpp/) | `omnilink::device`, `omnilink::sdk` | C++17, CMake 3.16+ | Windows · Linux |

## Quick start

Connect the arm over USB. Extract the Windows x64 development bundle and run `python read_joints.py` with 64-bit Python 3.12 from the extracted directory.

```python
from omnilink import Device

with Device.open() as arm:
    print(arm.read_joints("right"))
```

The list contains J1–J7 in degrees. Use `"left"` for the left arm. An invalid joint is `None`. SDK clients share a local collector that releases the device after the last client leaves. The standalone browser app connects directly to the controller. Use Wi-Fi in the browser when the SDK owns the USB port.

### Remote SDK clients

On a trusted LAN, start the API service on the computer connected to the arm.

```sh
python -m omnilink.service.cli --host 0.0.0.0 --port 8792
```

Connect with `Client("http://<computer-LAN-IP>:8792")`. The browser app is distributed separately.

### Updates

Use `Client.check_update()` to check controller, model and SDK releases. Keep both arms stationary during firmware installation. [Release notes](CHANGELOG.md)

## Python API

Use `Device.discover()` to list devices. Select a serial port with `Device.open(port="COM13")` or connect an arm already on Wi-Fi with `Device.open(address="192.168.1.50")`. On an open handle, `read_joints(side)` reads the latest pose and `read_state(side)` also returns the frame sequence, validity mask and timestamps. Existing applications can continue to use `Client`. [Python user guide (Chinese)](docs/sdk-usage.zh-CN.md)

The controller streams to one UDP receiver at a time. With heartbeat protection enabled in firmware, close the previous connection before switching hosts. A new receiver can take over about 1.2 seconds after the last heartbeat. Multiple applications can share feedback through one SDK service.

Recording clients can retrieve ordered samples over a shared, persistent HTTP recovery connection. Advance the cursor regularly to stay within the controller's 256-sample history per arm. Use recovered samples for recording and check the age of live feedback before following.

`device.status()["wifi_udp_stalls_1h"]` counts receive gaps of at least 100 ms during the last hour of the current wireless connection. Each `WIFI_UDP_STALL` log entry includes packet sequence numbers and the intervals measured by the device and host in its `udp` field. Compare the intervals within each clock domain.

### Scaled output

Use `device.read_scaled_joints("right")` to feed J1–J7 in degrees to a custom IK adapter. Keep `read_joints()` for measured angles and `read_samples()` for recording. With compatible firmware and collector, `device.motion_profile(timeout=2.5)` returns the settings from the controller or `None` if unavailable.

Use `saved = device.set_fine_rate(30)` once to persist a 30% precision rate over USB or Wi-Fi. Both arms share this setting with Studio and the chest display. The integer range is 10–100 and the default is 30. The returned `saved.fine` is the confirmed percentage. Changes apply to subsequent increments. For interactive editing, pass `expected=profile` from the start of the edit. On a conflict or timeout, read the current setting before deciding whether to try again. Update and restart the collector when upgrading the SDK. C++ uses `client.set_fine_rate(30)` and C uses `omnilink_set_fine_rate(client, 30)`.

Each reader starts at the measured pose. Moving from 60° to 70° at 0.30× yields 63°. Selecting 1× keeps that output, then moving to 75° yields 68°. This scales joint motion. Tool displacement depends on the kinematics. Stop following on invalid or stale feedback. Reopen the handle after a device session change.

To set the current measured pose as the new output, pause following, release the clutch and call `device.align_to_real("right")`. It returns the measured angles immediately. Check the target before resuming. Use `read_scaled_arms()` and `align_arms_to_real()` for both arms in one snapshot. Both must have fresh seven-axis feedback. Alignment affects only this handle and keeps the gain and device zero unchanged. The web preview has its own alignment. The controller reports clutch state in `profile.clutch_held`.

For smooth alignment, call `device.smooth_align_to_real("right")` or `device.smooth_align_arms_to_real()` once per control tick while the button is held. On release, resume the corresponding scaled reads. They preserve the progress made so far. A clutch event or a gap of more than 200 ms between sampled steps cancels the correction. Resume ordinary scaled reads before starting another correction. On stale feedback or a changed reference, pause following and check the pose before realigning.

The synchronized quintic correction follows the shortest angular path and preserves continuous angles across ±180°. Its nominal limits are 60°/s and 180°/s². Leader motion still contributes to the output. Enforce joint, speed and acceleration limits on the follower.

C++ provides the same methods on `omnilink::Client`, with `omnilink::Side::right` or `left` for a single arm. C uses the `omnilink_` prefix, including `omnilink_smooth_align_to_real` and `omnilink_smooth_align_arms_to_real`. Query the profile with `omnilink_get_motion_profile`. Update and restart the collector before using these methods.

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

For local measured angles, dual-arm snapshots and momentary controls use [Device](cpp/include/omnilink/device.hpp) with `omnilink::device`. Start the matching local service first. Configure the root build with `-DOMNILINK_BUILD_CPP=OFF` to use this C++17 API without Boost or JSON. See the [Python, C and C++ API comparison (Chinese)](docs/api-parity.zh-CN.md).

```cpp
#include <omnilink/device.hpp>
// Inside a function
auto arm = omnilink::Device::open();
auto states = arm.read_states();
auto j1 = states.right.angles_deg[0];  // std::optional<double>
```

The existing HTTP and WebSocket `omnilink::Client` requires C++17, CMake 3.16+, Boost 1.74+ and nlohmann/json 3.10+. Link to `omnilink::sdk`.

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
| `angles_deg()` | J1–J7 for each arm, in order. Zero-corrected continuous angles can cross ±180° and have 0.01° resolution. Invalid axes are `None` in Python and `null` in C++ JSON |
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

Building a wheel on Windows or Linux requires Python and a C compiler.

```sh
python -m pip wheel --no-deps ./python --wheel-dir python/dist
```


```sh
python -m pip install -e "./python[dev]"
python -m pytest python/tests
```

Python tests use a simulated serial port and fixed protocol frames. [USB protocol](docs/protocol.md) · [Poinsot inverse kinematics](https://github.com/omnix-robot/poinsot)

## License

Licensed under the BSD-3-Clause. [LICENSE](LICENSE) · [NOTICE](NOTICE)

Copyright © 2026 OmniX Robotics (全为具身科技有限公司)
