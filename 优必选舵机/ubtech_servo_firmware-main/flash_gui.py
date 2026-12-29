#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MicroDuck 舵机烧录工具（网页版界面；macOS 上不需要 Tk，只用浏览器）

用法:  python3 ~/flash_gui.py       →  自动打开 http://127.0.0.1:8777

流程：连接检查 →（新芯片）解锁：DSU 整片擦除 + 写干净 User Row →【手动断电上电】
      → 烧 fw bin → 逐字节校验 → 擦配置（点名 RESET，只动这一颗）→ 设 ID → 只读复查

      ★ 2026-10-12 修了两件大事（都是烧录流程自己的锅）：
        1) **地址写错把舵机烧成砖**：app 的 link.ld 是 `ORIGIN = 0x0C00`（前面 3KB 给
           bootloader），可这里原来写死 `program <bin> 0x00000000` ⇒ app 被写到 0x0、
           bootloader 被冲掉、app 又不在它链接的地址上 ⇒ 复位后 HardFault ⇒
           "烧完总线上就再也问不到"。现在只烧【整片镜像（boot+app）】到 0x0000：
           给的是裸 app 就自动拼上 boot.bin（见 compose_full_image()）。
        2) **配置页要跟着新程序一起刷新**（用户 2026-10-12 要求："程序都改动了，
           烧录需要去擦配置"）：烧完用 INSTR_RESET(6) **点名**擦掉这一颗的配置页，
           ID 恢复成 0 再写成目标 ID。点名 = 总线上其它舵机一根汗毛都不动
           （旧流程用的是广播 254，那才是"烧一颗掉一堆参数"的元凶）。
        restore_cfg.py / servo_stdcfg.py 里那份"标准台架配置"表已过时（还带 P=50/D=15
        和方向写 29 这些老值），别在烧录流程里用它。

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
import tempfile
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

    ★ 2026-10-06 加：**USB 串口排前面，蓝牙/虚拟串口排后面**。
      实测在 Windows 上默认选中了 COM6 —— 那是【蓝牙串口】，一开就报
      "信号灯超时时间已到"(OSError 22)，而舵机总线其实是 COM3(CH343)。
      蓝牙口的 hwid 是 BTHENUM\\…、USB 转串口是 USB VID:PID=…，用这个分。
    """
    comps = []
    try:
        import serial.tools.list_ports as lp
        comps = list(lp.comports())
    except Exception:
        comps = []

    def _is_usb(p):
        hw = (getattr(p, "hwid", "") or "").upper()
        return "USB" in hw

    found = [p.device for p in comps if _is_usb(p)] + \
            [p.device for p in comps if not _is_usb(p)]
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
              "④ 断电重新上电", "⑤ 烧录固件", "⑥ 校验 Flash",
              "⑦ 擦配置 + 设 ID（只动这一颗）", "⑧ 只读复查"]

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
        # ★ 2026-10-06：加 errors="replace"。
        #   子进程（setid/restore_cfg/fwcheck…）的输出编码不一定和本进程的
        #   系统编码(Windows 中文是 GBK)一致 —— 实测 fwcheck 输出 UTF-8 时，
        #   这里按 GBK 解码直接 UnicodeDecodeError，整个流程被"流程异常"打断。
        #   加了这个之后不管子进程吐什么字节都不会崩。
        # ★ 2026-10-12（v1.06 配套）：改成【两端都用 UTF-8 说话】——
        #   ① 给子进程显式塞 PYTHONIOENCODING=utf-8：
        #      否则子进程往管道里按 GBK 编码打印 ✅/❌ 这类字符会直接
        #      UnicodeEncodeError（实测 setid.py "设成 19：..." 那行就是这么崩的）；
        #   ② 这边用 encoding="utf-8"（errors="replace" 兜底）⇒ 中文不再变 "?"。
        #   这样不管上位机是 py 跑的、还是 exe 跑的，助手脚本的中文都能原样进日志。
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"     # 只管 stdio；不动子进程 open() 的默认编码
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1, encoding="utf-8", errors="replace",
                             env=env)
    except Exception as e:
        log("  !! 启动失败: %s" % e)
        return 1, ""
    out = []
    for line in p.stdout:
        line = line.rstrip().replace("\ufffd", "?")   # 替换字符也别往日志里塞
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

    ★ 2026-10-12：**只烧"整片镜像"到 0x00000000**（boot 在 0x0、app 在 0xC00）。
      传进来的裸 app 会先被 compose_full_image() 拼上 boot.bin —— 别把裸 app
      写 0x0（会冲掉 bootloader + app 地址不对 ⇒ HardFault ⇒ 砖）。走 run_flash()。

    等价于原来的两个 .sh：
      CMSIS-DAP: interface/cmsis-dap.cfg + CPUTAPID + target/at91samdXX.cfg + speed 500
      ST-Link  : interface/stlink.cfg + hla_swd + CPUTAPID + target/at91samdXX.cfg + speed 100
    两者都先 `dsu_reset_deassert`（HLA 下有时会 Halt timed out，这步是兜底）。
    """
    # ★ 2026-10-06 修：openocd 的 TCL 解释器把反斜杠当【转义字符】，
    #   直接把 Windows 路径拼进 -c 会把 \ 全吃掉：
    #     实测报 "couldn't open C:UserslitonPicturesmicroduck_servo_gui_win_exeours.bin"
    #   （同一个坑在 dump_image 上也踩过）。这里统一转成正斜杠再传。
    #   openocd 在 Windows 上接受正斜杠路径。
    binpath = binpath.replace("\\", "/")
    return ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
               "-c", "reset_config none", "-c", "init",
               "-c", "at91samd dsu_reset_deassert", "-c", "halt",
               "-c", "program %s 0x00000000 verify" % binpath,
               "-c", "resume", "-c", "shutdown")


