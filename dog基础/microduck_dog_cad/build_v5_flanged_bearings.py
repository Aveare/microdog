#!/usr/bin/env python3
r"""
Build microduck_dog_v5.SLDASM with:
  1. Real Flanged Ball Bearings nested flush INSIDE plate bores:
       - F688ZZ (ID Ø8, OD Ø16, W 5.0, Flange Ø18 x 1.1 mm) nested inside Ø16.0 mm bores
         in thigh_link (5 mm thick) and calf_link (8 mm thick, 22 mm wide).
       - MF63ZZ (ID Ø3, OD Ø6, W 2.5, Flange Ø7.2 x 0.6 mm) nested inside Ø6.0 mm bores
         at both ends of knee_pushrod (10 mm wide, 4 mm thick).
  2. Real Jetson Nano 4GB + real DAMIAO DM-MC01-V2.0 + 12x UBT-12HB + 12x 20T horns.
  3. 48 real SolidWorks Concentric Revolute Mates (lock_rotation=False) verified in MateGroup.
"""

import math
import os
import shutil
import sys
import pythoncom
import win32com.client

SKILL_SCRIPTS = r"C:\Users\Avear\.agents\skills\solidworks-automation\scripts"
sys.path.insert(0, SKILL_SCRIPTS)

from sw_connect import connect_solidworks, mm, open_document, safe_get_com_member
from sw_session import SolidWorksSession
from sw_part import sketch, sketch_rectangle, sketch_circle, extrude_boss, extrude_cut
from sw_appearance import set_document_appearance
from sw_assembly import (
    add_component,
    resolve_component,
    get_component_model,
    get_assembly_entity,
    select_entities_for_mate,
    add_mate5_checked,
    collect_mate_feature_summary,
)

BASE_DIR   = r"D:\DOG\dog基础\microduck_dog_cad"
PARTS_V4   = os.path.join(BASE_DIR, "parts_v4")
PARTS_V5   = os.path.join(BASE_DIR, "parts_v5")
REVIEW_DIR = os.path.join(BASE_DIR, "review")
os.makedirs(PARTS_V5, exist_ok=True)
os.makedirs(REVIEW_DIR, exist_ok=True)

SERVO_PART  = r"D:\DOG\dog基础\舵机模型\servo_bus.SLDPRT"
HORN_PART   = r"D:\DOG\dog基础\舵机模型\20T舵盘.SLDPRT"
JETSON_PART = r"D:\DOG\dog基础\算力nano\Jetson-nano-case-master\jetson-nano_corrected.SLDPRT"
ASM_PATH    = os.path.join(BASE_DIR, "microduck_dog_v5.SLDASM")


def p5(name):
    return os.path.join(PARTS_V5, name)


def save_part(session, model, path, rgb_hex):
    model.ForceRebuild3(False)
    try:
        set_document_appearance(model, rgb_hex)
    except Exception:
        pass
    model.ClearSelection2(True)
    if not session.save(model, path):
        raise RuntimeError(f"Failed to save {path}")
    print(f"  [OK] {os.path.basename(path)} ({os.path.getsize(path)} bytes)")
    session.close(model)


def build_flanged_bearing(session, path, id_mm, od_mm, width_mm, flange_od_mm, flange_t_mm, color="#C8D0D8"):
    """
    Flanged miniature ball bearing on Front Plane:
      - Flange sits at Z = [0, flange_t_mm] (faces outward against plate face)
      - Cylindrical body extends along +Z: Z = [0, width_mm] (nests INSIDE the plate bore!)
      - Through-bore ID = id_mm
    """
    m = session.new_part()
    # Outer body (OD x width)
    with sketch(m, "Front Plane") as sk1:
        sketch_circle(m, 0, 0, mm(od_mm * 0.5))
    extrude_boss(m, sk1, mm(width_mm), direction=False)

    # Flange ring (Flange_OD x flange_t at Z=0..flange_t)
    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, 0, mm(flange_od_mm * 0.5))
    extrude_boss(m, sk2, mm(flange_t_mm), direction=False)

    # Inner bore through-cut
    with sketch(m, "Front Plane") as sk3:
        sketch_circle(m, 0, 0, mm(id_mm * 0.5))
    extrude_cut(m, sk3, 0, both_directions=True)

    # Metallic shield recess on flange face (Z=0)
    r_in = id_mm * 0.5 + (od_mm - id_mm) * 0.16
    r_out = od_mm * 0.5 - (od_mm - id_mm) * 0.16
    if r_out > r_in + 0.25:
        with sketch(m, "Front Plane") as sk4:
            sketch_circle(m, 0, 0, mm(r_out))
            sketch_circle(m, 0, 0, mm(r_in))
        extrude_cut(m, sk4, mm(0.35), direction=False)

    save_part(session, m, path, color)


