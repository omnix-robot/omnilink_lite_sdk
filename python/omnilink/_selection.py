"""Shared device selection for local clients and the collector."""
import ipaddress


def usb_devices():
    from serial.tools import list_ports
    from .device import USB_IDS
    return [{"port": p.device, "serial_number": p.serial_number, "mode": "usb"}
            for p in list_ports.comports() if (p.vid, p.pid) in USB_IDS]


def with_active(devices, port, serial_number, mode):
    if not port:
        return devices
    active = {"port": port, "serial_number": serial_number, "mode": mode}
    return [active] + [d for d in devices if d["port"] != port and not (
        serial_number and d["serial_number"] and d["serial_number"].casefold() == serial_number.casefold())]


def select(port, address, serial_number, discover):
    arguments = [x for x in (port, address, serial_number) if x is not None]
    if len(arguments) > 1:
        raise ValueError("请选择一种连接方式。")
    if any(not isinstance(x, str) or not x.strip() or "\0" in x or len(x.encode()) > 256 for x in arguments):
        raise ValueError("Invalid device selector")
    if serial_number is not None:
        matches = [d for d in discover() if d["serial_number"] and
                   d["serial_number"].casefold() == serial_number.casefold()]
        if len(matches) != 1:
            raise ConnectionError("未能唯一匹配设备 SN。")
        if matches[0]["mode"] == "wifi":
            address = matches[0]["port"]
        else:
            port = matches[0]["port"]
    if address is not None:
        ip = ipaddress.IPv4Address(address)
        if ip.is_multicast or ip.is_unspecified or int(ip) == 0xffffffff:
            raise ValueError("请输入设备的 Wi-Fi IPv4 地址。")
        address = str(ip)
    return port, address
