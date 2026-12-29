#!/usr/bin/env python3
"""分析 mega8_dynamic_5min.py 产出的 CSV：
正弦工况算增益/相位滞后，阶跃工况算稳定时间，限速工况算实际速度。
"""
from __future__ import annotations

import cmath
import csv
import math
import sys
from collections import defaultdict

FREQ = {"slow_sine": 0.2, "fast_sine": 1.0, "dither": 3.0}


def sine_response(rows, f):
    # rows: [(t, target, pos)]
    t0 = rows[0][0]
    num = den = 0j
    sm = 0j
    n = len(rows)
    for t, tgt, pos in rows:
        w = cmath.exp(-2j * math.pi * f * (t - t0))
        num += pos * w
        den += tgt * w
    # 目标本身是同样的正弦，直接比值
    if abs(den) < 1e-9:
        return None
    r = num / den
    return abs(r), math.degrees(cmath.phase(r))


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "logs/mega8_dynamic_20261020_v2.csv"
    rows = []
    for r in csv.DictReader(open(path, encoding="utf-8")):
        if not r["pos"]:
            continue
        rows.append((float(r["t"]), r["phase"], int(r["target"]), int(r["pos"]),
                     int(r["duty"])))
    by = defaultdict(list)
    for t, ph, tgt, pos, duty in rows:
        by[ph].append((t, tgt, pos, duty))

    print(f"样本 {len(rows)}")
    for ph, v in by.items():
        t = [x[0] for x in v]
        tgt = [x[1] for x in v]
        pos = [x[2] for x in v]
        duty = [x[3] for x in v]
        if ph in FREQ:
            # 跳过前 0.6s（上一个工况切过来时的过渡）
            t_start = v[0][0] + 0.6
            vv = [x for x in v if x[0] >= t_start]
            t = [x[0] for x in vv]
            tgt = [x[1] for x in vv]
            pos = [x[2] for x in vv]
            duty = [x[3] for x in vv]
            g, lag = sine_response([(a, b, c) for a, b, c in zip(t, tgt, pos)], FREQ[ph])
            print(f"{ph:12s} {FREQ[ph]:.1f}Hz  增益 {g * 100:5.1f}%  相位滞后 {-lag:6.1f}°  "
                  f"幅值误差 {(1 - g) * 100:5.1f}%")
        elif ph == "hold":
            t_start = v[0][0] + 1.0
            vv = [x for x in v if x[0] >= t_start]
            pos2 = [x[2] for x in vv]
            duty2 = [x[3] for x in vv]
            pp = max(pos2) - min(pos2)
            print(f"{ph:12s} 稳定后峰峰 {pp} counts "
                  f"({pp * 360 / 4096:.2f}°)，出力样本 "
                  f"{sum(1 for d in duty2 if d)} / {len(duty2)}")
        elif ph == "speed_ramp":
            # 找连续滑动的最大速度
            vs = []
            for (t0, _, p0, _), (t1, _, p1, _) in zip(v, v[1:]):
                if t1 > t0:
                    vs.append(abs(p1 - p0) / (t1 - t0))
            vs.sort()
            print(f"{ph:12s} 中位速度 {vs[len(vs) // 2]:.0f} counts/s，p95 {vs[int(len(vs) * .95)]:.0f}")
        else:  # random_step：统计目标稳定 250ms 后的误差
            errs = []
            last_tgt = None
            change_t = 0.0
            for tt, tg, pp, _ in v:
                if tg != last_tgt:
                    last_tgt = tg
                    change_t = tt
                if tt - change_t > 0.25:
                    errs.append(abs(pp - tg))
            if errs:
                errs.sort()
                print(f"{ph:12s} 跳变后250ms误差 中位 {errs[len(errs) // 2]} "
                      f"p95 {errs[int(len(errs) * .95)]} counts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
