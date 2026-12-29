#!/usr/bin/env python3
"""把 app.hex + boot.hex 合成 STM32 ISP 用的 8KB 镜像头。

用法:
  python tools/make_mega8_fw_header.py
    --app mega8_scs/mega8_scs.hex --boot mega8_boot/mega8_boot.hex
    --out stm32_avrisp_auto/mega8_fw.h
"""
from __future__ import annotations

import argparse
from pathlib import Path

FLASH_SIZE = 8192
BOOT_BASE = 0x1C00


def read_hex(path: Path) -> bytearray:
    mem = bytearray([0xFF]) * FLASH_SIZE
    base = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith(":"):
            continue
        b = bytes.fromhex(line[1:])
        n, addr, typ = b[0], (b[1] << 8) | b[2], b[3]
        data = b[4:4 + n]
        if typ == 0:
            for i, x in enumerate(data):
                a = base + addr + i
                if 0 <= a < FLASH_SIZE:
                    mem[a] = x
        elif typ == 1:
            break
        elif typ == 2:
            base = ((data[0] << 8) | data[1]) << 4
        elif typ == 4:
            base = ((data[0] << 8) | data[1]) << 16
    return mem


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="app/mega8_scs.hex")
    ap.add_argument("--boot", default="boot/mega8_boot.hex")
    ap.add_argument("--out", default="stm32_avrisp_auto/mega8_fw.h")
    args = ap.parse_args()

    img = read_hex(Path(args.boot))
    app = read_hex(Path(args.app))
    last = max((i for i, x in enumerate(app) if x != 0xFF), default=0)
    if last >= BOOT_BASE:
        raise SystemExit(f"app too big: 0x{last:X} crosses bootloader 0x{BOOT_BASE:X}")
    for a in range(0, last + 1):
        img[a] = app[a]

    lines = ["#pragma once", "#include <stdint.h>",
             "static const uint8_t MEGA8_FW[8192] = {"]
    for i in range(0, FLASH_SIZE, 16):
        chunk = ",".join(f"0x{v:02X}" for v in img[i:i + 16])
        lines.append(f"  {chunk},")
    lines.append("};")
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"app 0x0000..0x{last:04X} ({last + 1} bytes), boot 0x{BOOT_BASE:04X}..0x1FFF")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

