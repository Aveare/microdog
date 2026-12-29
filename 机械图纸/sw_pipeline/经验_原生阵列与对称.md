# 原生阵列／对称重构经验（来源：轴承夹座 v1 → v2）

> 目标：把“每个重复孔都画在草图上、用坐标尺寸逐个定位”的模型，重构为“**少量种子＋原生阵列/镜像＋草图对称关系**”。后续有重复孔/槽的零件可先参考本页，再参考已验证实例 `轴承夹座\v2\part_bearing_clamp.py` 与 `轴承夹座\v2\参数化修改指南.md`。
>
> 可复用的调用封装见 `sw_pipeline\native_patterns.py`；其中调用序列来自 SolidWorks 2020 SP0 上实跑通过的 v2，不是未验证的 API 猜测。

## 1. 什么该用阵列／对称，什么该保留跨特征方程式

- 重复几何（孔组、槽组、齿等）：优先原生特征阵列（`CirPattern`、`LPattern`）或 `MirrorPattern`；草图内部成对的位置优先几何对称关系（`sgSYMMETRIC`、等径、水平/垂直对齐等）。
- 跨特征、无直接草图线可标注的联动才用方程式：如沉孔种子跟通孔种子的排距/列位置、对角种子坐标跟节圆半径、辅助定位面偏移跟主体宽/深、脚板孔心跟端面边距。
- 方程式不是重建耗时主因。本机 v2 共47面/7草图/23方程，完整流水线394.5s；v1约434～438s。v2省时约40多秒主要来自“5张种子草图16个种子尺寸”替代了v1“4张重复孔草图的25个直接孔尺寸”、减少了草图实体/尺寸/API调用，不是少算了几条方程。方程写入本身只约数秒。
- 如果用户要求“无方程式”，仍可用几何约束完成，但通常开发/改图更慢且更易漏改；应作为单独版本分支，不覆盖已验证版本。

## 2. SolidWorks 2020 原生阵列／镜像实测接口

### 2.1 参考轴: 基准面配对别选错

SolidWorks 默认面：Front=XY(Z=0)、Top=XZ(Y=0)、Right=YZ(X=0)。

- **Z轴**（本件所有阵列用） = `Top` ∩ `Right`。
- Y轴 = `Front` ∩ `Right`；X轴 = `Top` ∩ `Front`。

`IModelDoc2.InsertAxis2(True)` 只返回 bool，不返回特征；重建后从特征树找新增的 `GetTypeName2()=="RefAxis"`，再改名（如 `05_参考轴_主孔中心Z`）。实测若误选 Front+Right 得到Y轴，圆周阵列仍返回 `CirPattern` 且可能无报错，但只能产生部分/错误孔位。**必须验证圆柱面位置/数量或体积差，不能只看返回对象或错误码。**

### 2.2 圆周阵列

```python
doc.FeatureManager.FeatureCircularPattern4(
    count, math.radians(total_angle), False, axis_name,
    False,   # GeometryPattern=False，求解完整特征
    True,    # EqualSpacing=True；此时 Spacing 传总角(rad)
    False)   # VaryInstance
```

- 选择标记：**方向轴 Mark=1，被阵列特征 Mark=4**。先清选择，再选轴，再按顺序 append 特征。
- `total_angle=2π, count=4` → 绕轴每90°一个，共4个（含种子）；`count=2` → 0°/180°。
- 非均匀角距不能硬用单一等角圆周阵列：本件六孔为0°/45°/135°/180°/225°/315°（不是60°等分），故拆成两组种子：
  - 水平种子0° → `CirPattern` 2实例/360°（0°、180°）；
  - 对角种子45° → `CirPattern` 4实例/360°（45°、135°、225°、315°）。
- 改 `ICircularPatternFeatureData` 的 `TotalInstances`、`Spacing`、`EqualSpacing`、`GeometryPattern` 可读定义；本机 `pf.GetDefinition()` 返回该对象。

### 2.3 线性阵列

```python
doc.FeatureManager.FeatureLinearPattern5(
    count, spacing_m * MM,
    1, 0.0,                    # 不使用Direction2
    True, False,               # FlipDir1=True → 从 Top∩Right 的+Z轴翻转得到−Z复制
    "", "",                    # DName1/DName2：用参考轴时为空串(已验证)
    False, False,              # GeometryPattern=False, VaryInstance=False
    False,False,False,False,False,False,False,False,  # offset/ctrl/centroid/reverse均不用
    0.0,0.0,False,False)
```

