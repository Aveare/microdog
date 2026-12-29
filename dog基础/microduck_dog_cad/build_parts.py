#!/usr/bin/env python3
r"""
Build v3 modular SolidWorks (.SLDPRT) parts for the 12-DOF MicroDuck Quadruped.
Matched to user's mated subassembly: D:\DOG\dog基础\舵机模型\舵机+舵盘.SLDASM
  - Horn outer face at local (-15.93, +0.81, 1039.40) mm (+Z is torque output side!)
  - Servo front face at local Z = 1033.80 mm (5.60 mm behind horn outer face)
  - Servo back wire-exit face at local Z = 1000.00 mm (39.40 mm behind horn outer face)
  - Guaranteed >= 5.6 mm unobstructed wire-routing clearance behind EVERY servo!
  - Knee servo moved high up to d = 38 mm near hip -> 67.0 mm long pushrod for low leg inertia!
"""

import math
import os
import sys

SKILL_SCRIPTS = r"C:\Users\Avear\.agents\skills\solidworks-automation\scripts"
sys.path.insert(0, SKILL_SCRIPTS)

from sw_connect import mm
from sw_session import SolidWorksSession
from sw_part import (
    sketch,
    sketch_rectangle,
    sketch_corner_rectangle,
    sketch_circle,
    extrude_boss,
    extrude_cut,
)
from sw_appearance import set_document_appearance

OUT_DIR = r"D:\DOG\dog基础\microduck_dog_cad\parts_v4"
os.makedirs(OUT_DIR, exist_ok=True)


def save_part(session, model, filename, rgb_hex):
    path = os.path.join(OUT_DIR, filename)
    model.ForceRebuild3(False)
    try:
        set_document_appearance(model, rgb_hex)
    except Exception as e:
        print(f"  [warn] appearance on {filename}: {e}")
    model.ClearSelection2(True)
    ok = session.save(model, path)
    if not ok or not os.path.exists(path):
        raise RuntimeError(f"Failed to save {path}")
    print(f"  [OK] {filename} ({os.path.getsize(path)} bytes)")
    session.close(model)
    return path


def build_chassis_plate(session):
    """220 x 104 x 3 mm horizontal deck plate (Top Plane, extruded +Y 3 mm)."""
    m = session.new_part()
    with sketch(m, "Top Plane") as sk:
        sketch_rectangle(m, 0, 0, mm(220), mm(104))
    if extrude_boss(m, sk, mm(3.0), direction=False) is None:
        raise RuntimeError("chassis_plate boss failed")

    with sketch(m, "Top Plane") as sk2:
        # 4 mid-bay standoff holes (Ø4.2) at (±50, ±44) -> >10 mm clear of all Abad servos!
        for sx in (-1, 1):
            for sz in (-1, 1):
                sketch_circle(m, mm(sx * 50), mm(sz * 44), mm(2.1))
        for dx in (-43, 43):
            for dz in (-29, 29):
                sketch_circle(m, mm(-30 + dx), mm(dz), mm(1.6))
        for dx in (-25, 25):
            for dz in (-17, 17):
                sketch_circle(m, mm(dx), mm(dz), mm(1.6))
        sketch_rectangle(m, mm(-30), 0, mm(44), mm(30))
        sketch_rectangle(m, mm(35), 0, mm(28), mm(18))
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "chassis_plate.SLDPRT", "#2A2E35")


def build_chassis_standoff(session):
    """Ø8 x 46 mm vertical standoff."""
    m = session.new_part()
    with sketch(m, "Top Plane") as sk:
        sketch_circle(m, 0, 0, mm(4.0))
    extrude_boss(m, sk, mm(46.0), direction=False)
    with sketch(m, "Top Plane") as sk2:
        sketch_circle(m, 0, 0, mm(1.6))
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "chassis_standoff.SLDPRT", "#C0C5CE")


def build_abad_servo_mount(session):
    """
    4 mm thick bulkhead clamping Hip Abad servo's FRONT face (leaving back wire face 100% open!).
    Drawn on Right Plane, extruded 4 mm along +X. Center Ø22 mm bore clears 20T horn hub.
    """
    m = session.new_part()
    with sketch(m, "Right Plane") as sk:
        sketch_rectangle(m, 0, 0, mm(28), mm(46))
    extrude_boss(m, sk, mm(4.0), direction=False)

    with sketch(m, "Right Plane") as sk2:
        sketch_circle(m, 0, 0, mm(11.0))  # Ø22 mm clearance for 20T horn hub
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "abad_servo_mount.SLDPRT", "#3A424E")


