#!/usr/bin/env python3
r"""
Add 16 standard miniature ball bearings (8x 688ZZ + 8x MR63ZZ) and real SolidWorks
kinematic Concentric/Revolute Mates (lock_rotation=False) to microduck_dog_v4.SLDASM.
"""

import math
import os
import sys
import pythoncom
import win32com.client

SKILL_SCRIPTS = r"C:\Users\Avear\.agents\skills\solidworks-automation\scripts"
sys.path.insert(0, SKILL_SCRIPTS)

from sw_connect import connect_solidworks, mm, open_document, safe_get_com_member
from sw_session import SolidWorksSession
from sw_part import sketch, sketch_circle, extrude_boss, extrude_cut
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

BASE_DIR  = r"D:\DOG\dog基础\microduck_dog_cad"
PARTS_DIR = os.path.join(BASE_DIR, "parts_v4")
REVIEW_DIR = os.path.join(BASE_DIR, "review")
ASM_PATH  = os.path.join(BASE_DIR, "microduck_dog_v4.SLDASM")

B688_PATH = os.path.join(PARTS_DIR, "bearing_688zz.SLDPRT")
B63_PATH  = os.path.join(PARTS_DIR, "bearing_mr63zz.SLDPRT")


def build_bearing(session, path, id_mm, od_mm, width_mm, color="#C8D0D8"):
    """Create a realistic miniature ball bearing part (outer ring + shield recess + inner bore)."""
    m = session.new_part()
    with sketch(m, "Front Plane") as sk1:
        sketch_circle(m, 0, 0, mm(od_mm * 0.5))
    if extrude_boss(m, sk1, mm(width_mm), direction=False) is None:
        raise RuntimeError(f"Bearing boss failed: {path}")

    # Inner bore through-cut
    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, 0, mm(id_mm * 0.5))
    extrude_cut(m, sk2, 0, both_directions=True)

    # Shallow metallic shield recess on front face for realistic bearing look
    r_mid_in = id_mm * 0.5 + (od_mm - id_mm) * 0.16
    r_mid_out = od_mm * 0.5 - (od_mm - id_mm) * 0.16
    if r_mid_out > r_mid_in + 0.3:
        with sketch(m, "Front Plane") as sk3:
            sketch_circle(m, 0, 0, mm(r_mid_out))
            sketch_circle(m, 0, 0, mm(r_mid_in))
        extrude_cut(m, sk3, mm(0.4), direction=False)

    m.ForceRebuild3(False)
    try:
        set_document_appearance(m, color)
    except Exception:
        pass
    m.ClearSelection2(True)
    if not session.save(m, path):
        raise RuntimeError(f"Failed to save bearing: {path}")
    print(f"  [OK] {os.path.basename(path)} (ID={id_mm}, OD={od_mm}, W={width_mm} mm)")
    session.close(m)


def place_bearing(sw, asm, part_path, tx_mm, ty_mm, tz_mm):
    comp = add_component(asm, part_path, mm(tx_mm), mm(ty_mm), mm(tz_mm), sw=sw)
    if comp is None:
        raise RuntimeError(f"Failed to add bearing {part_path}")
    xf = comp.Transform2
    arr = (1.0, 0.0, 0.0,  0.0, 1.0, 0.0,  0.0, 0.0, 1.0,  mm(tx_mm), mm(ty_mm), mm(tz_mm),  1.0, 0.0, 0.0, 0.0)
    xf.ArrayData = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr)
    try:
        comp.SetTransformAndSolve2(xf)
    except Exception:
        comp.Transform2 = xf
    return comp


def _call_or_val(obj, attr):
    v = getattr(obj, attr, None)
    return v() if callable(v) else v


def _point_to_line_dist_mm(pt, origin, axis):
    dx, dy, dz = pt[0] - origin[0], pt[1] - origin[1], pt[2] - origin[2]
    dot = dx * axis[0] + dy * axis[1] + dz * axis[2]
    px, py, pz = dx - dot * axis[0], dy - dot * axis[1], dz - dot * axis[2]
    return math.sqrt(px * px + py * py + pz * pz) * 1000.0


