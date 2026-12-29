# -*- coding: utf-8 -*-
"""SolidWorks 2020 COM helpers for the optimized 2D-drawing -> 3D pipeline.

Additions over the v4 skill helper:
  * every sketch relation / origin anchor is verified by counting sketch
    relations before and after SketchAddConstraints (no silent failures);
  * typed errors (ConstraintError) so the runner can retry a fresh build;
  * generic helpers to list / read named dimensions, measure the part,
    count faces / cylinders and read equations;
  * dimension helpers with selection checks (line-line, line-origin, etc.).

All builder dimensions are millimetres; SolidWorks API calls use metres.
"""
import math
import time

import pythoncom
import win32com.client

# 版本自适应的 pywin32 包装：不再把 SolidWorks typelib 主版本写死为 28。
# 先连接本机 SldWorks.Application 读取 RevisionNumber，再加载对应 gencache 包装；
# 成功画像保存在 <工作区>/.dsh/environment-profile.json（每机本地生成，不进分享ZIP）。
from env_profile import TLB_GUID, probe_environment
_mod, _DRIVER_META = probe_environment(write=True)

MM = 0.001

SW_INPUT_DIM_VAL_ON_CREATE = 10
SW_SET_ALL_CONFIGS = 2
SW_END_BLIND = 0
SW_END_THROUGH_ALL = 1
SW_END_MID_PLANE = 6

# Constraint strings that are actually supported by SketchAddConstraints.
SG_VERTICAL = "sgVERTICAL"
SG_HORIZONTAL = "sgHORIZONTAL"
SG_TANGENT = "sgTANGENT"
SG_SYMMETRIC = "sgSYMMETRIC"
SG_SAMELENGTH = "sgSAMELENGTH"
SG_COINCIDENT = "sgCOINCIDENT"
SG_COLINEAR = "sgCOLINEAR"
SG_HORIZPOINTS = "sgHORIZPOINTS"
SG_VERTICALPOINTS2D = "sgVERTICALPOINTS2D"
SG_HORIZONTALPOINTS2D = "sgHORIZONTALPOINTS2D"


class HelperError(RuntimeError):
    """API helper failure."""


class ConstraintError(HelperError):
    """Sketch relation / dimension / constraint status failure."""


def wrap(raw, iface):
    """Return a generated-interface wrapper around a COM object."""
    if isinstance(raw, iface):
        return raw
    return iface(getattr(raw, "_oleobj_", raw))


def connect(visible=True):
    pythoncom.CoInitialize()
    raw = win32com.client.Dispatch("SldWorks.Application")
    app = wrap(raw, _mod.ISldWorks)
    if visible:
        try:
            app.Visible = True
        except Exception:
            pass
    # Suppress the "Modify" dialog that would otherwise block API dimensioning.
    app.SetUserPreferenceToggle(SW_INPUT_DIM_VAL_ON_CREATE, False)
    return app


def mdoc(doc):
    return wrap(doc, _mod.IModelDoc2)


def pdoc(doc):
    return wrap(doc, _mod.IPartDoc)


def features(doc):
    out = []
    feat = wrap(doc.FirstFeature(), _mod.IFeature)
    while feat is not None:
        out.append(feat)
        nxt = feat.GetNextFeature()
        feat = wrap(nxt, _mod.IFeature) if nxt is not None else None
    return out


def ref_planes(doc):
    return [f for f in features(doc) if f.GetTypeName2() == "RefPlane"]


def new_part(app, template=None):
    app.CloseAllDocuments(True)
    tpl = template or app.GetUserPreferenceStringValue(8)
    doc = mdoc(app.NewDocument(tpl, 0, 0, 0))
    if doc is None:
        raise HelperError("NewDocument failed")
    try:
        doc.LengthUnit = 0  # mm
    except Exception:
        pass
    return doc


def _entity_seg(e):
    return e["seg"] if isinstance(e, dict) else e


