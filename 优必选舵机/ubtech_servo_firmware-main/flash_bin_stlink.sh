#!/bin/bash
# 用 ST-Link（HLA/hla_swd）把 bin 烧进 SAMD10 —— free-dap 插在另一颗上时用这个刷第二颗。
# 用法: ./flash_bin_stlink.sh [bin文件]     （默认 ~/ours.bin）
# 注意：HLA 下 `init; halt` 有时会 "Halt timed out"，所以带 dsu_reset_deassert + reset halt 兜底。
set -u

OCD=/opt/homebrew/bin/openocd
BIN="${1:-$HOME/ours.bin}"

[ -f "$BIN" ] || { echo "找不到固件: $BIN"; exit 2; }

"$OCD" -f interface/stlink.cfg -c "transport select hla_swd" \
       -c "set CPUTAPID 0x0bc11477" \
       -f target/at91samdXX.cfg \
       -c "adapter speed 100" -c "reset_config none" \
       -c "init" -c "at91samd dsu_reset_deassert" -c "halt" \
       -c "program $BIN 0x00000000 verify" \
       -c "resume" -c "shutdown" 2>&1 | tail -12
