#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞特 SCS 舵机调试上位机（Mac 本地跑，图形界面）

功能：
  * 选串口 / 连接（默认 500000）
  * PING / 读 ID
  * 实时显示"当前位置"（0~4095）+ 进度条
  * 目标位置滑条 + 发送；扭矩开/关；最大力矩；速度/加速度
  * ★ 力控（v5.47+）：模式切换（位置/轮速/力矩）、力矩模式目标电流 mA（v1.08 起是开环）、
    力矩软限速、估计电流实时显示
  * 常用寄存器表格：读 / 写 / 一键读全部
    ★ 2026-10-12：表里**只留固件真的会读/会写的地址**。以前挂在表尾的
    "无实现/已删除"（7/37/39/67/72/78/79/80/89/90/91/94/95/97/98/99/100/106/109/110/
    112/117/123/124/125/127/143/144）连界面控件一起删了 —— 判定是机器扫源码
    (`tmp_ab/regs_dead_scan.py`)：固件里没有读路径 = 写了没效果。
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
import contextlib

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
    # ★ 2026-10-12 定稿口径（用户要求："已经移除的寄存器就别留着"）：
    #   表里**只留固件真的会读（写了有影响）或真的会写（读得到值）的地址**。
    #   删掉的都是"写了没有任何效果"的死旋钮 —— 判定不是看注释，是机器扫源码
    #   （`tmp_ab/regs_dead_scan.py`：固件里没有读路径 = 死；只在 `#if DEBUG_BUILD`
    #   块里 = 出货固件压根没编进去）。要再加回来先跑那个脚本确认它有读路径。
    # ================= 身份 / 通信 =================
    ("版本低(只读)", 3, 1, "固件自报主版本；v1.07 ⇒ 1"),
    ("版本高(只读)", 4, 1, "固件自报次版本；v1.07 ⇒ 7。读 3/4 就知道手上这颗是哪版"),
    ("ID", 5, 1, "写后断电仍保留"),
    ("波特率码", 6, 1, "0=1M 1=500k 2=250k 3=128k（改完立刻生效，掉电保存）"),
    ("应答开关", 8, 1, "1=写命令也回 ACK；0=只有 READ/PING 回（多机高频控制时省带宽）"),
    ("锁", 48, 1, "1=配置寄存器只读（写配置前先写 0）"),
    ("方向开关", 29, 1, "0/1：位置方向整个反过来（机械装反了用；掉电保存）"),
    ("方向自检结果", 75, 1, "1=正向 2=反向 0=还没测过（上电自检后写回，掉电保存）"),
    ("★总线驱动模式", 76, 1, "★1=平时高阻（多机总线必需） 0=一直推挽驱动（单机）"),
    # ================= 限位 / 保护 =================
    ("角度下限", 9, 2, "默认 540"),
    ("角度上限", 11, 2, "默认 3800"),
    ("过温阈值", 13, 1, "0=关（默认）"),
    ("过压阈值", 14, 1, "0.1V"),
    ("欠压阈值", 15, 1, "0.1V"),
    ("最大力矩", 16, 2, "0-1000（飞特刻度，1000=100% 占空比上限）"),
    ("力矩上限缩放", 81, 1, "默认 77：lim1000 = 16/17 的值 × 本值 / 256 × 10/3"),
    ("保护基准(只读)", 160, 1, "上电第一次采到电压后置 1（配合 156-159 看基准）"),
    ("电压基准低(只读)", 156, 2, "上电以来 12 位电压最小 ADC 原值"),
    ("电压基准高(只读)", 158, 2, "上电以来 12 位电压最大 ADC 原值"),
    # ================= 位置环 =================
    ("P", 21, 1, "位置→速度增益；飞特原值 32"),
    ("D", 22, 1, "微分增益；飞特原值 32"),
    ("I", 23, 1, "积分增益；飞特原值 4（我们出厂 0）"),
    ("最小启动力", 24, 1, "punch，默认 16"),
    ("正转死区", 26, 1, "counts，默认 4"),
    ("反转死区", 27, 1, "counts，默认 4"),
    ("微分分频", 28, 1, "默认 100 拍（0=100）；飞特原值 20"),
    ("微分阈值", 32, 1, "|误差差分| 小于它清零，默认 4（0=4）"),
    ("I 限幅", 35, 1, "I 项输出上限 = 本值 × 4；0=不限"),
    ("I 门控掩码", 113, 1, "默认 0x27：bit0 过压/欠压、bit2 过温、bit5 堵转 ⇒ 任一置位就冻结积分；0xFF=关这道门（A/B 用）。★v1.07 之前它每拍被「原始电流」上报冲掉，现在不会了"),
    # ================= 规划器 / 保持 =================
    ("模式", 33, 1, "0=位置 1=轮模式 3=**开环力矩**（目标写 42/43，单位 mA 带符号；v1.08 起是开环换算，**没有真实电流反馈**，别做力控闭环）"),
    ("扭矩使能", 40, 1, "1=开 0=松力"),
    ("加速度", 41, 1, "1 单位=1000 counts/s²；0=最大（≈60000）"),
    ("目标位置", 42, 2, "模式0=目标 counts 0-4095；模式3=目标电流 mA（带符号）"),
    ("目标时间", 44, 2, "ms，0=不限"),
    ("目标速度", 46, 2, "1 单位=0.352°/s（=3.9 counts/s）；0=不限"),
    ("规划减速", 71, 1, "0xFF=关（出厂默认：减速只由梯形 dstop 负责）；0=默认 8"),
    ("规划器目标来源", 102, 1, "0xFF=按内部规划目标 tgt 算剩余距离；否则按实测位置"),
    ("落地修正开关", 103, 1, "0xFF=关（出厂默认）；其它值=末端 ±8 counts 内用 √ 律收尾"),
    ("保持带", 132, 1, "counts；0xFF=0（有误差就纠正）；0=默认 24"),
    ("静止锁位", 153, 1, "=0(默认) 静止时把上报位置钉住（防 ±1 抖动）；★v1.09 起【失能】或【真挪动 ≥2 counts】会自动放锁 ⇒ 手掰关节读数是实时的；=1 干脆不锁"),
    ("上报迟滞", 152, 1, "位置读数变化 ≥ 本值才更新；0=默认 1 counts"),
    ("上报低通移位", 131, 1, "默认 2；≥8=直通（不滤）"),
    # ================= 前馈 / 观测 =================
    ("库仑摩擦台阶", 134, 1, "%占空比；0xFF=关；0=默认 100（10%）。低速「启动台阶」靠它，低速掉电压那一档电流也是它"),
    ("粘滞速度前馈", 135, 1, "|参考速度| × 本值 / 64；0 或 0xFF=关；默认 112"),
    ("位置观测器上报", 92, 1, "≠0 时上报位置用观测器输出（出厂 77=开）；0=直接用实测"),
    ("速度观测器β", 93, 1, "×256；默认 12"),
    ("速度测量来源", 139, 1, "0=差分测量（默认） 1=观测器 g_obs_v"),
    ("软着陆", 150, 1, "0xFF=关（出厂默认）；其它=末端斜坡拍数（实测拖慢流式，所以默认关）"),
    ("空闲休眠", 151, 1, "=2 时启用：静止 2500 拍后自动松力（g_nsleep=0）；0=关（默认）"),
    ("流式判断开关", 101, 1, "0xFF=关掉流式跟踪（只按普通目标走）"),
    ("波特率微调", 77, 1, "带符号 ±12：微调 UART 分频（0=不微调）"),
    # ================= 总线 / 行程 / 上电 =================
    ("★上电目标位置", 73, 2, "★上电就走到这里；65535=保持当前位置（默认：不归中、不动）"),
    ("位置重映射", 82, 1, "1=把 83-86 的窗口拉伸到 0..4095；0=直接用电位器 counts（默认）"),
    ("行程窗口低", 83, 2, "配合 82=1；0xFFFF=改用角度下限 9-10"),
    ("行程窗口高", 85, 2, "配合 82=1；0xFFFF=改用角度上限 11-12"),
    ("PWM频率档", 87, 1, "0=20kHz(默认) 1=26.7k 2=40k 3=16k。★这会同时改控制拍长（20kHz 时 8 个周期 = 0.4ms）"),
    ("换向消隐拍数", 88, 1, "0=默认 15 拍；0xFF=关掉消隐"),
    ("消隐触发阈值", 105, 1, "上一拍占空比 ≥ 它才做换向消隐；0=默认 60；0xFF=永远消隐"),
    ("ADC普查通道", 108, 1, "调试：把电位器 ADC 换成别的 MUXPOS；0xFF=关（默认）"),
    # ================= 模式扩展 =================
    ("力矩模式限速", 126, 1, "×25 counts/s；0=默认 3200；0xFF=不限（空载会飞，慎用）"),
    # ================= 状态 LED =================
    ("LED 效果", 119, 1, "0-8。★写这一格会复位 LED 相位 ⇒ 用 ID=254 广播写一次 = 全总线同步（v1.06 起；见 LED 区第二行三个按钮）"),
    ("LED 掩码", 107, 1, "bit0=PA17 bit1=PA22 bit2=PA23；0 或 >7 都按三颗都用"),
    ("LED 调试钩子", 104, 1, "bit0=1 调试器接管时灭灯（默认）"),
    ("LED 外部输入", 123, 1, "bit0：LED 效果 4（外部开关）用它 —— 写 1 = 常亮。其余位无实现"),
    # ================= 运行读数（只读上报） =================
    ("当前位置(只读)", 56, 2, "0-4095（读数受 92/131/152/153 影响）"),
    ("当前速度(只读)", 58, 2, "0-1000（和 46 同尺度）"),
    ("当前负载(只读)", 60, 2, "0-200（由电流估计器写：|估计电流|×103/1024）"),
    ("电压(只读)", 62, 1, "0.1V（9V 读 90）。系数 130 是估的，要准用 147/148 标定"),
    ("温度(只读)", 63, 1, "只作趋势；板载传感器未校准"),
    ("移动标志(只读)", 66, 1, "1=正在动"),
    ("估计电流(只读)", 121, 2, "带符号 mA。估计式 I=(V·duty−Ke·ω)/R，不是实测采样"),
    ("估计电流(镜像)", 64, 2, "和 121/122 同一份（为了一条 SYNC_READ 读全）"),
    ("负载(镜像)", 69, 2, "和 60/61 同一份。★v1.07 前被 PWM 探针污染过（读到的是占空比），现在干净"),
    ("施加占空比(只读)", 114, 2, "0-300 = 0-100%"),
    ("状态位(只读)", 116, 1, "bit0=在位保持 bit1=流式（固件状态打包）"),
    ("多圈位置(只读)", 136, 2, "轮模式累计位置低 16 位"),
    ("原始电压12位(只读)", 147, 2, "0.0317V/格（按系数 130）。标定电压系数就用它对电源读数"),
    ("原始电流×8(只读)", 140, 2, "低噪声 aux_cur 累加原值。★v1.07 从 112/113 搬来（113 要留给 I 门控掩码）"),
    # ================= 调试探针（只读，v1.07 重排到空闲地址，不再压在协议寄存器上） =================
    ("探针:输出", 30, 1, "PWM 输出 0-100"),
    ("探针:误差", 31, 1, "死区后误差（带符号 counts）"),
    ("探针:合成duty", 34, 1, "限幅前的合成值"),
    ("探针:生效死区", 38, 1, "当前方向用的死区值"),
    ("探针:状态打包", 54, 1, "bit0 到位带内 bit1 静止0出力 bit2 流式 bit3 goal 很旧"),
    ("探针:规划目标", 145, 2, "规划器内部 tgt（高字节在 145）"),
    ("探针:参考速度", 154, 2, "vel16 Q8 counts/tick（高字节在 154）"),
    ("探针:轮模式sp", 50, 1, "轮模式解析出的 sp 低字节"),
    ("探针:模式锁", 51, 1, "mode*100+lock"),
    ("探针:轮模式duty", 36, 1, "轮模式算出的 duty_pc"),
    ("探针:Flash保存计数", 96, 1, "★v1.10 起：cfg_save() 调用次数（饱和 255），纯 RAM 诊断、不落盘。"
                                 "跑完一轮策略再读它 —— 一直不涨 = 运行时确实没在写 EEPROM"),
    # ================= 调试钩子（固件里确实有读路径，只是平时用不到） =================
    ("电流累加", 111, 1, "≠0 时把 aux_cur 累加进 g.ch_on[0]/[1]（量电流平均值用）"),
]


