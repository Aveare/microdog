---
name: solidworks-part-drawing-to-model
description: "当用户提供机械零件图、工程图、三视图、剖视图或带尺寸的图片/PDF，或要求用SolidWorks把零件图转成三维模型、复原零件、生成原生SLDPRT时，必须优先加载并使用本技能。它使用本工作区自带的Python COM流水线和原生阵列/镜像模板，完成读图证据、参数化建模、保存重开核验、参数联动及预览/STEP交付。"
whenToUse: "用户给出零件工程图、三视图、剖视图、带尺寸的图片或PDF，或要求按图建模、工程图转三维、生成/修改SolidWorks零件时。"
metadata:
  version: "1.2.0"
  scope: "project"
  updated: "2026-12-22"
  tested: "Windows x64 + DeepSeek Harness 0.3.0-rc.3 + SolidWorks 2020 SP0 + Python 3.9"
---

# SolidWorks 零件图 → 原生三维模型

本技能只在本工作区生效。它把“读图 → 参数化建模 → 实机核验 → 交付”的已验证流程交给当前工作区的工具链；所有脚本与模板都已经在工作区内，不依赖或修改全局 skill。自 v1.1.0 起支持**按本机 SolidWorks 版本自适应选择驱动，并缓存本机成功方法供下次直接复用**；v1.2.0 包支持上传ZIP后由助手直接解压安装到空白工作区。

## 何时用、先读什么

- 用户给机械零件图/三视图/剖视图/带尺寸的图片或 PDF，或要求按图用 SolidWorks 建模、转 SLDPRT、修改已有按图零件时，**先调用本技能再动手**。
- 开始前读：
  - `references/reading-and-evidence.md`：读图、投影、尺寸证据分类和防误读。
  - `references/pipeline-and-template.md`：目录、模板字段、运行命令、核验与交付硬门槛。
  - `references/native-patterns.md`：**重复孔组优先用原生圆周/线性阵列、镜像和草图对称**；包含 SW2020 实测选择标记、方向坑。
- 工作区根目录（本技能目录向上三层）为本工作区；根目录的 `AGENTS.md` 与 `sw_pipeline\说明.md` 同时适用。用文件工具读，不要凭记忆猜脚本接口。

## 环境和安装

- 唯一实机基线：Windows x64、SolidWorks 2020 SP0（COM typelib 28）、Python 3.9（能 `import win32com, pythoncom, PIL, numpy`）、DeepSeek Harness 0.3.0-rc.3。**一般要求：Windows 桌面版可COM自动化的 SolidWorks + Python 3.9+ + 依赖**；其他 SolidWorks 年份/版本由 `env_profile` 按本机 `RevisionNumber` 动态选择，不保证全部历史/受限/纯查看器版本，未实机验过的版本必须如实说明。
- **本机画像复用（不要每次重新安装/全量探测）**：首次安装或用户说“安装/初始化/检查环境”时，调用项目内 `solidworks-workspace-setup` 技能运行 `python sw_pipeline\workspace_doctor.py --install`，它会探测本机 SolidWorks 版本并写 `.dsh\workspace-installed.json` 与 `.dsh\environment-profile.json`。之后同一工作区再次建模时，如果 `.dsh\environment-profile.json` 存在且可读，直接进入建模；`sw_helpers` 导入时会重用画像里相同 SolidWorks 版本的 gencache 包装，仅做正常 COM 连接与每张图的几何核验，不重跑完整安装自检/依赖扫描/typelib生成。**只有画像缺失、COM包装加载失败、SolidWorks升级/Python变化导致版本不匹配，或用户主动要求检查环境时**，才重新运行安装自检/`env_profile.probe_environment` 并更新画像。模型流水线完全通过后 `runner` 会自动把 `lastSuccess` 写回画像。
- 画像只属于本机本工作区，含版本/路径/驱动方法，不含密码/许可证，**绝不能放进分享ZIP或复制给另一台电脑当作自己的环境**；分享ZIP不带 `.dsh\workspace-installed.json`、`.dsh\environment-profile.json`、`sw_pipeline\_preflight_cache.json`。不要安装全局 skill，不要把本技能复制到 `%USERPROFILE%\.dsh\skills`。
- 如果依赖缺失：先说明缺少项；Python 包可由用户确认后按 `requirements.txt` 安装；SolidWorks 必须由用户本机安装，不能伪造模型或宣称已实机核验。DSH可自动做常规pip安装/驱动选择，但不能凭空提供SolidWorks许可证或保证所有版本都兼容。

## 硬流程（不得跳步）

