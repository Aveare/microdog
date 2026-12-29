#!/usr/bin/env python3
"""
MicroDuck 12-DOF Quadruped Parametric URDF Generator
====================================================
Hardware baseline:
  - 12x MicroDuck (UBTECH SAMD10 v8.04) bus servos: 50g each, 2.0 N*m @ 8.4V, 320 deg/s (5.58 rad/s)
  - Controller: DAMIAO DM-MC-Board01-V2.0 (STM32C593) + BMI088 IMU
  - Companion: NVIDIA Jetson Nano 4GB
  - Power: 4S LiPo + 8.4V/25A Buck (servos) + 5V/5A Buck (Nano)

Coordinate Convention (ROS / Isaac Lab / Unitree standard):
  +X: Forward | +Y: Left | +Z: Up
  Zero pose (q=0): legs straight down (-Z)
  Standing pose (default): hip=0.0, thigh=+0.75 rad, calf=-1.50 rad (all-knee-back, foot directly under hip)
"""

import math
import os
import xml.etree.ElementTree as ET
from xml.dom import minidom

# =============================================================================
# 1. Parametric Hardware Configuration (modify these after CAD / weighing)
# =============================================================================
CFG = {
    "robot_name": "microduck_dog",

    # Trunk (base_link): holds Jetson Nano 4GB + MC01-V2 + 4S LiPo + Power PCB + Frame
    "trunk_length": 0.240,   # X (m)
    "trunk_width":  0.120,   # Y (m)
    "trunk_height": 0.060,   # Z (m)
    "trunk_mass":   0.780,   # kg (Nano~0.25 + 4S LiPo~0.24 + MC01/PCB/Frame~0.29)
    "trunk_com":    (0.000, 0.000, 0.000),  # (x, y, z) m

    # IMU (BMI088 on DM-MC-Board01-V2.0) mounted near trunk center
    "imu_offset":   (0.020, 0.000, 0.015),  # (x, y, z) m

    # Hip mounting offsets from trunk center
    "hip_offset_x": 0.110,   # +/- X from trunk center (wheelbase = 220 mm)
    "hip_offset_y": 0.055,   # +/- Y from trunk center
    "hip_offset_z": 0.000,   # Z from trunk center

    # Hip (Abad) link: 1x servo (50g) + bracket (30g)
    "hip_mass":     0.080,   # kg
    "hip_length":   0.055,   # lateral offset from hip_joint to thigh_joint (m)
    "hip_radius":   0.022,   # visual/collision cylinder radius (m)

    # Thigh link: knee servo relocated to thigh root (2 servos ~100g + link ~20g)
    "thigh_length": 0.105,   # L1: hip pitch to knee pitch (105 mm)
    "thigh_width":  0.022,   # Y thickness (m)
    "thigh_depth":  0.028,   # X width (m)
    "thigh_mass":   0.120,   # kg
    "thigh_com_z": -0.025,   # CoM close to hip because knee servo is at thigh root

    # Calf link: lightweight linkage-driven shin (35g)
    "calf_length":  0.105,   # L2: knee pitch to foot center (105 mm)
    "calf_radius":  0.010,   # cylinder radius (m)
    "calf_mass":    0.035,   # kg
    "calf_com_z":  -0.045,   # CoM slightly above midpoint

    # Foot: rubber sphere at tip of calf
    "foot_radius":  0.014,   # m (14 mm)
    "foot_mass":    0.010,   # kg

    # MicroDuck Servo Actuator Limits (from 舵机使用说明书.md @ 8.4V)
    "servo_effort":   2.00,  # N*m (20 kg*cm @ 8.4V)
    "servo_velocity": 5.58,  # rad/s (320 deg/s)
    "joint_damping":  0.05,  # N*m*s/rad (baseline for sim)
    "joint_friction": 0.02,  # N*m (baseline for sim)

    # Joint angle limits (rad) - within servo's 540~3800 (~287 deg) travel
    "hip_limit":   (-0.60,  0.60),
    "thigh_limit": (-1.50,  2.20),
    "calf_limit":  (-2.50, -0.35),
}


