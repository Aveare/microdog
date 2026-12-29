---
name: solidworks-workspace-setup
description: "当用户说安装/初始化/配置这个SolidWorks零件图转模型工作区，或检查环境、依赖、SolidWorks与技能是否可用时使用。它只在本工作区运行安装自检、写本地安装状态，不安装全局skill；通过后告知用户如何直接给零件图自动调用建模技能。"
whenToUse: "用户要求安装、初始化、检查或修复本工作区的SolidWorks建模技能/环境时。"
metadata:
  version: "1.2.0"
  scope: "project"
  updated: "2026-12-22"
---

# 安装／初始化 SolidWorks 零件图转模型工作区

这是一个**工作区内自带**的 DSH 项目技能包（v1.2.0 上传即装、自适应驱动）。正式建模技能 `.dsh\skills\solidworks-part-drawing-to-model\SKILL.md` 已在工作区里；DSH 会自动扫描 `<工作区>\.dsh\skills`。安装阶段只做环境确认和本机驱动画像，不需要也不应该写入全局 `~/.dsh/skills` 或全局配置。如果新工作区还没有本文件，用户在聊天里上传ZIP并说安装时，按包内根目录 `开始安装.md` 先解压到当前工作区再运行本技能。

用户通常只发“请安装这个工作区”或“初始化一下”。按以下执行：

1. **确认当前目录就是包根目录**：同时存在 `AGENTS.md`、`sw_pipeline\run_part.py`、`.dsh\skills\solidworks-part-drawing-to-model\SKILL.md` 和本文件。若是从压缩包解压后打开的，路径可能含中文，允许；如果当前 cwd 只是压缩包所在父目录，提醒用户将**解压后的工作区文件夹**作为 DSH 工作区打开。
2. **运行安装自检**（Windows PowerShell/终端，工作区根目录）：

   ```powershell
   python sw_pipeline\workspace_doctor.py --install
   ```

   该脚本检查工作区文件、两个项目技能的 frontmatter、Python版本/pywin32/Pillow/numpy，并通过 COM 读取本机 SolidWorks `RevisionNumber`，按主版本动态加载/生成对应的 pywin32 gencache 包装（**不是只支持2020**；2020 SP0是唯一已实机回归基线，其他版本如实报检测/适配结果）。成功后在本工作区写：
   - `.dsh\workspace-installed.json`：首次安装检查记录；
   - `.dsh\environment-profile.json`：本机可复用驱动画像（SolidWorks revision/typelib/wrapper方法、Python路径、复用计数/最后成功）。
   不修改全局技能，不关闭已打开文档。
3. **若有缺失**：
   - Python 包缺失：报告缺少项，请用户允许后在当前 Python 环境执行 `python -m pip install -r requirements.txt`，再重跑自检。
   - 非 Windows 或没有可COM自动化的桌面版 SolidWorks：如实告知当前机器不能实机生成/重开核验 SLDPRT；可读图/准备好参数模块，但不得声称已通过 SolidWorks 实机核验。不要试图下载/安装 SolidWorks。
   - Python 包或 typelib 生成失败：把具体缺失项/错误和 SolidWorks `RevisionNumber` 反馈给用户，不要伪称“任意版本都可”。允许在用户确认后重试 pip 或查看残留进程/权限；不要修改全局 skill。
   - 若自检脚本本身不存在/文件缺失：说明包不完整，请用户重新解压完整包；不要从别处下载未验证的替代程序。
4. **成功时**给用户简短中文确认：
   - “本工作区已安装并通过环境自检；检测到SolidWorks版本/COM typelib…；已验证的驱动方法已保存为本机画像，技能只作用于本工作区。”
   - 用法：把零件图（PNG/截图；PDF 可转页）拖进对话，说“把这个零件图转成 SolidWorks 模型”即可；之后涉及零件图转模型的请求会自动加载 `solidworks-part-drawing-to-model`。
   - 提醒：批量建模时 SolidWorks 会临时关闭已打开文档，请用户先保存其它工作。无需重启 DSH；若当前会话目录是安装前打开的，直接新建一个会话/刷新即可。
   - 后续同一工作区再次调用时直接走主技能，不要再次运行 `workspace_doctor --install`。只有画像缺失/损坏、SolidWorks/Python变化、包装或COM失败才重新安装自检/重探并更新画像。
5. **不要**在安装时重跑整个示例流水线、不要修改模型、不要复制文件到用户目录或全局技能目录、不要改系统环境变量。安装状态与画像仅保存在本工作区 `.dsh\` 内，分享/复制到别的机器时不能带上当作对方环境。

更完整的人工安装说明在根目录 `README_安装与使用.md`。
