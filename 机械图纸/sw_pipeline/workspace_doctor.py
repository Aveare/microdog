# -*- coding: utf-8 -*-
"""SolidWorks 零件图转模型工作区自检／安装检查（可随工作区分享）。

用法（在解压后的工作区根目录）：
    python sw_pipeline\\workspace_doctor.py --install
    python sw_pipeline\\workspace_doctor.py --json

只检查本机依赖和本工作区文件；不修改全局 skill、不关闭 SolidWorks 文档。
--install 会在本工作区写 .dsh/workspace-installed.json 作为安装状态快照。
"""
import argparse
import datetime
import hashlib
import importlib
import importlib.metadata as metadata
import json
import os
import platform
import sys


def _hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _frontmatter(path):
    """只读解析本地 skill 的前两个标量字段 name/description（避免依赖 PyYAML）。"""
    text = open(path, "r", encoding="utf-8").read()
    if not text.startswith("---"):
        return {}
    head = text.split("---", 2)[1]
    out = {}
    for line in head.splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    return out


def _module_version(name, package=None):
    try:
        m = importlib.import_module(name)
        ver = None
        if package:
            try:
                ver = metadata.version(package)
            except Exception:
                pass
        return True, ver or getattr(m, "__version__", "unknown")
    except Exception as exc:
        return False, str(exc)


def _solidworks_check(write_profile=False):
    """连接 SolidWorks、加载匹配的 pywin32 包装；不关闭任何已打开文档。

    首次安装时写本机环境画像；后续由 sw_helpers 直接复用该本机驱动方法。
    """
    try:
        import env_profile
        mod, info = env_profile.probe_environment(write=bool(write_profile))
        return {"ok": True, "revision": info["solidworks"]["revision"],
                "part_template": info["solidworks"].get("partTemplate"),
                "typelib_major": info["driver"]["typelibMajor"],
                "wrapper_method": info["driver"]["wrapperMethod"],
                "profile_reuse_count": info.get("driverReuseCount", 0),
                "profile_written": bool(write_profile)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--install", action="store_true", help="写入本工作区安装状态 .dsh/workspace-installed.json")
    ap.add_argument("--json", action="store_true", help="仅输出 JSON")
    ap.add_argument("--skip-solidworks", action="store_true", help="只查文件/Python依赖，不启动或连接SolidWorks")
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    report = {
        "workspace": root,
        "checked_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "platform": {"system": platform.system(), "release": platform.release(),
                     "machine": platform.machine(), "python": sys.version.split()[0],
                     "executable": sys.executable},
        "checks": {}, "dependencies": {}, "skills": {},
    }
    chk = report["checks"]
    chk["windows"] = platform.system() == "Windows"
    try:
        chk["python_ge_39"] = sys.version_info >= (3, 9)
    except Exception:
        chk["python_ge_39"] = False

    # 本工作区文件（分享包中应全部存在）
    required = [
        "AGENTS.md", "开始安装.md", "README_安装与使用.md", "requirements.txt", "VERSION.json",
        "sw_pipeline/run_part.py", "sw_pipeline/runner.py", "sw_pipeline/sw_helpers.py",
        "sw_pipeline/preflight.py", "sw_pipeline/preview.py", "sw_pipeline/native_patterns.py",
        "sw_pipeline/env_profile.py",
        "sw_pipeline/说明.md", "sw_pipeline/经验_原生阵列与对称.md",
        ".dsh/skills/solidworks-part-drawing-to-model/SKILL.md",
        ".dsh/skills/solidworks-workspace-setup/SKILL.md",
    ]
    missing = [rel for rel in required if not os.path.isfile(os.path.join(root, rel))]
    chk["workspace_files_present"] = not missing
    report["missing_files"] = missing

    # 项目内 skill 可被 DSH 发现的关键格式：目录名/frontmatter name一致、description非空<=500
    for skill in ("solidworks-part-drawing-to-model", "solidworks-workspace-setup"):
        path = os.path.join(root, ".dsh", "skills", skill, "SKILL.md")
        info = {"path": ".dsh/skills/%s/SKILL.md" % skill}
        if os.path.isfile(path):
            fm = _frontmatter(path)
            info.update({"frontmatter_name": fm.get("name"), "description_length": len(fm.get("description", ""))})
            info["ok"] = (fm.get("name") == skill and 0 < len(fm.get("description", "")) <= 500)
        else:
            info["ok"] = False
        report["skills"][skill] = info
    chk["project_skills_valid"] = all(x["ok"] for x in report["skills"].values())

    # Python 运行依赖
    for mod, pkg in (("win32com", "pywin32"), ("pythoncom", "pywin32"), ("PIL", "Pillow"), ("numpy", "numpy")):
        ok, ver = _module_version(mod, pkg)
        report["dependencies"][pkg] = {"ok": ok, "version": ver if ok else None, "error": None if ok else ver}
    chk["python_dependencies"] = all(v["ok"] for v in report["dependencies"].values())

    if args.skip_solidworks:
        report["solidworks"] = {"ok": None, "skipped": True}
    else:
        report["solidworks"] = _solidworks_check(write_profile=args.install)
        chk["solidworks_com"] = bool(report["solidworks"]["ok"])

    required_checks = ["windows", "python_ge_39", "workspace_files_present", "project_skills_valid", "python_dependencies"]
    if not args.skip_solidworks:
        required_checks.append("solidworks_com")
    report["pass"] = all(chk.get(k) for k in required_checks)
    report["required_checks"] = required_checks

    if args.install:
        state_dir = os.path.join(root, ".dsh")
        os.makedirs(state_dir, exist_ok=True)
        state_path = os.path.join(state_dir, "workspace-installed.json")
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        report["state_file"] = state_path
        report["environment_profile"] = os.path.join(root, ".dsh", "environment-profile.json")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("SolidWorks 零件图转模型工作区自检")
        print("工作区:", root)
        for k, v in chk.items():
            print("  %-26s %s" % (k, "PASS" if v else ("FAIL" if v is False else "SKIP")))
        if report["missing_files"]:
            print("缺少文件:", ", ".join(report["missing_files"]))
        if not report["solidworks"].get("ok") and not report["solidworks"].get("skipped"):
            print("SolidWorks:", report["solidworks"].get("error"))
        print("结果:", "PASS（可开始按图建模）" if report["pass"] else "FAIL（先按 README 安装前置条件）")
    return 0 if report["pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
