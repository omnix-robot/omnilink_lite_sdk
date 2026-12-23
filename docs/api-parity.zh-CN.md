# OmniLink Lite 1.0.11 本机接口对照

本页对照 [Python Device](../python/omnilink/public_device.py)、[C SDK](../python/native/include/omnilink/sdk.h) 和 [C++17 Device](../cpp/include/omnilink/device.hpp)。Python 的缩放和按键方法继承自 [Client](../python/omnilink/client.py)。C++ 只提供一个设备类 `omnilink::Device`。

## 连接和生命周期

Python `Device.open()` 会查找或启动采集进程。C 和 C++ 需要先启动匹配版本的本机服务，例如 `python -m omnilink.service.cli`。升级后关闭旧的采集进程再启动。二进制端口默认 8791，HTTP 端口默认 8790。自定义端口时可在启动服务时指定 `--feedback-port`。

C 先用 `omnilink_open(OMNILINK_DEFAULT_PORT, &h)` 分配句柄，随后调用下表的函数。只分配句柄不会选择设备。C++ 使用 `#include <omnilink/device.hpp>`，链接 `omnilink::device`，各静态方法的可选端口为本机服务的 HTTP 端口，默认 8790。服务通过 `/api/feedback` 告知 SDK 二进制端口。C 的 `omnilink_open` 仍直接传二进制端口。Windows 需让运行程序可找到 C 动态库。

| 用途 | Python | C | C++ |
| --- | --- | --- | --- |
| 枚举 USB 候选和当前连接 | `Device.discover()` | `omnilink_discover(h, devices, &count)` | `Device::discover()` |
| 加入当前采集，空闲时选唯一 USB | `Device.open()` | `omnilink_attach(h, OMNILINK_AUTO, NULL)` | `Device::open()` |
| 指定 USB 串口 | `Device.open(port=p)` | `omnilink_attach(h, OMNILINK_USB, p)` | `Device::open_usb(p)` |
| 指定设备 IPv4 | `Device.open(address=ip)` | `omnilink_attach(h, OMNILINK_WIFI, ip)` | `Device::open_wifi(ip)` |
| 按唯一序列号选择 | `Device.open(serial_number=sn)` | `omnilink_attach(h, OMNILINK_SERIAL_NUMBER, sn)` | `Device::open_serial(sn)` |
| 释放当前读者 | `close()` 或退出 `with` | `omnilink_close(h)` | `close()` 或析构 |

- 指定设备与正在采集的设备不匹配时，上表的打开操作失败。序列号匹配忽略大小写。枚举不会扫描局域网。C 的 `devices` 需容纳 `OMNILINK_MAX_DEVICES` 项，最多 128 项，序列号未知时是空字符串。
- 服务级操作会影响其他读者。Python 和 C++ 的 `Device` 方法 `connect_device`、`connect_wifi`、`disconnect_device` 对应 C 的 `omnilink_connect_usb`、`omnilink_connect_wifi`、`omnilink_disconnect_device`。需要切换设备时先暂停跟随。C++ 切换或断开成功后会关闭当前对象，切换后重新打开读者。C 建议使用单独的未绑定句柄执行这些操作。
- 同一 C 或 C++ 句柄的调用应串行执行。C 新增接口沿用 ABI 1，保留旧结构体布局和原有指令。新功能要求更新服务和动态库。

## 实测反馈

表中 `s` 为臂侧。Python 用 `"right"` 或 `"left"`，C 用 `OMNILINK_RIGHT` 或 `OMNILINK_LEFT`，C++ 用 `Side::right` 或 `Side::left`。Python 超时用秒，C 和 C++ 用毫秒，原生等待范围 0 到 60000，传输时间另计。0 仍会查询当前数据。

| 用途 | Python | C | C++ Device |
| --- | --- | --- | --- |
| 单臂实测角 | `read_joints(s, 5)` | `omnilink_read_joints(h, s, 5000, q)` | `read_joints(s, 5000)` |
| 单臂角度和时间 | `read_state(s, 5)` | `omnilink_read_state(h, s, 5000, &state)` | `read_state(s, 5000)` |
| 双臂实测角 | `read_arms(5)` | `omnilink_read_arms(h, 5000, pair)` | `read_arms(5000)` |
| 双臂角度和时间 | `read_states(5)` | `omnilink_read_states(h, 5000, states)` | `read_states(5000)` |
| 当前快照 | `read_latest()` | `omnilink_read_latest(h, &f)` | `read_latest()` |
| 等更新或状态变化 | `wait_next(3)` | `omnilink_wait_next(h, 3000, &f)` | `wait_next(3000)` |
| 历史分页 | `read_samples(s, limit=64)` | `omnilink_read_samples(h, s, &cursor, rows, 64, &batch)` | `read_samples(s, {}, 64)` |

