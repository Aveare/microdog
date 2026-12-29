#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞特 SCS 舵机调试上位机（Mac 本地跑，图形界面）

功能：
  * 选串口 / 连接（默认 500000）
  * PING / 读 ID
  * 实时显示"当前位置"（0~4095）+ 进度条
  * 目标位置滑条 + 发送；扭矩开/关；最大力矩；速度/加速度
  * ★ 力控（v5.47+）：模式切换（位置/轮速/力矩）、力矩模式目标电流 mA、
    重力前馈、碰撞标志与阈值、估计电流实时显示
  * 常用寄存器表格：读 / 写 / 一键读全部
  * 下面有原始收发日志

 界面分两页（ttk.Notebook）：
   【单舵机调试】= 上面那些，一次专心调一颗。
   【总线总览】  = 扫出当前总线上所有舵机，每颗一行：基础读数 +
                   位置进度条 + 目标位置滑条（可"拖动即发送"）。
                   多关节装配时用这一页一起看/一起摆。

★ 这个界面【不再管烧录/编译】了（原来那条"烧录固件 / 只编译 / 批量烧录"工具条已删除）：
  烧录请用单独的烧录上位机 `~/flash_gui.py`（本地仓库里是 tools/mac_flash_gui.py）。
  两个界面都能刷固件只会互相踩，
  而且串口和 SWD 是互斥的。这里只做总线调试 + 力控。

★ 模式切换的两条硬规则（固件 v5.48 起有保护，但仍要知道）：
  ① 位置模式和力矩模式【共用 42-43】，但一个是"目标位置"、一个是"目标电流 mA"。
     固件会"切完模式先滑行，直到收到对应目标值"——所以本界面切模式时会【顺手把目标写过去】，
     不让关节悬在那里没力。切完一定要写目标（否则 status 报 0x3C）。
  ② 力矩模式下空载会一直加速到反电动势等于电源电压（真舵机也一样），
     测的时候手里握住轴，或者先把"力矩软限速"(126) 调低。

运行：  python3 mac_scs_gui.py
        ★ 必须用【自带 Tcl/Tk 8.6 的解释器】——本机是 python.org 的 Python 3.14
          （登录 shell 里 `which python3` 指向 /Library/Frameworks/Python.framework/...）。
          系统自带的 /usr/bin/python3 只有 Tk 8.5，在 macOS 26 上会直接报
          "macOS 26 (2601) or later required, have instead 16 (1601) !" 而开不出窗口。
