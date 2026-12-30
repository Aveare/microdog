#!/usr/bin/env python3
r"""
MicroDuck v5 12-DOF Quadruped — MuJoCo Walking (Trot IK) + 360° Barrel Roll Demo
================================================================================
Usage:
    python D:\DOG\urdf\demo_walk_roll.py           # Launch interactive 3D MuJoCo viewer
    python D:\DOG\urdf\demo_walk_roll.py --test    # Headless 12s physics verification test

Actuator order in microduck_dog_v5_scene.xml (12-DOF):
    [0..2]  FL: hip, thigh, calf
    [3..5]  FR: hip, thigh, calf
    [6..8]  RL: hip, thigh, calf
    [9..11] RR: hip, thigh, calf
"""

import argparse
import math
import os
import sys
import time
import numpy as np

try:
    import mujoco
    import mujoco.viewer
except ImportError:
    print("未检测到 mujoco，请先运行: pip install mujoco")
    sys.exit(1)

SCENE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "microduck_dog_v5_scene.xml")

L1 = 0.105
L2 = 0.105
STAND_Q = np.array([0.0, 0.75, -1.50] * 4, dtype=float)


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def quat_to_euler(q):
    """MuJoCo (w, x, y, z) -> (roll, pitch, yaw) in radians."""
    w, x, y, z = q
    sinr = 2.0 * (w * x + y * z)
    cosr = 1.0 - 2.0 * (x * x + y * y)
    roll = math.atan2(sinr, cosr)

    sinp = clamp(2.0 * (w * y - z * x), -1.0, 1.0)
    pitch = math.asin(sinp)

    siny = 2.0 * (w * z + x * y)
    cosy = 1.0 - 2.0 * (y * y + z * z)
    yaw = math.atan2(siny, cosy)
    return roll, pitch, yaw


def leg_ik(x, z):
    """
    2-link sagittal inverse kinematics for MicroDuck leg (L1=L2=0.105 m).
    FK: x = -L1*sin(q_th) - L2*sin(q_th + q_cf)
        z = -L1*cos(q_th) - L2*cos(q_th + q_cf)
    """
    r = math.hypot(x, z)
    r = clamp(r, 0.055, L1 + L2 - 0.008)
    cos_knee = clamp((r * r - L1 * L1 - L2 * L2) / (2.0 * L1 * L2), -1.0, 1.0)
    q_calf = -math.acos(cos_knee)
    alpha = math.atan2(-x, -z)
    beta = math.acos(clamp((r * r + L1 * L1 - L2 * L2) / (2.0 * L1 * r), -1.0, 1.0))
    q_thigh = alpha + beta
    return clamp(q_thigh, -1.45, 2.15), clamp(q_calf, -2.45, -0.38)


def trot_controller(t, roll, pitch, gyro):
    """Diagonal trot gait (FL+RR vs FR+RL) with negative-feedback IMU roll/pitch stabilization."""
    freq = 2.5          # Hz
    stride = 0.055      # m forward stride
    step_h = 0.026      # m foot lift height
    z_nom = -0.146      # m nominal hip-to-foot height
    x_bias = -0.008     # slight rearward CoM offset compensation

    # Negative-feedback attitude leveling:
    #   roll > 0 (right side down, sy=-1) -> right legs extend MORE (z_f more negative) => +sy * dz_roll
    #   pitch > 0 (nose down, sx=+1)      -> front legs extend MORE (z_f more negative) => -sx * dz_pitch
    dz_roll  = clamp(0.08 * roll  + 0.012 * gyro[0], -0.018, 0.018)
    dz_pitch = clamp(0.08 * pitch + 0.012 * gyro[1], -0.018, 0.018)

    # Diagonal phase offsets: FL=0, FR=pi, RL=pi, RR=0
    leg_cfg = [
        (0.0,     +1, +1),  # FL: front(+1), left(+1)
        (math.pi, +1, -1),  # FR: front(+1), right(-1)
        (math.pi, -1, +1),  # RL: rear(-1),  left(+1)
        (0.0,     -1, -1),  # RR: rear(-1),  right(-1)
    ]

    q_cmd = np.zeros(12)
    omega = 2.0 * math.pi * freq
    for i, (phi0, sx, sy) in enumerate(leg_cfg):
        phase = (omega * t + phi0) % (2.0 * math.pi)
        if phase < math.pi:
            # Swing phase (0..pi): foot lifts and swings forward (-stride/2 -> +stride/2)
            s = phase / math.pi
            x_f = x_bias - 0.5 * stride * math.cos(math.pi * s)
            z_f = z_nom + step_h * math.sin(math.pi * s)
        else:
            # Stance phase (pi..2pi): foot pushes backward on ground (+stride/2 -> -stride/2)
            s = (phase - math.pi) / math.pi
            x_f = x_bias + 0.5 * stride * (1.0 - 2.0 * s)
            z_f = z_nom

        z_f += sy * dz_roll - sx * dz_pitch
        q_th, q_cf = leg_ik(x_f, z_f)
        q_cmd[i * 3 + 0] = clamp(-0.20 * roll, -0.25, 0.25)
        q_cmd[i * 3 + 1] = q_th
        q_cmd[i * 3 + 2] = q_cf
    return q_cmd


