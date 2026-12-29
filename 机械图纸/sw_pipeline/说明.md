# sw_pipeline —— 优化版 2D 图转 SolidWorks 零件流水线

一条命令：`python sw_pipeline\run_part.py <part_module.py> [--sldprt-only] [--no-preview] [--skip-param]`

**默认产出**：SLDPRT + STEP + `_核验.json` + `_参数联动.json` + `_STEP核对.json` + `摘要.md` + 单张等轴测预览（`预览图\NAME_VERSION_等轴测.png`）。验证始终在内部执行：草图状态、特征错误、关闭重开核验、内存参数联动、SHA256 确认交付文件未被改动。

| 选项 | 作用 |
|---|---|
| （默认） | 上述一整套产物（用户只需要 SLDPRT 时，其余文件留在同一版本文件夹里，不必逐个呈现） |
| `--sldprt-only` | 只保留 SLDPRT 作为交付物（内部验证照跑；实测总耗时与默认差别不大） |
| `--no-preview` | 不生成等轴测预览 |
| `--skip-param` | 跳过内存参数联动测试（约省 40 s；常规不建议） |

`--full` / `--preview` 仍然接受，只是兼容旧命令（现在已是默认行为）。

**不做**（项目已明确）：解析体积/表面积校核、四视图预览、长建模说明。

## 目录约定（通用规则，详见工作区根目录 `AGENTS.md`）