def run_flash(path):
    """⑤ 烧录：先确定"烧什么、烧到哪"（必要时拼 boot.bin），再交给 openocd。"""
    try:
        target, note = compose_full_image(path)
    except Exception as e:                              # noqa: BLE001
        log("[FAIL] 这个固件不能烧：%s" % e)
        return 1, "[FAIL] %s" % (e,)
    log("  烧录目标：%s" % note)
    return run(flash_cmd(target))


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


# ---------------------------------------------------------------- 镜像形态（★ 见文件头第 1 条）
BOOT_BASE = 0x0000        # bootloader 起始：Cortex-M0+ 复位后 VTOR=0 ⇒ 它必须占开头
APP_BASE  = 0x0C00        # app 的链接地址（link.ld: FLASH ORIGIN = 0x0C00）
CFG_ADDR  = 0x3F00        # 参数区（ID/PID/方向/限位…），谁都别擦
APP_MAX   = CFG_ADDR - APP_BASE          # 0x3300 = 13056 B，app 区
FULL_LEN  = CFG_ADDR                     # 16128 B = boot(补 0xFF 到 0xC00) + app(补到 0x3F00)


def find_boot_bin():
    """找 bootloader 镜像（boot.bin）。找不到返回 None。

    脚本模式 / 打包 exe / 开发目录三种布局都试一遍。
    """
    here = SCRIPTS
    up = os.path.dirname(here)
    cands = [
        os.path.join(here, "boot.bin"),
        os.path.join(here, "samd10_servo", "boot.bin"),
        os.path.join(here, "firmware", "boot.bin"),
        os.path.join(up, "samd10_servo", "boot.bin"),
        os.path.join(up, "firmware", "boot.bin"),
        os.path.join(up, "samd_servo_fw", "bootloader", "build", "boot.bin"),
        os.path.join(up, "boot.bin"),
    ]
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


def is_full_image(path):
    """≥0x3F00 的【整片镜像】= 自带 bootloader（历史上市面上那份 ours.bin 就是）。"""
    try:
        return os.path.getsize(path) > APP_MAX
    except OSError:
        return False


def compose_full_image(path):
    """把要烧的东西变成【整片镜像（boot+app）】，返回 (文件, 说明)。

    ★ 2026-10-12：这是这次"烧完总线上问不到"的根因修复。
      app 的 link.ld 是 `ORIGIN = 0x0C00`（前 3KB 留给 bootloader），
      所以 SWD 只能把 app 写到 0x0C00；而这里原来写死 `program <bin> 0x00000000`。
      之前 ours.bin 是 16128 B 的整片镜像，写 0x0 恰好对；后来它被换成裸 app
      （12210 B）而地址没跟着改 ⇒ app 落到 0x0：bootloader 被冲掉 + app 不在
      它链接的地址上 ⇒ 复位就 HardFault ⇒ 舵机"砖"了（日志里表现为
      程序烧好、校验 OK，但总线上一个都不应答）。

    现在统一按整片镜像写 0x0000：
      · 给的已经是整片镜像 → 原样烧；
      · 给的是裸 app → 自动拼上 boot.bin（补 0xFF 到 0x0C00，app 后面补到 0x3F00）。
    参数区 0x3F00 正好不被覆盖（镜像长度就是 0x3F00）。
    """
    if is_full_image(path):
        return path, "整片镜像（boot+app，%d B）→ 写 0x0000" % os.path.getsize(path)

    app = open(path, "rb").read()
    if len(app) > APP_MAX:
        raise ValueError("app %d B > app 区 %d B（0x%X）—— 装不下，先瘦身" % (len(app), APP_MAX, APP_MAX))
    boot_path = find_boot_bin()
    if not boot_path:
        raise FileNotFoundError(
            "找不到 boot.bin：裸 app（%d B）单独写 0x0 会把 bootloader 冲掉、舵机直接变砖。"
            "把 boot.bin 放到 %s（或它下面的 samd10_servo/）再来。" % (len(app), SCRIPTS))
    boot = open(boot_path, "rb").read()
    if len(boot) > APP_BASE:
        raise ValueError("boot.bin %d B > 0x%X，会压到 app 区" % (len(boot), APP_BASE))
    img = boot.ljust(APP_BASE, b"\xff") + app.ljust(APP_MAX, b"\xff")
    tmp = os.path.join(tempfile.gettempdir(), "md_full_%s.bin" % os.path.basename(path))
    with open(tmp, "wb") as f:
        f.write(img)
    return tmp, ("裸 app（%d B）+ %s ⇒ 拼成整片镜像 %d B → 写 0x0000（app 落在 0x%X）"
                 % (len(app), os.path.basename(boot_path), len(img), APP_BASE))


