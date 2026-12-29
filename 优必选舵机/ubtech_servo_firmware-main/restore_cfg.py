#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把舵机恢复成【标准台架配置】，并逐项读回校验（批量烧录/测试前都跑一遍）。

⚠ 2026-10-12 警告：**下面这份清单已经过时** —— 它还是 v6.x 那套（P=50 / D=15、
   方向写 29、71=0），而固件 v1.x 的位置环是照飞特改的（P/D=32/32、I=0、死区 4/4、
   71=0xFF），方向寄存器是 **75**（29 只是协议表里的地址）。
   "回标准"现在已经不靠本脚本：上位机烧录第 ⑦ 步会**点名发 INSTR_RESET(6)**
   （恢复出厂 + 擦配置页），让固件用它自己的 `regs_default()`。
   要用本脚本，先把下面的表按当前固件默认值更新。

标准台架配置（= 参数文档里写的测量条件）：
  死区        26/27   = 6 / 6
  P/D/I       21/22/23 = 50 / 15 / 0    ← ★ v6.00/v6.10 整定值（v5.55 老固件才是 20/8/0）
  限位        9/11    = 540 / 3800      位置重映射 82 = 0
  最大力矩    16/17   = 1000            最小启动力 24 = 0
  模式        33      = 0（位置模式）    力矩使能 40 = 1
  总线驱动    76      = 1（平时高阻，多机总线必需）
  加速度      41      = 0               运行速度 46 = 0
  速度阻尼    37      = 128（= v6.10 固件默认 DAMP_K；v5.55 是 80）
  临近目标限速 39     = 0（0 = 用固件默认 BRK_A_Q4 = 32 = 2.0）
  制动规划     71     = 0（★ 必须 0：71=1 会让点到点大行程慢 2.4 倍）
  PWM 频率档  87      = 0（0 = 20 kHz）
  应答开关    8       = 1
  上电目标位置 73      = 0xFFFF（保持当前位置，不归中）
  方向 29 = 0   换向消隐 88 = 0   刹车联锁 89 = 0

★ 2026-10-06 改：这份清单原来还写着 P=20 / D=8 / 37=0(默认80)，那是【旧减速比】
  的整定值。它会被上位机烧录流程的第 ⑦ 步自动执行 ⇒ 烧完读回来是 P20/D8，
  和新固件自带的 P50/D15 对不上（就是"烧完不是我说的值"的真凶）。
  现在与 tools/win_restore_cfg.py --std、tools/mac_restore_cfg.py 完全对齐。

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
    (21, 1, 50, "P(★ v6.00 起出厂 50；v5.55 老固件才是 20)"),
    (22, 1, 15, "D(★ v6.00 起出厂 15；v5.55 老固件才是 8)"),
    (23, 1, 0, "I"),
    (24, 1, 0, "最小启动力(0=不用)"),
    (16, 2, 1000, "最大力矩(0-1000)"),
    (9, 2, 540, "限位低"),
    (11, 2, 3800, "限位高"),
    (82, 1, 0, "位置重映射"),
    (33, 1, 0, "模式(0=位置)"),
    (40, 1, 1, "力矩使能"),
    (41, 1, 0, "加速度"),
    (46, 2, 0, "运行速度"),
    (37, 1, 128, "速度阻尼(★ v6.10 固件默认 128；v5.55 是 80。37 在 cfg_regs 里，会掉电保存)"),
    (39, 1, 0, "临近目标限速(0=用固件默认 BRK_A_Q4=32=2.0)"),
    (71, 1, 0, "★ 制动规划系数必须=0(用固件默认 DEC_K=8)：71=1 会让点到点大行程慢 2.4 倍"),
    (76, 1, 1, "总线驱动模式(1=平时高阻/多机总线必需)"),
    (87, 1, 0, "PWM频率档(0=20kHz)"),
    # ★ 下面这几条是"上电行为"相关，标准配置里也一起归一化：
    (73, 2, 0xFFFF, "上电目标位置(0xFFFF=保持当前位置，不归中)"),
    (29, 1, 0, "方向开关(★ v6.00 起必须=0：自检已修好、reg75=1 是真值；29=1 反而成正反馈)"),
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