# =============================================================================
# 2. Analytical Inertia Helpers (guaranteed positive-definite)
# =============================================================================
def box_inertia(m, x, y, z):
    ixx = (1.0 / 12.0) * m * (y * y + z * z)
    iyy = (1.0 / 12.0) * m * (x * x + z * z)
    izz = (1.0 / 12.0) * m * (x * x + y * y)
    return ixx, iyy, izz


def cylinder_inertia_z(m, r, h):
    """Cylinder aligned along Z axis."""
    ixx = (1.0 / 12.0) * m * (3 * r * r + h * h)
    iyy = ixx
    izz = 0.5 * m * r * r
    return ixx, iyy, izz


def cylinder_inertia_x(m, r, h):
    """Cylinder aligned along X axis."""
    ixx = 0.5 * m * r * r
    iyy = (1.0 / 12.0) * m * (3 * r * r + h * h)
    izz = iyy
    return ixx, iyy, izz


def sphere_inertia(m, r):
    i = 0.4 * m * r * r
    return i, i, i


def fmt(v):
    return f"{v:.6f}"


def add_inertial(link, mass, com, ixx, iyy, izz):
    inertial = ET.SubElement(link, "inertial")
    ET.SubElement(inertial, "origin", xyz=f"{fmt(com[0])} {fmt(com[1])} {fmt(com[2])}", rpy="0 0 0")
    ET.SubElement(inertial, "mass", value=fmt(mass))
    ET.SubElement(
        inertial,
        "inertia",
        ixx=f"{max(ixx, 1e-6):.6e}", ixy="0", ixz="0",
        iyy=f"{max(iyy, 1e-6):.6e}", iyz="0",
        izz=f"{max(izz, 1e-6):.6e}",
    )


def add_material(robot, name, rgba):
    mat = ET.SubElement(robot, "material", name=name)
    ET.SubElement(mat, "color", rgba=rgba)


def add_geom(parent, tag, xyz, rpy, geom_type, geom_attrs, material_name=None):
    el = ET.SubElement(parent, tag)
    ET.SubElement(el, "origin", xyz=xyz, rpy=rpy)
    geom = ET.SubElement(el, "geometry")
    ET.SubElement(geom, geom_type, **geom_attrs)
    if material_name is not None:
        ET.SubElement(el, "material", name=material_name)
    return el


