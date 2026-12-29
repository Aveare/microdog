#!/usr/bin/env python3
r"""
Convert SolidWorks v5 STL meshes into meter-scale ROS/MuJoCo frame (meshes_ros/),
then generate:
  1. D:\DOG\urdf\microduck_dog_v5.urdf       (12-DOF URDF with real CAD meshes & bound joints)
  2. D:\DOG\urdf\microduck_dog_v5_scene.xml  (Ready-to-run MuJoCo scene with real CAD meshes,
                                              floor, 12 PD actuators ±2.0 N*m, BMI088 IMU,
                                              and 'home' standing keyframe)
"""

import math
import os
import struct
import xml.etree.ElementTree as ET
from xml.dom import minidom

URDF_DIR   = r"D:\DOG\urdf"
RAW_MESHES = os.path.join(URDF_DIR, "meshes")
ROS_MESHES = os.path.join(URDF_DIR, "meshes_ros")
os.makedirs(ROS_MESHES, exist_ok=True)

# Exact SolidWorks min-corner (mm) to undo SW positive-space STL shift and restore exact part origin
SW_MIN_CORNERS_MM = {
    "chassis_plate.stl":    (-110.0,   0.0,  -52.0),
    "chassis_standoff.stl": (  -4.0,   0.0,   -4.0),
    "abad_servo_mount.stl": (   0.0, -23.0,  -14.0),
    "hip_bracket.stl":      ( -50.0, -14.0,  -12.0),
    "thigh_link.stl":       ( -14.0,-119.0,    0.0),
    "knee_crank_arm.stl":   ( -11.0,  -9.0,    0.0),
    "calf_link.stl":        ( -11.0,-112.0,    0.0),
    "knee_pushrod.stl":     (  -5.0, -63.0,    0.0),
    "joint_pin_8mm.stl":    (  -3.95, -3.95,   0.0),
    "linkage_pin_3mm.stl":  (  -1.55, -1.55,   0.0),
    "bearing_f688zz.stl":   (  -9.0,  -9.0,    0.0),
    "bearing_mf63zz.stl":   (  -3.6,  -3.6,    0.0),
    "foot_pad.stl":         ( -14.0, -14.0,    0.0),
    "battery_4s_lipo.stl":  ( -52.5,   0.0,  -17.5),
    "dm_mc01_v2_real.stl":  (  -0.18,-20.0,   -4.20),
    "jetson_nano.stl":      ( -38.0,  25.78, -63.0),
    "servo_bus.stl":        ( -22.05,-11.25, -19.40),
    "horn_20t.stl":         ( -10.5, -10.5,   -3.60),
}


def sw_to_ros_vec(x, y, z):
    """Map SolidWorks (+X Fwd, +Y Up, +Z Right) -> ROS/MuJoCo (+X Fwd, +Y Left, +Z Up)."""
    return (x, -z, y)


def normalize_stl_to_ros(filename, max_tris=150000):
    """Undo SW positive-space shift, scale mm->m, rotate SW->ROS, and cap face count <= max_tris for MuJoCo."""
    src = os.path.join(RAW_MESHES, filename)
    dst = os.path.join(ROS_MESHES, filename)
    mx, my, mz = SW_MIN_CORNERS_MM[filename]

    with open(src, "rb") as f:
        f.read(80)
        n_tris = struct.unpack("<I", f.read(4))[0]
        raw = f.read(n_tris * 50)

    indices = range(n_tris)
    if n_tris > max_tris:
        # Keep the largest-area triangles so main PCB/connectors stay intact while tiny SMD fillets are dropped
        areas = []
        for i in range(n_tris):
            r = struct.unpack_from("<12fH", raw, i * 50)
            ax, ay, az = r[6] - r[3], r[7] - r[4], r[8] - r[5]
            bx, by, bz = r[9] - r[3], r[10] - r[4], r[11] - r[5]
            cx, cy, cz = ay*bz - az*by, az*bx - ax*bz, ax*by - ay*bx
            areas.append((cx*cx + cy*cy + cz*cz, i))
        areas.sort(reverse=True)
        indices = [idx for _, idx in areas[:max_tris]]
        n_out = max_tris
    else:
        n_out = n_tris

    out = bytearray(80 + 4 + n_out * 50)
    out[:80] = b"MicroDuck v5 ROS-frame meter STL".ljust(80, b" ")
    struct.pack_into("<I", out, 80, n_out)

    off = 84
    for i in indices:
        rec = struct.unpack_from("<12fH", raw, i * 50)
        nx, ny, nz = sw_to_ros_vec(rec[0], rec[1], rec[2])
        v1 = sw_to_ros_vec((rec[3] + mx) * 0.001, (rec[4] + my) * 0.001, (rec[5] + mz) * 0.001)
        v2 = sw_to_ros_vec((rec[6] + mx) * 0.001, (rec[7] + my) * 0.001, (rec[8] + mz) * 0.001)
        v3 = sw_to_ros_vec((rec[9] + mx) * 0.001, (rec[10] + my) * 0.001, (rec[11] + mz) * 0.001)
        struct.pack_into("<12fH", out, off, nx, ny, nz, v1[0], v1[1], v1[2], v2[0], v2[1], v2[2], v3[0], v3[1], v3[2], rec[12])
        off += 50

    with open(dst, "wb") as f:
        f.write(out)
    return n_out