class Sketch:
    """Thin wrapper around an active sketch with verification helpers."""

    def __init__(self, doc, plane_feat=None, label=""):
        self.doc = doc
        self.app = wrap(doc, _mod.ISldWorks)
        self.sm = doc.SketchManager
        self.label = label
        doc.ClearSelection2(True)
        if plane_feat is not None:
            if not plane_feat.Select2(False, 0):
                raise HelperError("could not select sketch plane for " + label)
        self.sm.InsertSketch(True)
        self.sm.AddToDB = True
        self.sk = wrap(self.sm.ActiveSketch, _mod.ISketch)
        self.sm.DisplayWhenAdded = False
        self._rel_count = None

    # ---------- entities ----------
    def line(self, x1, y1, x2, y2, construction=False):
        fn = self.sm.CreateCenterLine if construction else self.sm.CreateLine
        seg = wrap(fn(x1 * MM, y1 * MM, 0.0, x2 * MM, y2 * MM, 0.0), _mod.ISketchSegment)
        li = wrap(seg, _mod.ISketchLine)
        return {"seg": seg, "start": wrap(li.GetStartPoint2(), _mod.ISketchPoint),
                "end": wrap(li.GetEndPoint2(), _mod.ISketchPoint), "type": "line"}

    def centerline(self, x1, y1, x2, y2):
        return self.line(x1, y1, x2, y2, construction=True)

    def arc(self, cx, cy, sx, sy, ex, ey, direction):
        seg = wrap(self.doc.CreateArc2(cx * MM, cy * MM, 0.0, sx * MM, sy * MM, 0.0,
                                       ex * MM, ey * MM, 0.0, direction), _mod.ISketchSegment)
        ar = wrap(seg, _mod.ISketchArc)
        return {"seg": seg, "start": wrap(ar.GetStartPoint2(), _mod.ISketchPoint),
                "end": wrap(ar.GetEndPoint2(), _mod.ISketchPoint),
                "center": wrap(ar.GetCenterPoint2(), _mod.ISketchPoint),
                "arc": ar, "type": "arc"}

    def circle(self, cx, cy, r):
        seg = wrap(self.sm.CreateCircleByRadius(cx * MM, cy * MM, 0.0, r * MM), _mod.ISketchSegment)
        ci = wrap(seg, _mod.ISketchArc)
        return {"seg": seg, "start": wrap(ci.GetStartPoint2(), _mod.ISketchPoint),
                "end": wrap(ci.GetEndPoint2(), _mod.ISketchPoint),
                "center": wrap(ci.GetCenterPoint2(), _mod.ISketchPoint),
                "arc": ci, "type": "circle"}

    # ---------- selection / relations ----------
    def origin_selected(self, append=False):
        return bool(self.doc.Extension.SelectByID2(
            "", "EXTSKETCHPOINT", 0.0, 0.0, 0.0, bool(append), 0, None, 0))

    def relation_count(self):
        try:
            rels = self.sk.RelationManager.GetRelations(0)
            self._rel_count = len(rels or [])
            return self._rel_count
        except Exception as e:
            raise HelperError("cannot read relation count: %r" % (e,))

    def add_relation(self, ents, kind, label=""):
        """Add a relation and verify that the sketch relation count increased."""
        doc = self.doc
        doc.ClearSelection2(True)
        for i, e in enumerate(ents):
            _entity_seg(e).Select2(i != 0, 0)
        cnt = doc.SelectionManager.GetSelectedObjectCount
        if cnt != len(ents):
            raise ConstraintError("%s: relation selection %s: got %s of %s"
                                  % (self.label, label, cnt, len(ents)))
        before = self._rel_count if self._rel_count is not None else self.relation_count()
        doc.SketchAddConstraints(kind)
        after = self.relation_count()
        if after <= before:
            raise ConstraintError("%s: relation %s (%s) was NOT added (relations %s -> %s)"
                                  % (self.label, kind, label, before, after))
        return after - before

    def origin_relation(self, ent, kind=SG_COINCIDENT, label=""):
        """Add a relation between the true sketch origin and a sketch point/line."""
        doc = self.doc
        doc.ClearSelection2(True)
        ok = self.origin_selected(False)
        ok2 = _entity_seg(ent).Select2(True, 0)
        cnt = doc.SelectionManager.GetSelectedObjectCount
        if not (ok and ok2 and cnt == 2):
            raise ConstraintError("%s: origin relation selection (%s): %s %s %s"
                                  % (self.label, label, ok, ok2, cnt))
        before = self._rel_count if self._rel_count is not None else self.relation_count()
        doc.SketchAddConstraints(kind)
        after = self.relation_count()
        if after <= before:
            raise ConstraintError("%s: origin relation %s (%s) was NOT added (relations %s -> %s)"
                                  % (self.label, kind, label, before, after))
        return after - before

    def anchor_to_origin(self, point, label="sketch point on origin"):
        return self.origin_relation(point, SG_COINCIDENT, label)

    # ---------- dimensions ----------
    def _apply_dim(self, dd, val_mm):
        # dimensions add their own relations, so the cached count is stale now
        self._rel_count = None
        if dd is None:
            return None
        dim = dd.GetDimension2(0)
        before = dim.GetSystemValue2("") / MM
        dim.SetSystemValue2(val_mm * MM, SW_SET_ALL_CONFIGS)
        after = dim.GetSystemValue2("") / MM
        return {"dd": dd, "dim": dim, "before": before, "after": after}

    def dim_entity(self, ent, kind, loc, val_mm):
        self.doc.ClearSelection2(True)
        _entity_seg(ent).Select2(False, 0)
        if kind == "r":
            dd = self.doc.AddRadialDimension2(loc[0] * MM, loc[1] * MM, 0.0)
        elif kind == "d":
            dd = self.doc.AddDiameterDimension2(loc[0] * MM, loc[1] * MM, 0.0)
        else:
            dd = self.doc.AddDimension2(loc[0] * MM, loc[1] * MM, 0.0)
        return self._apply_dim(dd, val_mm)

    def dim_points(self, p1, p2, axis, loc, val_mm):
        self.doc.ClearSelection2(True)
        p1.Select2(False, 0)
        p2.Select2(True, 0)
        fn = self.doc.AddHorizontalDimension2 if axis == "h" else self.doc.AddVerticalDimension2
        dd = fn(loc[0] * MM, loc[1] * MM, 0.0)
        return self._apply_dim(dd, val_mm)

    def dim_origin(self, point, axis, loc, val_mm, label=""):
        self.doc.ClearSelection2(True)
        ok = self.origin_selected(False)
        point.Select2(True, 0)
        if not ok or self.doc.SelectionManager.GetSelectedObjectCount != 2:
            raise ConstraintError("%s: origin-point dimension selection (%s)" % (self.label, label))
        fn = self.doc.AddHorizontalDimension2 if axis == "h" else self.doc.AddVerticalDimension2
        dd = fn(loc[0] * MM, loc[1] * MM, 0.0)
        res = self._apply_dim(dd, val_mm)
        if res is not None:
            res["origin_selected"] = True
        return res

    def dim_lines(self, e1, e2, axis, loc, val_mm, label=""):
        self.doc.ClearSelection2(True)
        ok1 = _entity_seg(e1).Select2(False, 0)
        ok2 = _entity_seg(e2).Select2(True, 0)
        if not (ok1 and ok2 and self.doc.SelectionManager.GetSelectedObjectCount == 2):
            raise ConstraintError("%s: line-line dimension selection (%s)" % (self.label, label))
        fn = self.doc.AddHorizontalDimension2 if axis == "h" else self.doc.AddVerticalDimension2
        dd = fn(loc[0] * MM, loc[1] * MM, 0.0)
        return self._apply_dim(dd, val_mm)

    def dim_line_origin(self, line, axis, loc, val_mm, label=""):
        self.doc.ClearSelection2(True)
        ok = self.origin_selected(False)
        ok2 = _entity_seg(line).Select2(True, 0)
        if not (ok and ok2 and self.doc.SelectionManager.GetSelectedObjectCount == 2):
            raise ConstraintError("%s: origin-line dimension selection (%s)" % (self.label, label))
        fn = self.doc.AddHorizontalDimension2 if axis == "h" else self.doc.AddVerticalDimension2
        dd = fn(loc[0] * MM, loc[1] * MM, 0.0)
        return self._apply_dim(dd, val_mm)

    # ---------- finish / status ----------
    def status(self):
        return self.sk.GetConstrainedStatus()

    def wait_fully_defined(self, tries=5, delay=0.3):
        st = self.status()
        for _ in range(tries - 1):
            if st == 3:
                break
            time.sleep(delay)
            st = self.status()
        return st

    def require_defined(self, label=""):
        st = self.wait_fully_defined()
        if st != 3:
            raise ConstraintError("%s: sketch status %s, expected 3" % (label or self.label, st))
        return st

    def finish(self):
        self.sk = None
        self.doc.SketchManager.InsertSketch(True)
        profs = [f for f in features(self.doc) if f.GetTypeName2() == "ProfileFeature"]
        if not profs:
            raise HelperError("no profile feature after closing sketch")
        return profs[-1]


