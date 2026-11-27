# OMNILINK LITE SDK

<p align="center"><strong>OMNILINK LITE 双臂主臂的 USB 上位机 SDK</strong></p>

<p align="center"><a href="README.md">English</a> · <strong>简体中文</strong></p>

<p align="center">
  <a href="#快速上手">快速上手</a> ·
  <a href="#python-api">Python API</a> ·
  <a href="#c-集成">C++ 集成</a> ·
  <a href="#lerobot-用例">LeRobot 用例</a> ·
  <a href="#错误码">错误码</a>
</p>

SDK 从 OMNILINK LITE 固件读取双臂各 7 轴关节角和轴级诊断，也支持查询、设置和恢复设备零位。

| SDK | 入口 | 环境要求 | 系统 |
| --- | --- | --- | --- |
| [**Python**](python/) | `import omnilink` | Python 3.8+、pyserial 3.5+ | Windows · Linux · macOS |
| [**C++**](cpp/) | `omnilink::sdk` | C++17、CMake 3.16+ | Windows · Linux |

## 快速上手

用 USB 接上设备后，将以下命令里的 `COM12` 替换为本机端口。Linux 常用 `/dev/ttyACM0`，macOS 常用 `/dev/cu.usbmodem*`。

```bash
git clone https://github.com/omnix-robot/omnilink_lite_sdk.git
cd omnilink_lite_sdk
```

### 1. 运行 Python 监视器

在仓库根目录安装 SDK。监视器支持列设备、查看角度、按侧设置或恢复零位。 [Python 监视器](python/omnilink/cli.py)

```sh
python -m pip install ./python
omnilink-monitor --list
omnilink-monitor --port COM12
```

### 2. 运行 C++ 监视器

在仓库根目录构建。监视器显示双臂实时角度、错误码和关节掩码。 [C++ 监视器](cpp/examples/monitor.cpp)

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --config Release
```

| 构建环境 | 启动监视器 |
| --- | --- |
| Windows · Visual Studio | `./build/Release/omnilink-monitor-cpp.exe COM12` |
| Linux | `./build/omnilink-monitor-cpp /dev/ttyACM0` |

## Python API

`OmniLink.open()` 可自动查找单台设备。连接多台设备时传入具体端口。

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

## C++ 集成

将此仓库放到项目的 `omnilink_lite_sdk` 目录，并把 SDK 链接到自己的目标。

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

持续采集时，在同一线程循环调用 `device.poll(50ms)` 并读取左右臂的最新帧。`poll()` 同时维护 USB 心跳。 [C++ 公共头文件](cpp/include/omnilink/sdk.hpp)

## 数据与零位

| 字段 | 含义 |
| --- | --- |
| `angles_deg()` | 每臂依序返回 J1–J7。设备输出零位校正后的单圈角度，范围为 `[-180°, 180°)`，分辨率为 0.01°。无效轴在 Python 为 `None`，在 C++ 为空的 `std::optional` |
| `raw16` | 固件上传的 7 个原始编码器值 |
| `valid_mask` | bit 0–6 分别表示 J1–J7 是否有效 |
| `usb_sequence` | 每侧独立的 USB 帧序号，跳号统计可从设备对象读取 |
| `device_time_us` / `snapshot_time_us` | 设备发帧和采样时刻，单位微秒，来自设备计时器的低 32 位 |
| `zero_revision` | 零位版本。用于识别零位坐标系变化 |

左右臂各有独立的采样序号和时刻。需要连续角时，每侧各使用一个 `Unwrapper`。Python 在零位版本变化时调用 `reset()`，C++ 的 `Unwrapper::update(frame)` 会自动重置。

### 零位

| 操作 | Python | C++ |
| --- | --- | --- |
| 查询右臂零位 | `device.query_zero("right")` | `device.query_zero(Side::right)` |
| 将右臂 J1 当前姿态设为零位 | `device.zero("right", mask=0x01)` | `device.zero(Side::right, 0x01)` |
| 清除右臂 J1 的零偏 | `device.restore_zero("right", mask=0x01)` | `device.restore_zero(Side::right, 0x01)` |

零位保存在设备中。默认选择该侧全部 7 轴。设零或恢复超时后，先查询设备状态再决定是否重试。

## 错误码

| 轴级错误码 | 含义 |
| --- | --- |
| `ENCODER_BUS_ERROR` | 总线错误 |
| `ENCODER_NACK` | 编码器未应答 |
| `ENCODER_INVALID` | 数据无效 |

每帧每轴最多一个错误码，优先级按表中顺序。`axis_mask` 的 bit 0–6 对应 J1–J7。 [Python 错误码定义](python/omnilink/errors.py) · [C++ 错误码定义](cpp/include/omnilink/sdk.hpp)

## LeRobot 用例

仓库自带 `omnilink` 遥操作插件。插件通过 Python SDK 读取主臂，支持原始关节角、关节映射和 Poinsot 逆解。 [安装和运行说明](examples/lerobot/README.zh-CN.md)

```bash
python -m pip install ./python ./examples/lerobot
```

## 开发

```sh
python -m pip install -e "./python[dev]"
python -m pytest python/tests
```

Python 测试使用模拟串口和固定协议帧。 [USB 协议](docs/protocol.zh-CN.md) · [Poinsot 逆解库](https://github.com/omnix-robot/poinsot)

## 许可证

本项目采用 Apache License 2.0。 [LICENSE](LICENSE) · [NOTICE](NOTICE)

Copyright © 2026 全为具身科技有限公司（OmniX Robotics）
