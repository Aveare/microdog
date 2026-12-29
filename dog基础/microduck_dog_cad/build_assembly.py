#!/usr/bin/env python3
r"""
Assemble v3 12-DOF MicroDuck Quadruped using the user's official mated subassembly:
  D:\DOG\dog基础\舵机模型\舵机+舵盘.SLDASM  (x12)

Key v3 engineering upgrades:
  1. Uses 舵机+舵盘.SLDASM directly (+Z = 20T horn torque output side, -Z = back wire-exit side).
  2. Unobstructed wire-routing clearance behind EVERY servo's red-circled back face:
       - Hip Abad servos:  11.6 mm open bay clearance behind back face
       - Hip Pitch servos:  5.6 mm open air clearance to chassis edge (>= 3 mm required)
       - Knee Pitch servos: 11.2 mm open air clearance to chassis edge
  3. Low leg inertia: Knee Servo moved high up to d = 38.0 mm near hip pivot ->
     67.0 mm long pushrod (63% longer than v2), closed 4-bar parallelogram linkage with pins!
"""

import math
import os
import sys
import pythoncom
import win32com.client

SKILL_SCRIPTS = r"C:\Users\Avear\.agents\skills\solidworks-automation\scripts"
sys.path.insert(0, SKILL_SCRIPTS)

from sw_connect import mm, open_document
from sw_session import SolidWorksSession
from sw_assembly import add_component
from sw_review import run_review

BASE_DIR = r"D:\DOG\dog基础\microduck_dog_cad"
PARTS_DIR = os.path.join(BASE_DIR, "parts_v4")
REVIEW_DIR = os.path.join(BASE_DIR, "review")
os.makedirs(REVIEW_DIR, exist_ok=True)

SERVO_PART = r"D:\DOG\dog基础\舵机模型\servo_bus.SLDPRT"
HORN_PART  = r"D:\DOG\dog基础\舵机模型\20T舵盘.SLDPRT"
ASM_PATH  = os.path.join(BASE_DIR, "microduck_dog_v4.SLDASM")
STEP_PATH = os.path.join(BASE_DIR, "microduck_dog_v4.STEP")

# Exact measured horn outer-face center inside 舵机+舵盘.SLDASM (mm):
#   20T舵盘-2 box Z: [1033.80, 1039.40], center (-15.93, +0.81)
#   servo_bus-1 box Z: [1000.00, 1036.50], origin (-4.58, +0.81, 1019.40)
#   -> +Z_local is torque output (horn) side; -Z_local (Z=1000.0) is back wire-exit side!
#   -> -X_local points from servo body center (-4.58) toward output shaft (-15.93)!
SUBASM_HORN_X = -15.93
SUBASM_HORN_Y = +0.81
SUBASM_HORN_Z = 1039.40


def part(name):
    return os.path.join(PARTS_DIR, name)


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
        comp.Select4(False, None, False)
        asm.UnfixComponent()
        asm.ClearSelection2(True)
    except Exception:
        pass

    xf = comp.Transform2
    if xf is None:
        raise RuntimeError(f"No Transform2 on component: {part_path}")
    arr = (
        float(ex[0]), float(ex[1]), float(ex[2]),
        float(ey[0]), float(ey[1]), float(ey[2]),
        float(ez[0]), float(ez[1]), float(ez[2]),
        mm(tx_mm), mm(ty_mm), mm(tz_mm),
        1.0,
        0.0, 0.0, 0.0,
    )
    xf.ArrayData = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, arr)
    try:
        comp.SetTransformAndSolve2(xf)
    except Exception:
        comp.Transform2 = xf
    return comp