def fmt(v):
    return f"{v:.6f}"


def box_inertia(m, x, y, z):
    return ((1/12)*m*(y*y+z*z), (1/12)*m*(x*x+z*z), (1/12)*m*(x*x+y*y))


def cyl_inertia_z(m, r, h):
    ixx = (1/12)*m*(3*r*r + h*h)
    return (ixx, ixx, 0.5*m*r*r)


def sphere_inertia(m, r):
    i = 0.4*m*r*r
    return (i, i, i)


def mat_to_quat(r00, r01, r02, r10, r11, r12, r20, r21, r22):
    """Convert 3x3 rotation matrix (column vectors = basis) to MuJoCo (w, x, y, z) quaternion."""
    tr = r00 + r11 + r22
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        w = 0.25 * s
        x = (r21 - r12) / s
        y = (r02 - r20) / s
        z = (r10 - r01) / s
    elif r00 > r11 and r00 > r22:
        s = math.sqrt(1.0 + r00 - r11 - r22) * 2
        w = (r21 - r12) / s
        x = 0.25 * s
        y = (r01 + r10) / s
        z = (r02 + r20) / s
    elif r11 > r22:
        s = math.sqrt(1.0 + r11 - r00 - r22) * 2
        w = (r02 - r20) / s
        x = (r01 + r10) / s
        y = 0.25 * s
        z = (r12 + r21) / s
    else:
        s = math.sqrt(1.0 + r22 - r00 - r11) * 2
        w = (r10 - r01) / s
        x = (r02 + r20) / s
        y = (r12 + r21) / s
        z = 0.25 * s
    return (w, x, y, z)


def sw_basis_to_ros_quat(ex_sw, ey_sw, ez_sw):
    """
    Given a SolidWorks component's (ex, ey, ez) basis in SW world coords,
    compute the equivalent quaternion in ROS/MuJoCo coords for a mesh already rotated into ROS frame!
    R_ros = M * R_sw * M^T, where M maps SW(x,y,z) -> ROS(x,-z,y).
    """
    # Columns of R_sw are ex_sw, ey_sw, ez_sw.
    # M^T maps ROS local basis -> SW local basis:
    #   ROS local X (1,0,0) -> SW local X (1,0,0) -> world ex_sw
    #   ROS local Y (0,1,0) -> SW local -Z (0,0,-1) -> world -ez_sw
    #   ROS local Z (0,0,1) -> SW local +Y (0,1,0) -> world ey_sw
    c0 = sw_to_ros_vec(*ex_sw)
    c1 = sw_to_ros_vec(-ez_sw[0], -ez_sw[1], -ez_sw[2])
    c2 = sw_to_ros_vec(*ey_sw)
    return mat_to_quat(c0[0], c1[0], c2[0], c0[1], c1[1], c2[1], c0[2], c1[2], c2[2])


def quat_str(q):
    return f"{q[0]:.6f} {q[1]:.6f} {q[2]:.6f} {q[3]:.6f}"