def check_dim(res, expected, label):
    """Assert that a dimension was created with the expected initial value."""
    if res is None:
        raise ConstraintError("dimension creation failed: " + label)
    if abs(res["before"] - expected) > 1e-3:
        raise ConstraintError("dimension %s initial value %.4f != expected %.4f"
                              % (label, res["before"], expected))
    return res


# ---------------------------------------------------------------------------
# measurement / introspection
# ---------------------------------------------------------------------------
SKIP_FEATURE_TYPES = {
    "ProfileFeature", "RefPlane", "OriginProfileFeature", "MaterialFolder", "EnvFolder",
    "DocsFolder", "CommentsFolder", "EqnFolder", "DetailCabinet", "InkMarkupFolder",
    "SelectionSetFolder", "SensorFolder", "FavoriteFolder", "HistoryFolder",
    "SolidBodyFolder", "SurfaceBodyFolder",
}


def dims_of_feature(doc, feat_name):
    for f in features(doc):
        if f.Name == feat_name:
            out = {}
            dd = f.GetFirstDisplayDimension()
            while dd is not None:
                disp = wrap(dd, _mod.IDisplayDimension)
                dim = disp.GetDimension2(0)
                out[dim.Name] = dim
                dd = f.GetNextDisplayDimension(dd)
            return out
    raise HelperError("feature not found: " + feat_name)


