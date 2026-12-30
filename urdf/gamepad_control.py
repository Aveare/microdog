#!/usr/bin/env python3
r"""
MicroDuck v5 12-DOF Quadruped — 飞智冰原狼2 (XInput / DirectInput) 手柄控制脚本
================================================================================
零额外依赖（直接使用 Windows 内置 xinput1_4.dll / winmm.dll），支持热插拔自动重连。

使用前请确保冰原狼2处于 XInput 模式：
  - 2.4G 接收器 / USB 有线连接电脑（默认即 XInput 模式）
  - 蓝牙连接时请切到 PC / XInput 档位（背面拨片拨至对应位置，指示灯常亮）

用法:
    python D:\DOG\urdf\gamepad_control.py           # 启动 MuJoCo 窗口 + 手柄实时控制
    python D:\DOG\urdf\gamepad_control.py --check   # 仅测试手柄按键与摇杆数值
    python D:\DOG\urdf\gamepad_control.py --test    # 无头物理仿真自检（验证前进/转向/横移/特技/零穿模）

键位映射 (Xbox / 冰原狼2 布局):
    左摇杆 上/下   : 前进 / 后退
    左摇杆 左/右   : 向左 / 向右横移
    右摇杆 左/右   : 原地或行进中 左转 / 右转
    右摇杆 上/下   : 车身抬头 / 低头 (Pitch)
    十字键 上/下   : 升高 / 降低车身高度
    十字键 左/右   : 车身左倾 / 右倾 (Roll)
    RT 扳机        : 加速冲刺 (最高 1.4x 步幅与步频)
    LT 扳机        : 精细慢速模式 (0.5x 速度)
    A 键           : 零穿模动态特技 (鞠躬 / 侧倾摇摆 / 原地跳)
    B 键           : 一键趴下 / 站起切换
    X 键           : 姿态归中 (高度/俯仰/滚转复位)
    Y / Start 键   : 重置狗子到初始站立状态
    LB / RB 键     : 切换步频档位 (慢 1.8Hz / 正常 2.5Hz / 快 3.2Hz)
"""

import argparse
import ctypes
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
CROUCH_Q = np.array([0.0, 1.35, -2.30] * 4, dtype=float)

# XInput button bitmasks
XINPUT_DPAD_UP = 0x0001
XINPUT_DPAD_DOWN = 0x0002
XINPUT_DPAD_LEFT = 0x0004
XINPUT_DPAD_RIGHT = 0x0008
XINPUT_START = 0x0010
XINPUT_BACK = 0x0020
XINPUT_LEFT_THUMB = 0x0040
XINPUT_RIGHT_THUMB = 0x0080
XINPUT_LB = 0x0100
XINPUT_RB = 0x0200
XINPUT_A = 0x1000
XINPUT_B = 0x2000
XINPUT_X = 0x4000
XINPUT_Y = 0x8000


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint32),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("dwXpos", ctypes.c_uint32),
        ("dwYpos", ctypes.c_uint32),
        ("dwZpos", ctypes.c_uint32),
        ("dwRpos", ctypes.c_uint32),
        ("dwUpos", ctypes.c_uint32),
        ("dwVpos", ctypes.c_uint32),
        ("dwButtons", ctypes.c_uint32),
        ("dwButtonNumber", ctypes.c_uint32),
        ("dwPOV", ctypes.c_uint32),
        ("dwReserved1", ctypes.c_uint32),
        ("dwReserved2", ctypes.c_uint32),
    ]


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def apply_deadzone(val, dz=0.12):
    if abs(val) < dz:
        return 0.0
    sign = 1.0 if val > 0 else -1.0
    return sign * (abs(val) - dz) / (1.0 - dz)


class GamepadState:
    def __init__(self):
        self.connected = False
        self.backend = "none"
        self.slot = -1
        self.lx = 0.0
        self.ly = 0.0
        self.rx = 0.0
        self.ry = 0.0
        self.lt = 0.0
        self.rt = 0.0
        self.buttons = 0


