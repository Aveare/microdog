#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""舵机配置快照：读一遍关键寄存器，打印并（可选）存文件，用于测试前后对比/恢复。

用法: python3 cfgsnap.py [串口] [ID] [输出文件]
"""
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/cu.usbmodem5B790752621"
D = int(sys.argv[2]) if len(sys.argv) > 2 else 20
OUTF = sys.argv[3] if len(sys.argv) > 3 else ""

# ★ 这份清单要和固件 main.c 里的 cfg_regs[]（会被存进 Flash 的那些）对齐。
#   v1.07 复核修正：
#     · 28 是【微分分频】（不是最小启动力！最小启动力 = 24）
#     · 62/63 不是"配置"，是实时读数（顺手留着看趋势）；60/69 同理
#     · 37 / 89 在固件里**只写不读**（无实现），这儿仍列出来是因为它们确实存在 Flash 里，
#       只是改了没效果 —— 名字后面标"无实现"提醒
#     · 新增 v1.05+ 的 I 门控掩码(113，RAM)、81 力矩上限缩放、92/93 观测器
R16 = [(9, "限位低"), (11, "限位高"), (16, "最大力矩"), (60, "负载(读数)"), (69, "负载镜像(读数)"),
       (73, "上电目标位置"), (83, "行程窗口低"), (85, "行程窗口高")]
R8 = [(3, "版本L"), (4, "版本H"), (5, "ID"), (6, "波特率码"), (7, "回读延时(无实现)"),
      (8, "应答开关"), (21, "P"), (22, "D"), (23, "I"), (26, "死区CW"),
      (27, "死区CCW"), (28, "微分分频"), (29, "方向开关"), (33, "模式"),
      (37, "速度阻尼(无实现)"), (40, "力矩使能"), (48, "锁"), (62, "电压0.1V(读数)"),
      (63, "温度(读数)"), (75, "方向自检"), (76, "总线驱动模式"), (82, "位置重映射"),
      (87, "PWM频率档"), (88, "换向消隐"), (89, "刹车联锁(无实现)"), (105, "消隐阈值"),
      (81, "力矩上限缩放"), (92, "位置观测器上报"), (93, "观测器β"), (113, "I门控掩码")]


def fr(instr, params=b""):
    body = bytes([D, len(params) + 2, instr]) + params
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


s = serial.Serial(PORT, 1000000, timeout=0.03)
time.sleep(0.3)


def rd(addr, n, tries=3):
    for _ in range(tries):
        s.reset_input_buffer()
        s.write(fr(2, bytes([addr, n])))
        s.flush()
        r = s.read(32)
        for i in range(max(0, len(r) - 5)):
            if r[i] == 0xFF and r[i + 1] == 0xFF and r[i + 2] == D:
                ln = r[i + 3]
                d = r[i + 5:i + 4 + ln - 1]
                if len(d) >= n:
                    return d
        time.sleep(0.01)
    return None


lines = []
lines.append("== 配置快照 %s ==" % time.strftime("%Y-%m-%d %H:%M:%S"))
lines.append("ID=%s  版本=%s.%s  波特率码=%s" % (
    (rd(5, 1) or b"?")[0], (rd(3, 1) or b"?")[0], (rd(4, 1) or b"?")[0],
    (rd(6, 1) or b"?")[0]))

lines.append("-- 8 位 --")
for a, name in R8:
    d = rd(a, 1)
    lines.append("  [%3d] %-14s = %s" % (a, name, d[0] if d else "None"))

lines.append("-- 16 位 --")
for a, name in R16:
    d = rd(a, 2)
    lines.append("  [%3d] %-14s = %s" % (a, name, int.from_bytes(d, "big") if d else "None"))

txt = "\n".join(lines)
print(txt)
if OUTF:
    with open(OUTF, "w") as f:
        f.write(txt + "\n")
    print("\n（已写入 %s）" % OUTF)
s.close()