"""

import threading
import time
import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox
import glob
import random
import os
import queue
import subprocess
import sys

import serial


def app_dir():
    """程序所在目录（说明书 / 固件 / 助手脚本都在这儿）。

    * 脚本模式 → 本文件所在目录
    * PyInstaller 打包后 → 解包目录里的 tools/（打包时 --add-data 放进去的），
      否则退回 exe 所在目录。
    """
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None)
        if base:
            t = os.path.join(base, "tools")
            if os.path.isdir(t):
                return t
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _default_bin():
    d = app_dir()
    for p in (os.path.join(d, "ours.bin"),
              os.path.join(os.path.dirname(d), "ours.bin"),
              os.path.join(os.path.expanduser("~"), "ours.bin")):
        if os.path.isfile(p):
            return p
    return os.path.join(os.path.expanduser("~"), "ours.bin")


# ★ 第三页（烧录）：直接复用同目录下 flash_gui.py 里那套烧录逻辑
#   （解锁/擦除、ST-Link vs CMSIS-DAP、写熔丝、设 ID、写配置…），不复制一遍代码。
#   拿不到就只是把烧录页禁用掉，不影响前两页。
try:
    import flash_gui as fg
except Exception as _e:                 # noqa: BLE001
    fg = None
    _FG_ERR = _e
else:
    _FG_ERR = None

REGS = [
    # ================= 身份 / 通信 =================
    ("版本低", 3, 1, "固件版本低位"),
    ("版本高", 4, 1, "固件版本高位（版本号 = 高位.低位，例 reg3=5 reg4=55 → v5.55）"),
    ("ID", 5, 1, "写后断电仍保留"),
    ("波特率码", 6, 1, "0=1M 1=500k 2=250k 3=128k"),
    ("回读延时", 7, 1, "写命令后延迟应答；0=默认（当前固件只存着，未参与逻辑）"),
    ("应答开关", 8, 1, "1=写命令回 ACK；0=不回"),
    ("锁", 48, 1, "1=配置只读（写前先写 0）"),
    # ================= 限位 / 保护 =================
    ("角度下限", 9, 2, "默认 540（实测可用下限）"),
    ("角度上限", 11, 2, "默认 3800"),
    ("过温阈值", 13, 1, "0=关（默认）；板载温度传感器不可信，建议保持 0"),
    ("过压阈值", 14, 1, "0.1V"),
    ("欠压阈值", 15, 1, "0.1V"),
    ("最大力矩", 16, 2, "0-1000"),
    # ================= 控制环 =================
    ("P", 21, 1, "出厂 20（位置→速度增益）"),
    ("D", 22, 1, "出厂 8"),
    ("I", 23, 1, "出厂 0"),
    ("最小启动力", 24, 1, "0=不用"),
    ("正转死区", 26, 1, "counts"),
    ("反转死区", 27, 1, "counts"),
    ("方向开关", 29, 1, "0/1：把位置方向整个反过来（机械装反了用；掉电保存）"),
    ("速度阻尼", 37, 1, "0=默认 80（固件 DAMP_K；2026-09-27 从 150 降到 80，中速更顺）。RAM 旋钮，掉电不保存"),
    ("临近目标限速", 39, 1, "0=默认2；0xFF=关。RAM 旋钮"),
    ("规划减速", 71, 1, "0=默认8；0xFF=关。RAM 旋钮"),
    ("模式", 33, 1, "0=位置伺服 1=轮模式 3=力矩模式"),
    ("扭矩使能", 40, 1, "1=开 0=松力"),
    ("加速度", 41, 1, "0=最快"),
    ("目标位置", 42, 2, "模式0=目标位置0-4095；模式3=目标电流mA(带符号)"),
    ("目标时间", 44, 2, "ms，0=不限"),
    ("目标速度", 46, 2, "counts/s，0=不限"),
    # ============ 上电 / 总线 / 行程（★ 这次补上的那批） ============
    ("★上电目标位置", 73, 2, "★上电就走到这里；0xFFFF(65535)=保持当前位置（默认：不归中、不动）"),
    ("方向自检结果", 75, 1, "1=正 2=反 0=还没测过（固件首次上电自己推一次后写回，掉电保存）"),
    ("★总线驱动模式", 76, 1, "★1=平时高阻（多机总线必需） 0=一直推挽驱动（单机）"),
    ("位置重映射", 82, 1, "1=把 83-86 的窗口拉伸到 0..4095；0=直接用电位器 counts（默认）"),
    ("行程窗口低", 83, 2, "配合 82=1 用；0xFFFF=改用角度下限 9-10"),
    ("行程窗口高", 85, 2, "配合 82=1 用；0xFFFF=改用角度上限 11-12"),
    ("PWM频率档", 87, 1, "0=20kHz(默认) 1=26.7kHz 2=40kHz 3=16kHz（有滋滋声就试 2）"),
    ("换向消隐拍数", 88, 1, "0=默认15拍；0xFF=关掉消隐（实测 0xFF 过冲更小，A/B 用）"),
    ("刹车联锁", 89, 1, "0=关（默认）1=开"),
    ("消隐触发阈值", 105, 1, "上一拍占空比≥它才做换向消隐；0=默认60(≈20%)，0xFF=永远消隐"),
    ("ADC普查通道", 108, 1, "调试：把电位器 ADC 换成别的 MUXPOS；0xFF=关（默认）"),
    # ================= 运行读数（只读） =================
    ("当前位置", 56, 2, "0-4095"),
    ("当前速度", 58, 2, "0-1000（和 46 同尺度）"),
    ("当前负载", 60, 2, "0-200 = 0-2A（由电流估计器写）"),
    ("电压", 62, 1, "0.1V（9V 读 90）"),
    ("温度", 63, 1, "只作趋势看：板载传感器无校准、噪声大"),
    ("移动标志", 66, 1, "1=正在动"),
    ("当前电流", 69, 2, "0-200=0-2A（由电流估计器写）"),
    # ================= 力控（v5.47+） =================
    ("原始电流×8", 112, 2, "调试：低噪声原始读数×8（≠估计电流，本机无真电流采样）"),
    ("施加占空比", 114, 2, "只读 0~300 = 0~100%，用来看有没有在出力"),
    ("估计电流", 121, 2, "★力控核心：带符号 mA，I=(V·duty−Ke·ω)/R（另镜像到 64-65）"),
    ("估计电流(镜像)", 64, 2, "和 121-122 同一份：为了【一条 SYNC_READ addr=56 len=12】读全"),
    ("碰撞标志", 123, 1, "bit0=正在顶 bit1=方向 bit2=锁存（写 0 全清；另镜像到 67）"),
    ("碰撞(镜像)", 67, 1, "和 123 同一份：为了同步读一次读全（写 0 也能清）"),
    ("碰撞阈值", 124, 1, "counts，0=默认30(≈2.4°)"),
    ("碰撞窗口", 125, 1, "个 4.3ms 窗口，0=默认12(≈52ms)"),
    ("力矩软限速", 126, 1, "×100 counts/s，0=默认3200，0xFF=不限（空载会飞，慎用）"),
    ("重力前馈", 127, 1, "带符号占空比 %，−100..100；稳态表现为【位置偏移】不是恒力"),
    # ================= 调参旋钮（RAM，掉电不保存；固件注释里有实测数据） =================
    ("刹车段阻尼", 90, 1, "规划停住时切过去的阻尼；0=默认32，0xFF=关掉这个增强"),
    ("刹车段阈值", 91, 1, "规划速度低于它就进【刹车段】；0=默认128 ≈1250 counts/s"),
    ("速度观测器α", 92, 1, "×256；0=关（默认）；建议 77 ≈0.30"),
    ("速度观测器β", 93, 1, "×256；0=默认6（≈0.023）"),
    ("追踪缓冲开关", 94, 1, "≠0 = 开追踪缓冲（会占 RAM，默认关）"),
    ("起步踢力拍数", 97, 1, "0=默认12；主机给了速度/时间（受控走位）就不踢"),
    ("保持判定拍数", 98, 1, "位置不动几拍才进【保持】；0=默认6，0xFF=很晚才进"),
    ("保持触发门槛", 99, 1, "counts；0=默认12"),
    # ================= 状态 LED（v5.49+） =================
    ("LED 效果", 119, 1, "0原厂计数器 1常亮 2常灭 3心跳 4碰撞指示 5总线活动 6点名双闪 7故障指示 8流水灯"),
    ("LED 掩码", 107, 1, "bit0=PA17 bit1=PA22 bit2=PA23；0 或 >7 都按【三颗都用】"),
    ("LED 调试钩子", 104, 1, "bit0=1(默认) 调试器置着 C_DEBUGEN 时灭灯（只插 USB 的 ST-Link 检测不到）"),
    ("LED 状态(只读)", 100, 1, "低4位=DHCSR(bit0 调试中/bit1 暂停)，高4位=实际亮的灯(bit4/5/6)"),
]


class Bus:
    def __init__(self):
        self.ser = None
        self.lock = threading.Lock()

    def open(self, port, baud):
        self.ser = serial.Serial(port, baud, timeout=0.05)
        time.sleep(0.1)

    def close(self):
        if self.ser:
            self.ser.close()
            self.ser = None

    @staticmethod
    def ck(b):
        return (~sum(b)) & 0xFF

    def frame(self, dev, instr, params=b""):
        body = bytes([dev & 0xFF, len(params) + 2, instr]) + params
        return b"\xff\xff" + body + bytes([self.ck(body)])

    @staticmethod
    def frame_ok(buf, dev):
        """帧里是否已经收到一条完整且校验正确的回复"""
        for i in range(0, max(0, len(buf) - 3)):
            if buf[i] == 0xFF and buf[i + 1] == 0xFF and buf[i + 2] == dev:
                ln = buf[i + 3]
                if len(buf) < i + 4 + ln:
                    return False
                body = buf[i + 2:i + 4 + ln]
                return (~sum(body[:-1])) & 0xFF == body[-1]
        return False

    def talk(self, f, n=64, wait=0.06, retries=3):
        """发一条命令并等一条完整回帧；没等到就自动重发（最多 retries 次）。
        这就是之前"有时候发送没反应"的根治办法：不再固定 sleep 一下就读。"""
        if not self.ser:
            return b""
        dev = f[2] if len(f) > 2 else 0
        for attempt in range(retries):
            try:
                with self.lock:
                    if not self.ser:            # 中途被【断开】了
                        return b""
                    self.ser.reset_input_buffer()
                    self.ser.write(f)
                    self.ser.flush()
                    t0 = time.time()
                    limit = wait if attempt == 0 else wait * 1.6
                    buf = bytearray()
                    while time.time() - t0 < limit:
                        r = self.ser.read(256)
                        if r:
                            buf += r
                            if self.frame_ok(buf, dev):
                                return bytes(buf)
                    if buf:
                        return bytes(buf)
            except Exception:
                return b""              # 串口被拔/被关（Errno 9 之类）→ 当没收到，别把线程炸掉
            time.sleep(0.012)          # 两次重试之间给总线一点空隙
        return b""

    def read(self, dev, addr, n, wait=0.03, retries=2):
        # 实时刷新用短等待（500k 下一帧往返 <3ms，30ms 足够），失败才重试
        # ★ 扫总线时用更短的 wait/retries（地址上大概率没人应答，等它就是白等）：
        #   40 个 ID 从 ~4s 降到 ~1s。
        r = self.talk(self.frame(dev, 2, bytes([addr, n])), wait=wait, retries=retries)
        for i in range(0, max(0, len(r) - 5)):
            if r[i] == 0xFF and r[i + 1] == 0xFF and r[i + 2] == dev:
                ln = r[i + 3]
                # 回复帧是 FF FF ID LEN ERR DATA... CK，
                # LEN = ERR(1) + 数据(n) + CK(1) ⇒ 真正数据长度 = LEN - 2
                data = r[i + 5:i + 5 + ln - 2]
                if data:
                    return bytes(data)
        return None

    def write(self, dev, addr, data):
        return self.talk(self.frame(dev, 3, bytes([addr]) + bytes(data)))

    def send_raw(self, f, wait=0.002):
        """只发不等回包（广播 / SYNC 指令本来就不回 ACK）：发完给总线一小段时间就返回。"""
        if not self.ser:
            return 0
        try:
            with self.lock:
                if not self.ser:
                    return 0
                self.ser.reset_input_buffer()
                n = self.ser.write(f)
                self.ser.flush()
        except Exception:
            return 0
        time.sleep(wait)
        return n

    def sync_write(self, per_id_data, addr=42):
        """SYNC WRITE(0x83)：一条帧同时给多颗舵机写【同一个地址、同样长度】。

        per_id_data = [(id, b"...n 字节..."), ...]
        帧格式（和飞特文档一致，也和 tools/mac_syncmove.py 里实测过的一致）：
          FF FF FE <len+2> 83 <addr> <n> [id d0..dn-1] [id d0..dn-1] ... <ck>
        """
        if not per_id_data:
            return 0
        ln = len(per_id_data[0][1])
        params = bytes([addr, ln])
        for sid, d in per_id_data:
            params += bytes([sid]) + bytes(d)[:ln]
        return self.send_raw(self.frame(0xFE, 0x83, params))


class Sender(threading.Thread):
    """拖动时的发送队列：主线程只登记"最新目标"，串口 I/O 全丢到这里做。

    为什么要它：原来滑条回调里直接读/写串口，遇上不回 ACK 就得重试，
    主线程被卡 100~200ms 一次 —— 表现就是"滑条不跟手"。
    现在同一个 key 只保留最后一个任务（天然合并），每 period 秒发一次最新值。
    """

    def __init__(self, period=0.03):
        super().__init__(daemon=True)
        self.period = period
        self.jobs = {}
        self.lock = threading.Lock()
        self._stop = False

    def post(self, key, fn):
        with self.lock:
            self.jobs[key] = fn

    def run(self):
        while not self._stop:
            with self.lock:
                jobs = list(self.jobs.values())
                self.jobs.clear()
            for fn in jobs:
                try:
                    fn()
                except Exception:
                    pass
            time.sleep(self.period)


class App:
    LED_MODES = ["0 原厂计数器（开机默认）", "1 常亮", "2 常灭（关闭）", "3 心跳",
                 "4 碰撞指示", "5 总线活动", "6 点名双闪", "7 故障指示", "8 流水灯"]

    def __init__(self, root):
        self.root = root
        self.bus = Bus()
        self.polling = False
        self.ov_polling = False
        self.ov_thread = None
        self.rows = {}
        self.mode_cache = {}          # sid -> (模式, 时间戳)：拖动时用它判断"能不能发位置"
        self._demo_job = None
        self.sender = Sender()        # 拖动/同步发送都走它，别在主线程里碰串口
        self.sender.start()
        root.title("飞特 SCS 舵机调试上位机")
        root.geometry("1000x940")

        # 连接工具条放在【两页之上】—— 串口/波特率/连接/PING 是全局的，
        # 这样在第 2 页也能直接连，不用先切回第 1 页。
        topbar = ttk.Frame(root)
        topbar.pack(fill=tk.X)
        nb = ttk.Notebook(root)
        nb.pack(fill=tk.BOTH, expand=True)
        self.tab1 = ttk.Frame(nb)
        self.tab2 = ttk.Frame(nb)
        self.tab3 = ttk.Frame(nb)
        nb.add(self.tab1, text="   单舵机调试   ")
        nb.add(self.tab2, text="   总线总览（所有舵机）   ")
        nb.add(self.tab3, text="   烧录固件   ")
        nb.bind("<<NotebookTabChanged>>", self._on_tab_change)
        self.nb = nb
        host = self.tab1                # ← 原来那些控件全是挂在 root 上的，现在挂到第 1 页

        top = ttk.Frame(topbar, padding=6)
        top.pack(fill=tk.X)
        ttk.Label(top, text="串口").pack(side=tk.LEFT)
        self.cb_port = ttk.Combobox(top, values=self.ports(), width=28)
        self.cb_port.pack(side=tk.LEFT, padx=4)
        if self.cb_port["values"]:
            self.cb_port.current(0)
        ttk.Label(top, text="波特率").pack(side=tk.LEFT)
        # 注意：这条总线上的 USB-TTL 实测只按 1 Mbps 发（改别的设置它不认），
        # 所以这一栏实际只有"和固件一致"才有意义 —— 固件默认 1 Mbps。
        self.cb_baud = ttk.Combobox(top, values=["1000000", "500000", "250000", "115200"], width=9)
        self.cb_baud.current(0)
        self.cb_baud.pack(side=tk.LEFT, padx=4)
        self.btn_conn = ttk.Button(top, text="连接", command=self.toggle)
        self.btn_conn.pack(side=tk.LEFT, padx=6)
        ttk.Label(top, text="ID").pack(side=tk.LEFT)
        self.e_id = ttk.Entry(top, width=5)
        self.e_id.insert(0, "20")
        self.e_id.pack(side=tk.LEFT, padx=4)
        ttk.Button(top, text="PING", command=self.ping).pack(side=tk.LEFT)
        # ★ 说明书就放在这个脚本旁边（舵机使用说明书.html / .md），一键打开
        ttk.Button(top, text="📖 说明书", command=self.open_manual).pack(side=tk.RIGHT)
        # ★ 这一行原来还有"烧录固件(编译+烧) / 固件下拉 / 浏览…"和下面一整条
        #   "① 只编译 ② 烧录 ours.bin 批量次数 间隔" 工具条 —— 已经全部删掉。
        #   烧录/编译改由【单独的烧录上位机】负责（~/flash_gui.py），
        #   这个界面只做总线调试和力控，避免两个地方都能刷固件、互相踩。

        mid = ttk.LabelFrame(host, text="运行", padding=6)
        mid.pack(fill=tk.X, padx=6, pady=4)
        self.lbl_pos = ttk.Label(mid, text="当前位置: ----", font=("Menlo", 16))
        self.lbl_pos.pack(anchor="w")
        self.bar = ttk.Progressbar(mid, length=700, maximum=4095)
        self.bar.pack(fill=tk.X, pady=4)
        self.lbl_goal2 = ttk.Label(mid, text="负载 --  温度 --  移动 --")
        self.lbl_goal2.pack(anchor="w")
        r = ttk.Frame(mid)
        r.pack(fill=tk.X)
        ttk.Label(r, text="目标位置").pack(side=tk.LEFT)
        self.scale = ttk.Scale(r, from_=0, to=4095, length=520, command=self.on_slide)
        self.scale.pack(side=tk.LEFT, padx=6)
        self.lbl_goal = ttk.Label(r, text="2048", width=6)
        self.lbl_goal.pack(side=tk.LEFT)
        # ★ set() 会立刻回调 on_slide，所以必须【先建 lbl_goal 再 set】——
        #   原来顺序反了，每次启动都会抛一次 AttributeError
        #   （Tk 会把回调里的异常打到 stderr 吞掉，界面上看不出来，但日志很脏）。
        self.scale.set(2048)
        ttk.Button(r, text="发送", command=self.send_goal).pack(side=tk.LEFT, padx=4)
        # 速度 / 加速度：用编辑框（回车即生效）
        r1b = ttk.Frame(mid); r1b.pack(fill=tk.X, pady=2)
        ttk.Label(r1b, text="目标速度").pack(side=tk.LEFT)
        self.e_sp = ttk.Entry(r1b, width=8)
        self.e_sp.insert(0, "0"); self.e_sp.pack(side=tk.LEFT, padx=4)
        ttk.Label(r1b, text="counts/s（0=不限速）").pack(side=tk.LEFT)
        ttk.Label(r1b, text="    加速度").pack(side=tk.LEFT)
        self.e_ac = ttk.Entry(r1b, width=6)
        self.e_ac.insert(0, "0"); self.e_ac.pack(side=tk.LEFT, padx=4)
        ttk.Label(r1b, text="（0=最快，越大越柔和）").pack(side=tk.LEFT)
        self.var_autosend = tk.BooleanVar(value=True)
        ttk.Checkbutton(r1b, text="拖动即发送", variable=self.var_autosend).pack(side=tk.LEFT, padx=12)
        # ---- 角度标定：两个快捷按钮 + 两个可改的数（0° 在哪、180° 对应多少 counts）
        #      用法：先在轴上画记号 → 点【→ 0°】→ 再点【→ 180°】→ 量实际转过的角度 θ；
        #      真刻度 = θ / (180°对应的 counts) × 180 / 4096
        #      ★ 固件默认【关】位置重映射（82=0）：位置 = 电位器 counts，0..4095 ↔ 360°，
        #        和飞特同刻度 ⇒ 1 count ≈ 0.0879°（180° ≈ 2048 counts）。
        #        （这里以前写的是"默认开 82=1、整段 286.6°"—— 那是过时注释，固件默认早改回 0 了。）
        #        标定只是为了对付"机械零点和电位器零点不重合"：先把轴摆到你要的 0°，
        #        把那个位置的 counts 填进"0° ="，再摆到 180° 填进 180° 的 counts。
        r3 = ttk.Frame(mid)
        r3.pack(fill=tk.X, pady=2)
        ttk.Label(r3, text="角度标定：").pack(side=tk.LEFT)
        ttk.Button(r3, text="→ 0°", command=lambda: self.send_cal(0.0)).pack(side=tk.LEFT, padx=2)
        ttk.Button(r3, text="→ 180°", command=lambda: self.send_cal(180.0)).pack(side=tk.LEFT, padx=2)
        ttk.Label(r3, text="    0° =").pack(side=tk.LEFT)
        self.e_cal0 = ttk.Entry(r3, width=6)
        self.e_cal0.insert(0, "0")
        self.e_cal0.pack(side=tk.LEFT, padx=2)
        ttk.Label(r3, text="counts，180° = +").pack(side=tk.LEFT)
        self.e_cal180 = ttk.Entry(r3, width=6)
        self.e_cal180.insert(0, "2571")
        self.e_cal180.pack(side=tk.LEFT, padx=2)
        ttk.Label(r3, text="counts").pack(side=tk.LEFT)
        ttk.Button(r3, text="按上一步回头", command=self.cal_back).pack(side=tk.LEFT, padx=8)
        self.lbl_cal = ttk.Label(r3, text="")
        self.lbl_cal.pack(side=tk.LEFT, padx=8)
        self.upd_cal_label()
        r2 = ttk.Frame(mid)
        r2.pack(fill=tk.X, pady=3)
        ttk.Button(r2, text="扭矩开", command=lambda: self.torque(1)).pack(side=tk.LEFT)
        ttk.Button(r2, text="扭矩关", command=lambda: self.torque(0)).pack(side=tk.LEFT, padx=4)
        ttk.Label(r2, text="最大力矩").pack(side=tk.LEFT, padx=(12, 2))
        self.e_torque = ttk.Entry(r2, width=6)
        self.e_torque.insert(0, "1000")
        self.e_torque.pack(side=tk.LEFT)
        ttk.Button(r2, text="写入", command=self.set_torque).pack(side=tk.LEFT, padx=4)
        self.var_poll = tk.BooleanVar(value=False)
        ttk.Checkbutton(r2, text="实时刷新", variable=self.var_poll,
                        command=self.toggle_poll).pack(side=tk.LEFT, padx=10)

        # ================= 力控（v5.47+）=================
        fc = ttk.LabelFrame(host, text="力控（电流估计 / 力矩模式 / 重力前馈 / 碰撞）", padding=6)
        fc.pack(fill=tk.X, padx=6, pady=4)

        f1 = ttk.Frame(fc)
        f1.pack(fill=tk.X, pady=2)
        ttk.Label(f1, text="模式").pack(side=tk.LEFT)
        self.cb_mode = ttk.Combobox(f1, state="readonly", width=22,
                                    values=["0 位置伺服", "1 轮速（恒速）", "3 力矩（给电流 mA）"])
        self.cb_mode.current(0)
        self.cb_mode.pack(side=tk.LEFT, padx=4)
        ttk.Button(f1, text="切换", command=self.set_mode).pack(side=tk.LEFT, padx=4)
        ttk.Label(f1, text="★ 切换会顺手把目标写过去（固件切模式后先滑行、等目标才出力）",
                  foreground="#a60").pack(side=tk.LEFT)

        f2 = ttk.Frame(fc)
        f2.pack(fill=tk.X, pady=2)
        ttk.Label(f2, text="目标电流").pack(side=tk.LEFT)
        self.e_ma = ttk.Entry(f2, width=7)
        self.e_ma.insert(0, "0")
        self.e_ma.pack(side=tk.LEFT, padx=4)
        ttk.Label(f2, text="mA（带符号；±730 是 9V/12Ω 的物理上限）").pack(side=tk.LEFT)
        ttk.Button(f2, text="写入", command=self.send_torque).pack(side=tk.LEFT, padx=6)
        ttk.Button(f2, text="松力 0mA", command=lambda: self.send_torque(0)).pack(side=tk.LEFT)
        ttk.Button(f2, text="+150", command=lambda: self.send_torque(150)).pack(side=tk.LEFT, padx=2)
        ttk.Button(f2, text="−150", command=lambda: self.send_torque(-150)).pack(side=tk.LEFT)

        f3 = ttk.Frame(fc)
        f3.pack(fill=tk.X, pady=2)
        ttk.Label(f3, text="重力前馈").pack(side=tk.LEFT)
        self.e_gff = ttk.Entry(f3, width=6)
        self.e_gff.insert(0, "0")
        self.e_gff.pack(side=tk.LEFT, padx=4)
        ttk.Label(f3, text="%（−100..100）").pack(side=tk.LEFT)
        ttk.Button(f3, text="写入", command=self.send_gff).pack(side=tk.LEFT, padx=6)
        ttk.Button(f3, text="清零", command=self.clear_gff).pack(side=tk.LEFT)
        ttk.Label(f3, text="     力矩软限速").pack(side=tk.LEFT)
        self.e_vlim = ttk.Entry(f3, width=6)
        self.e_vlim.insert(0, "0")
        self.e_vlim.pack(side=tk.LEFT, padx=4)
        ttk.Label(f3, text="(×100c/s，0=3200，255=不限)").pack(side=tk.LEFT)
        ttk.Button(f3, text="写入", command=self.send_vlim).pack(side=tk.LEFT, padx=4)

        f4 = ttk.Frame(fc)
        f4.pack(fill=tk.X, pady=2)
        ttk.Label(f4, text="碰撞").pack(side=tk.LEFT)
        self.lbl_coll = ttk.Label(f4, text="--", width=30, font=("Menlo", 12))
        self.lbl_coll.pack(side=tk.LEFT, padx=4)
        ttk.Button(f4, text="清标志", command=self.clear_coll).pack(side=tk.LEFT, padx=4)
        ttk.Label(f4, text="阈值").pack(side=tk.LEFT)
        self.e_cthr = ttk.Entry(f4, width=5)
        self.e_cthr.insert(0, "30")
        self.e_cthr.pack(side=tk.LEFT, padx=2)
        ttk.Label(f4, text="counts   窗口").pack(side=tk.LEFT)
        self.e_cwin = ttk.Entry(f4, width=4)
        self.e_cwin.insert(0, "12")
        self.e_cwin.pack(side=tk.LEFT, padx=2)
        ttk.Button(f4, text="写入", command=self.send_coll_cfg).pack(side=tk.LEFT, padx=4)

        # ================= 状态 LED（PA17 / PA22 / PA23，高电平点亮）=================
        lf = ttk.LabelFrame(host, text="状态 LED（三颗，PA17 / PA22 / PA23）", padding=6)
        lf.pack(fill=tk.X, padx=6, pady=4)
        f5 = ttk.Frame(lf)
        f5.pack(fill=tk.X)
        ttk.Label(f5, text="效果").pack(side=tk.LEFT)
        self.cb_led = ttk.Combobox(f5, state="readonly", width=16, values=self.LED_MODES)
        self.cb_led.current(0)
        self.cb_led.pack(side=tk.LEFT, padx=4)
        ttk.Button(f5, text="应用", command=self.set_led).pack(side=tk.LEFT, padx=4)
        ttk.Button(f5, text="关闭(常灭)", command=lambda: self.set_led(2)).pack(side=tk.LEFT)
        ttk.Button(f5, text="点名闪两下", command=lambda: self.set_led(6)).pack(side=tk.LEFT, padx=4)
        ttk.Label(f5, text="   点亮哪几颗").pack(side=tk.LEFT)
        self.e_ledmask = ttk.Entry(f5, width=4)
        self.e_ledmask.insert(0, "7")
        self.e_ledmask.pack(side=tk.LEFT, padx=4)
        ttk.Label(f5, text="(bit0=PA17 bit1=PA22 bit2=PA23，0=三颗都用)").pack(side=tk.LEFT)
        ttk.Button(f5, text="写掩码", command=self.set_led_mask).pack(side=tk.LEFT, padx=6)
        self.var_leddbg = tk.BooleanVar(value=True)
        ttk.Checkbutton(f5, text="调试器控制时灭灯", variable=self.var_leddbg,
                        command=self.set_led_dbg).pack(side=tk.LEFT, padx=10)
        ttk.Label(f5, text="（实测：只插 USB 的 ST-Link 电气上检测不到，见文档 §7.-14）",
                  foreground="#888").pack(side=tk.LEFT)

        regf = ttk.LabelFrame(host, text="寄存器", padding=6)
        regf.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        # ★ 选中行的【完整说明】放这儿：列里再宽也装不下那些长注释，看这里最稳。
        #   （必须先 pack：Tk 是按 pack 顺序分配空间的，BOTTOM 的先占整条底边。）
        self.lbl_note = ttk.Label(regf, text="（点一行看完整说明）", wraplength=900,
                                  justify="left", foreground="#333")
        self.lbl_note.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        box = ttk.Frame(regf)
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        treewrap = ttk.Frame(box)
        treewrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        # ★ show="headings" 关掉最左边那个空的"树列(#0)"—— 它默认白占 200px，
        #   就是它把"说明"列顶到看不见的地方去了（量过：说明列起点 x=500，树只有 ~820 宽）。
        self.tree = ttk.Treeview(treewrap, columns=("名称", "地址", "长度", "值", "说明"),
                                 height=12, show="headings")
        for c, w in zip(("名称", "地址", "长度", "值", "说明"), (150, 55, 50, 85, 430)):
            self.tree.heading(c, text=c)
            self.tree.column(c, width=w, stretch=(c == "说明"))
        vs = ttk.Scrollbar(treewrap, orient="vertical", command=self.tree.yview)
        hs = ttk.Scrollbar(treewrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        vs.pack(side=tk.RIGHT, fill=tk.Y)
        hs.pack(side=tk.BOTTOM, fill=tk.X)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        for name, addr, ln, note in REGS:
            self.tree.insert("", "end", iid=str(addr), values=(name, addr, ln, "", note))
        rb = ttk.Frame(box)
        rb.pack(side=tk.LEFT, fill=tk.Y, padx=6)
        ttk.Button(rb, text="读全部", command=self.read_all).pack(fill=tk.X)
        ttk.Button(rb, text="扫 0~127 全部", command=self.scan_all_regs).pack(fill=tk.X, pady=4)
        ttk.Button(rb, text="读选中", command=self.read_sel).pack(fill=tk.X, pady=4)
        self.e_val = ttk.Entry(rb, width=10)
        self.e_val.pack(fill=tk.X, pady=4)
        ttk.Button(rb, text="写选中", command=self.write_sel).pack(fill=tk.X)
        # ★ 上电位置：最常用的两个动作，给两个一键按钮（比手算 73-74 方便）
        ttk.Separator(rb, orient="horizontal").pack(fill=tk.X, pady=6)
        ttk.Button(rb, text="把当前位置\n设为上电位置", command=self.set_boot_pos).pack(fill=tk.X)
        ttk.Button(rb, text="取消上电位置\n(上电保持不动)", command=self.clear_boot_pos).pack(fill=tk.X, pady=4)
        self.tree.bind("<<TreeviewSelect>>", self._show_note)

        self.log = scrolledtext.ScrolledText(host, height=8)
        self.log.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)

        # ================= 第 2 页：总线总览（所有舵机 + 每颗一个滑条）=================
        self._build_overview(self.tab2)
        # ================= 第 3 页：烧录（原来单独的 flash_gui 集成进来）=================
        self.flash = FlashPage(self, self.tab3)

    def ports(self):
        """串口列表（跨平台）：Windows=COMx，mac/Linux=/dev/cu.*、/dev/ttyUSB*

        macOS 上优先 /dev/cu.*（callout 设备；/dev/tty.* 一开就会等 DCD）。
        """
        found = []
        try:
            import serial.tools.list_ports as lp
            found = [p.device for p in lp.comports()]
        except Exception:                     # noqa: BLE001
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

    def open_manual(self):
        """打开说明书：优先同目录的 html（浏览器看，和飞特那种网页文档一样），退回 md。"""
        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("舵机使用说明书.html", "舵机使用说明书.md"):
            p = os.path.join(here, name)
            if os.path.exists(p):
                try:
                    if sys.platform == "darwin":
                        subprocess.Popen(["open", p])
                    elif sys.platform.startswith("win"):
                        os.startfile(p)                       # noqa: S606
                    else:
                        subprocess.Popen(["xdg-open", p])
                    self.say("已打开说明书：%s" % p)
                except Exception as e:                      # noqa: BLE001
                    self.say("打不开（%s）—— 手动打开这个文件：%s" % (e, p))
                return
        self.say("旁边没找到 舵机使用说明书.html / .md —— 它应该和 scs_gui.py 放在同一个目录")

    def say(self, s):
        self.log.insert(tk.END, s + "\n")
        self.log.see(tk.END)

    def dev(self):
        try:
            return int(self.e_id.get())
        except ValueError:
            return 20

    def toggle(self):
        if self.bus.ser:
            self.bus.close()
            self.btn_conn["text"] = "连接"
            self.say("已断开")
        else:
            try:
                self.bus.open(self.cb_port.get(), int(self.cb_baud.get()))
                self.btn_conn["text"] = "断开"
                self.say("已连接 " + self.cb_port.get())
                # 连上就顺手把第 2 页扫一遍（只读，~1s），省得还要切过去点一下
                if hasattr(self, "ov_canvas"):
                    self.toggle_overview_poll()   # 万一刷新线程在断开时死了，这里拉起来
                    self.scan_bus()
            except Exception as e:
                messagebox.showerror("错误", str(e))

    def ping(self):
        r = self.bus.talk(self.bus.frame(self.dev(), 1))
        self.say("PING -> " + r.hex(" "))

    def torque(self, on):
        r = self.bus.write(self.dev(), 40, [on])
        self.say("扭矩 %s -> %s" % ("开" if on else "关", r.hex(" ")))

    def set_torque(self):
        v = int(self.e_torque.get())
        r = self.bus.write(self.dev(), 17, [(v >> 8) & 0xFF, v & 0xFF])
        self.say("最大力矩 %d -> %s" % (v, r.hex(" ")))

    def on_slide(self, v):
        n = int(float(v))
        # 兜底：若在控件没建好之前就被回调（构造函数里 set() 会触发），直接返回
        if getattr(self, "lbl_goal", None) is None:
            return
        self.lbl_goal["text"] = str(n)
        # ★ 拖动自动发送：用 after() 退抖，最多每 90ms 发一帧（避免把总线刷爆/界面卡顿）
        if getattr(self, "var_autosend", None) is not None and self.var_autosend.get():
            if getattr(self, "_pend", None):
                try:
                    self.root.after_cancel(self._pend)
                except Exception:
                    pass
            self._pend = self.root.after(50, self._auto_send)

    def _auto_send(self):
        self._pend = None
        # ★ 42-43 在力矩模式里是"目标电流"，位置模式下才是"目标位置"。
        #   拖动滑条时如果舵机不在位置模式，把位置值写进去会被当成 mA ⇒ 直接危险，
        #   所以这里【静默跳过】（不弹窗，免得拖一下弹一次）。
        # ★ 模式【只查缓存】，不在这里读串口 —— 读一次最多要 ~80ms，主线程一卡，滑条就不跟手了。
        if self.mode_cached(self.dev()) not in (None, 0):
            return
        p = int(float(self.scale.get()))
        sp = self._int(self.e_sp, 0)
        # 真正的串口写丢给发送线程（同一 key 只发最后一次，拖动再快也不会堵）
        self.sender.post("p1", lambda: self._do_goal(p, sp))

    def _do_goal(self, p, sp):
        """在工作线程里真正写一次目标（模式缓存过期才补读一次）。"""
        m = self.mode_of(self.dev())
        if m not in (None, 0):
            return
        d = [(p >> 8) & 0xFF, p & 0xFF, 0, 0, (sp >> 8) & 0xFF, sp & 0xFF]
        self.bus.write(self.dev(), 42, d)

    def mode_cached(self, sid):
        """只看缓存（值存的是 (模式, 时间戳)），绝不读串口 —— 拖动回调里用。"""
        v = self.mode_cache.get(sid)
        return None if v is None else v[0]

    def mode_of(self, sid, max_age=1.0):
        """模式(reg33)：缓存超过 max_age 秒就现读一次。返回 int 或 None。

        ★ 注意缓存里存的是元组 (mode, ts)：之前 _do_send() 直接拿元组当 int 用，
          `"%d" % (0, ts)` 抛 TypeError 被发送线程吞掉 —— 表现就是"点了发送没反应"。
        """
        v = self.mode_cache.get(sid)
        if v is None or time.time() - v[1] > max_age:
            d = self.bus.read(sid, 33, 1)
            if d:
                v = (d[0], time.time())
                self.mode_cache[sid] = v
        return None if v is None else v[0]

    def _dev_mode(self):
        """读舵机当前的模式（33）。读不到返回 None（当成"不知道"，不阻断）。"""
        return self.mode_of(self.dev())

    @staticmethod
    def _int(entry, default=0):
        try:
            return int(entry.get())
        except ValueError:
            return default

    # ---------------- 力控 ----------------
    def set_mode(self):
        """切模式 + 【立刻写目标】。

        固件 v5.48 起有保护：切完模式如果还没收到对应目标值，就一直"滑行"（不给力），
        status 报 0x3C。所以这里切完必须顺手把目标写过去，否则关节是松的。
        """
        m = [0, 1, 3][self.cb_mode.current()]
        self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), 33, [m])
        self.say("模式 -> %d（%s） -> %s"
                 % (m, {0: "位置伺服", 1: "轮速", 3: "力矩"}.get(m, "?"), r.hex(" ")))
        if m == 3:
            self.send_torque(self._int(self.e_ma, 0))
        elif m == 1:
            sp = self._int(self.e_sp, 0)
            self.bus.write(self.dev(), 46, [(sp >> 8) & 0xFF, sp & 0xFF])
            self.say("  轮速目标 -> %d counts/s" % sp)
        else:
            self.send_goal()

    def send_torque(self, ma=None):
        """力矩模式：目标电流写 42-43（带符号 16 位 mA）。"""
        if ma is None:
            ma = self._int(self.e_ma, 0)
        m = self._dev_mode()
        if m is not None and m != 3:
            self.say("⚠ 当前模式=%d，不是力矩模式 —— 写 42-43 会被当成【目标位置】，"
                     "舵机会冲过去！先切到力矩模式。" % m)
            return
        ma = max(-1000, min(1000, ma))
        v = ma & 0xFFFF
        self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), 42, [(v >> 8) & 0xFF, v & 0xFF])
        self.say("力矩目标 %+d mA -> %s" % (ma, r.hex(" ")))

    def send_gff(self):
        v = max(-100, min(100, self._int(self.e_gff, 0)))
        self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), 127, [v & 0xFF])
        self.say("重力前馈 %+d%% -> %s（稳态表现为位置偏移，不是恒力）" % (v, r.hex(" ")))

    def clear_gff(self):
        self.e_gff.delete(0, tk.END)
        self.e_gff.insert(0, "0")
        self.send_gff()

    def send_vlim(self):
        v = max(0, min(255, self._int(self.e_vlim, 0)))
        self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), 126, [v])
        self.say("力矩软限速 %d（≈%s counts/s）-> %s"
                 % (v, "3200(默认)" if v == 0 else ("不限" if v == 255 else v * 25), r.hex(" ")))

    def send_coll_cfg(self):
        t = max(0, min(255, self._int(self.e_cthr, 30)))
        w = max(0, min(255, self._int(self.e_cwin, 12)))
        self.bus.write(self.dev(), 48, [0])
        self.bus.write(self.dev(), 124, [t])
        r = self.bus.write(self.dev(), 125, [w])
        self.say("碰撞阈值 %d counts / 确认窗口 %d -> %s" % (t, w, r.hex(" ")))

    def clear_coll(self):
        r = self.bus.write(self.dev(), 123, [0])
        self.say("清碰撞标志 -> %s" % r.hex(" "))

    # ---------------- 状态 LED ----------------
    def set_led(self, mode=None):
        """切 LED 效果（寄存器 119）。119/107 都不是配置寄存器，不用解锁。"""
        if mode is None:
            mode = self.cb_led.current()
        mode &= 0xFF
        r = self.bus.write(self.dev(), 119, [mode])
        self.say("LED 效果 -> %s（reg119=%d）-> %s"
                 % (self.LED_MODES[mode] if mode < len(self.LED_MODES) else "?", mode,
                    r.hex(" ")))
        try:
            self.cb_led.current(min(mode, len(self.LED_MODES) - 1))
        except Exception:
            pass

    def set_led_mask(self):
        v = max(0, min(7, self._int(self.e_ledmask, 7)))
        r = self.bus.write(self.dev(), 107, [v])
        self.say("LED 掩码 -> %d（bit0=PA17 bit1=PA22 bit2=PA23，0=三颗都用）-> %s"
                 % (v, r.hex(" ")))

    def set_led_dbg(self):
        """寄存器 104 bit0：1=调试器控制时灭灯（默认），0=忽略调试器。"""
        v = 1 if self.var_leddbg.get() else 0
        r = self.bus.write(self.dev(), 104, [v])
        self.say("LED 调试钩子 -> %d（%s）-> %s"
                 % (v, "调试器控制时灭灯" if v else "忽略调试器、永远按效果走", r.hex(" ")))

    # ---------------- 角度标定辅助 ----------------
    def cal_pos(self, deg):
        """0° → e_cal0 的 counts；其余按"180° = e_cal180 个 counts"线性外推。"""
        a0 = self._int(self.e_cal0, 934)
        step = self._int(self.e_cal180, 2458)
        p = int(round(a0 + step * (deg / 180.0)))
        return max(0, min(4095, p))

    def upd_cal_label(self):
        step = max(1, self._int(self.e_cal180, 2458))
        self.lbl_cal["text"] = ("（按当前设置：4096 counts ≈ %.0f°）" % (4096.0 * 180.0 / step))

    def send_cal(self, deg):
        p = self.cal_pos(deg)
        self.scale.set(p)
        self.lbl_goal["text"] = str(p)
        self.upd_cal_label()
        self.say("角度标定：%g° → %d counts" % (deg, p))
        self.send_goal()

    def cal_back(self):
        """回到上一步（0° 与 180° 之间来回，方便反复比对）。"""
        p = int(float(self.scale.get()))
        a0 = self._int(self.e_cal0, 934)
        step = max(1, self._int(self.e_cal180, 2458))
        tgt = a0 if abs(p - a0) < abs(p - (a0 + step)) else (a0 + step)
        self.scale.set(max(0, min(4095, tgt)))
        self.lbl_goal["text"] = str(tgt)
        self.say("角度标定：回到 %d counts" % tgt)
        self.send_goal()

    def send_goal(self):
        m = self._dev_mode()
        if m is not None and m != 0:
            self.say("⚠ 当前模式=%d，不是位置模式 —— 42-43 现在被解释成【目标电流 mA】，"
                     "发位置值会让它按电流跑。先切回位置模式。" % m)
            return
        p = int(float(self.scale.get()))
        sp = self._int(self.e_sp, 0)
        ac = self._int(self.e_ac, 0)
        # ★ 先解锁：我们固件默认 lock=1，会挡住"配置类"寄存器（41 加速度就在里面）
        #   不解锁的话写加速度会静默失败 —— 读回来还是旧值（"显示不对"的常见原因）
        self.bus.write(self.dev(), 48, [0])
        # ★ 飞特规范：位置+时间+速度 必须【同一帧】写（否则后写 6 字节会把速度清零）。
        #   时间固定给 0（不限时，用速度控速）。
        d = [(p >> 8) & 0xFF, p & 0xFF, 0, 0, (sp >> 8) & 0xFF, sp & 0xFF]
        self.bus.write(self.dev(), 41, [ac & 0xFF])          # 加速度单独写
        r = self.bus.write(self.dev(), 42, d)
        self.say("运动: 位置=%d 速度=%d 加速度=%d -> %s"
                 % (p, sp, ac, r.hex(" ")))

    def toggle_poll(self):
        self.polling = self.var_poll.get()
        if self.polling:
            threading.Thread(target=self.poll_loop, daemon=True).start()

    def poll_loop(self):
        while self.polling and self.bus.ser:
            # ★ 分段读（一次回复最多 32 字节，所以拆成 4 条；一轮 ~4ms，配合 10ms 间隔 ≈70Hz）。
            #   原来一条命令只能拿到 56..70，现在把力控要用的都一起刷出来。
            d = self.bus.read(self.dev(), 56, 15)      # 56..70  位置/速度/负载/电压/温度/移动/旧电流
            d2 = self.bus.read(self.dev(), 112, 4)     # 112..115 原始电流×8 / 施加占空比
            d3 = self.bus.read(self.dev(), 121, 3)     # 121..123 估计电流 mA / 碰撞标志
            dm = self.bus.read(self.dev(), 33, 1)      # 33       当前模式
            dled = self.bus.read(self.dev(), 100, 1)   # 100      LED 状态（低4位 DHCSR，高4位 实际亮的灯）
            pos = spd = ld = volts = tmp = mov = cur = None
            raw = duty = ima = coll = mode = None
            if d and len(d) >= 15:
                pos = (d[0] << 8) | d[1]
                spd = (d[2] << 8) | d[3]
                ld = (d[4] << 8) | d[5]
                volts = d[6] / 10.0
                tmp = d[7]
                mov = d[10]
                cur = (d[13] << 8) | d[14]          # 69-70 电流（估计器写，0-200 = 0-2A）
            if d2 and len(d2) >= 4:
                raw = (d2[0] << 8) | d2[1]          # 112-113：原始读数×8
                duty = (d2[2] << 8) | d2[3]         # 114-115：施加占空比 0..300
            if d3 and len(d3) >= 3:
                ima = d3[0] << 8 | d3[1]            # 121-122：估计电流（带符号 mA）
                if ima >= 32768:
                    ima -= 65536
                coll = d3[2]                        # 123：碰撞标志
            if dm:
                mode = dm[0]
            ledtxt = ""
            if dled:
                b = dled[0]
                ledtxt = "  LED=%s%s" % (
                    "".join("1" if (b >> (4 + k)) & 1 else "0" for k in (0, 1, 2)),
                    "(调试中)" if (b & 1) else "")
            if pos is not None:
                self.bar["value"] = pos
            self.lbl_pos["text"] = "位置 %-5s   电压 %-5s V   速度 %-5s (0-1000)" % (
                pos, ("%.1f" % volts) if volts is not None else "--", spd)
            self.say_extra("模式 %-4s  估计电流 %-7s mA  占空比 %-5s%%  负载 %-5s  温度 %-3s  移动 %-2s%s"
                           % ({0: "0位置", 1: "1轮速", 3: "3力矩"}.get(mode, mode),
                              ima, ("%.0f" % (duty / 3.0)) if duty is not None else "--",
                              ld, tmp, mov, ledtxt))
            if coll is not None:
                txt = "0x%02X " % coll
                txt += "顶住中" if (coll & 1) else "正常"
                if coll & 1:
                    txt += "（往%s被顶）" % ("负" if (coll & 2) else "正")
                if coll & 4:
                    txt += "  [锁存]"
                self.lbl_coll["text"] = txt
                self.lbl_coll["foreground"] = "#c00" if (coll & 1) else "#060"
            time.sleep(0.01)

    def say_extra(self, s):
        try:
            self.lbl_goal2["text"] = s
        except AttributeError:
            pass

    def read_all(self):
        for name, addr, ln, note in REGS:
            d = self.bus.read(self.dev(), addr, ln)
            if d:
                val = int.from_bytes(d, "big")
                self.tree.set(str(addr), "值", str(val))
        self._show_note()

    def scan_all_regs(self):
        """把 0~127 每个地址都读一遍：表里没列的地址也补成一行 regN。

        这样"参数列表漏了哪个"就不会再靠人记 —— 固件里有的，这里都能看见。
        """
        if not self.bus.ser:
            return
        # 表里 2 字节的那些（9-10、73-74…）要算"整段都知道"，否则 74 会被当成"没列过的"再补一行
        spans = [(a, a + ln - 1) for _, a, ln, _ in REGS]
        added, missed = [], 0
        for a in range(0, 128):
            d = self.bus.read(self.dev(), a, 1, wait=0.02, retries=1)
            inside = any(lo <= a <= hi for lo, hi in spans)
            if not d:
                if not inside:
                    missed += 1
                continue
            if inside:
                if self.tree.exists(str(a)):
                    self.tree.set(str(a), "值", str(d[0]))
            else:
                iid = "raw%d" % a
                if not self.tree.exists(iid):
                    self.tree.insert("", "end", iid=iid,
                                     values=("reg %d" % a, a, 1, "", "表里没列（扫出来的）"))
                    added.append(a)
                self.tree.set(iid, "值", str(d[0]))
        self.say("扫 0~127 完成：新补上 %d 个地址 %s；没应答的地址 %d 个"
                 % (len(added), added or "（无）", missed))

    def reg_len(self, addr):
        for _, a, ln, _ in REGS:
            if a == addr:
                return ln
        return 1

    def sel(self):
        s = self.tree.selection()
        if not s:
            return None
        iid = s[0]
        return int(iid[3:]) if iid.startswith("raw") else int(iid)

    def sel_iid(self):
        s = self.tree.selection()
        return s[0] if s else None

    def _show_note(self, _e=None):
        """把选中那一行的【完整说明】贴到底下那行标签上（长注释在表格里装不下）。"""
        iid = self.sel_iid()
        if not iid:
            return
        a = self.sel()
        note = next((n for _, ad, _, n in REGS if ad == a), "表里没列（扫出来的地址）")
        self.lbl_note["text"] = "【%s】reg %d = %s\n%s" % (
            self.tree.set(iid, "名称"), a, self.tree.set(iid, "值") or "-", note)

    # ---------------- 上电位置（寄存器 73-74） ----------------
    def _write_boot_pos(self, p):
        """写 73-74 = p（16 位，高字节在前）并读回确认；p=65535 表示"保持当前位置"。"""
        self.bus.write(self.dev(), 48, [0])                 # 先解锁（配置类寄存器默认 lock=1）
        self.bus.write(self.dev(), 73, [(p >> 8) & 0xFF, p & 0xFF])
        back = self.bus.read(self.dev(), 73, 2)
        b = int.from_bytes(back, "big") if back else None
        self.tree.set("73", "值", str(b) if b is not None else "-")
        self._show_note()
        return b

    def set_boot_pos(self):
        """把【当前位置】记成上电位置：以后上电就走到这里（掉电保存）。"""
        d = self.bus.read(self.dev(), 56, 2)
        if not d:
            self.say("读当前位置失败（舵机没应答？），没改上电位置")
            return
        p = int.from_bytes(d, "big")
        lo = self.bus.read(self.dev(), 9, 2)
        hi = self.bus.read(self.dev(), 11, 2)
        self.say("当前位置 = %d；上电位置写回 %s" % (p, self._write_boot_pos(p)))
        if lo and hi:
            lo_i, hi_i = int.from_bytes(lo, "big"), int.from_bytes(hi, "big")
            if not (lo_i <= p <= hi_i):
                self.say("  ⚠ 注意：%d 不在限位 %d~%d 里，固件上电时会夹到限位上" % (p, lo_i, hi_i))
        self.say("  （这就是 73-74；已存进 Flash，断电重上电就走这个位置）")

    def clear_boot_pos(self):
        """取消上电位置：写 0xFFFF = 保持当前位置（上电不归中、不动）。"""
        self.say("取消上电位置 → 73-74 = 0xFFFF，写回 %s" % self._write_boot_pos(0xFFFF))

    def read_sel(self):
        a = self.sel()
        if a is None:
            return
        ln = self.reg_len(a)
        d = self.bus.read(self.dev(), a, ln)
        if d:
            self.tree.set(self.sel_iid(), "值", str(int.from_bytes(d, "big")))
        self._show_note()

    def write_sel(self):
        a = self.sel()
        if a is None:
            return
        ln = self.reg_len(a)
        v = int(self.e_val.get())
        d = [(v >> (8 * (ln - 1 - i))) & 0xFF for i in range(ln)]
        if a != 48:                      # 写配置类寄存器前先解锁（否则会被 lock 静默挡住）
            self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), a, d)
        self.say("写 %d = %d -> %s" % (a, v, r.hex(" ")))
        self.read_sel()

    # ==================== 第 2 页：总线总览 ====================
    def _build_overview(self, host):
        """扫出总线上所有舵机，每颗一行：基础读数 + 位置进度条 + 目标位置滑条。

        多关节装配时最有用：一眼看完所有关节，滑条各自独立发送。
        """
        bar = ttk.Frame(host, padding=6)
        bar.pack(fill=tk.X)
        ttk.Button(bar, text="扫描总线", command=self.scan_bus).pack(side=tk.LEFT)
        ttk.Label(bar, text="ID 范围").pack(side=tk.LEFT, padx=(12, 2))
        self.e_scan_lo = ttk.Entry(bar, width=5)
        self.e_scan_lo.insert(0, "1")
        self.e_scan_lo.pack(side=tk.LEFT)
        ttk.Label(bar, text="~").pack(side=tk.LEFT, padx=2)
        self.e_scan_hi = ttk.Entry(bar, width=5)
        self.e_scan_hi.insert(0, "40")
        self.e_scan_hi.pack(side=tk.LEFT)
        self.var_ov_poll = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="实时刷新", variable=self.var_ov_poll,
                        command=self.toggle_overview_poll).pack(side=tk.LEFT, padx=10)
        self.lbl_ov = ttk.Label(bar, text="（还没扫描 —— 点【扫描总线】；要先在上面【连接】）")
        self.lbl_ov.pack(side=tk.LEFT, padx=10)

        self.lbl_ovbig = ttk.Label(host, text="", font=("Menlo", 13), foreground="#a60")
        self.lbl_ovbig.pack(anchor="w", padx=12, pady=(0, 2))

        # ---- 演示用：对所有列出来的舵机做一次【随机 + 同步】发送 ----
        demo = ttk.LabelFrame(host, text="随机同步发送（演示用：一条 SYNC_WRITE 让所有舵机同时动）",
                              padding=6)
        demo.pack(fill=tk.X, padx=8, pady=(2, 4))
        d1 = ttk.Frame(demo)
        d1.pack(fill=tk.X)
        ttk.Button(d1, text="🎲 随机同步发送", command=self.random_sync).pack(side=tk.LEFT)
        ttk.Label(d1, text="   以 2048 为中心 ±").pack(side=tk.LEFT)
        self.e_amp = ttk.Entry(d1, width=6)
        self.e_amp.insert(0, "1100")
        self.e_amp.pack(side=tk.LEFT, padx=2)
        ttk.Label(d1, text="counts（默认 ±1100 ≈ ±96°）").pack(side=tk.LEFT)
        self.var_demo = tk.BooleanVar(value=False)
        ttk.Checkbutton(d1, text="连续演示，每", variable=self.var_demo,
                        command=self.toggle_demo).pack(side=tk.LEFT, padx=(16, 0))
        self.e_demo_ms = ttk.Entry(d1, width=6)
        self.e_demo_ms.insert(0, "800")
        self.e_demo_ms.pack(side=tk.LEFT, padx=2)
        ttk.Label(d1, text="ms 一次").pack(side=tk.LEFT)
        ttk.Button(d1, text="全部回中", command=lambda: self.sync_to(2048)).pack(side=tk.LEFT, padx=10)

        wrap = ttk.Frame(host)
        wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        self.ov_canvas = tk.Canvas(wrap, highlightthickness=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.ov_canvas.yview)
        self.ov_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.ov_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.ov_inner = ttk.Frame(self.ov_canvas)
        self.ov_win = self.ov_canvas.create_window((0, 0), window=self.ov_inner, anchor="nw")
        self.ov_inner.bind("<Configure>",
                           lambda e: self.ov_canvas.configure(scrollregion=self.ov_canvas.bbox("all")))
        self.ov_canvas.bind("<Configure>",
                            lambda e: self.ov_canvas.itemconfigure(self.ov_win, width=e.width))
        self.ov_canvas.bind("<MouseWheel>", self._ov_wheel)
        self.ov_inner.bind("<MouseWheel>", self._ov_wheel)

        ttk.Label(host, text="★ 滑条写的是 42-43（位置模式下=目标位置 counts，0-4095）。"
                             "舵机不在位置模式时【不会发】—— 那时候 42-43 是目标电流 mA。",
                  foreground="#a60").pack(anchor="w", padx=10, pady=(0, 6))
        # 有连接之后默认先把刷新线程起起来（没扫到东西时它自己会空转，开销≈0）
        self.toggle_overview_poll()
        # ★ 主线程自己的节拍器：所有 Tk 操作（建行、贴数）都在这里做。
        #   在线程里碰控件会踩 "main thread is not in main loop"（这次实测到的）。
        self._scan_result = None
        self.root.after(200, self._ov_tick)

    def _ov_wheel(self, e):
        try:
            # macOS 滚轮 delta 是 ±1，Windows 是 ±120 —— 别用 delta/40 那种换算（Mac 上会变成 0）
            self.ov_canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")
        except Exception:
            pass

    def _on_tab_change(self, _e=None):
        """切到第 2 页时，如果连着串口但还没扫过，就自动扫一遍。"""
        try:
            if self.nb.index("current") != 1:
                return
            self._ov_hint()
            if self.bus.ser and not self.rows:
                self.scan_bus()
        except Exception:
            pass

    def _ov_hint(self):
        """第 2 页顶部那行大字：把"为什么没东西/现在什么状态"直接说清楚。"""
        if not self.bus.ser:
            t = "⚠ 串口还没连接 —— 点上面的【连接】按钮，然后会自动扫描"
        elif not self.rows:
            t = "串口已连接，但还没有舵机行 —— 点【扫描总线】（范围默认 1~40）"
        else:
            t = ""
        self.lbl_ovbig["text"] = t

    def scan_bus(self):
        if not self.bus.ser:
            messagebox.showwarning("还没连接", "先在第 1 页点【连接】打开串口，再扫描。")
            return
        lo = max(1, min(253, self._int(self.e_scan_lo, 1)))
        hi = max(1, min(253, self._int(self.e_scan_hi, 40)))
        if hi < lo:
            lo, hi = hi, lo
        self.lbl_ov["text"] = "扫描中 %d~%d …（每颗 ~2ms）" % (lo, hi)
        threading.Thread(target=self._scan_worker, args=(lo, hi), daemon=True).start()

    def _scan_worker(self, lo, hi):
        found = []
        for i in range(lo, hi + 1):
            # 读 ID 寄存器，能读回自己才算这颗在。扫的时候用短等待（没人应答的地址占大多数）
            d = self.bus.read(i, 5, 1, wait=0.025, retries=1)
            if d and d[0] == i:
                found.append(i)
        self._scan_result = (found, lo, hi)     # ← 只放结果，建控件交给主线程

    def _ov_tick(self):
        """主线程节拍器：① 收扫描结果 ② 把刷新线程读回来的数贴到界面上。"""
        try:
            if self._scan_result is not None:
                found, lo, hi = self._scan_result
                self._scan_result = None
                self._scan_done(found, lo, hi)
            for row in list(self.rows.values()):
                row.paint()
                row.paint_warn()
        except Exception as e:                   # 别让节拍器因为一次异常就停了
            try:
                self.say("总览页刷新异常：%r" % (e,))
            except Exception:
                pass
        finally:
            try:
                self.root.after(200, self._ov_tick)
            except Exception:
                pass                             # 窗口已经关掉了，别再往后排

    def _scan_done(self, found, lo, hi):
        for sid in list(self.rows.keys()):
            if sid not in found:
                self.rows.pop(sid).destroy()
        for sid in found:
            if sid not in self.rows:
                self.rows[sid] = ServoRow(self, self.ov_inner, sid)
        # 按 ID 顺序重排（grid 会比 pack 好排，这里用 pack + 重 pack 达到同样效果）
        for sid in sorted(self.rows):
            self.rows[sid].frame.pack_forget()
        for sid in sorted(self.rows):
            self.rows[sid].frame.pack(fill=tk.X, pady=3)
        self.lbl_ov["text"] = ("扫到 %d 颗：%s" % (len(found), ", ".join(map(str, found)))
                               if found else "扫到 0 颗（%d~%d）—— 查供电 / 信号线 / 波特率" % (lo, hi))
        self._ov_hint()
        self.ov_canvas.configure(scrollregion=self.ov_canvas.bbox("all"))

    def toggle_overview_poll(self):
        self.ov_polling = self.var_ov_poll.get()
        if self.ov_polling and (self.ov_thread is None or not self.ov_thread.is_alive()):
            self.ov_thread = threading.Thread(target=self._ov_loop, daemon=True)
            self.ov_thread.start()

    def _ov_loop(self):
        while self.ov_polling:
            try:
                if self.bus.ser and self.rows:
                    for row in list(self.rows.values()):
                        try:
                            row.fetch()          # 只读总线，不碰控件
                        except Exception:
                            pass                 # 一颗读挂了不影响其它颗
            except Exception:
                pass                             # 串口被拔了/关了，循环别死
            time.sleep(0.12)

    # ---------- 随机同步发送（演示） ----------
    def random_sync(self):
        """给列表里每一颗随便挑个位置，用【一条 SYNC_WRITE】同时发出去。"""
        if not self.bus.ser or not self.rows:
            self._ov_hint()
            return
        amp = max(0, min(2048, self._int(self.e_amp, 1100)))
        tg = []
        for sid in sorted(self.rows):
            p = max(0, min(4095, 2048 + random.randint(-amp, amp)))
            tg.append((sid, p))
        self.sync_to(None, tg)

    def sync_to(self, fixed=None, tg=None):
        """一条 SYNC_WRITE 把所有舵机同时送到目标位置；fixed 非空时全部都去那个位置。"""
        if not self.bus.ser or not self.rows:
            return
        if tg is None:
            tg = [(sid, fixed) for sid in sorted(self.rows)]
        per = [(sid, bytes([(p >> 8) & 0xFF, p & 0xFF, 0, 0, 0, 0])) for sid, p in tg]
        # 串口这条丢给发送线程（一条帧几毫秒，别让 UI 卡）
        self.sender.post("sync", lambda: self.bus.sync_write(per, 42))
        for sid, p in tg:                        # 滑条跟着走，界面上看得到在同步
            if sid in self.rows:
                self.rows[sid].set_target(p)
        self.say("同步发送 %d 颗：%s" % (len(tg), "  ".join("%d→%d" % t for t in tg)))

    def toggle_demo(self):
        if self.var_demo.get():
            self._demo_loop()
        elif self._demo_job:
            try:
                self.root.after_cancel(self._demo_job)
            except Exception:
                pass
            self._demo_job = None

    def _demo_loop(self):
        self._demo_job = None
        if not self.var_demo.get():
            return
        self.random_sync()
        self._demo_job = self.root.after(max(150, min(5000, self._int(self.e_demo_ms, 800))),
                                         self._demo_loop)


class ServoRow:
    """总线总览里的一行 = 一颗舵机：基础读数 + 位置进度条 + 目标位置滑条。

    读数用两帧拿全（都 <=32 字节，符合固件"一条回复最多 32 字节"的限制）：
      56..70 : 位置/速度/负载/电压/温度/移动/旧电流
      33     : 当前模式（决定滑条能不能发位置）
    """

    def __init__(self, app, parent, sid):
        self.app = app
        self.bus = app.bus
        self.root = app.root
        self.sid = sid
        self.ver = "?"
        self._pend = None
        self.vals = None          # 最近一次读回来的读数（由 fetch() 写、paint() 贴到界面）
        self._silent = False      # set_target() 期间压住 on_slide 的自动发送
        self.warn = ("", "#000")  # 发送回执/警告：工作线程只写这里，主线程 paint_warn() 贴出来

        f = ttk.LabelFrame(parent, text="ID %d" % sid, padding=5)
        self.frame = f

        # ---- 第 1 行：ID + 版本 + 模式（+ 读一下） ----
        r1 = ttk.Frame(f)
        r1.pack(fill=tk.X)
        self.lbl_stat = ttk.Label(r1, text="ID %d   ----   （还没读到）" % sid,
                                  font=("Menlo", 13, "bold"), width=34)
        self.lbl_stat.pack(side=tk.LEFT)
        ttk.Button(r1, text="读一下", command=self.refresh).pack(side=tk.RIGHT)

        # ---- 第 2 行：当前位置（数值 + 进度条） ----
        r2 = ttk.Frame(f)
        r2.pack(fill=tk.X)
        ttk.Label(r2, text="当前位置", font=("Menlo", 12)).pack(side=tk.LEFT)
        self.lbl_pos = ttk.Label(r2, text="----", font=("Menlo", 13), width=8)
        self.lbl_pos.pack(side=tk.LEFT, padx=(4, 0))
        self.bar = ttk.Progressbar(r2, length=380, maximum=4095)
        self.bar.pack(side=tk.LEFT, padx=8)

        # ---- 第 3 行：当前速度 / 负载 / 电流 / 电压 / 温度 / 移动 ----
        r2b = ttk.Frame(f)
        r2b.pack(fill=tk.X)
        self.lbl_spd = ttk.Label(r2b, text="当前速度 --", font=("Menlo", 12), width=15)
        self.lbl_spd.pack(side=tk.LEFT)
        self.lbl_ld = ttk.Label(r2b, text="负载 --", font=("Menlo", 12), width=11)
        self.lbl_ld.pack(side=tk.LEFT)
        self.lbl_cur = ttk.Label(r2b, text="电流 --", font=("Menlo", 12), width=11)
        self.lbl_cur.pack(side=tk.LEFT)
        self.lbl_vt = ttk.Label(r2b, text="电压 --  温度 --", font=("Menlo", 12), width=19)
        self.lbl_vt.pack(side=tk.LEFT)
        self.lbl_mov = ttk.Label(r2b, text="--", font=("Menlo", 12), width=5)
        self.lbl_mov.pack(side=tk.LEFT)

        # ---- 第 3 行：目标位置滑条 ----
        r3 = ttk.Frame(f)
        r3.pack(fill=tk.X, pady=2)
        ttk.Label(r3, text="目标位置").pack(side=tk.LEFT)
        # ★ var_auto 必须【在 Scale 之前】建好：scale.set() 会立刻回调 on_slide，
        #   里面要读 var_auto（和主页面那个 var_autosend 一个道理）。
        self.var_auto = tk.BooleanVar(value=False)
        self.lbl_goal = ttk.Label(r3, text="2048", width=6, font=("Menlo", 12))
        self.scale = ttk.Scale(r3, from_=0, to=4095, length=420, command=self.on_slide)
        self.scale.pack(side=tk.LEFT, padx=6)
        self.scale.set(2048)               # ★ 必须【先建 lbl_goal 再 set】(set 会立刻回调)
        self.lbl_goal.pack(side=tk.LEFT)
        ttk.Checkbutton(r3, text="拖动即发送", variable=self.var_auto).pack(side=tk.LEFT, padx=8)
        ttk.Button(r3, text="发送", command=lambda: self.send()).pack(side=tk.LEFT, padx=2)
        ttk.Button(r3, text="回中", command=lambda: self.jump(2048)).pack(side=tk.LEFT)

        # 这一行专门放"发送结果/警告"：paint() 不碰它，所以不会被下一次刷新立刻盖掉
        r4 = ttk.Frame(f)
        r4.pack(fill=tk.X)
        self.lbl_warn = ttk.Label(r4, text="", font=("Menlo", 11))
        self.lbl_warn.pack(side=tk.LEFT)

        # 扫描时顺手读一次版本号：reg3 = 版本L、reg4 = 版本H，界面上写成 "v<reg3>.<reg4>"
        # ★ 原来这里是反的（写成了 reg4.reg3），所以 v5.55 会显示成 v55.5 —— cfgsnap.py 的
        #   输出对照过：reg3=5 / reg4=55 → 飞特那边读出来就是 5.55。
        d = self.bus.read(sid, 3, 2)
        if d and len(d) >= 2:
            self.ver = "v%d.%d" % (d[0], d[1])
        self.refresh()

    # ---------- 读数：fetch（只碰总线） / paint（只碰控件） ----------
    def fetch(self):
        d = self.bus.read(self.sid, 56, 15)
        m = self.bus.read(self.sid, 33, 1)
        self.vals = (d, m)
        if m:
            self.app.mode_cache[self.sid] = (m[0], time.time())   # 顺手喂模式缓存

    def refresh(self):
        """读一次 + 立刻贴到界面（按钮/构造时用，主线程调用）。"""
        self.fetch()
        self.paint()

    def paint(self):
        if self.vals is None:
            return
        d, m = self.vals
        if not d or len(d) < 15:
            # 读不到就把每个格子都摆成 --，别留着上一次的旧数字骗人
            self.lbl_stat["text"] = "ID %d   %s   ⚠ 离线" % (self.sid, self.ver)
            self.lbl_pos["text"] = "----"
            self.lbl_spd["text"] = "当前速度 --"
            self.lbl_ld["text"] = "负载 --"
            self.lbl_cur["text"] = "电流 --"
            self.lbl_vt["text"] = "电压 --  温度 --"
            self.lbl_mov["text"] = "--"
            return
        pos = (d[0] << 8) | d[1]
        spd = (d[2] << 8) | d[3]
        ld = (d[4] << 8) | d[5]
        volts = d[6] / 10.0
        tmp = d[7]
        mov = d[10]
        cur = (d[13] << 8) | d[14]              # 69-70：估计电流（0-200 = 0-2A）
        mode = m[0] if m else None
        self.bar["value"] = pos
        self.lbl_pos["text"] = "%d" % pos
        self.lbl_stat["text"] = "ID %d   %s   %s" % (
            self.sid, self.ver,
            {0: "位置模式", 1: "轮速模式", 3: "力矩模式"}.get(mode, "模式%s" % mode))
        self.lbl_spd["text"] = "当前速度 %d" % spd
        self.lbl_ld["text"] = "负载 %d" % ld
        self.lbl_cur["text"] = "电流 %d" % cur
        self.lbl_vt["text"] = "电压 %.1fV  温度 %d" % (volts, tmp)
        self.lbl_mov["text"] = "移动中" if mov else "静止"

    # ---------- 滑条 / 发送 ----------
    def on_slide(self, v):
        n = int(float(v))
        if getattr(self, "lbl_goal", None) is None:
            return
        self.lbl_goal["text"] = str(n)
        if self._silent:                       # 同步发送在批量挪滑条，别顺手又发一遍
            return
        if self.var_auto.get():
            if self._pend:
                try:
                    self.root.after_cancel(self._pend)
                except Exception:
                    pass
            self._pend = self.root.after(50, self.send)

    def set_target(self, p):
        """把滑条搬到 p（不触发发送）—— 随机同步发送时用。"""
        self._silent = True
        try:
            self.scale.set(p)
            self.lbl_goal["text"] = str(p)
        finally:
            self._silent = False

    def jump(self, p):
        self.scale.set(p)
        self.lbl_goal["text"] = str(p)
        self.send()

    def send(self):
        self._pend = None
        p = int(float(self.scale.get()))
        self.warn = ("发送中…", "#888")
        # 串口写在发送线程里做：拖动回调里【一次 I/O 都不做】，滑条才跟手
        self.app.sender.post(("ov", self.sid), lambda: self._do_send(p))

    def _do_send(self, p):
        """工作线程：真正写一次目标。模式优先用缓存，没有才补读一次。"""
        m = self.app.mode_of(self.sid)          # ← 返回 int（缓存里是元组，别自己拆错）
        if m not in (None, 0):
            # 不是位置模式就别发 —— 42-43 这时候是目标电流 mA，发位置值等于给它乱灌电流
            self.warn = ("⚠ 当前模式=%d 不是位置模式，没发（42-43 现在是目标电流）" % m, "#c00")
            return
        self.bus.write(self.sid, 48, [0])       # 先解锁（配置类寄存器默认 lock=1）
        d = [(p >> 8) & 0xFF, p & 0xFF, 0, 0, 0, 0]   # 位置 + 时间0 + 速度0(不限)
        self.bus.write(self.sid, 42, d)
        self.warn = ("已发位置 %d" % p, "#060")

    def paint_warn(self):
        t, c = self.warn
        if self.lbl_warn["text"] != t:
            self.lbl_warn["text"] = t
            self.lbl_warn["foreground"] = c

    def destroy(self):
        self.frame.destroy()


class FlashPage:
    """第三页：烧录固件（把原来单独的 flash_gui 集成进这个界面）。

    ★ 为什么烧录前必须把串口断开：
      ① SWD 烧录时内核被 halt/复位，那期间舵机在总线上根本不应答；
      ② 串口被这个界面占着时，烧录后那几步（设 ID / 写配置 / 快照）打不开串口。
      所以本页会先自动断开 → 烧完自动接回（原来的网页版是两个独立进程，互相不知道）。
    """
    STEPS = ["① 连接芯片", "② 解锁：整片擦除", "③ 解锁：写 User Row", "④ 断电重新上电",
             "⑤ 烧录固件", "⑥ 校验 Flash", "⑦ 设 ID + 写配置", "⑧ 快照"]

    def __init__(self, app, host):
        self.app = app
        self.bus = app.bus
        self.root = app.root
        self.fg = fg
        # ★ 助手脚本一律走 fg.helper_cmd()：它能处理"打包成单文件 exe"的情况
        #   （那时没有 python 命令，得让 exe 自己带标记再跑一次，见 flash_gui.run_helper_if_requested）
        self.q = queue.Queue()
        self.busy = False
        self.cont = threading.Event()
        self._build(host)
        self.root.after(120, self._tick)

    # ---------------- 界面 ----------------
    def _build(self, host):
        if self.fg is None:
            ttk.Label(host, text="⚠ 找不到同目录的 flash_gui.py（%s）\n"
                                 "把它放到和 scs_gui.py 同一个目录（文件名 flash_gui.py）即可。"
                                 % (_FG_ERR,), foreground="#c00", font=("Menlo", 13)).pack(
                anchor="w", padx=12, pady=12)
            return
        bar = ttk.Frame(host, padding=6)
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="调试器").pack(side=tk.LEFT)
        self.cb_probe = ttk.Combobox(bar, state="readonly", width=22,
                                     values=["自动（先试 free-dap）", "CMSIS-DAP（free-dap）", "ST-Link"])
        self.cb_probe.current(0)
        self.cb_probe.pack(side=tk.LEFT, padx=4)
        ttk.Label(bar, text="   模式").pack(side=tk.LEFT)
        self.cb_mode = ttk.Combobox(bar, state="readonly", width=26,
                                    values=["自动（已解锁就直接烧）", "只烧录（绝不动熔丝）",
                                            "强制解锁 + 烧录"])
        self.cb_mode.current(0)
        self.cb_mode.pack(side=tk.LEFT, padx=4)
        ttk.Label(bar, text="   目标 ID").pack(side=tk.LEFT)
        self.e_fid = ttk.Entry(bar, width=5)
        self.e_fid.insert(0, "19")
        self.e_fid.pack(side=tk.LEFT, padx=4)

        bar2 = ttk.Frame(host, padding=(6, 0))
        bar2.pack(fill=tk.X)
        ttk.Label(bar2, text="固件").pack(side=tk.LEFT)
        self.e_bin = ttk.Entry(bar2, width=62)
        self.e_bin.insert(0, _default_bin())
        self.e_bin.pack(side=tk.LEFT, padx=4)
        ttk.Button(bar2, text="浏览…", command=self._pick_bin).pack(side=tk.LEFT)
        self.lbl_bin = ttk.Label(bar2, text="", foreground="#666")
        self.lbl_bin.pack(side=tk.LEFT, padx=8)
        self._upd_bin()
        self.e_bin.bind("<FocusOut>", lambda e: self._upd_bin())

        bar3 = ttk.Frame(host, padding=6)
        bar3.pack(fill=tk.X)
        self.btn_go = ttk.Button(bar3, text="▶ 一键烧录", command=self.start)
        self.btn_go.pack(side=tk.LEFT)
        ttk.Button(bar3, text="检查连接", command=self.check).pack(side=tk.LEFT, padx=6)
        self.btn_cont = ttk.Button(bar3, text="继续（已断电重上电）", command=self.cont.set,
                                   state="disabled")
        self.btn_cont.pack(side=tk.LEFT, padx=6)
        ttk.Button(bar3, text="清空日志",
                   command=lambda: self.txt.delete("1.0", tk.END)).pack(side=tk.LEFT, padx=6)
        self.lbl_st = ttk.Label(bar3, text="就绪", font=("Menlo", 12))
        self.lbl_st.pack(side=tk.LEFT, padx=12)

        st = ttk.LabelFrame(host, text="步骤", padding=6)
        st.pack(fill=tk.X, padx=6, pady=4)
        self.steps = []
        for i, name in enumerate(self.STEPS):
            lab = ttk.Label(st, text="⬜ " + name, font=("Menlo", 12), width=34)
            lab.grid(row=i // 2, column=i % 2, sticky="w", padx=6, pady=1)
            self.steps.append(lab)

        ttk.Label(host, text="★ 烧录时会【自动断开串口】（SWD 会把内核停住，串口和它不能同时用），"
                             "烧完自动接回。整片擦除会毁掉原厂固件、不可恢复 —— 只有新舵机才用"
                             "「强制解锁 + 烧录」。",
                  foreground="#a60", wraplength=940, justify="left").pack(anchor="w", padx=10, pady=(0, 4))
        self.txt = scrolledtext.ScrolledText(host, height=18, font=("Menlo", 11))
        self.txt.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        self._say("这里就是原来的烧录上位机，只是搬进了第 3 页。")
        self._say("步骤：连接 →（必要时）整片擦除+写熔丝+断电重上电 → 烧录 → 校验 → 设 ID/写配置 → 快照。")
        self._say("串口/波特率用最上面那条工具栏里的（烧录时自动断开、完事自动接回）。")

    def _pick_bin(self):
        from tkinter import filedialog
        f = filedialog.askopenfilename(title="选固件 .bin", initialdir=os.path.expanduser("~"),
                                       filetypes=[("bin", "*.bin"), ("all", "*")])
        if f:
            self.e_bin.delete(0, tk.END)
            self.e_bin.insert(0, f)
            self._upd_bin()

    def _upd_bin(self):
        p = self.e_bin.get().strip()
        if os.path.exists(p):
            self.lbl_bin["text"] = "%.1f KB ✅" % (os.path.getsize(p) / 1024.0)
            self.lbl_bin["foreground"] = "#060"
        else:
            self.lbl_bin["text"] = "文件不存在"
            self.lbl_bin["foreground"] = "#c00"

    # ---------------- 主线程节拍（所有 Tk 操作都在这里做） ----------------
    def _tick(self):
        try:
            while True:
                try:
                    kind, payload = self.q.get_nowait()
                except queue.Empty:
                    break
                if kind == "log":
                    self._say(payload)
                elif kind == "step":
                    i, t = payload
                    self.steps[i]["text"] = t
                elif kind == "status":
                    self.lbl_st["text"] = payload
                elif kind == "busy":
                    self._set_busy(payload)
                elif kind == "cont":
                    self.btn_cont["state"] = "normal" if payload else "disabled"
                elif kind == "conn":
                    self.app.btn_conn["text"] = "断开" if payload else "连接"
                elif kind == "rescan":
                    # 烧完把总线页接回来（这必须是主线程干的）
                    self.app.toggle_overview_poll()
                    self.app.scan_bus()
        except Exception:
            pass
        self.root.after(120, self._tick)

    def _post(self, kind, payload=None):
        self.q.put((kind, payload))

    def _say(self, s):
        self.txt.insert(tk.END, s + "\n")
        self.txt.see(tk.END)

    def _set_busy(self, b):
        self.busy = b
        self.btn_go["state"] = "disabled" if b else "normal"

    def _step(self, i, t):
        self._post("step", (i, t))

    def _status(self, s):
        self._post("status", s)

    # ---------------- 入口 ----------------
    def _sel(self):
        probe = ["auto", "cmsis-dap", "stlink"][self.cb_probe.current()]
        mode = ["auto", "used", "fresh"][self.cb_mode.current()]
        try:
            sid = int(self.e_fid.get())
            assert 1 <= sid <= 253
        except Exception:
            messagebox.showerror("ID 不对", "目标 ID 要在 1~253")
            return None
        return probe, mode, sid

    def _port(self):
        return (self.app.cb_port.get() or "").strip()

    def start(self):
        if self.fg is None or self.busy:
            return
        sel = self._sel()
        if sel is None:
            return
        probe, mode, sid = sel
        path = self.e_bin.get().strip()
        if not os.path.exists(path):
            messagebox.showerror("固件不存在", path)
            return
        if not self._port():
            messagebox.showerror("没有串口", "最上面那条工具栏里先选一个串口（烧完要设 ID / 写配置）")
            return
        self._set_busy(True)
        for i in range(len(self.STEPS)):
            self._step(i, "⬜ " + self.STEPS[i])
        # ★ 波特率在【主线程】读出来传进去：worker 里碰任何 Tk 控件都可能炸
        #   （"main thread is not in main loop"），这次实测就踩到了 —— 结果串口接不回来。
        baud = int(self.app.cb_baud.get())
        threading.Thread(target=self._worker, args=(mode, probe, sid, path, self._port(), baud),
                         daemon=True).start()

    def _worker(self, mode, probe, sid, path, port, baud=1000000):
        fg_ = self.fg
        bus = self.app.bus                  # ★ 用 app.bus（别缓存实例：换过连接对象就跟不上了）
        fg_.log = lambda s="": self._post("log", s)   # 把 flash_gui 的日志接到本页
        was_open = bool(bus.ser)
        if was_open:
            self._post("log", "⚠ 烧录期间不能占着串口（SWD 会把内核停住）→ 先自动断开")
            bus.close()
            self._post("conn", False)
        try:
            self._flow(fg_, mode, probe, sid, path, port)
        except Exception as e:                        # noqa: BLE001
            self._post("log", "❌ 流程异常：%r" % (e,))
            self._status("失败")
        finally:
            self._post("cont", False)
            self._post("busy", False)
            if was_open:
                try:
                    bus.open(port, baud)
                    self._post("conn", True)
                    self._post("log", "串口已自动接回 %s" % port)
                    self._post("rescan")          # 让主线程去刷新总线页
                except Exception as e:                # noqa: BLE001
                    self._post("log", "串口接回失败：%r" % (e,))

    # ---------------- 流程（和 flash_gui 里那套一致） ----------------
    def _flow(self, fg_, mode, probe, sid, path, port):
        H = fg_.helper_cmd            # 跑助手脚本（跨平台 + 支持打包后的 exe）
        info = fg_.bin_info(path)
        self._post("log", "=" * 72)
        if not info:
            self._post("log", "❌ 固件文件不存在：%s" % path)
            self._status("失败")
            return
        self._post("log", "固件：%s  (%d 字节, sha256 %s…)" % (info[0], info[1], info[2][:16]))
        self._post("log", "目标 ID：%d   串口：%s   模式：%s   调试器：%s" % (sid, port, mode, probe))

        # ① 连接
        self._step(0, "⏳ 检查中")
        if probe in ("cmsis-dap", "stlink"):
            rc, out = fg_.run(fg_.probe_head(probe) +
                              ["-f", "target/at91samdXX.cfg", "-c", "adapter speed 100",
                               "-c", "reset_config none", "-c", "init", "-c", "shutdown"], show=False)
            kind = probe if ("STLINK" in out or "CMSIS-DAP:" in out
                             or "Cortex-M0+" in out or "SAMD" in out) else None
            fg_.PROBE["kind"] = kind
            self._post("log", "（指定调试器：%s）" % probe)
        else:
            kind = fg_.pick_probe()
        if kind is None:
            self._step(0, "❌ 调试器没插")
            self._post("log", "❌ 找不到调试器（CMSIS-DAP 和 ST-Link 都试过了）—— 插到 Mac 的 USB 上")
            self._status("失败")
            return
        self._post("log", "调试器：%s ✅" % ("ST-Link" if kind == "stlink" else "CMSIS-DAP (free-dap)"))
        st = fg_.chip_state()
        if st == "noadapter":
            self._step(0, "❌ 调试器没插")
            self._status("失败")
            return
        if st == "none":
            self._step(0, "❌ 找不到芯片")
            self._status("失败")
            return
        self._step(0, "✅ 已连接" + ("（已解锁）" if st == "ok" else "（未解锁）"))

        # ②③④ 解锁
        if mode == "fresh":
            need_unlock = True
        elif mode == "used":
            need_unlock = False
            if st != "ok":
                self._post("log", "⚠ 这颗当前未解锁，但你选了「只烧录（绝不动熔丝）」")
        else:
            need_unlock = (st != "ok")
            if not need_unlock:
                self._post("log", "（已解锁 → 直接烧录，跳过整片擦除/写熔丝/断电重上电）")
        if need_unlock:
            if kind == "stlink":
                self._step(1, "❌ ST-Link 解不了锁")
                self._post("log", "❌ 这颗是原厂锁片，必须「整片擦除 + 重写熔丝」—— 要直写 DSU 寄存器"
                                  "（m0.dap apreg），ST-Link 走 HLA 通道做不到。")
                self._post("log", "   → 把 free-dap（CMSIS-DAP）插上，调试器选「自动」再来。")
                self._status("解锁需要 CMSIS-DAP")
                return
            self._step(1, "⏳ 擦除中")
            rc, out = fg_.run(fg_.ocd("-f", os.path.join(fg_.SCRIPTS, "samd_local.cfg"),
                                      "-c", "adapter speed 100",
                                      "-f", os.path.join(fg_.SCRIPTS, "dsu_erase.tcl")))
            after = ""
            for line in out.splitlines():
                if "擦后 FLASH" in line and "=" in line:
                    after = line.split("=", 1)[1].strip()
            if not after.lower().startswith("0xffffffff"):
                self._step(1, "❌ 擦除失败")
                self._post("log", "❌ 整片擦除没成功：擦后 FLASH = %s（应该是 0xffffffff）"
                                  " —— 查 SWD 三根线 / 舵机供电 / 有没有别的进程占着调试器"
                                  % (after or "没读到"))
                self._status("失败")
                return
            self._step(1, "✅ 整片已擦除")
            self._step(2, "⏳ 写入中")
            rc, out = fg_.run(fg_.ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                                      "-c", "reset_config none",
                                      "-f", os.path.join(fg_.SCRIPTS, "fix_userrow2.tcl")))
            if "d8e0c8f7" not in out:
                self._step(2, "❌ 写入失败")
                self._post("log", "❌ User Row 没写成功，先别继续")
                self._status("失败")
                return
            self._step(2, "✅ BOOTPROT=7 / WDT 关")
            self._step(3, "⏳ 等你断电上电")
            self._status("请断电→等10秒→上电，然后点【继续】")
            self._post("log", "★ 现在把舵机 6~9V 电源和调试器 USB 都断掉 → 等 10 秒 → 先上舵机电、再插 USB")
            self._post("log", "★ 然后点【继续（已断电重上电）】")
            self._post("cont", True)
            self.cont.clear()
            self.cont.wait()
            self.cont.clear()          # ★ 清掉残留，免得下一次"秒过"这一步
            self._post("cont", False)
            self._step(3, "✅ 已重新上电")
            self._status("继续…")
            time.sleep(0.8)
        else:
            self._step(1, "— 跳过（已解锁）" if mode != "used" else "— 跳过（只烧录：没动熔丝）")
            self._step(2, "— 跳过")
            self._step(3, "— 跳过")

        # ⑤ 烧录
        self._step(4, "⏳ 烧录中")
        rc, out = fg_.run(fg_.flash_cmd(path))     # 不再调 .sh（Windows 没 bash）
        if "Verified OK" not in out:
            self._step(4, "❌ 烧录失败")
            self._post("log", "❌ 烧录失败：若日志里有 NVM lock error，说明熔丝还没重载 —— 断电重上电再来")
            self._status("失败")
            return
        self._step(4, "✅ 已烧录")

        # ⑥ 校验
        self._step(5, "⏳ 校验中")
        rc, out = fg_.run(H("fwcheck.py", path))
        if "MATCH" not in out:
            self._step(5, "❌ 不一致")
            self._status("失败")
            return
        self._step(5, "✅ 哈希一致")

        # ⑦ 设 ID + 写配置
        self._step(6, "⏳ 重启并等固件启动")
        self._post("log", "  先给芯片一个干净复位，再等它在总线上应答（首次启动会做一次方向自检，2~5 秒）…")
        fg_.run(fg_.ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                        "-c", "reset_config none", "-c", "init",
                        "-c", "at91samd dsu_reset_deassert", "-c", "reset halt",
                        "-c", "resume", "-c", "shutdown"), show=False)
        time.sleep(1.5)
        cur = fg_.wait_bus(port, sid)
        if cur is None:
            self._step(6, "❌ 总线无应答")
            self._post("log", "❌ 固件已烧好并校验过，但总线上问不到 —— 查舵机信号线是否接到总线适配器")
            self._status("部分完成（缺 ID/配置）")
            return
        self._post("log", "  总线上找到它：当前 ID = %d" % cur)
        self._step(6, "⏳ 设 ID/配置")
        others = [c for c in range(1, 33) if c != cur and fg_.ask_id(port, c)]
        if others:
            self._post("log", "  ⚠ 总线上还有别的舵机在应答：%s —— 广播 RESET 会把它们的配置一起擦掉！" % others)
        fg_.run(H("setid.py", port, 254, "reset"))
        time.sleep(0.6)
        src = next((c for c in (20, 0, cur) if fg_.ask_id(port, c)), cur)
        self._post("log", "  恢复出厂后它用 ID %d 应答，从它开始改 ID…" % src)
        rc, out = fg_.run(H("setid.py", port, src, sid))
        ok_id = ("ID = %d" % sid) in out
        rc, out = fg_.run(H("restore_cfg.py", port, sid))
        ok_cfg = "全部通过" in out
        self._step(6, ("✅ ID=%d，配置已写" % sid) if (ok_id and ok_cfg) else "⚠️ 看日志")

        # ⑧ 快照
        self._step(7, "⏳ 读回")
        fg_.run(H("cfgsnap.py", port, sid))
        self._step(7, "✅ 完成")
        self._status("完成")
        self._post("log", "🎉 全部完成：固件已烧录 + ID=%d + 标准台架配置" % sid)

    def check(self):
        if self.fg is None or self.busy:
            return
        threading.Thread(target=self._check_worker, daemon=True).start()

    def _check_worker(self):
        fg_ = self.fg
        fg_.log = lambda s="": self._post("log", s)
        self._post("log", "=" * 72)
        self._post("log", "检查调试器 / 芯片…")
        if fg_.pick_probe() is None:
            self._post("log", "❌ 找不到调试器（CMSIS-DAP / ST-Link 都试过）")
            return
        st = fg_.chip_state()
        self._post("log", "  chip_state = %s（ok=已解锁可读写；locked=原厂锁片要解锁；none=没连上）" % st)
        if st == "ok":
            rc, out = fg_.run(fg_.helper_cmd("fwcheck.py", self.e_bin.get().strip()),
                              show=False)
            self._post("log", out)


if __name__ == "__main__":
    if fg is not None:
        fg.run_helper_if_requested()          # 打包成 exe 时，助手脚本靠这个分派
    if "--selftest" in sys.argv:
        # 打包后的自检：建一次窗口，把结果写文件（--windowed 的 exe 没有控制台）
        root = tk.Tk()
        app = App(root)
        root.update()
        n = [0]

        def _cnt(w):
            n[0] += 1
            for c in w.winfo_children():
                _cnt(c)

        _cnt(root)
        txt = ("SELFTEST OK  widgets=%d  frozen=%s  app_dir=%s  flash_gui=%s  "
               "openocd=%s  ports=%s  manual=%s\n"
               % (n[0], getattr(sys, "frozen", False), app_dir(),
                  "有" if fg else "无",
                  "有" if (fg and fg.find_openocd()) else "无",
                  ",".join(app.ports()) or "无",
                  ",".join(f for f in os.listdir(app_dir()) if f.startswith("舵机使用说明书"))
                  or "无"))
        with open(os.path.join(os.path.expanduser("~"), "_selftest_result.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write(txt)
        print(txt)
        root.destroy()
        sys.exit(0)
    root = tk.Tk()
    App(root)
    root.mainloop()
