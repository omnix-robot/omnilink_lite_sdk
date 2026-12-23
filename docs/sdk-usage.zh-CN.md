# OmniLink Lite SDK 使用手册

OmniLink Lite 开放 USB 串口协议。你可以直接用自己的语言读取设备，也可以使用官方 SDK 这一参考实现。需要自行解析时，从波特率、分帧规则和校验样例开始。[公开协议](protocol.zh-CN.md) · [独立读取示例](../examples/portable_usb/omnilink_usb.py)

## 用 Python 读第一组角度

在 Windows x64 上使用本次开发版离线包时，准备 64 位 Python 3.12，解压整个 ZIP，把主臂插入 USB，在解压目录执行 `python read_joints.py`。已有环境也可以安装包含 `Device` 接口的 wheel。运行下面的示例即可读取右臂 J1–J7 的角度，单位为度。无效轴返回 `None`。

```python
from omnilink import Device

with Device.open() as arm:
    print(arm.read_joints("right"))
```

在同一设备句柄上可以多次读取左右臂。最后一个 SDK 客户端退出后，采集进程在短暂空闲期后释放连接。

## 选择设备

| 场景 | 用法 |
|---|---|
| 正在采集或只接了一台 USB 主臂 | `Device.open()` |
| 查看候选设备和串口 | `Device.discover()` |
| 选择 USB 串口 | `Device.open(port="COM13")` |
| 按已发现的设备序列号打开 | `Device.open(serial_number=sn)`，使用发现结果返回的 SN |
| 设备已通过 Wi-Fi 入网 | `Device.open(address="192.168.77.206")`，使用设备实际 IPv4 |

一个采集进程同时采集一台双臂控制器，多个脚本可以共享。独立网页直接连接控制器，SDK 使用 USB 时网页可经 Wi-Fi 接入同一设备。

## 读当前姿态

```python
from omnilink import Device

with Device.open() as arm:
    frame = arm.read_state("left")
    print(frame.angles_deg, frame.sequence, frame.valid_mask)
```

`read_joints()` 和 `read_state()` 取最新快照。即使上一次反馈仍然有效，两次调用也可能返回同一序号。`read_state` 的 `device_time_us` 对应设备采样时间，`received_at_ns` 来自主机单调时钟。没有新鲜反馈时最多等待 `timeout` 秒，默认 5 秒。超过时限会抛出 `TimeoutError`；设备连接代次改变会抛出 `ConnectionError`，此时重新打开设备，并开始新的记录段。

用 `read_states()` 或 `read_arms()` 从同一份快照读取两臂，按 `"right"` 和 `"left"` 取值。状态中的 `snapshot_time_us` 是采样时间，`sent_at_us` 是发送时间。详见[三种语言的接口、时间和异常对照](api-parity.zh-CN.md)。

## 缩放后的输出

胸屏「设置 → 精细模式」、Studio「精细模式」与 SDK 共用一个精细速率，左右臂同时生效。用 `saved = device.set_fine_rate(30)` 保存到设备，读取 `saved.fine` 核对结果。传入 10 至 100 的整数百分比，默认 30%。USB 与 Wi-Fi 均可使用。更新 SDK 后请重启采集服务。

编辑开始时可用 `profile = device.motion_profile(timeout=2.5)` 读取当前值。确认不是 `None` 后，用 `device.set_fine_rate(30, expected=profile)` 防止覆盖编辑期间其他端的更新。发生冲突或未收到确认时，先核对设备当前值。保存操作只在用户修改设置时调用。保持同一个 SDK 句柄，在控制循环中读取缩放后的输出。Python 按键接口见[精细模式与离合](fine-mode.zh-CN.md)。

```python
from omnilink import Device

with Device.open() as device:
    print(device.read_joints("right"))          # 真实关节角，供显示和记录
    print(device.read_scaled_joints("right"))   # 缩放后的输出，供控制或逆解
    print(device.read_scaled_arms())            # 同一份采集快照里的双臂输出，要求两臂都有效
```

两个单臂接口都按 J1–J7 排列，单位为度。自定义逆解只需将主臂输入改为 `read_scaled_joints()`，沿用原来的方向、偏置和弧度换算。每侧首次读取以实测姿态为起点。各句柄独立建立起点，重复读取同一帧不会重复累加。调整速率无需重新对齐。

