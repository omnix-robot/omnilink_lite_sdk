# OmniLink Lite SDK 架构与使用方法

正式 SDK 采用独立的本机采集进程，脚本和网页通过它共享同一台主臂。下文定义目标接口 `from omnilink import Device`。当前 1.0.6 的入口为 `Client`。开发版已提供正式 Device 接口与共享采集进程，Windows USB 已通过双客户端实机验证。

## 用户第一次使用

用户下载对应平台的 SDK ZIP，解压后运行 `python examples/read_joints.py`。示例随包附带，使用系统已有的 Python。接上一台 USB 主臂时，目标体验如下。

```python
from omnilink import Device

with Device.open() as arm:
    print(arm.read_joints("right"))
```

输出为 J1 到 J7 的七个角度，单位为度。比如第三个值为 `None`，表示这次反馈中 J3 无效。要读左臂就传 `"left"`。退出 `with` 会关闭当前程序的设备句柄。

## 借鉴松灵的部分

| 松灵的实现 | OmniLink 的设计 |
|---|---|
| PiPER 的 `hardware_port`、`protocol`、`piper_msgs`、`interface` 分别负责硬件通信、消息编解码、反馈类型和用户调用 | 将 USB、Wi-Fi、帧解析、设备状态、用户 API 分层。两种连接共用角度单位、轴序和错误语义。 |
| PiPER 先 `ConnectPort()`，再多次 `GetArmJointMsgs()`。pyAgxArm 先 `connect()`，随后读取 `get_joint_angles()` | `Device.open()` 建立一次连接并开始接收反馈。随后的 `read_joints()` 从当前会话读最近样本。 |
| pyAgxArm 的配置可指定型号、通信接口和通道，反馈附带时间等信息 | OmniLink 的常见情况由 SDK 识别。多设备时指定串口或 SN，无线连接可指定设备地址。需要采集时提供带时间和序号的接口。 |