- 根目录只放：`AGENTS.md`、`sw_pipeline\`、每个零件一个文件夹 `零件名\`、`_archive\`。
- 一个零件一个文件夹：`<零件名>\`；图纸放 `<零件名>\图纸_原图.png`；每个版本一个子文件夹 `v1\`、`v2\`……，内含 part 模块、全部产物、`预览图\`、`运行日志.txt`。
- 历史版本只读不覆盖；新版本复制 part 模块到新的 `v<N>\` 并改 `VERSION`。
- 现有结构：`L型支架\v1`、`L型支架\v2`、`U槽板\v1`、`U槽板\v2`、`弧顶连接板\v1`、`法兰轴套\v1`、`轴承夹座\v1`（直接坐标孔草图）、`轴承夹座\v2`（原生阵列／镜像重构）等，通用工具层 `sw_pipeline\`。

## 流水线做什么

预检缓存 → 建模（每条草图关系加完即核对关系数，失败自动换新文档重试一次）→ 命名驱动尺寸 → 保存 SLDPRT → 写方程式 → 再保存 → 导出 STEP → 关闭重开核验 → 参数联动（在重开文档内存中试改、不保存，SHA256 确认交付文件未变）→ 单张等轴测预览 → STEP 文本核对 → 自动短摘要。

## 文件

| 文件 | 作用 |
|---|---|
| `sw_helpers.py` | COM 包装、草图/尺寸辅助（关系计数校验、原点锚定校验）、测量与读取 |
| `preflight.py` | 环境预检与缓存（`_preflight_cache.json`：SolidWorks 版本 + 前/上/右视草图坐标映射） |
| `runner.py` | 通用流水线（构建重试、重开核验、STEP 核对、内存参数联动、摘要） |
| `preview.py` | 单张等轴测截图（自适应横/纵输出避免裁边） |
| `env_profile.py` | **本机驱动自适应**：按实际 SolidWorks RevisionNumber 动态加载 pywin32 gencache 包装，不写死 typelib 28；成功画像写 `<工作区>/.dsh/environment-profile.json` 供下次复用（每机本地，不进分享ZIP） |
| `native_patterns.py` | **原生阵列／镜像辅助**：参考轴、圆周阵列、线性阵列、镜像（SW2020已实测的调用序列，详见下方经验文档） |
| `经验_原生阵列与对称.md` | **经验沉淀**：原生阵列/镜像的标记、方向、多特征共享阵列、草图对称种子、定位面随动与参数化复核经验 |
| `workspace_doctor.py` | 工作区/依赖/SolidWorks自检；`--install` 写本机安装状态与可复用环境画像（不修改全局skill） |
| `run_part.py` | 命令行入口 |

## 新增一个零件

1. 新建 `<零件名>\v1\`，把图纸放到 `<零件名>\图纸_原图.png`。
2. 复制 `L型支架\v2\part_L_bracket.py` 到 `<零件名>\v1\part_xxx.py`，改 `NAME/VERSION`、参数、`build()`、`DIM_NAMES`、`FEATURE_DIM_NAMES`、`EXPECT_*`、`add_equations()`、`PARAM_PHASES`、`READING_NOTES`。
3. 运行 `python sw_pipeline\run_part.py "<零件名>\v1\part_xxx.py"`；产物写到 part 模块所在目录。

## 原生阵列／镜像建模（推荐用于重复孔组）

- 重复孔先找“扇区/列方向”：能用一个种子＋原生 `CirPattern`/`LPattern`/`MirrorPattern` 表达的，不要在每个圆上逐个标 X/Y。
- 圆周阵列：方向轴 Mark=1、特征 Mark=4；本机用 `FeatureCircularPattern4`，等角总角用 `EqualSpacing=True`，Spacing 传总弧度。
- 线性阵列：方向轴 Mark=1、特征 Mark=4；SW2020 用 `FeatureLinearPattern5` 在 Z 轴上需 `FlipDir1=True` 才向 −Z；一个阵列可同时复制多个切除。
- 镜像：特征 Mark=1、镜像面 Mark=2；`InsertMirrorFeature(False,False,True,False)` 已验证。
- 参考轴：Z 轴是上视∩右视；`InsertAxis2` 返回 bool，需从特征树取新 `RefAxis` 再改名。辅助面/轴交付前隐藏，但供阵列使用的不能删。
- 详细踩坑、验收清单与轴承夹座 v1→v2 提速实测见 **[经验_原生阵列与对称.md](经验_原生阵列与对称.md)**；完整可运行实例见 `轴承夹座\v2\part_bearing_clamp.py` 与 `轴承夹座\v2\参数化修改指南.md`。
- 注意：流水线最后一行 PASS 不能代替人工检查阶段 volume 非 None、预览文件实际更新；本次 v2 第一遍曾出现 COM 瞬时异常而 runner 仍打印 PASS，重跑后干净通过。该问题已记录在经验文档第5节。

## 版本自适应与本机驱动缓存

- `sw_helpers.py` 导入时调用 `env_profile.probe_environment()`：先用 `Dispatch("SldWorks.Application")` 读本机 RevisionNumber（例：28.0.0→major 28），优先复用 `.dsh\environment-profile.json` 中同版本的 gencache 包装，缺失才 `EnsureModule` 生成；SolidWorks 升级/画像失效时自动重新探测并更新。**仅 SW2020 SP0 在本机实跑验证，其他桌面版本为自适应支持而非已逐一实机验证。**
- `workspace_doctor.py --install` 首次记录 `.dsh\workspace-installed.json` 与 `.dsh\environment-profile.json`；之后主流程每次导入只做轻量版本匹配和正常连接，不重跑完整安装探测。
- `runner.py` 完整核验PASS后调用 `env_profile.mark_run_success()` 把成功时间/次数写回本机画像；并已把「参数阶段 volume=None」「预览失败」改为硬失败，不再被最后一行 PASS 掩盖。

## 读图口径检查清单（建模前约 1 分钟）

- 明确标注 vs 常识假设：半径、厚度、孔是否自洽？同一处标注是否有矛盾？
- 尺寸界线落在哪个面/边/中心线？链式尺寸能否闭合？
- 投影关系（第一角/第三角）、朝向与镜像。
- 标注与图面比例冲突时以标注为准并记录；影响功能的矛盾先确认，或保留参数开关。
- 把口径决定写进 `READING_NOTES`。

## 耗时（本机实测，SolidWorks 2020，预检缓存命中）

- 默认全套（含 STEP、JSON、摘要、预览）：约 126 s（建模约 52 s，方程式/保存/STEP/重开核验约 31 s，内存联动约 38 s，预览约 1 s）。
- `--sldprt-only`：约 124 s；与默认几乎无差别（SolidWorks API 单次调用延迟占主导，STEP/JSON/摘要/预览合计只占几秒）。
- 不同次运行会波动 ±20 s。`--skip-param` 可再省约 40 s。首次运行、删除缓存或升级 SolidWorks 后，多约 1 分钟平面映射探测。
