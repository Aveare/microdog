#!/usr/bin/env python3
"""Upgrade the cheap xaobao Mega8 SCS firmware over the signal line.

The Mega8 must already contain the bootloader at 0x1C00 (see mega8_boot/).
Protocol (SCS frames, same checksum as the runtime):
  enter app -> bootloader:  FF FF ID 03 84 55 CHK
  0x84 hello                -> ACK
  0x85 55 AA                -> erase app pages (only with --erase)
  0x86 addr_hi addr_lo + 64 bytes  -> write one page
  0x87 addr_hi addr_lo + 64 bytes  -> verify one page
  0x88 55                   -> jump to app 0x0000
  0x89                      -> info "M8"

用法:
  python tools/mega8_signal_upgrade.py --port COM3 --hex mega8_scs/mega8_scs.hex

永远不要写 0x1C00 以上：那 1KB 是 bootloader。新固件 2.8KB 只占 45 页，
所以默认按 hex 的实际长度写，不碰 0x1C00。
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import serial

APP_END = 0x1C00
SAFE_WRITE_END = 0x1B00      # 最后一页起点必须 <= 0x1BC0，留足余量


def checksum(body: list[int]) -> int:
    return (~sum(body)) & 0xFF


def frame(sid: int, instr: int, params: list[int]) -> bytes:
    body = [sid, len(params) + 2, instr] + params
    return bytes([0xFF, 0xFF] + body + [checksum(body)])


def xfer(ser: serial.Serial, fr: bytes, wait: float = 0.08, n: int = 64) -> bytes:
    ser.reset_input_buffer()
    ser.write(fr)
    ser.flush()
    time.sleep(wait)
    return ser.read(n)


def read_hex(path: Path, size: int) -> bytearray:
    mem = bytearray([0xFF]) * size
    base = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line.startswith(":"):
            continue
        b = bytes.fromhex(line[1:])
        n, addr, typ = b[0], (b[1] << 8) | b[2], b[3]
        data = b[4:5 + n - 1]
        if typ == 0:
            for i, x in enumerate(data):
                a = base + addr + i
                if 0 <= a < size:
                    mem[a] = x
        elif typ == 1:
            break
        elif typ == 2:
            base = ((data[0] << 8) | data[1]) << 4
        elif typ == 4:
            base = ((data[0] << 8) | data[1]) << 16
    return mem


def ack_ok(ack: bytes, sid: int) -> bool:
    return ack[:6] == bytes([0xFF, 0xFF, sid, 2, 0]) + bytes([checksum([sid, 2, 0])])


def enter_bootloader(ser: serial.Serial, sid: int, tries: int = 4) -> bool:
    for k in range(tries):
        xfer(ser, frame(sid, 0x84, [0x55]), 0.12)
        for _ in range(3):
            info = xfer(ser, frame(sid, 0x89, []), 0.05)
            if b"M8" in info:
                return True
        info = xfer(ser, frame(sid, 0x89, []), 0.15)
        if b"M8" in info:
            return True
        print(f"  进 bootloader 第 {k + 1} 次没应答，重试")
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--id", type=int, default=1)
    ap.add_argument("--hex", default="mega8_scs/mega8_scs.hex")
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--erase", action="store_true",
                    help="also send the global erase command (dangerous on old bootloaders)")
    args = ap.parse_args()

    mem = read_hex(Path(args.hex), APP_END)
    last = max((i for i, x in enumerate(mem) if x != 0xFF), default=0)
    write_end = ((last + 64) // 64) * 64
    if write_end > SAFE_WRITE_END:
        print(f"!! app 太大：{write_end} > {SAFE_WRITE_END}，会压到 bootloader")
        return 4

    ser = serial.Serial(args.port, args.baud, bytesize=8, parity="N",
                        stopbits=1, timeout=0.25)
    try:
        print("app ping:", xfer(ser, frame(args.id, 1, []), 0.12).hex(" "))
        print("进 bootloader ...")
        if not enter_bootloader(ser, args.id):
            print("!! bootloader 没有应答 M8 —— 片上 bootloader 不在了")
            return 2
        print("bootloader OK")

        if args.erase:
            print("erase:", xfer(ser, frame(args.id, 0x85, [0x55, 0xAA]),
                                 wait=1.6).hex(" "))

        ok_w = ok_v = 0
        t0 = time.time()
        for addr in range(0, write_end, 64):
            data = list(mem[addr:addr + 64])
            ack = xfer(ser, frame(args.id, 0x86, [addr >> 8, addr & 0xFF] + data))
            if ack_ok(ack, args.id):
                ok_w += 1
            else:
                print(f"  写 0x{addr:04X} 失败: {ack.hex(' ')}")
                ack = xfer(ser, frame(args.id, 0x86, [addr >> 8, addr & 0xFF] + data), 0.15)
                if ack_ok(ack, args.id):
                    ok_w += 1
            if not args.no_verify:
                ack = xfer(ser, frame(args.id, 0x87, [addr >> 8, addr & 0xFF] + data))
                if ack_ok(ack, args.id):
                    ok_v += 1
        pages = write_end // 64
        print(f"pages {pages}: write_ok {ok_w}, verify_ok {ok_v}, {time.time() - t0:.1f}s")
        if ok_w != pages or (not args.no_verify and ok_v != pages):
            print("!! 升级没完成，bootloader 还在（可以重跑）")
            return 3

        xfer(ser, frame(args.id, 0x88, [0x55]), 0.6)
        time.sleep(0.5)
        ping = xfer(ser, frame(args.id, 1, []), 0.15)
        print("jump 之后 ping:", ping.hex(" "))
        ver = xfer(ser, frame(args.id, 2, [3, 2]), 0.12)
        print("固件版本:", ver.hex(" "))
        if not ping:
            print("!! jump 之后 app 不应答")
            return 5
        return 0
    finally:
        ser.close()


if __name__ == "__main__":
    raise SystemExit(main())