松灵采用 CAN。OmniLink 已有 USB 串口、Wi-Fi 数据流和双臂协议，可直接复用自己的固件与传输格式。[PiPER 官方源码](https://github.com/agilexrobotics/piper_sdk/tree/master/piper_sdk) · [pyAgxArm 官方快速入门](https://github.com/agilexrobotics/pyAgxArm#quick-start)

## SDK 内部怎样工作

```mermaid
flowchart TD
    app[用户 Python 程序] --> api[Device 公开接口]
    web[网页上位机] --> adapter[工作台服务]
    adapter --> collector[本机采集进程]
    api --> collector
    collector --> session[设备会话]
    session --> transport[USB 或 Wi-Fi 长连接]
    transport <--> hardware[主臂控制器]
    transport --> decode[协议解析与校验]
    decode --> latest[每臂最新有效时限内的反馈]
    decode --> history[按序号保存的采样窗口]
    latest --> collector
    history --> collector
```

| 层 | 职责 | 仓库中可复用的实现 |
|---|---|---|
| 硬件通信 | 枚举 USB、打开一次串口、维护心跳和接收循环。Wi-Fi 维护设备连接，提供实时反馈及历史读取。关闭时释放资源。 | [设备连接](../python/omnilink/device.py)、[Wi-Fi 协议](../python/omnilink/wifi_protocol.py) |
| 消息与类型 | 校验帧长度、CRC 和侧别，解析角度、零位、磁场、身份及能力。进入公共接口时统一换算成 J1–J7、度、有效位。 | [角度与零位协议](../python/omnilink/protocol.py)、[设备事件](../python/omnilink/journal.py) |
| 设备会话 | 每台设备维护一个接收循环、两个独立的臂缓存和历史游标。串行执行设备写操作，把应答关联到对应请求。 | [设备接收逻辑](../python/omnilink/device.py)、[有序采样](../python/omnilink/samples.py) |
| 用户接口 | `Device` 管理发现、打开、读数、命令和关闭。轻量读取、带元数据读取、按序采集共用一次连接。 | [现有 Client](../python/omnilink/client.py) 中的采样、零位、更新流程 |
| 上位机与扩展 | 工作台提供可视化、配网、日志浏览和更新界面。URDF 和正运动学按需加载。脚本读取第一个角度只需设备核心。 | [工作台](../python/omnilink/service/__init__.py)、[运动学](../python/omnilink/kinematics.py) |

### 连接的持有与释放

- **首次打开设备。** 脚本调用 `Device.open()` 或网页连接设备时，SDK 自动发现或启动随包交付的采集进程。只有采集进程打开硬件连接，维护心跳、缓存与采样代次。脚本独立使用时无需启动网页服务。
- **多个使用者。** 脚本和打开设备的网页各自订阅。工作台服务代网页管理订阅，最后一个使用设备的页面关闭时释放对应订阅。后加入者匹配同一设备会话，分别持有历史读取游标。
- **关闭或异常退出。** 客户端正常关闭或本机通信断开时，采集进程回收它的订阅。仍有订阅者时继续原会话采集。设备的最后一个订阅者退出后释放硬件连接。全部设备会话结束后，采集进程自动退出。
- **并发打开与重连。** 采集进程启动和空闲退出须与新订阅协调，保证同一物理设备只有一条采集连接。物理掉线或采集进程异常退出时通知客户端，重新连接后开启新的采样代次。零位写入和升级命令不会因重连自动重放。
- **实现基础。** 复用现有本机发现、二进制反馈和硬件接收逻辑。采集进程独立于脚本和工作台服务的生命周期。

## 连接设备

| 用户场景 | 拟定用法 |
|---|---|
| 一台主臂，通过 USB 接入或已在工作台连接 | `Device.open()` |
| 电脑上接了多台主臂 | `Device.discover()` 返回候选设备及可用的 SN、串口、连接方式；用 `Device.open(port="COM13")` 或 `Device.open(serial_number=sn)` 选择 |
| 设备已连上 Wi-Fi，已知设备屏幕显示的地址 | `Device.open(address="192.168.77.206")` |
| 应用退出或主动释放设备 | `with` 自动关闭，也可显式调用 `arm.close()` |

无参数打开时先发现已连接的物理设备会话，再枚举可用 USB 主臂。同一 SN 去重。发现多台可选设备时返回候选列表并提示选择。无线地址用于指定控制器；用户首次 USB 读取无需配置网络。

## 读当前姿态，还是录制轨迹

| 调用 | 何时使用 | 数据约定 |
|---|---|---|
| `read_joints(side, timeout=5)` | 程序只关心“此刻各轴多少度” | 返回最新七轴角度，允许连续两次读到同一帧。已建立连接但没有新鲜反馈时等待，超时抛出 `TimeoutError`。建议沿用现有 200 ms 新鲜度阈值。 |
| `read_state(side, timeout=5)` | 需要判断数据年龄、轴有效性或做实时显示 | 返回同一帧的角度、有效掩码、帧序号、设备采样时间和主机接收时间。主机单调时间用于计算数据年龄。 |
| `read_samples(side, generation=None, after=None, limit=64)` | 记录、回放、按设备采样顺序分析 | 沿用现有分页与游标语义，每页 1–128 个样本。保存 `generation` 和 `next_after` 供下次续读，`missing` 统计已无法补回的样本。每条臂、每个读者有独立游标。 |

**连续查看左右臂。** 在循环外打开设备，显示频率由程序决定。以下两次调用分别读取各臂最近反馈；需要比较双臂同一时刻的姿态时，按设备采样时间对齐。

```python
from time import sleep
from omnilink import Device

with Device.open() as arm:
    for _ in range(100):
        print(arm.read_joints("left"), arm.read_joints("right"))
        sleep(0.05)
```

**录制有序轨迹。** 以下示例沿用现有样本字典格式。首批从当前保留的最早样本开始；时间列来自设备。CSV 里的空单元格表示对应轴无效。代码录制右臂，按 Ctrl+C 后文件自动关闭。

```python
import csv
from time import sleep
from omnilink import Device

generation = after = None
with Device.open() as arm, open("right_arm.csv", "x", newline="") as file:
    writer = csv.writer(file)
    writer.writerow(["sequence", "device_us", "missing_before", *[f"J{i}_deg" for i in range(1, 8)]])
    try:
        while True:
            page = arm.read_samples("right", generation=generation, after=after, limit=128)
            for i, sample in enumerate(page["samples"]):
                degrees = [a / 100 if sample["valid_mask"] & (1 << j) else None
                           for j, a in enumerate(sample["angle_cdeg"])]
                writer.writerow([sample["sequence"], sample["snapshot_time_us"],
                                 page["missing"] if i == 0 else "", *degrees])
            generation, after = page["generation"], page["next_after"]
            if len(page["samples"]) < 128:
                sleep(0.02)
    except KeyboardInterrupt:
        pass
```

`missing` 是整页统计，定位具体缺口时检查相邻样本序号。设备重新启动或切换后，旧游标失效。记录程序应结束当前轨迹段，新建文件并从空游标开始。

## 设备操作

| 用户任务 | 接口设计及行为 |
|---|---|
| 查设备身份和支持的能力 | `device_info()` 返回 SN、板型、固件版本与上报能力。遇到老固件时明确返回不可用的功能。 |
| 查询及校准零位 | 沿用 `query_zero(side)`、`zero(side, mask)`、`restore_zero(side, mask)`、`undo_zero(side, undo)`。bit 0 对应 J1。写操作等待设备确认；超时后由应用查询实际状态。 |
| 配置网络 | 沿用 `wifi_status()`、`scan_wifi()`、`configure_wifi(...)`、`connect_saved_wifi(...)`、`set_wifi_feedback_rate(...)`。按当前连接和固件能力提供操作。 |
| 读日志 | `errors(limit=...)` 保留现有事件码、时间、来源和关节范围。工作台管理日志的持久化与导出。SDK 独立工作时，设备可读事件与主机持久历史的可用范围应在结果中明示。 |
| 计算位姿和加载 URDF | `cartesian_pose(side)` 读取实时末端位姿，`forward_kinematics(side, angles_deg, urdf=...)` 可离线计算。模型与通信核心独立分发。 |
| 更新 | 正式发布接口面向主控固件、URDF 和 SDK。沿用先检查、再提交安装、再查进度的流程，查询版本不会触发写入。 |

### 用户遇到异常时

找不到主臂时给出连接提示，多台设备时给出可选标识。单轴无效只将该轴标为 `None`。首次等不到反馈时抛出 `TimeoutError`。物理掉线、会话终止时抛出连接异常并使旧缓存失效。应用重新打开同一 SN 后可以继续显示，轨迹记录需分段。简单的读数脚本可这样处理：

```python
from omnilink import Device

try:
    with Device.open() as arm:
        print(arm.read_joints("left", timeout=2))
except TimeoutError:
    print("已打开设备，但没有收到新鲜的左臂反馈。")
except ConnectionError as error:
    print(f"请检查设备连接：{error}")
```

## 交付与兼容

1. **用户下载一个 SDK。** ZIP 按支持的平台提供，包含核心模块、平台所需运行组件、许可证、快速入门和示例。日常读关节角使用系统现有 Python，无需联网安装依赖。要嵌入项目的用户可整体复制核心目录；需要 Python 包管理的团队可使用由同一份源码构建的 wheel。
2. **网页独立启动。** 网页依赖、模型网格和升级工具按需分发。基础 SDK 的离线包应能在干净 Python 环境直接读取硬件。Windows、Linux、macOS 的支持状态分别用实机验证后公布。
3. **Python、C、C++ 对齐数据。** 三种语言共用轴序、单位、无效轴规则、超时及游标语义。现有 C ABI 与 C++ 接口继续兼容；新增能力需要各绑定独立测试后写入支持表。
4. **迁移现有项目。** 保留 `Client`、`Client.local()` 及已有样本格式。新增 `Device` 时先复用现有传输、帧解析和采样逻辑。Windows 单文件示例作为集成参考；发布包从正式 SDK 的同一份实现生成。

## 第一版怎样验收

| 场景 | 通过条件 |
|---|---|
| 新用户插 USB | 解压发布包后直接运行示例，能取得真实关节角。无本机地址输入，无安装依赖步骤。 |
| 左右臂连续读取 | 一个会话反复读取两侧，串口只打开一次；退出后其他程序能立即打开。 |
| Wi-Fi | 指定设备地址后可运行同一份读角度和轨迹代码，单位与关节顺序一致。 |
| 网页和脚本共用设备 | 分别以脚本先开、网页先开和两者同时打开进行验证。关闭或终止任一使用者，另一方的采样代次保持一致，采样序号继续推进，硬件连接只打开一次。 |
| 最后一个使用者退出 | 关闭最后一个页面或脚本后，设备连接释放。全部会话结束后采集进程退出。再次打开可创建新会话。 |
| 轨迹质量 | 消费者读取偏慢时能看到缺口计数，设备重启后旧游标失效，两个读者互不推进对方的游标。 |
| 老设备和老程序 | 缺少历史读取等能力时给出可识别的结果。已有 `Client` 示例和原有 C ABI 调用通过回归测试。 |

Windows USB 已验证两种启动顺序、任一订阅者退出后的连续采样及采集进程空闲退出。当前采集进程一次服务一台双臂控制器。其余项目按以上验收条件实现与测试后，再对用户承诺支持。