| 真实关节角 | 当前倍率 | 缩放后的输出 |
| --- | --- | --- |
| 60° | 0.30× | 60° |
| 70° | 0.30× | 63° |
| 70° | 1.00× | 63° |
| 75° | 1.00× | 68° |

采集进程按接收顺序展开角度，逐帧累加「关节增量 × 当前倍率」。切回 1× 会保留此前形成的偏移。倍率作用于关节增量，末端实际位移取决于机构和逆解。从臂控制器仍需限制行程、速度和加速度。

- `device.motion_profile(timeout=2.5)` 等待设备精细参数，超时返回 `None`。`profile.fine` 为整数百分比，`profile.scale` 为对应的小数倍率。默认 `timeout=0` 只查缓存，首次调用会启动反馈订阅。
- `read_scaled_joints()` 首次最多等待 5 秒。任一关节无效、角度超过 200 ms 未更新或倍率超过 2.5 秒未刷新时，已接合的读取会报错，不会自动切到 1×。部分编码器离线时仍可用 `read_joints()` 查看有效轴。
- 收到 `TimeoutError` 或 `ConnectionError` 时先暂停跟随。反馈中断或重新设零后，核对主从姿态，再显式对齐。设备会话变更后重新打开句柄。

### 对齐主臂姿态

**立即对齐**会让缩放后的输出直接变为实测角度，可能产生跳变。先暂停从臂跟随并释放离合，再在控制循环外单次调用。确认新目标适合从臂当前位置后再恢复跟随。

```python
angles = device.align_to_real("right")     # 返回对齐时的七轴实测角度
target = device.read_scaled_joints("right")  # 后续从该起点继续按倍率累加
```

对齐只影响当前句柄的选定侧，保留倍率、设备零位和其他读取者的起点。网页按钮只对齐本页预览。两臂一起对齐用 `device.align_arms_to_real()`，任一侧缺轴、数据过期或离合保持时，两侧都不会改动。旧接口 `reset_scaled_joints()` 清除起点，留到下次读取时再建立。

**平滑对齐**在原倍率的增量上逐步校正偏移。接合后每个控制周期只选下面一种读取方式，松开时切回普通缩放读取，保留已完成的校正。不要把同一周期的平滑读取和普通读取串起来调用。

```python
# align_held 来自当前按键状态。接合期间保持同一组主臂
if dual_arm:
    arms = device.smooth_align_arms_to_real() if align_held else device.read_scaled_arms(timeout=0)
else:
    q = (device.smooth_align_to_real("right") if align_held
         else device.read_scaled_joints("right", timeout=0))
```

建议保持主臂静止直到完成。各轴沿最短角度方向同步校正，跨越 ±180° 时保持输出连续。每段五次曲线至少持续 0.35 秒，按最大角差计算时长，校正项的设计上限为 60°/s 和 180°/s²。主臂移动产生的缩放增量仍会叠加。若段末偏差仍超过 0.05°，会继续下一段。从臂仍需独立限制关节位置、速度和加速度。

离合动作或相邻平滑读取的采样时间差超过 200 ms 会终止这次校正。松开并执行普通缩放读取后才能再次启动。缺轴、反馈过期、零位变化或重连时报错，先暂停跟随并核对姿态。平滑读取不能代替中断后的重新接合。

| 操作 | C++ 的 `omnilink::Device` | C |
| --- | --- | --- |
| 读取单臂 | `read_scaled_joints(Side::right)` | `omnilink_read_scaled_joints(client, OMNILINK_RIGHT, q)` |
| 对齐单臂 | `align_to_real(Side::right)` | `omnilink_align_to_real(client, OMNILINK_RIGHT, q)` |
| 平滑对齐单臂 | `smooth_align_to_real(Side::right)` | `omnilink_smooth_align_to_real(client, OMNILINK_RIGHT, q)` |
| 读取双臂 | `read_scaled_arms()` | `omnilink_read_scaled_arms(client, arms)` |
| 对齐双臂 | `align_arms_to_real()` | `omnilink_align_arms_to_real(client, arms)` |
| 平滑对齐双臂 | `smooth_align_arms_to_real()` | `omnilink_smooth_align_arms_to_real(client, arms)` |
| 倍率和离合 | `motion_profile()` | `omnilink_get_motion_profile(client, &profile)` |
| 保存双臂精细速率 | `set_fine_rate(30)` | `omnilink_set_fine_rate(client, 30)` |

