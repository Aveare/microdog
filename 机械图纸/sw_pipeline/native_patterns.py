# -*- coding: utf-8 -*-
"""可复用的原生阵列／镜像辅助（SolidWorks 2020 SP0，Python + pywin32 实测）。

来源：轴承夹座 v2（part_bearing_clamp.py）中实际跑通的调用序列。
该模块只封装特征管理器交互，不依赖任何零件的常量、草图或命名。

已验证范围：
  * add_reference_axis：两基准面求交建 RefAxis；Z 轴 = 上视基准面 ∩ 右视基准面。
  * circular_pattern：FeatureCircularPattern4；方向轴 Mark=1、被阵列特征 Mark=4；
    EqualSpacing=True 时 Spacing 传总角度(rad)，GeometryPattern=False。
  * linear_pattern：FeatureLinearPattern5；方向参考轴 Mark=1、特征 Mark=4；
    可一次传多个源特征；SW2020 沿 −Z 复制须 direction_flip=True，DName1=""。
  * mirror_features：InsertMirrorFeature(False, False, merge, False)；
    源特征 Mark=1、镜像基准面 Mark=2；GeometryPattern=False。

注意事项：
  * 传进来的 plane/axis/source 名称必须是文档当前真实特征名（先重命名再调用）。
  * 每个函数最后都用 Feature.GetErrorCode2() 检查 (error==0, warning==False)；不要只看返回非空。
  * SolidWorks 可能把不同参数配置下相交的孔圆柱面从两片合并为一片（或反之）；
    复核参数化结果时按半径/包围盒/实际覆盖范围断言，别把名义状态的面片数写死为通用不变量。
  * 更多踩坑与验证方法见同目录《经验_原生阵列与对称.md》。
"""
import math

from sw_helpers import MM, HelperError, features, wrap, _mod


def feature(doc, name):
    """按名称取当前文档顶层特征；找不到即报错，避免静默选错。"""
    for f in features(doc):
        if f.Name == name:
            return f
    raise HelperError("找不到特征: " + name)


def _selected_count(doc):
    return doc.SelectionManager.GetSelectedObjectCount


def add_reference_axis(doc, plane_a, plane_b, name, log=print):
    """由两个基准面求交创建参考轴（测试：Top+Right → Z 轴）。

    注意：Front+Right 的交线是 Y 轴，不是 Z 轴；选错轴可能仍返回特征并“成功”建出
    部分甚至重复实例，所以必须再由圆柱面位置或体积变化验证。
    """
    doc.ClearSelection2(True)
    if not plane_a.Select2(False, 0):
        raise HelperError("参考轴基准面A选择失败")
    if not plane_b.Select2(True, 0):
        raise HelperError("参考轴基准面B选择失败")
    if _selected_count(doc) != 2:
        raise HelperError("参考轴需要恰好选中两个基准面")
    before = {f.Name for f in features(doc) if f.GetTypeName2() == "RefAxis"}
    ok = doc.InsertAxis2(True)       # IModelDoc2.InsertAxis2；返回 bool，不直接返回特征
    doc.ForceRebuild3(False)
    new = [f for f in features(doc)
           if f.GetTypeName2() == "RefAxis" and f.Name not in before]
    if not ok or len(new) != 1:
        raise HelperError("参考轴创建失败: ok=%s new=%s" % (ok, [f.Name for f in new]))
    new[0].Name = name
    log("  参考轴 %s 创建成功" % name)
    return new[0]


