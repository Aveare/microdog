# -*- coding: utf-8 -*-
"""SolidWorks 驱动自适应与本机环境画像（项目内本地文件，不随分享包分发）。

设计目标：
  * 不把 SolidWorks COM 类型库版本写死。先连接本机 `SldWorks.Application`，
    从 RevisionNumber 取主版本号，再用 pywin32 gencache 加载该版本的类型库包装。
  * 首次成功探测后写 `<工作区>/.dsh/environment-profile.json`；以后导入时先尝试
    画像里已验证的 typelib 版本（优先 gencache 缓存，不重新生成/探测），只有
    SolidWorks 主版本变化、画像缺失或加载失败时才重新适配。
  * solver 的 plane mapping 仍由 preflight.py 的 `_preflight_cache.json` 按
    SW revision 缓存；本文件只负责 Python↔COM 驱动层。

画像只含本机非敏感版本/路径/驱动元数据，不含许可证、账号、密码等。分享包
不包含本文件生成的画像；每台机器首次运行/安装时各自生成。
"""
import datetime
import json
import os
import platform
import sys

PROFILE_SCHEMA = 1
TLB_GUID = "{83A33D31-27C5-11CE-BFD4-00400513BB57}"
DEFAULT_PROG_ID = "SldWorks.Application"
WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILE_PATH = os.path.join(WORKSPACE_ROOT, ".dsh", "environment-profile.json")


class EnvProfileError(RuntimeError):
    pass


def _now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def load_profile():
    try:
        with open(PROFILE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_profile(data, path=None):
    path = path or PROFILE_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = dict(data or {})
    data["schema"] = PROFILE_SCHEMA
    data["updatedAt"] = _now()
    data.setdefault("generatedAt", data["updatedAt"])
    data["workspaceRoot"] = WORKSPACE_ROOT
    tmp = path + ".tmp.%s" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _dispatch_raw(prog_id=DEFAULT_PROG_ID):
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        return win32com.client.Dispatch(prog_id)
    except Exception as exc:
        raise EnvProfileError(
            "无法连接 SolidWorks COM (%s): %r。请确认本机已安装可启动的桌面版 SolidWorks。" %
            (prog_id, exc))


def _parse_revision(revision):
    """'28.0.0' → (28,0). Revision major is SolidWorks COM typelib major."""
    parts = str(revision).strip().split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        raise EnvProfileError("无法解析 SolidWorks RevisionNumber: %r" % revision)
    return major, minor


def _load_typelib(major, minor=0, lcid=0):
    """Return (wrapped module, method). Prefer existing generated cache."""
    from win32com.client import gencache
    errors = []
    try:
        mod = gencache.GetModuleForTypelib(TLB_GUID, lcid, int(major), int(minor))
        if mod is not None:
            return mod, "gencache_cached"
    except Exception as exc:
        errors.append("GetModuleForTypelib: %r" % (exc,))
    try:
        mod = gencache.EnsureModule(TLB_GUID, lcid, int(major), int(minor))
        if mod is not None:
            return mod, "gencache_generated"
    except Exception as exc:
        errors.append("EnsureModule: %r" % (exc,))
    raise EnvProfileError(
        "已连接 SolidWorks，但无法加载 typelib %s v%s.%s 的 pywin32 包装；%s" %
        (TLB_GUID, major, minor, "; ".join(errors)))


def _registered_typelib_versions():
    """Optional fallback: installed type-library versions under HKCR\\TypeLib\\<GUID>.

    Version subkeys are hexadecimal components (e.g. '1c.0' = major 28).
    Used only if the RevisionNumber-derived major did not load.
    """
    out = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "TypeLib\\" + TLB_GUID) as k:
            i = 0
            while True:
                try:
                    ver = winreg.EnumKey(k, i)
                    i += 1
                except OSError:
                    break
                try:
                    p = ver.split(".", 1)
                    out.append((int(p[0], 16), int(p[1], 16) if len(p) > 1 else 0))
                except Exception:
                    continue
    except Exception:
        pass
    # Prefer newest installed typelib fallback, but never ahead of actual revision candidate.
    return sorted(set(out), reverse=True)