C 使用 `double q[7]`、`double arms[2][7]` 和 `omnilink_motion_profile profile`，右臂索引 0，左臂索引 1。仅在返回 `OMNILINK_OK` 时使用结果。C++ 双臂结果有 `.right` 和 `.left`，失败时抛出异常。C++ 首次缩放读取默认最多等待 5 秒，C 的 `omnilink_read_scaled_*` 立即查询，`omnilink_wait_scaled_*` 可指定首次等待毫秒数。接合后两者在缺少新鲜数据时都会立即报错。原始反馈和历史采样仍为实测值。更新 SDK 后重启采集服务。

### 双臂离合

已接合时，在胸屏按住「按住离合」，确认开启后可收回主臂。两处均释放后，首帧只更新测量基准，后续从原输出继续。无需重新对齐，也无需调用 `reset_scaled_joints()` 或 `reengage()`。使用 `motion_profile().clutch_held` 查询控制器的最近状态，先检查返回的倍率配置是否为 `None`。该状态供显示，采集进程按每个样本的标志处理离合。

离合只保持 `read_scaled_joints()`、`read_scaled_arms()` 和启用 `device_scale` 的插件输出。真实角度、原始采集和用户直接读取实测角度的控制程序照常更新。首次接合时若离合已开启，先解除离合、核对姿态。缺轴、设零、重启及断线沿用原有中断处理。升级后重新启动采集进程。网页的「预览离合」仅适用于旧固件的本地演示。

## 用设备采样顺序录制轨迹

维护本读者自己的 `generation` 和 `after` 游标。第一次调用从当前保留窗口的最早样本开始。每页最多 128 个样本，`missing` 表示该页无法补回的数量。用设备采样时间绘制曲线可以避免把主机调度抖动误认为关节速度变化。

```python
import csv
import time
from omnilink import Device

with Device.open() as arm, open("right_arm.csv", "x", newline="") as out:
    writer = csv.writer(out)
    writer.writerow(["sequence", "device_us", *[f"J{i}_deg" for i in range(1, 8)]])
    generation = after = None
    end = time.monotonic() + 5
    while time.monotonic() < end:
        page = arm.read_samples("right", generation=generation, after=after, limit=128)
        if page["missing"]:
            print("这一页缺少的样本数", page["missing"])
        for sample in page["samples"]:
            values = [v / 100 if sample["valid_mask"] & (1 << i) else None
                      for i, v in enumerate(sample["angle_cdeg"])]
            writer.writerow([sample["sequence"], sample["snapshot_time_us"], *values])
        generation, after = page["generation"], page["next_after"]
        if len(page["samples"]) < 128:
            time.sleep(0.02)
```

## 设备信息、日志和模型

在同一设备句柄上，`arm.device_info()` 读取身份和固件信息，`arm.errors(limit=20)` 查看最近日志。`arm.query_zero("left")` 读取零位状态，`arm.cartesian_pose("right")` 根据实时七轴角计算末端位姿。更多校准、配网和模型用法见仓库 README。

## 反馈如何传到应用

- **主臂到电脑。** 有线使用 USB 串口，无线姿态流使用 UDP。采集进程集中解析和校验帧，维护每臂的最新反馈与样本窗口。
- **Python、C 到采集进程。** 实时读取复用一条本机 TCP 二进制连接。`read_joints` 调用一次就取一次最新快照。Python 的历史分页、设备操作等复用现有本地请求接口。
- **反馈和录制。** SDK 通过 WebSocket 接收最新姿态，完整录制走独立游标。多个读者不会互相消耗样本。
- **耗时指标。** SDK 调用耗时从发起读数到函数返回；反馈年龄从主机收到硬件帧到应用取得它。两项均不等同于传感器运动到屏幕显示的端到端时延。
