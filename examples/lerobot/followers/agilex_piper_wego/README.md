# OMNILINK LITE → AgileX PiPER (WeGo plugin)

**English** · [简体中文](README.zh-CN.md)

Follower plugin: [WeGo-Robotics/lerobot_robot_piper](https://github.com/WeGo-Robotics/lerobot_robot_piper) (checked at `ed387ed`, 2026-09-04),
robot type `piper_follower`, CAN connection. One PiPER is driven by one side of the leader (`--teleop.arms=right` or `left`).

```sh
pip install git+https://github.com/WeGo-Robotics/lerobot_robot_piper.git
lerobot-teleoperate --teleop.type=omnilink --teleop.arms=right \
    --teleop.mapping=examples/lerobot/followers/agilex_piper_wego/joint.json \
    --robot.type=piper_follower --robot.port=can0 --robot.max_relative_target=5
```

## Interface confirmed from the plugin source

| Action key | Normalized | Range (deg) |
|---|---|---|
| `joint1.pos` | −100…100 | −150 … 150 |
| `joint2.pos` | −100…100 | 0 … 180 |
| `joint3.pos` | −100…100 | −170 … 0 |
| `joint4.pos` | −100…100 | −100 … 100 |
| `joint5.pos` | −100…100 | −65 … 65 |
| `joint6.pos` | −100…100 | −120 … 120 |
| `gripper.pos` | 0…100 | 0 … 68 |

The plugin's `send_action` requires all seven keys on every tick, so the mapping file fixes `gripper.pos` at 0 (it will be driven by the handle trigger once the trigger is supported in firmware).
Ranges are the plugin's own calibration values, not the URDF limits (J5 is ±70° and J6 is ±170° in the URDF). Values beyond the range are clamped to the endpoints.

## Two mapping files

**`joint.json` joint mapping — verify on the real robot before use.** Axes are paired by rotation type: PiPER J1 (base yaw) ← leader J2, J2 (shoulder pitch) ← J1,
J3 (elbow) ← J4, J4 (forearm roll) ← J5, J5 (wrist pitch) ← J7, J6 (end roll) ← J6. All `sign` values of +1 and `offset` values of 0
are placeholders: the leader's zero pose has both arms hanging down, while the PiPER's zero pose is folded, so the two do not correspond. To verify, set `--robot.max_relative_target` to a small value,
move the leader one axis at a time and check that the same PiPER axis moves in the same direction; flip `sign` if not. Then record the difference in a pose both arms can reach easily and enter it as `offset`.

**`ik.json` inverse kinematics (Poinsot) — not usable yet.** Offline check on 2026-11-26 (`poinsot-check`, PiPER end-effector RPY assumed, not calibrated on hardware):

| PiPER mount `mount_rpy_deg` | End-effector position error P50 / max | Max joint change per tick |
|---|---|---|
| `[0, 0, 0]` (upright) | 675 / 907 mm | 129° |
| `[0, -90, 0]` (side-mounted) | 0.5 / 45 mm | 97° |

When upright, the hand target of the hanging leader arm falls below the PiPER shoulder (inside the table). Side-mounted, the position is tracked, but the wrist still jumps.
Calibrate the end-effector RPY on hardware first (`poinsot-calib-hand`) and check whether the jumps disappear. Poinsot currently targets 7-axis humanoid arms; 6-axis tabletop arms need separate evaluation.
`teleop_right.json` / `teleop_left.json` reference `urdf/omnix_assembly_description.urdf` (leader) and `urdf/piper_description.urdf`
([agilexrobotics/agx_arm_urdf](https://github.com/agilexrobotics/agx_arm_urdf), MIT). Place both in the `urdf/` folder of this directory.
