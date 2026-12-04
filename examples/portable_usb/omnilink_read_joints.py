from omnilink_usb import Device

with Device.open() as arm:
    print(arm.read_joints("right"))  # J1–J7，单位为度