def build_updated_v5_parts(session):
    """Build F688ZZ, MF63ZZ, and the 3 parts with press-fit bearing bores (thigh, calf, pushrod)."""
    print("[1/4] Building flanged bearings (F688ZZ, MF63ZZ) and updated bore-seat parts...")
    build_flanged_bearing(session, p5("bearing_f688zz.SLDPRT"), id_mm=8.0, od_mm=16.0, width_mm=5.0, flange_od_mm=18.0, flange_t_mm=1.1)
    build_flanged_bearing(session, p5("bearing_mf63zz.SLDPRT"), id_mm=3.0, od_mm=6.0,  width_mm=2.5, flange_od_mm=7.2,  flange_t_mm=0.6)

    # 1) thigh_link: knee pivot bore = Ø16.0 mm (press-fit seat for F688ZZ!)
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(-52.5), mm(28), mm(133))
    extrude_boss(m, sk, mm(5.0), direction=False)
    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, 0, mm(3.5))
        r_bc = mm(7.25)
        for deg_a in (45, 135, 225, 315):
            rad = math.radians(deg_a)
            sketch_circle(m, r_bc * math.cos(rad), r_bc * math.sin(rad), mm(1.3))
        sketch_circle(m, 0, mm(-48), mm(11.0))  # Knee servo 20T horn bore
        for dx in (-9.0, 9.0):
            for dy in (-20.0, 20.0):
                sketch_circle(m, mm(dx), mm(-59.35 + dy), mm(1.15))
        sketch_circle(m, 0, mm(-105), mm(8.0))  # Ø16.0 mm press-fit F688ZZ bore!
        sketch_rectangle(m, 0, mm(-24), mm(12), mm(14))
    extrude_cut(m, sk2, 0, both_directions=True)
    save_part(session, m, p5("thigh_link.SLDPRT"), "#B8C0C8")

    # 2) calf_link: 22 mm wide (3 mm wall around Ø16.0 mm F688ZZ press-fit bore!)
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(-41), mm(22), mm(142))
    extrude_boss(m, sk, mm(8.0), direction=False)
    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, mm(22), mm(1.6))    # Ø3.2 mm clevis pin hole
        sketch_circle(m, 0, 0, mm(8.0))         # Ø16.0 mm press-fit F688ZZ bore!
        sketch_circle(m, 0, mm(-105), mm(3.0))  # Foot mount
        sketch_rectangle(m, 0, mm(-35), mm(10), mm(36))
        sketch_rectangle(m, 0, mm(-76), mm(10), mm(28))
    extrude_cut(m, sk2, 0, both_directions=True)
    save_part(session, m, p5("calf_link.SLDPRT"), "#E86A24")

    # 3) knee_pushrod: 10 mm wide, Ø6.0 mm press-fit MF63ZZ bores at both ends!
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(-28.5), mm(10), mm(69))
    extrude_boss(m, sk, mm(4.0), direction=False)
    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, 0, mm(3.0))         # Ø6.0 mm press-fit MF63ZZ bore!
        sketch_circle(m, 0, mm(-57.0), mm(3.0)) # Ø6.0 mm press-fit MF63ZZ bore!
    extrude_cut(m, sk2, 0, both_directions=True)
    save_part(session, m, p5("knee_pushrod.SLDPRT"), "#404852")

    # Copy all unchanged v4 parts into parts_v5
    unchanged = [
        "chassis_plate.SLDPRT", "chassis_standoff.SLDPRT", "abad_servo_mount.SLDPRT",
        "hip_bracket.SLDPRT", "knee_crank_arm.SLDPRT", "joint_pin_8mm.SLDPRT",
        "linkage_pin_3mm.SLDPRT", "foot_pad.SLDPRT", "battery_4s_lipo.SLDPRT",
        "dm_mc01_v2_real.SLDPRT",
    ]
    for fn in unchanged:
        shutil.copy2(os.path.join(PARTS_V4, fn), p5(fn))


def cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def place_component(sw, asm, part_path, tx_mm, ty_mm, tz_mm, ex=(1, 0, 0), ey=(0, 1, 0), ez=None):
    if ez is None:
        ez = cross(ex, ey)
    comp = add_component(asm, part_path, mm(tx_mm), mm(ty_mm), mm(tz_mm), sw=sw)
    if comp is None:
        raise RuntimeError(f"Failed to add component: {part_path}")
    try:
        comp.Select2(False, 0)
        asm.UnfixComponent()
        asm.ClearSelection2(True)
    except Exception:
        pass
    xf = comp.Transform2
    arr = (
        float(ex[0]), float(ex[1]), float(ex[2]),
        float(ey[0]), float(ey[1]), float(ey[2]),
        float(ez[0]), float(ez[1]), float(ez[2]),
        mm(tx_mm), mm(ty_mm), mm(tz_mm),
        1.0, 0.0, 0.0, 0.0,
    )
    xf.ArrayData = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr)
    try:
        comp.SetTransformAndSolve2(xf)
    except Exception:
        comp.Transform2 = xf
    return comp


def place_servo_subasm(sw, asm, horn_face_pos, shaft_dir, shaft_offset_dir):
    ez = tuple(float(v) for v in shaft_dir)
    ex = tuple(-float(v) for v in shaft_offset_dir)
    ey = cross(ez, ex)
    sx = horn_face_pos[0] + 11.35 * ex[0] - 20.00 * ez[0]
    sy = horn_face_pos[1] + 11.35 * ex[1] - 20.00 * ez[1]
    sz = horn_face_pos[2] + 11.35 * ex[2] - 20.00 * ez[2]
    c_servo = place_component(sw, asm, SERVO_PART, sx, sy, sz, ex=ex, ey=ey, ez=ez)
    hx = horn_face_pos[0] - 2.00 * ez[0]
    hy = horn_face_pos[1] - 2.00 * ez[1]
    hz = horn_face_pos[2] - 2.00 * ez[2]
    c_horn = place_component(sw, asm, HORN_PART, hx, hy, hz, ex=ex, ey=ey, ez=ez)
    return c_servo, c_horn


def rot_z_basis(angle_rad):
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    return (c, s, 0.0), (-s, c, 0.0), (0.0, 0.0, 1.0)


def _point_to_line_dist_mm(pt, origin, axis):
    dx, dy, dz = pt[0] - origin[0], pt[1] - origin[1], pt[2] - origin[2]
    dot = dx * axis[0] + dy * axis[1] + dz * axis[2]
    px, py, pz = dx - dot * axis[0], dy - dot * axis[1], dz - dot * axis[2]
    return math.sqrt(px * px + py * py + pz * pz) * 1000.0