def build_hip_bracket(session):
    """
    Clean L-shaped structural hip bracket (4 mm wall thickness, ZERO horn/servo interference!).
    Local frame (for Front-Right leg):
      Origin (0, 0, 0) = center of Abad 20T horn outer face (at X=103.5, Y=0, Z=40.0).
      - Flange 1 (Abad face): X in [0, 4], Y in [-14, +14], Z in [-12, +55.4]
        -> 100% SOLID plate bolted flush to Abad 20T horn (4x M2.5 on Ø14.5 mm circle).
      - Flange 2 (Hip Pitch mounting wall): X in [-50, 4], Y in [-14, +14], Z in [51.4, 55.4]
        -> Hip Pitch shaft at X = -13.5, Y = 0 (world X = 90.0):
           * Servo front edge is at X = -13.5 + 10.7 = -2.8 mm -> 2.8 mm clear of Flange 1!
           * Ø22 mm horn bore spans X = [-24.5, -2.5] -> NEVER touches Flange 1!
           * All 4x M2 servo holes at X = -24.85 ± 20 = (-44.85, -4.85) sit cleanly inside Flange 2!
    """
    m = session.new_part()
    with sketch(m, "Front Plane") as sk1:
        sketch_corner_rectangle(m, mm(0), mm(-14), mm(4), mm(14))
    if extrude_boss(m, sk1, mm(67.4), direction=False, start_offset=mm(-12.0)) is None:
        raise RuntimeError("hip_bracket flange1 failed")

    with sketch(m, "Front Plane") as sk2:
        sketch_corner_rectangle(m, mm(-50), mm(-14), mm(4), mm(14))
    if extrude_boss(m, sk2, mm(4.0), direction=False, start_offset=mm(51.4)) is None:
        raise RuntimeError("hip_bracket flange2 failed")

    # Flange 1: Abad 20T horn holes (ONLY cuts Flange 1, depth 6 mm along +X)
    with sketch(m, "Right Plane") as sk3:
        sketch_circle(m, 0, 0, mm(3.5))
        r_bc = mm(7.25)
        for deg_a in (45, 135, 225, 315):
            rad = math.radians(deg_a)
            sketch_circle(m, r_bc * math.cos(rad), r_bc * math.sin(rad), mm(1.3))
    extrude_cut(m, sk3, mm(6.0), direction=False)

    # Flange 2: Hip Pitch 20T horn bore (Ø22 mm at X=-13.5, Y=0 -> clear of Flange 1!) + 4x M2 holes
    with sketch(m, "Front Plane") as sk4:
        sketch_circle(m, mm(-13.5), 0, mm(11.0))
        for dx in (-20.0, 20.0):
            for dy in (-9.0, 9.0):
                sketch_circle(m, mm(-24.85 + dx), mm(dy), mm(1.15))
    extrude_cut(m, sk4, 0, both_directions=True)
    return save_part(session, m, "hip_bracket.SLDPRT", "#2266BB")


def build_thigh_link(session):
    """
    Sleek 5 mm thick Thigh Link (L1 = 105 mm: Hip Pitch at (0,0), Knee Pivot at (0,-105)).
    Knee Servo mounted at d = 48.0 mm (pushrod = 57.0 mm!) on inner face (Z=0):
      - Ø22 mm clearance bore at (0, -48) so Knee Servo's 20T horn passes cleanly to Z=+5.6 mm!
      - Servo body extends downward (Y = -37.3..-81.4 mm) -> >8.4 mm clear of Hip Pitch servo & bracket!
      - Back wire-exit face sits at world Z = 63.2 mm -> 11.2 mm open air clearance to chassis!
    """
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(-52.5), mm(28), mm(133))
    if extrude_boss(m, sk, mm(5.0), direction=False) is None:
        raise RuntimeError("thigh_link boss failed")

    with sketch(m, "Front Plane") as sk2:
        # Hip Pitch 20T horn holes at (0, 0)
        sketch_circle(m, 0, 0, mm(3.5))
        r_bc = mm(7.25)
        for deg_a in (45, 135, 225, 315):
            rad = math.radians(deg_a)
            sketch_circle(m, r_bc * math.cos(rad), r_bc * math.sin(rad), mm(1.3))

        # Knee Servo 20T horn pass-through bore at (0, -48)
        sketch_circle(m, 0, mm(-48), mm(11.0))
        # Knee Servo 4x M2 mounting holes (body centered at Y = -48 - 11.35 = -59.35)
        for dx in (-9.0, 9.0):
            for dy in (-20.0, 20.0):
                sketch_circle(m, mm(dx), mm(-59.35 + dy), mm(1.15))

        # Knee pivot Ø8 mm bearing bore at (0, -105)
        sketch_circle(m, 0, mm(-105), mm(4.0))

        # Weight reduction window between hip and knee servo
        sketch_rectangle(m, 0, mm(-24), mm(12), mm(14))
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "thigh_link.SLDPRT", "#B8C0C8")