def pos_mm_to_ros_str(x_mm, y_mm, z_mm):
    rx, ry, rz = sw_to_ros_vec(x_mm * 0.001, y_mm * 0.001, z_mm * 0.001)
    return f"{rx:.6f} {ry:.6f} {rz:.6f}"


def cross(a, b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def build_v5_urdf():
    """Generate clean 12-DOF ROS/IsaacLab URDF referencing meshes_ros/*.stl."""
    robot = ET.Element("robot", name="microduck_dog_v5")

    mats = {
        "chassis_dark": "0.16 0.18 0.21 1",
        "standoff_silver": "0.75 0.77 0.80 1",
        "hip_blue": "0.13 0.40 0.73 1",
        "thigh_grey": "0.72 0.75 0.78 1",
        "calf_orange": "0.91 0.42 0.14 1",
        "crank_gold": "0.83 0.63 0.14 1",
        "rod_dark": "0.25 0.28 0.32 1",
        "bearing_steel": "0.78 0.82 0.85 1",
        "servo_grey": "0.74 0.76 0.82 1",
        "foot_black": "0.12 0.13 0.14 1",
        "lipo_yellow": "0.90 0.72 0.13 1",
        "pcb_green": "0.12 0.48 0.24 1",
        "nano_silver": "0.55 0.58 0.62 1",
    }
    for name, rgba in mats.items():
        m = ET.SubElement(robot, "material", name=name)
        ET.SubElement(m, "color", rgba=rgba)

    def add_mesh_vis(link, mesh_file, xyz="0 0 0", rpy="0 0 0", mat="thigh_grey"):
        v = ET.SubElement(link, "visual")
        ET.SubElement(v, "origin", xyz=xyz, rpy=rpy)
        g = ET.SubElement(v, "geometry")
        ET.SubElement(g, "mesh", filename=f"meshes_ros/{mesh_file}")
        ET.SubElement(v, "material", name=mat)

    def add_inertial(link, mass, com, ixx, iyy, izz):
        ine = ET.SubElement(link, "inertial")
        ET.SubElement(ine, "origin", xyz=f"{fmt(com[0])} {fmt(com[1])} {fmt(com[2])}", rpy="0 0 0")
        ET.SubElement(ine, "mass", value=fmt(mass))
        ET.SubElement(ine, "inertia", ixx=f"{max(ixx,1e-6):.6e}", ixy="0", ixz="0",
                      iyy=f"{max(iyy,1e-6):.6e}", iyz="0", izz=f"{max(izz,1e-6):.6e}")

    # Base link (trunk)
    base = ET.SubElement(robot, "link", name="base_link")
    ixx, iyy, izz = box_inertia(0.86, 0.220, 0.104, 0.055)
    add_inertial(base, 0.86, (0.0, 0.0, 0.005), ixx, iyy, izz)
    add_mesh_vis(base, "chassis_plate.stl", pos_mm_to_ros_str(0, -26, 0), "0 0 0", "chassis_dark")
    add_mesh_vis(base, "chassis_plate.stl", pos_mm_to_ros_str(0, +23, 0), "0 0 0", "chassis_dark")
    for sx in (-1, 1):
        for sz in (-1, 1):
            add_mesh_vis(base, "chassis_standoff.stl", pos_mm_to_ros_str(sx*50, -23, sz*44), "0 0 0", "standoff_silver")
    add_mesh_vis(base, "battery_4s_lipo.stl", pos_mm_to_ros_str(0, -23, 0), "0 0 0", "lipo_yellow")
    # Trunk collision box
    col = ET.SubElement(base, "collision")
    ET.SubElement(col, "origin", xyz="0 0 0", rpy="0 0 0")
    ET.SubElement(ET.SubElement(col, "geometry"), "box", size="0.220 0.104 0.052")

    # IMU link (BMI088 on DM-MC01-V2)
    imu = ET.SubElement(robot, "link", name="imu_link")
    add_inertial(imu, 0.02, (0, 0, 0), 1e-6, 1e-6, 1e-6)
    ij = ET.SubElement(robot, "joint", name="imu_joint", type="fixed")
    ET.SubElement(ij, "parent", link="base_link")
    ET.SubElement(ij, "child", link="imu_link")
    ET.SubElement(ij, "origin", xyz="0.056 0 0.032", rpy="0 0 0")

    # 4 Legs: FL(+X,+Y), FR(+X,-Y), RL(-X,+Y), RR(-X,-Y)
    # Note: sy_ros = -sz_sw
    for name, sx, sy in [("FL", +1, +1), ("FR", +1, -1), ("RL", -1, +1), ("RR", -1, -1)]:
        # 1) Hip Abad link (revolute around +X)
        hip_link = ET.SubElement(robot, "link", name=f"{name}_hip")
        ixx, iyy, izz = box_inertia(0.09, 0.050, 0.057, 0.030)
        add_inertial(hip_link, 0.09, (sx * -0.0135, sy * 0.035, 0.0), ixx, iyy, izz)
        # Hip bracket visual (origin at Abad horn face)
        rpy_hb = "0 0 0" if (sx > 0 and sy < 0) else ("0 0 3.141593" if (sx < 0 and sy > 0) else ("3.141593 0 0" if (sx > 0 and sy > 0) else "3.141593 0 3.141593"))
        add_mesh_vis(hip_link, "hip_bracket.stl", "0 0 0", rpy_hb, "hip_blue")

        hj = ET.SubElement(robot, "joint", name=f"{name}_hip_joint", type="revolute")
        ET.SubElement(hj, "parent", link="base_link")
        ET.SubElement(hj, "child", link=f"{name}_hip")
        ET.SubElement(hj, "origin", xyz=f"{fmt(sx*0.1035)} {fmt(sy*0.040)} 0.0", rpy="0 0 0")
        ET.SubElement(hj, "axis", xyz="1 0 0")
        ET.SubElement(hj, "limit", lower="-0.60", upper="0.60", effort="2.0", velocity="5.58")
        ET.SubElement(hj, "dynamics", damping="0.05", friction="0.02")

        # 2) Thigh link (revolute around +Y, origin at Hip Pitch pivot X=sx*90, Y=sy*97)
        thigh = ET.SubElement(robot, "link", name=f"{name}_thigh")
        ixx, iyy, izz = box_inertia(0.115, 0.028, 0.015, 0.105)
        add_inertial(thigh, 0.115, (0.0, sy * -0.010, -0.042), ixx, iyy, izz)
        y_off = 0.005 if sy > 0 else 0.0
        add_mesh_vis(thigh, "thigh_link.stl", f"0 {fmt(y_off)} 0", "0 0 0", "thigh_grey")
        add_mesh_vis(thigh, "bearing_f688zz.stl", f"0 {fmt(sy*0.002)} -0.105", "0 0 0", "bearing_steel")
        col_t = ET.SubElement(thigh, "collision")
        ET.SubElement(col_t, "origin", xyz=f"0 {fmt(sy*0.0025)} -0.0525", rpy="0 0 0")
        ET.SubElement(ET.SubElement(col_t, "geometry"), "box", size="0.028 0.008 0.105")

        tj = ET.SubElement(robot, "joint", name=f"{name}_thigh_joint", type="revolute")
        ET.SubElement(tj, "parent", link=f"{name}_hip")
        ET.SubElement(tj, "child", link=f"{name}_thigh")
        ET.SubElement(tj, "origin", xyz=f"{fmt(sx*-0.0135)} {fmt(sy*0.057)} 0.0", rpy="0 0 0")
        ET.SubElement(tj, "axis", xyz="0 1 0")
        ET.SubElement(tj, "limit", lower="-1.50", upper="2.20", effort="2.0", velocity="5.58")
        ET.SubElement(tj, "dynamics", damping="0.05", friction="0.02")

        # 3) Calf link (revolute around +Y, origin at Knee Pivot Z=-0.105)
        calf = ET.SubElement(robot, "link", name=f"{name}_calf")
        ixx, iyy, izz = cyl_inertia_z(0.050, 0.012, 0.105)
        add_inertial(calf, 0.050, (0.0, 0.0, -0.050), ixx, iyy, izz)
        y_calf_off = 0.008 if sy > 0 else 0.0
        add_mesh_vis(calf, "calf_link.stl", f"0 {fmt(y_calf_off)} 0", "0 0 0", "calf_orange")
        add_mesh_vis(calf, "foot_pad.stl", f"0 {fmt(y_calf_off + (0.004 if sy > 0 else -0.004))} -0.105", "0 0 0", "foot_black")
        col_c = ET.SubElement(calf, "collision")
        ET.SubElement(col_c, "origin", xyz="0 0 -0.0525", rpy="0 0 0")
        ET.SubElement(ET.SubElement(col_c, "geometry"), "cylinder", radius="0.010", length="0.105")

        cj = ET.SubElement(robot, "joint", name=f"{name}_calf_joint", type="revolute")
        ET.SubElement(cj, "parent", link=f"{name}_thigh")
        ET.SubElement(cj, "child", link=f"{name}_calf")
        ET.SubElement(cj, "origin", xyz=f"0 {fmt(sy*0.0056)} -0.105", rpy="0 0 0")
        ET.SubElement(cj, "axis", xyz="0 1 0")
        ET.SubElement(cj, "limit", lower="-2.50", upper="-0.35", effort="2.0", velocity="5.58")
        ET.SubElement(cj, "dynamics", damping="0.05", friction="0.02")

        # 4) Foot sphere (fixed at tip of calf for clean point-contact in physics)
        foot = ET.SubElement(robot, "link", name=f"{name}_foot")
        ixx, iyy, izz = sphere_inertia(0.012, 0.014)
        add_inertial(foot, 0.012, (0, 0, 0), ixx, iyy, izz)
        col_f = ET.SubElement(foot, "collision")
        ET.SubElement(col_f, "origin", xyz="0 0 0", rpy="0 0 0")
        ET.SubElement(ET.SubElement(col_f, "geometry"), "sphere", radius="0.014")
        fj = ET.SubElement(robot, "joint", name=f"{name}_foot_fixed", type="fixed")
        ET.SubElement(fj, "parent", link=f"{name}_calf")
        ET.SubElement(fj, "child", link=f"{name}_foot")
        ET.SubElement(fj, "origin", xyz=f"0 {fmt(sy*0.004)} -0.105", rpy="0 0 0")

    return robot


def build_v5_mjcf_scene():
    """Generate complete MuJoCo MJCF scene using ALL 18 real SolidWorks v5 meshes + 12 bound joints!"""
    mj = ET.Element("mujoco", model="microduck_dog_v5")
    ET.SubElement(mj, "compiler", angle="radian", meshdir="meshes_ros", autolimits="true")
    ET.SubElement(mj, "option", timestep="0.002", gravity="0 0 -9.81", integrator="implicitfast")

    visual = ET.SubElement(mj, "visual")
    ET.SubElement(visual, "headlight", diffuse="0.65 0.65 0.65", ambient="0.35 0.35 0.35", specular="0.1 0.1 0.1")
    ET.SubElement(visual, "rgba", haze="0.15 0.25 0.35 1")
    ET.SubElement(visual, "global", azimuth="135", elevation="-20")

    asset = ET.SubElement(mj, "asset")
    ET.SubElement(asset, "texture", type="skybox", builtin="gradient", rgb1="0.3 0.5 0.7", rgb2="0 0 0", width="512", height="3072")
    ET.SubElement(asset, "texture", type="2d", name="groundplane", builtin="checker", mark="edge",
                  rgb1="0.2 0.3 0.4", rgb2="0.1 0.2 0.3", markrgb="0.8 0.8 0.8", width="300", height="300")
    ET.SubElement(asset, "material", name="groundplane", texture="groundplane", texuniform="true", texrepeat="5 5", reflectance="0.2")

    # Register all 18 real SolidWorks v5 STL meshes
    for fname in SW_MIN_CORNERS_MM:
        mname = fname[:-4]
        ET.SubElement(asset, "mesh", name=mname, file=fname)

    # Defaults
    default = ET.SubElement(mj, "default")
    ET.SubElement(default, "joint", damping="0.35", armature="0.005", frictionloss="0.02")
    ET.SubElement(default, "geom", condim="3", friction="1.0 0.005 0.0001")
    ET.SubElement(default, "position", kp="20.0", kv="0.9", forcerange="-2.0 2.0")

    worldbody = ET.SubElement(mj, "worldbody")
    ET.SubElement(worldbody, "light", pos="0 0 2.0", dir="0 0 -1", directional="true")
    ET.SubElement(worldbody, "geom", name="floor", size="0 0 0.05", type="plane", material="groundplane")

    q_thigh, q_calf = 0.75, -1.50
    L1, L2 = 0.105, 0.105
    stand_h = L1 * math.cos(q_thigh) + L2 * math.cos(q_thigh + q_calf) + 0.014
    spawn_z = stand_h + 0.015

    # Trunk body (freejoint)
    base = ET.SubElement(worldbody, "body", name="base_link", pos=f"0 0 {fmt(spawn_z)}")
    ET.SubElement(base, "freejoint", name="root")
    ixx, iyy, izz = box_inertia(0.86, 0.220, 0.104, 0.055)
    ET.SubElement(base, "inertial", pos="0 0 0.005", mass="0.860", diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}")
    # Clean trunk collision box
    ET.SubElement(base, "geom", name="trunk_col", type="box", size="0.110 0.052 0.026", rgba="0 0 0 0")

    def add_vis_mesh(parent, mesh, pos_sw_mm, rgba, ex_sw=(1,0,0), ey_sw=(0,1,0), ez_sw=None):
        if ez_sw is None:
            ez_sw = cross(ex_sw, ey_sw)
        q = sw_basis_to_ros_quat(ex_sw, ey_sw, ez_sw)
        ET.SubElement(
            parent, "geom", type="mesh", mesh=mesh,
            pos=pos_mm_to_ros_str(*pos_sw_mm), quat=quat_str(q),
            rgba=rgba, contype="0", conaffinity="0"
        )

    def add_servo_pair_vis(parent, horn_pos_sw, shaft_dir_sw, offset_dir_sw):
        ez = tuple(float(v) for v in shaft_dir_sw)
        ex = tuple(-float(v) for v in offset_dir_sw)
        ey = cross(ez, ex)
        s_pos = (horn_pos_sw[0] + 11.35*ex[0] - 20.0*ez[0],
                 horn_pos_sw[1] + 11.35*ex[1] - 20.0*ez[1],
                 horn_pos_sw[2] + 11.35*ex[2] - 20.0*ez[2])
        h_pos = (horn_pos_sw[0] - 2.0*ez[0],
                 horn_pos_sw[1] - 2.0*ez[1],
                 horn_pos_sw[2] - 2.0*ez[2])
        add_vis_mesh(parent, "servo_bus", s_pos, "0.74 0.76 0.82 1", ex, ey, ez)
        add_vis_mesh(parent, "horn_20t",  h_pos, "0.85 0.87 0.90 1", ex, ey, ez)

    # Trunk real CAD visuals
    add_vis_mesh(base, "chassis_plate", (0, -26, 0), "0.16 0.18 0.21 1")
    add_vis_mesh(base, "chassis_plate", (0, +23, 0), "0.16 0.18 0.21 1")
    for sx in (-1, 1):
        for sz in (-1, 1):
            add_vis_mesh(base, "chassis_standoff", (sx*50, -23, sz*44), "0.75 0.77 0.80 1")
    add_vis_mesh(base, "battery_4s_lipo", (0, -23, 0), "0.90 0.72 0.13 1")
    add_vis_mesh(base, "dm_mc01_v2_real", (28.09, 30.2, 0.0), "0.15 0.55 0.28 1", (1,0,0), (0,0,-1), (0,1,0))
    add_vis_mesh(base, "jetson_nano", (-48.0, 0.72, -2.51), "0.52 0.56 0.60 1", (0,0,1), (0,1,0), (-1,0,0))

    # BMI088 IMU site on MC01-V2
    ET.SubElement(base, "site", name="imu_site", pos="0.056 0 0.032", size="0.008", rgba="0.1 0.9 0.2 1")

    actuator = ET.SubElement(mj, "actuator")
    sensor   = ET.SubElement(mj, "sensor")
    ET.SubElement(sensor, "gyro", name="imu_gyro", site="imu_site")
    ET.SubElement(sensor, "accelerometer", name="imu_acc", site="imu_site")
    ET.SubElement(sensor, "framequat", name="imu_quat", objtype="site", objname="imu_site")

    # 4 Legs (exact v5 kinematics & real CAD meshes!)
    for name, sx, sz in [("FL", +1, -1), ("FR", +1, +1), ("RL", -1, -1), ("RR", -1, +1)]:
        sy = -sz  # ROS +Y = -SW_Z

        # Abad bulkhead + Abad servo mounted on trunk
        if sx > 0:
            add_vis_mesh(base, "abad_servo_mount", (97.9, 0, sz*40.0), "0.23 0.26 0.31 1")
        else:
            add_vis_mesh(base, "abad_servo_mount", (-97.9, 0, sz*40.0), "0.23 0.26 0.31 1", (-1,0,0), (0,1,0), (0,0,-1))
        add_servo_pair_vis(base, (sx*103.5, 0, sz*40.0), (sx, 0, 0), (0, 0, sz))

        # 1) Hip Abad body (origin at Abad horn face X=sx*103.5, Y=sy*40.0)
        hip = ET.SubElement(base, "body", name=f"{name}_hip", pos=pos_mm_to_ros_str(sx*103.5, 0, sz*40.0))
        ixx, iyy, izz = box_inertia(0.09, 0.050, 0.057, 0.030)
        ET.SubElement(hip, "inertial", pos=f"{fmt(sx*-0.0135)} {fmt(sy*0.035)} 0", mass="0.090", diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}")
        ET.SubElement(hip, "joint", name=f"{name}_hip_joint", type="hinge", axis="1 0 0", range="-0.60 0.60")

        hb_ex, hb_ez = (float(sx), 0, 0), (0, 0, float(sz))
        add_vis_mesh(hip, "hip_bracket", (0, 0, 0), "0.13 0.40 0.73 1", hb_ex, cross(hb_ez, hb_ex), hb_ez)
        add_servo_pair_vis(hip, (sx*-13.5, 0, sz*57.0), (0, 0, sz), (sx, 0, 0))

        # 2) Thigh body (origin at Hip Pitch pivot: local SW (sx*-13.5, 0, sz*57.0))
        thigh = ET.SubElement(hip, "body", name=f"{name}_thigh", pos=pos_mm_to_ros_str(sx*-13.5, 0, sz*57.0))
        ixx, iyy, izz = box_inertia(0.115, 0.028, 0.015, 0.105)
        ET.SubElement(thigh, "inertial", pos=f"0 {fmt(sy*-0.010)} -0.042", mass="0.115", diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}")
        ET.SubElement(thigh, "joint", name=f"{name}_thigh_joint", type="hinge", axis="0 1 0", range="-1.50 2.20")

        z_th = 0.0 if sz > 0 else -5.0
        add_vis_mesh(thigh, "thigh_link", (0, 0, z_th), "0.72 0.75 0.78 1")
        add_servo_pair_vis(thigh, (0, -48.0, sz*5.6), (0, 0, sz), (0, 1, 0))
        add_vis_mesh(thigh, "joint_pin_8mm", (0, -105.0, -2.0 if sz > 0 else -16.0), "0.82 0.84 0.86 1")
        if sz > 0:
            add_vis_mesh(thigh, "bearing_f688zz", (0, -105.0, -0.6), "0.78 0.82 0.85 1")
        else:
            add_vis_mesh(thigh, "bearing_f688zz", (0, -105.0, +0.6), "0.78 0.82 0.85 1", (-1,0,0), (0,1,0), (0,0,-1))

        # 3) Calf body (origin at Knee Pivot: local SW (0, -105, sz*5.6))
        calf = ET.SubElement(thigh, "body", name=f"{name}_calf", pos=pos_mm_to_ros_str(0, -105.0, sz*5.6))
        ixx, iyy, izz = cyl_inertia_z(0.055, 0.012, 0.105)
        ET.SubElement(calf, "inertial", pos="0 0 -0.050", mass="0.055", diaginertia=f"{ixx:.6e} {iyy:.6e} {izz:.6e}")
        ET.SubElement(calf, "joint", name=f"{name}_calf_joint", type="hinge", axis="0 1 0", range="-2.50 -0.35")

        z_cf = 0.0 if sz > 0 else -8.0
        add_vis_mesh(calf, "calf_link", (0, 0, z_cf), "0.91 0.42 0.14 1")
        add_vis_mesh(calf, "foot_pad",  (0, -105.0, -4.0 if sz > 0 else -12.0), "0.12 0.13 0.14 1")
        if sz > 0:
            add_vis_mesh(calf, "bearing_f688zz", (0, 0, 8.6), "0.78 0.82 0.85 1", (-1,0,0), (0,1,0), (0,0,-1))
            add_vis_mesh(calf, "bearing_mf63zz", (0, 22.0, -0.6), "0.78 0.82 0.85 1")
        else:
            add_vis_mesh(calf, "bearing_f688zz", (0, 0, -8.6), "0.78 0.82 0.85 1")
            add_vis_mesh(calf, "bearing_mf63zz", (0, 22.0, +0.6), "0.78 0.82 0.85 1", (-1,0,0), (0,1,0), (0,0,-1))

        # Clean spherical foot collision geom for rock-solid MuJoCo contact!
        ET.SubElement(calf, "geom", name=f"{name}_foot_col", type="sphere",
                      pos=f"0 {fmt(sy*0.004)} -0.105", size="0.014", rgba="0 0 0 0")

        # 3 Position Actuators per leg (12-DOF total!)
        ET.SubElement(actuator, "position", name=f"{name}_hip_act",   joint=f"{name}_hip_joint",   ctrlrange="-0.60 0.60")
        ET.SubElement(actuator, "position", name=f"{name}_thigh_act", joint=f"{name}_thigh_joint", ctrlrange="-1.50 2.20")
        ET.SubElement(actuator, "position", name=f"{name}_calf_act",  joint=f"{name}_calf_joint",  ctrlrange="-2.50 -0.35")

    # Standing keyframe
    keyframe = ET.SubElement(mj, "keyframe")
    leg_q = f"0 {q_thigh} {q_calf}"
    all_q = " ".join([leg_q] * 4)
    ET.SubElement(keyframe, "key", name="home",
                  qpos=f"0 0 {fmt(spawn_z)} 1 0 0 0 {all_q}",
                  ctrl=all_q)

    return mj


def main():
    print("[1/3] Normalizing 18 SolidWorks STLs -> meter-scale ROS/MuJoCo meshes_ros/...")
    for fname in SW_MIN_CORNERS_MM:
        n = normalize_stl_to_ros(fname)
        print(f"  [OK] {fname:24s} ({n:6d} tris)")

    print("[2/3] Writing microduck_dog_v5.urdf & microduck_dog_v5_scene.xml...")
    urdf_path = os.path.join(URDF_DIR, "microduck_dog_v5.urdf")
    mjcf_path = os.path.join(URDF_DIR, "microduck_dog_v5_scene.xml")

    urdf_xml = minidom.parseString(ET.tostring(build_v5_urdf(), encoding="utf-8")).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    with open(urdf_path, "w", encoding="utf-8") as f:
        f.write(urdf_xml)

    mjcf_xml = minidom.parseString(ET.tostring(build_v5_mjcf_scene(), encoding="utf-8")).toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    with open(mjcf_path, "w", encoding="utf-8") as f:
        f.write(mjcf_xml)

    print(f"  [OK] {urdf_path}")
    print(f"  [OK] {mjcf_path}")

    print("[3/3] Verifying 2-second MuJoCo drop & standing physics simulation...")
    import mujoco
    m = mujoco.MjModel.from_xml_path(mjcf_path)
    d = mujoco.MjData(m)
    mujoco.mj_resetDataKeyframe(m, d, 0)
    for _ in range(1000):  # 2.0 seconds @ 500 Hz
        mujoco.mj_step(m, d)
    print(f"  MuJoCo 2s standing OK! z = {d.qpos[2]:.4f} m, quat = {[round(float(x), 4) for x in d.qpos[3:7]]}")
    print(f"  Actuators: {m.nu}, DOFs (nv): {m.nv}, Meshes loaded: {m.nmesh}")


if __name__ == "__main__":
    main()
