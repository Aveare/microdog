# -*- coding: utf-8 -*-
"""Generic, lean part pipeline: build -> save -> reopen verify -> STEP check ->
param linkage test -> short auto summary.

A part is described by a Python module (see parts/part_L_bracket.py) that
provides NAME, VERSION, PARAMS, DIM_NAMES, FEATURE_DIM_NAMES, EXPECT_*,
READING_NOTES, build(doc, planes, log), add_equations(doc, log) and
PARAM_PHASES.  No analytic volume / surface recalculation and no multi-view
preview sheet are part of this pipeline (per project decision).
"""
import importlib.util
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from sw_helpers import (  # noqa: E402
    MM, ConstraintError, HelperError, connect, dims_of_feature, dims_of_sketch,
    equation_list, features, get_dim, get_feature_errors, measure, new_part,
    pdoc, ref_planes, wrap, _mod,
)
from preflight import preflight  # noqa: E402

LOG_LINES = []
_T0 = time.time()


def log(*args):
    text = "[+%6.1fs] " % (time.time() - _T0) + " ".join(str(a) for a in args)
    LOG_LINES.append(text)
    print(text, flush=True)


# ---------------------------------------------------------------------------
# naming / state helpers
# ---------------------------------------------------------------------------
def rename_named_dims(doc, part):
    feature_targets = getattr(part, "FEATURE_DIM_NAMES", {})
    rename = {}
    for fname, mapping in part.DIM_NAMES.items():
        rename[fname] = dict(mapping)
    for target, mapping in list(part.DIM_NAMES.items()) + list(feature_targets.items()):
        if target in feature_targets:
            names = dims_of_feature(doc, target)
        else:
            names = dims_of_sketch(doc, target)
        for old, new in mapping.items():
            if old not in names:
                raise HelperError("dimension %s not found in %s (have %s)"
                                  % (old, target, sorted(names)))
            names[old].Name = new
        log("  renamed %d dims in %s" % (len(mapping), target))
    return rename


def get_dim_by_target(doc, part, target, name):
    feature_targets = getattr(part, "FEATURE_DIM_NAMES", {})
    return get_dim(doc, target, name, feature_targets=feature_targets)


def named_dim_keys(part):
    keys = []
    for sk, mapping in part.DIM_NAMES.items():
        for new in mapping.values():
            keys.append((sk, new))
    for ft, mapping in getattr(part, "FEATURE_DIM_NAMES", {}).items():
        for new in mapping.values():
            keys.append((ft, new))
    return keys


def read_named_dims(doc, part, keys=None):
    out = {}
    for target, name in (keys if keys is not None else named_dim_keys(part)):
        dim = get_dim_by_target(doc, part, target, name)
        out[target + "::" + name] = round(dim.GetSystemValue2("") / MM, 4)
    return out


def light_state(doc, rebuild=True):
    if rebuild:
        doc.ForceRebuild3(False)
    time.sleep(0.15)
    box = pdoc(doc).GetPartBox(True)
    mp = doc.GetMassProperties()
    statuses = {}
    for f in features(doc):
        if f.GetTypeName2() == "ProfileFeature":
            sk = wrap(f.GetSpecificFeature2(), _mod.ISketch)
            statuses[f.Name] = sk.GetConstrainedStatus()
    return {
        "bbox_mm": [[round(box[i] * 1000.0, 4) for i in range(3)],
                    [round(box[i + 3] * 1000.0, 4) for i in range(3)]],
        "size_mm": [round((box[i + 3] - box[i]) * 1000.0, 4) for i in range(3)],
        "volume_mm3": round(mp[3] * 1e9, 4) if mp else None,
        "surface_area_mm2": round(mp[4] * 1e6, 4) if mp and len(mp) > 4 else None,
        "sketch_status": statuses,
        "feature_errors": get_feature_errors(doc),
    }


def state_failures(state, expect_bbox=None):
    fails = []
    bad = {k: v for k, v in state["sketch_status"].items() if v != 3}
    if bad:
        fails.append("sketch status != 3: %s" % bad)
    badf = [e for e in state["feature_errors"] if e["error"] != 0 or e["warning"]]
    if badf:
        fails.append("feature errors: %s" % badf)
    if expect_bbox is not None:
        for i in range(2):
            for j in range(3):
                if abs(state["bbox_mm"][i][j] - expect_bbox[i][j]) > 1e-4:
                    fails.append("bbox %s != expected %s" % (state["bbox_mm"], expect_bbox))
                    break
    return fails