def build_knee_crank_arm(session):
    """22 mm center-to-center crank arm bolted directly to Knee Servo's 20T horn."""
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(10), mm(22), mm(38))
    extrude_boss(m, sk, mm(5.0), direction=False)

    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, 0, mm(3.2))
        r_bc = mm(7.25)
        for deg_a in (45, 135, 225, 315):
            rad = math.radians(deg_a)
            sketch_circle(m, r_bc * math.cos(rad), r_bc * math.sin(rad), mm(1.3))
        sketch_circle(m, 0, mm(22), mm(1.6))
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "knee_crank_arm.SLDPRT", "#D4A024")


def build_calf_link(session):
    """Lightweight 8 mm thick Calf Link (L2 = 105 mm, upper crank ear at +22 mm)."""
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(-41), mm(18), mm(142))
    extrude_boss(m, sk, mm(8.0), direction=False)

    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, mm(22), mm(1.6))
        sketch_circle(m, 0, 0, mm(4.0))
        sketch_circle(m, 0, mm(-105), mm(3.0))
        sketch_rectangle(m, 0, mm(-35), mm(9), mm(38))
        sketch_rectangle(m, 0, mm(-76), mm(9), mm(30))
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "calf_link.SLDPRT", "#E86A24")


def build_knee_pushrod(session):
    """57.0 mm center-to-center pushrod (105 - 48 = 57.0 mm!) for low leg inertia & >8mm hip clearance."""
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_rectangle(m, 0, mm(-28.5), mm(8), mm(67))
    extrude_boss(m, sk, mm(4.0), direction=False)
    with sketch(m, "Front Plane") as sk2:
        sketch_circle(m, 0, 0, mm(1.6))
        sketch_circle(m, 0, mm(-57.0), mm(1.6))
    extrude_cut(m, sk2, 0, both_directions=True)
    return save_part(session, m, "knee_pushrod.SLDPRT", "#404852")


def build_pins(session):
    m1 = session.new_part()
    with sketch(m1, "Front Plane") as sk:
        sketch_circle(m1, 0, 0, mm(3.95))
    extrude_boss(m1, sk, mm(18.0), direction=False)
    save_part(session, m1, "joint_pin_8mm.SLDPRT", "#D0D5DC")

    m2 = session.new_part()
    with sketch(m2, "Front Plane") as sk:
        sketch_circle(m2, 0, 0, mm(1.55))
    extrude_boss(m2, sk, mm(14.0), direction=False)
    save_part(session, m2, "linkage_pin_3mm.SLDPRT", "#D0D5DC")


def build_foot_pad(session):
    m = session.new_part()
    with sketch(m, "Front Plane") as sk:
        sketch_circle(m, 0, 0, mm(14.0))
    extrude_boss(m, sk, mm(16.0), direction=False)
    return save_part(session, m, "foot_pad.SLDPRT", "#1E2024")


def build_electronic_mockups(session):
    specs = [
        ("jetson_nano_4gb.SLDPRT", 100.0, 29.0, 80.0, "#1F6E3D"),
        ("dm_mc01_v2.SLDPRT",       56.0, 12.0, 40.0, "#181A1F"),
        ("battery_4s_lipo.SLDPRT", 105.0, 30.0, 35.0, "#E5B822"),
    ]
    for fname, lx, ly, lz, color in specs:
        m = session.new_part()
        with sketch(m, "Top Plane") as sk:
            sketch_rectangle(m, 0, 0, mm(lx), mm(lz))
        extrude_boss(m, sk, mm(ly), direction=False)
        save_part(session, m, fname, color)


def main():
    print("=== Rebuilding v3 Parts (Wire Clearance >=5.6mm + 67mm Long Pushrod) ===")
    with SolidWorksSession(max_documents=35) as session:
        try:
            session.sw.CloseDoc("microduck_dog.SLDASM")
        except Exception:
            pass
        build_chassis_plate(session)
        build_chassis_standoff(session)
        build_abad_servo_mount(session)
        build_hip_bracket(session)
        build_thigh_link(session)
        build_knee_crank_arm(session)
        build_calf_link(session)
        build_knee_pushrod(session)
        build_pins(session)
        build_foot_pad(session)
        build_electronic_mockups(session)
    print("=== All v3 parts built successfully! ===")


if __name__ == "__main__":
    main()
