# -*- coding: utf-8 -*-
"""L-bracket part spec for the optimized pipeline (SolidWorks 2020).

Drawing: 25 wide, 36.5 high, 3 thick legs, 4 x dia 3.2 through the vertical
plate (15 x 20 pitch, lower row 11.5 above the bottom), flange 18 long with
45 deg corner cuts to 11 end width, dia 4.2 flange hole 12 from the back,
inner and outer bend radii BOTH R3 (as explicitly labelled in the side view).

Model coordinates: origin = midpoint of back-face x bottom-face edge;
X right, Y up, Z towards the flange free end.
Front plane Z=0 (back face), Top plane Y=0 (flange bottom), Right plane X=0.
Search "PARAM_PHASES" for the linkage test cases.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _find_toolkit(start):
    """sw_pipeline lives at the workspace root; part folders may be nested."""
    d = start
    for _ in range(5):
        d = os.path.dirname(d)
        cand = os.path.join(d, "sw_pipeline")
        if os.path.isdir(cand):
            return cand
    return None


TOOL = _find_toolkit(HERE)
if TOOL and TOOL not in sys.path:
    sys.path.insert(0, TOOL)

from sw_helpers import (  # noqa: E402
    MM, ConstraintError, HelperError, Sketch, check_dim, dims_of_feature,
    dims_of_sketch, wrap, _mod,
)

# ---------------------------------------------------------------------------
# part identity / deliverable names
# ---------------------------------------------------------------------------
NAME = "L型支架_25x36.5x3"
VERSION = "v2"

# ---------------------------------------------------------------------------
# nominal parameters (mm)
# ---------------------------------------------------------------------------
WIDTH = 25.0            # 零件宽度（立板宽度 / 底板直段宽度）
HEIGHT = 36.5           # 总高（底板下表面 -> 立板顶面）
THICK_PLATE = 3.0       # 立板厚度
THICK_FLANGE = 3.0      # 底板厚度
R_IN = 3.0              # 内弯半径（图纸明确标注 R3）
R_OUT = 3.0             # 外弯半径（图纸明确标注 R3）
FLANGE_LEN = 18.0       # 底板总长（自后背 Z=0 到自由端）
END_WIDTH = 11.0        # 底板自由端宽度
CHAMFER_LEG = (WIDTH - END_WIDTH) / 2.0        # 45°切角直角边 = 7
CHAMFER_START_Z = FLANGE_LEN - CHAMFER_LEG     # 切角起点 Z = 11
HOLE_D = 3.2            # 立板孔 4 x Φ3.2
HOLE_PITCH_X = 15.0
HOLE_HALF_X = HOLE_PITCH_X / 2.0
HOLE_PITCH_Y = 20.0
HOLE_Y_LOW = 11.5       # 下排孔心到 Y=0
HOLE_Y_HIGH = HOLE_Y_LOW + HOLE_PITCH_Y
FLANGE_HOLE_D = 4.2
FLANGE_HOLE_Z = 12.0

PARAMS = {
    "宽度": WIDTH, "总高": HEIGHT, "立板厚": THICK_PLATE, "底板厚": THICK_FLANGE,
    "内弯R": R_IN, "外弯R": R_OUT, "底板长": FLANGE_LEN, "端宽": END_WIDTH,
    "切角": "45°", "立板孔": "4×Φ3.2", "孔列距": HOLE_PITCH_X, "孔排距": HOLE_PITCH_Y,
    "下排孔心高": HOLE_Y_LOW, "底板孔": "Φ4.2", "孔心Z": FLANGE_HOLE_Z,
}

READING_NOTES = [
    "折弯半径：侧视图内、外两弧均明确标注 R3，且两弧等半径绘制 → 取内 R3、外 R3（弯曲区非等厚，45° 对角约 4.24）。"
    "若实际为 3 mm 等厚折弯件，把“外弯半径”由 3 改为 6 即自动成为同心 R3/R6（草图仍完全定义）。",
    "尺寸基准：18 与 12 自后背 Z=0 量起；11.5 自底板下表面 Y=0 量起（孔排闭合 5+20+11.5=36.5）；"
    "15 是孔列距不是宽度；11 是底板自由端宽度，切角边 7=(25−11)/2，切角起点 Z=18−7=11。",
    "原点/朝向：后背 Z=0 × 底面 Y=0 棱线中点；X 向右、Y 向上、Z 指向底板自由端。"
    "前视基准面 Z=0，上视基准面 Y=0，右视基准面 X=0。",
    "图纸未指定材料；Ra6.3、⊥0.05 A、去锐边/毛刺等制造要求不出现在三维几何中（保持名义锐边）。",
]

# ---------------------------------------------------------------------------
# named driving dimensions (D1..Dn are SolidWorks' creation-order names)
# ---------------------------------------------------------------------------
DIM_NAMES = {
    "01_截面草图": {
        "D1": "内弯半径", "D2": "外弯半径", "D3": "立板厚度", "D4": "底板厚度",
        "D5": "总高", "D6": "总长",
    },
    "03_底板切角草图": {
        "D1": "切角端部半宽", "D2": "切角侧边位置", "D3": "切角端面位置",
        "D4": "左切角端部半宽", "D5": "左切角侧边位置", "D6": "左切角端面位置",
    },
    "05_立板孔草图": {
        "D1": "对称中心线长", "D2": "立板孔径", "D3": "孔列距", "D4": "孔排距",
        "D5": "下排孔心高度",
    },
    "07_底板孔草图": {"D1": "底板孔径", "D2": "底板孔心位置"},
}
FEATURE_DIM_NAMES = {"02_基体_宽度25": {"D1": "零件宽度"}}

EXPECT_SIZE = [WIDTH, HEIGHT, FLANGE_LEN]
EXPECT_RADII = [R_IN, FLANGE_HOLE_D / 2.0, HOLE_D / 2.0]
EXPECT_EQUATIONS = 5

# ---------------------------------------------------------------------------
# feature helpers
# ---------------------------------------------------------------------------
def _extrude(doc, sketch_feat, width_mm, name):
    doc.ClearSelection2(True)
    if not sketch_feat.Select2(False, 0):
        raise HelperError("could not select section sketch for extrude")
    d = width_mm * MM
    feat = doc.FeatureManager.FeatureExtrusion2(
        True, False, False, 6, 0, d, d,
        False, False, False, False, 0.0, 0.0, False, False, False, False,
        True, True, True, 0, 0.0, False)
    if feat is None:
        raise HelperError("extrude failed")
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    return feat


def _cut(doc, sketch_feat, name):
    doc.ClearSelection2(True)
    if not sketch_feat.Select2(False, 0):
        raise HelperError("could not select cut sketch " + name)
    feat = doc.FeatureManager.FeatureCut4(
        False, False, False, 1, 1, 0.0, 0.0,
        False, False, False, False, 0.0, 0.0, False, False, False, False, False,
        True, True, False, False, False, 0, 0.0, False, False)
    if feat is None:
        raise HelperError("cut failed: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    return feat


# ---------------------------------------------------------------------------
# build (called by the pipeline; no renaming/saving/equations here)
# ---------------------------------------------------------------------------
def build(doc, planes, log):
    front, top, right = planes[0], planes[1], planes[2]

    # ---------------- 01 section on Right plane (u=-Z, v=Y) ----------------
    s = Sketch(doc, right, "01_截面草图")
    iu = -(THICK_PLATE + R_IN)
    iv = THICK_FLANGE + R_IN
    arc_out = s.arc(-R_OUT, R_OUT, 0.0, R_OUT, -R_OUT, 0.0, -1)
    back = s.line(0.0, HEIGHT, 0.0, R_OUT)
    bottom = s.line(-R_OUT, 0.0, -FLANGE_LEN, 0.0)
    end = s.line(-FLANGE_LEN, 0.0, -FLANGE_LEN, THICK_FLANGE)
    ftop = s.line(-FLANGE_LEN, THICK_FLANGE, iu, THICK_FLANGE)
    arc_in = s.arc(iu, iv, iu, THICK_FLANGE, -THICK_PLATE, iv, 1)
    iface = s.line(-THICK_PLATE, iv, -THICK_PLATE, HEIGHT)
    top_l = s.line(-THICK_PLATE, HEIGHT, 0.0, HEIGHT)
    for e, nm in ((back, "back"), (iface, "inner face"), (end, "end face")):
        s.add_relation([e["seg"]], "sgVERTICAL", nm)
    for e, nm in ((bottom, "bottom"), (ftop, "flange top"), (top_l, "top")):
        s.add_relation([e["seg"]], "sgHORIZONTAL", nm)
    s.add_relation([arc_out["seg"], back["seg"]], "sgTANGENT", "outer-back")
    s.add_relation([arc_out["seg"], bottom["seg"]], "sgTANGENT", "outer-bottom")
    s.add_relation([arc_in["seg"], iface["seg"]], "sgTANGENT", "inner-face")
    s.add_relation([arc_in["seg"], ftop["seg"]], "sgTANGENT", "inner-flange-top")
    s.origin_relation(back, label="back face on Z=0")
    s.origin_relation(bottom, label="bottom face on Y=0")
    check_dim(s.dim_entity(arc_in["seg"], "r", (-4.2, 4.8), R_IN), R_IN, "内弯半径")
    check_dim(s.dim_entity(arc_out["seg"], "r", (-1.2, 1.4), R_OUT), R_OUT, "外弯半径")
    check_dim(s.dim_lines(back, iface, "h", (1.6, 22.0), THICK_PLATE, "立板厚度"),
              THICK_PLATE, "立板厚度")
    check_dim(s.dim_lines(bottom, ftop, "v", (-10.5, 1.5), THICK_FLANGE, "底板厚度"),
              THICK_FLANGE, "底板厚度")
    check_dim(s.dim_lines(top_l, bottom, "v", (2.8, 18.0), HEIGHT, "总高"), HEIGHT, "总高")
    check_dim(s.dim_lines(back, end, "h", (-9.0, 8.2), FLANGE_LEN, "总长"),
              FLANGE_LEN, "总长")
    s.require_defined("01_截面草图")
    sec = s.finish()
    sec.Name = "01_截面草图"
    log("  01_截面草图 ok")

    _extrude(doc, sec, WIDTH, "02_基体_宽度25")

    # ---------------- chamfer sketch on Top plane (u=X, v=-Z) ----------------
    s = Sketch(doc, top, "03_底板切角草图")
    w2, e2, zc, L = WIDTH / 2.0, END_WIDTH / 2.0, CHAMFER_START_Z, FLANGE_LEN
    rv = s.line(w2, -zc, w2, -L)
    rh = s.line(w2, -L, e2, -L)
    rd = s.line(e2, -L, w2, -zc)
    s.add_relation([rv["seg"]], "sgVERTICAL", "right cut side")
    s.add_relation([rh["seg"]], "sgHORIZONTAL", "right cut end")
    s.add_relation([rv["seg"], rh["seg"]], "sgSAMELENGTH", "right 45deg legs")
    check_dim(s.dim_origin(rd["start"], "h", (1.0, -15.0), e2), e2, "切角端部半宽")
    check_dim(s.dim_line_origin(rv, "h", (14.2, -12.5), w2, "切角侧边位置"), w2, "切角侧边位置")
    check_dim(s.dim_line_origin(rh, "v", (14.2, -16.5), L, "切角端面位置"), L, "切角端面位置")
    lv = s.line(-w2, -zc, -w2, -L)
    lh = s.line(-w2, -L, -e2, -L)
    ld = s.line(-e2, -L, -w2, -zc)
    s.add_relation([lv["seg"]], "sgVERTICAL", "left cut side")
    s.add_relation([lh["seg"]], "sgHORIZONTAL", "left cut end")
    s.add_relation([lv["seg"], lh["seg"]], "sgSAMELENGTH", "left 45deg legs")
    check_dim(s.dim_origin(ld["start"], "h", (-1.0, -15.0), e2), e2, "左切角端部半宽")
    check_dim(s.dim_line_origin(lv, "h", (-14.2, -12.5), w2, "左切角侧边位置"), w2, "左切角侧边位置")
    check_dim(s.dim_line_origin(lh, "v", (-14.2, -16.5), L, "左切角端面位置"), L, "左切角端面位置")
    s.require_defined("03_底板切角草图")
    ch = s.finish()
    ch.Name = "03_底板切角草图"
    _cut(doc, ch, "04_底板切角_2x45°")
    log("  03/04_底板切角 ok")

    # ---------------- plate holes on Front plane (u=X, v=Y) ----------------
    s = Sketch(doc, front, "05_立板孔草图")
    axis = s.centerline(0.0, 0.0, 0.0, 40.0)
    s.anchor_to_origin(axis["start"], "symmetry axis start")
    s.add_relation([axis["seg"]], "sgVERTICAL", "symmetry axis")
    check_dim(s.dim_entity(axis["seg"], "len", (-4.0, 20.0), 40.0), 40.0, "对称中心线长")
    r = HOLE_D / 2.0
    cTL = s.circle(-HOLE_HALF_X, HOLE_Y_HIGH, r)
    cTR = s.circle(HOLE_HALF_X, HOLE_Y_HIGH, r)
    cBL = s.circle(-HOLE_HALF_X, HOLE_Y_LOW, r)
    cBR = s.circle(HOLE_HALF_X, HOLE_Y_LOW, r)
    s.add_relation([cTL["seg"], cTR["seg"]], "sgSAMELENGTH", "top pair equal")
    s.add_relation([cBL["seg"], cBR["seg"]], "sgSAMELENGTH", "bottom pair equal")
    s.add_relation([cTL["seg"], cBL["seg"]], "sgSAMELENGTH", "left column equal")
    s.add_relation([cTL["center"], cTR["center"], axis["seg"]], "sgSYMMETRIC", "top row symmetry")
    s.add_relation([cBL["center"], cBR["center"], axis["seg"]], "sgSYMMETRIC", "bottom row symmetry")
    s.add_relation([cTL["center"], cBL["center"]], "sgVERTICALPOINTS2D", "left column vertical")
    check_dim(s.dim_entity(cTL["seg"], "d", (-10.5, 33.8), HOLE_D), HOLE_D, "立板孔径")
    check_dim(s.dim_points(cTL["center"], cTR["center"], "h", (0.0, 34.5), HOLE_PITCH_X),
              HOLE_PITCH_X, "孔列距")
    check_dim(s.dim_points(cTL["center"], cBL["center"], "v", (-12.5, 21.5), HOLE_PITCH_Y),
              HOLE_PITCH_Y, "孔排距")
    check_dim(s.dim_origin(cBL["center"], "v", (-13.0, 9.0), HOLE_Y_LOW), HOLE_Y_LOW, "下排孔心高度")
    s.require_defined("05_立板孔草图")
    ph = s.finish()
    ph.Name = "05_立板孔草图"
    _cut(doc, ph, "06_立板孔_4xΦ3.2")
    log("  05/06_立板孔 ok")

    # ---------------- flange hole on Top plane (u=X, v=-Z) ----------------
    s = Sketch(doc, top, "07_底板孔草图")
    c = s.circle(0.0, -FLANGE_HOLE_Z, FLANGE_HOLE_D / 2.0)
    s.origin_relation(c["center"], "sgVERTICALPOINTS2D", "hole center on X=0")
    check_dim(s.dim_entity(c["seg"], "d", (6.0, -13.5), FLANGE_HOLE_D), FLANGE_HOLE_D, "底板孔径")
    check_dim(s.dim_origin(c["center"], "v", (-5.0, -9.5), FLANGE_HOLE_Z), FLANGE_HOLE_Z, "底板孔心位置")
    s.require_defined("07_底板孔草图")
    fh = s.finish()
    fh.Name = "07_底板孔草图"
    _cut(doc, fh, "08_底板孔_Φ4.2")
    log("  07/08_底板孔 ok")
    doc.ForceRebuild3(False)


# ---------------------------------------------------------------------------
# equations: chamfer sketch follows width / total length
# ---------------------------------------------------------------------------
def add_equations(doc, log):
    d03 = dims_of_sketch(doc, "03_底板切角草图")
    d01 = dims_of_sketch(doc, "01_截面草图")
    width_dim = dims_of_feature(doc, "02_基体_宽度25")["零件宽度"]
    eq = doc.GetEquationMgr()
    eqs = [
        (d03["切角侧边位置"], '"%s" / 2' % width_dim.FullName),
        (d03["切角端面位置"], '"%s"' % d01["总长"].FullName),
        (d03["左切角侧边位置"], '"%s"' % d03["切角侧边位置"].FullName),
        (d03["左切角端面位置"], '"%s"' % d03["切角端面位置"].FullName),
        (d03["左切角端部半宽"], '"%s"' % d03["切角端部半宽"].FullName),
    ]
    for lhs, rhs in eqs:
        idx = eq.Add(-1, '"%s" = %s' % (lhs.FullName, rhs))
        if idx is None or int(idx) < 0:
            raise ConstraintError("equation add failed: %s = %s" % (lhs.FullName, rhs))
        log("  equation %d: %s = %s" % (idx, lhs.FullName.split("@")[0], rhs))
    if eq.GetCount() != EXPECT_EQUATIONS:
        raise ConstraintError("equation count %s != %s" % (eq.GetCount(), EXPECT_EQUATIONS))
    doc.ForceRebuild3(False)
    for name, expect in (("切角侧边位置", WIDTH / 2.0), ("切角端面位置", FLANGE_LEN),
                         ("左切角侧边位置", WIDTH / 2.0), ("左切角端面位置", FLANGE_LEN)):
        val = dims_of_sketch(doc, "03_底板切角草图")[name].GetSystemValue2("") / MM
        if abs(val - expect) > 1e-6:
            raise ConstraintError("equation did not take effect: %s = %.4f" % (name, val))


# ---------------------------------------------------------------------------
# parametric linkage test phases (runner restores all touched dims itself)
# ---------------------------------------------------------------------------
_BBOX_BIG = [[-15.0, 0.0, 0.0], [15.0, 40.0, 21.0]]
PARAM_PHASES = [
    {
        "title": "外形主尺寸（总高/宽度/总长 → 方程式联动切角）",
        "changes": [
            ("01_截面草图", "总高", 40.0),
            ("02_基体_宽度25", "零件宽度", 30.0),
            ("01_截面草图", "总长", 21.0),
        ],
        "expect_bbox": _BBOX_BIG,
        "expect_dims": [
            ("03_底板切角草图", "切角侧边位置", 15.0),
            ("03_底板切角草图", "左切角侧边位置", 15.0),
            ("03_底板切角草图", "切角端面位置", 21.0),
            ("03_底板切角草图", "左切角端面位置", 21.0),
        ],
    },
    {
        "title": "折弯半径与孔径",
        "changes": [
            ("01_截面草图", "内弯半径", 4.0),
            ("01_截面草图", "外弯半径", 4.0),
            ("05_立板孔草图", "立板孔径", 3.6),
            ("07_底板孔草图", "底板孔径", 5.0),
        ],
        "expect_bbox": _BBOX_BIG,
        "expect_dims": [
            ("03_底板切角草图", "切角侧边位置", 15.0),
            ("03_底板切角草图", "切角端面位置", 21.0),
        ],
    },
]
