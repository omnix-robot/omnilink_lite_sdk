# OMNILINK LITE SDK

<p align="center"><strong>OMNILINK LITE 双臂主臂开发套件</strong></p>

<p align="center"><a href="README.md">English</a> · <strong>简体中文</strong></p>

<p align="center">
  <a href="#快速上手">快速上手</a> ·
  <a href="#python-api">Python API</a> ·
  <a href="#c-api">C API</a> ·
  <a href="#设备服务">设备服务</a> ·
  <a href="#lerobot-用例">LeRobot 用例</a> ·
  <a href="#错误码">错误码</a>
</p>

OmniLink Lite 提供公开的 USB 串口协议。官方 SDK 是协议的参考实现，随附可运行的使用示例。

- **自行接入设备**：用自己的程序打开串口，按协议解析双臂角度和磁场诊断、查询或设置零位。文档提供完整样例帧和预期角度，可离线校验解析器。[USB 串口协议](docs/protocol.zh-CN.md) · [独立 USB 读取示例](examples/portable_usb/omnilink_usb.py)
- **使用官方 SDK** 读取角度、采集轨迹或在多个脚本之间共享设备。[Python 使用手册](docs/sdk-usage.zh-CN.md) · [首次读数示例](examples/read_joints.py)

| SDK | 入口 | 环境要求 | 系统 |
| --- | --- | --- | --- |
| [**Python**](python/) | `Device.open()` 本机采集，`Client(url)` 连接设备服务 | Windows x64 离线包使用 Python 3.12 | Windows USB 已实测，macOS 可用远程客户端 |
| [**C**](python/native/) | `omnilink::c` | C11、CMake 3.16+、Python 3（构建时） | Windows · Linux |
| [**C++**](cpp/) | `omnilink::device`、`omnilink::sdk` | C++17、CMake 3.16+ | Windows · Linux |

## 快速上手

将主臂通过 USB 接到电脑。在 Windows x64 / Python 3.12 开发版离线包目录运行 `python read_joints.py`。脚本会自动发现并打开主臂。

```python
from omnilink import Device

with Device.open() as arm:
    print(arm.read_joints("right"))
```

输出为右臂 J1–J7 的角度，单位为度。读取左臂时传 `"left"`，无效关节返回 `None`。多个 SDK 客户端可以共享本机采集进程，最后一个使用者退出后自动释放设备。[运行示例](examples/read_joints.py) · [SDK 架构说明](docs/sdk-design.zh-CN.md)

## Python API

