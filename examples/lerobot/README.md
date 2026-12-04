# LeRobot teleoperation example

**English** · [简体中文](README.zh-CN.md)

Use OMNILINK LITE as the leader in LeRobot. The plugin is named `omnilink` and reads the encoders through the Python SDK. In inverse-kinematics mode, Poinsot converts leader joint angles into follower joint targets.

## Installation

Use Python 3.12 or later and run from the SDK repository root.

```bash
python -m pip install ./python ./examples/lerobot
```

For Poinsot inverse kinematics, install the `ik` extra. It installs Poinsot from GitHub. [Poinsot](https://github.com/omnix-robot/poinsot)

```bash
python -m pip install ./python "./examples/lerobot[ik]"
```

## Teleoperation

Install the LeRobot robot plugin for your follower arm. Replace `YOUR_ROBOT_TYPE` and `YOUR_ROBOT_PORT` with the type and port that plugin supports.

```bash
lerobot-teleoperate --teleop.type=omnilink --teleop.id=lite --teleop.service_url=http://127.0.0.1:8790 --robot.type=YOUR_ROBOT_TYPE --robot.port=YOUR_ROBOT_PORT
```

Start the OmniLink service with the leader serial port before launching LeRobot. The default service address is `http://127.0.0.1:8790`. Both arms are output by default. Use `--teleop.arms=left` or `--teleop.arms=right` for one arm.

| Output | How to use it |
| --- | --- |
| Raw joint angles | Omit `--teleop.mapping`. Both arms output `left_joint_1.pos` through `right_joint_7.pos`. Units are degrees by default; switch with `--teleop.unit=rad` |
| Joint mapping | Write the correspondence between follower action keys and leader axes to a mapping file and pass it to `--teleop.mapping`. [6-axis mapping example](examples/joint_mapping_6dof.json) |
| Poinsot inverse kinematics | Prepare the leader and follower URDFs and a Poinsot pairing config for each side, fill them into the `poinsot` field of the template, then pass the mapping file to `--teleop.mapping`. [Dual-arm IK template](examples/ik_7dof.json) · [Poinsot pairing and calibration](https://github.com/omnix-robot/poinsot#quick-start) |

Action keys in the config must match the follower's `action_features`. `poinsot` paths are relative to the mapping file.

The WeGo configuration for the AgileX PiPER comes with a joint mapping and calibration notes. [PiPER setup](followers/agilex_piper_wego/README.md)

### Recording and calibration

- When recording with `lerobot-record`, reuse the same `--teleop.*` and `--robot.*` arguments and provide the dataset arguments LeRobot requires.
- To reset the leader zero position, put the arm in the URDF zero pose, run `lerobot-calibrate --teleop.type=omnilink --teleop.id=lite` and confirm when prompted. The zero position is stored on the device.