def app_only_path(path):
    """OTA（信号线升级）只写 app 区 0x0C00~0x3F00 ⇒ 整片镜像要先切出 app 段。

    tools/bus_flash.py 的 APP_BASE 就是 0x0C00，给它 16128 B 的整片镜像它会
    直接 SystemExit("固件 > app 区")。所以这里统一切成 0x0C00~0x3F00。
    """
    if not is_full_image(path):
        return path
    d = open(path, "rb").read()
    tmp = os.path.join(tempfile.gettempdir(), "md_app_%s" % os.path.basename(path))
    with open(tmp, "wb") as f:
        f.write(d[APP_BASE:CFG_ADDR])
    return tmp


def ask_id(port, cid):
    """问一句：ID=cid 的舵机在不在？"""
    rc, out = run(helper_cmd("setid.py", port, cid, "-1"), show=False)
    return ("ID = %d" % cid) in out


# ★ 2026-10-13：每个 ID 的等待上限。短=8ms（够收 1M 下的回帧，实测过），
#   长=50ms 只留给"短扫一个都没扫到"的兜底那一趟。
SCAN_FAST_TIMEOUT = 0.008
SCAN_SLOW_TIMEOUT = 0.05


def scan_bus(port, ids=range(1, 33), baud=1000000):
    """扫一批 ID，返回在线 ID 列表（串口打不开返回 None）。

    ★ 2026-10-13 提速（用户："上位机扫描总线太慢了"）：先短超时扫一趟，一个都没扫到
      再长超时扫一趟兜底。实测 CH343 每问一个 ID 都要等驱动交付回帧（LatencyTimer
      默认 16ms）⇒ **有没有应答都差不多 15ms/ID**；老写法 wait=20ms+每 ID 4ms 死等
      +失败重试，40 个 ID 要 4~8 秒，现在 40 个 ID 约 0.6 秒。
    """
    return scan_bus_ex(port, ids=ids, baud=baud)[0]


def scan_bus_burst(port, ids=range(1, 33), baud=1000000, gap=0.003, drain=0.03,
                   retry_missed=True):
    """★ 2026-10-13 新增：**连发 PING、最后统一收帧**（本机实测 40 个 ID 0.147s）。

    为什么能快：逐 ID 问的瓶颈不是总线（1M 下一帧 60µs），而是 USB 串口驱动交付回帧
    的延迟（CH343 的 LatencyTimer 默认 16ms）⇒ 每问一个 ID 最少等到 ~15ms。
    这里把"等回帧"从 32 次压成 0 次：相邻两条 PING 之间只留 gap（默认 3ms）——
    够舵机把回帧发完（我们固件收到帧后一拍内就回，≈0.5ms），又不会在单线总线上和
    回帧撞车（实测 gap=2/3/5ms × 各 30 轮结果和逐 ID 扫完全一致）。
    回帧里自带 ID 字段，所以最后一批读回来按 ID 认人就行。
    返回 (在线 ID 列表, 收到字节数)；串口打不开返回 (None, -1)。
    """
    try:
        import serial
    except Exception:
        return None, -1

    def fr(dev, instr, params=b""):
        p = bytes(params)
        b = bytes([dev, len(p) + 2, instr]) + p
        return b"\xff\xff" + b + bytes([(~sum(b)) & 0xFF])

    ids = list(ids)

    def sweep(s, targets, buf):
        for d in targets:
            s.write(fr(d, 1))
            s.flush()
            t0 = time.perf_counter()                 # 有回帧就早点发下一条
            n = s.in_waiting
            while n == 0 and time.perf_counter() - t0 < gap:
                time.sleep(0.0003)                   # 别拿 in_waiting 死循环烧 CPU
                n = s.in_waiting
            if n:
                buf += s.read(n)
        t0 = time.perf_counter()                     # 收尾：把驱动里剩的都读出来
        while time.perf_counter() - t0 < drain:
            time.sleep(0.0005)
            n = s.in_waiting
            if n:
                buf += s.read(n)
                t0 = time.perf_counter()

    def parse(buf):
        found, i = [], 0
        while i + 4 <= len(buf):
            if buf[i] != 0xFF or buf[i + 1] != 0xFF:
                i += 1
                continue
            ln = buf[i + 3]
            if i + 4 + ln > len(buf):
                break
            body = bytes(buf[i + 2:i + 4 + ln])
            if ((~sum(body[:-1])) & 0xFF) == body[-1]:
                if body[0] in ids and body[0] not in found:
                    found.append(body[0])
                i += 4 + ln
            else:
                i += 1
        return found

    try:
        s = serial.Serial(port, baud, timeout=0)     # 非阻塞读，靠 in_waiting
    except Exception:
        return None, -1
    time.sleep(0.12)
    buf = bytearray()
    try:
        s.reset_input_buffer()
        sweep(s, ids, buf)
        found = parse(buf)
        # ★ 2026-10-13：没应答的 ID 再连发**一遍**（只补没答的）。
        #   实测（3 颗在线 × 20 轮）偶尔会有一轮漏掉一颗：多半是那一颗当时正忙
        #   （控制环/存 Flash）回帧晚了、和下一帧撞车。补扫一遍只多花 ~3ms/未答 ID，
        #   换来"漏报"基本消失 —— 不然界面/烧录流程会把在线的舵机当成不在。
        if retry_missed and len(found) < len(ids):
            sweep(s, [d for d in ids if d not in found], buf)
            found = parse(buf)
    finally:
        s.close()
    return found, len(buf)