1. **读图与尺寸依据**
   - 把用户图纸原样复制为 `<零件名>\图纸_原图.png`（已有原图时不要覆盖；PDF/多页先按图页转换，保留原件）。零件未命名则按功能命名并在交付中说明。
   - 用可用的图像库在 `<零件名>\_wip\读图\` 生成 3–8 倍裁图、必要时叠网格；不要修改原件。看清视图数量与投影关系（第一角/第三角）、剖切位置、基准、哪些边是真实轮廓、哪些只是中心线/尺寸线。
   - 逐项列尺寸证据：**明确标注 / 比例还原 / 几何导出 / 暂定**。每个重复孔数清位置、角度、径、深、贯穿端，不可把孔距当外轮廓宽。标注与像素冲突以标注为准，并把取舍写进 `READING_NOTES`。
   - 对未注倒角、C 角、内圆圆角等，区分“书面通用技术要求”与“图上有投影依据的实际几何”；不要无依据给所有锐边加倒角。读图细节见 `references/reading-and-evidence.md`。
2. **先定参数化架构，再写脚本**
   - 先做主体、基准原点、主孔腔，再做次要孔组/槽/过渡；原点选孔轴线交线、对称中心或工艺基准，轴向写明。
   - **重复几何优先原生阵列/对称**：
     - 等角均布孔用种子草图＋`CirPattern`；
     - 等间距一维重复用种子＋`LPattern`；同位置不同直径/深度的孔可在同一种子草图定位，再用**一个**线性阵列同时复制多个切除；
     - 关于平面成对的孔用单种子＋`MirrorPattern`，草图内成对轮廓用等径/对称几何关系；
     - 非等角组合拆成逻辑阵列（如本包样例的“水平2孔圆周阵列＋对角4孔圆周阵列”），不要为套单一阵列改错孔位。
   - 跨特征联动才用方程式（对角线种子→节圆、沉孔种子→通孔种子、定位面→主体宽度/深度、边距→端面位置），不要用一堆独立X/Y尺寸逐孔定位。完整 API 标记/坑见 `references/native-patterns.md`。
   - 每张草图都必须由几何关系/驱动尺寸完全定义（`GetConstrainedStatus()==3`）；不要靠 `sgFIXED` 或固定实体收敛。辅助面/参考轴可隐藏但不要删，它们驱动后续阵列。
3. **版本化实现**
   - 新零件新建 `<零件名>\v1\`；修改已交付零件先复制到下一版本 `v2\`…并改 `VERSION`，**不覆盖历史版本**。
   - 从 `L型支架\v2\part_L_bracket.py`（简化模板）或本包已验证样例 `轴承夹座\v2\part_bearing_clamp.py`（复杂种子＋原生阵列/对称）开始，改 `NAME/VERSION/PARAMS/READING_NOTES/DIM_NAMES/FEATURE_DIM_NAMES/EXPECT_*/add_equations/PARAM_PHASES` 与 `build()`。函数接口/字段含义见 `references/pipeline-and-template.md`。
   - 所有 mm→API 传 `mm * MM`；尺寸输入弹窗必须关闭（`sw_helpers.connect` 已做）并保持 SolidWorks 可见。不要改 `C:\Users\...\.dsh\skills` 的全局技能。
4. **运行检查并实机生成**
   - 在根目录运行 `python sw_pipeline\run_part.py "<零件名>\vN\part_xxx.py"`；默认产出 SLDPRT + STEP + 核验/参数联动/STEP JSON + `摘要.md` + 预览。
   - **该流水线会关闭 SolidWorks 中所有已打开文档。** 运行前若用户有打开的脏文档：先用 COM `doc.SaveAs3(<本零件>\_wip\用户编辑快照_<时间>.SLDPRT,0,1)` 备份到本工作区，确认原文件哈希未变，再继续；不要把未保存内容丢掉。
   - 不要为赶时间用 `--skip-param`、`--sldprt-only` 或关闭完全定义/重开核验。用户明确只需 SLDPRT 时，仍保留自动核验。
5. **重开核验、参数联动与补充审计**
   - 至少：保存→关闭→重开；单实体；全部草图状态=3；全部实体/阵列/镜像特征 `GetErrorCode2()==(0,False)`；包围盒/体积/面积/关键圆柱面半径、位置、深度与图纸一致；方程数量符合；在内存中试改2–4组关键参数并恢复（关闭不保存），核对几何/状态，最终 SLDPRT SHA256 未因测试改变。
   - 检查 `运行日志.txt` 与核验 JSON，不只看最后一行 `PIPELINE PASS`：每个参数阶段 `volume_mm3` 不得为 None，预览文件必须真实更新且可查看；SW/Python COM 偶发 `GetMassProperties()` 返 None、`Remote procedure call failed` 时应判定此次核验不完整，结束残留进程后新进程重跑。
   - 原生阵列须额外核对实例数/间距/方向/错误码与真实生成孔的半径/包围盒/覆盖范围。改参后 SolidWorks可能合并/拆分相交圆柱面片数，**不要只把名义状态的面片数当所有配置的不变量**；按直径/轴位/范围/覆盖和体积验证。进一步见 `references/native-patterns.md`。
   - v1.1.0 `runner.py` 已把参数阶段 `volume=None` 与预览失败判为硬失败。若结果仍异常，按 `env_profile` 失效重探流程：结束残留进程→重新连接检测本机版本→更新本机画像→新进程重跑，不把缓存中的旧成功状态当作当前模型已通过。
6. **交付**
   - 必须呈现原生 SLDPRT（主交付）及绝对路径可点击链接；预览图用 Markdown 嵌入便于肉眼核对；STEP/核验 JSON/摘要/修改指南留在版本目录并在答复引用。
   - 中文简要说明：命名依据、关键尺寸/朝向、用到的阵列/对称/方程式入口、已做核验（重开/完全定义/参数联动/补充审计）、真实未验证项（材料、强度/有限元、实物试装、非名义公差、真实螺旋牙型等）。不要把装饰螺纹称为实体螺纹，不把 CAD 读数说成设计重量或强度合格。

## 质量底线

- 不编造尺寸或验证结果；无法读清或无法推导且影响功能的矛盾先询问用户并记录待定。
- 不覆盖历史版本；不把失败的中途结果当交付；`.SLDPRT`、`.step`、预览与最终摘要必须来自同一版已核验交付文件。
- 不要自行修改 `sw_pipeline\runner.py` 的通过条件来“消掉”失败；可记录工具问题并在最终答复中如实披露。
- 具体踩坑、参数化联动案例、SW2020 API 签名和本机驱动画像/失效重探机制见 `references/native-patterns.md`；需要诊断时先查该文档与工作区 `sw_pipeline\env_profile.py`、`sw_pipeline\经验_原生阵列与对称.md`。