def circular_pattern(doc, axis_feat, source_names, count, total_angle_deg, name,
                     geometry_pattern=False, log=print):
    """绕参考轴的原生等角圆周阵列（SolidWorks 2020：FeatureCircularPattern4）。

    count 含原始种子；total_angle_deg=360 表示完整一圈均布。
    例：每90°一个的4实例；每180°一个的2实例。
    """
    count = int(count)
    if count < 2:
        raise HelperError("圆周阵列实例数必须>=2（含原始种子）")
    doc.ClearSelection2(True)
    if not axis_feat.Select2(False, 1):          # 方向：Mark=1
        raise HelperError("圆周阵列方向轴选择失败: " + name)
    for src in source_names:
        if not feature(doc, src).Select2(True, 4):  # 被阵列特征：Mark=4
            raise HelperError("圆周阵列种子选择失败: %s / %s" % (name, src))
    if _selected_count(doc) != len(source_names) + 1:
        raise HelperError("圆周阵列选择计数异常: " + name)
    feat = doc.FeatureManager.FeatureCircularPattern4(
        count, math.radians(float(total_angle_deg)), False, axis_feat.Name,
        bool(geometry_pattern), True, False)
    if feat is None:
        raise HelperError("圆周阵列创建失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    doc.ForceRebuild3(False)
    err, warn = feat.GetErrorCode2()
    if err != 0 or warn:
        raise HelperError("圆周阵列报错: %s (%s,%s)" % (name, err, warn))
    log("  圆周阵列 %s: count=%d, total=%g°, 种子=%s" %
        (name, count, total_angle_deg, ",".join(source_names)))
    return feat


def linear_pattern(doc, axis_feat, source_names, count, spacing_mm, name,
                   direction_flip=True, geometry_pattern=False, log=print):
    """沿参考轴的原生单方向线性阵列（SolidWorks 2020：FeatureLinearPattern5）。

    仅用 Direction1：实例数 count 含原始种子；可同时阵列多个切除特征。
    SW2020 用 Top∩Right 得 +Z 轴时，direction_flip=True 才沿 −Z 复制。
    DName1=""：方向由已选参考轴给出，不靠显示尺寸名。
    """
    count = int(count)
    if count < 2:
        raise HelperError("线性阵列实例数必须>=2（含原始种子）")
    doc.ClearSelection2(True)
    if not axis_feat.Select2(False, 1):
        raise HelperError("线性阵列方向轴选择失败: " + name)
    for src in source_names:
        if not feature(doc, src).Select2(True, 4):
            raise HelperError("线性阵列种子选择失败: %s / %s" % (name, src))
    if _selected_count(doc) != len(source_names) + 1:
        raise HelperError("线性阵列选择计数异常: " + name)
    feat = doc.FeatureManager.FeatureLinearPattern5(
        count, float(spacing_mm) * MM,          # Direction1 实例数(含种子)、间距
        1, 0.0,                                 # Direction2 不用
        bool(direction_flip), False,             # 沿 −Z 的关键翻转 / Direction2不翻
        "", "",                                 # 参考轴方向；无需尺寸名
        bool(geometry_pattern), False,           # GeometryPattern=False已验证
        False, False, False, False,              # offset1/2, ctrlByNum1/2
        False, False, False, False,              # centroid1/2, reverseOffset1/2
        0.0, 0.0,                                # offset1/2
        False, False)                            # D2PatternSeedOnly, SyncSubAssemblies
    if feat is None:
        raise HelperError("线性阵列创建失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    doc.ForceRebuild3(False)
    err, warn = feat.GetErrorCode2()
    if err != 0 or warn:
        raise HelperError("线性阵列报错: %s (%s,%s)" % (name, err, warn))
    log("  线性阵列 %s: count=%d, spacing=%g mm, flip=%s, 特征=%s" %
        (name, count, spacing_mm, direction_flip, ",".join(source_names)))
    return feat


def mirror_features(doc, source_names, mirror_plane_feat, name, merge=True,
                    geometry_pattern=False, log=print):
    """把特征关于基准面镜像并并入同一实体（SW2020：InsertMirrorFeature）。

    源特征 Mark=1、镜像基准面 Mark=2（与圆周阵列的 Mark 规则不同）。
    注意第一参数 BMirrorBody=False 是“镜像特征”；True 则是镜像整个实体。
    """
    if not source_names:
        raise HelperError("镜像源特征为空: " + name)
    doc.ClearSelection2(True)
    for i, src in enumerate(source_names):
        if not feature(doc, src).Select2(i > 0, 1):
            raise HelperError("镜像源特征选择失败: %s / %s" % (name, src))
    if not mirror_plane_feat.Select2(True, 2):
        raise HelperError("镜像基准面选择失败: " + name)
    if _selected_count(doc) != len(source_names) + 1:
        raise HelperError("镜像选择计数异常: " + name)
    feat = doc.FeatureManager.InsertMirrorFeature(
        False,                 # BMirrorBody：镜像所选特征，不镜像整颗实体
        bool(geometry_pattern),# BGeometryPattern
        bool(merge),           # BMerge：并入同一实体
        False)                 # BKnit
    if feat is None:
        raise HelperError("镜像特征创建失败: " + name)
    feat = wrap(feat, _mod.IFeature)
    feat.Name = name
    doc.ForceRebuild3(False)
    err, warn = feat.GetErrorCode2()
    if err != 0 or warn:
        raise HelperError("镜像特征报错: %s (%s,%s)" % (name, err, warn))
    log("  镜像 %s: %s 关于 %s" % (name, ",".join(source_names), mirror_plane_feat.Name))
    return feat