# =============================================================================
# 3. Build URDF Tree
# =============================================================================
def build_urdf(cfg):
    robot = ET.Element("robot", name=cfg["robot_name"])

    # Materials
    add_material(robot, "chassis_dark", "0.18 0.20 0.24 1.0")
    add_material(robot, "servo_blue",   "0.16 0.48 0.82 1.0")
    add_material(robot, "thigh_grey",   "0.72 0.75 0.78 1.0")
    add_material(robot, "calf_orange",  "0.92 0.45 0.15 1.0")
    add_material(robot, "foot_rubber",  "0.10 0.10 0.10 1.0")
    add_material(robot, "imu_green",    "0.15 0.72 0.35 1.0")

    # -------------------------------------------------------------------------
    # Base Link (Trunk)
    # -------------------------------------------------------------------------
    base = ET.SubElement(robot, "link", name="base_link")
    lx, ly, lz = cfg["trunk_length"], cfg["trunk_width"], cfg["trunk_height"]
    ixx, iyy, izz = box_inertia(cfg["trunk_mass"], lx, ly, lz)
    add_inertial(base, cfg["trunk_mass"], cfg["trunk_com"], ixx, iyy, izz)
    box_str = f"{fmt(lx)} {fmt(ly)} {fmt(lz)}"
    add_geom(base, "visual",    "0 0 0", "0 0 0", "box", {"size": box_str}, "chassis_dark")
    add_geom(base, "collision", "0 0 0", "0 0 0", "box", {"size": box_str})

    # Front indicator bar (visual only, helps identify +X forward direction)
    add_geom(
        base, "visual",
        f"{fmt(lx * 0.5 - 0.005)} 0 {fmt(lz * 0.5 + 0.004)}", "0 0 0",
        "box", {"size": f"0.012 {fmt(ly * 0.6)} 0.008"}, "calf_orange"
    )

    # -------------------------------------------------------------------------
    # IMU Link (BMI088)
    # -------------------------------------------------------------------------
    imu = ET.SubElement(robot, "link", name="imu_link")
    ixx, iyy, izz = box_inertia(0.005, 0.02, 0.02, 0.005)
    add_inertial(imu, 0.005, (0, 0, 0), ixx, iyy, izz)
    add_geom(imu, "visual", "0 0 0", "0 0 0", "box", {"size": "0.022 0.022 0.006"}, "imu_green")

    imu_joint = ET.SubElement(robot, "joint", name="imu_joint", type="fixed")
    ET.SubElement(imu_joint, "parent", link="base_link")
    ET.SubElement(imu_joint, "child", link="imu_link")
    ox, oy, oz = cfg["imu_offset"]
    ET.SubElement(imu_joint, "origin", xyz=f"{fmt(ox)} {fmt(oy)} {fmt(oz)}", rpy="0 0 0")

    # -------------------------------------------------------------------------
    # 4 Legs: FL (Front-Left), FR (Front-Right), RL (Rear-Left), RR (Rear-Right)
    # Servo ID suggestion:
    #   Bus A (USART1): FL = 1,2,3 | FR = 4,5,6
    #   Bus B (UART3):  RL = 7,8,9 | RR = 10,11,12
    # -------------------------------------------------------------------------
    legs = [
        ("FL", +1, +1),  # +X front, +Y left
        ("FR", +1, -1),  # +X front, -Y right
        ("RL", -1, +1),  # -X rear,  +Y left
        ("RR", -1, -1),  # -X rear,  -Y right
    ]

    for prefix, sx, sy in legs:
        # 1) Hip (Abad) Link & Joint (roll around +X)
        hip_link = ET.SubElement(robot, "link", name=f"{prefix}_hip")
        hip_com = (0.0, sy * cfg["hip_length"] * 0.4, 0.0)
        ixx, iyy, izz = cylinder_inertia_x(cfg["hip_mass"], cfg["hip_radius"], 0.045)
        add_inertial(hip_link, cfg["hip_mass"], hip_com, ixx, iyy, izz)
        add_geom(
            hip_link, "visual",
            f"0 {fmt(sy * cfg['hip_length'] * 0.35)} 0", f"0 {fmt(math.pi / 2)} 0",
            "cylinder", {"radius": fmt(cfg["hip_radius"]), "length": "0.045"}, "servo_blue"
        )
        add_geom(
            hip_link, "collision",
            f"0 {fmt(sy * cfg['hip_length'] * 0.35)} 0", f"0 {fmt(math.pi / 2)} 0",
            "cylinder", {"radius": fmt(cfg["hip_radius"]), "length": "0.045"}
        )

        hip_joint = ET.SubElement(robot, "joint", name=f"{prefix}_hip_joint", type="revolute")
        ET.SubElement(hip_joint, "parent", link="base_link")
        ET.SubElement(hip_joint, "child", link=f"{prefix}_hip")
        ET.SubElement(
            hip_joint, "origin",
            xyz=f"{fmt(sx * cfg['hip_offset_x'])} {fmt(sy * cfg['hip_offset_y'])} {fmt(cfg['hip_offset_z'])}",
            rpy="0 0 0"
        )
        ET.SubElement(hip_joint, "axis", xyz="1 0 0")
        ET.SubElement(
            hip_joint, "limit",
            lower=fmt(cfg["hip_limit"][0]), upper=fmt(cfg["hip_limit"][1]),
            effort=fmt(cfg["servo_effort"]), velocity=fmt(cfg["servo_velocity"])
        )
        ET.SubElement(
            hip_joint, "dynamics",
            damping=fmt(cfg["joint_damping"]), friction=fmt(cfg["joint_friction"])
        )

        # 2) Thigh Link & Joint (pitch around +Y)
        thigh_link = ET.SubElement(robot, "link", name=f"{prefix}_thigh")
        l1 = cfg["thigh_length"]
        tw, td = cfg["thigh_width"], cfg["thigh_depth"]
        ixx, iyy, izz = box_inertia(cfg["thigh_mass"], td, tw, l1)
        add_inertial(thigh_link, cfg["thigh_mass"], (0.0, 0.0, cfg["thigh_com_z"]), ixx, iyy, izz)
        add_geom(
            thigh_link, "visual",
            f"0 0 {fmt(-l1 * 0.5)}", "0 0 0",
            "box", {"size": f"{fmt(td)} {fmt(tw)} {fmt(l1)}"}, "thigh_grey"
        )
        add_geom(
            thigh_link, "collision",
            f"0 0 {fmt(-l1 * 0.5)}", "0 0 0",
            "box", {"size": f"{fmt(td)} {fmt(tw)} {fmt(l1)}"}
        )

        thigh_joint = ET.SubElement(robot, "joint", name=f"{prefix}_thigh_joint", type="revolute")
        ET.SubElement(thigh_joint, "parent", link=f"{prefix}_hip")
        ET.SubElement(thigh_joint, "child", link=f"{prefix}_thigh")
        ET.SubElement(
            thigh_joint, "origin",
            xyz=f"0 {fmt(sy * cfg['hip_length'])} 0", rpy="0 0 0"
        )
        ET.SubElement(thigh_joint, "axis", xyz="0 1 0")
        ET.SubElement(
            thigh_joint, "limit",
            lower=fmt(cfg["thigh_limit"][0]), upper=fmt(cfg["thigh_limit"][1]),
            effort=fmt(cfg["servo_effort"]), velocity=fmt(cfg["servo_velocity"])
        )
        ET.SubElement(
            thigh_joint, "dynamics",
            damping=fmt(cfg["joint_damping"]), friction=fmt(cfg["joint_friction"])
        )

        # 3) Calf Link & Joint (knee pitch around +Y)
        calf_link = ET.SubElement(robot, "link", name=f"{prefix}_calf")
        l2 = cfg["calf_length"]
        cr = cfg["calf_radius"]
        ixx, iyy, izz = cylinder_inertia_z(cfg["calf_mass"], cr, l2)
        add_inertial(calf_link, cfg["calf_mass"], (0.0, 0.0, cfg["calf_com_z"]), ixx, iyy, izz)
        add_geom(
            calf_link, "visual",
            f"0 0 {fmt(-l2 * 0.5)}", "0 0 0",
            "cylinder", {"radius": fmt(cr), "length": fmt(l2)}, "calf_orange"
        )
        add_geom(
            calf_link, "collision",
            f"0 0 {fmt(-l2 * 0.5)}", "0 0 0",
            "cylinder", {"radius": fmt(cr), "length": fmt(l2)}
        )

        calf_joint = ET.SubElement(robot, "joint", name=f"{prefix}_calf_joint", type="revolute")
        ET.SubElement(calf_joint, "parent", link=f"{prefix}_thigh")
        ET.SubElement(calf_joint, "child", link=f"{prefix}_calf")
        ET.SubElement(calf_joint, "origin", xyz=f"0 0 {fmt(-l1)}", rpy="0 0 0")
        ET.SubElement(calf_joint, "axis", xyz="0 1 0")
        ET.SubElement(
            calf_joint, "limit",
            lower=fmt(cfg["calf_limit"][0]), upper=fmt(cfg["calf_limit"][1]),
            effort=fmt(cfg["servo_effort"]), velocity=fmt(cfg["servo_velocity"])
        )
        ET.SubElement(
            calf_joint, "dynamics",
            damping=fmt(cfg["joint_damping"]), friction=fmt(cfg["joint_friction"])
        )

        # 4) Foot Link & Fixed Joint
        foot_link = ET.SubElement(robot, "link", name=f"{prefix}_foot")
        fr = cfg["foot_radius"]
        ixx, iyy, izz = sphere_inertia(cfg["foot_mass"], fr)
        add_inertial(foot_link, cfg["foot_mass"], (0.0, 0.0, 0.0), ixx, iyy, izz)
        add_geom(foot_link, "visual",    "0 0 0", "0 0 0", "sphere", {"radius": fmt(fr)}, "foot_rubber")
        add_geom(foot_link, "collision", "0 0 0", "0 0 0", "sphere", {"radius": fmt(fr)})

        foot_joint = ET.SubElement(robot, "joint", name=f"{prefix}_foot_fixed", type="fixed")
        ET.SubElement(foot_joint, "parent", link=f"{prefix}_calf")
        ET.SubElement(foot_joint, "child", link=f"{prefix}_foot")
        ET.SubElement(foot_joint, "origin", xyz=f"0 0 {fmt(-l2)}", rpy="0 0 0")

    return robot