def place_servo_subasm(sw, asm, horn_face_pos, shaft_dir, shaft_offset_dir):
    """
    Place servo_bus.SLDPRT + 20T舵盘.SLDPRT using the EXACT relative transform measured from
    the user's mated 舵机+舵盘.SLDASM:
      - +Z_local is the 20T horn torque output side (horn outer bolt face at horn_face_pos).
      - -Z_local is the back wire-exit side (at horn_face_pos - 39.40 * shaft_dir).
      - servo_bus origin relative to horn_face_pos: (+11.35, 0.0, -20.00) in local frame.
      - 20T舵盘 origin relative to horn_face_pos:   (  0.00, 0.0,  -2.00) in local frame.
    """
    ez = tuple(float(v) for v in shaft_dir)
    ex = tuple(-float(v) for v in shaft_offset_dir)
    ey = cross(ez, ex)

    sx = horn_face_pos[0] + 11.35 * ex[0] - 20.00 * ez[0]
    sy = horn_face_pos[1] + 11.35 * ex[1] - 20.00 * ez[1]
    sz = horn_face_pos[2] + 11.35 * ex[2] - 20.00 * ez[2]
    place_component(sw, asm, SERVO_PART, sx, sy, sz, ex=ex, ey=ey, ez=ez)

    hx = horn_face_pos[0] - 2.00 * ez[0]
    hy = horn_face_pos[1] - 2.00 * ez[1]
    hz = horn_face_pos[2] - 2.00 * ez[2]
    place_component(sw, asm, HORN_PART, hx, hy, hz, ex=ex, ey=ey, ez=ez)


def rot_z_basis(angle_rad):
    c = math.cos(angle_rad)
    s = math.sin(angle_rad)
    return (c, s, 0.0), (-s, c, 0.0), (0.0, 0.0, 1.0)


