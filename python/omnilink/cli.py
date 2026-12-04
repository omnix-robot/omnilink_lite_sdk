# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: BSD-3-Clause

"""omnilink-monitor: 打印实时关节角, 或设零/恢复零位。"""
from __future__ import annotations

import argparse
import time

from . import protocol as p
from .client import Client, DEFAULT_URL


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", default=DEFAULT_URL, help="OmniLink 本地服务的 HTTP 地址")
    ap.add_argument("--list", action="store_true", help="列出找到的设备后退出")
    ap.add_argument("--zero", choices=("left", "right", "both"), help="把当前姿态设为零位 (存设备)")
    ap.add_argument("--restore", choices=("left", "right", "both"), help="清除零位")
    args = ap.parse_args(argv)
    with Client(args.url) as dev:
        if args.list:
            print("\n".join(dev.ports()) or "未找到设备")
            return 0
        action = args.zero or args.restore
        if action:
            sides = p.SIDES if action == "both" else (action,)
            dev.wait_for_data(sides)
            for side in sides:
                st = dev.zero(side) if args.zero else dev.restore_zero(side)
                print(f"{side}: 已设置零位（轴掩码 0x{st.active_mask:02X}）")
            return 0
        try:
            while True:
                line = []
                for side in ("left", "right"):
                    r = dev.get(side)
                    if r is None:
                        line.append(f"{side}: --")
                        continue
                    vals = " ".join("  --.--" if a is None else f"{a:+7.2f}" for a in r.frame.angles_deg())
                    line.append(f"{side[0].upper()}[{vals}]")
                print("  ".join(line), end="\r", flush=True)
                time.sleep(0.05)
        except KeyboardInterrupt:
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