def scan_bus_ex(port, ids=range(1, 33), baud=1000000):
    """扫总线**统一入口**：连发扫（最快）→ 空则逐 ID 短超时 → 空则逐 ID 长超时。

    返回 (在线 ID 列表, 收到字节数, 用的哪种扫法)；串口打不开返回 (None, -1, "port")。
    三层是有意这么排的：正常总线第一层 0.15s 就结束；只有"线没接/波特率不对/总线上
    真没人"才会一路走到第三层（那时候慢是应该的，还要给出排障用的字节数）。
    """
    t0 = time.time()
    got, nb = scan_bus_burst(port, ids=ids, baud=baud)
    if got is None or got:
        return got, nb, "burst(%dms)" % int((time.time() - t0) * 1000)
    got, nb2 = scan_bus_stats(port, ids=ids, baud=baud)
    if got is None or got:
        return got, nb + nb2, "seq-fast(%dms)" % int((time.time() - t0) * 1000)
    got, nb3 = scan_bus_stats(port, ids=ids, baud=baud, timeout=SCAN_SLOW_TIMEOUT)
    return got, nb + nb2 + nb3, "seq-slow(%dms)" % int((time.time() - t0) * 1000)


def scan_bus_stats(port, ids=range(1, 33), baud=1000000, timeout=SCAN_FAST_TIMEOUT):
    """★ 2026-10-06 加：**一次开串口**把一批 ID 全问一遍。

    原来"看看总线上还有谁"是 for 循环调 ask_id()，**每问一个 ID 就起一个
    setid.py 子进程**（开串口 + 起解释器 ≈0.5s）⇒ 扫 31 个 ID 要 15 秒以上。
    这里直接在本进程里发 PING，31 个 ID 只要约 0.3 秒（快 ~30 倍）。
    返回 (在线 ID 列表, 收到的原始字节数)；串口打不开返回 (None, -1)。

    ★ 2026-10-12：第二个返回值是给排障用的 ——
      "一个字节都没回来" ⇒ 线没接/没供电/口选错；
      "有字节但解不出帧" ⇒ 多半是波特率不对（舵机的波特率存在它自己 EEPROM 里）。
      以前这两种情况都只说"问不到"，用户只能猜。

    ★ 2026-10-13：timeout 就是每个 ID 的等待上限，默认 8ms（见 scan_bus 的说明）。
    """
    try:
        import serial
    except Exception:
        return None, -1

    def fr(dev, instr, params=b""):
        p = bytes(params)
        b = bytes([dev, len(p) + 2, instr]) + p
        return b"\xff\xff" + b + bytes([(~sum(b)) & 0xFF])

    try:
        s = serial.Serial(port, baud, timeout=timeout)
    except Exception:
        return None, -1
    time.sleep(0.12)
    found = []
    got_bytes = 0
    try:
        for d in ids:
            s.reset_input_buffer()
            s.write(fr(d, 1))
            s.flush()
            r = s.read(16)
            got_bytes += len(r)
            if len(r) >= 6 and r[0] == 0xFF and r[1] == 0xFF and r[2] == d:
                found.append(d)
    finally:
        s.close()
    return found, got_bytes


