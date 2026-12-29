#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bus_flash.py —— 用【信号线】给舵机刷 app 固件（走我们自己设计的 bootloader 协议）。

协议（帧壳和 app 一致：FF FF ID LEN INSTR ... CHK）：
  0x01 PING                              → ACK
  0x02 READ  addr_hi addr_lo len          → 回 flash 内容（升级后逐页校验用）
  0x10 ERASE                              → 擦掉整个 app 区 0x0C00~0x3EFF
  0x11 PAGE  page_hi page_lo + 64 字节     → 写一页（page = (addr-0x0C00)>>6）
  0x12 DONE                               → ACK 之后跳 app

流程（每颗）：app 收 INSTR_BOOT(0x0A) → 写升级 flag → 软复位 → bootloader 开监听窗口
            → 250k ERASE → PAGE×N → 逐页 READ 校验 → DONE → app 起来。

用法:
  python tools\\bus_flash.py --port COM3 --baud 500000 --ids 1,2,3 --bin <app.bin>
  python tools\\bus_flash.py --port COM3 --baud 500000 --scan --bin <app.bin>
  python tools\\bus_flash.py ... --no-verify          # 不逐页校验（快一半）

⚠️ 这个工具需要舵机里已经装着【新版 bootloader】。旧版 bootloader 只认 PING、
   连 ERASE/PAGE/DONE 都没实现 —— 那种必须先用 SWD 刷一次（见 v7.00_bootloader_设计.md）。
