#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""写一个（或几个）寄存器并读回确认。用法: python3 setreg.py [串口] [ID] 71=8 42=1500,0,300"""
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/cu.usbmodem5B790752621"
D = int(sys.argv[2]) if len(sys.argv) > 2 else 20
PAIRS = sys.argv[3:]


def fr(instr, params=b""):
    body = bytes([D, len(params) + 2, instr]) + params
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


def enc(spec):
    """spec: 71=8          单字节
             42=1500,0,300  → 位置(2 字节，高前) + 时间(2 字节) + 速度(2 字节)"""
    addr, rest = spec.split("=", 1)
    vals = [int(x, 0) for x in rest.split(",")]
    if len(vals) == 1:
        if vals[0] > 255:
            return int(addr), [(vals[0] >> 8) & 0xFF, vals[0] & 0xFF]
        return int(addr), [vals[0] & 0xFF]
    return int(addr), [b for v in vals for b in ((v >> 8) & 0xFF, v & 0xFF)]


s = serial.Serial(PORT, 1000000, timeout=0.05)
time.sleep(0.2)


def read(addr, n):
    for _ in range(4):
        s.reset_input_buffer()
        s.write(fr(2, bytes([addr, n])))
        s.flush()
        r = s.read(32)
        for i in range(max(0, len(r) - 5)):
            if r[i] == 0xFF and r[i + 1] == 0xFF and r[i + 2] == D and r[i + 3] >= n + 2:
                return list(r[i + 5:i + 5 + n])
        time.sleep(0.01)
    return None


def wr_raw(addr, data):
    for _ in range(5):
        s.reset_input_buffer()
        s.write(fr(3, bytes([addr]) + bytes(data)))
        s.flush()
        r = s.read(24)
        if len(r) >= 6 and r[0] == 0xFF and r[1] == 0xFF and r[2] == D:
            return True
        time.sleep(0.02)
    return False


# ★ 2026-09-27：自动解锁。舵机出厂就是 reg48=1（配置锁），此时写 76/88 这类
#   "配置类"寄存器会被 sram_write 静默忽略、读回还是旧值 —— 很容易误判成"参数没用"。
if PAIRS:
    wr_raw(48, bytes([0]))
    time.sleep(0.05)

for spec in PAIRS:
    addr, data = enc(spec)
    okw = wr_raw(addr, data)
    back = read(addr, len(data))
    print("%s -> 写%s  读回 %s" % (spec, "成功" if okw else "无应答",
                                  back if back is None else [hex(x) for x in back]))

if PAIRS:
    time.sleep(0.1)
    wr_raw(48, bytes([1]))          # 锁上
s.close()
