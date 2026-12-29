#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把舵机恢复成【标准台架配置】，并逐项读回校验（批量烧录/测试前都跑一遍）。

标准台架配置（= 参数文档里写的测量条件）：
  死区        26/27   = 6 / 6
  P/D/I       21/22/23 = 20 / 8 / 0
  限位        9/11    = 540 / 3800      位置重映射 82 = 0
  模式        33      = 0（位置模式）    力矩使能 40 = 1
  总线驱动    76      = 1（平时高阻，多机总线必需）
  加速度      41      = 0               运行速度 46 = 0
  速度阻尼    37      = 0（0 = 用固件默认 80）
  PWM 频率档  87      = 0（0 = 20 kHz）
  应答开关    8       = 1
  上电目标位置 73      = 0xFFFF（保持当前位置，不归中）
  方向 29 = 0   换向消隐 88 = 0   刹车联锁 89 = 0

流程：先写 48=0 解锁 EEPROM → 逐条写入并【读回校验】→ 写 48=1 锁上 → 回到中位 2048。

用法: python3 restore_cfg.py [串口] [ID]      退出码 0=全部写回并校验通过
"""
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/cu.usbmodem5B790752621"
D = int(sys.argv[2]) if len(sys.argv) > 2 else 20

# (地址, 字节数, 值, 名字)
STD = [
    (26, 1, 6, "死区CW"),
    (27, 1, 6, "死区CCW"),
    (21, 1, 20, "P"),
    (22, 1, 8, "D"),
    (23, 1, 0, "I"),
    (9, 2, 540, "限位低"),
    (11, 2, 3800, "限位高"),
    (82, 1, 0, "位置重映射"),
    (33, 1, 0, "模式(0=位置)"),
    (40, 1, 1, "力矩使能"),
    (41, 1, 0, "加速度"),
    (46, 2, 0, "运行速度"),
    (37, 1, 0, "速度阻尼(0=默认80)"),
    (76, 1, 1, "总线驱动模式(1=平时高阻/多机总线必需)"),
    (87, 1, 0, "PWM频率档(0=20kHz)"),
    # ★ 下面这几条是"上电行为"相关，标准配置里也一起归一化：
    (73, 2, 0xFFFF, "上电目标位置(0xFFFF=保持当前位置，不归中)"),
    (29, 1, 0, "方向开关(0=正向)"),
    (88, 1, 0, "换向消隐(0=默认15拍)"),
    (89, 1, 0, "刹车联锁(0=关)"),
    (8, 1, 1, "应答开关"),
]


def fr(instr, params=b"", dev=None):
    d = D if dev is None else dev
    params = bytes(params)
    body = bytes([d, len(params) + 2, instr]) + params
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


s = serial.Serial(PORT, 1000000, timeout=0.05)
time.sleep(0.3)


def talk(f, n=48, wait=0.03):
    s.reset_input_buffer()
    s.write(f)
    s.flush()
    time.sleep(wait)
    return bytes(s.read(n))


def rd(addr, n, tries=3):
    for _ in range(tries):
        r = talk(fr(2, bytes([addr, n])))
        for i in range(max(0, len(r) - 5)):
            if r[i] == 0xFF and r[i + 1] == 0xFF and r[i + 2] == D:
                ln = r[i + 3]
                d = r[i + 5:i + 4 + ln - 1]
                if len(d) >= n:
                    return int.from_bytes(d[:n], "big")
        time.sleep(0.02)
    return None


def wr(addr, val, n, tries=4):
    data = val.to_bytes(n, "big")
    for _ in range(tries):
        r = talk(fr(3, bytes([addr]) + data))
        if len(r) >= 6 and r[0] == 0xFF and r[1] == 0xFF and r[2] == D:
            return True
        time.sleep(0.02)
    return False


bad = 0
wr(48, 0, 1)                        # 先解锁
time.sleep(0.2)
for addr, n, val, name in STD:
    wr(addr, val, n)
    time.sleep(0.18)                # 每条配置写都会排一次 Flash 擦写，给它时间
    back = rd(addr, n)
    ok = (back == val)
    if not ok:
        bad += 1
    print("  [%s] %-16s [%2d] 写 %-6s 读回 %s" %
          ("OK " if ok else "BAD", name, addr, val, back))

wr(48, 1, 1)                        # 锁上
time.sleep(0.2)
print("  锁 48 = %s（应为 1）" % rd(48, 1))

# 回中位（速度 0 = 不限速），给后面测试一个中性起点
talk(fr(3, bytes([42]) + (2048).to_bytes(2, "big") + bytes(4)))
time.sleep(1.0)
print("  当前位置 56 = %s" % rd(56, 2))
print("\n===== 标准配置写入：%s =====" % ("全部通过" if bad == 0 else "%d 项失败" % bad))
s.close()
sys.exit(0 if bad == 0 else 1)
