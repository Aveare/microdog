#!/usr/bin/env python3
"""Mega8 SCS 舵机台架：在线设增益 + 打阶跃 + 记录响应。

用法:
  python tools/mega8_tune.py --target 2000 --kp 12 --kd 1 --minpwm 22 --deadband 4
"""
from __future__ import annotations

import argparse
import time

import serial

# 标准 SCS 控制表地址
ADDR_MAX_TORQUE = 16
ADDR_P, ADDR_D, ADDR_I = 21, 22, 23
ADDR_START_FORCE = 24
ADDR_CW_DEAD, ADDR_CCW_DEAD = 26, 27
ADDR_DIR, ADDR_MODE, ADDR_LOCK = 29, 33, 48
ADDR_TORQUE, ADDR_GOAL = 40, 42
ADDR_POS = 56


def cs(b):
    return (~sum(b)) & 0xFF


def frame(i, instr, p):
    body = bytes([i, len(p) + 2, instr]) + bytes(p)
    return b"\xff\xff" + body + bytes([cs(body)])


class Bus:
    def __init__(self, port="COM3", baud=921600, sid=1):
        self.s = serial.Serial(port, baud, timeout=0.05)
        self.sid = sid

    def wr(self, addr, data):
        self.s.reset_input_buffer()
        self.s.write(frame(self.sid, 3, [addr] + list(data)))
        self.s.flush()
        t0 = time.perf_counter()
        buf = bytearray()
        while time.perf_counter() - t0 < 0.010:
            k = self.s.in_waiting
            if k:
                buf += self.s.read(k)
                if len(buf) >= 6:
                    break
        return bytes(buf)

    def rd(self, addr, n):
        self.s.reset_input_buffer()
        self.s.write(frame(self.sid, 2, [addr, n]))
        self.s.flush()
        t0 = time.perf_counter()
        buf = bytearray()
        while time.perf_counter() - t0 < 0.03:
            k = self.s.in_waiting
            if k:
                buf += self.s.read(k)
            if len(buf) >= 4 + n + 2:
                break
        for i in range(max(0, len(buf) - 5)):
            if buf[i] == 0xFF and buf[i + 1] == 0xFF:
                L = buf[i + 3]
                end = i + 4 + L
                if end <= len(buf):
                    body = buf[i + 2:i + 3 + L]
                    if cs(body) == buf[end - 1]:
                        return body[3:]
        return None

    def state(self):
        d = self.rd(ADDR_POS, 6)
        if not d or len(d) < 6:
            return None
        pos = (d[0] << 8) | d[1]
        spd = (d[2] << 8) | d[3]
        if spd & 0x8000:
            spd -= 0x10000
        duty = (d[4] << 8) | d[5]
        if duty & 0x8000:
            duty -= 0x10000
        return pos, spd, duty

    def close(self):
        self.s.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--id", type=int, default=1)
    ap.add_argument("--target", type=int, required=True)
    ap.add_argument("--kp", type=int)
    ap.add_argument("--kd", type=int)
    ap.add_argument("--minpwm", type=int)
    ap.add_argument("--maxpwm", type=int)
    ap.add_argument("--deadband", type=int)
    ap.add_argument("--secs", type=float, default=2.0)
    ap.add_argument("--settle", action="store_true", help="先走到目标再打阶跃")
    args = ap.parse_args()

    b = Bus(args.port, sid=args.id)
    try:
        b.wr(ADDR_LOCK, [0])          # 解锁配置区
        if args.kp is not None:
            b.wr(ADDR_P, [args.kp])
        if args.kd is not None:
            b.wr(ADDR_D, [args.kd])
        if args.minpwm is not None:
            b.wr(ADDR_START_FORCE, [args.minpwm])
        if args.maxpwm is not None:
            b.wr(ADDR_MAX_TORQUE, [(args.maxpwm * 1000 // 255) >> 8,
                                   (args.maxpwm * 1000 // 255) & 255])
        if args.deadband is not None:
            b.wr(ADDR_CW_DEAD, [args.deadband, args.deadband])
        p = b.rd(ADDR_P, 3)
        mt = b.rd(ADDR_MAX_TORQUE, 2)
        db = b.rd(ADDR_CW_DEAD, 2)
        mode = b.rd(ADDR_MODE, 1)
        print("cfg P/D/I =", p.hex() if p else "?",
              " max_torque =", mt.hex() if mt else "?",
              " dead =", db.hex() if db else "?",
              " mode =", mode.hex() if mode else "?")
        b.wr(ADDR_LOCK, [1])

        if args.settle:
            b.wr(ADDR_TORQUE, [1])
            b.wr(ADDR_GOAL, [args.target >> 8, args.target & 255, 0, 0, 0, 0])
            time.sleep(1.5)

        start = b.state()
        print("start", start)
        t0 = time.perf_counter()
        b.wr(ADDR_TORQUE, [1])
        b.wr(ADDR_GOAL, [args.target >> 8, args.target & 255, 0, 0, 0, 0])
        rows = []
        while time.perf_counter() - t0 < args.secs:
            v = b.state()
            if v:
                rows.append((time.perf_counter() - t0,) + v)
        if not rows:
            print("!! 没读到状态")
            return 2

        for r in rows:
            print("  %6.1f ms  pos=%4d spd=%6d duty=%5d" % (r[0] * 1000, r[1], r[2], r[3]))

        tgt = args.target
        p0 = rows[0][1]
        direction = 1 if tgt > p0 else -1
        first_move = next((r[0] for r in rows if abs(r[1] - p0) > 30), None)
        cross = next((r[0] for r in rows if (r[1] - tgt) * direction >= 0), None)
        overshoot = max((r[1] - tgt) * direction for r in rows)
        tail = [r[1] for r in rows if r[0] > rows[-1][0] - 0.4]
        pp = max(tail) - min(tail) if tail else 0
        print(f"summary: 起转={'-' if first_move is None else f'{first_move*1000:.0f}ms'} "
              f"到达={'-' if cross is None else f'{cross*1000:.0f}ms'} "
              f"过冲={overshoot} 末段峰峰={pp} 终值={rows[-1][1]} 误差={rows[-1][1]-tgt}")
        return 0
    finally:
        b.close()


if __name__ == "__main__":
    raise SystemExit(main())
