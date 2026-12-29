#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""设置 / 读取舵机 ID（会自动 解锁48=0 → 写5 → 上锁48=1，并读回校验）。

用法:
  python3 setid.py [串口] [当前ID] -1        # 只读
  python3 setid.py [串口] [当前ID] <新ID>    # 设 ID
  python3 setid.py [串口] [当前ID] reset     # 先恢复出厂（含擦掉 Flash 配置），ID 变回 20
（波特率可作第 4 个参数，默认 1M。当前固件 5.12 的 ID 默认就是 20。）
"""
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/cu.usbmodem5B790752621"
CUR = int(sys.argv[2]) if len(sys.argv) > 2 else 0     # 新烧的舵机默认在 0（广播地址）
NEW = sys.argv[3] if len(sys.argv) > 3 else "-1"
BAUD = int(sys.argv[4]) if len(sys.argv) > 4 else 1000000


def fr(dev, instr, params=b""):
    body = bytes([dev, len(params) + 2, instr]) + bytes(params)
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


s = serial.Serial(PORT, BAUD, timeout=0.05)
time.sleep(0.3)


def talk(f, n=32, wait=0.04):
    s.reset_input_buffer()
    s.write(f)
    s.flush()
    time.sleep(wait)
    return bytes(s.read(n))


def ok(r):
    return len(r) >= 6 and r[0] == 0xFF and r[1] == 0xFF


def rd(dev, addr, n, tries=4):
    for _ in range(tries):
        r = talk(fr(dev, 2, [addr, n]))
        for i in range(max(0, len(r) - 5)):
            if (r[i] == 0xFF and r[i + 1] == 0xFF and r[i + 2] == dev
                    and r[i + 3] >= n + 2):
                return int.from_bytes(r[i + 5:i + 5 + n], "big")
        time.sleep(0.02)
    return None


def wr(dev, addr, data, tries=6):
    for _ in range(tries):
        if ok(talk(fr(dev, 3, [addr] + list(data)))):
            return True
        time.sleep(0.03)
    return False


print("现在：用 ID %d 问 → ID = %s" % (CUR, rd(CUR, 5, 1)))

if NEW == "reset":
    if CUR == 254:                      # 广播复位：不管原来是什么 ID 都能擦掉旧配置
        s.reset_input_buffer()
        s.write(fr(254, 6))
        s.flush()
        time.sleep(0.4)
        print("已发【广播】RESET（恢复出厂 + 擦配置，不应答）")
    elif wr(CUR, 6, []):
        print("已发 RESET（恢复出厂 + 擦配置）")
    time.sleep(0.5)
    print("RESET 后：用 20 问 → ID = %s（应为 20）" % rd(20, 5, 1))
elif NEW != "-1":
    nid = int(NEW)
    wr(CUR, 48, [0])                      # 解锁
    time.sleep(0.1)
    wr(CUR, 5, [nid])                     # 写 ID（应答会带着新 ID 回来）
    time.sleep(0.4)
    wr(nid, 48, [1])                      # 用新 ID 上锁
    time.sleep(0.2)
    got = rd(nid, 5, 1)
    print("设成 %d：用 %d 问 → ID = %s %s" % (nid, nid, got, "[OK]" if got == nid else "[FAIL]"))
    s.close()
    sys.exit(0 if got == nid else 1)

s.close()
