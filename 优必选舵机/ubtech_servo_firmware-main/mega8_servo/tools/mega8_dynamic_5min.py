#!/usr/bin/env python3
"""Mega8 舵机 5 分钟动态测试。

6 个工况循环，50 Hz 下发目标 + 回读位置/速度/占空比：
  A 慢扫 0.2Hz ±900      B 快正弦 1.0Hz ±600
  C 随机台阶 400ms       D 小幅抖动 ±60 3Hz
  E 限速斜坡 speed=1200  F 静止保持
"""
from __future__ import annotations

import argparse
import csv
import math
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, "tools")
from mega8_tune import Bus, ADDR_GOAL, ADDR_TORQUE  # noqa: E402

ADDR_GOAL_SPEED = 46

CENTER = 2000
SAFE_LO, SAFE_HI = 700, 3400


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM3")
    ap.add_argument("--secs", type=float, default=300.0)
    ap.add_argument("--csv", default="test/mega8_dynamic.csv")
    args = ap.parse_args()

    b = Bus(args.port)
    b.wr(ADDR_TORQUE, [1])
    b.wr(ADDR_GOAL_SPEED, [0, 0])
    csv_f = open(args.csv, "w", newline="", encoding="utf-8")
    w = csv.writer(csv_f)
    w.writerow(["t", "phase", "target", "pos", "spd", "duty", "err", "read_ok"])

    phases = ["slow_sine", "fast_sine", "random_step", "dither", "speed_ramp", "hold"]
    seg = 30.0
    rnd = random.Random(20261020)
    rand_target = CENTER
    t_start = time.perf_counter()
    next_print = seg
    reads = fails = 0
    stalls = 0
    stall_run = 0
    last_pos = None
    duty_max = 0
    errs: list[float] = []
    over_duty = 0
    prev_print_t = 0.0
    cur_phase = None

    print(f"{'t(s)':>6} {'phase':>12} {'target':>6} {'pos':>5} {'duty':>5} "
          f"{'trackRMS':>8} {'fail':>4} {'stall':>5}", flush=True)
    try:
        while True:
            now = time.perf_counter() - t_start
            if now >= args.secs:
                break
            phase = phases[int(now // seg) % len(phases)]
            tp = now % seg
            speed_val = 0

            if phase == "slow_sine":
                target = CENTER + int(900 * math.sin(2 * math.pi * 0.2 * tp))
            elif phase == "fast_sine":
                target = CENTER + int(600 * math.sin(2 * math.pi * 1.0 * tp))
            elif phase == "random_step":
                if int(tp * 1000) % 400 < 20:
                    rand_target = rnd.randint(1100, 2900)
                target = rand_target
            elif phase == "dither":
                target = CENTER + int(60 * math.sin(2 * math.pi * 3.0 * tp))
            elif phase == "speed_ramp":
                target = CENTER + int(900 * math.sin(2 * math.pi * 0.5 * tp))
                speed_val = 1200
            else:
                target = CENTER

            if phase != cur_phase:
                cur_phase = phase

            target = max(SAFE_LO, min(SAFE_HI, target))
            tick0 = time.perf_counter()
            b.wr(ADDR_GOAL, [target >> 8, target & 255, 0, 0,
                             speed_val >> 8, speed_val & 255])
            r = b.state()
            reads += 1
            if r:
                pos, spd, d = r
                err = pos - target
                errs.append(err)
                duty_max = max(duty_max, abs(d))
                if abs(d) >= 240:
                    over_duty += 1
                if last_pos is not None and abs(d) >= 240 and abs(pos - last_pos) < 5:
                    stall_run += 1
                    if stall_run == 10:
                        stalls += 1
                else:
                    stall_run = 0
                last_pos = pos
                if pos < 200 or pos > 3800:
                    print(f"!! 越界 pos={pos} t={now:.1f}s，中止", flush=True)
                    return 3
                w.writerow([f"{now:.3f}", phase, target, pos, spd, d, err, 1])
            else:
                fails += 1
                w.writerow([f"{now:.3f}", phase, target, "", "", "", "", 0])

            if now >= next_print:
                recent = errs[-1500:]
                rms = math.sqrt(sum(e * e for e in recent) / len(recent)) if recent else 0
                print(f"{now:6.1f} {phase:>12} {target:6d} {pos if r else 0:5d} "
                      f"{d if r else 0:5d} {rms:8.1f} {fails:4d} {stalls:5d}", flush=True)
                prev_print_t = now
                next_print += seg

            # 保持近似 50 Hz
            dt = time.perf_counter() - tick0
            if dt < 0.02:
                time.sleep(0.02 - dt)
    finally:
        csv_f.close()
        b.wr(ADDR_GOAL_SPEED, [0, 0])
        b.close()

    total = max(len(errs), 1)
    rms = math.sqrt(sum(e * e for e in errs) / total)
    p95 = sorted(abs(e) for e in errs)[int(total * 0.95)] if errs else 0
    print("\n===== 5 分钟动态测试汇总 =====")
    print(f"样本 {reads}，读取失败 {fails}（{fails / max(reads,1) * 100:.2f}%）")
    print(f"跟踪误差 RMS {rms:.1f} counts = {rms * 360 / 4096:.2f}°，p95 {p95} counts")
    print(f"占空比峰值 {duty_max}/255，饱和(>=240)样本 {over_duty} 个 ({over_duty / total * 100:.1f}%)")
    print(f"卡死事件 {stalls}")
    print(f"CSV: {args.csv}")
    return 0 if fails == 0 and stalls == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

