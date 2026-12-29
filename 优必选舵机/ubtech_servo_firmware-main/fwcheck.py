#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验舵机 Flash 里真正运行的固件 == 本地 fw.bin（SWD dump_image + sha256）。

用法: python fwcheck.py [期望的固件文件]
     不传就用 flash_gui.firmware_path() 去找（exe 同级 → ~/ours.bin → …）
退出码 0=一致 1=不一致 2=读不出来

★ 2026-10-06 重写（原来写死 macOS 路径，在 Windows 上必然 FileNotFoundError）：
   · openocd 改成用 flash_gui.find_openocd()（认 MICRODUCK_OPENOCD 环境变量
     + PlatformIO 自带那份），不再写死 /opt/homebrew/bin/openocd
   · 临时文件改用 tempfile.gettempdir()，不再用 /tmp
   · 传给 openocd 的路径统一转正斜杠（openocd 的 TCL 会把反斜杠吃掉）
   · 默认固件路径也不再写死 /Users/qiuku/ours.bin
"""
import hashlib
import os
import subprocess
import sys
import tempfile

# ★ 2026-10-06 关于编码的结论（踩了两回，记在这儿）：
#   ① 输出里【不要用 emoji】（[OK]/[FAIL]）—— Windows 控制台是 GBK，print 会 UnicodeEncodeError；
#   ② 也【不要】在这里 reconfigure 成 utf-8 —— 上位机是用 Popen 抓输出、
#      按系统编码(GBK)解码的，子进程改 utf-8 会让父进程 UnicodeDecodeError。
#   ⇒ 大家都用系统编码，父进程那边再加 errors="replace" 兜底。两边就都稳了。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flash_gui as fg                      # noqa: E402  复用它的 openocd / 固件查找

OCD = fg.find_openocd()
if not OCD:
    print("FAIL: 找不到 openocd。设环境变量 MICRODUCK_OPENOCD 指向 openocd.exe，")
    print("      或让 openocd 出现在 PATH 里（上位机烧录用的是同一套查找逻辑）。")
    sys.exit(2)

FW = sys.argv[1] if len(sys.argv) > 1 else fg._default_bin()
if not FW or not os.path.isfile(FW):
    print("FAIL: 找不到要对比的固件文件 %r" % FW)
    sys.exit(2)

OUT = os.path.join(tempfile.gettempdir(), "fwread_%d.bin" % os.getpid())
SIZE = os.path.getsize(FW)
OCD_OUT = os.path.abspath(OUT).replace("\\", "/")

# ★ 2026-10-12：app 住在 0x0C00（前 3KB 是 bootloader）。
#   给的是裸 app（≤0x3300）⇒ 从 0x0C00 开始比；
#   给的是整片镜像（boot+app，0x3F00）⇒ 从 0x0000 开始比。
#   原来一律从 0x0 读 —— 那时候 app 恰好被错烧在 0x0，所以"能对上"；
#   地址修对了之后必须跟着改，否则永远误报 MISMATCH。
BASE = 0x00000000 if SIZE > fg.APP_MAX else fg.APP_BASE

HEADS = (
    ("cmsis-dap", [OCD, "-f", "interface/cmsis-dap.cfg", "-c", "set CPUTAPID 0x0bc11477",
                   "-c", "adapter speed 500"]),
    ("stlink", [OCD, "-f", "interface/stlink.cfg", "-c", "transport select hla_swd",
                "-c", "set CPUTAPID 0x0bc11477", "-c", "adapter speed 100"]),
)

print("  openocd : %s" % OCD)
print("  期望固件: %s  (%d B)" % (FW, SIZE))
print("  比对地址: 0x%04X（%s）" % (BASE, "整片镜像" if BASE == 0 else "app 区"))

p = None
kind_ok = None
for _kind, head in HEADS:
    if os.path.exists(OUT):
        os.remove(OUT)
    try:
        p = subprocess.run(
            head + ["-f", "target/at91samdXX.cfg",
                    "-c", "reset_config none", "-c", "init",
                    "-c", "at91samd dsu_reset_deassert", "-c", "halt",
                    "-c", "dump_image %s 0x%08X 0x%X" % (OCD_OUT, BASE, SIZE),
                    "-c", "resume", "-c", "shutdown"],
            capture_output=True, text=True, timeout=180)
    except FileNotFoundError as e:
        print("FAIL: 跑不起来 openocd：%s" % e)
        sys.exit(2)
    if os.path.exists(OUT) and os.path.getsize(OUT) > 0:
        kind_ok = _kind
        break

out = ((p.stdout if p else "") + (p.stderr if p else "")).strip()
if kind_ok:
    print("  调试器  : %s" % kind_ok)
for line in out.splitlines():
    if "Error" in line or "Warn" in line or "dumped" in line.lower():
        print("  ocd: " + line)

if not os.path.exists(OUT) or os.path.getsize(OUT) == 0:
    print("FAIL: dump_image 没产出 %s" % OUT)
    sys.exit(2)

a = open(FW, "rb").read()
b = open(OUT, "rb").read()[:SIZE]
ha = hashlib.sha256(a).hexdigest()
hb = hashlib.sha256(b).hexdigest()
print("  期望 fw : %s" % ha)
print("  舵机读出: %s  (%d B)" % (hb, len(b)))

if len(b) < SIZE:
    print("FAIL: 只读出 %d/%d 字节" % (len(b), SIZE))
    os.remove(OUT)
    sys.exit(2)

os.remove(OUT)
if ha == hb:
    print("  [MATCH] 舵机里跑的固件就是它")     # 不用 emoji：GBK 控制台会崩
    sys.exit(0)

for i in range(SIZE):
    if a[i] != b[i]:
        print("  [MISMATCH] 首个不同字节 @0x%04X：期望 %02X，实测 %02X"
              % (i, a[i], b[i]))
        break
sys.exit(1)
