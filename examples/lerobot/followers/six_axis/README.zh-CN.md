# OMNILINK LITE 六轴从臂映射示例

[English](README.md) · **简体中文**

这个示例用一侧主臂控制六轴从臂和夹爪。先安装与从臂兼容的 LeRobot 插件，再核对动作键、关节行程和夹爪控制方式。将命令中的 `YOUR_ROBOT_TYPE` 和 `YOUR_ROBOT_PORT` 换成插件要求的类型和端口。

```sh
lerobot-teleoperate --teleop.type=omnilink --teleop.arms=right \
    --teleop.mapping=examples/lerobot/followers/six_axis/joint.json \
    --robot.type=YOUR_ROBOT_TYPE --robot.port=YOUR_ROBOT_PORT --robot.max_relative_target=5
```

## 动作键和归一化范围

| 动作键 | 归一化 | 行程(度) |
|---|---|---|
| `joint1.pos` | −100…100 | −150 … 150 |
| `joint2.pos` | −100…100 | 0 … 180 |
| `joint3.pos` | −100…100 | −170 … 0 |
| `joint4.pos` | −100…100 | −100 … 100 |
| `joint5.pos` | −100…100 | −65 … 65 |
| `joint6.pos` | −100…100 | −120 … 120 |
| `gripper.pos` | 0…100 | 0 … 68 |

示例每次发送全部七个动作键，`gripper.pos` 固定为 0。接入前请确认该值对实际夹爪的含义。超出表中行程的输入会被限制在端点。请按实机标定结果调整行程，单独核对 URDF 中的关节限位。

## 关节映射

`joint.json` 按转轴类型配对。从臂 J1 到 J6 依次读取主臂的 J2、J1、J4、J5、J7、J6。`sign` 的初值为 +1，`offset` 的初值为 0，使用前需要标定。

先将 `--robot.max_relative_target` 设为较小值。逐轴小幅转动主臂，确认从臂对应关节的方向，反向时调整 `sign`。再选择两臂都能到达的姿态，将角度差填入 `offset`。

## 逆运动学

**`ik.json` 仅用于离线评估，请勿直接用于实机控制。** 下表记录了 2026-11-26 使用 `poinsot-check` 检查示例模型的结果。从臂末端的滚转、俯仰和偏航角（RPY）使用假设值，尚未在实机上标定。

| 从臂安装角 `mount_rpy_deg` | 末端位置误差 P50 / 最大值 | 单拍最大关节变化 |
|---|---|---|
| `[0, 0, 0]`（正装） | 675 / 907 mm | 129° |
| `[0, -90, 0]`（侧装） | 0.5 / 45 mm | 97° |

正装时，主臂下垂对应的目标点落在从臂肩部下方，进入桌面。侧装时位置误差减小，但腕部仍会跳变。请先用 `poinsot-calib-hand` 标定末端 RPY，再重新评估轨迹。

`teleop_right.json` 和 `teleop_left.json` 分别指定右侧和左侧的配对参数。请将主臂模型保存为 `urdf/omnix_assembly_description.urdf`，将从臂模型保存为 `urdf/follower_description.urdf`，并核对各自的基座和末端连杆名称。