- 实测角按 J1 到 J7 排列，单位为度，支持跨 ±180° 的连续角。无效轴为 Python `None`、C `NAN`、C++ `std::nullopt`。状态的 `valid_mask` 位 0 是 J1，全有效为 `0x7f`。重复调用可以读到同一帧。双臂要求同一份快照里两侧反馈均不超过 200 ms，各臂的采样时间和序号独立。双臂结果用 Python 字典键、C 数组下标右 0 左 1、C++ 的 `.right` 和 `.left` 访问。
- 状态中的 `sequence` 是该侧的角度帧序号，`snapshot_sequence` 是采样轮次。`snapshot_time_us` 为设备采样时刻，`sent_at_us` 为发送时刻。两者均为 32 位微秒，约 71.6 分钟回绕一次。同一时钟的差值按无符号 32 位取模，不跨重启计算。**兼容字段** `JointState.device_time_us` 和 `omnilink_joint_state.device_time_us` 保留采样时刻，底层 `AngleFrame`、`omnilink_arm` 和历史样本里的 `device_time_us` 则为发送时刻。
- `received_at_ns` 是本机单调时钟的收帧时刻。Python 用 `time.perf_counter_ns()`，C 和 C++ 用 `omnilink_monotonic_ns()`，减去收帧时刻再除以 1e6 可得帧龄毫秒数。设备时间和主机时间不能直接相减。
- 快照允许单侧缺失、断开及重连状态。Python 缺侧为 `None`，C 和 C++ 快照按 `OMNILINK_RIGHT` 和 `OMNILINK_LEFT` 索引，缺侧时 `present == 0`。C++ 的 `Side` 枚举值与上述下标一致。快照和历史的 `angle_cdeg` 单位为 0.01°，必须结合掩码使用。C++ `Device::read_feedback()` 读取推送流，可能有排队帧，不能替代当前快照或按更新等待。
- 历史每页最多 128 条。Python 用返回的 `generation` 和 `next_after` 续读，C 每侧用一个零初始化游标，C++ 把 `page.next` 传给下一次调用。检查 `missing`。游标失效后重新开始记录段，历史数据仅供回放和记录。

## 精细速率、按键和对齐

| 用途 | Python | C | C++ Device |
| --- | --- | --- | --- |
| 查询设备倍率与离合 | `motion_profile(timeout=2.5)` | `omnilink_wait_motion_profile(h, 2500, &p)` | `motion_profile(2500)` |
| 保存速率并取得确认 | `set_fine_rate(30)` | `omnilink_save_fine_rate(h, 30, NULL, &saved)` | `set_fine_rate(30)` |
| 启用按键模式 | `enable_fine_mode()` | `omnilink_enable_fine_mode(h, 1.0, 0.0)` | `enable_fine_mode()` |
| 精细键 | `set_fine_pressed(down)` | `omnilink_set_fine_pressed(h, down)` | `set_fine_pressed(down)` |
| 离合键 | `set_clutch_pressed(down)` | `omnilink_set_clutch_pressed(h, down)` | `set_clutch_pressed(down)` |
| 单臂缩放 | `read_scaled_joints(s)` | `omnilink_wait_scaled_joints(h, s, 5000, q)` | `read_scaled_joints(s)` |
| 双臂缩放 | `read_scaled_arms()` | `omnilink_wait_scaled_arms(h, 5000, pair)` | `read_scaled_arms()` |
| 单臂立即对齐 | `align_to_real(s)` | `omnilink_align_to_real(h, s, q)` | `align_to_real(s)` |
| 双臂立即对齐 | `align_arms_to_real()` | `omnilink_align_arms_to_real(h, pair)` | `align_arms_to_real()` |
| 单臂平滑对齐一步 | `smooth_align_to_real(s)` | `omnilink_smooth_align_to_real(h, s, q)` | `smooth_align_to_real(s)` |
| 双臂平滑对齐一步 | `smooth_align_arms_to_real()` | `omnilink_smooth_align_arms_to_real(h, pair)` | `smooth_align_arms_to_real()` |
| 清除单侧起点 | `reset_scaled_joints(s)` | `omnilink_reset_scaled_joints(h, s)` | `reset_scaled_joints(s)` |

