#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USB-TTL 自环测试（不需要舵机、不需要加任何元件）：
把适配器上的 TX 和 RX 用一根杜邦线短接起来，然后跑这个脚本。
它写 1000 个字节再读回来，数收到多少 —— 直接判定"是不是适配器发送侧丢字节"。
  收到 ≈1000 ⇒ 适配器没问题（那丢帧就是总线电平/边沿，需要示波器）
  收到明显少 ⇒ 适配器/系统驱动在发送时吐不全字节（换适配器即可）
用法: python3 loopback_test.py [串口] [字节数]
"""
import sys
import time

import serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "/dev/cu.usbmodem5B790752621"
N = int(sys.argv[2]) if len(sys.argv) > 2 else 1000

s = serial.Serial(PORT, 1000000, timeout=0.3)
time.sleep(0.2)

payload = bytes([0x33]) * N
s.reset_input_buffer()
s.write(payload)
s.flush()
got = b""
t0 = time.time()
while len(got) < N and time.time() - t0 < 2.0:
    chunk = s.read(N - len(got))
    if not chunk:
        break
    got += chunk

print("自环：发 %d 字节，收回 %d 字节（%.1f%%）" % (N, len(got), len(got) * 100.0 / N))
if len(got) < N:
    print("  ⇒ 适配器/驱动发送侧丢字节（不是舵机的问题）")
else:
    print("  ⇒ 适配器自环完好")
s.close()