def build_mjcf_scene(cfg):
    """Build a ready-to-simulate MuJoCo MJCF scene with floor, freejoint, PD actuators & stand keyframe."""
    mj = ET.Element("mujoco", model=cfg["robot_name"])
    ET.SubElement(mj, "compiler", angle="radian", autolimits="true")
    ET.SubElement(mj, "option", timestep="0.002", gravity="0 0 -9.81", integrator="implicitfast")

    # Visual & skybox settings
    visual = ET.SubElement(mj, "visual")
    ET.SubElement(visual, "headlight", diffuse="0.6 0.6 0.6", ambient="0.3 0.3 0.3", specular="0 0 0")
    ET.SubElement(visual, "rgba", haze="0.15 0.25 0.35 1")
    ET.SubElement(visual, "global", azimuth="135", elevation="-20")

    # Assets: checkered floor + skybox
    asset = ET.SubElement(mj, "asset")
    ET.SubElement(
        asset, "texture", type="skybox", builtin="gradient",
        rgb1="0.3 0.5 0.7", rgb2="0 0 0", width="512", height="3072"
    )
    ET.SubElement(
        asset, "texture", type="2d", name="groundplane", builtin="checker",
        mark="edge", rgb1="0.2 0.3 0.4", rgb2="0.1 0.2 0.3",
        markrgb="0.8 0.8 0.8", width="300", height="300"
    )
    ET.SubElement(
        asset, "material", name="groundplane", texture="groundplane",
        texuniform="true", texrepeat="5 5", reflectance="0.2"
    )

    # Defaults (geared servo armature + damping for stable PD control)
    default = ET.SubElement(mj, "default")
    ET.SubElement(default, "joint", damping="0.35", armature="0.005", frictionloss="0.02")
    ET.SubElement(default, "geom", condim="3", friction="1.0 0.005 0.0001")
    ET.SubElement(
        default, "position",
        kp="18.0", kv="0.8",
        forcerange=f"{fmt(-cfg['servo_effort'])} {fmt(cfg['servo_effort'])}"
    )

    worldbody = ET.SubElement(mj, "worldbody")
    ET.SubElement(worldbody, "light", pos="0 0 2.0", dir="0 0 -1", directional="true")
    ET.SubElement(worldbody, "geom", name="floor", size="0 0 0.05", type="plane", material="groundplane")

    # Compute standing height for initial drop
    q_thigh = 0.75
    q_calf = -1.50
    l1, l2 = cfg["thigh_length"], cfg["calf_length"]
    stand_h = l1 * math.cos(q_thigh) + l2 * math.cos(q_thigh + q_calf) + cfg["foot_radius"]
    spawn_z = stand_h + 0.015  # drop gently ~1.5 cm onto floor

    # Trunk body with freejoint
    base = ET.SubElement(worldbody, "body", name="base_link", pos=f"0 0 {fmt(spawn_z)}")
    ET.SubElement(base, "freejoint", name="root")
    lx, ly, lz = cfg["trunk_length"], cfg["trunk_width"], cfg["trunk_height"]
    ixx, iyy, izz = box_inertia(cfg["trunk_mass"], lx, ly, lz)
    ET.SubElement(
        base, "inertial",
        pos=f"{fmt(cfg['trunk_com'][0])} {fmt(cfg['trunk_com'][1])} {fmt(cfg['trunk_com'][2])}",
        mass=fmt(cfg["trunk_mass"]),
        diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}"
    )
    ET.SubElement(
        base, "geom", name="trunk_geom", type="box",
        size=f"{fmt(lx * 0.5)} {fmt(ly * 0.5)} {fmt(lz * 0.5)}",
        rgba="0.18 0.20 0.24 1"
    )
    # Front indicator bar (+X)
    ET.SubElement(
        base, "geom", name="front_indicator", type="box",
        pos=f"{fmt(lx * 0.5 - 0.005)} 0 {fmt(lz * 0.5 + 0.004)}",
        size=f"0.006 {fmt(ly * 0.3)} 0.004",
        rgba="0.92 0.45 0.15 1", contype="0", conaffinity="0"
    )
    # IMU site (BMI088)
    ox, oy, oz = cfg["imu_offset"]
    ET.SubElement(
        base, "site", name="imu_site",
        pos=f"{fmt(ox)} {fmt(oy)} {fmt(oz)}",
        size="0.01", rgba="0.15 0.72 0.35 1"
    )

    actuator = ET.SubElement(mj, "actuator")
    sensor = ET.SubElement(mj, "sensor")
    ET.SubElement(sensor, "gyro", name="imu_gyro", site="imu_site")
    ET.SubElement(sensor, "accelerometer", name="imu_acc", site="imu_site")
    ET.SubElement(sensor, "framequat", name="imu_quat", objtype="site", objname="imu_site")

    legs = [
        ("FL", +1, +1),
        ("FR", +1, -1),
        ("RL", -1, +1),
        ("RR", -1, -1),
    ]

    for prefix, sx, sy in legs:
        # 1) Hip
        hip_body = ET.SubElement(
            base, "body", name=f"{prefix}_hip",
            pos=f"{fmt(sx * cfg['hip_offset_x'])} {fmt(sy * cfg['hip_offset_y'])} {fmt(cfg['hip_offset_z'])}"
        )
        ixx, iyy, izz = cylinder_inertia_x(cfg["hip_mass"], cfg["hip_radius"], 0.045)
        ET.SubElement(
            hip_body, "inertial",
            pos=f"0 {fmt(sy * cfg['hip_length'] * 0.4)} 0",
            mass=fmt(cfg["hip_mass"]),
            diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}"
        )
        ET.SubElement(
            hip_body, "joint", name=f"{prefix}_hip_joint", type="hinge", axis="1 0 0",
            range=f"{fmt(cfg['hip_limit'][0])} {fmt(cfg['hip_limit'][1])}"
        )
        ET.SubElement(
            hip_body, "geom", name=f"{prefix}_hip_geom", type="cylinder",
            pos=f"0 {fmt(sy * cfg['hip_length'] * 0.35)} 0",
            euler=f"0 {fmt(math.pi / 2)} 0",
            size=f"{fmt(cfg['hip_radius'])} 0.0225",
            rgba="0.16 0.48 0.82 1", contype="0", conaffinity="0"
        )

        # 2) Thigh
        thigh_body = ET.SubElement(
            hip_body, "body", name=f"{prefix}_thigh",
            pos=f"0 {fmt(sy * cfg['hip_length'])} 0"
        )
        tw, td = cfg["thigh_width"], cfg["thigh_depth"]
        ixx, iyy, izz = box_inertia(cfg["thigh_mass"], td, tw, l1)
        ET.SubElement(
            thigh_body, "inertial",
            pos=f"0 0 {fmt(cfg['thigh_com_z'])}",
            mass=fmt(cfg["thigh_mass"]),
            diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}"
        )
        ET.SubElement(
            thigh_body, "joint", name=f"{prefix}_thigh_joint", type="hinge", axis="0 1 0",
            range=f"{fmt(cfg['thigh_limit'][0])} {fmt(cfg['thigh_limit'][1])}"
        )
        ET.SubElement(
            thigh_body, "geom", name=f"{prefix}_thigh_geom", type="box",
            pos=f"0 0 {fmt(-l1 * 0.5)}",
            size=f"{fmt(td * 0.5)} {fmt(tw * 0.5)} {fmt(l1 * 0.5)}",
            rgba="0.72 0.75 0.78 1"
        )

        # 3) Calf + Foot
        calf_body = ET.SubElement(
            thigh_body, "body", name=f"{prefix}_calf",
            pos=f"0 0 {fmt(-l1)}"
        )
        cr = cfg["calf_radius"]
        ixx, iyy, izz = cylinder_inertia_z(cfg["calf_mass"], cr, l2)
        ET.SubElement(
            calf_body, "inertial",
            pos=f"0 0 {fmt(cfg['calf_com_z'])}",
            mass=fmt(cfg["calf_mass"]),
            diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}"
        )
        ET.SubElement(
            calf_body, "joint", name=f"{prefix}_calf_joint", type="hinge", axis="0 1 0",
            range=f"{fmt(cfg['calf_limit'][0])} {fmt(cfg['calf_limit'][1])}"
        )
        ET.SubElement(
            calf_body, "geom", name=f"{prefix}_calf_geom", type="cylinder",
            pos=f"0 0 {fmt(-l2 * 0.5)}",
            size=f"{fmt(cr)} {fmt(l2 * 0.5)}",
            rgba="0.92 0.45 0.15 1"
        )
        ET.SubElement(
            calf_body, "geom", name=f"{prefix}_foot_geom", type="sphere",
            pos=f"0 0 {fmt(-l2)}",
            size=f"{fmt(cfg['foot_radius'])}",
            rgba="0.10 0.10 0.10 1",
            mass=fmt(cfg["foot_mass"])
        )

        # Position actuators (servo position mode)
        ET.SubElement(
            actuator, "position", name=f"{prefix}_hip_act", joint=f"{prefix}_hip_joint",
            ctrlrange=f"{fmt(cfg['hip_limit'][0])} {fmt(cfg['hip_limit'][1])}"
        )
        ET.SubElement(
            actuator, "position", name=f"{prefix}_thigh_act", joint=f"{prefix}_thigh_joint",
            ctrlrange=f"{fmt(cfg['thigh_limit'][0])} {fmt(cfg['thigh_limit'][1])}"
        )
        ET.SubElement(
            actuator, "position", name=f"{prefix}_calf_act", joint=f"{prefix}_calf_joint",
            ctrlrange=f"{fmt(cfg['calf_limit'][0])} {fmt(cfg['calf_limit'][1])}"
        )

    # Standing keyframe (home)
    keyframe = ET.SubElement(mj, "keyframe")
    leg_q = f"0 {q_thigh} {q_calf}"
    all_joints_q = " ".join([leg_q] * 4)
    ET.SubElement(
        keyframe, "key", name="home",
        qpos=f"0 0 {fmt(spawn_z)} 1 0 0 0 {all_joints_q}",
        ctrl=all_joints_q
    )

    return mj