# ---------------------------------------------------------------------------
# step check
# ---------------------------------------------------------------------------
def check_step(step_path, expected_radii):
    text = open(step_path, "r", encoding="utf-8", errors="replace").read()
    radii = {}
    for m in re.finditer(r"CYLINDRICAL_SURFACE\s*\([^,]*,\s*[^,]*,\s*([0-9.Ee+-]+)\s*\)", text):
        r = round(float(m.group(1)), 4)
        radii[str(r)] = radii.get(str(r), 0) + 1
    info = {
        "file": step_path, "size_bytes": os.path.getsize(step_path),
        "schema": (re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text) or [None, "?"])[1],
        "manifold_solid_brep": len(re.findall(r"MANIFOLD_SOLID_BREP\s*\(", text)),
        "closed_shell": len(re.findall(r"CLOSED_SHELL\s*\(", text)),
        "advanced_face": len(re.findall(r"ADVANCED_FACE\s*\(", text)),
        "cylindrical_surface": len(re.findall(r"CYLINDRICAL_SURFACE\s*\(", text)),
        "cylindrical_surface_radii": radii,
        "note": "STEP may split one full cylinder into two half-cylinder surfaces",
    }
    ok = info["manifold_solid_brep"] == 1 and info["closed_shell"] >= 1 and info["advanced_face"] > 0
    if expected_radii:
        ok = ok and set(radii.keys()) == {str(round(float(r), 4)) for r in expected_radii}
    info["pass"] = bool(ok)
    return info


# ---------------------------------------------------------------------------
# pipeline phases
# ---------------------------------------------------------------------------
def build_with_retry(app, part):
    last = None
    for attempt in (1, 2):
        doc = new_part(app)
        planes = ref_planes(doc)
        try:
            part.build(doc, planes, log)
            rename_named_dims(doc, part)
            rename = {sk: dict(m) for sk, m in part.DIM_NAMES.items()}
            doc.ForceRebuild3(False)
            st = light_state(doc, rebuild=False)
            fails = state_failures(st)
            if fails:
                raise ConstraintError("; ".join(fails))
            log("build ok on attempt %d" % attempt)
            return doc, planes
        except ConstraintError as e:
            last = e
            log("build attempt %d failed: %s" % (attempt, e))
            app.CloseAllDocuments(True)
            time.sleep(0.4)
    raise last


