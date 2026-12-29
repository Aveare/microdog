# -*- coding: utf-8 -*-
"""Optional single-view preview.

SaveBMP renders the current window zoom level into the requested pixel size;
if the requested aspect is narrower/wider than the viewport, wide parts can
be clipped at the image border.  This helper tries a short list of output
sizes and keeps the first capture whose dark silhouette does not touch the
border, then crops with a margin.  No multi-view sheet is produced.
"""
import os
import tempfile
import time


def _capture(doc, view_name, view_id, w, h, thr=185):
    import numpy as np
    from PIL import Image
    doc.ShowNamedView2(view_name, view_id)
    time.sleep(0.25)
    try:
        doc.ViewZoomtofit2()
    except Exception:
        pass
    time.sleep(0.25)
    bmp = os.path.join(tempfile.gettempdir(), "sw_view_%dx%d.bmp" % (w, h))
    ok = doc.SaveBMP(bmp, w, h)
    if not ok or not os.path.exists(bmp):
        return None, None
    im = Image.open(bmp).convert("RGB")
    a = np.asarray(im).astype(int)
    mask = a.min(axis=2) < thr
    ys, xs = np.where(mask)
    try:
        os.remove(bmp)
    except Exception:
        pass
    if len(xs) == 0:
        return None, None
    bbox = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))
    touch = (bbox[0] <= 0, bbox[1] <= 0, bbox[2] >= w - 1, bbox[3] >= h - 1)
    return im, {"bbox": bbox, "touch": touch, "size": (w, h)}


def save_fitted_view(doc, view_name, view_id, out_png, log=print, margin=40, thr=185):
    from PIL import Image
    chosen = None
    for (w, h) in ((1400, 1600), (1600, 1100), (1400, 1400), (1600, 1600)):
        im, meta = _capture(doc, view_name, view_id, w, h, thr)
        if im is None:
            continue
        if not any(meta["touch"]):
            chosen = (im, meta)
            log("  preview capture %dx%d fits (bbox %s)" % (w, h, meta["bbox"]))
            break
        log("  preview capture %dx%d clipped %s, trying another size"
            % (w, h, meta["touch"]))
    if chosen is None:
        raise RuntimeError("could not capture an unclipped view for " + view_name)
    im, meta = chosen
    x0, y0, x1, y1 = meta["bbox"]
    box = (max(0, x0 - margin), max(0, y0 - margin),
           min(im.width, x1 + margin + 1), min(im.height, y1 + margin + 1))
    c = im.crop(box)
    target_h = 1200
    if c.height < target_h:
        s = target_h / c.height
        c = c.resize((max(1, int(round(c.width * s))), target_h), Image.LANCZOS)
    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    c.save(out_png)
    return out_png