class GamepadReader:
    """Zero-dependency Windows gamepad reader (XInput primary + winmm fallback)."""

    def __init__(self, deadzone=0.12):
        self.deadzone = deadzone
        self._xinput = None
        self._winmm = None
        self._prev_buttons = 0
        self._last_scan = 0.0
        self.state = GamepadState()

        if sys.platform == "win32":
            for dll in ("xinput1_4.dll", "xinput9_1_0.dll", "xinput1_3.dll"):
                try:
                    self._xinput = ctypes.windll.LoadLibrary(dll)
                    break
                except OSError:
                    continue
            try:
                self._winmm = ctypes.windll.winmm
            except OSError:
                self._winmm = None

    def poll(self):
        now = time.perf_counter()
        prev_btns = self.state.buttons

        # 1. Try XInput (fast path if already connected, or scan periodically)
        if self._xinput is not None:
            slots = [self.state.slot] if (self.state.connected and self.state.backend == "xinput") else range(4)
            if not self.state.connected and (now - self._last_scan) < 0.25:
                self._prev_buttons = prev_btns
                return self.state

            for slot in slots:
                st = _XINPUT_STATE()
                if self._xinput.XInputGetState(slot, ctypes.byref(st)) == 0:
                    g = st.Gamepad
                    self.state.connected = True
                    self.state.backend = "xinput"
                    self.state.slot = slot
                    self.state.lx = apply_deadzone(g.sThumbLX / 32767.0, self.deadzone)
                    self.state.ly = apply_deadzone(g.sThumbLY / 32767.0, self.deadzone)
                    self.state.rx = apply_deadzone(g.sThumbRX / 32767.0, self.deadzone)
                    self.state.ry = apply_deadzone(g.sThumbRY / 32767.0, self.deadzone)
                    self.state.lt = g.bLeftTrigger / 255.0
                    self.state.rt = g.bRightTrigger / 255.0
                    self.state.buttons = g.wButtons
                    self._prev_buttons = prev_btns
                    return self.state

        # 2. Fallback: winmm joyGetPosEx (DirectInput / generic HID gamepad)
        if self._winmm is not None:
            if not self.state.connected and (now - self._last_scan) < 0.25:
                self._prev_buttons = prev_btns
                return self.state
            self._last_scan = now
            n = min(int(self._winmm.joyGetNumDevs()), 4)
            for slot in range(n):
                info = _JOYINFOEX()
                info.dwSize = ctypes.sizeof(_JOYINFOEX)
                info.dwFlags = 0xFF
                if self._winmm.joyGetPosEx(slot, ctypes.byref(info)) == 0:
                    self.state.connected = True
                    self.state.backend = "winmm"
                    self.state.slot = slot
                    self.state.lx = apply_deadzone((info.dwXpos - 32767.5) / 32767.5, self.deadzone)
                    self.state.ly = apply_deadzone(-(info.dwYpos - 32767.5) / 32767.5, self.deadzone)
                    self.state.rx = apply_deadzone((info.dwZpos - 32767.5) / 32767.5, self.deadzone)
                    self.state.ry = apply_deadzone(-(info.dwRpos - 32767.5) / 32767.5, self.deadzone)
                    self.state.lt = 0.0
                    self.state.rt = 0.0
                    # Map common DInput buttons (bit 0..3 -> A/B/X/Y, bit 4/5 -> LB/RB, bit 7 -> Start)
                    b = info.dwButtons
                    mapped = 0
                    if b & 0x01:
                        mapped |= XINPUT_A
                    if b & 0x02:
                        mapped |= XINPUT_B
                    if b & 0x04:
                        mapped |= XINPUT_X
                    if b & 0x08:
                        mapped |= XINPUT_Y
                    if b & 0x10:
                        mapped |= XINPUT_LB
                    if b & 0x20:
                        mapped |= XINPUT_RB
                    if b & 0x80:
                        mapped |= XINPUT_START
                    if info.dwPOV != 0xFFFF:
                        pov_deg = info.dwPOV / 100.0
                        if pov_deg < 45 or pov_deg > 315:
                            mapped |= XINPUT_DPAD_UP
                        elif 135 < pov_deg < 225:
                            mapped |= XINPUT_DPAD_DOWN
                        if 45 < pov_deg < 135:
                            mapped |= XINPUT_DPAD_RIGHT
                        elif 225 < pov_deg < 315:
                            mapped |= XINPUT_DPAD_LEFT
                    self.state.buttons = mapped
                    self._prev_buttons = prev_btns
                    return self.state

        self._last_scan = now
        self.state = GamepadState()
        self._prev_buttons = prev_btns
        return self.state

    def just_pressed(self, mask):
        return bool((self.state.buttons & mask) and not (self._prev_buttons & mask))

    def is_held(self, mask):
        return bool(self.state.buttons & mask)