def verify_reopened(doc, part):
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    rename = {sk: dict(m) for sk, m in part.DIM_NAMES.items()}
    info = measure(doc, "reopened from deliverable", dim_rename=rename)
    info["verified_at"] = stamp
    info["equations"] = equation_list(doc)
    checks = {}
    checks["single_body"] = info["bodies"] == 1
    checks["sketches_fully_defined"] = all(s["status"] == 3 for s in info["sketches"])
    checks["no_feature_errors"] = all(
        e["error"] == 0 and not e["warning"] for e in info["feature_errors"])
    exp_size = getattr(part, "EXPECT_SIZE", None)
    if exp_size is not None:
        checks["size_matches"] = all(abs(info["size_mm"][i] - exp_size[i]) < 1e-3 for i in range(3))
    exp_radii = getattr(part, "EXPECT_RADII", None)
    if exp_radii:
        got = sorted({c["radius_mm"] for c in info["cylinders"]})
        checks["cylinder_radii_match"] = got == sorted({round(float(r), 4) for r in exp_radii})
        info["cylinder_radii_set_mm"] = got
    exp_eq = getattr(part, "EXPECT_EQUATIONS", None)
    if exp_eq is not None:
        checks["equation_count"] = info["equations"]["count"] == exp_eq
    info["checks"] = checks
    info["pass"] = all(checks.values())
    return info


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def param_test(doc, part):
    """Linkage test in memory on the already reopened document.

    The document is modified in memory only and is closed WITHOUT saving, so
    the delivered SLDPRT on disk is never touched (checked by SHA256 outside).
    This replaces the former copy->test->restore cycle (about 90 s of API
    latency) and removes no check on the model itself.
    """
    report = {"mode": "in-memory on reopened deliverable, closed without saving",
              "phases": []}
    all_ok = True
    for idx, phase in enumerate(getattr(part, "PARAM_PHASES", []), 1):
        steps = []
        for target, name, value in phase.get("changes", []):
            dim = get_dim_by_target(doc, part, target, name)
            old = dim.GetSystemValue2("") / MM
            dim.SetSystemValue2(value * MM, 2)
            steps.append({"target": target, "dimension": name,
                          "from": round(old, 4), "to": value})
        doc.ForceRebuild3(False)
        time.sleep(0.15)
        state = light_state(doc, rebuild=False)
        fails = state_failures(state, phase.get("expect_bbox"))
        # A None CAD mass property means the modified configuration was not
        # actually rebuilt/measured.  Never let a transient COM failure count
        # as a passed linkage phase just because bbox/status look fine.
        if state.get("volume_mm3") is None:
            fails.append("volume measurement missing after rebuild")
        dim_checks = []
        for target, name, expected in phase.get("expect_dims", []):
            dim = get_dim_by_target(doc, part, target, name)
            got = dim.GetSystemValue2("") / MM
            ok = abs(got - expected) <= 1e-4
            dim_checks.append({"target": target, "dimension": name,
                               "expected": expected, "actual": round(got, 4), "pass": bool(ok)})
            if not ok:
                fails.append("dim %s.%s = %.4f, expected %.4f" % (target, name, got, expected))
        state["fails"] = fails
        state["pass"] = not fails
        report["phases"].append({"phase": idx, "title": phase.get("title", ""),
                                 "changes": steps, "result": state,
                                 "dim_checks": dim_checks})
        log("param phase %d '%s': %s  bbox=%s volume=%s"
            % (idx, phase.get("title", ""), "PASS" if not fails else "FAIL",
               state["bbox_mm"], state["volume_mm3"]))
        all_ok = all_ok and not fails
    report["pass"] = bool(all_ok)
    return report


# ---------------------------------------------------------------------------
# short auto summary (replaces the former long modelling document)
# ---------------------------------------------------------------------------
def write_summary(part, base, verify, param, step_info, preview_file=None):
    out = os.path.join(os.path.dirname(base), "摘要.md")
    lines = []
    lines.append("# %s %s" % (getattr(part, "NAME", ""), getattr(part, "VERSION", "")))
    lines.append("")
    lines.append("> 本摘要由流水线自动生成；只记录 CAD 读数和测试结果，不做解析体积/表面积校核。")
    lines.append("")
    lines.append("## 交付文件")
    for ext in (".SLDPRT", ".step"):
        lines.append("- `%s%s`" % (os.path.basename(base), ext))
    for suffix in ("_核验.json", "_参数联动.json", "_STEP核对.json"):
        lines.append("- `%s%s`" % (os.path.basename(base), suffix))
    if preview_file:
        lines.append("- `%s`" % os.path.relpath(preview_file, os.path.dirname(base)).replace("\\", "/"))
    lines.append("")
    lines.append("## 参数（mm）")
    params = getattr(part, "PARAMS", {})
    lines.append("- " + "，".join("%s=%s" % (k, v) for k, v in params.items()))
    notes = getattr(part, "READING_NOTES", [])
    if notes:
        lines.append("")
        lines.append("## 读图口径记录")
        for n in notes:
            lines.append("- " + n)
    lines.append("")
    lines.append("## 核验（保存→关闭→重开）")
    lines.append("- 包围盒 %s × %s × %s mm；体积 %s mm³；表面积 %s mm²"
                 % (verify["size_mm"][0], verify["size_mm"][1], verify["size_mm"][2],
                    verify["volume_mm3"], verify["surface_area_mm2"]))
    lines.append("- 实体 %s；面 %s（平面 %s + 圆柱面 %s）；草图状态 %s；特征错误 %s"
                 % (verify["bodies"], verify["face_count"], verify["plane_faces"],
                    verify["cylinder_faces"],
                    ",".join("%s=%s" % (s["name"], s["status"]) for s in verify["sketches"]),
                    "无" if verify["checks"].get("no_feature_errors") else "有"))
    lines.append("- 方程式 %s 条；核验结论：%s"
                 % (verify["equations"]["count"], "PASS" if verify["pass"] else "FAIL"))
    if param is not None:
        lines.append("")
        lines.append("## 参数联动（重开文档内存中试改，不保存）")
        for ph in param.get("phases", []):
            lines.append("- 阶段 %s %s：%s（%s）"
                         % (ph["phase"], ph.get("title", ""),
                            "PASS" if ph["result"]["pass"] else "FAIL",
                            " → ".join("%s %s→%s" % (c["dimension"], c["from"], c["to"])
                                       for c in ph["changes"])))
        lines.append("- 试改后关闭不保存，交付文件 SHA256 未变：%s；总结果：%s"
                     % ("是" if param.get("file_unchanged") else "否",
                        "PASS" if param.get("pass") else "FAIL"))
    lines.append("")
    lines.append("## 未包含")
    lines.append("- 材料/重量、强度或有限元、实物试装；解析体积/表面积校核；四视图预览与详细建模说明。")
    lines.append("")
    lines.append("## 复现")
    lines.append("- `python sw_pipeline\\run_part.py <part 模块路径>`（可加 `--preview` 生成单张等轴测图）")
    lines.append("")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return out


