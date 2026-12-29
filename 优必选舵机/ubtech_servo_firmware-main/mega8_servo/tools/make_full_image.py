#!/usr/bin/env python3
"""把 app.hex + boot.hex 合成 8KB 全景镜像（给 USBasp / TL866 / avrdude 等用）。

输出:
  app/mega8_full.hex   8KB Intel HEX（未用区域 0xFF）
  app/mega8_full.bin   8KB 原始二进制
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


def write_hex(path: Path, mem: bytearray) -> None:
    lines = []
    for addr in range(0, FLASH_SIZE, 16):
        chunk = mem[addr:addr + 16]
        b = bytes([len(chunk), addr >> 8, addr & 0xFF, 0]) + bytes(chunk)
        chk = (-sum(b)) & 0xFF
        lines.append(":" + b.hex().upper() + f"{chk:02X}")
    lines.append(":00000001FF")
    path.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", default="app/mega8_scs.hex")
    ap.add_argument("--boot", default="boot/mega8_boot.hex")
    ap.add_argument("--out-hex", default="app/mega8_full.hex")
    ap.add_argument("--out-bin", default="app/mega8_full.bin")
    args = ap.parse_args()

    img = read_hex(Path(args.boot))
    app = read_hex(Path(args.app))
    last = max((i for i, x in enumerate(app) if x != 0xFF), default=0)
    if last >= BOOT_BASE:
        raise SystemExit(f"app 太大：0x{last:X} 越过 bootloader 0x{BOOT_BASE:X}")
    for a in range(last + 1):
        img[a] = app[a]

    write_hex(Path(args.out_hex), img)
    Path(args.out_bin).write_bytes(bytes(img))
    print(f"app 0x0000..0x{last:04X}, boot 0x{BOOT_BASE:04X}..0x1FFF")
    print(f"{args.out_hex} / {args.out_bin} (8192 bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