def find_cylinder_face_near(comp, target_mm, min_r_mm, max_r_mm, max_axis_dist_mm=5.0):
    resolve_component(comp)
    target_m = (mm(target_mm[0]), mm(target_mm[1]), mm(target_mm[2]))
    xf = comp.Transform2
    ad = xf.ArrayData if xf is not None else (1,0,0, 0,1,0, 0,0,1, 0,0,0, 1, 0,0,0)

    def xform_pt(p):
        return (
            ad[0]*p[0] + ad[3]*p[1] + ad[6]*p[2] + ad[9],
            ad[1]*p[0] + ad[4]*p[1] + ad[7]*p[2] + ad[10],
            ad[2]*p[0] + ad[5]*p[1] + ad[8]*p[2] + ad[11],
        )

    def xform_dir(d):
        vx = ad[0]*d[0] + ad[3]*d[1] + ad[6]*d[2]
        vy = ad[1]*d[0] + ad[4]*d[1] + ad[7]*d[2]
        vz = ad[2]*d[0] + ad[5]*d[1] + ad[8]*d[2]
        n = math.sqrt(vx*vx + vy*vy + vz*vz) or 1.0
        return (vx/n, vy/n, vz/n)

    part_doc = get_component_model(comp, resolve=True)
    if part_doc is None:
        return None
    bodies = safe_get_com_member(part_doc, "GetBodies2", 0, False) or []
    best_face, best_dist = None, 1e9
    for b in bodies:
        for f in (safe_get_com_member(b, "GetFaces") or []):
            try:
                surf = safe_get_com_member(f, "GetSurface")
                if surf is None or not safe_get_com_member(surf, "IsCylinder"):
                    continue
                params = safe_get_com_member(surf, "CylinderParams")
                r_mm = float(params[6]) * 1000.0
                if r_mm < min_r_mm or r_mm > max_r_mm:
                    continue
                dist = _point_to_line_dist_mm(target_m, xform_pt(params[:3]), xform_dir(params[3:6]))
                if dist < best_dist and dist <= max_axis_dist_mm:
                    best_dist, best_face = dist, f
            except Exception:
                continue
    if best_face is None:
        return None
    return get_assembly_entity(comp, best_face)


def add_concentric_near(asm, comp_a, comp_b, target_mm, r_a, r_b, label=""):
    fa = find_cylinder_face_near(comp_a, target_mm, r_a[0], r_a[1])
    fb = find_cylinder_face_near(comp_b, target_mm, r_b[0], r_b[1])
    if fa is None or fb is None:
        print(f"  [skip] {label} (fa={fa is not None}, fb={fb is not None})")
        return False
    try:
        select_entities_for_mate(asm, fa, fb, mark=1)
        mate = add_mate5_checked(asm, 1, align=2, lock_rotation=False)
        asm.ClearSelection2(True)
        if mate is not None:
            return True
    except Exception as e:
        asm.ClearSelection2(True)
        print(f"  [warn] {label}: {e}")
    return False


