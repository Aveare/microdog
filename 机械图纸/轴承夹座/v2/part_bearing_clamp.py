# -*- coding: utf-8 -*-
"""轴承夹座 v2 —— SolidWorks 2020 参数化零件（原生圆周阵列／对称重构）。

坐标约定（mm，原点在 Φ24 主孔轴线的深度中面）：
  X：主视图向右；主体外形 X=-20…+20，脚板伸至 X=+36，总长 56。
  Y：主视图向上；主体 Y=-15…+15，脚板 Y=-3.5…+3.5。
  Z：沿主孔轴线指向主视图观察者；前端面（6 个 M4 孔所在面）Z=+18，后端 Z=-18。
  前视基准面 = XY（Z=0）；上视基准面 = XZ（Y=0）；右视基准面 = YZ（X=0）。

全部建模长度为 mm；传给 SolidWorks API 前乘 MM。详细读图口径见 READING_NOTES。

v2 的设计意图（几何结果与 v1 相同）：
  * 水平两个 M4 底孔：一个位于节圆最右端的种子孔 → 绕主孔 Z 轴圆周阵列 2 个/360°；
  * 四个对角 M4 底孔：一个位于 +45° 的种子孔 → 绕同一 Z 轴圆周阵列 4 个/360°；
  * 侧向孔：每个种子草图只用两个关于 Y=0 对称的圆（中心线对称约束）；
    上排种子 → 沿 −Z 线性阵列 2 列（列距16）；通孔与沉孔两种切除用同一个阵列；
  * 脚板孔：只在 Z=+10 放一个种子孔，再关于 Front 基准面（Z=0）原生镜像；
  * 圆周阵列的种子位置只需改一个节圆半径／直径；重复孔不再逐个标注坐标。
"""
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _find_toolkit(start):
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
    dims_of_sketch, features, wrap, _mod, pdoc,
)

# ---------------------------------------------------------------------------
# identity / deliverable names
# ---------------------------------------------------------------------------
NAME = "轴承夹座"
VERSION = "v2"

# ---------------------------------------------------------------------------
# nominal parameters (mm)
# ---------------------------------------------------------------------------
X_BODY_HALF = 20.0        # 主体左右两侧到孔轴线 X=0 的距离（主体宽40）
Y_BODY_HALF = 15.0        # 主体上下高度的一半（主体高30）
DEPTH = 36.0              # 沿主孔轴线的总深度（顶视图 36）
C_CORNER = 4.0            # 主体四角大倒角（比例还原：水平/竖直腿各约4，45°）
X_TOP = X_BODY_HALF - C_CORNER       # 顶/底平面半宽 = 16
Y_CHAMFER = Y_BODY_HALF - C_CORNER   # 大倒角与左右外侧面的交点 |Y| = 11

Y_FOOT_HALF = 3.5         # 脚板半厚；厚 7，以 Y=0 对称
Y_ROOT_START = Y_FOOT_HALF + 1.0     # 根部 C1 过渡起点 |Y| = 4.5
X_ROOT_START = X_BODY_HALF + 1.0     # 根部 C1 过渡终了 X = 21
X_TIP = 36.0              # 脚板右端面 X（总长 56 = 36 + 20）
L_TOTAL = X_TIP + X_BODY_HALF

BORE_D = 24.0             # Φ24 H7(+0.021/0) 主通孔

PCD = 32.0                # 6×M4 分布圆直径
R_PCD = PCD / 2.0
TAP_NOMINAL_D = 4.0       # M4-6H 公称直径（仅用于装饰螺纹标注）
TAP_PITCH = 0.7           # 粗牙螺距 M4×0.7
TAP_THREAD_DEPTH = 8.0    # 螺纹有效深度 ↧8
TAP_DRILL_D = 3.3         # 底孔直径 Φ3.3
TAP_DRILL_DEPTH = 10.0    # 底孔深度 ↧10
Q_PCD = R_PCD * math.sqrt(0.5)       # 45°孔位坐标分量 = 11.313708…
SYM_AXIS_LEN = 12.0       # 侧孔种子草图内水平对称构造线的长度（仅作对称基准）

SIDE_SMALL_D = 3.4        # 4×Φ3.4 底孔（贯穿两侧壁至主孔道）
SIDE_SMALL_R = SIDE_SMALL_D / 2.0
SIDE_CB_D = 6.0           # ⌴4×Φ6 沉孔，深35，自右侧面 X=+20 加工
SIDE_CB_DEPTH = 35.0
SIDE_ROW_Y = 7.5          # 两排侧孔 ±7.5，排距15
SIDE_ROW_PITCH = 15.0
SIDE_COL_Z_A = 5.0        # 两列侧孔 Z=+5 与 Z=-11，列距16
SIDE_COL_Z_B = -11.0
SIDE_COL_SPACING = 16.0
# 右视基准面（YZ）草图坐标 u=-Z，v=Y；前定位偏移面沿用同一映射。
SIDE_COL_U_A = -SIDE_COL_Z_A       # -5
SIDE_COL_U_B = -SIDE_COL_Z_B       # +11

FOOT_HOLE_D = 5.3         # 2×Φ5.3 脚板通孔（沿 Y 贯穿脚板厚7）
FOOT_HOLE_R = FOOT_HOLE_D / 2.0
FOOT_HOLE_FROM_TIP = 8.0  # 孔心距脚板右端面8 → X = 36 - 8 = 28
FOOT_HOLE_X = X_TIP - FOOT_HOLE_FROM_TIP
FOOT_HOLE_PITCH = 20.0    # 沿深度 Z 的孔距20，对中面 Z=±10
FOOT_HOLE_Z = FOOT_HOLE_PITCH / 2.0

PARAMS = {
    "总长": L_TOTAL, "主体长": 2 * X_BODY_HALF, "主体高": 2 * Y_BODY_HALF,
    "总深": DEPTH, "主体四角倒角": C_CORNER, "脚板厚": 2 * Y_FOOT_HALF,
    "脚板根部过渡": "C1×45°", "脚板外伸": X_TIP - X_BODY_HALF,
    "主通孔": BORE_D, "主孔公差": "H7 +0.021/0",
    "螺纹孔": "6×M4-6H", "螺纹深度": TAP_THREAD_DEPTH,
    "分布圆": PCD, "底孔": TAP_DRILL_D, "底孔深度": TAP_DRILL_DEPTH,
    "侧向小孔": "4×Φ3.4", "侧向沉孔": "4×Φ6", "沉孔深": SIDE_CB_DEPTH,
    "侧孔排距Y": SIDE_ROW_PITCH, "侧孔列距Z": SIDE_COL_SPACING,
    "侧孔Z坐标": "+5 / -11", "脚板孔": "2×Φ5.3", "脚板孔X": FOOT_HOLE_X,
    "脚板孔距": FOOT_HOLE_PITCH, "脚板孔Z": "±10",
    "M4布置": "水平2孔CirPattern + 对角4孔CirPattern",
    "侧孔布置": "Y±对称种子 + 沿-Z LPattern两列",
    "脚板孔布置": "单种子 + 关于Front镜像",
}

