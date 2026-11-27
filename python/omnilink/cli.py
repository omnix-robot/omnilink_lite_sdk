# Copyright 2026 全为具身科技有限公司 (OmniX Robotics)
# SPDX-License-Identifier: Apache-2.0

"""omnilink-monitor: 打印实时关节角, 或设零/恢复零位。"""
from __future__ import annotations

import argparse
import time

from . import protocol as p
from .device import OmniLink, find_ports


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", help="串口 (Windows: COM5, Linux: /dev/ttyACM0); 省略则自动查找")
    ap.add_argument("--list", action="store_true", help="列出找到的设备后退出")
    ap.add_argument("--zero", choices=("left", "right", "both"), help="把当前姿态设为零位 (存设备)")
    ap.add_argument("--restore", choices=("left", "right", "both"), help="清除零位")
    args = ap.parse_args(argv)
    if args.list:
        print("\n".join(find_ports()) or "未找到设备")
        return 0
    with OmniLink.open(args.port) as dev:
        dev.wait_for_data()
        action = args.zero or args.restore
        if action:
            sides = p.SIDES if action == "both" else (action,)
            for side in sides:
                st = dev.zero(side) if args.zero else dev.restore_zero(side)
                print(f"{side}: {st.text}, 零位版本 {st.revision}")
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