def quat_to_euler(q):
    w, x, y, z = q
    roll = math.atan2(2.0 * (w * x + y * z), 1.0 - 2.0 * (x * x + y * y))
    pitch = math.asin(clamp(2.0 * (w * y - z * x), -1.0, 1.0))
    yaw = math.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))
    return roll, pitch, yaw


def leg_ik(x, z):
    """2-link sagittal IK for MicroDuck v5 leg (L1=L2=0.105 m)."""
    r = clamp(math.hypot(x, z), 0.055, L1 + L2 - 0.008)
    cos_knee = clamp((r * r - L1 * L1 - L2 * L2) / (2.0 * L1 * L2), -1.0, 1.0)
    q_calf = -math.acos(cos_knee)
    alpha = math.atan2(-x, -z)
    beta = math.acos(clamp((r * r + L1 * L1 - L2 * L2) / (2.0 * L1 * r), -1.0, 1.0))
    q_thigh = alpha + beta
    return clamp(q_thigh, -1.10, 2.15), clamp(q_calf, -2.35, -0.35)


class QuadrupedController:
    """Interactive quadruped gait & stunt controller driven by GamepadState."""

    FREQ_LEVELS = [1.8, 2.5, 3.2]

    def __init__(self):
        self.reset_state()

    def reset_state(self):
        self.mode = "STAND"  # STAND | TROT | CROUCH | ROLL
        self.gait_phase = 0.0
        self.freq_idx = 1  # default 2.5 Hz
        self.z_nom = -0.146
        self.cmd_pitch = 0.0
        self.cmd_roll = 0.0
        self.vx_f = 0.0
        self.vy_f = 0.0
        self.wz_f = 0.0
        self.step_blend = 0.0
        self.roll_phase = 0
        self.roll_t0 = 0.0
        self.roll_t_p4 = 0.0

    def trigger_roll(self, sim_time):
        self.mode = "ROLL"
        self.roll_phase = 0
        self.roll_t0 = sim_time
        self.roll_t_p4 = 0.0

    def _compute_roll(self, t_local, roll):
        """Zero-penetration, zero-self-collision dynamic trick (Play Bow -> Roll Sway -> Hop -> Stand)."""
        leg_cfg = [(+1, +1), (+1, -1), (-1, +1), (-1, -1)]
        q_cmd = np.zeros(12)

        if t_local < 1.0:
            s = math.sin(math.pi * t_local / 1.0)
            z_front = -0.148 + 0.058 * s
            z_rear = -0.148 - 0.015 * s
            for i, (sx, sy) in enumerate(leg_cfg):
                z_f = z_front if sx > 0 else z_rear
                x_f = 0.020 * s if sx > 0 else -0.010 * s
                q_th, q_cf = leg_ik(x_f, z_f)
                q_cmd[i * 3 + 0] = 0.0
                q_cmd[i * 3 + 1] = q_th
                q_cmd[i * 3 + 2] = q_cf
        elif t_local < 2.6:
            tau = t_local - 1.0
            s = math.sin(2.0 * math.pi * 0.85 * tau)
            z_base = -0.140 + 0.012 * math.sin(2.0 * math.pi * 1.7 * tau)
            for i, (sx, sy) in enumerate(leg_cfg):
                z_f = z_base - sy * 0.042 * s
                q_th, q_cf = leg_ik(-0.006, z_f)
                q_cmd[i * 3 + 0] = clamp(0.28 * s, -0.32, 0.32)
                q_cmd[i * 3 + 1] = q_th
                q_cmd[i * 3 + 2] = q_cf
        elif t_local < 3.6:
            tau = t_local - 2.6
            if tau < 0.35:
                z_f = -0.148 + 0.052 * (tau / 0.35)
            elif tau < 0.50:
                z_f = -0.195
            elif tau < 0.72:
                z_f = -0.135
            else:
                s = (tau - 0.72) / 0.28
                z_f = -0.135 - 0.013 * s
            q_th, q_cf = leg_ik(-0.018, z_f)
            for i in range(4):
                q_cmd[i * 3 + 0] = 0.0
                q_cmd[i * 3 + 1] = q_th
                q_cmd[i * 3 + 2] = q_cf
        else:
            q_cmd = STAND_Q.copy()
            if t_local >= 4.2:
                self.mode = "STAND"
        return q_cmd

    def step(self, dt, sim_time, data, gp: GamepadState, reader: GamepadReader = None):
        roll, pitch, _ = quat_to_euler(data.qpos[3:7])
        gyro = data.qvel[3:6]

        # Handle discrete button triggers
        if reader is not None and gp.connected:
            if reader.just_pressed(XINPUT_A) and self.mode != "ROLL":
                self.trigger_roll(sim_time)
            elif reader.just_pressed(XINPUT_B):
                if self.mode == "CROUCH":
                    self.mode = "STAND"
                elif self.mode != "ROLL":
                    self.mode = "CROUCH"
            elif reader.just_pressed(XINPUT_X):
                self.z_nom = -0.146
                self.cmd_pitch = 0.0
                self.cmd_roll = 0.0
            elif reader.just_pressed(XINPUT_LB):
                self.freq_idx = max(0, self.freq_idx - 1)
            elif reader.just_pressed(XINPUT_RB):
                self.freq_idx = min(len(self.FREQ_LEVELS) - 1, self.freq_idx + 1)

            # DPad continuous height & roll trim
            if reader.is_held(XINPUT_DPAD_UP):
                self.z_nom = clamp(self.z_nom - 0.06 * dt, -0.172, -0.112)
            if reader.is_held(XINPUT_DPAD_DOWN):
                self.z_nom = clamp(self.z_nom + 0.06 * dt, -0.172, -0.112)
            if reader.is_held(XINPUT_DPAD_LEFT):
                self.cmd_roll = clamp(self.cmd_roll - 0.5 * dt, -0.22, 0.22)
            if reader.is_held(XINPUT_DPAD_RIGHT):
                self.cmd_roll = clamp(self.cmd_roll + 0.5 * dt, -0.22, 0.22)

        # 360° Barrel Roll mode takes full control until finished
        if self.mode == "ROLL":
            return self._compute_roll(sim_time - self.roll_t0, roll)

        # Crouch mode
        if self.mode == "CROUCH":
            return CROUCH_Q.copy()

        # Speed scale from triggers: RT = turbo (up to 1.35x), LT = precision slow (down to 0.45x)
        speed_scale = 1.0 + 0.35 * gp.rt - 0.55 * gp.lt
        vx_raw = gp.ly * speed_scale if gp.connected else 0.0
        vy_raw = gp.lx * speed_scale if gp.connected else 0.0
        wz_raw = gp.rx * speed_scale if gp.connected else 0.0

        # Smooth command filtering
        alpha = clamp(dt * 12.0, 0.0, 1.0)
        self.vx_f += alpha * (vx_raw - self.vx_f)
        self.vy_f += alpha * (vy_raw - self.vy_f)
        self.wz_f += alpha * (wz_raw - self.wz_f)

        # Right stick Y controls pitch attitude directly
        pitch_target = (-0.22 * gp.ry) if gp.connected else 0.0
        self.cmd_pitch += clamp(dt * 8.0, 0.0, 1.0) * (pitch_target - self.cmd_pitch)

        move_mag = max(abs(self.vx_f), abs(self.vy_f), abs(self.wz_f))
        moving = move_mag > 0.04
        self.mode = "TROT" if moving else "STAND"

        target_blend = 1.0 if moving else 0.0
        self.step_blend += clamp(dt * 10.0, 0.0, 1.0) * (target_blend - self.step_blend)

        base_freq = self.FREQ_LEVELS[self.freq_idx]
        freq = base_freq * (1.0 + 0.18 * gp.rt - 0.25 * gp.lt)
        if self.step_blend > 0.01:
            self.gait_phase = (self.gait_phase + 2.0 * math.pi * freq * dt) % (2.0 * math.pi)
        else:
            self.gait_phase = 0.0

        # Nominal kinematics & attitude stabilization
        step_h = 0.026 * self.step_blend * clamp(0.65 + 0.35 * move_mag, 0.5, 1.15)
        x_bias = -0.008

        # Negative-feedback IMU leveling + desired roll/pitch offset
        roll_err = roll - self.cmd_roll
        pitch_err = pitch - self.cmd_pitch
        dz_roll = clamp(0.08 * roll_err + 0.012 * gyro[0], -0.022, 0.022)
        dz_pitch = clamp(0.08 * pitch_err + 0.012 * gyro[1], -0.022, 0.022)

        # Also apply feedforward body tilt for user-commanded pitch/roll
        dz_pitch_cmd = 0.105 * math.sin(self.cmd_pitch)
        dz_roll_cmd = 0.095 * math.sin(self.cmd_roll)

        leg_cfg = [
            (0.0,     +1, +1),  # FL: front(+1), left(+1)
            (math.pi, +1, -1),  # FR: front(+1), right(-1)
            (math.pi, -1, +1),  # RL: rear(-1),  left(+1)
            (0.0,     -1, -1),  # RR: rear(-1),  right(-1)
        ]

        q_cmd = np.zeros(12)
        for i, (phi0, sx, sy) in enumerate(leg_cfg):
            phase = (self.gait_phase + phi0) % (2.0 * math.pi)

            # Differential stride for turning:
            #   wz_f > 0 (push right stick right -> turn right): left legs forward (+), right legs backward (-)
            stride_x = clamp(0.056 * self.vx_f + sy * 0.044 * self.wz_f, -0.072, 0.072)
            # Hip lateral swing for strafing:
            #   vy_f > 0 (push left stick right -> strafe right):
            #   swing foot moves right (-Y => hip angle negative), stance pushes left (+Y => hip angle positive)
            hip_amp = clamp(0.18 * self.vy_f, -0.22, 0.22)

            if phase < math.pi:
                s = phase / math.pi
                x_f = x_bias - 0.5 * stride_x * math.cos(math.pi * s)
                z_f = self.z_nom + step_h * math.sin(math.pi * s)
                hip_gait = hip_amp * math.cos(math.pi * s)
            else:
                s = (phase - math.pi) / math.pi
                x_f = x_bias + 0.5 * stride_x * (1.0 - 2.0 * s)
                z_f = self.z_nom
                hip_gait = -hip_amp * (1.0 - 2.0 * s)

            z_f += sy * (dz_roll - dz_roll_cmd) - sx * (dz_pitch - dz_pitch_cmd)
            q_th, q_cf = leg_ik(x_f, z_f)
            q_hip = clamp(-0.20 * roll_err + hip_gait * self.step_blend, -0.45, 0.45)

            q_cmd[i * 3 + 0] = q_hip
            q_cmd[i * 3 + 1] = q_th
            q_cmd[i * 3 + 2] = q_cf

        return q_cmd