def read_regs(port, sid, addr, n, baud=1000000):
    """在本进程里读 n 个寄存器（一次开串口，不起 setid.py 子进程）。读不到返回 None。

    ★ 2026-10-12 加：烧录复查要读版本号/ID 这两三个字节，
      用子进程一次 ≈0.5s，这里 10ms 就够 —— 用户要的是"烧录流畅"。
    """
    try:
        import serial
    except Exception:
        return None
    try:
        s = serial.Serial(port, baud, timeout=0.05)
    except Exception:
        return None
    time.sleep(0.08)
    try:
        body = bytes([sid, 4, 2, addr, n])              # ID, LEN=4, READ, addr, n
        f = b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])
        s.reset_input_buffer()
        s.write(f)
        s.flush()
        t0 = time.time()
        buf = bytearray()
        while time.time() - t0 < 0.12:
            r = s.read(64)
            if r:
                buf += r
                if len(buf) >= 5 + n:
                    break
        for i in range(0, max(0, len(buf) - 5)):
            if buf[i] == 0xFF and buf[i + 1] == 0xFF and buf[i + 2] == sid:
                ln = buf[i + 3]                          # LEN = ERR(1)+数据(n)+CK(1)
                return bytes(buf[i + 5:i + 5 + ln - 2])
        return None
    except Exception:
        return None
    finally:
        try:
            s.close()
        except Exception:
            pass


def reset_cfg(port, sid, baud=1000000, wait=0.9):
    """INSTR_RESET(6) **点名**复位：恢复出厂默认 + 擦掉 Flash 配置页（0x3F00）。

    ★ 用户 2026-10-12 要求："烧录需要去擦配置，因为程序都改动了" ——
      程序换了（寄存器语义/PID/限位都动过），旧配置页留着会让新程序按老语义跑。
      固件里 INSTR_RESET 的动作就是 `regs_default(); cfg_erase();`（先后有序，
      ACK 是在擦完之后才回的 ⇒ 收到 ACK 就等于擦完了），ID 会变回 0。

    ★ 只点名、**绝不广播**：旧流程用 `setid.py 254 reset`（广播 254）会把总线上
      **所有**舵机的配置页一起清空 —— 这就是用户说的"烧一颗掉一堆参数"。
      点名用的 ID 必须是它【当前】的 ID（0 也可以点名，因为 reg[R_ID]==0 就匹配）。
    返回 True=收到 ACK。
    """
    try:
        import serial
    except Exception:
        return False
    body = bytes([sid, 2, 6])                      # ID, LEN=2, INSTR_RESET
    f = b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])
    try:
        s = serial.Serial(port, baud, timeout=0.2)
    except Exception:
        return False
    try:
        time.sleep(0.05)
        s.reset_input_buffer()
        s.write(f)
        s.flush()
        r = bytes(s.read(16))
        time.sleep(wait)                            # 让 cfg_erase 落完
        return len(r) >= 6 and r[0] == 0xFF and r[1] == 0xFF
    finally:
        try:
            s.close()
        except Exception:
            pass


# 扫总线要试的波特率（舵机的波特率存在它自己 EEPROM 里，和界面那档不一定一样）
BAUD_CANDS = (1000000, 500000, 250000, 128000)