| 任务 | 调用 | 返回值或异常 |
| --- | --- | --- |
| 发现主臂 | `Device.discover()` | 列出可选设备及可用串口、SN 和连接方式 |
| 打开设备会话 | `Device.open()`、`Device.open(port="COM13")`、`Device.open(address=设备IPv4)` | 自动发现、按串口选择，或连接已入网主臂 |
| 读取最新角度 | `device.read_joints("right")` | J1–J7 的角度列表，连续读取可能得到同一帧 |
| 读取[缩放后的输出](docs/sdk-usage.zh-CN.md#缩放后的输出) | `device.read_scaled_joints("right")` | J1–J7 的连续角度，单位为度。首次读取从真实姿态开始，调节精细速率只改变后续关节增量 |
| 对齐主臂姿态 | `device.align_to_real("right")` | 暂停跟随并释放离合后调用，返回对齐时的七轴实测角度，保留倍率和零位 |
| 双臂读取和对齐 | `device.read_scaled_arms()`、`device.align_arms_to_real()` | 两臂来自同一份快照，按 `right`、`left` 取值。对齐失败时保留两侧起点 |
| 平滑对齐 | `device.smooth_align_to_real("right")`、`device.smooth_align_arms_to_real()` | 按住时每个控制周期调用一次。松开后恢复普通缩放读取，保留已完成的校正。更新后需重启采集服务 |
| 查询倍率和离合 | `device.motion_profile(timeout=2.5)` | `profile.scale` 是当前倍率，`profile.clutch_held` 表示离合是否保持。无有效状态时返回 `None` |
| 保存精细速率 | `device.set_fine_rate(30)` | 传入 10 至 100 的整数百分比，返回设备确认的 `MotionProfile`。左右臂、胸屏和 Studio 共用，重启保留。更新 SDK 后请重启采集服务 |
| 查看单帧状态 | `device.read_state("right")` | 同一帧的角度、有效掩码、序号、设备采样时间和主机收帧时间 |
| 枚举串口 | `device.ports()` | 串口名列表 `list[str]` |
| 连接设备 | `device.connect_device("COM13")` 或 `device.connect_wifi("192.168.1.50")` | 设备状态字典，连接失败抛出 `ServiceError` |
| 扫描和配置 Wi-Fi | `device.scan_wifi()`、`device.configure_wifi(ssid, password)`、`device.connect_saved_wifi(ssid)` | 通过 USB 扫描附近网络、配置新网络或使用设备中已保存的凭据 |
| 读取设备信息 | `device.wifi_status()`、`device.serial_number()` | 网络状态、SSID、IPv4、Wi-Fi MAC 和信号强度，以及设备 SN |
| 等到指定臂有数据 | `device.wait_for_data(sides=("right",), timeout=5)` | 有数据时返回，超时抛出 `TimeoutError`。等待双臂时传 `("left", "right")` |
| 读取指定臂 | `device.get("right")` | `ArmReading` 或 `None` |
| 读取当前双臂快照 | `device.read_latest()` | `Feedback`，含 `state`、`left`、`right`。使用 `Client.local()` |
| 等待更新 | `device.wait_next(timeout=0.2)` | 有新反馈或设备状态变化时返回 `Feedback`，超时返回 `None`。使用 `Client.local()` |
| 连续读取示教样本 | `device.read_samples(side, generation=..., after=..., limit=64)` | 按采样顺序返回指定臂的样本、下一次读取位置和已无法补回的样本数 |
| 查询连接状态和日志 | `device.status()`、`device.errors(limit=200)` | 状态字典、最近的错误和设备事件。服务请求失败抛出 `ServiceError` |
| 计算末端位姿 | `device.cartesian_pose("right")` | `position_m` 和 `orientation_xyzw` 等字段，实时求解需要七轴都有效 |

`Client.local(serial="COM13")` 的 `serial` 参数用于启动新服务。程序需要在复用服务时确定设备时，调用 `connect_device(port)`。该调用切换的是服务的设备连接，所有客户端随之读取新设备。

远程 Python 客户端或 macOS 客户端使用 `Client(url)` 订阅设备服务的 WebSocket。在设备主机上按下文“设备服务”启动服务，将示例中的 IP 替换为主机局域网地址。

```python
from omnilink import Client

with Client("http://192.168.1.100:8792") as device:
    device.wait_for_data(sides=("right",), timeout=5)
    reading = device.get("right")
    if reading is not None:
        print(reading.frame.angles_deg())
```

远程程序使用同一个 Client 实例连接或配置设备。 [Python Client](python/omnilink/client.py)

### 通过 USB 配置设备 Wi-Fi

设备通过 USB 连接后，使用 `scan_wifi()` 扫描附近网络。扫描结果标记了设备中已保存的网络，可用 `connect_saved_wifi(ssid)` 直接连接。首次连接使用 `configure_wifi()`。命令返回表示设备已接受请求，调用 `wifi_status()` 查询设备是否获得 IP。设备启动或断线时会尝试重新连接已保存的网络。通过 USB 或 Wi-Fi 连接后，可用 `serial_number()` 读取设备 SN。

```python
from getpass import getpass
from omnilink import Client

with Client.local() as device:
    device.connect_device("COM13")
    print(device.serial_number())
    print(device.scan_wifi())
    device.configure_wifi(input("Wi-Fi 名称："), getpass("Wi-Fi 密码："))
    print(device.wifi_status())
```

查到设备 IPv4 地址后，可调用 `device.connect_wifi(address)` 切换到无线反馈。开放网络使用空密码。也可以用设备屏幕加入 Wi-Fi，再把屏幕显示的 IPv4 地址传给 SDK。

同一台控制器只向一个 UDP 接收端反馈。使用支持心跳保护的固件时，切换上位机前应先关闭原连接。原接收端停止心跳约 1.2 秒后新端可以接手。多个应用可通过同一 SDK 服务共享反馈。

录制完整轨迹时可调用 `read_samples()`。SDK 复用设备的 HTTP 连接补读并返回每页的 `missing`。按返回的游标持续读取，避免超出板端每臂 256 帧的历史窗口。实时跟随应检查最新数据的年龄，补读数据仅用于还原历史。

设备概况与 `device.status()["wifi_udp_stalls_1h"]` 显示当前 Wi-Fi 连接最近一小时的收包停顿次数。相邻数据报的主机接收间隔达到 100 ms 计一次。`device.errors()` 中的 `WIFI_UDP_STALL` 带有 `udp` 字段，包含包序号、启动标识、设备发送时刻、主机接收时刻及两端间隔。包序连续时，若设备发送间隔也变长，可检查设备调度和发送资源；若仅主机接收间隔变长，可查无线传输和主机收包调度。跳序或乱序时需结合后续样本及轨迹缺口判断。设备和主机各用自己的单调时钟。

## C API

### 构建并运行示例

C 程序与 SDK 服务运行在同一台电脑上。安装 SDK wheel 后，在第一个终端启动服务并连接主臂。先把 `COM13` 换成实际串口。

```sh
omnilink-service --serial COM13
```

第二个终端进入 SDK 源码仓库。Windows 使用 Visual Studio 2022 的 C++ 桌面开发工具，Linux 使用 C 编译器。两者均需 CMake 和 Python 3。

```powershell
# Windows
cmake -S python/native -B build/c-sdk -G "Visual Studio 17 2022" -A x64 -DOMNILINK_BUILD_C_EXAMPLE=ON
cmake --build build/c-sdk --config Release
.\build\c-sdk\Release\omnilink-monitor-c.exe 8791
```

```sh
# Linux
cmake -S python/native -B build/c-sdk -DCMAKE_BUILD_TYPE=Release -DOMNILINK_BUILD_C_EXAMPLE=ON
cmake --build build/c-sdk
./build/c-sdk/omnilink-monitor-c 8791
```

`8791` 是本机二进制反馈端口。服务使用自定义 HTTP 端口时，在启动命令中加 `--feedback-port 8791` 固定反馈端口。没有硬件时，可用 `omnilink-service --demo` 启动模拟服务。示例按每臂一行输出关节角，对无效轴输出 `-`。 [monitor.c](python/native/examples/monitor.c)

### 在自己的 C 程序中调用

将 SDK 仓库放到客户工程的 `third_party/omnilink_lite_sdk` 目录。以下是最小 `CMakeLists.txt`。Windows 下构建时会把 DLL 复制到程序所在目录。

```cmake
cmake_minimum_required(VERSION 3.16)
project(customer_arm LANGUAGES C)
add_subdirectory(third_party/omnilink_lite_sdk/python/native)
add_executable(read_joints read_joints.c)
target_link_libraries(read_joints PRIVATE omnilink::c)
if(WIN32)
    add_custom_command(TARGET read_joints POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
        "$<TARGET_FILE:omnilink_c>" "$<TARGET_FILE_DIR:read_joints>")
endif()
```

将以下代码保存为 `read_joints.c`。示例读取右臂，左臂用 `OMNILINK_LEFT`。

```c
#include <omnilink/sdk.h>
#include <stdio.h>
#include <stdlib.h>

int main(void)
{
    omnilink_client *client = NULL;
    int32_t status = omnilink_open(OMNILINK_DEFAULT_PORT, &client);
    if (status != OMNILINK_OK) {
        fprintf(stderr, "open failed (%d)\n", (int)status);
        return EXIT_FAILURE;
    }

    omnilink_feedback feedback;
    status = omnilink_wait_next(client, 3000, &feedback);
    omnilink_close(client);
    if (status != OMNILINK_OK) {
        fprintf(stderr, "read failed (%d)\n", (int)status);
        return EXIT_FAILURE;
    }

    const omnilink_arm *arm = &feedback.arms[OMNILINK_RIGHT];
    if (feedback.state != OMNILINK_CONNECTED || !arm->present) {
        fputs("no right arm feedback\n", stderr);
        return EXIT_FAILURE;
    }
    for (unsigned axis = 0; axis < OMNILINK_AXES; ++axis) {
        if (arm->valid_mask & (1u << axis))
            printf("J%u %.2f deg\n", axis + 1, arm->angle_cdeg[axis] / 100.0);
    }
    return EXIT_SUCCESS;
}
```

在客户工程根目录执行 `cmake -S . -B build` 和 `cmake --build build --config Release`，再运行生成的 `read_joints`。SDK 服务需要在读取前启动。

| 接口 | 参数与结果 |
| --- | --- |
| `omnilink_open(port, &client)` | 创建客户端句柄，首次读取时连接本机反馈端口 |
| `omnilink_connect_usb(client, port)`、`omnilink_connect_wifi(client, ipv4)` | 指定 SDK 服务要连接的设备 |
| `omnilink_disconnect_device(client)` | 断开 SDK 服务与当前设备的连接 |
| `omnilink_zero(client, side, operation, mask, undo_token, &state)` | 查询、设零、清除或撤销零位。查询用掩码 0，撤销使用返回的 `undo_mask` 和 `undo_token` |
| `omnilink_read_latest(client, &feedback)` | 读取当前快照。`OMNILINK_OK` 表示收到快照，仍需检查连接状态和对应臂的 `present` |
| `omnilink_wait_next(client, timeout_ms, &feedback)` | 等待快照变化。超时返回 `OMNILINK_TIMEOUT`，输出结构只在成功时更新 |
| `omnilink_read_samples(client, side, &cursor, samples, capacity, &batch)` | 每臂使用独立的零初始化 `omnilink_sample_cursor`，一次读取 1–128 个样本。成功后游标自动推进，检查 `batch.count` 和 `batch.missing`。收到 `OMNILINK_STALE_CURSOR` 时结束旧轨迹段 |
| `omnilink_close(client)` | 释放客户端句柄。每个句柄的调用需要串行执行 |

`OMNILINK_UNAVAILABLE` 表示反馈连接不可用，可检查服务进程和反馈端口。`angle_cdeg` 是 `0.01°` 单位的整数，`valid_mask` 的 bit 0–6 对应 J1–J7。Windows 部署时随程序分发 DLL，Linux 将 `libomnilink_c.so` 安装到动态链接器可加载的位置。 [sdk.h](python/native/include/omnilink/sdk.h)

通过 USB 配网时，调用 `omnilink_configure_wifi(client, ssid, password, &info)`，然后调用 `omnilink_wifi_status(client, &info)` 查询连接状态和 IPv4 地址。两个接口使用同一个 SDK 句柄。配置返回 `OMNILINK_OK` 表示设备已接受请求，`info.state == OMNILINK_WIFI_CONNECTED` 表示已连接 Wi-Fi。

读取设备 SN 时，声明 `char sn[OMNILINK_SERIAL_NUMBER_CAPACITY]` 并调用 `omnilink_serial_number(client, sn)`。返回 `OMNILINK_OK` 时，SN 是以 NUL 结尾的字符串。空字符串表示当前没有可用的设备 SN。

## C++ 集成

本机实测角、双臂快照、精细键和离合可使用 [C++17 Device](cpp/include/omnilink/device.hpp)，应用链接 `omnilink::device`。在根目录配置 `-DOMNILINK_BUILD_CPP=OFF` 可仅构建本机接口，免去 Boost 和 JSON 依赖。需先启动本机 SDK 服务。见 [Python、C、C++ 接口对照和时间语义](docs/api-parity.zh-CN.md)。

```cpp
#include <omnilink/device.hpp>
// 在函数内使用
auto arm = omnilink::Device::open();
auto states = arm.read_states();
auto j1 = states.right.angles_deg[0];  // std::optional<double>
```

原有 HTTP 和 WebSocket 客户端 `omnilink::Client` 依赖 C++17、CMake 3.16+、Boost 1.74+ 和 nlohmann/json 3.10+。应用链接 `omnilink::sdk`。

```cpp
#include <omnilink/sdk.hpp>

omnilink::Client device("127.0.0.1", "8790");
auto frame = device.read_feedback();
auto angles = frame.at("arms").at("right").at("angles");
```

`read_feedback()` 等待下一次服务快照。C++ 客户端使用本地 HTTP 和 WebSocket 连接。设备通过 USB 连接时，可以调用 `configure_wifi(ssid, password)` 和 `wifi_status()` 配网并读取状态。调用 `serial_number()` 读取设备 SN，当前没有可用 SN 时返回 `std::nullopt`。 [C++ 公共头文件](cpp/include/omnilink/sdk.hpp)

## 数据与零位

| 字段 | 含义 |
| --- | --- |
| `angles_deg()` / `angles` | 每臂依序返回 J1–J7。设备输出零位校正后的连续角度，可跨过 ±180°，分辨率为 0.01°。无效轴在 Python 为 `None`，在 C++ JSON 中为 `null` |
| `raw16` | 固件上传的 7 个原始编码器值 |
| `valid_mask` | bit 0–6 分别表示 J1–J7 是否有效 |
| `usb_sequence` | 每侧独立的 USB 帧序号，跳号统计可从设备对象读取 |
| `device_time_us` / `snapshot_time_us` | 设备发帧和采样时刻，单位微秒，来自设备计时器的低 32 位 |

左右臂各有独立的采样序号和时刻。计算连续角度时，每侧使用一个 `Unwrapper`，用 `reading.reference_changed_since(previous)` 检测坐标系变化并调用 `reset()`。

### 笛卡尔位姿

输入按 J1–J7 排列的七个关节角，单位为度。结果是末端连杆相对于 URDF 的 `base_link` 的位姿。`position_m` 为 XYZ，单位为米。`orientation_xyzw` 为四元数。

```python
from omnilink import Client, forward_kinematics

pose = forward_kinematics("right", [0.0] * 7)
with Client() as device:
    live_pose = device.cartesian_pose("right")
```

C++ 使用 `device.cartesian_pose(omnilink::Side::right)` 读取实时位姿，也可传入 `std::array<double, 7>` 计算指定关节角的位姿。C 使用 `omnilink_forward_kinematics()` 基于内置 URDF 直接计算。实时计算要求七轴反馈均有效。

### 零位

| 操作 | Python | C++ |
| --- | --- | --- |
| 查询右臂零位 | `device.query_zero("right")` | `device.query_zero(omnilink::Side::right)` |
| 将右臂 J1 当前姿态设为零位 | `device.zero("right", mask=0x01)` | `device.zero(omnilink::Side::right, 0x01)` |
| 清除右臂 J1 的零偏 | `device.restore_zero("right", mask=0x01)` | `device.restore_zero(omnilink::Side::right, 0x01)` |

零位保存在设备中。默认选择该侧全部 7 轴。设零或恢复超时后，先查询设备状态再决定是否重试。

设零返回撤销记录时，可通过 Python 的 `device.undo_zero(side, result.undo)` 或 C++ 的 `undo_zero(side, mask, token)` 回退最近一次设置。撤销令牌用过即失效。

## 错误码

| 轴级错误码 | 含义 |
| --- | --- |
| `ENCODER_BUS_ERROR` | 总线错误 |
| `ENCODER_NACK` | 编码器未应答 |
| `ENCODER_INVALID` | 数据无效 |

每帧每轴最多一个错误码，优先级按表中顺序。诊断快照中 `mask` 的 bit 0–6 对应 J1–J7。 [错误码定义](python/omnilink/errors.py)

通过 USB 或 Wi-Fi 连接后，SDK 自动从设备 Flash 补读诊断事件，并按设备 ID、日志代次和事件序号去重。`device.errors(limit=20_000)` 可读取本机数据库中保留的历史。带 `device` 字段的条目来自设备，`device.uptime_us` 是开机后的事件时刻。设备有绝对时间时，`timestamp` 显示事件发生时间，否则使用主机导入时间。`device.synchronized_at` 保留导入时间。

## LeRobot 用例

仓库自带 `omnilink` 遥操作插件。插件通过 Python SDK 读取主臂，支持原始关节角、关节映射和 Poinsot 逆解。 [安装和运行说明](examples/lerobot/README.zh-CN.md)

```bash
python -m pip install ./python ./examples/lerobot
```

## 设备服务

本机使用 `Device.open()` 即可。独立网页直接连接控制器，不需要安装 SDK。SDK 与网页不能同时占用同一个 USB 串口，需要同时使用时可让 SDK 走 USB，网页走 Wi-Fi。

远程程序可在受信局域网内通过 `Client(url)` 接入。先在设备主机执行以下命令。

```sh
python -m omnilink.service.cli --host 0.0.0.0 --port 8792
```

客户端使用 `Client("http://主机IP:8792")` 连接。此端口提供 SDK 接口，网页单独部署。

二开程序可以检查指定组件并在用户确认后安装。下面以 URDF 为例。

```python
from omnilink import Client

with Client.local() as device:
    release = device.check_update("urdf", channel="stable")
    if release["status"] == "available":
        print(release["version"], release["size"])
        if input("安装此版本？[y/N] ").strip().lower() == "y":
            device.install_update(release)
```

组件名支持 `controller`、`urdf`、`sdk`。固件安装提交后可用 `device.firmware_update_status()` 查询进度。 [更新日志](CHANGELOG.md)


## 开发

从源码构建需要 Python，Windows 和 Linux 还需要 C 编译器。运行以下命令构建当前平台的 wheel。

```sh
python -m pip wheel --no-deps ./python --wheel-dir python/dist
```

```sh
python -m pip install -e "./python[dev]"
python -m pytest python/tests
```

Python 测试使用模拟串口和固定协议帧。 [USB 协议](docs/protocol.zh-CN.md) · [Poinsot 逆解库](https://github.com/omnix-robot/poinsot)

## 许可证

本项目采用 BSD-3-Clause。 [LICENSE](LICENSE) · [NOTICE](NOTICE)

Copyright © 2026 全为具身科技有限公司（OmniX Robotics）
