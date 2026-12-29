#!/bin/bash
# 直接把一个 .bin 烧进 SWD 上的 SAMD10（不编译，约 3 秒一块）。
# 用法: ./flash_bin.sh [bin文件]     （默认 ~/ours.bin）
set -u

OCD=/opt/homebrew/bin/openocd
BIN="${1:-$HOME/ours.bin}"

[ -f "$BIN" ] || { echo "找不到固件: $BIN"; exit 2; }

"$OCD" -f interface/cmsis-dap.cfg \
       -c "set CPUTAPID 0x0bc11477" \
       -f target/at91samdXX.cfg \
       -c "adapter speed 500" -c "reset_config none" \
       -c "init" -c "at91samd dsu_reset_deassert" -c "halt" \
       -c "program $BIN 0x00000000 verify" \
       -c "resume" -c "shutdown" 2>&1 | tail -12
