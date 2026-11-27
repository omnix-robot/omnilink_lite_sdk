# OMNILINK LITE six-axis follower example

**English** · [简体中文](README.zh-CN.md)

This example maps one side of the leader to a six-axis arm and a gripper. Install a compatible LeRobot plugin and check its action keys, joint ranges and gripper behavior. Replace `YOUR_ROBOT_TYPE` and `YOUR_ROBOT_PORT` with the type and port your plugin uses.

```sh
lerobot-teleoperate --teleop.type=omnilink --teleop.arms=right \
    --teleop.mapping=examples/lerobot/followers/six_axis/joint.json \
    --robot.type=YOUR_ROBOT_TYPE --robot.port=YOUR_ROBOT_PORT --robot.max_relative_target=5
```

## Action keys and normalization

| Action key | Normalized | Range (deg) |
|---|---|---|
| `joint1.pos` | −100…100 | −150 … 150 |
| `joint2.pos` | −100…100 | 0 … 180 |
| `joint3.pos` | −100…100 | −170 … 0 |
| `joint4.pos` | −100…100 | −100 … 100 |
| `joint5.pos` | −100…100 | −65 … 65 |
| `joint6.pos` | −100…100 | −120 … 120 |
| `gripper.pos` | 0…100 | 0 … 68 |

The example sends all seven keys on each tick and holds `gripper.pos` at 0. Check what that value does on your gripper before connecting. The mapping clamps out-of-range inputs to the endpoints in the table. Set the ranges from your calibration and check the URDF joint limits separately.

## Joint mapping

`joint.json` maps follower joints J1 through J6 to leader joints J2, J1, J4, J5, J7 and J6, respectively. The initial `sign` of +1 and `offset` of 0 require calibration.

Start with a small `--robot.max_relative_target`. Move each leader joint slightly and check the direction of the corresponding follower joint. Reverse `sign` where necessary. Choose a pose both arms can reach and enter the angle difference for each joint as its `offset`.

## Inverse kinematics

**Use `ik.json` for offline evaluation only.** The table shows results from `poinsot-check` on the example model on 2026-11-26. The check used assumed values for the follower’s end-effector roll, pitch and yaw (RPY). Hardware calibration is still pending.

| Follower mount `mount_rpy_deg` | End-effector position error P50 / max | Max joint change per tick |
|---|---|---|
| `[0, 0, 0]` (upright) | 675 / 907 mm | 129° |
| `[0, -90, 0]` (side-mounted) | 0.5 / 45 mm | 97° |

With the upright mount and the leader arm hanging down, the target falls below the follower shoulder, inside the table. Side mounting reduces the position error, but the wrist still jumps. Calibrate the end-effector RPY with `poinsot-calib-hand` and check the trajectory again.

`teleop_right.json` and `teleop_left.json` configure the right and left sides. Save the leader model as `urdf/omnix_assembly_description.urdf` and the follower model as `urdf/follower_description.urdf`. Check the base and tip link names in both files.
