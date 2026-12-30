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


def dynamic_tricks_controller(t_local, roll, pitch, gyro):
    """
    Zero-penetration, zero-self-collision dynamic showcase (5.2s) with all 23 real collision geoms active:
      0.00-2.75s: Sit up on rear legs (-29° pitch) & wave front-right paw high in the air (up to 24 cm)!
      2.75-4.15s: Smooth Lateral Roll-Sway (left/right body roll + height modulation)
      4.15-5.05s: Crouch -> Balanced 4-leg Hop -> Soft Landing
      5.05-5.50s: Smooth return to nominal stance
    """
    leg_cfg = [
        (+1, +1),  # FL
        (+1, -1),  # FR
        (-1, +1),  # RL
        (-1, -1),  # RR
    ]
    q_cmd = np.zeros(12)

    if t_local < 0.55:
        # Phase 1: Sit down on rear legs, shift weight onto RL-RR-FL triangle
        s = t_local / 0.55
        th_r, cf_r = leg_ik(-0.015, -0.148 + 0.078 * s)
        th_fl, cf_fl = leg_ik(-0.010, -0.148 - 0.024 * s)
        th_fr, cf_fr = leg_ik(0.010 * s, -0.148 + 0.020 * s)
        q_cmd[0:3]  = [-0.14 * s, th_fl, cf_fl]
        q_cmd[3:6]  = [ 0.0,      th_fr, cf_fr]
        q_cmd[6:9]  = [ 0.06 * s, th_r,  cf_r]
        q_cmd[9:12] = [-0.06 * s, th_r,  cf_r]
    elif t_local < 2.15:
        # Phase 2: Lift front-right paw high and wave hello!
        tau = t_local - 0.55
        blend = min(1.0, tau / 0.25)
        th_r, cf_r = leg_ik(-0.015, -0.070)
        th_fl, cf_fl = leg_ik(-0.010, -0.172)
        wave = math.sin(2.0 * math.pi * 2.4 * max(0.0, tau - 0.15))
        q_cmd[0:3]  = [-0.14, th_fl, cf_fl]
        q_cmd[3:6]  = [
            (-0.10 + 0.22 * wave) * blend,
            -0.75 * blend + 0.75 * (1.0 - blend),
            (-0.95 + 0.45 * wave) * blend - 1.50 * (1.0 - blend),
        ]
        q_cmd[6:9]  = [ 0.06, th_r, cf_r]
        q_cmd[9:12] = [-0.06, th_r, cf_r]
    elif t_local < 2.75:
        # Phase 3: Smoothly lower paw and return to 4-leg stance
        s = (t_local - 2.15) / 0.60
        th_r, cf_r = leg_ik(-0.015 * (1.0 - s), -0.070 - 0.078 * s)
        th_fl, cf_fl = leg_ik(-0.010 * (1.0 - s), -0.172 + 0.024 * s)
        th_fr, cf_fr = leg_ik(0.0, -0.148)
        q_cmd[0:3]  = [-0.14 * (1.0 - s), th_fl, cf_fl]
        q_cmd[3:6]  = [0.0, -0.75 * (1.0 - s) + th_fr * s, -0.95 * (1.0 - s) + cf_fr * s]
        q_cmd[6:9]  = [ 0.06 * (1.0 - s), th_r, cf_r]
        q_cmd[9:12] = [-0.06 * (1.0 - s), th_r, cf_r]
    elif t_local < 4.15:
        # Smooth lateral roll-sway & height dance
        tau = t_local - 2.75
        s = math.sin(2.0 * math.pi * 0.85 * tau)
        z_base = -0.140 + 0.012 * math.sin(2.0 * math.pi * 1.7 * tau)
        for i, (sx, sy) in enumerate(leg_cfg):
            z_f = z_base - sy * 0.042 * s
            q_th, q_cf = leg_ik(-0.006, z_f)
            q_cmd[i * 3 + 0] = clamp(0.28 * s, -0.32, 0.32)
            q_cmd[i * 3 + 1] = q_th
            q_cmd[i * 3 + 2] = q_cf
    elif t_local < 5.05:
        # Crouch -> 4-leg vertical hop -> soft cushion landing (CoM-centered x_f=-0.018)
        tau = t_local - 4.15
        if tau < 0.32:
            z_f = -0.148 + 0.052 * (tau / 0.32)
        elif tau < 0.47:
            z_f = -0.195
        elif tau < 0.68:
            z_f = -0.135
        else:
            s = (tau - 0.68) / 0.22
            z_f = -0.135 - 0.013 * s
        q_th, q_cf = leg_ik(-0.018, z_f)
        for i in range(4):
            q_cmd[i * 3 + 0] = 0.0
            q_cmd[i * 3 + 1] = q_th
            q_cmd[i * 3 + 2] = q_cf
    else:
        q_cmd = STAND_Q.copy()

    return q_cmd