def main():
    sw, _ = connect_solidworks()
    sw.CloseAllDocuments(True)

    with SolidWorksSession(max_documents=35) as session:
        build_updated_v5_parts(session)

    print("[2/4] Assembling microduck_dog_v5.SLDASM with nested F688ZZ & MF63ZZ flanged bearings...")
    sw, _ = connect_solidworks()
    unique_parts = [
        p5("chassis_plate.SLDPRT"), p5("chassis_standoff.SLDPRT"),
        p5("abad_servo_mount.SLDPRT"), p5("hip_bracket.SLDPRT"),
        p5("thigh_link.SLDPRT"), p5("knee_crank_arm.SLDPRT"),
        p5("calf_link.SLDPRT"), p5("knee_pushrod.SLDPRT"),
        p5("joint_pin_8mm.SLDPRT"), p5("linkage_pin_3mm.SLDPRT"),
        p5("bearing_f688zz.SLDPRT"), p5("bearing_mf63zz.SLDPRT"),
        p5("foot_pad.SLDPRT"), p5("battery_4s_lipo.SLDPRT"),
        p5("dm_mc01_v2_real.SLDPRT"), JETSON_PART, SERVO_PART, HORN_PART,
    ]
    for up in unique_parts:
        open_document(sw, up, silent=True)

    with SolidWorksSession(max_documents=40) as session:
        sw = session.sw
        asm = session.new_assembly()
        session.save(asm, ASM_PATH)
        try:
            sw.ActivateDoc3(asm.GetTitle, True, 0, 0)
        except Exception:
            pass

        static_comps = []
        static_comps.append(place_component(sw, asm, p5("chassis_plate.SLDPRT"), 0, -26, 0))
        static_comps.append(place_component(sw, asm, p5("chassis_plate.SLDPRT"), 0, +23, 0))
        for sx in (-1, 1):
            for sz in (-1, 1):
                static_comps.append(place_component(sw, asm, p5("chassis_standoff.SLDPRT"), sx * 50, -23, sz * 44))
        static_comps.append(place_component(sw, asm, p5("battery_4s_lipo.SLDPRT"), 0, -23, 0))
        static_comps.append(place_component(sw, asm, p5("dm_mc01_v2_real.SLDPRT"), 28.09, 30.2, 0.0, ex=(1,0,0), ey=(0,0,-1), ez=(0,1,0)))
        static_comps.append(place_component(sw, asm, JETSON_PART, -48.0, 0.72, -2.51, ex=(0,0,1), ey=(0,1,0), ez=(-1,0,0)))

        L1, L2, d_ks, r_crank = 105.0, 105.0, 48.0, 22.0
        theta_thigh, theta_calf = -0.75, +0.75
        ex_t, ey_t, ez_t = rot_z_basis(theta_thigh)
        ex_c, ey_c, ez_c = rot_z_basis(theta_calf)

        ks_dx, ks_dy     = d_ks * math.sin(theta_thigh), -d_ks * math.cos(theta_thigh)
        knee_dx, knee_dy = L1 * math.sin(theta_thigh), -L1 * math.cos(theta_thigh)
        foot_dx, foot_dy = knee_dx + L2 * math.sin(theta_calf), knee_dy - L2 * math.cos(theta_calf)
        crank_dx, crank_dy = -r_crank * math.sin(theta_calf), +r_crank * math.cos(theta_calf)

        leg_refs = []
        for name, sx, sz in [("FL", +1, -1), ("FR", +1, +1), ("RL", -1, -1), ("RR", -1, +1)]:
            if sx > 0:
                static_comps.append(place_component(sw, asm, p5("abad_servo_mount.SLDPRT"), 97.9, 0.0, sz * 40.0))
            else:
                static_comps.append(place_component(sw, asm, p5("abad_servo_mount.SLDPRT"), -97.9, 0.0, sz * 40.0, ex=(-1,0,0), ey=(0,1,0), ez=(0,0,-1)))

            abad_servo, abad_horn = place_servo_subasm(sw, asm, (sx * 103.5, 0.0, sz * 40.0), (sx, 0, 0), (0, 0, sz))
            static_comps.append(abad_servo)

            hb_ex, hb_ez = (float(sx), 0.0, 0.0), (0.0, 0.0, float(sz))
            hbrk = place_component(sw, asm, p5("hip_bracket.SLDPRT"), sx * 103.5, 0.0, sz * 40.0, ex=hb_ex, ey=cross(hb_ez, hb_ex), ez=hb_ez)

            hip_x = sx * 90.0
            pitch_servo, pitch_horn = place_servo_subasm(sw, asm, (hip_x, 0.0, sz * 97.0), (0, 0, sz), (sx, 0, 0))

            # Thigh (5 mm thick: Z = 97..102 Right / -102..-97 Left)
            z_thigh = 97.0 if sz > 0 else -102.0
            thigh = place_component(sw, asm, p5("thigh_link.SLDPRT"), hip_x, 0.0, z_thigh, ex=ex_t, ey=ey_t, ez=ez_t)

            ks_x, ks_y = hip_x + ks_dx, ks_dy
            knee_servo, knee_horn = place_servo_subasm(sw, asm, (ks_x, ks_y, sz * 102.6), (0, 0, sz), (ey_t[0], ey_t[1], 0.0))

            z_crank = 102.6 if sz > 0 else -107.6
            crank = place_component(sw, asm, p5("knee_crank_arm.SLDPRT"), ks_x, ks_y, z_crank, ex=ex_c, ey=ey_c, ez=ez_c)

            # Calf (8 mm thick: Z = 102.6..110.6 Right / -110.6..-102.6 Left)
            knee_x, knee_y = hip_x + knee_dx, knee_dy
            z_calf = 102.6 if sz > 0 else -110.6
            calf = place_component(sw, asm, p5("calf_link.SLDPRT"), knee_x, knee_y, z_calf, ex=ex_c, ey=ey_c, ez=ez_c)

            z_kpin = 95.0 if sz > 0 else -113.0
            kpin = place_component(sw, asm, p5("joint_pin_8mm.SLDPRT"), knee_x, knee_y, z_kpin)

            # --- NESTED F688ZZ Flanged Bearings (body INSIDE the Ø16 mm bores, flange seated flush on face!) ---
            # 1) Inside thigh_link (Z = 97..102 Right / -102..-97 Left):
            #    Flange at inner face (Z = sz*97.0), body extends OUTWARD into thigh_link bore along +sz!
            if sz > 0:
                b_thigh = place_component(sw, asm, p5("bearing_f688zz.SLDPRT"), knee_x, knee_y, 96.4)
                # 2) Inside calf_link (Z = 102.6..110.6 Right): flange at outer face Z=110.6, body extends INWARD (-Z)!
                b_calf  = place_component(sw, asm, p5("bearing_f688zz.SLDPRT"), knee_x, knee_y, 111.2, ex=(-1,0,0), ey=(0,1,0), ez=(0,0,-1))
            else:
                b_thigh = place_component(sw, asm, p5("bearing_f688zz.SLDPRT"), knee_x, knee_y, -96.4, ex=(-1,0,0), ey=(0,1,0), ez=(0,0,-1))
                b_calf  = place_component(sw, asm, p5("bearing_f688zz.SLDPRT"), knee_x, knee_y, -111.2)

            # Pushrod (4 mm thick: Z = 111.0..115.0 Right / -115.0..-111.0 Left)
            rt_x, rt_y = ks_x + crank_dx, ks_y + crank_dy
            rb_x, rb_y = knee_x + crank_dx, knee_y + crank_dy
            z_rod = 111.0 if sz > 0 else -115.0
            rod = place_component(sw, asm, p5("knee_pushrod.SLDPRT"), rt_x, rt_y, z_rod, ex=ex_t, ey=ey_t, ez=ez_t)

            z_lpin = 102.0 if sz > 0 else -116.0
            lpin_top = place_component(sw, asm, p5("linkage_pin_3mm.SLDPRT"), rt_x, rt_y, z_lpin)
            lpin_bot = place_component(sw, asm, p5("linkage_pin_3mm.SLDPRT"), rb_x, rb_y, z_lpin)

            # --- NESTED MF63ZZ Flanged Bearings (body INSIDE the Ø6 mm pushrod bores, flange seated flush on outer face!) ---
            if sz > 0:
                b_rod_top = place_component(sw, asm, p5("bearing_mf63zz.SLDPRT"), rt_x, rt_y, 115.3, ex=(-1,0,0), ey=(0,1,0), ez=(0,0,-1))
                b_rod_bot = place_component(sw, asm, p5("bearing_mf63zz.SLDPRT"), rb_x, rb_y, 115.3, ex=(-1,0,0), ey=(0,1,0), ez=(0,0,-1))
            else:
                b_rod_top = place_component(sw, asm, p5("bearing_mf63zz.SLDPRT"), rt_x, rt_y, -115.3)
                b_rod_bot = place_component(sw, asm, p5("bearing_mf63zz.SLDPRT"), rb_x, rb_y, -115.3)

            z_foot = 98.6 if sz > 0 else -114.6
            place_component(sw, asm, p5("foot_pad.SLDPRT"), hip_x + foot_dx, foot_dy, z_foot)

            leg_refs.append((name, sx, sz, hip_x, ks_x, ks_y, knee_x, knee_y, rt_x, rt_y, rb_x, rb_y,
                             pitch_horn, knee_horn, thigh, crank, calf, rod, kpin, lpin_top, lpin_bot,
                             b_thigh, b_calf, b_rod_top, b_rod_bot))

        # Fix static trunk components
        for c in static_comps:
            try:
                c.Select2(False, 0)
                asm.FixComponent()
            except Exception:
                pass
        asm.ClearSelection2(True)

        print("[3/4] Adding 48 real SolidWorks Concentric Revolute Mates...")
        mates_ok = 0
        for (name, sx, sz, hip_x, ks_x, ks_y, knee_x, knee_y, rt_x, rt_y, rb_x, rb_y,
             pitch_horn, knee_horn, thigh, crank, calf, rod, kpin, lpin_top, lpin_bot,
             b_thigh, b_calf, b_rod_top, b_rod_bot) in leg_refs:
            pairs = [
                (pitch_horn, thigh, (hip_x, 0.0, sz*97.0), (1.0, 5.0), (2.5, 4.5), f"{name}_hip_pitch"),
                (knee_horn,  crank, (ks_x, ks_y, sz*102.6), (1.0, 5.0), (2.5, 4.5), f"{name}_knee_servo"),
                (thigh, b_thigh, (knee_x, knee_y, sz*99.0), (7.5, 8.5), (7.5, 8.5), f"{name}_thigh_f688"),
                (b_thigh, kpin,  (knee_x, knee_y, sz*99.0), (3.5, 4.5), (3.5, 4.5), f"{name}_f688_pin_in"),
                (calf, b_calf,   (knee_x, knee_y, sz*108.0), (7.5, 8.5), (7.5, 8.5), f"{name}_calf_f688"),
                (b_calf, kpin,   (knee_x, knee_y, sz*108.0), (3.5, 4.5), (3.5, 4.5), f"{name}_f688_pin_out"),
                (crank, lpin_top, (rt_x, rt_y, sz*105.0), (1.2, 2.0), (1.2, 2.0), f"{name}_crank_pin"),
                (rod, b_rod_top,  (rt_x, rt_y, sz*113.0), (2.6, 3.4), (2.6, 3.4), f"{name}_rod_mf63_top"),
                (b_rod_top, lpin_top, (rt_x, rt_y, sz*113.0), (1.2, 2.0), (1.2, 2.0), f"{name}_mf63_pin_top"),
                (calf, lpin_bot,  (rb_x, rb_y, sz*106.0), (1.2, 2.0), (1.2, 2.0), f"{name}_calf_pin"),
                (rod, b_rod_bot,  (rb_x, rb_y, sz*113.0), (2.6, 3.4), (2.6, 3.4), f"{name}_rod_mf63_bot"),
                (b_rod_bot, lpin_bot, (rb_x, rb_y, sz*113.0), (1.2, 2.0), (1.2, 2.0), f"{name}_mf63_pin_bot"),
            ]
            for ca, cb, tgt, ra, rb, lbl in pairs:
                if add_concentric_near(asm, ca, cb, tgt, ra, rb, lbl):
                    mates_ok += 1

        print(f"=== Created {mates_ok} real Concentric Revolute Mates ===")
        asm.ForceRebuild3(False)
        mate_summary = collect_mate_feature_summary(asm)
        print("MateGroup count:", len(mate_summary) - 1)

        if not session.save(asm, ASM_PATH):
            raise RuntimeError("Failed to save v5 assembly")
        print(f"  [OK] Saved {ASM_PATH} ({os.path.getsize(ASM_PATH)} bytes)")

        print("[4/4] Capturing verification renders...")
        from PIL import Image
        for vname, vcode in [("isometric", 7), ("front", 1)]:
            asm.ShowNamedView2(f"*{vname.capitalize()}", vcode)
            asm.ViewZoomtofit2()
            asm.ClearSelection2(True)
            bmp_p = os.path.join(REVIEW_DIR, f"microduck_dog_v5_{vname}.bmp")
            asm.SaveBMP(bmp_p, 1600, 1000)
            Image.open(bmp_p).save(bmp_p[:-4] + ".png")
            print("  Saved:", bmp_p[:-4] + ".png")

    # Reopen v5 cleanly in SolidWorks for user
    sw, _ = connect_solidworks()
    sw.CloseAllDocuments(True)
    asm = open_document(sw, ASM_PATH, silent=True)
    asm.ShowNamedView2("*Isometric", 7)
    asm.ViewZoomtofit2()
    asm.ClearSelection2(True)
    print("=== v5 Flanged Bearings Assembly Ready! ===")


if __name__ == "__main__":
    main()