class Bus:
    def __init__(self):
        self.ser = None
        self.lock = threading.Lock()

    def open(self, port, baud):
        # ★ 2026-10-13：0.05 → 0.02。talk() 是"读一小段、没凑齐就再读"的循环，
        #   端口超时就是它每一轮的最长阻塞时间 ⇒ 设大了会把 wait 顶穿
        #   （比如扫总线本来只想等 8ms，结果每轮阻塞 50ms）。
        self.ser = serial.Serial(port, baud, timeout=0.02)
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
                            payload = buf[len(f):] if buf.startswith(f) else buf
                            if payload and self.frame_ok(payload, dev):
                                return bytes(payload)
                    payload = buf[len(f):] if buf.startswith(f) else buf
                    if payload:
                        return bytes(payload)
            except Exception:
                return b""              # 串口被拔/被关（Errno 9 之类）→ 当没收到，别把线程炸掉
            time.sleep(0.012)          # 两次重试之间给总线一点空隙
        return b""

    def scan_burst(self, ids, gap=0.003, drain=0.03, retry_missed=True):
        """★ 2026-10-13 新增：**连发 PING、最后统一收帧**（扫总览页专用）。

        逐 ID 问一次的瓶颈是 USB 串口驱动交付回帧的延迟（CH343 的 LatencyTimer
        默认 16ms）⇒ 每问一个 ID 最少 ~15ms，扫 1~40 要 0.6s、1~253 要 4s。
        这里相邻 PING 之间只留 gap（3ms，够舵机把回帧发完、又不会在单线总线上撞车），
        回帧最后统一读回来按帧里的 ID 认人 ⇒ 1~40 约 0.15s。
        （可靠性实测：gap=2/3/5ms 各 30 轮，结果和逐 ID 扫**完全一致**。）
        返回 (在线 ID 列表, 耗时秒)。
        """
        if not self.ser:
            return [], 0.0
        ids = list(ids)
        t0 = time.time()
        buf = bytearray()

        def sweep(s, targets):
            for d in targets:
                s.write(self.frame(d, 1))
                s.flush()
                t1 = time.perf_counter()
                n = s.in_waiting
                while n == 0 and time.perf_counter() - t1 < gap:
                    time.sleep(0.0003)               # 别拿 in_waiting 死循环烧 CPU
                    n = s.in_waiting
                if n:
                    buf.extend(s.read(n))
            t1 = time.perf_counter()
            while time.perf_counter() - t1 < drain:
                time.sleep(0.0005)
                n = s.in_waiting
                if n:
                    buf.extend(s.read(n))
                    t1 = time.perf_counter()

        def parse():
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
                    # 过滤单线电阻半双工(TX->1k->RX)产生的 PING 请求回显 (FF FF ID 02 01 CHK)
                    is_echo = (ln == 2 and body[1] == 0x02 and body[2] == 0x01)
                    if not is_echo and body[0] in ids and body[0] not in found:
                        found.append(body[0])
                    i += 4 + ln
                else:
                    i += 1
            return found

        with self.lock:
            if not self.ser:
                return [], 0.0
            old_to = self.ser.timeout
            self.ser.timeout = 0                     # 非阻塞读，靠 in_waiting 看有没有
            try:
                self.ser.reset_input_buffer()
                sweep(self.ser, ids)
                # 没答的再连发一遍（只补没答的）—— 防"那一颗当时正忙、回帧晚了"漏报
                if retry_missed and len(parse()) < len(ids):
                    sweep(self.ser, [d for d in ids if d not in parse()])
            except Exception:
                return [], time.time() - t0
            finally:
                try:
                    self.ser.timeout = old_to
                except Exception:
                    pass
        return parse(), time.time() - t0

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
    # ⚠ 4 是"碰撞指示"，它读的 reg123 固件自己从不写 ⇒ 选它 = 长灭（我们没做碰撞检测）。
    #   保留占位是因为 5~8 的编号必须和固件里的效果号一一对应（列表下标就是写进 reg119 的值）。
    LED_MODES = ["0 原厂计数器（开机默认）", "1 常亮", "2 常灭（关闭）", "3 心跳",
                 "4 碰撞指示(无实现·长灭)", "5 总线活动", "6 点名双闪", "7 故障指示", "8 流水灯"]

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
        # ★★ 2026-10-06 晚：默认从 1 Mbps 改成 **500 kbps**。
        #   实测（10 颗舵机挂同一条总线）：1 Mbps 时上位机收到的回帧被截断成
        #   2~3 字节（PING 期望 6 字节），完整率 **0/32**；切到 500 kbps 后
        #   **32/32 全部完整**。机理：1 Mbps 下每比特只有 1µs，节点一多（总线电容大）
        #   边沿/驱动就来不及建立 —— 固件注释里也写了"内部上拉 20~50kΩ 配总线电容
        #   上升时间 2~5µs，在 1Mbps 下根本来不及拉高"，所以这颗芯片的总线
        #   本来就该用外部强上拉 + 更低波特率。
        #   症状很有迷惑性：**写命令（选 ID 控制）不需要回帧 → 照样能动；
        #   读命令（总览/读数）全靠回帧 → 一颗都扫不到。**
        self.cb_baud = ttk.Combobox(top, values=["500000", "1000000", "250000", "115200"], width=9)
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
        ttk.Button(top, text=" 说明书", command=self.open_manual).pack(side=tk.RIGHT)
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
        fc = ttk.LabelFrame(host, text="力控（电流估计 / 力矩模式 / 力矩软限速）", padding=6)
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
        # ★ 2026-10-12 删掉「重力前馈(127)」和整块「碰撞(123/124/125)」：
        #   这三个地址固件**从不读**（写下去没有任何效果），留着只会误导人。
        #   要加力矩零点偏置用 24（最小启动力）。判定依据：tmp_ab/regs_dead_scan.py
        ttk.Label(f3, text="力矩软限速").pack(side=tk.LEFT)
        self.e_vlim = ttk.Entry(f3, width=6)
        self.e_vlim.insert(0, "0")
        self.e_vlim.pack(side=tk.LEFT, padx=4)
        ttk.Label(f3, text="(×100c/s，0=3200，255=不限)").pack(side=tk.LEFT)
        ttk.Button(f3, text="写入", command=self.send_vlim).pack(side=tk.LEFT, padx=4)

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

        # ---- v1.06 ★ 全总线 LED 同步（广播 ID=254 写 reg119 ⇒ 固件把相位清 0）----
        f5b = ttk.Frame(lf)
        f5b.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(f5b, text="★全总线同步",
                  foreground="#0a5").pack(side=tk.LEFT)
        ttk.Button(f5b, text="广播应用(效果+掩码)",
                   command=self.set_led_all).pack(side=tk.LEFT, padx=4)
        ttk.Button(f5b, text="广播重同步一次",
                   command=self.set_led_resync).pack(side=tk.LEFT, padx=4)
        self.var_ledauto = tk.BooleanVar(value=False)
        ttk.Checkbutton(f5b, text="每 5s 自动重同步", variable=self.var_ledauto,
                        command=self.set_led_auto).pack(side=tk.LEFT, padx=8)
        ttk.Label(f5b, text="（广播后所有在线舵机同时从相位 0 起算；晶体 ±30ppm，"
                            "一分钟漂移 <2ms，所以放着不动也能一直齐）",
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

        ★ 2026-10-06 加：**USB 串口排前面，蓝牙/虚拟串口排后面**。
          实测 Windows 上默认选中了 COM6（蓝牙口），一开就报"信号灯超时时间已到"，
          而舵机总线是 COM3(CH343)。蓝牙口 hwid 是 BTHENUM\\…、USB 转串口是 USB VID:PID=…，
          用这个区分。
          （flash_gui.py 里有一份同样的 list_ports()，两处都要改 —— 上次只改了那边。）
        """
        comps = []
        try:
            import serial.tools.list_ports as lp
            comps = list(lp.comports())
        except Exception:                     # noqa: BLE001
            comps = []
        found = [p.device for p in comps if "USB" in (getattr(p, "hwid", "") or "").upper()] + \
                [p.device for p in comps if "USB" not in (getattr(p, "hwid", "") or "").upper()]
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
            self.say("[!] 当前模式=%d，不是力矩模式 —— 写 42-43 会被当成【目标位置】，"
                     "舵机会冲过去！先切到力矩模式。" % m)
            return
        ma = max(-1000, min(1000, ma))
        v = ma & 0xFFFF
        self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), 42, [(v >> 8) & 0xFF, v & 0xFF])
        self.say("力矩目标 %+d mA -> %s" % (ma, r.hex(" ")))

    def send_vlim(self):
        v = max(0, min(255, self._int(self.e_vlim, 0)))
        self.bus.write(self.dev(), 48, [0])
        r = self.bus.write(self.dev(), 126, [v])
        self.say("力矩软限速 %d（≈%s counts/s）-> %s"
                 % (v, "3200(默认)" if v == 0 else ("不限" if v == 255 else v * 25), r.hex(" ")))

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

    # ---- v1.06 ★ 全总线 LED 同步（广播写 119；固件在收到写 119 时把相位清 0）----
    def led_bcast_effect(self, mode, mask=None):
        """广播(ID=254)写 LED 效果寄存器 119（顺带可选写掩码 107）。

        为什么要广播：固件 v1.06 起，**只要有人写 119 就把 LED 相位清 0**。
        一条广播帧到达总线上每一颗的时间差只有几十 µs（1M 波特 7 字节），
        所以全总线会在同一瞬间从 0 开始走同一个花样 —— 这就是"同步"。
        广播不回 ACK（协议规定），所以用 send_raw 只发不等。
        """
        if not self.bus.ser:
            self.say("先点【连接】打开串口")
            return False
        self._led_mode_cache = mode & 0xFF          # 自动重同步线程用它，别跨线程读 Tk
        self.bus.send_raw(self.bus.frame(0xFE, 3, bytes([119, mode & 0xFF])), wait=0.008)
        if mask is not None:
            self.bus.send_raw(self.bus.frame(0xFE, 3, bytes([107, mask & 0xFF])), wait=0.008)
        return True

    def set_led_all(self):
        mode = self.cb_led.current() & 0xFF
        mask = max(0, min(7, self._int(self.e_ledmask, 7)))
        if self.led_bcast_effect(mode, mask):
            self.say("★全总线 LED -> %s（广播 reg119=%d、reg107=%d，相位已同步）"
                     % (self.LED_MODES[mode] if mode < len(self.LED_MODES) else "?", mode, mask))

    def set_led_resync(self):
        """不改效果，只重发一次广播 ⇒ 让所有舵机（含中途上电/重启的）重新对齐相位。"""
        mode = getattr(self, "_led_mode_cache", self.cb_led.current()) & 0xFF
        if self.led_bcast_effect(mode):
            self.say("★全总线 LED 相位已重置（广播 reg119=%d，值没变也会归零相位）" % mode)

    def set_led_auto(self):
        """每 5s 自动广播一次 119，把"中途重启/长跑漂移"的舵机拉回同一相位。"""
        if self.var_ledauto.get():
            if getattr(self, "_led_auto_th", None) and self._led_auto_th.is_alive():
                return
            self._led_auto_stop = False
            th = threading.Thread(target=self._led_auto_loop, daemon=True)
            th.start()
            self._led_auto_th = th
            self.say("LED 自动重同步：开（每 5s 广播一次 reg119）")
        else:
            self._led_auto_stop = True
            self.say("LED 自动重同步：关")

    def _led_auto_loop(self):
        while not getattr(self, "_led_auto_stop", True):
            time.sleep(5.0)
            if getattr(self, "_led_auto_stop", True) or not self.bus.ser:
                continue
            mode = getattr(self, "_led_mode_cache", 0) & 0xFF
            self.bus.send_raw(self.bus.frame(0xFE, 3, bytes([119, mode])), wait=0.008)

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
            self.say("[!] 当前模式=%d，不是位置模式 —— 42-43 现在被解释成【目标电流 mA】，"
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
            # ★ 2026-10-12：砍掉两条没用的读 ——
            #   · reg100（LED 状态）：纯粹是"把 LED 几颗亮着"回报给界面看，界面也不做任何事，
            #     每轮白白占 1 个读事务；LED 想看就直接看灯/用效果 6 点名双闪。
            #   · 112/113（旧「原始电流×8」）：v1.07 已经搬到 140/141，这里解析出来的 raw 从来没人用；
            #     占空比只需要 114/115，所以这一条改读 (114, 2)。
            d = self.bus.read(self.dev(), 56, 15)      # 56..70  位置/速度/负载/电压/温度/移动/旧电流
            d2 = self.bus.read(self.dev(), 114, 2)     # 114..115 施加占空比
            d3 = self.bus.read(self.dev(), 121, 2)     # 121..122 估计电流 mA
            dm = self.bus.read(self.dev(), 33, 1)      # 33       当前模式
            pos = spd = ld = volts = tmp = mov = cur = None
            duty = ima = mode = None
            if d and len(d) >= 15:
                pos = (d[0] << 8) | d[1]
                spd = (d[2] << 8) | d[3]
                ld = (d[4] << 8) | d[5]
                volts = d[6] / 10.0
                tmp = d[7]
                mov = d[10]
                cur = (d[13] << 8) | d[14]          # 69-70 电流（估计器写，0-200 = 0-2A）
            if d2 and len(d2) >= 2:
                duty = (d2[0] << 8) | d2[1]         # 114-115：施加占空比 0..300
            if d3 and len(d3) >= 2:
                ima = d3[0] << 8 | d3[1]            # 121-122：估计电流（带符号 mA）
                if ima >= 32768:
                    ima -= 65536
            if dm:
                mode = dm[0]
            if pos is not None:
                self.bar["value"] = pos
            self.lbl_pos["text"] = "位置 %-5s   电压 %-5s V   速度 %-5s (0-1000)" % (
                pos, ("%.1f" % volts) if volts is not None else "--", spd)
            self.say_extra("模式 %-4s  估计电流 %-7s mA  占空比 %-5s%%  负载 %-5s  温度 %-3s  移动 %-2s"
                           % ({0: "0位置", 1: "1轮速", 3: "3力矩"}.get(mode, mode),
                              ima, ("%.0f" % (duty / 3.0)) if duty is not None else "--",
                              ld, tmp, mov))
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
                self.say("  [!] 注意：%d 不在限位 %d~%d 里，固件上电时会夹到限位上" % (p, lo_i, hi_i))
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
            t = "[!] 串口还没连接 —— 点上面的【连接】按钮，然后会自动扫描"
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
        self.lbl_ov["text"] = "扫描中 %d~%d …（连发扫：1~40 约 0.5s）" % (lo, hi)
        threading.Thread(target=self._scan_worker, args=(lo, hi), daemon=True).start()

    def _scan_worker(self, lo, hi):
        """★ 2026-10-13 提速（用户："扫描总线太慢了"）。

        原来每个 ID `read(wait=0.05, retries=3)` ⇒ 没人应答的 ID 白等 3×50ms，
        扫 1~40 最慢 **6 秒**。现在：
          ① 先 `Bus.scan_burst()` 连发扫一遍（1~40 约 **0.15s**，实测和逐 ID 扫结果一致）；
          ② 一个都没扫到才退回逐 ID 扫（8ms/ID → 50ms/ID 两层兜底）——
             只有"线没接/波特率不对/总线上真没人"才会走这条。
        """
        found = []
        t0 = time.time()
        found, _ = self.bus.scan_burst(list(range(lo, hi + 1)))
        if not found:
            for wait, retries in ((0.008, 1), (0.05, 2)):
                for i in range(lo, hi + 1):
                    # 读 ID 寄存器，能读回自己才算这颗在。
                    d = self.bus.read(i, 5, 1, wait=wait, retries=retries)
                    if d and d[0] == i:
                        found.append(i)
                if found:
                    break
        self._scan_ms = (time.time() - t0) * 1000.0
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
        ms = getattr(self, "_scan_ms", None)
        self.lbl_ov["text"] = ("扫到 %d 颗：%s%s" % (len(found), ", ".join(map(str, found)),
                                                   ("（%.1fs）" % (ms / 1000.0)) if ms else "")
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
            self.lbl_stat["text"] = "ID %d   %s   [!] 离线" % (self.sid, self.ver)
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
            self.warn = ("[!] 当前模式=%d 不是位置模式，没发（42-43 现在是目标电流）" % m, "#c00")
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


class _LogWriter:
    """把 bus_flash 的 print 输出重定向进烧录页的日志（它用 print 打进度、还带 \r）。"""

    def __init__(self, post):
        self.post = post
        self.buf = ""

    def write(self, s):
        self.buf += s.replace("\r", "\n")
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self.post("log", "  " + line.rstrip())

    def flush(self):
        if self.buf.strip():
            self.post("log", "  " + self.buf.strip())
        self.buf = ""


class FlashPage:
    """第三页：烧录固件（把原来单独的 flash_gui 集成进这个界面）。

    ★ 为什么烧录前必须把串口断开：
      ① SWD 烧录时内核被 halt/复位，那期间舵机在总线上根本不应答；
      ② 串口被这个界面占着时，烧录后那几步（设 ID / 写配置 / 快照）打不开串口。
      所以本页会先自动断开 → 烧完自动接回（原来的网页版是两个独立进程，互相不知道）。
    """
    STEPS = ["① 连接芯片", "② 解锁：整片擦除", "③ 解锁：写 User Row", "④ 断电重新上电",
             "⑤ 烧录固件", "⑥ 校验 Flash",
             "⑦ 擦配置 + 设 ID", "⑧ 只读复查"]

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
            ttk.Label(host, text="[!] 找不到同目录的 flash_gui.py（%s）\n"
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

        # ================= ★ 信号线（OTA / 串口）升级 =================
        # 复用 tools/bus_flash.py（真机上刷过十几颗、验证过的实现），**按 ID 逐颗**升级：
        # 一颗失败就跳过并记下来，继续下一颗。
        ota = ttk.LabelFrame(host, text="信号线（OTA / 串口）升级 —— 按 ID 逐颗升级，失败就跳过并记录",
                             padding=6)
        ota.pack(fill=tk.X, padx=6, pady=4)
        r1 = ttk.Frame(ota)
        r1.pack(fill=tk.X)
        ttk.Label(r1, text="扫描 ID 范围").pack(side=tk.LEFT)
        self.e_ota_lo = ttk.Entry(r1, width=5)
        self.e_ota_lo.insert(0, "1")
        self.e_ota_lo.pack(side=tk.LEFT, padx=2)
        ttk.Label(r1, text="~").pack(side=tk.LEFT)
        self.e_ota_hi = ttk.Entry(r1, width=5)
        self.e_ota_hi.insert(0, "32")
        self.e_ota_hi.pack(side=tk.LEFT, padx=2)
        ttk.Label(r1, text="　或指定 ID（逗号分隔，留空=用范围）").pack(side=tk.LEFT)
        self.e_ota_ids = ttk.Entry(r1, width=20)
        self.e_ota_ids.pack(side=tk.LEFT, padx=4)
        self.var_ota_verify = tk.BooleanVar(value=True)
        ttk.Checkbutton(r1, text="逐页校验（慢一点、但能发现假 ACK）",
                        variable=self.var_ota_verify).pack(side=tk.LEFT, padx=8)

        r2 = ttk.Frame(ota)
        r2.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(r2, text="只扫描总线", command=self.ota_scan).pack(side=tk.LEFT)
        self.btn_ota = ttk.Button(r2, text="▶ OTA 升级（用上面那栏的固件）", command=self.ota_start)
        self.btn_ota.pack(side=tk.LEFT, padx=6)
        ttk.Label(r2, text="升级走信号线、不用调试器；固件就用上面「固件」那一栏的路径。"
                          "注意：只升级**当前波特率**能应答的那些舵机。",
                  foreground="#666").pack(side=tk.LEFT, padx=8)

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
            self.lbl_bin["text"] = "%.1f KB [OK]" % (os.path.getsize(p) / 1024.0)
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

    # ---------------- ★ OTA：信号线（串口）升级 ----------------
    @staticmethod
    def _load_bus_flash():
        """找到并导入 tools/bus_flash.py。

        OTA 的协议实现就在它里面，而且那套代码在真机上刷过十几颗（204 页写 + 逐页校验 + 坏页补写），
        所以这里**复用它**，不另写一份协议。
        """
        import importlib.util
        cands = []
        if fg is not None:
            cands += [os.path.join(fg.SCRIPTS, "bus_flash.py"),
                      os.path.join(os.path.dirname(fg.SCRIPTS), "tools", "bus_flash.py")]
        here = os.path.dirname(os.path.abspath(__file__))
        cands += [os.path.join(here, "bus_flash.py"),
                  os.path.join(os.path.dirname(here), "tools", "bus_flash.py")]
        for p in cands:
            if os.path.isfile(p):
                spec = importlib.util.spec_from_file_location("bus_flash", p)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
        return None

    def _ota_args(self):
        """把界面参数读出来（必须在主线程读；worker 里别碰 Tk）。返回元组或 None"""
        try:
            lo = int(self.e_ota_lo.get() or 1)
            hi = int(self.e_ota_hi.get() or 32)
        except Exception:
            messagebox.showerror("ID 范围不对", "扫描范围要写整数，比如 1 ~ 32")
            return None
        txt = self.e_ota_ids.get().strip()
        only = [int(t, 0) for t in txt.replace(",", " ").split() if t] if txt else []
        path = self.e_bin.get().strip()
        if not os.path.exists(path):
            messagebox.showerror("固件不存在", path)
            return None
        port = self._port()
        if not port:
            messagebox.showerror("没有串口", "最上面那条工具栏里先选串口")
            return None
        return (lo, hi, only, bool(self.var_ota_verify.get()), path, port,
                int(self.app.cb_baud.get()))

    def ota_scan(self):
        if self.busy:
            return
        a = self._ota_args()
        if not a:
            return
        lo, hi, only, _verify, _path, port, baud = a
        self._set_busy(True)
        self._post("status", "扫描中…")
        threading.Thread(target=self._ota_scan_worker, args=(port, baud, lo, hi, only),
                         daemon=True).start()

    def _ota_scan_worker(self, port, baud, lo, hi, only):
        bf = self._load_bus_flash()
        was_open = bool(self.bus.ser)
        try:
            if bf is None:
                self._post("log", "[FAIL] 找不到 tools/bus_flash.py（OTA 实现就在它里面）")
                return
            if was_open:
                self.bus.close()
                self._post("conn", False)
            ser = serial.Serial(port, baud, timeout=0.02)
            time.sleep(0.15)
            found = list(only) or bf.scan(ser, lo, hi)
            ser.close()
            self._post("log", "[OK] %s @%dHz 在线 ID：%s"
                       % (port, baud, found or "(一个都没有 —— 检查上电/串口/波特率)"))
        except Exception as e:
            self._post("log", "[FAIL] 扫描失败：%r" % (e,))
        finally:
            self._post("busy", False)
            self._post("status", "就绪")
            if was_open:
                try:
                    self.bus.open(port, baud)
                    self._post("conn", True)
                    self._post("rescan")
                except Exception as e:
                    self._post("log", "串口接回失败：%r" % (e,))

    def ota_start(self):
        if self.busy:
            return
        a = self._ota_args()
        if not a:
            return
        lo, hi, only, verify, path, port, baud = a
        self._set_busy(True)
        self._post("status", "OTA 升级中…")
        threading.Thread(target=self._ota_worker,
                         args=(path, port, baud, lo, hi, only, verify), daemon=True).start()

    def _ota_worker(self, path, port, baud, lo, hi, only, verify):
        """按 ID 逐颗升级；一颗失败就**跳过并记下来**，继续下一颗。"""
        bf = self._load_bus_flash()
        was_open = bool(self.bus.ser)
        okl, badl = [], []
        try:
            if bf is None:
                self._post("log", "[FAIL] 找不到 tools/bus_flash.py（OTA 实现就在它里面）")
                return
            # ★ 2026-10-12：整片镜像（boot+app，0x3F00）要先切出 app 段（0x0C00~0x3F00），
            #   bus_flash 只认 app；否则它会直接报"固件 > app 区"。
            apath = fg.app_only_path(path) if fg is not None else path
            if apath != path:
                self._post("log", "（%s 是整片镜像 → 已切出 app 段 0x%X~0x%X 再 OTA）"
                           % (os.path.basename(path), fg.APP_BASE, fg.CFG_ADDR))
            image = open(apath, "rb").read()
            cap = bf.APP_END - bf.APP_BASE
            if len(image) > cap:
                self._post("log", "[FAIL] 固件 %d 字节 > app 区 %d 字节" % (len(image), cap))
                return
            self._post("log", "=" * 72)
            self._post("log", "OTA（信号线）升级：%s  %d 字节（app 区 %d 字节，%d 页）"
                       % (os.path.basename(path), len(image), cap, cap // bf.PAGE))
            if was_open:
                self._post("log", "[!] 升级期间要独占串口 → 先自动断开（完事自动接回）")
                self.bus.close()
                self._post("conn", False)
            ser = serial.Serial(port, baud, timeout=0.02)
            time.sleep(0.15)
            ids = list(only)
            if not ids:
                ids = bf.scan(ser, lo, hi)
                self._post("log", "[OK] %s @%dHz 在线：%s" % (port, baud, ids or "(空)"))
            if not ids:
                self._post("log", "[FAIL] 没找到可升级的舵机（上电？串口/波特率对不对？）")
                return
            for k, d in enumerate(ids, 1):
                self._post("log", "—— [%d/%d] ID %d ——" % (k, len(ids), d))
                self._post("status", "OTA %d/%d（ID %d）…" % (k, len(ids), d))
                ser = bf.set_baud(ser, port, baud)     # 每颗都从 app 波特率开始
                buf = _LogWriter(self._post)
                try:
                    with contextlib.redirect_stdout(buf):
                        ok, ser = bf.flash_one(ser, d, image, verify=verify)
                except Exception as e:
                    ok = False
                    self._post("log", "  [FAIL] ID %d 异常：%r" % (d, e))
                finally:
                    buf.flush()
                if ok:
                    okl.append(d)
                else:
                    badl.append(d)
                    self._post("log", "  [SKIP] ID %d 升级失败 —— 跳过，继续下一个" % d)
                    try:
                        # 失败的舵机可能停在 bootloader（250k）⇒ 切回 app 波特率，
                        # 否则下一颗也会刷不了（和 bus_flash.py 的 main() 一样）
                        ser = bf.set_baud(ser, port, baud)
                    except Exception as e:
                        self._post("log", "  [!] 串口切回 %d 失败，后面先停：%r" % (baud, e))
                        break
            try:
                ser.close()
            except Exception:
                pass
            self._post("log", "")
            self._post("log", "===== OTA 汇总：成功 %d 颗 %s ；失败 %d 颗 %s"
                       % (len(okl), okl or "[]", len(badl), badl or "[]"))
            if badl:
                self._post("log", "  （失败的可以直接再点一次 OTA：它们多半停在 bootloader，"
                                  "重连上就能继续刷）")
        except Exception as e:
            self._post("log", "[FAIL] OTA 流程异常：%r" % (e,))
        finally:
            self._post("busy", False)
            self._post("status", "OTA 完成" if not badl else "OTA 完成（有失败，见日志）")
            if was_open:
                try:
                    self.bus.open(port, baud)
                    self._post("conn", True)
                    self._post("log", "串口已自动接回 %s" % port)
                    self._post("rescan")
                except Exception as e:
                    self._post("log", "串口接回失败：%r" % (e,))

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
            self._post("log", "[!] 烧录期间不能占着串口（SWD 会把内核停住）→ 先自动断开")
            bus.close()
            self._post("conn", False)
        try:
            self._flow(fg_, mode, probe, sid, path, port, baud)
        except Exception as e:                        # noqa: BLE001
            self._post("log", "[FAIL] 流程异常：%r" % (e,))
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
    def _flow(self, fg_, mode, probe, sid, path, port, baud=1000000):
        H = fg_.helper_cmd            # 跑助手脚本（跨平台 + 支持打包后的 exe）
        info = fg_.bin_info(path)
        self._post("log", "=" * 72)
        if not info:
            self._post("log", "[FAIL] 固件文件不存在：%s" % path)
            self._status("失败")
            return
        self._post("log", "固件：%s  (%d 字节, sha256 %s…)" % (info[0], info[1], info[2][:16]))
        self._post("log", "目标 ID：%d   串口：%s   模式：%s   调试器：%s" % (sid, port, mode, probe))

        # ① 连接
        self._step(0, " 检查中")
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
            self._step(0, "[FAIL] 调试器没插")
            self._post("log", "[FAIL] 找不到调试器（CMSIS-DAP 和 ST-Link 都试过了）—— 插到 Mac 的 USB 上")
            self._status("失败")
            return
        self._post("log", "调试器：%s [OK]" % ("ST-Link" if kind == "stlink" else "CMSIS-DAP (free-dap)"))
        st = fg_.chip_state()
        if st == "noadapter":
            self._step(0, "[FAIL] 调试器没插")
            self._status("失败")
            return
        if st == "none":
            self._step(0, "[FAIL] 找不到芯片")
            self._status("失败")
            return
        self._step(0, "[OK] 已连接" + ("（已解锁）" if st == "ok" else "（未解锁）"))

        # ②③④ 解锁
        if mode == "fresh":
            need_unlock = True
        elif mode == "used":
            need_unlock = False
            if st != "ok":
                self._post("log", "[!] 这颗当前未解锁，但你选了「只烧录（绝不动熔丝）」")
        else:
            need_unlock = (st != "ok")
            if not need_unlock:
                self._post("log", "（已解锁 → 直接烧录，跳过整片擦除/写熔丝/断电重上电）")
        if need_unlock:
            if kind == "stlink":
                self._step(1, "[FAIL] ST-Link 解不了锁")
                self._post("log", "[FAIL] 这颗是原厂锁片，必须「整片擦除 + 重写熔丝」—— 要直写 DSU 寄存器"
                                  "（m0.dap apreg），ST-Link 走 HLA 通道做不到。")
                self._post("log", "   → 把 free-dap（CMSIS-DAP）插上，调试器选「自动」再来。")
                self._status("解锁需要 CMSIS-DAP")
                return
            self._step(1, " 擦除中")
            rc, out = fg_.run(fg_.ocd("-f", os.path.join(fg_.SCRIPTS, "samd_local.cfg"),
                                      "-c", "adapter speed 100",
                                      "-f", os.path.join(fg_.SCRIPTS, "dsu_erase.tcl")))
            after = ""
            for line in out.splitlines():
                if "擦后 FLASH" in line and "=" in line:
                    after = line.split("=", 1)[1].strip()
            if not after.lower().startswith("0xffffffff"):
                self._step(1, "[FAIL] 擦除失败")
                self._post("log", "[FAIL] 整片擦除没成功：擦后 FLASH = %s（应该是 0xffffffff）"
                                  " —— 查 SWD 三根线 / 舵机供电 / 有没有别的进程占着调试器"
                                  % (after or "没读到"))
                self._status("失败")
                return
            self._step(1, "[OK] 整片已擦除")
            self._step(2, " 写入中")
            rc, out = fg_.run(fg_.ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                                      "-c", "reset_config none",
                                      "-f", os.path.join(fg_.SCRIPTS, "fix_userrow2.tcl")))
            if "d8e0c8f7" not in out:
                self._step(2, "[FAIL] 写入失败")
                self._post("log", "[FAIL] User Row 没写成功，先别继续")
                self._status("失败")
                return
            self._step(2, "[OK] BOOTPROT=7 / WDT 关")
            self._step(3, " 等你断电上电")
            self._status("请断电→等10秒→上电，然后点【继续】")
            self._post("log", "★ 现在把舵机 6~9V 电源和调试器 USB 都断掉 → 等 10 秒 → 先上舵机电、再插 USB")
            self._post("log", "★ 然后点【继续（已断电重上电）】")
            self._post("cont", True)
            self.cont.clear()
            self.cont.wait()
            self.cont.clear()          # ★ 清掉残留，免得下一次"秒过"这一步
            self._post("cont", False)
            self._step(3, "[OK] 已重新上电")
            self._status("继续…")
            time.sleep(0.8)
        else:
            self._step(1, "— 跳过（已解锁）" if mode != "used" else "— 跳过（只烧录：没动熔丝）")
            self._step(2, "— 跳过")
            self._step(3, "— 跳过")

        # ⑤ 烧录
        self._step(4, " 烧录中")
        # ★ 2026-10-12：走 run_flash() —— 裸 app 会先拼上 boot.bin 写成整片镜像再烧 0x0000，
        #   否则会把 bootloader 冲掉（"烧完总线上问不到"的根因）。不再调 .sh（Windows 没 bash）
        rc, out = fg_.run_flash(path)
        if "Verified OK" not in out:
            self._step(4, "[FAIL] 烧录失败")
            self._post("log", "[FAIL] 烧录失败：若日志里有 NVM lock error，说明熔丝还没重载 —— 断电重上电再来")
            self._status("失败")
            return
        self._step(4, "[OK] 已烧录")

        # ⑥ 校验
        self._step(5, " 校验中")
        # 整片镜像校验整片、裸 app 只校验 app 区（fwcheck 自己按文件长度选地址）
        rc, out = fg_.run(H("fwcheck.py", fg_.compose_full_image(path)[0]))
        if "MATCH" not in out:
            self._step(5, "[FAIL] 不一致")
            self._status("失败")
            return
        self._step(5, "[OK] 哈希一致")

        # ⑦ 设 ID（只改 ID）+ ⑧ 只读复查
        self._step(6, " 重启并等固件启动")
        self._post("log", "  先给芯片一个干净复位，再等它在总线上应答（首次启动会做一次方向自检）…")
        fg_.run(fg_.ocd("-f", "target/at91samdXX.cfg", "-c", "adapter speed 500",
                        "-c", "reset_config none", "-c", "init",
                        "-c", "at91samd dsu_reset_deassert", "-c", "reset halt",
                        "-c", "resume", "-c", "shutdown"), show=False)
        time.sleep(1.5)
        # ★★ 2026-10-12（用户要求："程序都改动了，烧录需要去擦配置"）：
        #    共用 flash_gui.id_only_step() —— 点名擦掉这一颗的配置页（INSTR_RESET）+ 设 ID。
        #    ★ 波特率必须跟着界面走：舵机的波特率存在它自己 EEPROM 里，写死 1M 会
        #      "明明在总线上却问不到"（id_only_step 内部还会自己再兜一圈常用档）。
        if not fg_.id_only_step(port, sid,
                                lambda s="": self._post("log", s),
                                lambda i, t: self._step(i, t),
                                baud=baud):
            self._status("部分完成（擦配置/设 ID 没做成）")
            return
        self._status("完成")
        self._post("log", " 全部完成：固件已烧录 + 校验通过 + 配置已擦新 + ID=%d" % sid)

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
            self._post("log", "[FAIL] 找不到调试器（CMSIS-DAP / ST-Link 都试过）")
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
