#!/usr/bin/env python3
"""白菜 xaobao Mega8 舵机固件验收：通信 / 阶跃 / 稳态 / SYNC_WRITE / 限速。

用法: python tools/mega8_acceptance.py --port COM3
"""
from __future__ import annotations

import argparse
import time

from mega8_tune import (ADDR_CW_DEAD, ADDR_D, ADDR_DIR, ADDR_GOAL, ADDR_I,
                        ADDR_LOCK, ADDR_MAX_TORQUE, ADDR_MODE, ADDR_P,
                        ADDR_START_FORCE, ADDR_TORQUE, Bus)

ADDR_GOAL_SPEED = 46
ADDR_SAVE = 49
LSB = 360.0 / 4096.0


def step_and_measure(b: Bus, target: int, secs: float = 2.0):
    t0 = time.perf_counter()
    b.wr(ADDR_GOAL, [target >> 8, target & 255, 0, 0, 0, 0])
    rows = []
    while time.perf_counter() - t0 < secs:
        v = b.state()
        if v:
            rows.append((time.perf_counter() - t0, v[0]))
    return rows


def analyse(rows, target: int):
    if len(rows) < 3:
        return {}
    p0 = rows[0][1]
    d = 1 if target > p0 else -1
    reach = next((t for t, p in rows if (p - target) * d >= -8), None)
    # 峰值速度必须用 >=20ms 的窗口算：单点差分会被 1 count 的量化/噪声放大成假峰值
    peak = 0.0
    for i, (t0v, p0v) in enumerate(rows):
        for j in range(i + 1, len(rows)):
            dt = rows[j][0] - t0v
            if dt >= 0.02:
                peak = max(peak, abs(rows[j][1] - p0v) / dt)
                break
    over = max((p - target) * d for _, p in rows)
    tail = [p for t, p in rows if t > rows[-1][0] - 0.4]
    pp = (max(tail) - min(tail)) if tail else 0
    return {"p0": p0, "reach": reach, "peak": peak * LSB, "over": over,
            "pp": pp, "end": rows[-1][1], "err": rows[-1][1] - target}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    args = ap.parse_args()
    b = Bus(args.port)
    results: list[tuple[str, bool, str]] = []

    def check(name, ok, detail=""):
        results.append((name, ok, detail))
        print(("PASS " if ok else "FAIL ") + name + ("  " + detail if detail else ""))

    try:
        ver = b.rd(3, 2)
        check("固件版本 = 2.3", ver == b"\x02\x03", ver.hex() if ver else "无应答")

        ok = 0
        for _ in range(60):
            if b.rd(3, 2):
                ok += 1
        check(f"总线可靠性 {ok}/60", ok >= 57)

        # 先把关键参数强制回默认，保证验收可重复
        b.wr(ADDR_LOCK, [0])
        b.wr(ADDR_P, [20])
        b.wr(ADDR_D, [8])
        b.wr(ADDR_I, [0])
        b.wr(ADDR_DIR, [0])
        b.wr(ADDR_MODE, [0])
        b.wr(ADDR_TORQUE, [1])
        b.wr(49, [0xA5])
        time.sleep(0.1)

        pid = b.rd(ADDR_P, 3)
        mtq = b.rd(ADDR_MAX_TORQUE, 2)
        db = b.rd(ADDR_CW_DEAD, 2)
        dirm = b.rd(ADDR_DIR, 1)
        mode = b.rd(ADDR_MODE, 1)
        check("标准寄存器表 P/D/I=20/8/0 最大力矩=1000 死区=2/2 dir=0 mode=0",
              pid == bytes([20, 8, 0]) and mtq == bytes([0x03, 0xE8]) and
              db == bytes([2, 2]) and dirm == b"\x00" and mode == b"\x00",
              f"pid={pid.hex() if pid else '?'} mtq={mtq.hex() if mtq else '?'} "
              f"db={db.hex() if db else '?'} dir={dirm.hex() if dirm else '?'} "
              f"mode={mode.hex() if mode else '?'}")

        b.wr(ADDR_LOCK, [0])
        b.wr(ADDR_TORQUE, [1])
        b.wr(ADDR_DIR, [0])
        b.wr(ADDR_MODE, [0])

        # 双向阶跃
        b.wr(ADDR_GOAL, [2500 >> 8, 2500 & 255, 0, 0, 0, 0])
        time.sleep(1.6)
        rows = step_and_measure(b, 1000)
        m = analyse(rows, 1000)
        check("下阶跃 2500->1000 收敛",
              abs(m.get("err", 999)) <= 20 and m.get("over", 99) <= 60,
              f"峰值 {m.get('peak', 0):.0f}°/s 过冲 {m.get('over')} 终误差 {m.get('err')}")

        rows = step_and_measure(b, 2500)
        m = analyse(rows, 2500)
        check("上阶跃 1000->2500 收敛",
              abs(m.get("err", 999)) <= 20 and m.get("over", 99) <= 80,
              f"峰值 {m.get('peak', 0):.0f}°/s 过冲 {m.get('over')} 终误差 {m.get('err')}")

        # 小步
        b.wr(ADDR_GOAL, [2000 >> 8, 2000 & 255, 0, 0, 0, 0])
        time.sleep(1.6)
        rows = step_and_measure(b, 2060, 1.2)
        m = analyse(rows, 2060)
        check("小步 2000->2060 (5.3°)",
              abs(m.get("err", 999)) <= 16,
              f"终误差 {m.get('err')} counts = {abs(m.get('err', 0)) * LSB:.2f}°")

        # 稳态
        hold = []
        hold_duty = []
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < 2.0:
            v = b.state()
            if v:
                hold.append(v[0])
                hold_duty.append(abs(v[2]))
        pp = (max(hold) - min(hold)) if hold else 9999
        busy = sum(1 for d in hold_duty if d > 0)
        check(f"稳态 2s 峰峰 {pp} counts / 出力 {busy}/{len(hold_duty)}",
              pp <= 20 and busy <= max(1, len(hold_duty) // 20),
              f"峰峰 {pp * LSB:.2f}°，静止时不应持续出力")

        # SYNC_WRITE
        params = bytes([ADDR_GOAL, 6, 1, 1800 >> 8, 1800 & 255, 0, 0, 0, 0])
        body = bytes([0xFE, len(params) + 2, 0x83]) + params
        fr = b"\xff\xff" + body + bytes([(~sum(body)) & 0xFF])
        b.s.reset_input_buffer()
        b.s.write(fr)
        b.s.flush()
        time.sleep(1.6)
        v = b.state()
        check("SYNC_WRITE 目标 1800",
              v is not None and abs(v[0] - 1800) <= 24,
              f"到位 {v[0]}" if v else "无应答")

        # 限速：speed=1000 counts/s，走 1800->2600 应约 0.8s。
        # 注意：SCS 的 6 字节写里 46/47 就是 speed，写目标时必须一起给，
        # 否则会被覆盖成 0（=不限速）。
        t0 = time.perf_counter()
        b.wr(ADDR_GOAL, [2600 >> 8, 2600 & 255, 0, 0, 1000 >> 8, 1000 & 255])
        rows = []
        while time.perf_counter() - t0 < 2.5:
            v = b.state()
            if v:
                rows.append((time.perf_counter() - t0, v[0]))
            if rows and abs(rows[-1][1] - 2600) <= 16:
                break
        took = rows[-1][0] if rows else 99
        check("限速 speed=1000 约 0.8s 走完 800 counts",
              rows and 0.5 <= took <= 1.4,
              f"耗时 {took:.2f}s 终值 {rows[-1][1] if rows else '-'}")
        b.wr(ADDR_GOAL_SPEED, [0, 0])

        # 保存参数（改 P=24 再存，读回确认）
        b.wr(ADDR_P, [24])
        b.wr(49, [0xA5])
        time.sleep(0.08)
        p2 = b.rd(ADDR_P, 1)
        check("参数存 EEPROM 后可读回", p2 == b"\x18", p2.hex() if p2 else "无应答")
        b.wr(ADDR_P, [20])
        b.wr(49, [0xA5])
        time.sleep(0.08)

        passed = sum(1 for _, ok, _ in results if ok)
        print(f"\n结果: {passed}/{len(results)} 通过")
        return 0 if passed == len(results) else 1
    finally:
        b.close()


if __name__ == "__main__":
    raise SystemExit(main())