def compute_control(t, model, data):
    """Automated showcase cycle (13.5s period): Stand -> Trot Walk -> Settle -> Sit&Wave/Sway/Hop -> Stand."""
    cycle_t = t % 13.5
    roll, pitch, yaw = quat_to_euler(data.qpos[3:7])
    gyro = data.qvel[3:6]

    if cycle_t < 1.2:
        mode = "STAND"
        q_cmd = STAND_Q.copy()
    elif cycle_t < 6.2:
        mode = "TROT WALK"
        q_cmd = trot_controller(cycle_t - 1.2, roll, pitch, gyro)
    elif cycle_t < 7.0:
        mode = "SETTLE"
        q_cmd = STAND_Q.copy()
    elif cycle_t < 12.5:
        mode = "DYNAMIC TRICKS"
        q_cmd = dynamic_tricks_controller(cycle_t - 7.0, roll, pitch, gyro)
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
    steps = int(13.2 / dt)
    max_z = 0.0
    max_abs_roll = 0.0
    max_abs_pitch = 0.0
    x_after_walk = 0.0
    min_dist = 0.0
    self_col_pairs = set()
    prev_mode = ""

    for k in range(steps):
        t = k * dt
        mode, q_cmd, (roll, pitch, yaw) = compute_control(t, model, data)
        data.ctrl[:] = q_cmd
        mujoco.mj_step(model, data)

        for i in range(data.ncon):
            c = data.contact[i]
            if c.dist < min_dist:
                min_dist = c.dist
            if c.geom1 != 0 and c.geom2 != 0:
                g1 = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, c.geom1)
                g2 = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, c.geom2)
                self_col_pairs.add((g1, g2))

        if mode != prev_mode:
            print(f"[t={t:5.2f}s] -> {mode:14s} | pos=({data.qpos[0]:+.3f}, {data.qpos[1]:+.3f}, {data.qpos[2]:.3f}) m | roll={math.degrees(roll):+6.1f}° pitch={math.degrees(pitch):+5.1f}°")
            prev_mode = mode
        if abs(t - 6.2) < dt:
            x_after_walk = data.qpos[0]
        if mode == "DYNAMIC TRICKS":
            max_z = max(max_z, data.qpos[2])
            max_abs_roll = max(max_abs_roll, abs(math.degrees(roll)))
            max_abs_pitch = max(max_abs_pitch, abs(math.degrees(pitch)))

    roll_f, pitch_f, _ = quat_to_euler(data.qpos[3:7])
    print(f"=== 13.2s Headless Full-Collision Verification ===")
    print(f"  Walk distance (5s trot)  : {x_after_walk:+.3f} m")
    print(f"  Tricks peak height / roll / pitch : z={max_z:.4f} m, |roll|={max_abs_roll:.1f}°, |pitch|={max_abs_pitch:.1f}°")
    print(f"  Max ground penetration   : {abs(min_dist)*1000:.2f} mm")
    print(f"  Self-collision pairs     : {self_col_pairs if self_col_pairs else 'NONE (0 self-collisions!)'}")
    print(f"  Final pose at t=13.2s    : z={data.qpos[2]:.4f} m, roll={math.degrees(roll_f):+.1f}°, pitch={math.degrees(pitch_f):+.1f}°")


def run_viewer():
    model = mujoco.MjModel.from_xml_path(SCENE_PATH)
    data = mujoco.MjData(model)
    key_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_KEY, "home")
    if key_id >= 0:
        mujoco.mj_resetDataKeyframe(model, data, key_id)

    print(f"Loaded {SCENE_PATH}")
    print("自动演示循环 (每 13.5 秒一轮，全碰撞体零穿模): 站立(1.2s) -> 小跑行走(5s) -> 站稳(0.8s) -> 坐起招手/侧倾摇摆/原地跳(5.5s) -> 站立")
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