def probe_environment(write=True, existing=None):
    """Connect to installed SolidWorks, select matching wrapper, update local profile.

    Called by sw_helpers at import time and by workspace_doctor --install.
    Returns (wrapped module, metadata dict).
    """
    existing = existing if existing is not None else load_profile()
    raw = _dispatch_raw()
    try:
        revision = str(raw.RevisionNumber)
    except Exception as exc:
        raise EnvProfileError("已取得 COM 对象但读取 RevisionNumber 失败: %r" % exc)
    major, minor = _parse_revision(revision)

    requested = (major, minor)
    method = None
    errors = []
    old_sw = (existing or {}).get("solidworks") or {}
    candidates = []
    # 1) profile preference (only if same running revision; not blindly trusting cross-version)
    if (existing and str(old_sw.get("revision")) == revision and
            old_sw.get("typelibMajor") is not None):
        candidates.append((int(old_sw["typelibMajor"]), int(old_sw.get("typelibMinor", 0)), "profile_cached"))
    candidates.append((major, minor, "detected_revision"))
    seen = {(x[0], x[1]) for x in candidates}
    for mj, mn in _registered_typelib_versions():
        if (mj, mn) not in seen:
            candidates.append((mj, mn, "registered_typelib"))
            seen.add((mj, mn))

    mod = None
    chosen = None
    for mj, mn, why in candidates:
        try:
            mod, method = _load_typelib(mj, mn)
            chosen = (mj, mn)
            # cache method distinction if it had to regenerate
            break
        except Exception as exc:
            errors.append("%s(%s.%s): %r" % (why, mj, mn, exc))
    if mod is None:
        raise EnvProfileError("SolidWorks %s 的 COM 包装加载失败: %s" % (revision, "; ".join(errors)))

    try:
        template = raw.GetUserPreferenceStringValue(8)
    except Exception:
        template = None
    driver = {
        "strategy": "pywin32-gencache",
        "wrapperMethod": method,
        "typelibGuid": TLB_GUID,
        "typelibMajor": chosen[0],
        "typelibMinor": chosen[1],
        "moduleFile": getattr(mod, "__file__", None),
    }
    solidworks = {
        "progId": DEFAULT_PROG_ID,
        "revision": revision,
        "major": major,
        "typelibMajor": chosen[0],
        "typelibMinor": chosen[1],
        "partTemplate": template,
        "wrapperMethod": method,
    }
    old_rev = str(old_sw.get("revision")) if old_sw else None
    same_environment = bool(existing and old_rev == revision and
                            old_sw.get("typelibMajor") == chosen[0])
    meta = {
        "schema": PROFILE_SCHEMA,
        "generatedAt": (existing or {}).get("generatedAt", _now()),
        "updatedAt": _now(),
        "workspaceRoot": WORKSPACE_ROOT,
        "platform": {"system": platform.system(), "machine": platform.machine()},
        "python": {"executable": sys.executable, "version": sys.version.split()[0]},
        "solidworks": solidworks,
        "driver": driver,
    }
    if existing and same_environment and existing.get("lastSuccess"):
        meta["lastSuccess"] = existing["lastSuccess"]
    prev_reuse = int((existing or {}).get("driverReuseCount", 0)) if same_environment else 0
    meta["driverReuseCount"] = prev_reuse + (1 if same_environment else 0)
    if write:
        _save_profile(meta)
    return mod, meta


def mark_run_success(part_name=None, version=None):
    """Called by runner after full verification PASS; records reusable success in local profile."""
    prof = load_profile()
    if not prof:
        return False
    try:
        prev = prof.get("lastSuccess") or {}
        prof["lastSuccess"] = {
            "at": _now(),
            "kind": "model_pipeline",
            "part": (str(part_name) if part_name else None),
            "version": str(version) if version is not None else None,
            "solidworksRevision": (prof.get("solidworks") or {}).get("revision"),
            "successCount": int(prev.get("successCount", 0)) + 1 if prev.get("kind") == "model_pipeline" else 1,
        }
        _save_profile(prof)
        return True
    except Exception:
        return False


def profile_is_reusable(min_success=False):
    """Lightweight check for agents before deciding to rerun full doctor/probe."""
    p = load_profile()
    if not p or p.get("schema") != PROFILE_SCHEMA:
        return False
    sw = p.get("solidworks") or {}
    dr = p.get("driver") or {}
    ok = bool(sw.get("revision") and isinstance(sw.get("typelibMajor"), int) and
              dr.get("strategy") == "pywin32-gencache" and dr.get("typelibMajor") == sw.get("typelibMajor"))
    if min_success:
        ok = ok and bool((p.get("lastSuccess") or {}).get("at"))
    return ok
