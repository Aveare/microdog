#!/bin/bash
# 在 Mac 上一键重打两个 Mac 发行包（脚本版 zip + 免安装 .app zip）。
#
# 为什么必须在 Mac 上跑：Windows 打出来的 zip，Finder 双击解压会丢可执行位
#   （实测结论写在 tools/make_mac_zip.py 顶部）—— 在 Mac 上用 zip/ditto 打就没这问题。
#
# 前置（都在 ~ 下，正常跑过上位机的话就已经有了）：
#   scs_gui.py flash_gui.py setid.py setreg.py restore_cfg.py cfgsnap.py fwcheck.py
#   md2html.py loopback_test.py dsu_erase.tcl fix_userrow2.tcl samd_local.cfg ours.bin
#   舵机使用说明书.{md,html}  README_上位机.md requirements.txt run_gui.command
#   samd_servo_fw/{main.c,link.ld,README_固件.md}
#   缺哪个脚本会跳过并提示，不会中断。
#
# 用法：  bash ~/rebuild_mac_pkg.sh
set -u

MAC="$HOME"
SRC="$MAC/_pkg_build/microduck_servo_gui_mac"     # 脚本版暂存目录
EXE="$MAC/_pkg_exe"                               # 免安装版构建目录（PyInstaller 在这儿跑）
OUT1="$MAC/microduck_servo_gui_mac.zip"
OUT2="$MAC/microduck_servo_gui_mac_app.zip"
FW="$MAC/samd_servo_fw"

# ★ 解释器要挑对：非登录 shell 里 `python3` 常常是 /usr/bin/python3(3.9)，
#   它没有 Tk 8.6、也没装 PyInstaller。优先用 python.org 那套。
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
    for c in /Library/Frameworks/Python.framework/Versions/3.*/bin/python3 \
             /opt/homebrew/bin/python3 /usr/local/bin/python3; do
        [ -x "$c" ] && { PY="$c"; break; }
    done
    [ -z "$PY" ] && PY="python3"
fi

say() { printf '== %s\n' "$*"; }
need() { [ -f "$1" ] || { echo "   ⚠ 缺 $1（跳过）"; return 1; }; }
say "解释器：$PY（$($PY -V 2>&1)）"

# ---------------- ① 脚本版 ----------------
say "① 脚本版暂存目录：$SRC"
mkdir -p "$SRC/firmware"
for f in scs_gui.py flash_gui.py flash_bin.sh flash_bin_stlink.sh \
         setid.py setreg.py restore_cfg.py cfgsnap.py fwcheck.py md2html.py \
         loopback_test.py dsu_erase.tcl fix_userrow2.tcl samd_local.cfg ours.bin \
         舵机使用说明书.md 舵机使用说明书.html README_上位机.md README_免安装.md requirements.txt \
         run_gui.command; do
    need "$MAC/$f" && cp "$MAC/$f" "$SRC/$f"
done
for f in main.c link.ld README_固件.md fw_v8.04.bin boot.bin; do
    need "$FW/$f" && cp "$FW/$f" "$SRC/firmware/$f"
done
# ★ 注意：v6.12 起固件是 bootloader@0x0000 + app@0x0C00 两段，
#   包根目录那份 ours.bin 是拼好的单文件镜像（给"只烧一个镜像到 0x0000"的老流程）。
#   带版本号的那份（最新一个）也一起带上，方便对照
_newbin=$(ls -t "$MAC"/ours_v5.*.bin 2>/dev/null | head -1)
[ -n "$_newbin" ] && cp "$_newbin" "$SRC/firmware/"

chmod 755 "$SRC"/*.py "$SRC"/*.sh "$SRC"/*.command 2>/dev/null || true
chmod 644 "$SRC"/*.md "$SRC"/*.html "$SRC"/*.txt "$SRC"/*.cfg "$SRC"/*.tcl \
          "$SRC"/*.bin "$SRC"/firmware/* 2>/dev/null || true

( cd "$(dirname "$SRC")" && rm -f "$OUT1" && zip -q -r -X "$OUT1" "$(basename "$SRC")" )
say "   ✓ $OUT1（$(stat -f%z "$OUT1") 字节）"

# ---------------- ② 免安装版 ----------------
say "② 免安装版（PyInstaller）"
if ! "$PY" -c "import PyInstaller" >/dev/null 2>&1; then
    echo "   先装：$PY -m pip install --user pyinstaller"; exit 1
fi
mkdir -p "$EXE/tools/firmware"
for f in scs_gui.py flash_gui.py setid.py setreg.py restore_cfg.py cfgsnap.py \
         fwcheck.py md2html.py loopback_test.py dsu_erase.tcl fix_userrow2.tcl \
         samd_local.cfg ours.bin 舵机使用说明书.md 舵机使用说明书.html; do
    need "$MAC/$f" && cp "$MAC/$f" "$EXE/tools/$f"
done
[ -f "$MAC/scs_gui.py" ] && cp "$MAC/scs_gui.py" "$EXE/scs_gui.py"
[ -f "$MAC/flash_gui.py" ] && cp "$MAC/flash_gui.py" "$EXE/flash_gui.py"
for f in main.c link.ld README_固件.md fw_v8.04.bin boot.bin; do
    need "$FW/$f" && cp "$FW/$f" "$EXE/tools/firmware/$f"
done
[ -n "$_newbin" ] && cp "$_newbin" "$EXE/tools/firmware/"

( cd "$EXE" && "$PY" -m PyInstaller --noconfirm --clean --onefile --windowed \
    --name 舵机上位机 --add-data "tools:tools" scs_gui.py >/dev/null )
rm -f "$OUT2"
ditto -c -k --sequesterRsrc --keepParent "$EXE/dist/舵机上位机.app" "$OUT2"
say "   ✓ $OUT2（$(stat -f%z "$OUT2") 字节）"

# ---------------- ③ 自检 + 拷桌面 ----------------
say "③ 自检"
rm -rf /tmp/pkgchk && mkdir -p /tmp/pkgchk
ditto -x -k "$OUT1" /tmp/pkgchk
echo -n "   脚本版 run_gui.command 权限："
ls -l "/tmp/pkgchk/$(basename "$SRC")/run_gui.command" | awk '{print $1, $9}'
echo -n "   脚本版固件源码："
ls "/tmp/pkgchk/$(basename "$SRC")/firmware" | tr '\n' ' '; echo
rm -f "$MAC/_selftest_result.txt"
"$EXE/dist/舵机上位机.app/Contents/MacOS/舵机上位机" --selftest || true
[ -f "$MAC/_selftest_result.txt" ] && sed 's/^/   /' "$MAC/_selftest_result.txt"

cp "$OUT1" "$OUT2" "$MAC/Desktop/"
say "完成：两个包已更新，并复制到 ~/Desktop/"