def find_cylinder_face_near(comp, target_mm, min_r_mm, max_r_mm, max_axis_dist_mm=5.0):
    """
    Find the assembly-context cylindrical face on `comp` whose radius is in [min_r_mm, max_r_mm]
    and whose cylinder axis passes closest to `target_mm` (in assembly coordinates!).
    """
    resolve_component(comp)
    target_m = (mm(target_mm[0]), mm(target_mm[1]), mm(target_mm[2]))

    # Component transform to map local cylinder params -> assembly coordinates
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
    if not bodies:
        return None

    best_face = None
    best_dist = 1e9
    for b in bodies:
        faces = safe_get_com_member(b, "GetFaces") or []
        for f in faces:
            try:
                surf = safe_get_com_member(f, "GetSurface")
                if surf is None or not safe_get_com_member(surf, "IsCylinder"):
                    continue
                params = safe_get_com_member(surf, "CylinderParams")
                if not params or len(params) < 7:
                    continue
                r_mm = float(params[6]) * 1000.0
                if r_mm < min_r_mm or r_mm > max_r_mm:
                    continue
                orig_w = xform_pt((params[0], params[1], params[2]))
                axis_w = xform_dir((params[3], params[4], params[5]))
                dist = _point_to_line_dist_mm(target_m, orig_w, axis_w)
                if dist < best_dist and dist <= max_axis_dist_mm:
                    best_dist = dist
                    best_face = f
            except Exception:
                continue

    if best_face is None:
        return None
    try:
        asm_face = get_assembly_entity(comp, best_face)
        return asm_face if asm_face is not None else best_face
    except Exception:
        return best_face


def add_concentric_near(asm, comp_a, comp_b, target_mm, r_a, r_b, label=""):
    fa = find_cylinder_face_near(comp_a, target_mm, r_a[0], r_a[1])
    fb = find_cylinder_face_near(comp_b, target_mm, r_b[0], r_b[1])
    if fa is None or fb is None:
        print(f"  [skip] {label}: face not found (fa={fa is not None}, fb={fb is not None})")
        return False
    try:
        select_entities_for_mate(asm, fa, fb, mark=1)
        # mate_type=1 (swMateCONCENTRIC), align=2 (closest), lock_rotation=False -> real revolute DOF!
        mate = add_mate5_checked(asm, 1, align=2, lock_rotation=False)
        asm.ClearSelection2(True)
        if mate is not None:
            print(f"  [MATE OK] {label}")
            return True
    except Exception as e:
        asm.ClearSelection2(True)
        print(f"  [warn] {label}: {e}")
    return False