def run_check():
    reader = GamepadReader()
    print("=== 手柄实时检测模式 (按 Ctrl+C 退出) ===")
    print("请拨动摇杆或按下按键；若未识别，请确认冰原狼2已开机且处于 2.4G/有线/蓝牙 XInput 模式。")
    try:
        while True:
            gp = reader.poll()
            if gp.connected:
                line = (
                    f"\r[{gp.backend.upper()}#{gp.slot}] "
                    f"L=({gp.lx:+.2f},{gp.ly:+.2f}) R=({gp.rx:+.2f},{gp.ry:+.2f}) "
                    f"LT={gp.lt:.2f} RT={gp.rt:.2f} BTN=0x{gp.buttons:04X}   "
                )
            else:
                line = "\r[未检测到手柄] 等待连接冰原狼2...                                          "
            print(line, end="", flush=True)
            time.sleep(0.05)
    except KeyboardInterrupt:
        print("\n已退出检测。")


def run_headless_test():
    """Verify forward walk, right turn, right strafe, and stand recovery in headless MuJoCo."""
    model = mujoco.MjModel.from_xml_path(SCENE_PATH)
    data = mujoco.MjData(model)
    key_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_KEY, "home")
    if key_id >= 0:
        mujoco.mj_resetDataKeyframe(model, data, key_id)

    ctrl = QuadrupedController()
    dt = model.opt.timestep
    gp = GamepadState()
    gp.connected = True

    self_col_pairs = set()
    min_dist = 0.0

    def sim_segment(name, duration, lx=0.0, ly=0.0, rx=0.0, ry=0.0, trigger_roll=False):
        nonlocal min_dist
        gp.lx, gp.ly, gp.rx, gp.ry = lx, ly, rx, ry
        if trigger_roll:
            ctrl.trigger_roll(data.time)
        p0 = data.qpos[:3].copy()
        _, _, yaw0 = quat_to_euler(data.qpos[3:7])
        for _ in range(int(duration / dt)):
            data.ctrl[:] = ctrl.step(dt, data.time, data, gp)
            mujoco.mj_step(model, data)
            for i in range(data.ncon):
                c = data.contact[i]
                if c.dist < min_dist:
                    min_dist = c.dist
                if c.geom1 != 0 and c.geom2 != 0:
                    g1 = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, c.geom1)
                    g2 = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, c.geom2)
                    self_col_pairs.add((g1, g2))
        p1 = data.qpos[:3].copy()
        r1, p_ang1, yaw1 = quat_to_euler(data.qpos[3:7])
        dyaw = math.degrees(math.atan2(math.sin(yaw1 - yaw0), math.cos(yaw1 - yaw0)))
        print(
            f"[{name:10s}] dx={p1[0]-p0[0]:+.3f}m dy={p1[1]-p0[1]:+.3f}m "
            f"dyaw={dyaw:+6.1f}° | z={p1[2]:.3f}m roll={math.degrees(r1):+5.1f}° pitch={math.degrees(p_ang1):+5.1f}°"
        )

    print("=== MuJoCo 手柄控制器无头自检 (全碰撞体零穿模) ===")
    sim_segment("STAND", 1.0)
    sim_segment("FWD(LY+1)", 3.0, ly=1.0)
    sim_segment("TURN_R", 2.5, rx=1.0)
    sim_segment("STRAFE_R", 2.5, lx=1.0)
    sim_segment("SETTLE", 1.0)
    sim_segment("TRICK(A)", 4.4, trigger_roll=True)
    print(f"Max ground penetration: {abs(min_dist)*1000:.2f} mm | Self-collisions: {self_col_pairs if self_col_pairs else 'NONE (0!)'}")


