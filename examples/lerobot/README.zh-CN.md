# LeRobot 遥操作用例

[English](README.md) · **简体中文**

用 OMNILINK LITE 作为 LeRobot 的主臂，插件名为 `omnilink`。插件通过 Python SDK 读取编码器。在逆解模式下，Poinsot 将主臂关节角转换为从臂关节目标。

## 安装

使用 Python 3.12 或更高版本，在 SDK 仓库根目录运行。

```bash
python -m pip install ./python ./examples/lerobot
```

需要 Poinsot 逆解时，安装 `ik` 扩展。该扩展会从 GitHub 安装 Poinsot。 [Poinsot](https://github.com/omnix-robot/poinsot)

```bash
python -m pip install ./python "./examples/lerobot[ik]"
```

## 遥操作

安装从臂对应的 LeRobot 机器人插件。将 `YOUR_ROBOT_TYPE` 和 `YOUR_ROBOT_PORT` 换成该插件支持的类型和端口。

```bash
lerobot-teleoperate --teleop.type=omnilink --teleop.id=lite --teleop.service_url=http://127.0.0.1:8790 --robot.type=YOUR_ROBOT_TYPE --robot.port=YOUR_ROBOT_PORT
```

启动 LeRobot 前，先用主臂串口启动 OmniLink 服务。服务默认地址是 `http://127.0.0.1:8790`。默认输出双臂数据，`--teleop.arms=left` 或 `--teleop.arms=right` 可选择单臂。

| 输出方式 | 如何使用 |
| --- | --- |
| 原始关节角 | 省略 `--teleop.mapping`，双臂输出 `left_joint_1.pos` 到 `right_joint_7.pos`。默认单位为度，可用 `--teleop.unit=rad` 切换 |
| 关节映射 | 将从臂动作键和主臂轴的对应关系写入映射文件，再传给 `--teleop.mapping`。[6 轴映射示例](examples/joint_mapping_6dof.json) |
| Poinsot 逆解 | 为每侧准备主从 URDF 和 Poinsot 配对配置，在模板的 `poinsot` 字段填对应文件，再把映射文件传给 `--teleop.mapping`。[双臂逆解模板](examples/ik_7dof.json) · [Poinsot 配对和标定](https://github.com/omnix-robot/poinsot#快速上手) |

配置里的动作键需与从臂的 `action_features` 一致。`poinsot` 路径相对于映射文件。

六轴从臂的动作键、关节映射和标定步骤见[六轴从臂示例](followers/six_axis/README.zh-CN.md)。

### 缩放后的输出

为 `joint` 或 `ik` 映射加上 `--teleop.device_scale=true`，用支持倍率的固件、SDK 和采集服务。默认关闭，`raw` 模式仅输出实测角度。网页或胸屏切换倍率时，SDK 只缩放后续关节增量。Poinsot 沿用原来的方向、偏置和弧度换算，输入相同时插件复用上次目标。正常切档无需重新接合。

首次接合前先确认主从姿态、轴序和限位。遇到无效反馈或重新设零时暂停跟随，恢复后核对姿态、释放离合，再调用 `teleop.align_to_real()` 立即对齐所选主臂并返回角度。原有 `reengage()` 会在下次读取时建立起点。设备重启后重新连接。详见[缩放后的输出](../../docs/sdk-usage.zh-CN.md#缩放后的输出)。

启用 `device_scale` 后也可以平滑对齐。按键按住期间每个控制周期调用 `teleop.get_action(align_held=True)`，松开后继续调用 `teleop.get_action()`。校正作用于逆解前的主臂关节输入，原有逆解分支持续工作。从臂仍需独立限位和限速。

### 录制和标定

- 使用 `lerobot-record` 录制时，沿用相同的 `--teleop.*` 和 `--robot.*` 参数，并按 LeRobot 要求提供数据集参数。
- 需要重新设置主臂零位时，在 URDF 零位姿态执行 `lerobot-calibrate --teleop.type=omnilink --teleop.id=lite`，按提示确认。零位保存在设备中。
