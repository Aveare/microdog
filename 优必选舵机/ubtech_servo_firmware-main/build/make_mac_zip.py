"""把上位机打包成 **macOS 能直接双击运行** 的 zip。

背景（2026-09-24）：第一次用 PowerShell 的 `Compress-Archive` 打的包，
zip 里没有 Unix 权限位 —— macOS 解压后 `run_gui.command` 是 0644，
双击就报「你没有正确的访问权限」。这里用 `zipfile` 手工写
**external_attr = 0o755**，macOS 自带的解压（Archive Utility）会照着恢复可执行位。

用法：
    python tools\\make_mac_zip.py                       # 用默认源目录/输出
    python tools\\make_mac_zip.py --src <目录> --out <zip>

★★ 2026-09-27 实测结论（重要）：
    在 **Windows** 上打出来的 zip，就算 external_attr 写了 0o755、create_system 标成
    Unix(3)，**macOS 的 Archive Utility / `ditto -x -k`（= 双击解压）依然把文件解成 0644**
    —— 双击 `run_gui.command` 照样要手动 `chmod +x`。
    （`unzip`（Info-ZIP）会正确恢复 0755；差别就在 ditto 不看这里的权限位。）

    **所以给 Mac 用的包，就在 Mac 上打**（已验证 double-click 能保留可执行位）：
        cd <staging 的父目录> && zip -q -r -X ~/xxx_mac.zip <staging 目录名>
    本脚本仍然有用：在 Windows 上生成包 + 校验内容时用，或配合手动 chmod。
"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC = ROOT / "_mac_pkg" / "microduck_gui_mac"
DEFAULT_OUT = ROOT / "microduck_gui_mac.zip"

# 需要可执行位的：双击启动脚本 + 所有 .py（macOS 上直接 ./gui.py 也能跑）
EXEC_SUFFIX = {".command", ".sh", ".py"}


def _as_unix(zi: zipfile.ZipInfo) -> zipfile.ZipInfo:
    """★ 关键：把"创建者"标成 Unix。

    在 Windows 上跑这个脚本时，Python 会给每个条目写 create_system=0（MS-DOS），
    而 macOS 的解压（Archive Utility / ditto / unzip）**看到 DOS 创建者就忽略**
    external_attr 里那 16 位 Unix 权限 → 解压出来全是 0644，双击 run_gui.command
    报「没有正确的访问权限」（这就是原来 README 里让人手动 chmod 的原因）。
    标成 Unix(3) 之后，权限位才会被照着恢复。实测：`ditto -x -k` 解压后是 -rwxr-xr-x。
    """
    zi.create_system = 3        # 3 = UNIX
    zi.create_version = 20      # 2.0
    return zi


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(DEFAULT_SRC))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    src, out = Path(args.src), Path(args.out)
    if not src.is_dir():
        print(f"[!] 源目录不存在：{src}")
        return 1
    top = src.name                      # zip 里的顶层目录名
    n_file = n_dir = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src).as_posix()
            arc = f"{top}/{rel}"
            if p.is_dir():
                zi = _as_unix(zipfile.ZipInfo(arc + "/"))
                zi.external_attr = (0o755 << 16) | 0x10      # 目录位
                z.writestr(zi, b"")
                n_dir += 1
                continue
            zi = _as_unix(zipfile.ZipInfo.from_file(p, arc))
            mode = 0o755 if p.suffix in EXEC_SUFFIX else 0o644
            zi.external_attr = mode << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            with p.open("rb") as fh, z.open(zi, "w") as dst:
                dst.write(fh.read())
            n_file += 1
    mb = out.stat().st_size / 1024 / 1024
    print(f"已生成 {out}（{n_file} 个文件 + {n_dir} 个目录，{mb:.1f} MB）")
    print("可执行位已写入 zip 的 external_attr（0o755）：" + ", ".join(sorted(EXEC_SUFFIX)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