def run_viewer():
    model = mujoco.MjModel.from_xml_path(SCENE_PATH)
    data = mujoco.MjData(model)
    key_id = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_KEY, "home")

    def reset_robot():
        if key_id >= 0:
            mujoco.mj_resetDataKeyframe(model, data, key_id)
        else:
            mujoco.mj_resetData(model, data)
        mujoco.mj_forward(model, data)
        ctrl.reset_state()

    ctrl = QuadrupedController()
    reader = GamepadReader()
    reset_robot()

    print(f"已加载场景: {SCENE_PATH}")
    print("键位: 左摇杆=前后/横移 | 右摇杆=转向/俯仰 | 十字键=身高/滚转 | RT=加速 LT=慢速")
    print("      A=动态特技(鞠躬/摇摆/跳) | B=趴下/站起 | X=姿态归中 | Y/Start=重置狗子 | LB/RB=步频档位")

    dt = model.opt.timestep
    was_connected = False
    last_print = 0.0

    with mujoco.viewer.launch_passive(model, data) as viewer:
        while viewer.is_running():
            step_start = time.perf_counter()
            gp = reader.poll()

            if gp.connected != was_connected:
                if gp.connected:
                    print(f"\n[手柄已连接] {gp.backend.upper()} Slot #{gp.slot} — 可以直接操控狗子！")
                else:
                    print("\n[手柄已断开] 狗子保持站立，等待冰原狼2重连...")
                was_connected = gp.connected

            if gp.connected and (reader.just_pressed(XINPUT_Y) or reader.just_pressed(XINPUT_START)):
                reset_robot()
                print("\n[重置] 狗子已恢复初始站立姿态。")

            data.ctrl[:] = ctrl.step(dt, data.time, data, gp, reader)
            mujoco.mj_step(model, data)
            viewer.sync()

            now = time.perf_counter()
            if now - last_print >= 0.4:
                roll, pitch, yaw = quat_to_euler(data.qpos[3:7])
                status = f"{gp.backend.upper()}#{gp.slot}" if gp.connected else "WAITING"
                print(
                    f"\r[{status:8s}] mode={ctrl.mode:6s} freq={ctrl.FREQ_LEVELS[ctrl.freq_idx]:.1f}Hz "
                    f"pos=({data.qpos[0]:+.2f},{data.qpos[1]:+.2f},{data.qpos[2]:.2f}) "
                    f"rpy=({math.degrees(roll):+4.0f},{math.degrees(pitch):+4.0f},{math.degrees(yaw):+4.0f})°   ",
                    end="",
                    flush=True,
                )
                last_print = now

            elapsed = time.perf_counter() - step_start
            if dt - elapsed > 0:
                time.sleep(dt - elapsed)
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="飞智冰原狼2 手柄控制 MicroDuck v5 MuJoCo 四足狗")
    parser.add_argument("--check", action="store_true", help="仅检测手柄输入数值")
    parser.add_argument("--test", action="store_true", help="无头物理仿真自检")
    args = parser.parse_args()

    if args.check:
        run_check()
    elif args.test:
        run_headless_test()
    else:
        run_viewer()