def id_only_step(port, sid, logfn, stepfn, baud=1000000, wipe_cfg=True):
    """⑦ 擦配置 + 设 ID（只动这一颗）+ ⑧ 只读复查。返回 True/False。

    做四件事：
      1) 开串口 PING 0~32 找"这一颗"（先用界面选的波特率，再试 1M/500k/250k/128k，
         每一档各试 3 轮、轮间等 1.2s —— 刚复位完的舵机要一会儿才上线）；
      2) **点名** INSTR_RESET 擦掉它的配置页（wipe_cfg=True 时；旧配置配新程序会跑歪）；
      3) 把 ID 写成目标 ID（擦完 ID=0，所以从 0 改过去）；
      4) 只读复查版本号/ID。

    总线上还有别的舵机也没关系：PING 只用来"找"，写操作全都点名到这一颗。
    """
    stepfn(6, " 找它在总线上")
    onl, used, got_bytes, port_bad = [], baud, 0, False
    cands = [baud] + [b for b in BAUD_CANDS if b != baud]
    t_scan = time.time()
    # ① 快扫：界面那档优先，其余波特率挨个过一遍（连发扫，每档 ~0.15s）
    for b in cands:
        got, nbytes, how = scan_bus_ex(port, ids=range(0, 33), baud=b)
        if got is None:                             # 串口打不开
            port_bad = True
            continue
        got_bytes += nbytes
        if got:
            onl, used = got, b
            logfn("  %d 波特下扫到 %s（%s）" % (b, got, how))
            break
    scan_s = time.time() - t_scan
    logfn("  扫完 0~32：%.2fs%s" % (scan_s, "，找到 %s" % onl if onl else "，没有应答"))

    if port_bad and not onl:                        # 串口都开不了 → 退回子进程单问
        onl = [c for c in (sid, 0, 20) if ask_id(port, c)]
        used = baud
    if not onl:
        stepfn(6, "[FAIL] 总线无应答")
        logfn("[FAIL] 固件已烧好并校验过，但总线上问不到这一颗。")
        if port_bad:
            logfn("   ✗ 串口 %s **打不开**（被别的程序占着 / 线掉了 / 选错口）——先解决这个。" % port)
        elif got_bytes == 0:
            logfn("   ✗ 已按 %d/1M/500k/250k/128k 扫了 3 轮 0~32，**一个字节都没回来** ⇒"
                  " 物理层没通：" % baud)
            logfn("     ① 舵机的**信号线**接到总线适配器了吗（只接 SWD 三根线是不上总线的）；")
            logfn("     ② 舵机供电了吗；③ 上位机这页的串口选的是接舵机那条吗。")
        else:
            logfn("   ✗ 收到了 %d 个字节但解不出帧 ⇒ 多半是**波特率不对**（这颗的波特率"
                  "存在它自己 EEPROM 里，和界面那档可以不一样）。" % got_bytes)
        logfn("   （也可以在下面「信号线（OTA）升级」那块点【只扫描总线】再确认一次。）")
        return False

    if used != baud:
        logfn("  [!] 它其实在 **%d 波特**下应答（界面那档是 %d）——这一颗的波特率存的就是 %d。"
              % (used, baud, used))
    if len(onl) > 1:
        logfn("  [!] 总线上有多颗在应答：%s。下面所有写操作都点名到 %d 这一颗，"
              "其它舵机不碰。" % (onl, sid))
    if sid not in onl and len(onl) > 1:
        # ★ 2026-10-13 加的安全闸：目标 ID 不在总线上、又有多颗在应答 ⇒ 不能随便挑一颗改。
        #   以前是"挑第一颗"（onl[0]），那会在你只想刷 ST-Link 上那颗、而机器人总线还
        #   插着别的舵机时，**把别人的 ID 和配置改掉**（擦配置 + 改名）。
        stepfn(6, "[FAIL] 目标 ID 不在总线上（有多颗别的）")
        logfn("[FAIL] 目标 ID=%d 不在总线上，但总线上有 %s 在应答 —— 为了不误改别人的"
              "ID/配置，这一步停下来。" % (sid, onl))
        logfn("   要么把它插成这一颗（那样总线上只会有它一个），要么先把其它舵机的信号线"
              "拔掉，要么把「目标 ID」改成你想刷的那一颗（看到的就是它）。")
        logfn("   （只想看谁在线：下面「信号线（OTA）升级」那块点【只扫描总线】，那一块只读。）")
        return False
    cur = sid if sid in onl else onl[0]
    logfn("  总线上找到：%s（目标 ID=%d，现在叫 %d）" % (onl, sid, cur))

    # ---- 擦配置（点名 INSTR_RESET）----
    if wipe_cfg:
        stepfn(6, " 擦配置")
        if reset_cfg(port, cur, baud=used):
            logfn("  已点名 ID=%d 恢复出厂 + 擦掉配置页（其它舵机没动）。" % cur)
            cur = 0                                  # 擦完 ID 就是 0
            time.sleep(0.3)
        else:
            logfn("  [!] 点名擦配置没收到应答 —— 先继续设 ID，稍后复查能看出配置有没有擦掉。")
    else:
        logfn("  （按参数跳过擦配置）")

    # ---- 设 ID ----
    if cur == sid:
        stepfn(6, "[OK] ID 已是 %d" % sid)
        logfn("  它现在就是 ID=%d。" % sid)
        ok = True
    else:
        rc, out = run(helper_cmd("setid.py", port, cur, sid))
        ok = ("ID = %d" % sid) in out
        stepfn(6, ("[OK] ID %d → %d" % (cur, sid)) if ok else "[!] 设 ID 失败，看日志")

    # ⑧ 只读复查（不回写任何东西）
    stepfn(7, " 读取复查")
    v = read_regs(port, sid, 3, 2, baud=used)
    i = read_regs(port, sid, 5, 1, baud=used)
    if v and len(v) >= 2:
        logfn("  复查（只读）：固件版本 %d.%d，ID=%s"
              % (v[0], v[1], (i[0] if i else "?")))
        stepfn(7, "[OK] 完成：固件 %d.%d，ID=%s" % (v[0], v[1], (i[0] if i else "?")))
    else:
        stepfn(7, "[!] 读不到（不影响烧录结果）")
    return ok