- 方向参考轴 **Mark=1**，被阵列特征 **Mark=4**，与圆周阵列相同。
- **本机 SW2020 实测方向很重要**：Top∩Right参考轴下 `FlipDir1=False` 时阵列返回特征但 `GetErrorCode2()` 为 `(51, True)` 且几何未增长；`FlipDir1=True` 时正确沿−Z，error=0。移植到其它版本/方向须重新验证。
- 一个 `LPattern` 可以同时选择多个切除特征：v2 把“上下对称的两排Φ3.4通孔种子切除”和“同位置的Φ6沉孔种子切除”一起作为两个源特征，一个阵列同时复制两类孔；之后改列距只改这一个阵列即可，两者不会失配。
- `ILinearPatternFeatureData` 可读 `D1TotalInstances`、`D1Spacing`（米）、`D1ReverseDirection`、`D2TotalInstances`、`GeometryPattern`。
- 只改阵列间距的实测：通过该特征的显示尺寸 `D3` 读取16mm，`SetSystemValue2(18*MM,2)` 后重建，定义 `D1Spacing` 变0.018m，Φ3.4短直段和Φ6沉孔第二列都从Z−11同步移到Z−13。实例数D1显示值不是普通mm长度，勿用普通长度假设直接写；批量改数宜优先改 `ILinearPatternFeatureData` 或 UI。

### 2.4 镜像特征

```python
doc.FeatureManager.InsertMirrorFeature(False, False, True, False)
# BMirrorBody=False, GeometryPattern=False, Merge=True, Knit=False
```

- 选择标记和阵列不同：**源特征 Mark=1，镜像基准面 Mark=2**；第一源用 append=False，其余 append=True。
- 本件只画上视基准面（XZ）上 Z=+10 的单个脚板孔种子切除，关于标准 `前视基准面`（Z=0，Mark=2）镜像，得到 Z=−10 的第二孔，仍为单实体。
- 返回特征类型 `MirrorPattern`。只改种子直径/坐标/端面距离，镜像孔就自动跟随，不必维护两个相同草图。

## 3. 草图内的对称种子

适用：一组重复位置只取一个“列”在上排，另一排关于中心线镜像。v2侧孔种子：

- 在右视基准面（u=−Z，v=Y）或从右端面偏移的平行面上，先建水平构造中心线 `(0,0)→(SYM_AXIS_LEN,0)`；
- `origin_relation(axis.start, sgCOINCIDENT)` 或 `anchor_to_origin` 锚定真实原点；`sgHORIZONTAL`；尺寸其长度使其完全定义；
- 建两个等径圆 `(u_col, +pitch/2)` 与 `(u_col, -pitch/2)`；加 `sgSAMELENGTH`；
- 加 `s.add_relation([c_top.center, c_bot.center, axis.seg], "sgSYMMETRIC", ...)`；
- 只标排距（两点竖直尺寸）、列中心水平距（原点到上圆心）、直径。完全定义状态 `3`。

效果：改排距15→18，上/下圆自动到Y=±9；位于沉孔的平行草图用方程跟随排距、列中心，无需重复标。不要用给两圆各自独立标Y坐标的旧写法，那会把对称意图丢掉。

## 4. 参数化修改容易忽略的联动点

- **盲切起始面也要随主体动**：v1的右端沉孔起始偏移面固定X+20；若主体半宽改大，外面会留下新肉皮，沉孔不再开出到新表面。v2把 `定位面_右端X正20` 的偏移尺寸命名并由 `主体半宽右边` 方程驱动；同理 `定位面_前端Z正18` 偏移由拉伸深度/2驱动，深度36→40时前定位面自动到Z+20，M4孔仍从新表面向内深10。
- 偏移面/拉伸的特征尺寸也能被 `dims_of_feature` 读到并在 `FEATURE_DIM_NAMES` 改名后用于方程；这是让辅助基准随主尺寸联动的可靠做法。

## 5. 复核经验