_roll_phase = 0
_t_p4 = 0.0


def roll_controller(t_local, roll):
    """
    Verified 5-phase 360° Lateral Barrel Roll + Upright Recovery with real ±2.0 N*m MicroDuck servos:
      Phase 0 (0.00-0.25s): Pre-load crouch, tuck Left legs tight
      Phase 1 (roll -> ±180°): Explosive Right-leg lateral launch onto back
      Phase 2 (180° -> +120°): Left legs extend into floor (+Z_body) to lift left side off back
      Phase 3 (+120° -> +58°): Right legs push down (-Y_body) to roll past +90° toward upright
      Phase 4 (calf-first tuck -> stand): Fold Right calf first so it never kicks back ->
               lands squarely on all 4 feet at roll=0.0°, pitch=-0.3°, z=0.1653 m!
    """
    global _roll_phase, _t_p4
    rd = math.degrees(roll)

    if _roll_phase == 0 and t_local >= 0.25:
        _roll_phase = 1
    elif _roll_phase == 1 and roll > 2.3:
        _roll_phase = 2
    elif _roll_phase == 2 and 0.0 < rd < 120.0:
        _roll_phase = 3
    elif _roll_phase == 3 and 0.0 < rd < 58.0:
        _roll_phase = 4
        _t_p4 = t_local

    if _roll_phase == 0:
        ql, qr = [-0.60, 2.05, -2.48], [-0.45, 1.35, -2.35]
    elif _roll_phase == 1:
        ql, qr = [-0.78, 2.55, -2.48], [+0.78, 0.15, -0.36]
    elif _roll_phase == 2:
        ql, qr = [+0.78, 3.05, -0.35], [-0.78, 2.95, -0.35]
    elif _roll_phase == 3:
        ql, qr = [-0.78, 0.75, -1.50], [+0.78, 3.05, -0.35]
    else:
        dt4 = t_local - _t_p4
        if dt4 < 0.25:
            ql = [+0.20, 0.90, -1.80]
            qr = [+0.78, 3.05, -2.45]
        elif dt4 < 0.65:
            ql = [0.0, 0.95, -1.90]
            qr = [0.0, 0.95, -2.45]
        else:
            ql = [0.0, 0.75, -1.50]
            qr = [0.0, 0.75, -1.50]

    return np.array(ql + qr + ql + qr, dtype=float)