def main():
    out_dir = os.path.dirname(os.path.abspath(__file__))
    urdf_path = os.path.join(out_dir, f"{CFG['robot_name']}.urdf")
    mjcf_path = os.path.join(out_dir, f"{CFG['robot_name']}_scene.xml")

    robot = build_urdf(CFG)
    raw_xml = ET.tostring(robot, encoding="utf-8")
    pretty_xml = minidom.parseString(raw_xml).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    with open(urdf_path, "w", encoding="utf-8") as f:
        f.write(pretty_xml)

    mjcf = build_mjcf_scene(CFG)
    raw_mjcf = ET.tostring(mjcf, encoding="utf-8")
    pretty_mjcf = minidom.parseString(raw_mjcf).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    with open(mjcf_path, "w", encoding="utf-8") as f:
        f.write(pretty_mjcf)

    # Validation summary
    total_mass = (
        CFG["trunk_mass"]
        + 0.005  # imu
        + 4 * (CFG["hip_mass"] + CFG["thigh_mass"] + CFG["calf_mass"] + CFG["foot_mass"])
    )
    q_thigh = 0.75
    q_calf = -1.50
    l1, l2 = CFG["thigh_length"], CFG["calf_length"]
    foot_x = -l1 * math.sin(q_thigh) - l2 * math.sin(q_thigh + q_calf)
    stand_h = l1 * math.cos(q_thigh) + l2 * math.cos(q_thigh + q_calf) + CFG["foot_radius"]

    print(f"Generated URDF : {urdf_path}")
    print(f"Generated MJCF : {mjcf_path}")
    print(f"Total mass     : {total_mass:.3f} kg")
    print(f"Wheelbase (X)  : {CFG['hip_offset_x'] * 2 * 1000:.1f} mm")
    print(f"Track     (Y)  : {(CFG['hip_offset_y'] + CFG['hip_length']) * 2 * 1000:.1f} mm")
    print(f"Leg lengths    : L1={l1*1000:.1f} mm, L2={l2*1000:.1f} mm")
    print(f"Standing pose  : hip=0.0, thigh={q_thigh:+.2f} rad, calf={q_calf:+.2f} rad")
    print(f"  -> Foot X offset under hip : {foot_x*1000:+.2f} mm")
    print(f"  -> Trunk center height (Z) : {stand_h*1000:.1f} mm")


if __name__ == "__main__":
    main()
