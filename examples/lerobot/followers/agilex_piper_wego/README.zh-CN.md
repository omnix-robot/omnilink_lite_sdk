# OMNILINK LITE → 松灵 PiPER(WeGo 插件)

[English](README.md) · **简体中文**

从臂插件:[WeGo-Robotics/lerobot_robot_piper](https://github.com/WeGo-Robotics/lerobot_robot_piper)(核对版本 `ed387ed`,2026-09-04),
机器人类型 `piper_follower`,CAN 连接。一台 PiPER 由主臂的一侧驱动(`--teleop.arms=right` 或 `left`)。

```sh
pip install git+https://github.com/WeGo-Robotics/lerobot_robot_piper.git
lerobot-teleoperate --teleop.type=omnilink --teleop.arms=right \
    --teleop.mapping=examples/lerobot/followers/agilex_piper_wego/joint.json \
    --robot.type=piper_follower --robot.port=can0 --robot.max_relative_target=5
```

## 从该插件源码确认的接口

| 动作键 | 归一化 | 行程(度) |
|---|---|---|
| `joint1.pos` | −100…100 | −150 … 150 |
| `joint2.pos` | −100…100 | 0 … 180 |
| `joint3.pos` | −100…100 | −170 … 0 |
| `joint4.pos` | −100…100 | −100 … 100 |
| `joint5.pos` | −100…100 | −65 … 65 |
| `joint6.pos` | −100…100 | −120 … 120 |
| `gripper.pos` | 0…100 | 0 … 68 |

插件的 `send_action` 每拍要求 7 个键都在,所以映射文件把 `gripper.pos` 固定为 0(手柄扳机接入固件后改为由扳机驱动)。
行程取该插件自己的标定值,不是 URDF 限位(URDF 的 J5 为 ±70°、J6 为 ±170°),超出部分会被夹到端点。

## 两个映射文件

**`joint.json` 关节映射 — 需实机核对后再用。** 对应关系按转轴类型取:PiPER J1(底座偏航)← 主臂 J2,J2(肩俯仰)← J1,
J3(肘)← J4,J4(前臂滚转)← J5,J5(腕俯仰)← J7,J6(末端滚转)← J6。方向 `sign` 全部为 +1、偏置 `offset` 全部为 0
是占位值:主臂零位是双臂下垂,PiPER 零位是收拢姿态,两者不对应。核对方法:`--robot.max_relative_target` 设小值,
逐轴转动主臂,看 PiPER 同一轴是否同向,反了改 `sign`;再在一个两边都容易摆出的姿态下记下差值填 `offset`。

**`ik.json` 逆解(Poinsot)— 尚不可用。** 2026-11-26 离线检查(`poinsot-check`,PiPER 末端 RPY 为假设值,未实机标定):

| PiPER 安装角 `mount_rpy_deg` | 末端位置误差 P50 / 最大 | 单拍最大关节变化 |
|---|---|---|
| `[0, 0, 0]`(正装) | 675 / 907 mm | 129° |
| `[0, -90, 0]`(侧装) | 0.5 / 45 mm | 97° |

正装时主臂下垂的手部目标落在 PiPER 肩部下方(桌面内)。侧装后位置能跟上,但腕部仍有大跳变。
要先在实机上做末端 RPY 标定(`poinsot-calib-hand`),再看跳变是否消失;Poinsot 目前以 7 轴人形臂为主要对象,6 轴桌面臂另需评估。
`teleop_right.json` / `teleop_left.json` 引用 `urdf/omnix_assembly_description.urdf`(主臂)与 `urdf/piper_description.urdf`
([agilexrobotics/agx_arm_urdf](https://github.com/agilexrobotics/agx_arm_urdf),MIT),需自行放到本目录 `urdf/` 下。
