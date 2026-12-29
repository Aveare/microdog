#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验舵机 Flash 里真正运行的固件 == 本地 fw.bin（SWD dump_image + 前 N 字节 sha256）。

用法: python3 fwcheck.py [期望的固件文件]     默认 /Users/qiuku/ours.bin
退出码 0=一致 1=不一致 2=读不出来
"""
import hashlib
import os
import subprocess
import sys

OCD = "/opt/homebrew/bin/openocd"
FW = sys.argv[1] if len(sys.argv) > 1 else "/Users/qiuku/ours.bin"
OUT = "/tmp/fwread.bin"
SIZE = os.path.getsize(FW)

"""调试器两种都试：CMSIS-DAP(free-dap) 优先，没有就 ST-Link。
（原来写死 cmsis-dap，插 ST-Link 时这里会读不出来、误报成"Flash 不匹配"。）"""
HEADS = (
    ("cmsis-dap", [OCD, "-f", "interface/cmsis-dap.cfg", "-c", "set CPUTAPID 0x0bc11477",
                   "-c", "adapter speed 500"]),
    ("stlink", [OCD, "-f", "interface/stlink.cfg", "-c", "transport select hla_swd",
                "-c", "set CPUTAPID 0x0bc11477", "-c", "adapter speed 100"]),
)

p = None
for _kind, head in HEADS:
    if os.path.exists(OUT):
        os.remove(OUT)
    p = subprocess.run(
        head + ["-f", "target/at91samdXX.cfg",
                "-c", "reset_config none", "-c", "init", "-c", "halt",
                "-c", "dump_image %s 0x00000000 0x%X" % (OUT, SIZE),
                "-c", "resume", "-c", "shutdown"],
        capture_output=True, text=True, timeout=180)
    if os.path.exists(OUT) and os.path.getsize(OUT) > 0:
        print("  调试器：%s" % _kind)
        break

out = (p.stdout + p.stderr).strip()
for line in out.splitlines():
    if "Error" in line or "Warn" in line or "dumped" in line.lower():
        print("  ocd: " + line)

if not os.path.exists(OUT):
    print("FAIL: dump_image 没产出 %s" % OUT)
    sys.exit(2)

a = open(FW, "rb").read()
b = open(OUT, "rb").read()[:SIZE]
ha = hashlib.sha256(a).hexdigest()
hb = hashlib.sha256(b).hexdigest()
print("  期望 fw : %s  (%d B)  %s" % (ha, len(a), FW))
print("  舵机读出: %s  (%d B)" % (hb, len(b)))

if len(b) < SIZE:
    print("FAIL: 只读出 %d/%d 字节" % (len(b), SIZE))
    sys.exit(2)

if ha == hb:
    print("  ✅ MATCH —— 舵机里跑的固件就是 %s" % FW)
    sys.exit(0)

for i in range(SIZE):
    if a[i] != b[i]:
        print("  ❌ MISMATCH —— 首个不同字节 @0x%04X：期望 %02X，实测 %02X"
              % (i, a[i], b[i]))
        break
sys.exit(1)
