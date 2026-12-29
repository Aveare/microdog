# -*- coding: utf-8 -*-
"""Environment preflight with a persistent cache.

What is cached (keyed by the SolidWorks revision):
  * the mapping of sketch (u, v) coordinates and the extrude direction of the
    Top / Right default planes to model (X, Y, Z) axes.  This is the only
    environment fact that is normally discovered by trial modelling; probing
    it once and caching it removes that overhead from every later run.
  * the reference-plane order.

Preview captures are handled separately and adaptively (see preview.py), so
they do not need a cached win size.
"""
import datetime
import json
import os
import time

from sw_helpers import (MM, Sketch, new_part, pdoc, ref_planes, wrap, _mod,
                        HelperError)

CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_preflight_cache.json")

DEFAULT_MAPPING = {
    # plane key: u axis/sign, v axis/sign, normal axis/sign (blind extrusion >0)
    "front": {"u": "X", "u_sign": 1, "v": "Y", "v_sign": 1, "n": "Z", "n_sign": 1},
}


def _axis_ranges(box_mm):
    return [(box_mm[0], box_mm[3]), (box_mm[1], box_mm[4]), (box_mm[2], box_mm[5])]


def _probe_planes(app, log):
    """Create a temp part, sketch on Top/Right, extrude and infer the mapping."""
    axes = ("X", "Y", "Z")
    mapping = dict(DEFAULT_MAPPING)
    for key, idx, u_len, v_len, depth in (("top", 1, 60.0, 40.0, 5.0),
                                          ("right", 2, 60.0, 40.0, 5.0)):
        doc = new_part(app)
        planes = ref_planes(doc)
        s = Sketch(doc, planes[idx], "probe_" + key)
        s.line(0.0, 0.0, u_len, 0.0)
        s.line(u_len, 0.0, u_len, v_len)
        s.line(u_len, v_len, 0.0, v_len)
        s.line(0.0, v_len, 0.0, 0.0)
        feat = s.finish()
        doc.ClearSelection2(True)
        feat.Select2(False, 0)
        f = doc.FeatureManager.FeatureExtrusion2(
            True, False, False, 0, 0, depth * MM, depth * MM,
            False, False, False, False, 0.0, 0.0, False, False, False, False,
            True, True, True, 0, 0.0, False)
        if f is None:
            raise HelperError("preflight probe extrude failed on " + key)
        doc.ForceRebuild3(False)
        box = pdoc(doc).GetPartBox(True)
        rng = [(box[i] * 1000.0, box[i + 3] * 1000.0) for i in range(3)]
        spans = [rng[i][1] - rng[i][0] for i in range(3)]
        u_ax = min(range(3), key=lambda i: abs(spans[i] - u_len))
        remaining = [i for i in range(3) if i != u_ax]
        v_ax = min(remaining, key=lambda i: abs(spans[i] - v_len))
        n_ax = [i for i in remaining if i != v_ax][0]
        mapping[key] = {
            "u": axes[u_ax], "u_sign": 1 if rng[u_ax][1] > abs(rng[u_ax][0]) + 1e-6 else -1,
            "v": axes[v_ax], "v_sign": 1 if rng[v_ax][1] > abs(rng[v_ax][0]) + 1e-6 else -1,
            "n": axes[n_ax], "n_sign": 1 if rng[n_ax][1] > abs(rng[n_ax][0]) + 1e-6 else -1,
        }
        log("  probed plane %-5s -> %s" % (key, mapping[key]))
        time.sleep(0.1)
    app.CloseAllDocuments(True)
    return mapping


def load_cache():
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def preflight(app, log=print, force=False):
    """Return {'sw_revision', 'planes', ...}; probe only when the cache is stale."""
    rev = str(app.RevisionNumber())
    cache = None if force else load_cache()
    if cache and cache.get("sw_revision") == rev and all(
            k in cache.get("planes", {}) for k in ("front", "top", "right")):
        log("preflight: cache hit (SolidWorks %s), plane mapping reused" % rev)
        log("  plane mapping:", json.dumps(cache["planes"], ensure_ascii=False))
        return cache
    log("preflight: cache miss, probing SolidWorks plane mappings ...")
    mapping = _probe_planes(app, log)
    info = {
        "sw_revision": rev,
        "planes": mapping,
        "probed_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "note": "u/v = sketch coordinates, n = blind-extrude direction sign, in model axes",
    }
    try:
        with open(CACHE_PATH, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=2)
        log("preflight: cache written:", CACHE_PATH)
    except Exception as e:
        log("preflight: could not write cache:", repr(e)[:100])
    return info