READING_NOTES = [
    "明确标注：总长56；主体宽40、高30；主通孔Φ24 H7(+0.021/0)；分布圆Φ32、六处M4-6H螺纹深8、底孔Φ3.3深10；侧向孔4×Φ3.4、⌴4×Φ6深35；脚板孔2×Φ5.3、X向距端面8、沿深度孔距20、厚7；两侧孔排距15、列距16、距端面7；主体深36；技术要求去毛刺、未注倒角C1。",
    "主体截面：40×30 矩形四角切去约4×45°倒角；图纸没有直接标注C4，按清晰图面比例与上下/左右对称拟合得到4.0mm，归为“比例还原”；它并非C1，不把未注倒角C1套到这四个大角上。",
    "脚板：与主体同为沿Z的36深挤出体；中心厚7（Y±3.5），X从主体右侧面起伸出16到X=56处；脚板根部上下各一段1×45°过渡（对应未注倒角C1），前视图呈斜过渡、顶视图在X=40与41各有一条全深边线、A-A在X=40为剖切边界与X=41的可见脚板下表面边线吻合。",
    "主视图的六孔不是60°等分均布：位置为分布圆Φ32上的 0°、45°、135°、180°、225°、315°，即左右各一、上下对角各两；六孔圆心都在Φ32节圆上。M4孔轴线沿Z，开在朝前观察者的前端面Z=+18，螺纹有效深8，底孔圆柱深10。",
    "A-A为过下排侧孔轴线（Y=-7.5）的水平剖视，故主孔截线弦宽不是Φ24而是 2√(12²−7.5²)=18.735mm；据此确定主孔轴线在主体宽的对称中心X=20,Y=0，而不是把弦宽当孔径。",
    "侧向孔组：四组同轴阶梯孔在Y=±7.5、Z=+5和−11；先有4×Φ3.4贯穿（沿X），再有从主体右侧面X=+20向内深35的Φ6沉孔（孔底在X=-15）。A-A左端可见Φ3.4短直段约5mm后扩为Φ6，右壁全长Φ6；与左视图的Φ6/Φ3.4同心圆、右视图的4×Φ3.4孔口、标注⌴4×Φ6↧35一致。",
    "脚板孔轴线沿Y，贯穿脚板厚7；位置在X=48（相对孔轴线原点X=+28，距脚板端面8），Z=±10；顶视图两孔圆心位于深度中面两侧各10，孔规格2×Φ5.3。",
    "朝向约定：X=+方向为主视图右（脚板外伸侧），Y=+为上，Z=+为六螺纹孔所在的前端面方向；以主孔轴线与深度中面的交点作为原点。侧孔Z列位置由第一角投影两侧视图互校为+5/-11。",
    "材料、热处理、表面处理、公差等级（除Φ24 H7及M4-6H外）未指定；3D名义模型保留锐边，不建外观圆角。M4螺纹以底孔几何+装饰螺纹表达，不建真实螺旋牙型。",
    "v2建模策略（读图数值与v1完全一致）：六处M4底孔拆成一个水平种子+2孔圆周阵列、一个45°对角种子+4孔圆周阵列；两个阵列共用主孔Z轴。侧向孔种子在草图中以水平构造线对Y=±7.5做真实对称约束，随后用一个原生线性阵列沿−Z复制两列（含Φ3.4通孔与Φ6沉孔）；脚板两孔由单种子孔关于前视基准面镜像。外轮廓沿用v1的方程式联动。",
]

# ---------------------------------------------------------------------------
# named driving dimensions, created in this exact order in each sketch
# ---------------------------------------------------------------------------
DIM_NAMES = {
    "01_外轮廓草图": {
        "D1": "主体半高上边",
        "D2": "主体半高下边",
        "D3": "主体半宽左边",
        "D4": "主体半宽右边",
        "D5": "顶面右端半宽",
        "D6": "顶面左端半宽",
        "D7": "右上倒角下缘高",
        "D8": "右下倒角上缘高",
        "D9": "左上倒角下缘高",
        "D10": "左下倒角上缘高",
        "D11": "底面右端半宽",
        "D12": "底面左端半宽",
        "D13": "根部上起点高",
        "D14": "根部上起点X",
        "D15": "脚板上表面半厚",
        "D16": "脚板端面X",
        "D17": "脚板下表面半厚",
        "D18": "根部下起点X",
        "D19": "根部下起点高",
        "D20": "根部下外边X",
    },
    "03_主通孔草图": {"D1": "主孔径"},
    "06_侧向通孔种子草图": {
        "D1": "侧向对称轴长",
        "D2": "侧向底孔径",
        "D3": "侧向孔排距",
        "D4": "侧向孔列中心距",
    },
    "08_侧向沉孔种子草图": {
        "D1": "沉孔对称轴长",
        "D2": "沉孔径",
        "D3": "沉孔排距",
        "D4": "沉孔列中心距",
    },
    "11_水平M4底孔种子草图": {
        "D1": "水平底孔径",
        "D2": "节圆半径",
    },
    "14_对角M4底孔种子草图": {
        "D1": "对角底孔径",
        "D2": "对角孔X",
        "D3": "对角孔Y",
    },
    "17_脚板孔种子草图": {
        "D1": "脚板孔径",
        "D2": "脚板孔心X",
        "D3": "脚板孔心Z",
    },
}
FEATURE_DIM_NAMES = {
    "02_主体基体_长56_厚36": {"D1": "主体深度"},
    "定位面_前端Z正18": {"D1": "前端定位面距离"},
    "定位面_右端X正20": {"D1": "右端定位面距离"},
}

EXPECT_SIZE = [L_TOTAL, 2 * Y_BODY_HALF, DEPTH]
EXPECT_RADII = [
    BORE_D / 2.0, TAP_DRILL_D / 2.0, SIDE_SMALL_D / 2.0,
    SIDE_CB_D / 2.0, FOOT_HOLE_D / 2.0,
]
EXPECT_EQUATIONS = 23

