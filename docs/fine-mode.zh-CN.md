# SDK 精细模式与离合

下文使用 Python 示例。C 与 C++17 Device 的调用见[三种语言接口对照](api-parity.zh-CN.md)。

在未接合时调用一次 `device.enable_fine_mode(reach_ratio=k)`。参数 k 为从臂有效臂长除以主臂有效臂长，默认 1。左右各有独立状态，使用同一按键。按住时默认使用设备上的精细速率，可在胸屏、Studio 或 SDK 中用 `device.set_fine_rate(30)` 调到 30%。显式传入 `target` 时，仅当前读取者使用该固定倍率。未启用按键接口时，缩放角持续按设备速率累加。原始角度、标定和记录不受影响。

```python
from omnilink import Device

with Device.open() as device:
    device.enable_fine_mode(reach_ratio=1.296997108)
    q = device.read_scaled_arms()  # 首次在离合松开时建立参考，单位为度
    device.set_fine_pressed(True)  # 精细键按下
    q = device.read_scaled_arms()  # 实际使用时每个控制周期读取
    device.set_fine_pressed(False)
    device.set_clutch_pressed(True)  # 按住离合，继续逐拍读取
    q = device.read_scaled_arms()
    device.set_clutch_pressed(False)
    q = device.read_scaled_arms()  # 松开首帧只更新参考
```

持续读取是必要的。采样中断超过 200 毫秒、重启或零点变化时先停止跟随，确认实测姿态后用 `align_arms_to_real()` 重新接合。按时间平滑对齐与精细模式不能同时使用。手柄键位可用时，固件 ANGLE 标志与本地按键取逻辑或。

直接使用原始采集帧的程序可为每臂创建一个 `FineMode("left", reach_ratio=k)`。每拍调用 `update(qm, pressed=fine, stamp=monotonic_seconds, clutch=held, clutch_release=release)`，输入输出均为 J1 到 J7 的连续角，单位为弧度。度数接口为 `update_degrees`。重新接合前调用 `reset()`。不依赖 Poinsot。

离合优先于精细。按住时虚拟主臂不动，全部松开后用首个新样本建立参考。以后按「按下前的参考角 + 当前实测角 − 松开时的实测角」计算输入。离合偏移保留到重新对齐，精细补差和末端偏差计算均使用修正后的参考角。若采样之间漏掉了按下事件，`clutch_release` 的变化也会触发重建参考。双臂同步时两侧传入相同的组合按键状态和释放标记。

稳态增量系数取 `min(1, target / k)`，其中 `target` 为设备速率对应的小数倍率或显式指定的值。独立创建的 `FineMode` 无设备连接，默认使用 1/3。切入 0.1 秒、切出 0.2 秒。松键后只借助该轴运动，以 0.5 系数逐轴补差，补至零为止。原始输入超出 Lite 行程时只钳制工作参考，不改原始记录。用各关节至食指触点的最大转动半径乘角差绝对值并求和，保守限制虚拟与实测参考的差距。上限 50 毫米，超过 42.5 毫米时对继续扩大差距的运动逐渐恢复单位增量。这个界限不是夹爪跟踪误差，也不保证固定的笛卡尔比例。

Studio 中按住空格或「精细模式」进入本地预览，松开后随移动恢复。选「真实姿态」查看实测角。Studio 按 k=1 预览，按住 Shift 或「按住离合」仅保持本页虚拟双臂。Studio 和 SDK 采集进程不能同时独占同一 USB 串口。
