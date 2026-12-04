# OmniLink Lite USB 便携版

在 Windows 10 或 11 上安装 Python 3.10 或更新版本，将主臂通过 USB 接到电脑。在解压后的目录运行：

```powershell
python omnilink_read_joints.py
```

自己写程序时，将 `omnilink_usb.py` 放在脚本旁边。调用 `Device.open()` 一次即可连续读取两侧姿态：

```python
from time import sleep
from omnilink_usb import Device

with Device.open() as arm:
    for _ in range(10):
        print(arm.read_joints("left"), arm.read_joints("right"))
        sleep(0.05)
```

每次返回当前侧最近的七个关节角，顺序为 J1–J7，单位为度，无效轴返回 `None`。连续调用可能读到同一帧。最多等待 5 秒仍未获得新鲜反馈时抛出 `TimeoutError`。退出 `with` 后释放串口。

同一台电脑连接多台主臂时，用 `Device.open(port="COM13")` 指定实际端口。如果工作台正在采集同一串口，请先在工作台断开设备。
