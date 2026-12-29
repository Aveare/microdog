# DSH · SolidWorks 零件图转模型工作区

版本 **1.2.0**（2026-12-22）｜**上传即装扁平包**｜**项目内自包含**｜**本机驱动自适应＋成功后复用**｜无需安装全局 skill

本 ZIP 的根目录就是完整工作区（不再多套一层文件夹），可用两种方式安装。最省事的是：**新建空白 DSH 工作区 → 上传 ZIP → 发一句安装指令 → 新会话直接用**。工作区自带 `.dsh\skills\`、`AGENTS.md`、`sw_pipeline\`、建模模板与已验证样例；之后发零件图并要求转 SolidWorks 模型，DSH 会自动发现并加载 `solidworks-part-drawing-to-model`。

---

## 1. 接收者需要准备什么

| 前置条件 | 要求 |
|---|---|
| 操作系统 | Windows x64（当前流水线用 SolidWorks COM；mac/Linux 无法直接运行桌面 SolidWorks） |
| DSH | DeepSeek Harness Desktop / Web，实测 `0.3.0-rc.3` |
| SolidWorks | 本机已安装并能正常启动、具有 COM 自动化的 Windows 桌面版。**安装时自动识别本机 SolidWorks 主版本并生成匹配的 pywin32 包装，不再写死 2020**；唯一实机回归基线为 **SolidWorks 2020 SP0（COM 28.0.0）**，其它桌面版为自适应支持、未逐版实机验证。包内**不包含** SolidWorks，不能代替许可证安装；仅查看器/无COM版本/纯云端版不支持 |
| Python | 3.9+（实测 Anaconda 3.9.12）；`requirements.txt`：pywin32、Pillow、numpy；缺失可由 DSH 在当前Python环境用 pip 安装 |
| 其他 | 有权在本地工作区写文件；批量建模时会通过 COM 操作 SolidWorks |

> 非 Windows 或没装可自动化 SolidWorks 的电脑：助手仍可读图、写参数模块和待运行脚本，但不能实机生成/重开核验原生 SLDPRT；技能会如实说明。DSH 能自行检测并安装常规 Python 依赖，但不能凭空提供 SolidWorks 或其许可证，也不能保证每个历史版本/受限企业环境都可用。

## 2. 安装（接收方只做一次）

### 方式 A：上传即装（推荐，无脑式）

1. 打开 DSH，**新建一个空白工作区**（选任意一个空的可写文件夹即可；之后文件和项目技能都只生成在这里）。
2. 在新会话里，把 `DSH-SolidWorks零件图转模型-v1.2.0.zip` **作为聊天附件上传**（拖进输入框/上传文件）。
3. 只发下面这一句：

   ```text
   请把上传的压缩包安装到当前工作区并完成自检
   ```

   助手会按包内 `开始安装.md` 的引导，用 PowerShell/Python 将 ZIP 的内容**直接解压到当前工作区根目录**（不再套一层），然后执行 `python sw_pipeline\workspace_doctor.py --install`。空工作区一开始没有项目 skill 也没关系：这是普通终端安装动作，不要求本 skill 已激活。
4. 等助手报告“全部 PASS/已安装”。成功后需**新开一个会话**（仍在这个工作区），让 DSH 刷新并读取新出现的 `AGENTS.md` 与 `.dsh\skills\`，然后即可直接发零件图使用。
5. 若 ZIP 附件只读也没问题，助手只需读取它并把内容解压到当前目录；最终 `.dsh\skills`、`sw_pipeline`、`AGENTS.md` 必须在工作区根目录，而不是留在 ZIP 或某个子文件夹里。若上传附件的 DSH 将文件放在工作区外，助手只需根据附件路径读取 ZIP，结果仍写入当前工作区。

> DSH 不会在“只上传文件、不说话”时自动执行脚本；那**一句话安装指令**或点发送是必要的触发动作。之后每次使用零件图技能是自动的，不需要再发安装口令。

### 方式 B：手动解压后当工作区（没有上传入口时）

1. 把 ZIP 解压到任意可写目录，例如 `D:\DSH-Workspaces\SolidWorks零件图转模型`；由于本包是扁平根，该目录里应直接有 `AGENTS.md`、`.dsh\skills\`、`sw_pipeline\`。
2. 在 DSH 中新建/添加工作区，选中这个目录本身（不是父目录）；桌面端若支持可直接拖这个已解压文件夹。
3. 在新会话发 `请安装这个工作区`。此时 `solidworks-workspace-setup` 自动触发，助手同样运行 `python sw_pipeline\workspace_doctor.py --install`。

### 两种方式的共同结果

自检会检查工作区文件、项目技能格式、Python依赖，连接本机 SolidWorks 读取 `RevisionNumber`，动态加载该主版本对应的 pywin32 COM 包装。成功后写两个**本机专属**文件：

- `.dsh\workspace-installed.json`：首次安装自检快照；
- `.dsh\environment-profile.json`：本机已验证的驱动画像（SolidWorks版本/COM typelib/wrapper方法、Python路径、最后成功记录）。

若缺 Python 包，助手会说明并用 `requirements.txt` 指导安装；缺 SolidWorks会直接报告。**其它年份桌面版不会在安装时被硬拒绝：只要其桌面COM接口能提供主版本号并可由 pywin32 gencache 生成匹配包装，就会尝试自适应；无法完成时报告具体错误，不谎称已验证。** 不需要把本包复制到 DSH 安装目录或用户全局 skills 目录。

## 3. 使用（之后每次）

在已打开本工作区的任意新会话里，直接发零件图（PNG/截图；PDF 可先转成图页）并说例如：

> 帮我把这张零件图转成 SolidWorks 模型，优先用原生阵列/对称方式建模。

自动流程：

- `AGENTS.md` 与模型技能目录里的 `solidworks-part-drawing-to-model`（description/whenToUse 覆盖“零件图/工程图/三视图/剖视图/带尺寸图片PDF/SolidWorks转模型”）会令助手先加载本技能。
- 助手按 `SKILL.md` 读图、列尺寸证据、拆特征、新建 `<零件名>\v1\part_*.py`，运行 `python sw_pipeline\run_part.py "<零件名>\v1\part_xxx.py"`。
- 成功交付：原生 **SLDPRT**、STEP、核验/参数联动/STEP JSON、摘要、等轴测预览以及必要时补充审计记录，均在 `<零件名>\v1\`（或新版本 `v2\`…）。
- **注意：批量流水线会关闭 SolidWorks 中全部已打开文档。** 运行前请先保存其它工作；助手也会先备份本工作区内已打开的脏文档到 `<零件名>\_wip\`。
- **成功一次后复用本机方法**：下一次调用时 `sw_helpers` 自动读取 `.dsh\environment-profile.json`，按画像里本机 SolidWorks 版本直接复用已生成的 gencache 包装，不重新安装/全量探测；仅做正常 COM 连接与每张图各自的几何核验。若 SolidWorks 升级、Python 更换、画像缺失或驱动报错，则自动重新探测并更新画像；模型流水线全项通过后 `runner` 会把 `lastSuccess`/成功次数写回画像（只在本工作区）。换电脑或移动工作区后画像路径/版本会重新识别，不能直接跨机使用。

首次使用想确认技能已被发现：新开一个会话后问“当前工作区有哪些可用 skill？”应能看到 `solidworks-part-drawing-to-model` 与 `solidworks-workspace-setup`。若之前已经开了旧会话，建议新开会话让它读取该工作区的技能目录。

## 4. 包里有什么

| 路径 | 内容 |
|---|---|
| `开始安装.md` | **给DSH助手的上传即装引导**：把ZIP内容直接解到当前工作区根→doctor安装→告知新会话使用 |
| `.dsh\skills\solidworks-part-drawing-to-model\SKILL.md` | 主技能：触发描述、读图→建模→核验→交付硬流程 |
| `.dsh\skills\solidworks-part-drawing-to-model\references\` | `reading-and-evidence.md` 读图证据；`pipeline-and-template.md` 流水线/模板；`native-patterns.md` 原生阵列与镜像实测经验 |
| `.dsh\skills\solidworks-workspace-setup\SKILL.md` | 安装/初始化自检技能，仅本工作区 |
| `sw_pipeline\` | 通用 Python COM 工具链：`sw_helpers.py`、`env_profile.py`（动态typelib/本机画像）、`runner.py`、`run_part.py`、`preflight.py`、`preview.py`、`native_patterns.py`、`workspace_doctor.py`、说明与经验 |
| `L型支架\v2\part_L_bracket.py` | 较简单的参数化模板（基础拉伸/孔/倒角特征） |
| `轴承夹座\` | 完整已验证样例：原图、v2 零件模块、SLDPRT、STEP、预览、修改指南、读图证据、核验与编辑联动实测 JSON |
| `AGENTS.md` | 工作区常驻规则，含自动技能路由、目录/版本约定 |
| `requirements.txt` / `VERSION.json` | Python依赖、包版本与实测环境 |

### 参考样例的能力

`轴承夹座 v2` 名义几何：单实体、47面、7张全定义草图、23条方程式；4阶段参数联动和3组补充编辑实测通过；完整流水线在2020基线实测约 **394.5秒**。它用了 **2个原生圆周阵列 + 1个共享线性阵列 + 1个原生镜像 + 草图对称种子**；重复孔草图从 v1 的25个直接孔尺寸降为16个种子尺寸。详见 `轴承夹座\v2\参数化修改指南.md` 与 `读图证据表.md`。

## 5. 只在本工作区生效 / 卸载 / 升级

- 主技能和安装技能位于**当前工作区的 `.dsh\skills\`**；DSH 的项目技能发现优先读取 `<工作区>\.dsh\skills`。没有文件被写入 `%USERPROFILE%\.dsh\skills`、DSH 安装目录或系统设置。
- **本机画像不随包分发**：分享ZIP不包含 `.dsh\workspace-installed.json`、`.dsh\environment-profile.json` 或 `sw_pipeline\_preflight_cache.json`；这些由每台机器首次安装/首次运行自动生成，因此不会把别人的Python路径、SolidWorks版本或暂存结果当成自己的环境。
- 复制/分享整个工作区文件夹即可；删掉该工作区或不再在 DSH 注册即可停用。若安装时额外 `pip install` 过 Python 包，它们属于用户 Python 环境，需要时自行卸载。
- 升级时保留自己的零件文件夹和新版本；把新包 `.dsh\skills`、`sw_pipeline\`、`AGENTS.md` 合并即可。不要覆盖历史模型版本。

## 6. 常见问题

- **技能没自动调用**：确认 DSH 当前工作区是解压根目录且 `.dsh\skills\solidworks-part-drawing-to-model\SKILL.md` 存在；新开会话；或直接说“请使用 solidworks-part-drawing-to-model 技能”。也检查 `.dsh\workspace-installed.json` 是否存在。
- **`python` 找不到/缺模块**：让助手运行 `sw_pipeline\workspace_doctor.py --json` 看缺失项，再用带 pywin32 的 Python 或 `python -m pip install -r requirements.txt`。
- **SolidWorks COM 失败/其它版本未适配**：确认本机能启动桌面版 SolidWorks、许可正常，关闭残留 `SLDWORKS` 后让助手重跑 `workspace_doctor.py --install` 和 `env_profile.py` 探测。若提示无法生成/加载该版本 typelib，把完整错误和 SolidWorks `RevisionNumber` 反馈给维护者；当前只对2020 SP0做过本次实机核验，不能保证很老/受限/非桌面版。
- **会不会每次重新校验？** 不会重跑完整安装探测。正常每次导入只按画像匹配版本并连接 SolidWorks，使用的仍是本机成功的缓存方法；每张新图仍必须做自己的读图/建模/重开与参数核验，这是防止模型做错的必要步骤，与环境污染探测不同。
- **不要**在无核验的情况下手工删/改交付 SLDPRT；用 `sw_pipeline\run_part.py` 重建新版本，保留失败日志。
