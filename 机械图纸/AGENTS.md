# 工作区规则：SolidWorks 零件图转模型（项目内自包含）

本工作区自带全部建模流水线、经验文档和项目内技能 `.dsh\skills\`。不要把技能复制到用户全局目录，也不要依赖全局安装的 SolidWorks skill。版本 **1.2.0** 为上传即装扁平包，按本机 SolidWorks 版本自适应加载驱动。

## 自动技能路由（优先执行）

- 用户给出机械零件图、三视图、剖视图、带尺寸的图片/PDF，或要求把零件图转成 SolidWorks 模型、复原零件、修改本工作区的按图模型时，**先加载 `solidworks-part-drawing-to-model`**，再按其硬流程执行。
- 用户说“安装/初始化/配置这个工作区”“检查环境/依赖/SolidWorks是否可用”时，先加载 `solidworks-workspace-setup`，运行 `python sw_pipeline\workspace_doctor.py --install`，不要自行假定环境已装好。安装会写本机 `.dsh\environment-profile.json`。
- 若用户说“把上传的压缩包安装到当前工作区/请安装上传的ZIP”且当前目录为刚新建的空白DSH工作区：先读包内 `开始安装.md`；把上传ZIP内容直接解压到当前工作区根（不套子目录），再运行 `workspace_doctor.py --install`，成功后提示用户新开会话使用。这是普通终端安装，不要求技能先被DSH发现。
- 日常建模前只先读项目技能要求和本机画像是否存在；**画像存在且自检已通过时不要每次重跑 `workspace_doctor --install` 或完整版本/依赖扫描**。`sw_helpers` 导入会按实际 SolidWorks 版本自动尝试复用画像里的 gencache 包装，正常 COM 连接即可；若画像缺失、版本不匹配、包装加载/COM失败才重新探测并更新本机画像。模型本身的几何/重开/参数核验每次都做，不能省略。
- 未安装确认时：SolidWorks 未实机跑过的模型不得宣称已生成/已核验；不要编造验证结果。

## 目录约定（必须）

- 根目录只保留：`AGENTS.md`、`README_安装与使用.md`、`requirements.txt`、`VERSION.json`、`.dsh\`（项目技能）、`sw_pipeline\`（通用工具与经验）、示例 `L型支架\v2`、`轴承夹座\`、之后的每个零件一个文件夹。新产物不得散放在根目录。
- 每个零件一个文件夹 `<零件名>\`；图纸原件放根部 `图纸_原图.png`。每个版本独立 `v1\`、`v2\`…；版内放 `part_*.py`、SLDPRT、STEP、核验 JSON、摘要、预览图、运行日志。
- 历史版本只读，不覆盖。修改已有模型：新建下一版本目录，复制上一版模块并改 `VERSION` 和必要参数。试验/草稿放 `<零件名>\_wip\`，不混入交付版本。
- `sw_pipeline\` 只放通用代码/说明；`.dsh\skills\` 是本工作区被 DSH 自动发现的本地技能位置，保持其 `.dsh\skills\<kebab-name>\SKILL.md` 结构。

## 标准流水线

1. 读图：放大裁图、尺寸链闭合、证据分四类（明确标注/比例还原/几何导出/暂定），口径写入 `READING_NOTES`。
2. 参数化设计：主体→主孔→次要孔组；**重复几何优先原生阵列/对称**，跨特征联动才用方程式；每张草图完全定义，不能靠固定实体。先读 `sw_pipeline\经验_原生阵列与对称.md` 或技能 `references/native-patterns.md`。
3. 新零件建 `<零件名>\v1`，参考 `L型支架\v2\part_L_bracket.py` 模板；复杂原生阵列/镜像参考 `轴承夹座\v2\part_bearing_clamp.py`。改 `NAME/VERSION/PARAMS/READING_NOTES/DIM_NAMES/FEATURE_DIM_NAMES/EXPECT_*/add_equations/PARAM_PHASES/build()`。
4. 运行 `python sw_pipeline\run_part.py "<零件名>\vN\part_xxx.py"`。**流水线会关闭 SolidWorks 中所有已打开文档**：运行前提醒用户保存；若发现脏文档，先将其 `SaveAs3` 成 `_wip` 快照再继续。
5. 保存→关闭→重开核验：单实体、所有草图状态3、所有特征错误/警告为0、包围盒/半径/体积合格、参数联动各阶段体积非空；检查 `运行日志.txt` 中 verify/STEP/param 全 PASS 且预览图已实际更新。`PIPELINE PASS` 单独不够（历史实测偶发 volume=None/预览RPC失败却被忽略）；异常则新进程重跑，不交付未核验文件。
6. 交付 SLDPRT（必需，绝对路径可点击）；给预览图、关键尺寸/朝向/读图口径、阵列/方程入口、已做检查与真实未验证项。用户只需SLDPRT也保留同目录其余核验文件。

## 环境

- 基线实测：Windows x64、SolidWorks 2020 SP0（COM typelib 28）、Python 3.9 + pywin32 + Pillow + numpy。自 v1.1.0 起不再写死 typelib 28：`sw_pipeline\env_profile.py` 从本机 `RevisionNumber` 取主版本动态生成/加载匹配包装，其他 Windows 桌面版自适应但未逐版实机验证。需求版本见 `requirements.txt`；本机画像绝不随包分发。
- Python 脚本命令若 `python` 不可用，让用户用其带 pywin32 的 Python；勿自动安装 SolidWorks 或未经用户允许安装系统包。
- 详细说明：`开始安装.md`、`README_安装与使用.md`、`sw_pipeline\说明.md`、技能 references。项目本地经验只写在本工作区，不改全局 DSH/skill。