# ---------------------------------------------------------------------------
# main pipeline
# ---------------------------------------------------------------------------
def run(part, preview=False, skip_param=False, full=False):
    """Build the part and verify it.

    Default (lean, per project decision): the only deliverable is the SLDPRT.
    Verification (reopen check + in-memory parameter linkage test) still runs,
    but no STEP / JSON / summary files are written.  ``full=True`` (CLI
    ``--full``) additionally exports STEP and writes the verification JSONs
    and the short auto summary.  ``preview=True`` adds one isometric PNG.
    """
    global _T0
    _T0 = time.time()
    imports = getattr(part, "IMPORT_NAME", os.path.basename(part.__file__))
    out_dir = os.path.dirname(os.path.abspath(part.__file__))
    name = "%s_%s" % (part.NAME, part.VERSION)
    base = os.path.join(out_dir, name)
    sldprt, stepp = base + ".SLDPRT", base + ".step"
    verify_json, param_json, step_json = (base + "_核验.json", base + "_参数联动.json",
                                          base + "_STEP核对.json")
    log("=== pipeline %s | part %s | mode %s ==="
        % (name, imports, "full" if full else "SLDPRT-only"))
    t0 = time.time()
    app = connect(True)
    pre = preflight(app, log)
    paths = {"sldprt": sldprt, "step": stepp if full else None, "verify": verify_json,
             "param": param_json, "step_info": step_json, "summary": None, "preview": None}
    verify = param = step_info = None
    preview_error = None
    try:
        doc, planes = build_with_retry(app, part)
        log("saving SLDPRT:", sldprt)
        rc = doc.SaveAs3(sldprt, 0, 1)
        if rc != 0 or not os.path.exists(sldprt):
            raise HelperError("SLDPRT save failed, rc=%s" % rc)
        if hasattr(part, "add_equations"):
            log("adding equations ...")
            part.add_equations(doc, log)
            doc.ForceRebuild3(False)
            rc = doc.SaveAs3(sldprt, 0, 1)
            if rc != 0:
                raise HelperError("SLDPRT save after equations failed, rc=%s" % rc)
        if full:
            log("exporting STEP:", stepp)
            rc = doc.SaveAs3(stepp, 0, 1)
            if rc != 0 or not os.path.exists(stepp):
                raise HelperError("STEP save failed, rc=%s" % rc)
        app.CloseAllDocuments(True)

        # ---- reopen verification (always; internal only in lean mode) ----
        doc2 = app.OpenDoc(sldprt, 1)
        if doc2 is None:
            raise HelperError("cannot reopen " + sldprt)
        doc2 = wrap(doc2, _mod.IModelDoc2)
        verify = verify_reopened(doc2, part)
        verify["path"] = doc2.GetPathName()
        verify["path_matches"] = os.path.normcase(os.path.abspath(verify["path"])) == \
            os.path.normcase(os.path.abspath(sldprt))
        verify["pass"] = bool(verify["pass"] and verify["path_matches"])
        if full:
            with open(verify_json, "w", encoding="utf-8") as fh:
                json.dump(verify, fh, ensure_ascii=False, indent=2)
        log("verify: bbox=%s volume=%s faces=%s sketches=%s errors=%s eq=%s pass=%s"
            % (verify["size_mm"], verify["volume_mm3"], verify["face_count"],
               [(s["name"], s["status"]) for s in verify["sketches"]],
               [(e["name"], e["error"], e["warning"]) for e in verify["feature_errors"]],
               verify["equations"]["count"], verify["pass"]))

        # ---- parametric linkage test: in memory on the reopened document ----
        sha_before = _sha256(sldprt)
        if not skip_param and getattr(part, "PARAM_PHASES", None):
            param = param_test(doc2, part)   # modifies doc2 in memory only
            log("param test pass:", param["pass"])
        # close WITHOUT saving any in-memory dimension changes
        app.CloseAllDocuments(True)
        time.sleep(0.3)
        sha_after = _sha256(sldprt)
        if param is not None:
            param["file_sha256_before"] = sha_before
            param["file_sha256_after"] = sha_after
            param["file_unchanged"] = bool(sha_before == sha_after)
            param["pass"] = bool(param["pass"] and param["file_unchanged"])
            if full:
                with open(param_json, "w", encoding="utf-8") as fh:
                    json.dump(param, fh, ensure_ascii=False, indent=2)
            if not param["file_unchanged"]:
                log("ERROR: deliverable file hash changed during param test")

        # ---- optional single isometric preview (default off) ----
        if preview:
            try:
                from preview import save_fitted_view
                doc3 = wrap(app.OpenDoc(sldprt, 1), _mod.IModelDoc2)
                pdir = os.path.join(out_dir, "预览图")
                os.makedirs(pdir, exist_ok=True)
                pf = os.path.join(pdir, name + "_等轴测.png")
                save_fitted_view(doc3, "*Isometric", 7, pf, log)
                paths["preview"] = pf
                doc3.ShowNamedView2("*Isometric", 7)
                doc3.ViewZoomtofit2()
                doc3.SaveAs3(sldprt, 0, 1)
                log("preview:", pf)
                app.CloseAllDocuments(True)
            except Exception:
                preview_error = traceback.format_exc()
                log("preview failed:\n" + preview_error)

        if full:
            # ---- STEP text check ----
            step_info = check_step(stepp, getattr(part, "EXPECT_RADII", None))
            with open(step_json, "w", encoding="utf-8") as fh:
                json.dump(step_info, fh, ensure_ascii=False, indent=2)
            log("STEP: brep=%s shell=%s faces=%s cyl=%s radii=%s pass=%s"
                % (step_info["manifold_solid_brep"], step_info["closed_shell"],
                   step_info["advanced_face"], step_info["cylindrical_surface"],
                   step_info["cylindrical_surface_radii"], step_info["pass"]))
            summary = write_summary(part, base, verify, param, step_info, paths.get("preview"))
            paths["summary"] = summary
            log("summary:", summary)
        else:
            log("lean mode: only the SLDPRT is kept as deliverable (no STEP / JSON / summary)")
        ok = verify["pass"] and (step_info is None or step_info["pass"]) and \
            (param is None or param["pass"]) and not (preview and preview_error)
        log("PIPELINE %s in %.1f s" % ("PASS" if ok else "FAIL", time.time() - t0))
        if not ok:
            raise HelperError("pipeline verification failed")
        # Record that this exact locally-detected SolidWorks driver completed a
        # fully verified run.  The profile is machine-local and reusable next time.
        try:
            import env_profile
            env_profile.mark_run_success(getattr(part, "NAME", name), getattr(part, "VERSION", None))
        except Exception as exc:
            log("environment profile mark_run_success skipped: %r" % (exc,))
        return {"verify": verify, "param": param, "step": step_info, "paths": paths}
    finally:
        try:
            app.CloseAllDocuments(True)
        except Exception:
            pass
        try:
            with open(os.path.join(out_dir, "运行日志.txt"), "w", encoding="utf-8") as fh:
                fh.write("\n".join(LOG_LINES) + "\n")
        except Exception:
            pass


def load_part_module(path):
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise HelperError("part module not found: " + path)
    spec = importlib.util.spec_from_file_location("part_mod_" + str(abs(hash(path))), path)
    mod = importlib.util.module_from_spec(spec)
    part_dir = os.path.dirname(path)
    if part_dir not in sys.path:
        sys.path.insert(0, part_dir)
    spec.loader.exec_module(mod)
    return mod
