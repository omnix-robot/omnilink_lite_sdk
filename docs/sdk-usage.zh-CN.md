# OmniLink Lite SDK 使用手册

OmniLink Lite 开放 USB 串口协议。你可以直接用自己的语言读取设备，也可以使用官方 SDK 这一参考实现。需要自行解析时，从波特率、分帧规则和校验样例开始。[公开协议](protocol.zh-CN.md) · [独立读取示例](../examples/portable_usb/omnilink_usb.py)

## 用 Python 读第一组角度

在 Windows x64 上使用本次开发版离线包时，准备 64 位 Python 3.12，解压整个 ZIP，把主臂插入 USB，在解压目录执行 `python read_joints.py`。已有环境也可以安装包含 `Device` 接口的 wheel。运行下面的示例即可读取右臂 J1–J7 的角度，单位为度。无效轴返回 `None`。

```python
from omnilink import Device

with Device.open() as arm:
    print(arm.read_joints("right"))
```

一般只需打开一次设备。在 `with` 内可以多次读取左右臂。最后一个脚本或网页退出后，采集进程在短暂空闲期后释放连接。首次启动采集进程会比后续读取耗时更长。

## 选择设备

| 场景 | 用法 |
|---|---|
| 正在采集或只接了一台 USB 主臂 | `Device.open()` |
| 查看候选设备和串口 | `Device.discover()` |
| 选择 USB 串口 | `Device.open(port="COM13")` |
| 按已发现的设备序列号打开 | `Device.open(serial_number=sn)`，使用发现结果返回的 SN |
| 设备已通过 Wi-Fi 入网 | `Device.open(address="192.168.77.206")`，使用设备实际 IPv4 |

一个采集进程同时采集一台双臂控制器。网页和多个脚本可以同时读这台设备。要切换到另一台控制器，先结束前一台的采集。网页启动命令为 `python -m omnilink.service.cli --port 8792`，在浏览器打开同一台电脑上的工作台即可。[本机工作台](http://127.0.0.1:8792/)

## 读当前姿态

```python
from omnilink import Device

with Device.open() as arm:
    frame = arm.read_state("left")
    print(frame.angles_deg, frame.sequence, frame.valid_mask)
```

`read_joints()` 和 `read_state()` 取最新快照。即使上一次反馈仍然有效，两次调用也可能返回同一序号。`read_state` 的 `device_time_us` 对应设备采样时间，`received_at_ns` 来自主机单调时钟。没有新鲜反馈时最多等待 `timeout` 秒，默认 5 秒。超过时限会抛出 `TimeoutError`；设备连接代次改变会抛出 `ConnectionError`，此时重新打开设备，并开始新的记录段。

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

在同一设备句柄上，`arm.device_info()` 读取身份和固件信息，`arm.errors(limit=20)` 查看最近日志。`arm.query_zero("left")` 读取零位状态，`arm.cartesian_pose("right")` 根据实时七轴角计算末端位姿。SDK 与网页均通过采集进程访问设备。更多校准、配网和模型用法见仓库 README。

## 反馈如何传到应用

- **主臂到电脑。** 有线使用 USB 串口，无线姿态流使用 UDP。采集进程集中解析和校验帧，维护每臂的最新反馈与样本窗口。
- **Python、C 到采集进程。** 实时读取复用一条本机 TCP 二进制连接。`read_joints` 调用一次就取一次最新快照。Python 的历史分页、设备操作等复用现有本地请求接口。
- **网页到工作台。** WebSocket 持续推送最新姿态，网页按显示节奏绘制。完整录制走独立游标。多个读者不会互相消耗样本。
- **耗时指标。** SDK 调用耗时从发起读数到函数返回；反馈年龄从主机收到硬件帧到应用取得它。两项均不等同于传感器运动到屏幕显示的端到端时延。

松灵 PiPER 的连接对象和持续读状态示例、宇树 SDK2 的反馈订阅与命令应答分别提供了参考。[松灵 PiPER](https://github.com/agilexrobotics/piper_sdk/blob/master/README.MD) · [宇树订阅实现](https://github.com/unitreerobotics/unitree_sdk2_python/blob/master/unitree_sdk2py/core/channel.py) · [宇树 RPC](https://github.com/unitreerobotics/unitree_sdk2_python/blob/master/unitree_sdk2py/rpc/client.py)