def dims_of_sketch(doc, sketch_name):
    for f in features(doc):
        if f.GetTypeName2() == "ProfileFeature" and f.Name == sketch_name:
            dd = f.GetFirstDisplayDimension()
            out = {}
            while dd is not None:
                disp = wrap(dd, _mod.IDisplayDimension)
                dim = disp.GetDimension2(0)
                out[dim.Name] = dim
                dd = f.GetNextDisplayDimension(dd)
            return out
    raise HelperError("sketch not found: " + sketch_name)


def get_dim(doc, target, name, feature_targets=()):
    """Read a named dimension; target is a sketch name or a listed feature name."""
    if target in feature_targets:
        return dims_of_feature(doc, target)[name]
    return dims_of_sketch(doc, target)[name]


def get_feature_errors(doc):
    out = []
    for f in features(doc):
        tn = f.GetTypeName2()
        if tn in SKIP_FEATURE_TYPES:
            continue
        try:
            res = f.GetErrorCode2()
            out.append({"name": f.Name, "type": tn, "error": int(res[0]), "warning": bool(res[1])})
        except Exception as e:
            out.append({"name": f.Name, "type": tn, "error": "n/a", "warning": str(e)[:60]})
    return out


def describe_sketches(doc, rename=None):
    """Status / entity counts / named driving dims of every sketch."""
    out = []
    for f in features(doc):
        if f.GetTypeName2() != "ProfileFeature":
            continue
        sk = wrap(f.GetSpecificFeature2(), _mod.ISketch)
        dims = {}
        dd = f.GetFirstDisplayDimension()
        while dd is not None:
            disp = wrap(dd, _mod.IDisplayDimension)
            dim = disp.GetDimension2(0)
            name = dim.Name
            if rename:
                name = rename.get(f.Name, {}).get(name, name)
            dims[name] = round(dim.GetSystemValue2("") / MM, 4)
            dd = f.GetNextDisplayDimension(dd)
        out.append({"name": f.Name, "status": sk.GetConstrainedStatus(),
                    "points": len(sk.GetSketchPoints2() or []),
                    "segments": len(sk.GetSketchSegments() or []),
                    "dimensions": dims})
    return out