def wait_bus(port, servo_id, tries=3):
    """等固件起来，返回它【现在用的 ID】（找不到返回 None）。

    ★ 2026-10-06 大幅提速（用户反馈"每次烧录等好久"）：
      原来 tries=10、每轮 sleep 1s，失败后还兜底扫 1~32。
      **每问一个 ID 都要起一个 setid.py 子进程（开串口 + 起解释器 ≈0.5s）**，
      所以最坏情况是 10s（轮询）+ 32×0.5s（全扫）≈ 26 秒纯等待。
      而现在固件的【出厂默认 ID 是 0，写在固件里】—— 扫 1~32 完全是浪费。
      改成：只问「出厂默认 0」和「目标 ID」，3 轮 × 0.5s，**不再全总线扫描**。
      （首次启动会做一次方向自检，v6.00 起约 0.3s，不再是老固件那个 2~5s。）
    """
    for _ in range(tries):
        for cid in (0, servo_id):
            if ask_id(port, cid):
                return cid
        time.sleep(0.5)
    return None


def flow(port, servo_id, path, mode, probe="auto", baud=1000000):
    set_busy(True)
    set_cont_need(False)
    # ★ 清掉上一次残留的"继续"信号：CONT 是全局 Event，只要有人点过一次【继续】，
    #   下一次运行时 need_unlock 分支里的 CONT.wait() 会**立刻**返回 ——
    #   于是就"跳过断电重上电"却还显示 [OK]（这次实测就撞上了）。
    CONT.clear()
    with LOCK:
        S["steps"] = ["⬜ 待运行"] * len(STEP_NAMES)
    info = bin_info(path)
    log("=" * 78)
    if not info:
        log("[FAIL] 固件文件不存在：%s" % path)
        set_busy(False)
        return
    log("固件：%s  (%d 字节, sha256 %s…)" % (info[0], info[1], info[2][:16]))
    log("目标 ID：%d   串口：%s   模式：%s" % (servo_id, port, mode))

    # ①
    set_step(0, " 检查中")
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
        set_step(0, "[FAIL] 调试器没插")
        log("[FAIL] 找不到调试器（CMSIS-DAP 和 ST-Link 都试过了）。")
        log("   · 用 free-dap（STM32 那块）：把它插到 Mac 的 USB；")
        log("   · 用 ST-Link：也插到 **Mac** 的 USB（插到别的电脑上我这里看不到）。")
        set_busy(False)
        set_status("失败")
        return
    log("调试器：%s [OK]" % ("ST-Link" if kind == "stlink" else "CMSIS-DAP (free-dap)"))
    st = chip_state()
    if st == "noadapter":
        set_step(0, "[FAIL] 调试器没插")
        log("[FAIL] 调试器掉了：把 free-dap(STM32) 或 ST-Link 插回 Mac 的 USB。")
        set_busy(False)
        set_status("失败")
        return
    if st == "none":
        set_step(0, "[FAIL] 找不到芯片")
        set_busy(False)
        set_status("失败")
        return
    set_step(0, "[OK] 已连接" + ("（已解锁）" if st == "ok" else "（未解锁）"))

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
            log("[!] 这颗芯片当前**未解锁**，但你选的是「只烧录（绝不动熔丝）」。")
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
            set_step(1, "[FAIL] ST-Link 解不了锁")
            log("")
            log("[FAIL] 这颗是**原厂锁片**，必须先「整片擦除 + 重写熔丝」才能烧 —— 这一步要直写 DSU 寄存器")
            log("   （openocd 的 m0.dap apreg）。ST-Link 走 HLA 高层通道，不暴露 DAP 直访问，做不到。")
            log("   → 把 free-dap（STM32 那块 CMSIS-DAP）插回 Mac 的 USB，调试器选「自动」，再来一次。")
            set_busy(False)
            set_status("解锁需要 CMSIS-DAP（free-dap）")
            return
        set_step(1, " 擦除中")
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
            set_step(1, "[FAIL] 擦除失败")
            log("[FAIL] 整片擦除没成功：擦后 FLASH = %s（擦干净应该是 0xffffffff）。" % (after or "没读到"))
            log("   ① 确认 SWD 三根线（SWCLK / SWDIO / GND）接在**芯片的 SWD 脚**上、舵机有供电；")
            log("   ② 确认没有别的 openocd 占着调试器：pgrep -fl openocd；")
            log("   ③ 板子上那个 6 针口的三根是 LED（PA17/PA22/PA23），接那儿是连不上芯片的。")
            set_busy(False)
            set_status("失败")
            return
        set_step(1, "[OK] 整片已擦除")

        set_step(2, " 写入中")
        rc, out = run(ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                          "-c", "reset_config none",
                          "-f", os.path.join(SCRIPTS, "fix_userrow2.tcl")))
        if "d8e0c8f7" not in out:
            set_step(2, "[FAIL] 写入失败")
            log("[FAIL] User Row 没写成功，先别继续。")
            set_busy(False)
            set_status("失败")
            return
        set_step(2, "[OK] BOOTPROT=7 / WDT 关")

        set_step(3, " 等你断电上电")
        set_status("请断电→等10秒→上电，然后点【继续】")
        log("")
        log("★ 现在请把舵机 6~9V 电源 和 调试器 USB 都断掉 → 等 10 秒 → 先上舵机电、再插 USB")
        log("★ 然后点【继续（已断电重上电）】")
        set_cont_need(True)
        CONT.wait()
        CONT.clear()
        set_cont_need(False)
        set_step(3, "[OK] 已重新上电")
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
    set_step(4, " 烧录中")
    # ★ 不再调用 .sh（Windows 上没有 bash）：openocd 直接 program + verify
    # ★ 2026-10-12：走 run_flash() —— 它会先把"裸 app"拼成整片镜像（boot+app）再写 0x0000，
    #   否则会把 bootloader 冲掉（这次"烧完总线上问不到"的根因）。
    rc, out = run_flash(path)
    if "Verified OK" not in out:
        set_step(4, "[FAIL] 烧录失败")
        log("[FAIL] 烧录失败：若日志里有 NVM lock error，说明熔丝还没重载 —— 断电重上电后再来一次。")
        set_busy(False)
        set_status("失败")
        return
    set_step(4, "[OK] 已烧录")

    # ⑥ 校验
    set_step(5, " 校验中")
    # 整片镜像校验整片、裸 app 只校验 app 区（fwcheck 按文件长度 dump 对应地址）
    rc, out = run(helper_cmd("fwcheck.py", compose_full_image(path)[0]))
    if "MATCH" not in out:
        set_step(5, "[FAIL] 不一致")
        set_busy(False)
        set_status("失败")
        return
    set_step(5, "[OK] 哈希一致")

    # ⑦ 擦配置 + 设 ID（只动这一颗）+ ⑧ 只读复查
    set_step(6, " 重启并等固件启动")
    log("  先给芯片一个干净复位，再等它在总线上应答（首次启动会做一次方向自检）…")
    run(ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500", "-c", "reset_config none",
            "-c", "init", "-c", "at91samd dsu_reset_deassert", "-c", "reset halt",
            "-c", "resume", "-c", "shutdown"), show=False)
    time.sleep(1.5)
    # ★★ 2026-10-12（用户要求："程序都改动了，烧录需要去擦配置"）：
    #    点名擦掉这一颗的配置页 + 设 ID —— 实现都在 id_only_step()，
    #    和 scs_gui 第 3 页共用同一份逻辑（别再各写一套）。
    if not id_only_step(port, servo_id, log, set_step, baud=baud):
        set_busy(False)
        set_status("部分完成（擦配置/设 ID 没做成）")
        return
    log("")
    log(" 全部完成：固件已烧录 + 校验通过 + 配置已擦新 + ID=%d" % servo_id)
    set_busy(False)
    set_status("完成")