# ---------------------------------------------------------------------------
# feature helpers
# ---------------------------------------------------------------------------
def _extrude_mid(doc, sketch_feat, depth_mm, name):
    doc.ClearSelection2(True)
    if not sketch_feat.Select2(False, 0):
        raise HelperError("无法选择轮廓草图: " + name)
    d = depth_mm * MM
    feat = doc.FeatureManager.FeatureExtrusion2(
        True, False, False, 6, 0, d, d,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False, True, True, True, 0, 0.0, False)
    if feat is None:
        raise HelperError("拉伸特征失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    return feat


def _cut_through_both(doc, sketch_feat, name):
    """草图中面两侧完全贯穿切除。"""
    doc.ClearSelection2(True)
    if not sketch_feat.Select2(False, 0):
        raise HelperError("无法选择切除草图: " + name)
    feat = doc.FeatureManager.FeatureCut4(
        False, False, False, 1, 1, 0.0, 0.0,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False, False,
        True, True, False, False, False,
        0, 0.0, False, False)
    if feat is None:
        raise HelperError("贯穿切除失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    return feat


def _cut_blind_from_positive_face(doc, sketch_feat, depth_mm, name):
    """草图在外侧端面/基准面上，向负法线方向（材料内）盲切 depth_mm。

    SolidWorks 2020 实测：Sd=True, T1=Blind(0), D1=深度，其余方向不翻转。
    前端面 Z=+18 的孔沿 −Z 切；右侧面 X=+20 的沉孔沿 −X 切。
    """
    doc.ClearSelection2(True)
    if not sketch_feat.Select2(False, 0):
        raise HelperError("无法选择盲切草图: " + name)
    feat = doc.FeatureManager.FeatureCut4(
        True, False, False, 0, 0, depth_mm * MM, 0.0,
        False, False, False, False, 0.0, 0.0,
        False, False, False, False, False,
        True, True, False, False, False,
        0, 0.0, False, False)
    if feat is None:
        raise HelperError("盲切失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    return feat


def _offset_plane(doc, ref_feature, dist_mm, name, log):
    """从标准基准面向其法线正方向偏移生成定位面（mm → m）。"""
    doc.ClearSelection2(True)
    before = {f.Name for f in features(doc) if f.GetTypeName2() == "RefPlane"}
    if not ref_feature.Select2(False, 0):
        raise HelperError("无法选择基准面以生成偏移面: " + name)
    rp = doc.FeatureManager.InsertRefPlane(8, dist_mm * MM, 0, 0, 0, 0)
    if rp is None:
        raise HelperError("偏移基准面生成失败: " + name)
    doc.ForceRebuild3(False)
    planes = [f for f in features(doc) if f.GetTypeName2() == "RefPlane"]
    new = [f for f in planes if f.Name not in before]
    if len(new) != 1:
        raise HelperError("偏移面数量异常: %s" % [f.Name for f in new])
    new[0].Name = name
    log("  定位面 %s @ +%s mm" % (name, dist_mm))
    return new[0]


def _d(s, name, res, expected, log=None):
    """断言尺寸创建前的初始读数与几何一致。"""
    if res is None:
        raise ConstraintError("尺寸创建失败: " + name)
    check_dim(res, expected, name)
    return res


def _feature(doc, name):
    for f in features(doc):
        if f.Name == name:
            return f
    raise HelperError("找不到特征: " + name)


def _make_z_axis(doc, top, right, name, log):
    """由 上视基准面(XZ) ∩ 右视基准面(YZ) 得主孔中心 Z 轴（原生参考轴）。"""
    doc.ClearSelection2(True)
    ok_top = top.Select2(False, 0)
    ok_right = right.Select2(True, 0)
    if not (ok_top and ok_right and doc.SelectionManager.GetSelectedObjectCount == 2):
        raise HelperError("Z轴基准面选择失败")
    before = {f.Name for f in features(doc) if f.GetTypeName2() == "RefAxis"}
    ok_axis = doc.InsertAxis2(True)
    doc.ForceRebuild3(False)
    new = [f for f in features(doc)
           if f.GetTypeName2() == "RefAxis" and f.Name not in before]
    if not ok_axis or len(new) != 1:
        raise HelperError("主孔中心Z轴创建失败: axis=%s new=%s" %
                          (ok_axis, [f.Name for f in new]))
    new[0].Name = name
    log("  参考轴 %s = 上视基准面 ∩ 右视基准面" % name)
    return new[0]


def _circular_pattern(doc, axis_feat, source_names, count, name, log):
    """绕主孔Z轴的原生 FeatureCircularPattern（等角、总角360°）。

    SW 2020 实测：方向轴以 Mark=1、被阵列特征以 Mark=4 选择；
    FeatureCircularPattern4 的 EqualSpacing=True 时 Spacing 传总角(rad)。
    """
    doc.ClearSelection2(True)
    if not axis_feat.Select2(False, 1):
        raise HelperError("圆周阵列方向轴选择失败: " + name)
    selected = 1
    for i, src in enumerate(source_names):
        sf = _feature(doc, src)
        if not sf.Select2(True, 4):
            raise HelperError("圆周阵列种子选择失败: %s / %s" % (name, src))
        selected += 1
    if doc.SelectionManager.GetSelectedObjectCount != selected:
        raise HelperError("圆周阵列选择计数异常: %s/%s" % (name, selected))
    feat = doc.FeatureManager.FeatureCircularPattern4(
        int(count), 2.0 * math.pi, False, axis_feat.Name,
        False,          # GeometryPattern=False → 按完整特征求解
        True,           # EqualSpacing=True，2π为总角
        False)
    if feat is None:
        raise HelperError("圆周阵列创建失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    doc.ForceRebuild3(False)
    err, warn = feat.GetErrorCode2()
    if err != 0 or warn:
        raise HelperError("圆周阵列报错: %s (%s,%s)" % (name, err, warn))
    log("  圆周阵列 %s: count=%d, 360°, 种子=%s, 轴=%s" %
        (name, count, ",".join(source_names), axis_feat.Name))
    return feat


def _linear_pattern_negative_z(doc, axis_feat, source_names, count, spacing_mm, name, log):
    """沿主孔Z轴的−Z方向做原生线性阵列（SW 2020 的 FlipDir1=True）。"""
    doc.ClearSelection2(True)
    if not axis_feat.Select2(False, 1):
        raise HelperError("线性阵列方向轴选择失败: " + name)
    selected = 1
    for src in source_names:
        sf = _feature(doc, src)
        if not sf.Select2(True, 4):
            raise HelperError("线性阵列种子选择失败: %s / %s" % (name, src))
        selected += 1
    if doc.SelectionManager.GetSelectedObjectCount != selected:
        raise HelperError("线性阵列选择计数异常: " + name)
    feat = doc.FeatureManager.FeatureLinearPattern5(
        int(count), spacing_mm * MM,   # Direction1：实例数（含种子）、间距
        1, 0.0,                        # Direction2不用
        True, False,                   # FlipDir1=True → 实际沿−Z
        "", "",                        # 无尺寸驱动方向名，由参考轴给出方向
        False,                         # GeometryPattern=False → 求解整个切除
        False,                         # VaryInstance=False
        False, False,                  # HasOffset1/2
        False, False,                  # CtrlByNum1/2
        False, False,                  # FromCentroid1/2
        False, False,                  # RevOffset1/2
        0.0, 0.0,                      # Offset1/2
        False, False)                  # D2PatternSeedOnly, SyncSubAssemblies
    if feat is None:
        raise HelperError("线性阵列创建失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    doc.ForceRebuild3(False)
    err, warn = feat.GetErrorCode2()
    if err != 0 or warn:
        raise HelperError("线性阵列报错: %s (%s,%s)" % (name, err, warn))
    log("  线性阵列 %s: count=%d, spacing=%g mm, 方向=−Z, 特征=%s" %
        (name, count, spacing_mm, ",".join(source_names)))
    return feat


def _mirror_features(doc, source_names, mirror_plane_feat, name, log):
    """原生镜像特征：源特征 Mark=1，镜像面 Mark=2，合并到同一实体。"""
    doc.ClearSelection2(True)
    for i, src in enumerate(source_names):
        sf = _feature(doc, src)
        if not sf.Select2(i > 0, 1):
            raise HelperError("镜像源特征选择失败: %s / %s" % (name, src))
    if not mirror_plane_feat.Select2(True, 2):
        raise HelperError("镜像面选择失败: " + name)
    if doc.SelectionManager.GetSelectedObjectCount != len(source_names) + 1:
        raise HelperError("镜像选择计数异常: " + name)
    feat = doc.FeatureManager.InsertMirrorFeature(False, False, True, False)
    if feat is None:
        raise HelperError("镜像特征创建失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    doc.ForceRebuild3(False)
    err, warn = feat.GetErrorCode2()
    if err != 0 or warn:
        raise HelperError("镜像特征报错: %s (%s,%s)" % (name, err, warn))
    log("  镜像特征 %s: %s 关于 %s" % (name, ",".join(source_names), mirror_plane_feat.Name))
    return feat


def _symmetric_two_row_seed(doc, plane, sketch_name, u_col, radius, row_pitch, log):
    """用于侧向孔的原生对称种子草图（仅两个圆，关于水平构造线上下对称）。

    草图局部坐标：右视基准面及从其偏移的平行面上 u=-Z、v=Y。
    两圆共用同一列 u_col（负值=在草图原点左侧；对应世界Z正方向），
    上下圆心由 sgSYMMETRIC(上圆心,下圆心,水平中心线) 产生；修改排距时上下等量随动。
    尺寸创建顺序固定为 D1 轴长、D2 直径、D3 排距、D4 列中心距。
    """
    s = Sketch(doc, plane, sketch_name)
    ax = s.centerline(0.0, 0.0, SYM_AXIS_LEN, 0.0)
    s.anchor_to_origin(ax["start"], "对称中心线经过草图原点")
    s.add_relation([ax["seg"]], "sgHORIZONTAL", "对称中心线沿u轴（Y=0）")
    _d(s, "对称轴长", s.dim_entity(ax["seg"], "len", (6.0, 1.5), SYM_AXIS_LEN), SYM_AXIS_LEN)
    c_top = s.circle(u_col, row_pitch / 2.0, radius)
    c_bot = s.circle(u_col, -row_pitch / 2.0, radius)
    s.add_relation([c_top["seg"], c_bot["seg"]], "sgSAMELENGTH", "上下两排种子孔等径")
    s.add_relation([c_top["center"], c_bot["center"], ax["seg"]], "sgSYMMETRIC", "两排种子孔关于Y=0对称")
    _d(s, "直径", s.dim_entity(c_top["seg"], "d", (u_col - 3.5, row_pitch / 2.0 + 3.0), 2.0 * radius), 2.0 * radius)
    _d(s, "排距", s.dim_points(c_top["center"], c_bot["center"], "v",
                                (u_col - 3.5, 0.0), row_pitch), row_pitch)
    _d(s, "列中心距", s.dim_origin(c_top["center"], "h",
                                     (u_col - 5.0, row_pitch / 2.0), abs(u_col)), abs(u_col))
    s.require_defined(sketch_name)
    sk = s.finish()
    sk.Name = sketch_name
    log("  %s ok: 上下对称种子 2圆, D=%.2f, 排距=%.2f, u_col=%.2f" %
        (sketch_name, 2.0 * radius, row_pitch, u_col))
    return sk


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def build(doc, planes, log):
    front, top, right = planes[0], planes[1], planes[2]
    if abs(L_TOTAL - 56.0) > 1e-9:
        raise ConstraintError("总长尺寸链不闭合")
    log("  build with nominal: body=%gx%g depth=%g footT=%g tipX=%g" %
        (2 * X_BODY_HALF, 2 * Y_BODY_HALF, DEPTH, 2 * Y_FOOT_HALF, X_TIP))

    # ================= 01 外轮廓（前视基准面 XY；中面拉伸） =================
    s = Sketch(doc, front, "01_外轮廓草图")
    # Upper half, clockwise starting at the top-left corner of the flat.
    l0 = s.line(-X_TOP, Y_BODY_HALF, X_TOP, Y_BODY_HALF)
    l1 = s.line(X_TOP, Y_BODY_HALF, X_BODY_HALF, Y_CHAMFER)
    l2 = s.line(X_BODY_HALF, Y_CHAMFER, X_BODY_HALF, Y_ROOT_START)
    l3 = s.line(X_BODY_HALF, Y_ROOT_START, X_ROOT_START, Y_FOOT_HALF)
    l4 = s.line(X_ROOT_START, Y_FOOT_HALF, X_TIP, Y_FOOT_HALF)
    l5 = s.line(X_TIP, Y_FOOT_HALF, X_TIP, -Y_FOOT_HALF)
    l6 = s.line(X_TIP, -Y_FOOT_HALF, X_ROOT_START, -Y_FOOT_HALF)
    l7 = s.line(X_ROOT_START, -Y_FOOT_HALF, X_BODY_HALF, -Y_ROOT_START)
    l8 = s.line(X_BODY_HALF, -Y_ROOT_START, X_BODY_HALF, -Y_CHAMFER)
    l9 = s.line(X_BODY_HALF, -Y_CHAMFER, X_TOP, -Y_BODY_HALF)
    l10 = s.line(X_TOP, -Y_BODY_HALF, -X_TOP, -Y_BODY_HALF)
    l11 = s.line(-X_TOP, -Y_BODY_HALF, -X_BODY_HALF, -Y_CHAMFER)
    l12 = s.line(-X_BODY_HALF, -Y_CHAMFER, -X_BODY_HALF, Y_CHAMFER)
    l13 = s.line(-X_BODY_HALF, Y_CHAMFER, -X_TOP, Y_BODY_HALF)

    for ln, nm in ((l0, "顶面水平"), (l4, "脚板上表面水平"), (l6, "脚板下表面水平"),
                   (l10, "底面水平")):
        s.add_relation([ln["seg"]], "sgHORIZONTAL", nm)
    for ln, nm in ((l2, "右上外侧面竖直"), (l5, "脚板右端面竖直"),
                   (l8, "右下外侧面竖直"), (l12, "左侧外侧面竖直")):
        s.add_relation([ln["seg"]], "sgVERTICAL", nm)

    P0 = l0["start"]
    P1 = l0["end"]
    P2 = l1["end"]
    P3 = l2["end"]
    P4 = l3["end"]
    P5 = l4["end"]
    P6 = l5["end"]
    P7 = l6["end"]
    P8 = l7["end"]
    P9 = l8["end"]
    P10 = l9["end"]
    P11 = l10["end"]
    P12 = l11["end"]
    P13 = l12["end"]

    # Creation order = D1..D20.  Each is an absolute coordinate distance from origin.
    _d(s, "主体半高上边", s.dim_origin(P0, "v", (-22.0, 15.0), Y_BODY_HALF, "P0v"), Y_BODY_HALF)
    _d(s, "主体半高下边", s.dim_origin(P10, "v", (-24.0, -15.0), Y_BODY_HALF, "P10v"), Y_BODY_HALF)
    _d(s, "主体半宽左边", s.dim_origin(P13, "h", (-20.0, 18.0), X_BODY_HALF, "P13h"), X_BODY_HALF)
    _d(s, "主体半宽右边", s.dim_origin(P2, "h", (22.0, 17.5), X_BODY_HALF, "P2h"), X_BODY_HALF)
    _d(s, "顶面右端半宽", s.dim_origin(P1, "h", (16.0, 19.0), X_TOP, "P1h"), X_TOP)
    _d(s, "顶面左端半宽", s.dim_origin(P0, "h", (-16.0, 19.0), X_TOP, "P0h"), X_TOP)
    _d(s, "右上倒角下缘高", s.dim_origin(P2, "v", (25.0, 11.0), Y_CHAMFER, "P2v"), Y_CHAMFER)
    _d(s, "右下倒角上缘高", s.dim_origin(P9, "v", (25.0, -11.0), Y_CHAMFER, "P9v"), Y_CHAMFER)
    _d(s, "左上倒角下缘高", s.dim_origin(P13, "v", (-24.0, 11.0), Y_CHAMFER, "P13v"), Y_CHAMFER)
    _d(s, "左下倒角上缘高", s.dim_origin(P12, "v", (-24.0, -11.0), Y_CHAMFER, "P12v"), Y_CHAMFER)
    _d(s, "底面右端半宽", s.dim_origin(P10, "h", (16.0, -19.0), X_TOP, "P10h"), X_TOP)
    _d(s, "底面左端半宽", s.dim_origin(P11, "h", (-16.0, -19.0), X_TOP, "P11h"), X_TOP)
    _d(s, "根部上起点高", s.dim_origin(P3, "v", (17.0, 4.5), Y_ROOT_START, "P3v"), Y_ROOT_START)
    _d(s, "根部上起点X", s.dim_origin(P4, "h", (21.0, 6.5), X_ROOT_START, "P4h"), X_ROOT_START)
    _d(s, "脚板上表面半厚", s.dim_origin(P4, "v", (30.0, 5.2), Y_FOOT_HALF, "P4v"), Y_FOOT_HALF)
    _d(s, "脚板端面X", s.dim_origin(P5, "h", (36.0, 9.0), X_TIP, "P5h"), X_TIP)
    _d(s, "脚板下表面半厚", s.dim_origin(P6, "v", (30.0, -5.2), Y_FOOT_HALF, "P6v"), Y_FOOT_HALF)
    _d(s, "根部下起点X", s.dim_origin(P7, "h", (21.0, -6.5), X_ROOT_START, "P7h"), X_ROOT_START)
    _d(s, "根部下起点高", s.dim_origin(P8, "v", (17.0, -4.5), Y_ROOT_START, "P8v"), Y_ROOT_START)
    _d(s, "根部下外边X", s.dim_origin(P8, "h", (20.0, -16.5), X_BODY_HALF, "P8h"), X_BODY_HALF)

    s.require_defined("01_外轮廓草图")
    prof = s.finish()
    prof.Name = "01_外轮廓草图"
    log("  01_外轮廓草图 ok; status=3; dims=%s" % (
        sorted((k, round(v.GetSystemValue2("") / MM, 4))
               for k, v in dims_of_sketch(doc, "01_外轮廓草图").items()),))
    _extrude_mid(doc, prof, DEPTH, "02_主体基体_长56_厚36")
    doc.ForceRebuild3(False)
    box = pdoc(doc).GetPartBox(True)
    log("  02_主体基体 bbox mm=%s" % [round(x * 1000, 3) for x in box])

    # Offset positioning planes (used by the blind cuts).
    front_face_plane = _offset_plane(doc, front, DEPTH / 2.0, "定位面_前端Z正18", log)
    right_face_plane = _offset_plane(doc, right, X_BODY_HALF, "定位面_右端X正20", log)

    # ================= 03/04 主通孔 Φ24 =================
    s = Sketch(doc, front, "03_主通孔草图")
    c_bore = s.circle(0.0, 0.0, BORE_D / 2.0)
    s.anchor_to_origin(c_bore["center"], "主孔圆心在原点（孔轴线）")
    _d(s, "主孔径", s.dim_entity(c_bore["seg"], "d", (14.5, 13.0), BORE_D), BORE_D)
    s.require_defined("03_主通孔草图")
    sk = s.finish()
    sk.Name = "03_主通孔草图"
    _cut_through_both(doc, sk, "04_主通孔_Φ24H7_贯穿")
    doc.ForceRebuild3(False)
    log("  03/04 主通孔 ok")

    # ================= 05 原生参考轴：所有圆周/线性阵列的共同方向 =================
    pcd_axis = _make_z_axis(doc, top, right, "05_参考轴_主孔中心Z", log)

    # ================= 06–10 侧向阶梯孔：上下对称种子 → 沿−Z阵列两列 =================
    # 右视基准面（YZ）草图坐标 u=-Z、v=Y。种子列取世界Z=+5 → u=-5。
    sk = _symmetric_two_row_seed(
        doc, right, "06_侧向通孔种子草图",
        SIDE_COL_U_A, SIDE_SMALL_R, SIDE_ROW_PITCH, log)
    _cut_through_both(doc, sk, "07_侧向通孔种子_上下两孔")
    doc.ForceRebuild3(False)
    log("  07 侧向通孔种子: 2×Φ3.4@Z+5, Y±7.5（关于Y=0对称）")

    # 同一对孔位上的Φ6深35沉孔从右端面X=+20切入；草图的排距/列位置与通孔种子共用方程。
    sk = _symmetric_two_row_seed(
        doc, right_face_plane, "08_侧向沉孔种子草图",
        SIDE_COL_U_A, SIDE_CB_D / 2.0, SIDE_ROW_PITCH, log)
    _cut_blind_from_positive_face(doc, sk, SIDE_CB_DEPTH, "09_侧向沉孔种子_上下两孔")
    doc.ForceRebuild3(False)
    log("  09 侧向沉孔种子: 2×Φ6深35@X+20→Z+5, Y±7.5")

    _linear_pattern_negative_z(
        doc, pcd_axis,
        ["07_侧向通孔种子_上下两孔", "09_侧向沉孔种子_上下两孔"],
        2, SIDE_COL_SPACING, "10_线性阵列_侧向阶梯孔_两列", log)
    log("  10 侧向孔完成: 2种子×2列 = 4组Φ3.4/Φ6阶梯孔")

    # ================= 11–13 前端水平 M4 底孔：1 种子 → 圆周阵列 2 孔 =================
    r_tap = TAP_DRILL_D / 2.0
    s = Sketch(doc, front_face_plane, "11_水平M4底孔种子草图")
    c_h = s.circle(R_PCD, 0.0, r_tap)                 # 0°，左右对称轴上的种子
    s.origin_relation(c_h["center"], "sgHORIZPOINTS", "水平种子孔心在主孔水平中心线上")
    _d(s, "水平底孔径", s.dim_entity(c_h["seg"], "d", (18.7, 2.3), TAP_DRILL_D), TAP_DRILL_D)
    _d(s, "节圆半径", s.dim_origin(c_h["center"], "h", (18.5, -3.5), R_PCD), R_PCD)
    s.require_defined("11_水平M4底孔种子草图")
    sk = s.finish()
    sk.Name = "11_水平M4底孔种子草图"
    _cut_blind_from_positive_face(doc, sk, TAP_DRILL_DEPTH, "12_水平M4底孔种子_Φ3.3深10")
    doc.ForceRebuild3(False)
    _circular_pattern(doc, pcd_axis, ["12_水平M4底孔种子_Φ3.3深10"],
                      2, "13_圆周阵列_水平两孔", log)

    # ================= 14–16 前端对角 M4 底孔：1 种子 → 圆周阵列 4 孔 =================
    s = Sketch(doc, front_face_plane, "14_对角M4底孔种子草图")
    c_d = s.circle(Q_PCD, Q_PCD, r_tap)               # +45°种子；X/Y由方程随节圆半径
    _d(s, "对角底孔径", s.dim_entity(c_d["seg"], "d", (13.8, 13.3), TAP_DRILL_D), TAP_DRILL_D)
    _d(s, "对角孔X", s.dim_origin(c_d["center"], "h", (12.5, 14.8), Q_PCD), Q_PCD)
    _d(s, "对角孔Y", s.dim_origin(c_d["center"], "v", (16.0, 11.3), Q_PCD), Q_PCD)
    s.require_defined("14_对角M4底孔种子草图")
    sk = s.finish()
    sk.Name = "14_对角M4底孔种子草图"
    _cut_blind_from_positive_face(doc, sk, TAP_DRILL_DEPTH, "15_对角M4底孔种子_Φ3.3深10")
    doc.ForceRebuild3(False)
    _circular_pattern(doc, pcd_axis, ["15_对角M4底孔种子_Φ3.3深10"],
                      4, "16_圆周阵列_对角四孔", log)
    log("  13/16 M4孔完成: 水平种子×2 + 对角种子×4 = 6×Φ3.3深10")

    # ================= 17–19 脚板孔：1 种子 → 关于Front基准面镜像 =================
    # 上视基准面草图坐标 u=X、v=-Z；取世界Z=+10 → v=-10为种子。
    s = Sketch(doc, top, "17_脚板孔种子草图")
    c_f = s.circle(FOOT_HOLE_X, -FOOT_HOLE_Z, FOOT_HOLE_R)   # world Z=+10
    _d(s, "脚板孔径", s.dim_entity(c_f["seg"], "d", (34.5, -12.0), FOOT_HOLE_D), FOOT_HOLE_D)
    _d(s, "脚板孔心X", s.dim_origin(c_f["center"], "h", (28.0, -15.0), FOOT_HOLE_X), FOOT_HOLE_X)
    _d(s, "脚板孔心Z", s.dim_origin(c_f["center"], "v", (23.5, -10.0), FOOT_HOLE_Z), FOOT_HOLE_Z)
    s.require_defined("17_脚板孔种子草图")
    sk = s.finish()
    sk.Name = "17_脚板孔种子草图"
    _cut_through_both(doc, sk, "18_脚板孔种子_Φ5.3贯穿")
    doc.ForceRebuild3(False)
    _mirror_features(doc, ["18_脚板孔种子_Φ5.3贯穿"],
                     _feature(doc, "前视基准面"),
                     "19_镜向_脚板两孔_关于Front", log)
    log("  17–19 脚板孔完成: 单种子Φ5.3@Z+10 关于Front镜像至Z-10")

    # Non-geometric M4 thread annotations + documentation properties.
    _try_add_cosmetic_threads(doc, log)
    _write_custom_properties(doc)
    _hide_reference_geometry(doc, log)
    doc.ForceRebuild3(False)


# ---------------------------------------------------------------------------
# optional cosmetic M4×0.7-6H threads on the six blind pilot holes
# ---------------------------------------------------------------------------
def _hide_reference_geometry(doc, log):
    """隐藏两块辅助定位面和阵列参考轴，避免它们进入交付预览。"""
    names = ("定位面_前端Z正18", "定位面_右端X正20", "05_参考轴_主孔中心Z")
    doc.ClearSelection2(True)
    picked = 0
    for f in features(doc):
        if f.GetTypeName2() in ("RefPlane", "RefAxis") and f.Name in names:
            if f.Select2(True, 0):
                picked += 1
    if picked == len(names):
        doc.BlankRefGeom()
        log("  hidden auxiliary reference geometry: %d" % picked)
    else:
        log("  WARNING: auxiliary reference geometry selected %d / %d" % (picked, len(names)))
    doc.ClearSelection2(True)


def _try_add_cosmetic_threads(doc, log):
    """仅装饰螺纹（不改变实体体积/面半径）；失败不回滚实体，日志留痕。"""
    targets = [(R_PCD, 0.0), (Q_PCD, Q_PCD), (-Q_PCD, Q_PCD),
               (-R_PCD, 0.0), (-Q_PCD, -Q_PCD), (Q_PCD, -Q_PCD)]
    created = []
    for idx, (tx, ty) in enumerate(targets, 1):
        try:
            body = wrap(pdoc(doc).GetBodies2(0, True)[0], _mod.IBody2)
            target_edge = None
            for f0 in (body.GetFaces() or []):
                face = wrap(f0, _mod.IFace2)
                surf = wrap(face.GetSurface(), _mod.ISurface)
                if not surf.IsCylinder():
                    continue
                cp = surf.CylinderParams
                if (abs(cp[6] / MM - TAP_DRILL_D / 2.0) > 0.01
                        or abs(cp[0] / MM - tx) > 0.02
                        or abs(cp[1] / MM - ty) > 0.02
                        or abs(abs(cp[5]) - 1.0) > 1e-6):
                    continue
                for e0 in (face.GetEdges() or []):
                    try:
                        curve = wrap(wrap(e0, _mod.IEdge).GetCurve(), _mod.ICurve)
                        if not curve.IsCircle():
                            continue
                        cc = curve.CircleParams
                        if (abs(cc[6] / MM - TAP_DRILL_D / 2.0) < 0.02
                                and abs(cc[2] / MM - DEPTH / 2.0) < 0.03
                                and abs(cc[0] / MM - tx) < 0.03
                                and abs(cc[1] / MM - ty) < 0.03):
                            target_edge = e0
                            break
                    except Exception:
                        continue
                if target_edge is not None:
                    break
            if target_edge is None:
                log("  cosmetic thread skipped: mouth edge not found at (%.3f,%.3f)" % (tx, ty))
                continue
            doc.ClearSelection2(True)
            ok_sel = wrap(target_edge, _mod.IEntity).Select2(False, 0)
            if not ok_sel:
                log("  cosmetic thread skipped: edge not selectable at (%.3f,%.3f)" % (tx, ty))
                continue
            feat = doc.FeatureManager.InsertCosmeticThread3(
                8, "Tapped Hole", "M4x0.7", TAP_NOMINAL_D * MM, 2,
                TAP_THREAD_DEPTH * MM, "M4-6H 螺纹深8")
            if feat is None:
                log("  cosmetic thread skipped: InsertCosmeticThread3 returned None at (%.3f,%.3f)" % (tx, ty))
                continue
            feat = wrap(feat, _mod.IFeature)
            nm = "M4x0.7-6H装饰螺纹_%02d_深8" % idx
            feat.Name = nm
            created.append(nm)
            log("  cosmetic thread added: %s (M4x0.7-6H, depth 8, cosmetic only)" % nm)
            doc.ForceRebuild3(False)
        except Exception as exc:
            log("  cosmetic thread skipped at index %d: %r" % (idx, exc))
    log("  cosmetic threads created: %d / 6" % len(created))
    return created


def _write_custom_properties(doc):
    try:
        mgr = doc.Extension.CustomPropertyManager("")
        for name, value in (
            ("图纸零件名", "轴承夹座（图纸未命名，按结构与用途命名）"),
            ("螺纹孔", "6×M4-6H 深8；底孔Φ3.3深10；M4×0.7粗牙；装饰螺纹不建螺旋牙型"),
            ("主通孔", "Φ24 H7(+0.021/0) 完全贯穿"),
            ("侧向孔", "4×Φ3.4通孔 + ⌴4×Φ6深35（从右侧面X=+20向-X加工）"),
            ("脚板孔", "2×Φ5.3沿Y贯穿脚板厚7；距右脚板端面8；Z=±10"),
            ("参数化结构", "v2：水平M4种子→2孔CirPattern；对角M4种子→4孔CirPattern；侧向Y±对称种子→两列LPattern（通孔/沉孔共用）；脚板单种子→Front镜像"),
            ("读图口径", "第一角投影；原点在主孔轴线的深度中面；+Z指向六螺纹孔前端面"),
            ("材料", "未指定"),
        ):
            mgr.Add3(name, 30, value, 2)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# equations: one master coordinate drives mirror/derived coordinates; hole
# patterns follow their pitch/radius masters.
# ---------------------------------------------------------------------------
def add_equations(doc, log):
    o = dims_of_sketch(doc, "01_外轮廓草图")
    sp = dims_of_sketch(doc, "06_侧向通孔种子草图")
    cb = dims_of_sketch(doc, "08_侧向沉孔种子草图")
    hm = dims_of_sketch(doc, "11_水平M4底孔种子草图")
    dg = dims_of_sketch(doc, "14_对角M4底孔种子草图")
    fh = dims_of_sketch(doc, "17_脚板孔种子草图")
    body = dims_of_feature(doc, "02_主体基体_长56_厚36")
    fp = dims_of_feature(doc, "定位面_前端Z正18")
    rp = dims_of_feature(doc, "定位面_右端X正20")
    eq = doc.GetEquationMgr()

    def q(key):
        return '"%s"' % key.FullName

    sqrt_half = math.sqrt(0.5)
    equations = [
        # 01 外轮廓：14个从动坐标（下/左/倒角=镜像或导出）；保留6个轮廓主参数
        (o["主体半高下边"], q(o["主体半高上边"])),
        (o["主体半宽左边"], q(o["主体半宽右边"])),
        (o["顶面左端半宽"], q(o["顶面右端半宽"])),
        (o["右上倒角下缘高"], "%s - %s + %s" % (q(o["主体半高上边"]), q(o["主体半宽右边"]), q(o["顶面右端半宽"]))),
        (o["右下倒角上缘高"], q(o["右上倒角下缘高"])),
        (o["左上倒角下缘高"], q(o["右上倒角下缘高"])),
        (o["左下倒角上缘高"], q(o["右上倒角下缘高"])),
        (o["底面右端半宽"], q(o["顶面右端半宽"])),
        (o["底面左端半宽"], q(o["顶面右端半宽"])),
        (o["根部上起点X"], "%s + %s - %s" % (q(o["主体半宽右边"]), q(o["根部上起点高"]), q(o["脚板上表面半厚"]))),
        (o["脚板下表面半厚"], q(o["脚板上表面半厚"])),
        (o["根部下起点X"], q(o["根部上起点X"])),
        (o["根部下起点高"], q(o["根部上起点高"])),
        (o["根部下外边X"], q(o["主体半宽右边"])),
        # 辅助定位面随主体：前端面=后/前对称中面+DEPTH/2；右端面=轮廓主体半宽
        (fp["前端定位面距离"], "%s / 2" % q(body["主体深度"])),
        (rp["右端定位面距离"], q(o["主体半宽右边"])),
        # 侧向沉孔种子与通孔种子的对称轴长、排距Y、列中心Z位置保持一致
        (cb["沉孔对称轴长"], q(sp["侧向对称轴长"])),
        (cb["沉孔排距"], q(sp["侧向孔排距"])),
        (cb["沉孔列中心距"], q(sp["侧向孔列中心距"])),
        # 对角M4种子：直径与水平种子一致；X=Y=(节圆半径)*√0.5
        (dg["对角底孔径"], q(hm["水平底孔径"])),
        (dg["对角孔X"], "%s * %.16f" % (q(hm["节圆半径"]), sqrt_half)),
        (dg["对角孔Y"], "%s * %.16f" % (q(hm["节圆半径"]), sqrt_half)),
        # 脚板种子孔心距脚板端面保持8 → 两镜像孔同时随端面移动
        (fh["脚板孔心X"], '%s - 8' % q(o["脚板端面X"])),
    ]
    for lhs, rhs in equations:
        idx = eq.Add(-1, '"%s" = %s' % (lhs.FullName, rhs))
        if idx is None or int(idx) < 0:
            raise ConstraintError("方程式添加失败: %s = %s" % (lhs.FullName, rhs))
        log("  equation %d: %s = %s" % (int(idx), lhs.FullName.split("@")[0], rhs))
    if eq.GetCount() != EXPECT_EQUATIONS:
        raise ConstraintError("方程式数量 %s != %s" % (eq.GetCount(), EXPECT_EQUATIONS))
    doc.ForceRebuild3(False)

    def val(sk, nm):
        return dims_of_sketch(doc, sk)[nm].GetSystemValue2("") / MM

    expected = [
        ("01_外轮廓草图", "右上倒角下缘高", Y_CHAMFER),
        ("01_外轮廓草图", "根部上起点X", X_ROOT_START),
        ("01_外轮廓草图", "根部下起点X", X_ROOT_START),
        ("01_外轮廓草图", "脚板下表面半厚", Y_FOOT_HALF),
        ("02_主体基体_长56_厚36", "主体深度", DEPTH),
        ("定位面_前端Z正18", "前端定位面距离", DEPTH / 2.0),
        ("定位面_右端X正20", "右端定位面距离", X_BODY_HALF),
        ("08_侧向沉孔种子草图", "沉孔排距", SIDE_ROW_PITCH),
        ("08_侧向沉孔种子草图", "沉孔列中心距", abs(SIDE_COL_U_A)),
        ("14_对角M4底孔种子草图", "对角孔X", Q_PCD),
        ("14_对角M4底孔种子草图", "对角孔Y", Q_PCD),
        ("17_脚板孔种子草图", "脚板孔心X", FOOT_HOLE_X),
    ]
    for sk, nm, exp in expected:
        if sk in FEATURE_DIM_NAMES:
            got = dims_of_feature(doc, sk)[nm].GetSystemValue2("") / MM
        else:
            got = val(sk, nm)
        if abs(got - exp) > 1e-4:
            raise ConstraintError("方程式未生效或驱动值错误: %s.%s=%.6f exp %.6f" % (sk, nm, got, exp))


# ---------------------------------------------------------------------------
# in-memory parametric linkage tests; the deliverable is never modified on disk
# ---------------------------------------------------------------------------
PARAM_PHASES = [
    {
        "title": "外形主参数：半宽+2、半高+2、顶面半宽+2、脚板端部+2（倒角、根部、脚板孔X、右定位面随动）",
        "changes": [
            ("01_外轮廓草图", "主体半宽右边", 22.0),
            ("01_外轮廓草图", "主体半高上边", 17.0),
            ("01_外轮廓草图", "顶面右端半宽", 18.0),
            ("01_外轮廓草图", "脚板端面X", 38.0),
        ],
        "expect_bbox": [[-22.0, -17.0, -18.0], [38.0, 17.0, 18.0]],
        "expect_dims": [
            ("01_外轮廓草图", "右上倒角下缘高", 13.0),
            ("01_外轮廓草图", "根部上起点X", 23.0),
            ("01_外轮廓草图", "根部下起点X", 23.0),
            ("01_外轮廓草图", "底面右端半宽", 18.0),
            ("定位面_右端X正20", "右端定位面距离", 22.0),
            ("17_脚板孔种子草图", "脚板孔心X", 30.0),
        ],
    },
    {
        "title": "深度/脚板局部（承接1）：主体深度36→40、脚板半厚3.5→4.5、根部起点高4.5→6（前定位面随深度）",
        "changes": [
            ("02_主体基体_长56_厚36", "主体深度", 40.0),
            ("01_外轮廓草图", "脚板上表面半厚", 4.5),
            ("01_外轮廓草图", "根部上起点高", 6.0),
        ],
        "expect_bbox": [[-22.0, -17.0, -20.0], [38.0, 17.0, 20.0]],
        "expect_dims": [
            ("02_主体基体_长56_厚36", "主体深度", 40.0),
            ("定位面_前端Z正18", "前端定位面距离", 20.0),
            ("01_外轮廓草图", "根部上起点X", 23.5),
            ("01_外轮廓草图", "根部下起点X", 23.5),
            ("01_外轮廓草图", "脚板下表面半厚", 4.5),
            ("01_外轮廓草图", "根部下起点高", 6.0),
        ],
    },
    {
        "title": "孔系主参数（承接2）：主孔Φ24→26、M4节圆半径16→18、水平底孔Φ3.3→3.5、脚板孔径Φ5.3→6.0",
        "changes": [
            ("03_主通孔草图", "主孔径", 26.0),
            ("11_水平M4底孔种子草图", "节圆半径", 18.0),
            ("11_水平M4底孔种子草图", "水平底孔径", 3.5),
            ("17_脚板孔种子草图", "脚板孔径", 6.0),
        ],
        "expect_bbox": [[-22.0, -17.0, -20.0], [38.0, 17.0, 20.0]],
        "expect_dims": [
            ("03_主通孔草图", "主孔径", 26.0),
            ("11_水平M4底孔种子草图", "节圆半径", 18.0),
            ("11_水平M4底孔种子草图", "水平底孔径", 3.5),
            ("14_对角M4底孔种子草图", "对角底孔径", 3.5),
            ("14_对角M4底孔种子草图", "对角孔X", 18.0 * math.sqrt(0.5)),
            ("14_对角M4底孔种子草图", "对角孔Y", 18.0 * math.sqrt(0.5)),
            ("17_脚板孔种子草图", "脚板孔径", 6.0),
        ],
    },
    {
        "title": "对称/阵列种子（承接3）：侧孔排距15→18、列中心5→6、通孔径3.4→3.8、沉孔径6→6.4；沉孔种子与两列线性阵列随动",
        "changes": [
            ("06_侧向通孔种子草图", "侧向孔排距", 18.0),
            ("06_侧向通孔种子草图", "侧向孔列中心距", 6.0),
            ("06_侧向通孔种子草图", "侧向底孔径", 3.8),
            ("08_侧向沉孔种子草图", "沉孔径", 6.4),
        ],
        "expect_bbox": [[-22.0, -17.0, -20.0], [38.0, 17.0, 20.0]],
        "expect_dims": [
            ("06_侧向通孔种子草图", "侧向底孔径", 3.8),
            ("06_侧向通孔种子草图", "侧向孔排距", 18.0),
            ("06_侧向通孔种子草图", "侧向孔列中心距", 6.0),
            ("08_侧向沉孔种子草图", "沉孔径", 6.4),
            ("08_侧向沉孔种子草图", "沉孔排距", 18.0),
            ("08_侧向沉孔种子草图", "沉孔列中心距", 6.0),
            ("08_侧向沉孔种子草图", "沉孔对称轴长", 12.0),
        ],
    },
]