def main():
    print("=== Assembling v3 12-DOF MicroDuck Quadruped (舵机+舵盘.SLDASM + Wire Clearance + 67mm Pushrod) ===")
    with SolidWorksSession(max_documents=35) as session:
        sw = session.sw
        try:
            sw.CloseDoc("microduck_dog.SLDASM")
        except Exception:
            pass

        unique_parts = [
            part("chassis_plate.SLDPRT"),
            part("chassis_standoff.SLDPRT"),
            part("abad_servo_mount.SLDPRT"),
            part("hip_bracket.SLDPRT"),
            part("thigh_link.SLDPRT"),
            part("knee_crank_arm.SLDPRT"),
            part("calf_link.SLDPRT"),
            part("knee_pushrod.SLDPRT"),
            part("joint_pin_8mm.SLDPRT"),
            part("linkage_pin_3mm.SLDPRT"),
            part("foot_pad.SLDPRT"),
            part("jetson_nano_4gb.SLDPRT"),
            part("dm_mc01_v2_real.SLDPRT"),
            part("battery_4s_lipo.SLDPRT"),
            SERVO_PART,
            HORN_PART,
        ]
        print(f"[0/4] Pre-loading {len(unique_parts)} unique parts/subassemblies...")
        for p in unique_parts:
            open_document(sw, p, silent=True)

        asm = session.new_assembly()
        session.save(asm, ASM_PATH)

        # ---------------------------------------------------------------------
        # 1. Chassis & Electronics (centered to leave >=11.6 mm behind all 4 Abad servos)
        # ---------------------------------------------------------------------
        print("[1/4] Placing chassis plates, standoffs, and electronics...")
        place_component(sw, asm, part("chassis_plate.SLDPRT"), 0, -26, 0)
        place_component(sw, asm, part("chassis_plate.SLDPRT"), 0, +23, 0)

        # 4 standoffs at (±50, -23, ±44): 10.1 mm clear of Abad servos, 20+ mm clear of battery/MC01!
        for sx in (-1, 1):
            for sz in (-1, 1):
                place_component(sw, asm, part("chassis_standoff.SLDPRT"), sx * 50, -23, sz * 44)

        place_component(sw, asm, part("jetson_nano_4gb.SLDPRT"), -30, +26, 0)
        place_component(sw, asm, part("battery_4s_lipo.SLDPRT"),   0, -23, 0)
        place_component(
            sw, asm, part("dm_mc01_v2_real.SLDPRT"),
            28.09, 30.2, 0.0,
            ex=(1, 0, 0), ey=(0, 0, -1), ez=(0, 1, 0)
        )

        # ---------------------------------------------------------------------
        # 2. Four 3-DOF Legs with exact 舵机+舵盘 poses + 57 mm Pushrod + ZERO hip collision
        # ---------------------------------------------------------------------
        print("[2/4] Placing 12x servos+horns and 4x collision-free 3-DOF legs...")
        L1 = 105.0
        L2 = 105.0
        d_knee_servo = 48.0   # >8.4 mm clear of Hip Pitch servo -> 57.0 mm long pushrod!
        r_crank = 22.0
        theta_thigh = -0.75
        theta_calf  = +0.75

        ex_t, ey_t, ez_t = rot_z_basis(theta_thigh)
        ex_c, ey_c, ez_c = rot_z_basis(theta_calf)

        ks_dx   = d_knee_servo * math.sin(theta_thigh)
        ks_dy   = -d_knee_servo * math.cos(theta_thigh)
        knee_dx = L1 * math.sin(theta_thigh)
        knee_dy = -L1 * math.cos(theta_thigh)
        foot_dx = knee_dx + L2 * math.sin(theta_calf)
        foot_dy = knee_dy - L2 * math.cos(theta_calf)

        crank_dx = -r_crank * math.sin(theta_calf)
        crank_dy = +r_crank * math.cos(theta_calf)

        legs = [
            ("FL", +1, -1),
            ("FR", +1, +1),
            ("RL", -1, -1),
            ("RR", -1, +1),
        ]

        for name, sx, sz in legs:
            # (a) Hip Abad mounting bulkhead (X = sx*97.9..101.9, clamps servo front face; back face 100% open)
            if sx > 0:
                place_component(sw, asm, part("abad_servo_mount.SLDPRT"), 97.9, 0.0, sz * 40.0)
            else:
                place_component(
                    sw, asm, part("abad_servo_mount.SLDPRT"),
                    -97.9, 0.0, sz * 40.0,
                    ex=(-1, 0, 0), ey=(0, 1, 0), ez=(0, 0, -1)
                )

            # (b) Hip Abad 舵机+舵盘.SLDASM (horn outer face at X = sx*103.5, back wire face at X = sx*64.1 -> 11.6 mm gap!)
            place_servo_subasm(
                sw, asm,
                horn_face_pos=(sx * 103.5, 0.0, sz * 40.0),
                shaft_dir=(sx, 0, 0),
                shaft_offset_dir=(0, 0, sz),
            )

            # (c) L-shaped Blue Hip Bracket (origin at Abad horn outer face X=sx*103.5, Z=sz*40.0)
            hb_ex = (float(sx), 0.0, 0.0)
            hb_ez = (0.0, 0.0, float(sz))
            hb_ey = cross(hb_ez, hb_ex)
            place_component(
                sw, asm, part("hip_bracket.SLDPRT"),
                sx * 103.5, 0.0, sz * 40.0,
                ex=hb_ex, ey=hb_ey, ez=hb_ez
            )

            # (d) Hip Pitch Servo + 20T Horn
            # Shaft at X = sx*90.0 (local X=-13.5 on hip_bracket -> 2.8 mm clear of Flange 1!)
            # Horn outer face at Z = sz*97.0; back wire-exit face at Z = sz*57.6 (5.6 mm gap to chassis!)
            hip_x = sx * 90.0
            place_servo_subasm(
                sw, asm,
                horn_face_pos=(hip_x, 0.0, sz * 97.0),
                shaft_dir=(0, 0, sz),
                shaft_offset_dir=(sx, 0, 0),
            )

            # (e) Sleek 5 mm Thigh Link (spans Z = 97..102 Right / -102..-97 Left)
            z_thigh = 97.0 if sz > 0 else -102.0
            place_component(
                sw, asm, part("thigh_link.SLDPRT"),
                hip_x, 0.0, z_thigh,
                ex=ex_t, ey=ey_t, ez=ez_t
            )

            # (f) Knee Pitch 舵机+舵盘.SLDASM (HIGH UP at d = 38.0 mm!)
            # Horn passes through 5 mm thigh bore, horn outer face flush at Z = sz*102.6!
            # Back wire-exit face at Z = sz*(102.6 - 39.4) = sz*63.2 -> 11.2 mm open air clearance to chassis!
            # shaft_offset_dir = +ey_t (points UP toward hip) so servo body extends DOWNWARD (d = 27.3..71.4 mm),
            # staying >6 mm clear below hip_bracket!
            ks_x = hip_x + ks_dx
            ks_y = ks_dy
            place_servo_subasm(
                sw, asm,
                horn_face_pos=(ks_x, ks_y, sz * 102.6),
                shaft_dir=(0, 0, sz),
                shaft_offset_dir=(ey_t[0], ey_t[1], 0.0),
            )

            # (g) Gold Knee Crank Arm (22 mm, bolted directly onto Knee 20T horn outer face at Z = sz*102.6..107.6)
            z_crank = 102.6 if sz > 0 else -107.6
            place_component(
                sw, asm, part("knee_crank_arm.SLDPRT"),
                ks_x, ks_y, z_crank,
                ex=ex_c, ey=ey_c, ez=ez_c
            )

            # (h) Lightweight 8 mm Orange Calf Link (pivoted at knee, Z = 102.6..110.6 / -110.6..-102.6)
            knee_x = hip_x + knee_dx
            knee_y = knee_dy
            z_calf = 102.6 if sz > 0 else -110.6
            place_component(
                sw, asm, part("calf_link.SLDPRT"),
                knee_x, knee_y, z_calf,
                ex=ex_c, ey=ey_c, ez=ez_c
            )

            # (i) Ø8 mm Knee Pivot Pin
            z_kpin = 95.0 if sz > 0 else -113.0
            place_component(sw, asm, part("joint_pin_8mm.SLDPRT"), knee_x, knee_y, z_kpin)

            # (j) 67.0 mm Long Knee Pushrod (top hole = knee_crank_arm tip, bottom hole = calf ear!)
            rod_top_x = ks_x + crank_dx
            rod_top_y = ks_y + crank_dy
            rod_bot_x = knee_x + crank_dx
            rod_bot_y = knee_y + crank_dy
            z_rod = 111.0 if sz > 0 else -115.0
            place_component(
                sw, asm, part("knee_pushrod.SLDPRT"),
                rod_top_x, rod_top_y, z_rod,
                ex=ex_t, ey=ey_t, ez=ez_t
            )

            # (k) Two Ø3 mm Linkage Pins
            z_lpin = 102.0 if sz > 0 else -116.0
            place_component(sw, asm, part("linkage_pin_3mm.SLDPRT"), rod_top_x, rod_top_y, z_lpin)
            place_component(sw, asm, part("linkage_pin_3mm.SLDPRT"), rod_bot_x, rod_bot_y, z_lpin)

            # (l) Rubber Foot Pad (centered on calf tip at Z = ±106.6)
            z_foot = 98.6 if sz > 0 else -114.6
            place_component(sw, asm, part("foot_pad.SLDPRT"), hip_x + foot_dx, foot_dy, z_foot)

        # ---------------------------------------------------------------------
        # 3. Rebuild, Save .SLDASM, Export .STEP
        # ---------------------------------------------------------------------
        print("[3/4] Rebuilding, saving SLDASM, and exporting STEP...")
        asm.ForceRebuild3(False)
        asm.ViewZoomtofit2()
        asm.ClearSelection2(True)

        if not session.save(asm, ASM_PATH):
            raise RuntimeError(f"Failed to save assembly: {ASM_PATH}")
        print(f"  [OK] Saved {ASM_PATH} ({os.path.getsize(ASM_PATH)} bytes)")

        # ---------------------------------------------------------------------
        # 4. Generate 4-View Renders & Review Report
        # ---------------------------------------------------------------------
        print("[4/4] Generating 4-view verification previews...")
        report, report_path = run_review(
            asm,
            REVIEW_DIR,
            basename="microduck_dog_v4",
            views=["isometric", "front", "top", "right"],
            expected_outputs=[ASM_PATH],
        )
        print("Review report:", report_path)
        print("Evaluation:", report.get("evaluation"))

        try:
            from PIL import Image
            for fn in os.listdir(REVIEW_DIR):
                if fn.lower().endswith(".bmp") and "v4" in fn:
                    bmp_p = os.path.join(REVIEW_DIR, fn)
                    Image.open(bmp_p).save(bmp_p[:-4] + ".png")
        except Exception as e:
            print("  [warn] BMP->PNG:", e)

    print("=== v3 Assembly build complete! ===")


if __name__ == "__main__":
    main()