def cylinders_and_faces(doc):
    cyls = []
    plane_count = other = face_count = 0
    for b0 in (pdoc(doc).GetBodies2(0, True) or []):
        body = wrap(b0, _mod.IBody2)
        for f0 in (body.GetFaces() or []):
            face_count += 1
            face = wrap(f0, _mod.IFace2)
            surf = wrap(face.GetSurface(), _mod.ISurface)
            if surf.IsCylinder():
                cp = surf.CylinderParams
                cyls.append({"center_mm": [round(cp[0] * 1000.0, 4), round(cp[1] * 1000.0, 4),
                                           round(cp[2] * 1000.0, 4)],
                             "axis": [round(cp[3], 6), round(cp[4], 6), round(cp[5], 6)],
                             "radius_mm": round(cp[6] * 1000.0, 4)})
            elif surf.IsPlane():
                plane_count += 1
            else:
                other += 1
    cyls.sort(key=lambda d: (-d["radius_mm"], d["center_mm"][0], d["center_mm"][1]))
    return {"face_count": face_count, "plane_faces": plane_count,
            "cylinder_faces": len(cyls), "other_faces": other, "cylinders": cyls}


def equation_list(doc):
    out = {"count": None, "equations": []}
    try:
        eq = doc.GetEquationMgr()
        out["count"] = eq.GetCount()
        for i in range(eq.GetCount()):
            try:
                out["equations"].append(eq.Equation(i))
            except Exception as e:
                out["equations"].append("<unreadable: %s>" % repr(e)[:60])
    except Exception as e:
        out["error"] = repr(e)[:120]
    return out


def measure(doc, label="", dim_rename=None):
    """CAD measurements only (no independent/analytic recalculation)."""
    doc.ForceRebuild3(False)
    box = pdoc(doc).GetPartBox(True)
    mp = doc.GetMassProperties()
    info = {
        "label": label,
        "title": doc.GetTitle(),
        "bbox_mm": [[round(box[i] * 1000.0, 4) for i in range(3)],
                    [round(box[i + 3] * 1000.0, 4) for i in range(3)]],
        "size_mm": [round((box[i + 3] - box[i]) * 1000.0, 4) for i in range(3)],
        "volume_mm3": round(mp[3] * 1e9, 4) if mp else None,
        "surface_area_mm2": round(mp[4] * 1e6, 4) if mp and len(mp) > 4 else None,
        "center_of_mass_mm": [round(mp[i] * 1000.0, 4) for i in range(3)] if mp else None,
        "mass_kg_at_default_density": mp[5] if mp and len(mp) > 5 else None,
        "material": "未指定（图纸未指定）",
        "bodies": len(pdoc(doc).GetBodies2(0, True) or []),
        "features": [f.Name for f in features(doc)],
        "sketches": describe_sketches(doc, rename=dim_rename),
        "feature_errors": get_feature_errors(doc),
    }
    info.update(cylinders_and_faces(doc))
    return info