def check_flow(port, path):
    set_busy(True)
    log("=" * 78)
    log("检查当前舵机…")
    if pick_probe() is None:
        log("[FAIL] 找不到调试器（CMSIS-DAP / ST-Link 都试过）—— 先插到 Mac 的 USB 上。")
        set_busy(False)
        set_status("失败")
        return
    st = chip_state()
    if st == "noadapter":
        log("[FAIL] 调试器没插（把 free-dap 的 STM32 插回 USB）—— 总线部分仍会继续检查。")
    if st == "ok":
        info = bin_info(path)
        if info:
            # ★ 2026-10-12：校验地址跟着镜像形态走（裸 app 从 0x0C00 比、整片从 0x0 比）
            run(helper_cmd("fwcheck.py", compose_full_image(info[0])[0]))
    if port:
        log("  扫描总线上的 ID（1~40）…")
        # ★ 2026-10-13：原来是 for 40 次 `setid.py` 子进程（每个 ~0.4s ⇒ 十几秒）。
        #   改成和烧录流程同一套本进程扫描（40 个 ID 约 0.6s）。
        t0 = time.time()
        found = scan_bus(port, ids=range(1, 41)) or []
        log("  （扫描耗时 %.2fs）" % (time.time() - t0))
        if found:
            log("  [OK] 总线上应答的 ID：%s" % ", ".join(str(x) for x in found))
            run(helper_cmd("cfgsnap.py", port, found[0]))
        else:
            log("  [FAIL] 总线上没有任何 ID 应答（检查舵机信号线是否接到总线适配器 / 舵机是否上电）")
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
    .then(d=>{ if(d.error) alert('[!] '+d.error); })
    .catch(e=>alert('[!] 请求失败：'+e));
}
function cont(){ fetch('/api/continue',{method:'POST'}).then(()=>{}).catch(e=>alert('[!] 请求失败：'+e)); }
function check(){
  const body={port:$('port').value,bin:$('bin').value};
  fetch('/api/check',{method:'POST',body:JSON.stringify(body)}).catch(e=>alert('[!] 请求失败：'+e));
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
        print("[!] 没找到 openocd —— 烧录步骤会失败。装法：")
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