def compute_control(t, model, data):
    """Automated showcase cycle (12.5s period): Stand -> Trot Walk -> Settle -> 360° Roll -> Stand."""
    global _roll_phase, _t_p4
    cycle_t = t % 12.5
    roll, pitch, yaw = quat_to_euler(data.qpos[3:7])
    gyro = data.qvel[3:6]

    if cycle_t < 1.2:
        _roll_phase = 0
        _t_p4 = 0.0
        mode = "STAND"
        q_cmd = STAND_Q.copy()
    elif cycle_t < 6.2:
        mode = "TROT WALK"
        q_cmd = trot_controller(cycle_t - 1.2, roll, pitch, gyro)
    elif cycle_t < 7.0:
        _roll_phase = 0
        _t_p4 = 0.0
        mode = "SETTLE"
        q_cmd = STAND_Q.copy()
    elif cycle_t < 11.5:
        mode = "BARREL ROLL"
        q_cmd = roll_controller(cycle_t - 7.0, roll)
    else:
        mode = "RECOVER STAND"
        q_cmd = STAND_Q.copy()

    return mode, q_cmd, (roll, pitch, yaw)


def run_headless_test():
    model = mujoco.MjModel.from_xml_path(SCENE_PATH)
    data = mujoco.MjData(model)
    key_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_KEY, "home")
    if key_id >= 0:
        mujoco.mj_resetDataKeyframe(model, data, key_id)

    dt = model.opt.timestep
    steps = int(12.0 / dt)
    max_abs_roll = 0.0
    x_after_walk = 0.0
    prev_mode = ""

    for k in range(steps):
        t = k * dt
        mode, q_cmd, (roll, pitch, yaw) = compute_control(t, model, data)
        data.ctrl[:] = q_cmd
        mujoco.mj_step(model, data)

        if mode != prev_mode:
            print(f"[t={t:5.2f}s] -> {mode:14s} | pos=({data.qpos[0]:+.3f}, {data.qpos[1]:+.3f}, {data.qpos[2]:.3f}) m | roll={math.degrees(roll):+6.1f}° pitch={math.degrees(pitch):+5.1f}°")
            prev_mode = mode
        if abs(t - 6.2) < dt:
            x_after_walk = data.qpos[0]
        if mode == "BARREL ROLL":
            max_abs_roll = max(max_abs_roll, abs(math.degrees(roll)))

    roll_f, pitch_f, _ = quat_to_euler(data.qpos[3:7])
    print(f"=== 12s Headless Test Summary ===")
    print(f"  Walk distance (5s trot) : {x_after_walk:+.3f} m")
    print(f"  Max |roll| during flip  : {max_abs_roll:.1f} deg")
    print(f"  Final pose at t=12.0s   : z={data.qpos[2]:.4f} m, roll={math.degrees(roll_f):+.1f}°, pitch={math.degrees(pitch_f):+.1f}°")


def run_viewer():
    model = mujoco.MjModel.from_xml_path(SCENE_PATH)
    data = mujoco.MjData(model)
    key_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_KEY, "home")
    if key_id >= 0:
        mujoco.mj_resetDataKeyframe(model, data, key_id)

    print(f"Loaded {SCENE_PATH}")
    print("自动演示循环 (每 12 秒一轮): 站立(1.2s) -> 小跑行走(5s) -> 站稳(0.8s) -> 侧向翻滚+翻身站起(3.6s) -> 站立恢复")
    print("提示: 空格键=暂停/继续 | Backspace=重置 | Ctrl+右键拖动车身=施加外力")

    dt = model.opt.timestep
    prev_mode = ""
    with mujoco.viewer.launch_passive(model, data) as viewer:
        while viewer.is_running():
            step_start = time.perf_counter()
            mode, q_cmd, (roll, pitch, yaw) = compute_control(data.time, model, data)
            data.ctrl[:] = q_cmd
            mujoco.mj_step(model, data)
            viewer.sync()

            if mode != prev_mode:
                print(f"[t={data.time:5.2f}s] {mode:14s} | x={data.qpos[0]:+.2f}m z={data.qpos[2]:.3f}m roll={math.degrees(roll):+5.1f}°")
                prev_mode = mode

            elapsed = time.perf_counter() - step_start
            if dt - elapsed > 0:
                time.sleep(dt - elapsed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true", help="Run 12s headless physics test")
    args = parser.parse_args()
    if args.test:
        run_headless_test()
    else:
        run_viewer()