"""
import argparse
import os
import sys
import time

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

import serial

# ★ 2026-10-07 布局改动：bootloader 扩到 3KB（要放中断接收 + 环形缓冲），
#   app 从 0x0800 挪到 0x0C00。旧固件（app@0x0800）用 --from-page 之类的
#   参数是刷不了的 —— 那种要先 SWD 刷一次新布局。
APP_BASE = 0x0C00
APP_END = 0x3F00          # 参数区之前
CFG_ADDR = APP_END
PAGE = 64

# ★ 2026-10-07：升级阶段 bootloader 固定跑 250k（1M 下它的轮询收帧丢一半）。
#   app 自己那档波特率不受影响，只是"进升级模式"那一步要用 app 的波特率。
BOOT_BAUD = 250000
# 页写超时压到 45ms：bootloader 回帧本来就不稳（实测约 1/5 丢），
# 靠"快速重试"把丢帧的代价从 300ms 压到 45ms —— 204 页从几分钟降到 ~30s。
PAGE_TIMEOUT, PAGE_TRIES = 0.045, 25

INSTR_PING, INSTR_READ = 0x01, 0x02
INSTR_BOOT, INSTR_ERASE, INSTR_PAGE, INSTR_DONE = 0x0A, 0x10, 0x11, 0x12


def normalize_app_image(image):
    """Return an app-only image at 0x0C00.

    The desktop/Web-flash tools may hand this module either an app-only BIN or
    a complete image containing bootloader + padding + app.  Accept both, but
    never program a complete image as though it started at 0x0C00.
    """
    cap = APP_END - APP_BASE
    # An app-only image can contain arbitrary code bytes at file offset
    # 0x0C00.  Treat any image that fits in the app region as app-only before
    # trying the complete-image signature; otherwise a false-looking word at
    # 0x0C00 silently truncates the first 3 KiB of the application.
    if len(image) <= cap:
        return image
    if len(image) >= APP_BASE + 8:
        boot_sp = int.from_bytes(image[0:4], "little")
        app_sp = int.from_bytes(image[APP_BASE:APP_BASE + 4], "little")
        if (0x20000000 <= boot_sp <= 0x20001000
                and 0x20000000 <= app_sp <= 0x20001000):
            return image[APP_BASE:APP_END]
    raise ValueError(
        "固件 %d 字节 > app 区 %d 字节，且不是 boot@0x0000 + app@0x0C00 的整片镜像"
        % (len(image), cap)
    )


def frame(dev, instr, params=b""):
    body = bytes([dev & 0xFF, len(params) + 2, instr]) + bytes(params)
    return b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])


def set_baud(ser, port, baud):
    """切换串口波特率（升级阶段 bootloader 固定 250k，app 阶段用用户那档）。"""
    try:
        ser.close()
    except Exception:
        pass
    time.sleep(0.08)
    s = serial.Serial(port, baud, timeout=0.02)
    time.sleep(0.08)
    return s


def send_wait(ser, f, dev, timeout=0.2, tries=3):
    """发一帧，等一条完整回帧（FF FF dev LEN ERR ... CHK）。返回 (ok, 原始字节)"""
    for _ in range(tries):
        ser.reset_input_buffer()
        ser.write(f)
        ser.flush()
        t0 = time.time()
        buf = b""
        while time.time() - t0 < timeout:
            r = ser.read(256)
            if r:
                buf += r
                i = buf.find(b"\xff\xff" + bytes([dev]))
                if i >= 0 and len(buf) >= i + 4:
                    ln = buf[i + 3]
                    if len(buf) >= i + 4 + ln:
                        body = buf[i + 2:i + 4 + ln]
                        if ((~sum(body[:-1])) & 0xFF) == body[-1]:
                            return True, bytes(buf[i:i + 4 + ln])
        time.sleep(0.005)
    return False, b""


def read_flash(ser, dev, addr, n):
    for _ in range(8):                          # 回帧同样会丢，多试几次
        ok, raw = send_wait(ser, frame(dev, INSTR_READ,
                                       bytes([(addr >> 8) & 0xFF, addr & 0xFF, n])),
                            dev, timeout=0.06, tries=1)
        if ok:
            # FF FF ID LEN ERR DATA... CHK
            ln = raw[3]
            return raw[5:5 + ln - 2]
    return None


def read_page(ser, dev, addr, page=PAGE, chunk=32):
    """一次读一整页（分 32 字节一段 —— bootloader 单次最多回 32）。"""
    got = b""
    for off in range(0, page, chunk):
        part = read_flash(ser, dev, addr + off, chunk)
        if part is None:
            return None
        got += part
    return got


def scan(ser, lo=1, hi=40):
    """扫 lo~hi 有哪些 ID 在应答。

    ★ 2026-10-13 提速（用户："上位机扫描总线太慢了"）：
      ① 先**连发扫**（相邻 PING 隔 3ms，回帧最后统一读、按帧里的 ID 认人）——
         原来每个 ID `timeout=0.05, tries=2` ⇒ 没人应答的白等 100ms、1~40 要 4s，
         连发扫 1~40 只要 **~0.15s**（实测 30 轮和逐 ID 扫结果完全一致）；
      ② 一个都没扫到才退回逐 ID（8ms/1 次 → 50ms/2 次）兜底。
    """
    lo_ids = list(range(lo, hi + 1))
    # ---- ① 连发扫 ----
    if ser is not None:
        buf = bytearray()

        def _sweep(targets):
            for d in targets:
                ser.write(frame(d, INSTR_PING))
                ser.flush()
                t1 = time.perf_counter()
                n = ser.in_waiting
                while n == 0 and time.perf_counter() - t1 < 0.003:
                    time.sleep(0.0003)        # 别拿 in_waiting 死循环烧 CPU
                    n = ser.in_waiting
                if n:
                    buf.extend(ser.read(n))
            t1 = time.perf_counter()
            while time.perf_counter() - t1 < 0.03:
                time.sleep(0.0005)
                n = ser.in_waiting
                if n:
                    buf.extend(ser.read(n))
                    t1 = time.perf_counter()

        def _parse():
            out, i = [], 0
            while i + 4 <= len(buf):
                if buf[i] != 0xFF or buf[i + 1] != 0xFF:
                    i += 1
                    continue
                ln = buf[i + 3]
                if i + 4 + ln > len(buf):
                    break
                body = bytes(buf[i + 2:i + 4 + ln])
                if ((~sum(body[:-1])) & 0xFF) == body[-1]:
                    if body[0] in lo_ids and body[0] not in out:
                        out.append(body[0])
                    i += 4 + ln
                else:
                    i += 1
            return out

        try:
            old_to = ser.timeout
            ser.timeout = 0
            try:
                ser.reset_input_buffer()
                _sweep(lo_ids)
                # 没答的再连发一遍（只补没答的），防"那一颗当时正忙、回帧晚了"漏报
                missed = [d for d in lo_ids if d not in _parse()]
                if missed:
                    _sweep(missed)
            finally:
                ser.timeout = old_to
        except Exception:
            buf = bytearray()
        out = _parse()
        if out:
            return sorted(out)
    # ---- ② 逐 ID 兜底 ----
    for timeout, tries in ((0.008, 1), (0.05, 2)):
        out = []
        for i in range(lo, hi + 1):
            ok, _ = send_wait(ser, frame(i, INSTR_PING), i, timeout=timeout, tries=tries)
            if ok:
                out.append(i)
        if out:
            return out
    return []


def wait_boot(ser, dev, seconds=15.0, quiet=False):
    """等 bootloader 应答（PING 回 ERR=0 的 ACK）。返回 True/False。"""
    t0 = time.time()
    while time.time() - t0 < seconds:
        ok, raw = send_wait(ser, frame(dev, INSTR_PING), dev, timeout=0.12, tries=1)
        # 帧 = FF FF ID LEN ERR DATA... CHK  ⇒ **ERR 在下标 4**（下标 5 是校验和）
        if ok and len(raw) >= 6 and raw[4] == 0:      # ERR=0 = bootloader（app 会带状态位）
            if not quiet:
                print("        bootloader 已就绪（%.1fs）" % (time.time() - t0))
            return True
        time.sleep(0.05)
    return False


def flash_one(ser, dev, image, verify=True, already_boot=False, from_page=0):
    """返回 (成功?, 当前 ser)。升级阶段会把串口切到 BOOT_BAUD，所以要把 ser 传回去。"""
    image = normalize_app_image(image)
    n_pages = (APP_END - APP_BASE + PAGE - 1) // PAGE
    img = bytearray(image[:APP_END - APP_BASE])
    img += b"\xff" * ((APP_END - APP_BASE) - len(img))
    app_baud = ser.baudrate

    if already_boot:
        if not wait_boot(ser, dev, 20.0):
            print("  ID %-3d [FAIL] 等不到 bootloader" % dev)
            return False, ser
    else:
        # ① 让 app 进升级模式
        # ★ app 的接收是"每个控制拍取一个字节"，主机连发同一帧有时会被它漏掉；
        #   多发几次（每次之间留一点空隙）就稳了。实测 1~3 次内必有一次被接住。
        ok = False
        for _ in range(4):
            ok, _r = send_wait(ser, frame(dev, INSTR_BOOT), dev, timeout=0.3, tries=1)
            if ok:
                break
            time.sleep(0.15)
        if ok:
            time.sleep(0.45)               # 复位 + clock_24m + 开窗口
        else:
            # app 一直没答（多半是上一轮升级中断、它已经停在 bootloader 里了）
            # ⇒ 直接按"已经在 bootloader 里"处理，不要求用户手动加 --already-boot
            print("        app 没应答 INSTR_BOOT —— 按「已在 bootloader 里」继续")
    # ② 切到 bootloader 的固定波特率（250k）再握手 —— 1M 下它收帧丢一半
    ser = set_baud(ser, ser.port, BOOT_BAUD)
    if not wait_boot(ser, dev, 10.0):
        print("  ID %-3d [FAIL] bootloader 不应答（%d 波特）" % (dev, BOOT_BAUD))
        return False, ser

    def erase_all():
        for attempt in range(6):
            ok, _ = send_wait(ser, frame(dev, INSTR_ERASE), dev, timeout=2.0, tries=2)
            if ok:
                return True
            print("        ERASE 没应答 —— 等 bootloader 回来重试（第 %d 次）" % (attempt + 1))
            if not wait_boot(ser, dev, 25.0):
                return False
        return False

    # ③ 擦（bootloader 应答本来就不稳，失败就等它回来重试）
    if not erase_all():
        print("  ID %-3d [FAIL] ERASE 多次无应答" % dev)
        return False, ser

    # ④ 写页：用"短超时 + 多次重试"（45ms × 25 次）。
    #    bootloader 丢帧是常态（约 1/5），但重试一次只要 45ms，
    #    比 300ms 超时快 6 倍 —— 204 页实测 ~30s。
    t0 = time.time()
    p = from_page
    retries = 0
    while p < n_pages:
        data = img[p * PAGE:(p + 1) * PAGE]
        f = frame(dev, INSTR_PAGE, bytes([(p >> 8) & 0xFF, p & 0xFF]) + data)
        ok, _ = send_wait(ser, f, dev, timeout=PAGE_TIMEOUT, tries=PAGE_TRIES)
        if not ok:
            # 极端情况：bootloader 被看门狗复位了，窗口会重开
            if not wait_boot(ser, dev, 12.0):
                print("  ID %-3d [FAIL] 第 %d 页起失联" % (dev, p + 1))
                return False, ser
            continue
        if p % 40 == 0 or p == n_pages - 1:
            print("        写入 %3d/%d 页" % (p + 1, n_pages), end="\r", flush=True)
        p += 1
    print("        写入 %d/%d 页完成（%.1fs）" % (n_pages, n_pages, time.time() - t0))

    # ⑤ 逐页校验
    if verify:
        # ★★ 2026-10-07：**必须"校验 + 补写"循环**。
        #   实测（SWD 把 flash 读回来逐字节比对）：bootloader 有时会"假 ACK"——
        #   回了 ACK 但那一页实际没写进去（我们这次丢掉的是第 191~194 页，
        #   正好是 app 的尾巴 ⇒ app 缺尾巴，一开机就卡在 Default_Handler）。
        #   所以写完必须回读核对，坏页重写，最多 5 轮。
        # ★★ 实测结论（2026-10-07）：
        #   · bootloader 回 ACK ⇒ 这一页一定写对了（读回来逐字节一致）；
        #   · bootloader 没回（超时）⇒ 这一页一个字节都没写（读回来是 0xFF）。
        #   ⇒ 所以不需要整片重擦，只要**按页重试**：某页写失败就再发一次，
        #     直到读回一致。分 4 轮全片读回，把还不对的页重发。
        for rnd in range(6):
            bad = []
            for p in range(n_pages):
                addr = APP_BASE + p * PAGE
                want = bytes(img[p * PAGE:(p + 1) * PAGE])
                got = read_page(ser, dev, addr)
                if got != want:
                    bad.append(p)
            if not bad:
                print("        逐页校验通过（%d 页，第 %d 轮）" % (n_pages, rnd + 1))
                break
            print("        第 %d 轮：%d 页不符 %s —— 逐页重发" % (rnd + 1, len(bad), bad[:6]))
            for p in bad:
                data = img[p * PAGE:(p + 1) * PAGE]
                f = frame(dev, INSTR_PAGE, bytes([(p >> 8) & 0xFF, p & 0xFF]) + data)
                ok, _ = send_wait(ser, f, dev, timeout=PAGE_TIMEOUT, tries=PAGE_TRIES)
                if not ok and not wait_boot(ser, dev, 12.0):
                    print("  ID %-3d [FAIL] 重发第 %d 页时失联" % (dev, p + 1))
                    return False, ser
            time.sleep(0.1)
        else:
            print("  ID %-3d [FAIL] 6 轮重发后仍有坏页" % dev)
            return False, ser

    # ⑥ DONE → 跳 app
    ok, _ = send_wait(ser, frame(dev, INSTR_DONE), dev, timeout=0.3, tries=3)
    if not ok:
        print("  ID %-3d [WARN] DONE 没收到 ACK（但固件多半已经写好了）" % dev)
    time.sleep(0.5)
    ser = set_baud(ser, ser.port, app_baud)   # 切回 app 的波特率再确认

    # ⑦ 确认新 app 起来了（等它跑完启动自检再读版本）
    # ★★ 注意：app 和 bootloader 的 READ 参数格式不一样！
    #     bootloader: (addr_hi, addr_lo, len)   ← 升级/校验用这个
    #     app       : (start_reg, len)          ← 运行时寄存器表用这个
    #   原来这里用 bootloader 的 3 字节格式去问 app，app 把 addr_hi 当 start、
    #   addr_lo 当 len ⇒ 拿回来的是 reg0.. 的前几个 ⇒ 版本显示成 v0.0。
    #   现在按 app 的格式读 8 个寄存器，取下标 3/4 = R_VERSION_L / R_VERSION_H。
    ver = "?"
    for _ in range(8):
        ok, raw = send_wait(ser, frame(dev, INSTR_READ, bytes([0, 8])), dev,
                            timeout=0.1, tries=3)
        if ok and raw and raw[3] >= 5:
            got = raw[5:5 + raw[3] - 2]
            if len(got) >= 5 and 1 <= got[3] <= 20:
                ver = "%d.%d" % (got[3], got[4])
                break
        time.sleep(0.25)
    if ver == "?":
        # 读寄存器拿不到版本（app 的 READ 走的是运行时寄存器表），退回 PING 确认它在
        ok, _r = send_wait(ser, frame(dev, INSTR_PING), dev, timeout=0.3, tries=4)
        ver = "（PING 正常）" if ok else "?"
    print("  ID %-3d [ OK ] 升级完成，新 app 版本 v%s" % (dev, ver))
    return True, ser


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--baud", type=int, default=500000)
    ap.add_argument("--bin", dest="binpath", required=True,
                    help="app 镜像（裸 app）；给整片镜像（含 bootloader）会自动切出 app 段")
    ap.add_argument("--ids", default=None, help="1,2,3")
    ap.add_argument("--scan", action="store_true", help="先扫总线，用扫到的所有 ID")
    ap.add_argument("--lo", type=int, default=1)
    ap.add_argument("--hi", type=int, default=40)
    ap.add_argument("--no-verify", action="store_true")
    ap.add_argument("--already-boot", action="store_true",
                    help="舵机已经在 bootloader 里（比如上一次升级中断了）——跳过 app 那一步")
    ap.add_argument("--from-page", type=int, default=0, help="从第几页开始写（断点续刷）")
    a = ap.parse_args()

    if not os.path.isfile(a.binpath):
        raise SystemExit("[FAIL] 找不到固件：%s" % a.binpath)
    image = open(a.binpath, "rb").read()
    # 允许 app-only BIN，也允许 boot@0x0000 + app@0x0C00 的整片镜像。
    try:
        image = normalize_app_image(image)
    except ValueError as exc:
        raise SystemExit("[FAIL] %s" % exc)

    ser = serial.Serial(a.port, a.baud, timeout=0.02)
    time.sleep(0.15)
    ids = []
    if a.ids:
        ids = [int(t, 0) for t in a.ids.replace(" ", ",").split(",") if t]
    if a.scan or not ids:
        found = scan(ser, a.lo, a.hi)
        print("[OK ] %s @%d 在线：%s" % (a.port, a.baud, found or "(空)"))
        for i in found:
            if i not in ids:
                ids.append(i)
    if not ids:
        raise SystemExit("[FAIL] 没有目标 ID")

    print("固件 %s  %d 字节（app 区 %d 字节，%d 页）\n"
          % (os.path.basename(a.binpath), len(image), APP_END - APP_BASE,
             (APP_END - APP_BASE) // PAGE))
    okc = 0
    for dev in ids:
        print("—— ID %d ——" % dev)
        ok, ser = flash_one(ser, dev, image, verify=not a.no_verify,
                            already_boot=a.already_boot, from_page=a.from_page)
        if ok:
            okc += 1
        else:
            # 失败的舵机可能停在 bootloader 里，切回 app 波特率免得下一颗也刷不了
            try:
                ser = set_baud(ser, a.port, a.baud)
            except Exception:
                pass
    ser.close()
    print("\n完成：%d/%d 颗" % (okc, len(ids)))
    return 0 if okc == len(ids) else 1


if __name__ == "__main__":
    raise SystemExit(main())
