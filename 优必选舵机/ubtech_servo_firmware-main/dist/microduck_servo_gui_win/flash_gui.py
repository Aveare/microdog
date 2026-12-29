#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MicroDuck 舵机烧录工具（网页版界面；macOS 上不需要 Tk，只用浏览器）

用法:  python3 ~/flash_gui.py       →  自动打开 http://127.0.0.1:8777

流程：连接检查 →（新芯片）解锁：DSU 整片擦除 + 写干净 User Row →【手动断电上电】
      → 烧 our.bin(v5.12) → 逐字节校验 → 广播复位 → 设 ID → 写标准台架配置 → 快照

依赖：openocd（自动找：环境变量 → 程序旁边 openocd/ → PATH → 常见安装位置）、
      python3(+pyserial)，以及同目录下的
      fwcheck.py / setid.py / restore_cfg.py / cfgsnap.py /
      samd_local.cfg / dsu_erase.tcl / fix_userrow2.tcl

★ 跨平台（2026-09-27）：不再调用 .sh，也不再有 /dev/... 写死路径 ——
  Windows / macOS / Linux 同一套代码；烧录直接在 Python 里发 openocd 命令。
"""
import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HOME = os.path.expanduser("~")

HELPER_MARK = "--md-helper"          # 冻结(exe)模式下用它分派助手脚本，见 run_helper_if_requested()


def app_dir():
    """程序所在目录（助手脚本 / .tcl / .cfg 都在这儿）。

    * 脚本模式  → 本文件所在目录
    * PyInstaller onefile → 解包目录里的 tools/（见打包脚本 --add-data）
    * PyInstaller onedir  → exe 旁边的 tools/
    """
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base:
            t = os.path.join(base, "tools")
            if os.path.isdir(t):
                return t
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def helper_cmd(name, *args):
    """跑一个助手脚本（setid.py 等）。冻结模式下让 exe 自己去执行它。"""
    a = [str(x) for x in args]
    if getattr(sys, "frozen", False):
        return [sys.executable, HELPER_MARK, name] + a
    return [sys.executable, os.path.join(app_dir(), name)] + a


def run_helper_if_requested():
    """`<程序> --md-helper setid.py <args…>` → 直接执行那个脚本然后退出。

    打包成单文件 exe 时，助手脚本跑不了 `python xxx.py`（没有 python），
    于是让 exe 自己带上标记再跑一次，在这儿用 runpy 执行目标脚本。
    """
    if HELPER_MARK not in sys.argv:
        return False
    i = sys.argv.index(HELPER_MARK)
    if i + 1 >= len(sys.argv):
        print("用法： --md-helper <脚本名> [参数…]")
        sys.exit(2)
    name, rest = sys.argv[i + 1], sys.argv[i + 2:]
    script = os.path.join(app_dir(), name)
    if not os.path.exists(script):
        print("找不到助手脚本：%s" % script)
        sys.exit(2)
    sys.argv = [script] + rest
    import runpy
    runpy.run_path(script, run_name="__main__")
    sys.exit(0)


def find_openocd():
    """按优先级找 openocd（跨平台）。找不到返回 None。"""
    cands = []
    env = os.environ.get("MICRODUCK_OPENOCD") or os.environ.get("OPENOCD")
    if env:
        cands.append(env)
    here = app_dir()
    for rel in ("openocd/bin/openocd", "openocd/bin/openocd.exe",
                "openocd/openocd", "openocd/openocd.exe", "openocd.exe", "openocd"):
        cands.append(os.path.join(here, rel))
        cands.append(os.path.join(os.path.dirname(here), rel))
    w = shutil.which("openocd")
    if w:
        cands.append(w)
    if sys.platform == "darwin":
        cands += ["/opt/homebrew/bin/openocd", "/usr/local/bin/openocd"]
    elif sys.platform.startswith("win"):
        cands += glob.glob(r"C:\Program Files\OpenOCD*\bin\openocd.exe")
        cands += glob.glob(r"C:\Program Files (x86)\OpenOCD*\bin\openocd.exe")
        cands += [r"C:\OpenOCD\bin\openocd.exe",
                  os.path.join(HOME, "openocd", "bin", "openocd.exe")]
    else:
        cands += ["/usr/bin/openocd", "/usr/local/bin/openocd"]
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def list_ports():
    """串口列表（跨平台）：Windows=COMx、mac/Linux=/dev/tty…

    macOS 上优先给 /dev/cu.*（callout 设备，开串口用它；/dev/tty.* 会等 DCD）。
    """
    found = []
    try:
        import serial.tools.list_ports as lp
        found = [p.device for p in lp.comports()]
    except Exception:
        found = []
    if sys.platform == "darwin":
        usb = sorted(glob.glob("/dev/cu.usb*"))
        found = usb + [d for d in found if not d.startswith("/dev/cu.")]
    elif not found:
        found = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
    seen, uniq = set(), []
    for d in found:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq


OCD = find_openocd() or "/opt/homebrew/bin/openocd"
SCRIPTS = app_dir()          # 助手脚本 / tcl / cfg 所在的目录（跨平台，别再用 HOME）


def _default_bin():
    """固件默认路径：优先程序旁边（打包后/<exe 同级>/tools 里都放了 ours.bin），其次 ~/ours.bin。"""
    for p in (os.path.join(SCRIPTS, "ours.bin"), os.path.join(HOME, "ours.bin"),
              os.path.join(os.path.dirname(SCRIPTS), "ours.bin")):
        if os.path.isfile(p):
            return p
    return os.path.join(HOME, "ours.bin")


BIN_DEFAULT = _default_bin()
HTTP_PORT = 8777

STEP_NAMES = ["① 连接芯片", "② 解锁：DSU 整片擦除", "③ 解锁：写 User Row(BOOTPROT=7)",
              "④ 断电重新上电", "⑤ 烧录固件", "⑥ 校验 Flash", "⑦ 设 ID + 写配置", "⑧ 最终快照"]

S = {
    "log": [],
    "steps": ["⬜ 待运行"] * len(STEP_NAMES),
    "busy": False,
    "status": "就绪",
    "need_continue": False,
}
LOCK = threading.Lock()
CONT = threading.Event()


def log(s):
    with LOCK:
        S["log"].append(s)
        if len(S["log"]) > 4000:
            del S["log"][:1000]


def set_step(i, t):
    with LOCK:
        S["steps"][i] = t


def set_status(t):
    with LOCK:
        S["status"] = t


def set_busy(b):
    with LOCK:
        S["busy"] = b


def set_cont_need(b):
    with LOCK:
        S["need_continue"] = b


def run(args, show=True):
    """跑一条命令，输出实时进日志；返回 (rc, 输出)。"""
    if show:
        log("$ " + " ".join(args))
    try:
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
    except Exception as e:
        log("  !! 启动失败: %s" % e)
        return 1, ""
    out = []
    for line in p.stdout:
        line = line.rstrip()
        out.append(line)
        if line:
            log("  " + line)
    p.wait()
    return p.returncode, "\n".join(out)


"""调试器：两种都支持（原来写死 CMSIS-DAP，插 ST-Link 会一直报"找不到调试器"）。
PROBE["kind"] 在流程开始时自动探测：'cmsis-dap' / 'stlink'。"""
PROBE = {"kind": None}


def probe_head(kind):
    """openocd 的接口参数。ST-Link 必须显式选 hla_swd，而且速度只能给 100（500 在 HLA 下不稳）。"""
    if kind == "stlink":
        return [OCD, "-f", "interface/stlink.cfg", "-c", "transport select hla_swd",
                "-c", "set CPUTAPID 0x0bc11477"]
    return [OCD, "-f", "interface/cmsis-dap.cfg", "-c", "set CPUTAPID 0x0bc11477"]


def pick_probe():
    """自动选调试器：先试 CMSIS-DAP（free-dap），再试 ST-Link。返回 kind 或 None。"""
    for kind in ("cmsis-dap", "stlink"):
        rc, out = run(probe_head(kind) +
                      ["-f", "target/at91samdXX.cfg", "-c", "adapter speed 100",
                       "-c", "reset_config none", "-c", "init", "-c", "shutdown"], show=False)
        # ★ 注意：只要"调试器本身被认出来"就算探测成功 —— 哪怕后面 target examination
        #   failed（那是 SWD 线/芯片的问题，交给 chip_state() 去报更具体的原因）。
        #   否则"插了 ST-Link 但 SWD 线没接好"会被误报成"找不到调试器"。
        if ("STLINK" in out or "CMSIS-DAP:" in out
                or "Cortex-M0+" in out or "SAMD" in out):
            PROBE["kind"] = kind
            return kind
    PROBE["kind"] = None
    return None


def ocd(*a):
    kind = PROBE["kind"] or "cmsis-dap"
    a = list(a)
    if kind == "stlink":
        # ★ ST-Link 走 HLA，500kHz 太快（原来这里比的是 "500"，可参数其实是整句
        #   "adapter speed 500"，所以根本没替换成功 —— 实测日志里还是 500 kHz）。
        a = [x.replace("adapter speed 500", "adapter speed 100") for x in a]
    return probe_head(kind) + a


def flash_cmd(binpath):
    """烧录命令：openocd 直接 `program … verify`（原来靠 flash_bin*.sh，Windows 上跑不了）。

    等价于原来的两个 .sh：
      CMSIS-DAP: interface/cmsis-dap.cfg + CPUTAPID + target/at91samdXX.cfg + speed 500
      ST-Link  : interface/stlink.cfg + hla_swd + CPUTAPID + target/at91samdXX.cfg + speed 100
    两者都先 `dsu_reset_deassert`（HLA 下有时会 Halt timed out，这步是兜底）。
    """
    return ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
               "-c", "reset_config none", "-c", "init",
               "-c", "at91samd dsu_reset_deassert", "-c", "halt",
               "-c", "program %s 0x00000000 verify" % binpath,
               "-c", "resume", "-c", "shutdown")


def chip_state():
    rc, out = run(ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                      "-c", "reset_config none", "-c", "init", "-c", "halt",
                      "-c", "mdw 0x00000000 1", "-c", "resume", "-c", "shutdown"), show=False)
    if ("unable to find" in out) or ("open failed" in out) or ("no ST-LINK" in out):
        log("  （连接检查：找不到调试器 —— free-dap(STM32) 或 ST-Link 没插在 Mac 的 USB 上）")
        return "noadapter"
    if "0x00000000:" in out:
        log("  （连接检查：内存可读 = 已解锁）")
        return "ok"
    # ★ 老坑：上一次调试会话被中途掐断（Ctrl-C / pkill / 进程崩），DSU 会把内核一直按在复位里。
    #   症状就是 "Halt timed out"，看着像"芯片没接/没供电"，其实 SWD 是通的、只要 deassert 一下就能救回来
    #   （这次实测：总线整条都没应答就是因为这个 —— 内核被按着，固件根本没在跑）。
    #   这里自动救一次，省得每次都去手敲 openocd。
    rc2, out2 = run(ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                        "-c", "reset_config none", "-c", "init",
                        "-c", "at91samd dsu_reset_deassert", "-c", "halt",
                        "-c", "mdw 0x00000000 1", "-c", "resume", "-c", "shutdown"), show=False)
    if "0x00000000:" in out2:
        log("  （连接检查：内核原本被按在 DSU 复位里 → 已自动救回 = 已解锁）")
        return "ok"
    both = out + out2
    # ★ 原厂锁片的特征：调试器通了（有 STLINK / CMSIS-DAP 那几行、VTref 有电压），
    #   但内核读不出来 —— 报 "examination failed" 或 "Failed to read memory at 0xe000ed00"。
    #   （用 CMSIS-DAP 时还会先打印 "SWD DPIDR 0x0bc11477"，用 ST-Link/HLA 时不打印。）
    if ("examination failed" in both) or ("Failed to read memory at 0xe000ed00" in both) \
            or ("DPIDR" in both) or ("Cortex-M0+" in both):
        log("  （连接检查：调试器通了、内核读不出来 = 未解锁的原厂锁片）")
        return "locked"
    log("  （连接检查：连不上目标 —— 查供电 / SWD 三根线，或调试器被别的进程占着）")
    return "none"


def bin_info(path):
    if not os.path.exists(path):
        return None
    return path, os.path.getsize(path), hashlib.sha256(open(path, "rb").read()).hexdigest()


def ask_id(port, cid):
    """问一句：ID=cid 的舵机在不在？"""
    rc, out = run(helper_cmd("setid.py", port, cid, "-1"), show=False)
    return ("ID = %d" % cid) in out


def wait_bus(port, servo_id, tries=10):
    """等固件起来，返回它【现在用的 ID】（找不到返回 None）。
    ★ 老 bug：以前只问 ID 0 —— 而当前固件的出厂默认 ID 就是 20，
      于是舵机明明活着也报"总线无应答"。现在 0 / 20 / 目标 ID 都问，再兜底全扫一遍。"""
    for _ in range(tries):
        for cid in (0, 20, servo_id):
            if ask_id(port, cid):
                return cid
        time.sleep(1.0)
    for cid in range(1, 33):
        if ask_id(port, cid):
            return cid
    return None


def flow(port, servo_id, path, mode, probe="auto"):
    set_busy(True)
    set_cont_need(False)
    # ★ 清掉上一次残留的"继续"信号：CONT 是全局 Event，只要有人点过一次【继续】，
    #   下一次运行时 need_unlock 分支里的 CONT.wait() 会**立刻**返回 ——
    #   于是就"跳过断电重上电"却还显示 ✅（这次实测就撞上了）。
    CONT.clear()
    with LOCK:
        S["steps"] = ["⬜ 待运行"] * len(STEP_NAMES)
    info = bin_info(path)
    log("=" * 78)
    if not info:
        log("❌ 固件文件不存在：%s" % path)
        set_busy(False)
        return
    log("固件：%s  (%d 字节, sha256 %s…)" % (info[0], info[1], info[2][:16]))
    log("目标 ID：%d   串口：%s   模式：%s" % (servo_id, port, mode))

    # ①
    set_step(0, "⏳ 检查中")
    # ★ 调试器：界面上可指定（free-dap 接一颗、ST-Link 接另一颗时，必须能选）。
    #   "自动"= 先试 CMSIS-DAP，再试 ST-Link。
    if probe in ("cmsis-dap", "stlink"):
        rc, out = run(probe_head(probe) +
                      ["-f", "target/at91samdXX.cfg", "-c", "adapter speed 100",
                       "-c", "reset_config none", "-c", "init", "-c", "shutdown"], show=False)
        kind = probe if ("STLINK" in out or "CMSIS-DAP:" in out
                         or "Cortex-M0+" in out or "SAMD" in out) else None
        PROBE["kind"] = kind
        log("（指定调试器：%s）" % probe)
    else:
        kind = pick_probe()
    if kind is None:
        set_step(0, "❌ 调试器没插")
        log("❌ 找不到调试器（CMSIS-DAP 和 ST-Link 都试过了）。")
        log("   · 用 free-dap（STM32 那块）：把它插到 Mac 的 USB；")
        log("   · 用 ST-Link：也插到 **Mac** 的 USB（插到别的电脑上我这里看不到）。")
        set_busy(False)
        set_status("失败")
        return
    log("调试器：%s ✅" % ("ST-Link" if kind == "stlink" else "CMSIS-DAP (free-dap)"))
    st = chip_state()
    if st == "noadapter":
        set_step(0, "❌ 调试器没插")
        log("❌ 调试器掉了：把 free-dap(STM32) 或 ST-Link 插回 Mac 的 USB。")
        set_busy(False)
        set_status("失败")
        return
    if st == "none":
        set_step(0, "❌ 找不到芯片")
        set_busy(False)
        set_status("失败")
        return
    set_step(0, "✅ 已连接" + ("（已解锁）" if st == "ok" else "（未解锁）"))

    # ★ 解锁策略（三档，别再让"已解锁的舵机"也走整片擦除那套）：
    #   fresh = 强制解锁+烧录（整片擦除 → 重写熔丝 → 等断电重上电）
    #   used  = 只烧录，**绝不碰熔丝**（芯片没解锁也只警告、不擦）
    #   auto  = 已解锁 → 直接烧；未解锁 → 自动走解锁流程
    if mode == "fresh":
        need_unlock = True
    elif mode == "used":
        need_unlock = False
        if st != "ok":
            log("")
            log("⚠️ 这颗芯片当前**未解锁**，但你选的是「只烧录（绝不动熔丝）」。")
            log("   若烧录时报 NVM lock error / LOCKE，就是必须解锁 —— 换「自动」或「强制解锁+烧录」再来。")
    else:  # auto
        need_unlock = (st != "ok")
        if not need_unlock:
            log("（已解锁 → 直接烧录，跳过整片擦除/写熔丝/断电重上电）")
    if need_unlock:
        # ★ ST-Link 走的是 openocd 的 HLA 高层通道，**不提供 DAP 直访问**；而解锁必须靠
        #   `m0.dap apreg` 直写 DSU CTRL_EXT 触发整片擦除（锁片连目标对象都建不起来）。
        #   实测：ST-Link 下 apid/apreg 全部 rc=1。与其让它跑到一半报个看不懂的擦除失败，
        #   不如在这里直接说清楚。
        if PROBE["kind"] == "stlink":
            set_step(1, "❌ ST-Link 解不了锁")
            log("")
            log("❌ 这颗是**原厂锁片**，必须先「整片擦除 + 重写熔丝」才能烧 —— 这一步要直写 DSU 寄存器")
            log("   （openocd 的 m0.dap apreg）。ST-Link 走 HLA 高层通道，不暴露 DAP 直访问，做不到。")
            log("   → 把 free-dap（STM32 那块 CMSIS-DAP）插回 Mac 的 USB，调试器选「自动」，再来一次。")
            set_busy(False)
            set_status("解锁需要 CMSIS-DAP（free-dap）")
            return
        set_step(1, "⏳ 擦除中")
        rc, out = run(ocd("-f", os.path.join(SCRIPTS, "samd_local.cfg"),
                          "-c", "adapter speed 100",
                          "-f", os.path.join(SCRIPTS, "dsu_erase.tcl")))
        # ★ dsu_erase.tcl 最后那句 echo "DSU_ERASE_DONE" 是**无条件**打的，拿它判断成没成功不靠谱。
        #   真正算数的是脚本里"擦后 FLASH"那一行：擦干净的片子会读回 0xffffffff。
        after = ""
        for line in out.splitlines():
            if "擦后 FLASH" in line and "=" in line:
                after = line.split("=", 1)[1].strip()
        if not after.lower().startswith("0xffffffff"):
            set_step(1, "❌ 擦除失败")
            log("❌ 整片擦除没成功：擦后 FLASH = %s（擦干净应该是 0xffffffff）。" % (after or "没读到"))
            log("   ① 确认 SWD 三根线（SWCLK / SWDIO / GND）接在**芯片的 SWD 脚**上、舵机有供电；")
            log("   ② 确认没有别的 openocd 占着调试器：pgrep -fl openocd；")
            log("   ③ 板子上那个 6 针口的三根是 LED（PA17/PA22/PA23），接那儿是连不上芯片的。")
            set_busy(False)
            set_status("失败")
            return
        set_step(1, "✅ 整片已擦除")

        set_step(2, "⏳ 写入中")
        rc, out = run(ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                          "-c", "reset_config none",
                          "-f", os.path.join(SCRIPTS, "fix_userrow2.tcl")))
        if "d8e0c8f7" not in out:
            set_step(2, "❌ 写入失败")
            log("❌ User Row 没写成功，先别继续。")
            set_busy(False)
            set_status("失败")
            return
        set_step(2, "✅ BOOTPROT=7 / WDT 关")

        set_step(3, "⏳ 等你断电上电")
        set_status("请断电→等10秒→上电，然后点【继续】")
        log("")
        log("★ 现在请把舵机 6~9V 电源 和 调试器 USB 都断掉 → 等 10 秒 → 先上舵机电、再插 USB")
        log("★ 然后点【继续（已断电重上电）】")
        set_cont_need(True)
        CONT.wait()
        CONT.clear()
        set_cont_need(False)
        set_step(3, "✅ 已重新上电")
        set_status("继续…")
        time.sleep(0.8)
    else:
        if mode == "used" and st != "ok":
            set_step(1, "— 跳过（只烧录：没动熔丝）")
        else:
            set_step(1, "— 跳过（已解锁）")
        set_step(2, "— 跳过")
        set_step(3, "— 跳过")

    # ⑤ 烧录
    set_step(4, "⏳ 烧录中")
    # ★ 不再调用 .sh（Windows 上没有 bash）：openocd 直接 program + verify
    rc, out = run(flash_cmd(path))
    if "Verified OK" not in out:
        set_step(4, "❌ 烧录失败")
        log("❌ 烧录失败：若日志里有 NVM lock error，说明熔丝还没重载 —— 断电重上电后再来一次。")
        set_busy(False)
        set_status("失败")
        return
    set_step(4, "✅ 已烧录")

    # ⑥ 校验
    set_step(5, "⏳ 校验中")
    rc, out = run(helper_cmd("fwcheck.py", path))
    if "MATCH" not in out:
        set_step(5, "❌ 不一致")
        set_busy(False)
        set_status("失败")
        return
    set_step(5, "✅ 哈希一致")

    # ⑦ ID + 配置
    set_step(6, "⏳ 重启并等固件启动")
    log("  先给芯片一个干净复位，再等它在总线上应答（首次启动会做一次方向自检，约 2~5 秒）…")
    run(ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500", "-c", "reset_config none",
            "-c", "init", "-c", "at91samd dsu_reset_deassert", "-c", "reset halt",
            "-c", "resume", "-c", "shutdown"), show=False)
    time.sleep(1.5)
    cur_id = wait_bus(port, servo_id)
    if cur_id is None:
        set_step(6, "❌ 总线无应答")
        log("❌ 固件已烧好并校验过，但总线上问不到 —— 检查舵机信号线是否接到总线适配器。")
        log("   （已问过 ID 0 / 20 / %d，也把 1~32 全扫了一遍）" % servo_id)
        set_busy(False)
        set_status("部分完成（缺 ID/配置）")
        return
    log("  总线上找到它：当前 ID = %d" % cur_id)
    set_step(6, "⏳ 设 ID/配置")
    # 广播 RESET 会把这颗之外**总线上所有舵机**的配置一起擦掉 —— 先看一眼有几颗在线
    others = [c for c in range(1, 33) if c != cur_id and ask_id(port, c)]
    if others:
        log("  ⚠️ 总线上还有别的舵机在应答：%s —— 广播 RESET 会把它们的配置一起擦掉！" % others)
        log("     要烧的不是这颗的话，先把其它舵机从总线上拔掉再点烧录。")
    run(helper_cmd("setid.py", port, 254, "reset"))   # 广播恢复出厂（顺带擦掉旧配置）
    time.sleep(0.6)
    # 复位后 ID 回到固件出厂值（当前固件是 20，老固件是 0），先问清楚再写
    src = next((c for c in (20, 0, cur_id) if ask_id(port, c)), cur_id)
    log("  恢复出厂后它用 ID %d 应答，从它开始改 ID…" % src)
    rc, out = run(helper_cmd("setid.py", port, src, servo_id))
    ok_id = ("ID = %d" % servo_id) in out
    rc, out = run(helper_cmd("restore_cfg.py", port, servo_id))
    ok_cfg = "全部通过" in out
    set_step(6, ("✅ ID=%d，配置已写" % servo_id) if (ok_id and ok_cfg) else "⚠️ 看日志")

    # ⑧ 快照
    set_step(7, "⏳ 读回")
    run(helper_cmd("cfgsnap.py", port, servo_id))
    set_step(7, "✅ 完成")
    log("")
    log("🎉 全部完成：固件已烧录 + ID=%d + 标准台架配置" % servo_id)
    set_busy(False)
    set_status("完成")


def check_flow(port, path):
    set_busy(True)
    log("=" * 78)
    log("检查当前舵机…")
    if pick_probe() is None:
        log("❌ 找不到调试器（CMSIS-DAP / ST-Link 都试过）—— 先插到 Mac 的 USB 上。")
        set_busy(False)
        set_status("失败")
        return
    st = chip_state()
    if st == "noadapter":
        log("❌ 调试器没插（把 free-dap 的 STM32 插回 USB）—— 总线部分仍会继续检查。")
    if st == "ok":
        info = bin_info(path)
        if info:
            run(helper_cmd("fwcheck.py", info[0]))
    if port:
        log("  扫描总线上的 ID（1~40）…")
        found = []
        for i in range(1, 41):
            rc, out = run(helper_cmd("setid.py", port, i, "-1"), show=False)
            if ("ID = %d" % i) in out:
                found.append(i)
        if found:
            log("  ✅ 总线上应答的 ID：%s" % ", ".join(str(x) for x in found))
            run(helper_cmd("cfgsnap.py", port, found[0]))
        else:
            log("  ❌ 总线上没有任何 ID 应答（检查舵机信号线是否接到总线适配器 / 舵机是否上电）")
    set_busy(False)
    set_status("就绪")


PAGE = r"""<!doctype html><html lang=zh><head><meta charset=utf-8>
<title>MicroDuck 舵机烧录工具</title>
<style>
 body{font-family:-apple-system,"PingFang SC",Helvetica,sans-serif;margin:20px;background:#f6f7f9;color:#111}
 h1{font-size:19px;margin:0 0 4px} .sub{color:#666;font-size:12px;margin-bottom:14px}
 .card{background:#fff;border:1px solid #e3e6ea;border-radius:10px;padding:14px;margin-bottom:12px}
 .row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px}
 label{font-size:13px;color:#333}
 select,input{font-size:13px;padding:5px 7px;border:1px solid #ccd2d8;border-radius:6px;background:#fff}
 button{font-size:13px;padding:7px 14px;border:1px solid #c8ced4;border-radius:7px;background:#fff;cursor:pointer}
 button:hover{background:#f0f3f6} button:disabled{opacity:.45;cursor:not-allowed}
 #go{background:#1f6feb;color:#fff;border-color:#1f6feb;font-weight:600}
 #cont{background:#e8a33d;color:#fff;border-color:#e8a33d;font-weight:600}
 .steps{display:grid;grid-template-columns:1fr 1fr;gap:4px 18px;font-size:13px}
 .step{display:flex;gap:8px} .sn{color:#555;width:190px}
 #log{background:#0f1115;color:#d7e2ea;font:12px/1.5 Menlo,monospace;padding:12px;border-radius:10px;
      height:340px;overflow:auto;white-space:pre-wrap;margin:0}
 .status{position:fixed;left:0;right:0;bottom:0;background:#eceff3;border-top:1px solid #d8dde3;
         padding:7px 16px;font-size:13px}
</style></head><body>
<h1>MicroDuck 舵机烧录工具 <span style="color:#888;font-size:13px">v5.13 · 烧录 / 解锁+烧录 / 设ID</span></h1>
<div class=sub>模式=自动：<b>已解锁</b>的舵机（我们自己烧过的）<b>直接烧录</b>，不动熔丝、不用断电重上电；<b>未解锁</b>的新舵机才自动走整片擦除+写熔丝那套。<br>模式=只烧录：绝不动熔丝（升级固件时用这个）；模式=强制解锁+烧录：明确要重刷一颗新舵机时用。</div>

<div class=card>
  <div class=row>
    <label>总线串口</label><select id=port></select>
    <button onclick="refreshPorts()">刷新</button>
    <label style="margin-left:14px">目标 ID</label><input id=sid value="19" size=4>
    <label style="margin-left:14px">调试器</label>
    <select id=probe>
      <option value=auto>自动（先找 free-dap）</option>
      <option value=cmsis-dap>CMSIS-DAP（free-dap）</option>
      <option value=stlink>ST-Link</option>
    </select>
    <label style="margin-left:14px">模式</label>
    <select id=mode>
      <option value=auto>自动（已解锁→直接烧；未解锁→自动解锁）</option>
      <option value=used>只烧录（绝不动熔丝）</option>
      <option value=fresh>强制解锁+烧录</option>
    </select>
  </div>
  <div class=row>
    <label>固件</label><input id=bin size=64 value="">
    <button onclick="refreshPorts()">检查连接</button>
  </div>
  <div class=row>
    <button id=go onclick="start()">▶ 一键烧录</button>
    <button id=cont style="display:none" onclick="cont()">继续（已断电重上电）</button>
    <button id=chk onclick="check()">检查当前舵机</button>
    <button onclick="document.getElementById('log').textContent=''">清空日志</button>
  </div>
</div>

<div class=card><div class=steps id=steps></div></div>
<pre class=card id=log></pre>
<div class=status id=st>就绪</div>

<script>
let since=0, autoScr=true;
const $=id=>document.getElementById(id);
$('log').addEventListener('scroll',()=>{const e=$('log');autoScr=(e.scrollTop+e.clientHeight>=e.scrollHeight-20);});
function refreshPorts(){
  fetch('/api/ports').then(r=>r.json()).then(d=>{
    const s=$('port'), cur=s.value;
    s.innerHTML=''; d.ports.forEach(p=>{const o=document.createElement('option');o.value=o.textContent=p;s.appendChild(o);});
    if(cur) s.value=cur;
    $('bin').value = d.bin;
  });
}
function start(){
  // ★ 这里原来取的是名为 id 的元素 —— 页面上根本没有这个 id（那个输入框叫 sid），
  //   于是取到 null、再取 .value 直接抛 TypeError，函数在 fetch 之前就挂了，
  //   表现就是【点"一键烧录"完全没反应】。原来后面那行再赋值给 body.id 是补救，来不及。
  //   顺手补 .catch：以前请求失败时前端一个字都不显示，很容易误判成"按钮坏了"。
  const body={port:$('port').value,id:$('sid').value,bin:$('bin').value,
              mode:$('mode').value,probe:$('probe').value};
  fetch('/api/start',{method:'POST',body:JSON.stringify(body)})
    .then(r=>r.json())
    .then(d=>{ if(d.error) alert('⚠ '+d.error); })
    .catch(e=>alert('⚠ 请求失败：'+e));
}
function cont(){ fetch('/api/continue',{method:'POST'}).then(()=>{}).catch(e=>alert('⚠ 请求失败：'+e)); }
function check(){
  const body={port:$('port').value,bin:$('bin').value};
  fetch('/api/check',{method:'POST',body:JSON.stringify(body)}).catch(e=>alert('⚠ 请求失败：'+e));
}
function poll(){
  fetch('/api/state?since='+since).then(r=>r.json()).then(d=>{
    if(d.lines && d.lines.length){
      const e=$('log'); e.textContent += d.lines.join('\n')+'\n';
      since=d.since; if(autoScr) e.scrollTop=e.scrollHeight;
    }
    $('st').textContent=d.status+(d.busy?'   （运行中…）':'');
    $('go').disabled=d.busy; $('chk').disabled=d.busy;
    $('cont').style.display=d.need_continue?'inline-block':'none';
    const s=$('steps'); s.innerHTML='';
    d.steps.forEach((v,i)=>{const d1=document.createElement('div');d1.className='step';
      d1.innerHTML='<span class=sn>'+d.names[i]+'</span><span>'+v+'</span>'; s.appendChild(d1);});
  }).catch(()=>{});
}
refreshPorts(); setInterval(poll,400); poll();
</script></body></html>
"""


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._send(200, PAGE, "text/html")
        if u.path == "/api/ports":
            return self._send(200, json.dumps({"ports": list_ports(), "bin": BIN_DEFAULT}))
        if u.path == "/api/state":
            since = int(parse_qs(u.query).get("since", ["0"])[0])
            with LOCK:
                lines = S["log"][since:]
                n = len(S["log"])
                data = {"lines": lines, "since": n, "steps": list(S["steps"]),
                        "names": STEP_NAMES, "busy": S["busy"], "status": S["status"],
                        "need_continue": S["need_continue"]}
            return self._send(200, json.dumps(data))
        return self._send(404, "{}")

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        if self.path == "/api/start":
            if S["busy"]:
                return self._send(200, json.dumps({"error": "正在运行中，请稍等"}))
            port = (body.get("port") or "").strip()
            path = (body.get("bin") or BIN_DEFAULT).strip()
            mode = body.get("mode", "auto")
            try:
                sid = int(body.get("id", 19))
                assert 1 <= sid <= 253
            except Exception:
                return self._send(200, json.dumps({"error": "目标 ID 必须是 1~253"}))
            if not port:
                return self._send(200, json.dumps({"error": "没找到总线串口 /dev/cu.usbmodem*"}))
            probe = body.get("probe", "auto")
            threading.Thread(target=flow, args=(port, sid, path, mode, probe),
                             daemon=True).start()
            return self._send(200, "{}")
        if self.path == "/api/continue":
            CONT.set()
            return self._send(200, "{}")
        if self.path == "/api/check":
            if S["busy"]:
                return self._send(200, "{}")
            threading.Thread(target=check_flow,
                             args=((body.get("port") or "").strip(), body.get("bin") or BIN_DEFAULT),
                             daemon=True).start()
            return self._send(200, "{}")
        return self._send(404, "{}")


def main():
    if find_openocd() is None:
        print("⚠ 没找到 openocd —— 烧录步骤会失败。装法：")
        print("   macOS : brew install open-ocd")
        print("   Windows: 装 OpenOCD 后把 openocd.exe 放到程序旁边 openocd\\bin\\，"
              "或设环境变量 MICRODUCK_OPENOCD=<路径>")
        print("   （只做总线调试/看参数不需要 openocd）")
    srv = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), H)
    url = "http://127.0.0.1:%d" % HTTP_PORT
    print("烧录工具已启动：%s" % url)
    print("openocd：%s" % (find_openocd() or "（没找到）"))
    print("（关掉这个终端 / Ctrl-C 就结束）")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:                                  # 跨平台打开浏览器（webbrowser 已经试过一次了）
        if sys.platform == "darwin":
            subprocess.Popen(["open", url])
        elif sys.platform.startswith("win"):
            os.startfile(url)             # noqa: S606
        else:
            subprocess.Popen(["xdg-open", url])
    except Exception:
        pass
    srv.serve_forever()


if __name__ == "__main__":
    run_helper_if_requested()
    main()