- 设备速率为 10 到 100 的整数百分比。为防止覆盖并发编辑，Python 可传 `expected=p`，C 将上表的 `NULL` 换为 `&p`，C++ 在百分比后传 `&p`。遇到冲突或未确认的写入，先重读。原 C `omnilink_set_fine_rate` 只返回状态码，`omnilink_get_motion_profile` 和 `omnilink_read_scaled_*` 立即查询。
- 普通模式按设备速率累加实测增量。按键模式在首次缩放读取前启用，按下和松开都要报告。默认跟随设备速率，C 的 `target=0` 对应 Python 的 `None` 和 C++ 的 `std::nullopt`。显式 `target` 范围为 (0, 1]，仅当前读者使用。稳态增益为 `min(1, target / reach_ratio)`，进入和退出有过渡，另有行程和偏差限制。
- 程序离合只保持当前读者的虚拟输出，设备离合也会生效。全部松开后第一次读取重建参考，后续移动从保持值继续。实测角始终更新。`profile.clutch_held` 描述设备状态，不能用来读取程序键状态。离合不承担急停功能。
- 首次接合或立即对齐前先释放离合并暂停跟随。双臂对齐要么两侧都成功，要么都保留原起点。按键模式不支持按时间平滑对齐。原生立即对齐直接查询，Python 首次可等待，传 `timeout=0` 可按相同方式调用。
- 缩放读取只在初次建立起点时等待。已接合后，缺轴、采样中断、零位变化或反馈过期均需停止跟随，核对姿态后再对齐。设备重启或会话变化后重新打开。Python 在本地处理推送的缩放数据，C 和 C++ 在采集服务端按读者处理，调用时刻可能对应不同帧。

## 错误和边界

| 情况 | Python | C | C++ Device |
| --- | --- | --- | --- |
| 等待更新或查询配置超时 | `None` | `OMNILINK_TIMEOUT` | `std::nullopt` |
| 实测或缩放读取超时 | `TimeoutError` | `OMNILINK_TIMEOUT` | `omnilink::TimeoutError` |
| 参数无效 | `ValueError` | `OMNILINK_INVALID_ARGUMENT` | `std::invalid_argument` |
| 设备会话变化或请求被拒绝 | `ConnectionError` 或其子类 | `OMNILINK_UNAVAILABLE` 或 `OMNILINK_DEVICE_REJECTED` | `omnilink::ConnectionError` |
| 历史游标过期 | `ServiceError`，HTTP 409 | `OMNILINK_STALE_CURSOR` | `omnilink::DeviceError`，检查 `code` |

C 只有返回 `OMNILINK_OK` 才能使用输出。出错后停止跟随，避免复用旧目标。按键模式已接合时重复启用会被拒绝，Python 抛 `RuntimeError`。Python 通过 HTTP 写入超时也可能收到 `ServiceError`。C++ 本机服务连接失败会抛出 `omnilink::ConnectionError`，传输超时会抛出 `omnilink::TimeoutError`。

### C++ 设备管理

C++ 只需打开一个 `Device`。在同一个对象上调用以下方法，不必再建立第二个读者。

| 功能 | Python 与 C++ Device | 说明 |
| --- | --- | --- |
| 状态、设备信息、错误记录 | `status()`、`device_info()`、`errors(limit)` | C++ 返回 JSON，日志条数为 1 到 20000 |
| 序列号、串口列表 | `serial_number()`、`ports()` | 序列号未知时 Python 为 `None`，C++ 为 `std::nullopt` |
| 查询或配置网络 | `wifi_status()`、`configure_wifi(ssid, password)` | 通过 USB 配网，接受请求后仍需查询连接状态 |
| 末端位姿 | `cartesian_pose(s)`、`cartesian_pose(s, q)` | 实时读取需七轴有效，或显式传入 J1 到 J7 的角度 |
| 零位 | `query_zero`、`zero`、`restore_zero`、`undo_zero` | 写操作改变标定。C++ 撤销使用侧别、掩码和令牌，Python 使用侧别和撤销对象 |

C++ 的服务地址固定为本机回环地址，跨电脑读取仍可使用 Python `Client(url)`。C 的 `omnilink_serial_number` 只读序列号。实时末端位姿使用服务的 `cartesian_pose`，C 的 `omnilink_forward_kinematics` 使用传入角度和内置模型。设备搜索、状态快照、历史分页、实测角、缩放角和末端位姿各有独立含义。Python 独立的 `FineMode` 类、自定义 TCP 模型、Wi-Fi 扫描和连接已保存网络暂未提供三端统一接口。

## 离线验证

准备 Python SDK 依赖、C++17、Boost 1.74+ 和 nlohmann/json 3.10+，从仓库根目录运行。测试程序只连接测试进程创建的回环端口。

```sh
cmake -S . -B build/contract -DOMNILINK_BUILD_CONTRACT_TESTS=ON
cmake --build build/contract --config Release
ctest --test-dir build/contract -C Release --output-on-failure
```
