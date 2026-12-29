# -*- coding: utf-8 -*-
"""CLI: python run_part.py <part_module.py> [--sldprt-only] [--no-preview] [--skip-param]

Default output (current decision): SLDPRT + STEP + verification JSONs + short
auto summary + one isometric preview PNG.  Verification always runs
internally (close/reopen verify + in-memory parameter linkage test).
  --sldprt-only : keep ONLY the SLDPRT as deliverable (faster, no extras)
  --no-preview  : keep STEP/JSON/summary but skip the preview PNG
  --skip-param  : skip the in-memory parameter linkage test (less checking)
  --full / --preview : accepted for backwards compatibility (already default)
"""
import argparse
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from runner import load_part_module, run  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="SolidWorks 2D->3D lean pipeline")
    ap.add_argument("part_module", help="path to the part module (*.py)")
    ap.add_argument("--sldprt-only", action="store_true",
                    help="deliver ONLY the SLDPRT (no STEP / JSON / summary / preview)")
    ap.add_argument("--no-preview", action="store_true",
                    help="skip the single isometric preview PNG (default: generated)")
    ap.add_argument("--preview", action="store_true",
                    help="(default) kept for compatibility; the preview PNG is generated anyway")
    ap.add_argument("--full", action="store_true",
                    help="(default) kept for compatibility; STEP/JSON/summary are generated anyway")
    ap.add_argument("--skip-param", action="store_true",
                    help="skip the in-memory parametric linkage test (faster, less checking)")
    args = ap.parse_args()
    part = load_part_module(args.part_module)
    full = not args.sldprt_only
    preview = bool(full and not args.no_preview)
    result = run(part, preview=preview, skip_param=args.skip_param, full=full)
    step_pass = None if result["step"] is None else result["step"]["pass"]
    print("OK:", os.path.basename(result["paths"]["sldprt"]),
          "| verify pass:", result["verify"]["pass"],
          "| param pass:", None if result["param"] is None else result["param"]["pass"],
          "| step pass:", step_pass)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