def main():
    if not (os.path.exists(B688_PATH) and os.path.exists(B63_PATH)):
        print("=== Step 1: Creating 688ZZ (8x16x5) and MR63ZZ (3x6x2.5) Bearings ===")
        with SolidWorksSession(max_documents=35) as session:
            build_bearing(session, B688_PATH, id_mm=8.0, od_mm=16.0, width_mm=5.0)
            build_bearing(session, B63_PATH,  id_mm=3.0, od_mm=6.0,  width_mm=2.5)
    else:
        print("=== Step 1: Reusing existing 688ZZ & MR63ZZ bearings ===")

    print("=== Step 2: Installing 16 Bearings & Adding Real Revolute Mates ===")
    sw, _ = connect_solidworks()
    open_document(sw, B688_PATH, silent=True)
    open_document(sw, B63_PATH, silent=True)
    asm = open_document(sw, ASM_PATH, silent=True)
    # CRITICAL: Make sure microduck_dog_v4.SLDASM is the ACTIVE window before Select2/AddMate5!
    try:
        sw.ActivateDoc3(asm.GetTitle, True, 0, 0)
    except Exception:
        try:
            sw.ActivateDoc(asm.GetTitle)
        except Exception:
            pass
    print("ActiveDoc now:", sw.ActiveDoc.GetTitle if sw.ActiveDoc else None)

    # Remove any old bearing instances if re-running
    for c in list(asm.GetComponents(True) or []):
        if "bearing_" in c.Name2:
            c.Select2(False, 0)
            asm.EditDelete()

    # Map existing components by name prefix in insertion order
    all_comps = list(asm.GetComponents(True) or [])
    by_type = {}
    for c in all_comps:
        base = c.Name2.rsplit("-", 1)[0]
        by_type.setdefault(base, []).append(c)

    # Sort each list by instance number (-1, -2, -3...)
    for k in by_type:
        by_type[k].sort(key=lambda c: int(c.Name2.rsplit("-", 1)[1]))

    # Fix all static trunk components so legs articulate cleanly relative to trunk!
    static_types = (
        "chassis_plate", "chassis_standoff", "abad_servo_mount",
        "jetson-nano_corrected", "dm_mc01_v2_real", "battery_4s_lipo"
    )
    fixed_cnt = 0
    for st in static_types:
        for c in by_type.get(st, []):
            try:
                c.Select2(False, 0)
                asm.FixComponent()
                fixed_cnt += 1
            except Exception:
                pass
    # Also fix the 4 Hip Abad servos (indices 0, 3, 6, 9 of servo_bus)
    servos = by_type.get("servo_bus", [])
    for idx in (0, 3, 6, 9):
        if idx < len(servos):
            try:
                servos[idx].Select2(False, 0)
                asm.FixComponent()
                fixed_cnt += 1
            except Exception:
                pass
    asm.ClearSelection2(True)
    print(f"Fixed {fixed_cnt} trunk/base components.")

    # Geometry constants matching build_assembly.py (v4)
    L1 = 105.0
    d_knee_servo = 48.0
    r_crank = 22.0
    theta_thigh = -0.75
    theta_calf  = +0.75

    ks_dx    = d_knee_servo * math.sin(theta_thigh)
    ks_dy    = -d_knee_servo * math.cos(theta_thigh)
    knee_dx  = L1 * math.sin(theta_thigh)
    knee_dy  = -L1 * math.cos(theta_thigh)
    crank_dx = -r_crank * math.sin(theta_calf)
    crank_dy = +r_crank * math.cos(theta_calf)

    legs = [
        ("FL", +1, -1, 0),
        ("FR", +1, +1, 1),
        ("RL", -1, -1, 2),
        ("RR", -1, +1, 3),
    ]

    horns       = by_type.get("20T舵盘", [])
    hip_brks    = by_type.get("hip_bracket", [])
    thighs      = by_type.get("thigh_link", [])
    cranks      = by_type.get("knee_crank_arm", [])
    calves      = by_type.get("calf_link", [])
    pushrods    = by_type.get("knee_pushrod", [])
    knee_pins   = by_type.get("joint_pin_8mm", [])
    link_pins   = by_type.get("linkage_pin_3mm", [])

    mates_ok = 0
    for name, sx, sz, i in legs:
        hip_x  = sx * 90.0
        ks_x   = hip_x + ks_dx
        ks_y   = ks_dy
        knee_x = hip_x + knee_dx
        knee_y = knee_dy
        rt_x, rt_y = ks_x + crank_dx, ks_y + crank_dy
        rb_x, rb_y = knee_x + crank_dx, knee_y + crank_dy

        # --- Install 2x 688ZZ Bearings at Knee Pivot (inner & outer faces of knee joint) ---
        z_b688_in  = 92.0 if sz > 0 else -97.0
        z_b688_out = 110.6 if sz > 0 else -115.6
        b688_1 = place_bearing(sw, asm, B688_PATH, knee_x, knee_y, z_b688_in)
        b688_2 = place_bearing(sw, asm, B688_PATH, knee_x, knee_y, z_b688_out)

        # --- Install 2x MR63ZZ Bearings at Pushrod Top & Bottom Clevis Joints ---
        z_b63 = 108.0 if sz > 0 else -110.5
        b63_top = place_bearing(sw, asm, B63_PATH, rt_x, rt_y, z_b63)
        b63_bot = place_bearing(sw, asm, B63_PATH, rb_x, rb_y, z_b63)

        # --- Add Real Kinematic Concentric Mates (lock_rotation=False) ---
        abad_horn  = horns[i * 3 + 0]
        pitch_horn = horns[i * 3 + 1]
        knee_horn  = horns[i * 3 + 2]
        hbrk  = hip_brks[i]
        thigh = thighs[i]
        crank = cranks[i]
        calf  = calves[i]
        rod   = pushrods[i]
        kpin  = knee_pins[i]
        lpin_top = link_pins[i * 2 + 0]
        lpin_bot = link_pins[i * 2 + 1]

        # 1. Hip Abad revolute (Abad 20T horn <-> hip_bracket)
        if add_concentric_near(asm, abad_horn, hbrk, (sx * 103.5, 0.0, sz * 40.0), (1.0, 6.0), (1.0, 6.0), f"{name}_abad_rev"):
            mates_ok += 1

        # 2. Hip Pitch revolute (Hip Pitch 20T horn <-> thigh_link)
        if add_concentric_near(asm, pitch_horn, thigh, (hip_x, 0.0, sz * 97.0), (1.0, 5.0), (2.5, 4.5), f"{name}_hip_pitch_rev"):
            mates_ok += 1

        # 3. Knee Servo revolute (Knee 20T horn <-> knee_crank_arm)
        if add_concentric_near(asm, knee_horn, crank, (ks_x, ks_y, sz * 102.6), (1.0, 5.0), (2.5, 4.5), f"{name}_knee_servo_rev"):
            mates_ok += 1

        # 4. Knee Pivot revolute (thigh_link <-> joint_pin_8mm <-> calf_link + 2x 688ZZ bearings)
        if add_concentric_near(asm, thigh, kpin, (knee_x, knee_y, sz * 100.0), (3.5, 4.5), (3.5, 4.5), f"{name}_knee_thigh_pin"):
            mates_ok += 1
        if add_concentric_near(asm, calf, kpin, (knee_x, knee_y, sz * 106.0), (3.5, 4.5), (3.5, 4.5), f"{name}_knee_calf_pin"):
            mates_ok += 1
        if add_concentric_near(asm, b688_1, kpin, (knee_x, knee_y, z_b688_in), (3.5, 4.5), (3.5, 4.5), f"{name}_b688_in"):
            mates_ok += 1
        if add_concentric_near(asm, b688_2, kpin, (knee_x, knee_y, z_b688_out), (3.5, 4.5), (3.5, 4.5), f"{name}_b688_out"):
            mates_ok += 1

        # 5. 4-Bar Pushrod Top & Bottom revolute joints (crank <-> pushrod <-> calf + 2x MR63ZZ)
        if add_concentric_near(asm, crank, lpin_top, (rt_x, rt_y, sz * 105.0), (1.2, 2.0), (1.2, 2.0), f"{name}_rod_top_crank"):
            mates_ok += 1
        if add_concentric_near(asm, rod, lpin_top, (rt_x, rt_y, sz * 112.0), (1.2, 2.0), (1.2, 2.0), f"{name}_rod_top_rod"):
            mates_ok += 1
        if add_concentric_near(asm, b63_top, lpin_top, (rt_x, rt_y, z_b63), (1.2, 2.0), (1.2, 2.0), f"{name}_b63_top"):
            mates_ok += 1

        if add_concentric_near(asm, calf, lpin_bot, (rb_x, rb_y, sz * 106.0), (1.2, 2.0), (1.2, 2.0), f"{name}_rod_bot_calf"):
            mates_ok += 1
        if add_concentric_near(asm, rod, lpin_bot, (rb_x, rb_y, sz * 112.0), (1.2, 2.0), (1.2, 2.0), f"{name}_rod_bot_rod"):
            mates_ok += 1
        if add_concentric_near(asm, b63_bot, lpin_bot, (rb_x, rb_y, z_b63), (1.2, 2.0), (1.2, 2.0), f"{name}_b63_bot"):
            mates_ok += 1

    print(f"=== Total Concentric Revolute Mates Created: {mates_ok} ===")

    asm.ForceRebuild3(False)
    mate_summary = collect_mate_feature_summary(asm)
    print("MateGroup Feature Summary:", mate_summary)

    asm.ShowNamedView2("*Isometric", 7)
    asm.ViewZoomtofit2()
    asm.ClearSelection2(True)

    errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    warns = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    asm.Save3(1, errs, warns)
    print("Saved microduck_dog_v4.SLDASM (err=", errs.value, ")")

    # Render isometric & front views to visually inspect bearings!
    from PIL import Image
    for vname, vcode in [("isometric", 7), ("front", 1)]:
        asm.ShowNamedView2(f"*{vname.capitalize()}", vcode)
        asm.ViewZoomtofit2()
        asm.ClearSelection2(True)
        bmp_p = os.path.join(REVIEW_DIR, f"microduck_dog_v4_bearings_{vname}.bmp")
        asm.SaveBMP(bmp_p, 1600, 1000)
        Image.open(bmp_p).save(bmp_p[:-4] + ".png")
        print("Saved preview:", bmp_p[:-4] + ".png")

    asm.ShowNamedView2("*Isometric", 7)
    asm.ViewZoomtofit2()
    asm.ClearSelection2(True)
    print("=== Bearings & Kinematic Mates Complete! ===")


if __name__ == "__main__":
    main()