- 原生阵列“建出来”不等于正确：至少检查特征类型与定义（`CirPattern/LPattern/MirrorPattern`、实例数、间距、方向）、错误码 `(0,False)`、实际生成圆柱面的半径/位置/包围盒/数量、体积相对改前的变化。
- **参数配置改变时面片数可能变化**：名义图纸上Φ6沉孔壁每孔左右壁各一段共8片；把侧孔排距/列中心/直径一起改后，SW把同一孔两侧的壁面报告为4个多区域圆柱面，但半径6.4、每个位置从孔底X−15到右外表面X+20的覆盖范围完全正确，体积/无错误也一致。参数化检查应断言半径、轴位、端点范围与覆盖，不必把“固定8片”当所有配置的硬不变量。名义状态仍记录21个圆柱面/47面。
- 每改一次关键参数在内存重建并读回几何，关闭不保存，再比较交付文件SHA256。v2报告了4阶段累计参数联动 + 3组独立编辑实测（见 `轴承夹座\v2\轴承夹座_v2_参数化阵列复核.json`）。
- **流水线自身注意点（已在分享包v1.1.0修复）**：第一遍v2运行时，SolidWorks一次性长时间调用后出现某个参数阶段 `GetMassProperties()` 暂时返回 `None`，随后预览 `OpenDoc` RPC失败，但旧 `runner.py` 当时仍打印了`PIPELINE PASS`。处理：终止残留SolidWorks进程，新进程重跑完整流水线后干净通过。之后 `runner.py` 已把「参数阶段 `volume_mm3 is None`」及「请求了预览但预览失败」都判为硬失败；仍建议人工看日志/预图是否更新。
- 自动生成后若又手动修改摘要/说明，交付文件的哈希仍以最终SLDPRT为准；`_参数联动.json`里的hash是参数测试当时的中间保存，预览再保存后最终文件哈希可能不同，复核脚本应重新记录最终值。
- 运行流水线前如SolidWorks中有用户未保存的脏文档：先用 `SaveAs3` 另存到本零件 `_wip` 备份，再继续；不要关闭或覆盖未保存内容。

## 6. 相关已验证文件

- `轴承夹座\v2\part_bearing_clamp.py`：完整参考实现（含原生特征、方程、参数阶段）。
- `轴承夹座\v2\参数化修改指南.md`：面向用户的编辑入口与特征树说明。
- `轴承夹座\v2\轴承夹座_v2_几何复核.json`：重开后的逐面孔径/深度/位置与模式特征定义13项检查。
- `轴承夹座\v2\轴承夹座_v2_参数化阵列复核.json`：三组编辑联动实测（孔系种子、外形/深度、直接改LPattern列距）。
- 本分享包收录 `轴承夹座\v2` 的核验、参数联动、STEP核对、几何复核、参数化阵列复核 JSON 作为验收样例；内部试验脚本/运行日志不随包分发。
- `sw_pipeline\native_patterns.py`：从 v2 提炼的通用数组/镜像/参考轴辅助。

## 7. 不同机器的驱动自适应与本机画像

- **不要写死 COM typelib 版本**：旧版 `GetModuleForTypelib(TLB_GUID,0,28,0)` 只对应 SW2020(major 28)。新版 `sw_pipeline\env_profile.py` 在导入 `sw_helpers` 时先 `Dispatch("SldWorks.Application")` 从 `RevisionNumber` 取实际 major；先尝试本机画像同版本缓存/已生成包装，无则 `gencache.EnsureModule(TLB_GUID,0,major,minor)` 生成对应包装。
- **复用本机成功方法**：首次成功探测/安装写本工作区 `.dsh\environment-profile.json`（仅非敏感版本/路径/驱动方法/最后成功信息）。下次调用先按画像复用 gencache 包装，仅做必要的版本匹配与正常COM连接，不重新跑完整安装探测。SolidWorks升级、Python环境更换、画像缺失或包装加载失败时自动重新探测并更新；分享ZIP不带该文件。
- **模型核验不能省**：缓存的是环境驱动，不是“上次模型已通过”。每次按图建模仍需完整重开、草图/特征、尺寸/孔位及参数联动核验。`workspace_doctor --install`写安装状态与画像；`runner`核验PASS后 `mark_run_success`记录成功时间/次数。
- **通用不等于全部实机验证**：目前基线仍为Windows x64+SW2020 SP0+Python3.9；其他Windows桌面版SolidWorks走同一COM自动化接口自适应加载，但未逐版回归，必须如实向用户说明“自适应支持、未实机验证”，没有SolidWorks/仅查看器/非Windows不能凭skill变出来。
