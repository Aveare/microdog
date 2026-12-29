# MicroDuck 舵机上位机（脚本版 · mac / Windows 通用）

三页一体：**单舵机调试** / **总线总览（所有舵机）** / **烧录固件**。
完整使用说明、寄存器表、协议、接线和**短接**方法都在随包的
**`舵机使用说明书.md` / `.html`** 里（界面右上角 **📖 说明书** 一键打开）。

> 想要"别人双击就用、什么都不装"的版本？见 **免安装版**（`…_app.zip` / `…_exe.zip`）。
> 这一份是**脚本版**：功能完全一样，但对方要先装下面那几样东西。

---

## 一、别人用之前要装什么（照这张表做）

### macOS

| 要装什么 | 命令 / 说明 | 不装会怎样 |
|---|---|---|
| **Python 3（带 tkinter）** | 装 [python.org 版](https://www.python.org/downloads/macos/)（自带 Tk 8.6）；<br>Homebrew 的 python 要额外 `brew install python-tk` | 起不来：`ModuleNotFoundError: No module named 'tkinter'` |
| **pyserial** | `python3 -m pip install --user pyserial` | 起不来：连接串口时提示没有 serial |
| **openocd**（只有烧录要） | `brew install open-ocd` | 前两页正常；第 3 页点烧录会说找不到 openocd |
| 调试器 | CMSIS-DAP（免驱）或 ST-Link；**原厂锁片解锁只能用 CMSIS-DAP** | 烧录页连不上芯片 |

### Windows

| 要装什么 | 命令 / 说明 | 不装会怎样 |
|---|---|---|
| **Python 3（带 tkinter）** | [python.org 版](https://www.python.org/downloads/windows/)，安装时勾上 **tcl/tk** 和 **Add python.exe to PATH** | 起不来（没有 tkinter / 找不到 python） |
| **pyserial** | `python -m pip install pyserial` | 同上 |
| **openocd**（只有烧录要） | 下 [OpenOCD for Windows](https://github.com/openocd-org/openocd/releases)，解压后要么把 `openocd.exe` 放进本包的 `openocd\bin\`，要么设环境变量 `MICRODUCK_OPENOCD=D:\...\openocd.exe` | 前两页正常；烧录会说找不到 openocd |
| **ST-Link 驱动**（用 ST-Link 才要） | 装 STM32CubeProgrammer 或 ST-Link Utility 自带驱动 | 只插 USB 的 ST-Link 探测不到 |

> **串口**：Windows 上是 `COMx`，macOS 上是 `/dev/cu.usbmodem*` —— 界面会自动列出来（跨平台用
> `pyserial` 枚举，不再写死路径）。插上 USB-TTL 适配器后点【刷新】就行。
>
> **只做调试/看参数**（第 1、2 页）不需要 openocd，也不需要调试器。

---

## 二、怎么跑

**macOS**

1. 解压后进入 `microduck_servo_gui_mac/`；
2. **双击 `run_gui.command`**（本包在 Mac 上用系统 zip 打的，可执行位在，不用 chmod；
   万一被解压工具弄丢了，终端里 `chmod +x run_gui.command` 一次）；
3. 或命令行：`cd microduck_servo_gui_mac && python3 scs_gui.py`。

**Windows**

1. 解压后进入 `microduck_servo_gui_win\`；
2. **双击 `run_gui.bat`**；
3. 或命令行：`cd microduck_servo_gui_win && python scs_gui.py`。

---

## 三、包里都有什么

```
microduck_servo_gui_{mac,win}/
├── run_gui.command（mac）/ run_gui.bat（win）   ← 双击这个
├── scs_gui.py            上位机本体（三页：调试 / 总线总览 / 烧录）
├── flash_gui.py          第 3 页复用的烧录逻辑（也是网页版烧录工具的入口）
├── 舵机使用说明书.md/.html  完整说明书（界面右上角【📖 说明书】直接打开）
├── ours.bin              可直接烧的单文件镜像（bootloader + app，16128 字节）
├── samd10_servo/             ★ 固件（v8.04_dbg）：main.c + link.ld + fw_v8.04.bin（app→0x0C00）+ boot.bin（→0x0000）+ README_固件.md
├── setid.py / setreg.py / restore_cfg.py / cfgsnap.py / fwcheck.py   命令行小工具
├── dsu_erase.tcl / fix_userrow2.tcl / samd_local.cfg                解锁用（整片擦除 + 写熔丝）
└── loopback_test.py / md2html.py / requirements.txt
```

固件源码怎么编、怎么烧、接线和**短接**怎么弄：看 `samd10_servo/README_固件.md` 和说明书 §3/§5。

---

## 二、三页各干什么

### 第 1 页 单舵机调试
选串口（`/dev/cu.usbmodem*`）→ 波特率 **1000000** → 【连接】→ 填 ID → 【PING】。
能拖"目标位置"滑条（勾**拖动即发送**就是边拖边走）、设速度和加速度、开关扭矩、
实时刷新位置/速度/电压/温度/电流/占空比，下面还有力控（力矩模式、重力前馈、碰撞）和
整张寄存器表（点一行 → **底部显示这一行的完整说明**；【扫 0~127 全部】把固件里
没列过的地址也扫出来）。

### 第 2 页 总线总览
一次看**总线上所有舵机**：每颗一行（版本/模式/当前位置+进度条/速度/负载/电流/电压/温度），
每行一个目标位置滑条。还有 **随机同步发送**（一条 SYNC_WRITE 让所有舵机同时动，
可勾"连续演示"每 N ms 随机摆一次）—— 演示用很直观。

### 第 3 页 烧录固件
就是原来的烧录上位机，搬进来了：

| 模式 | 用途 |
|---|---|
| 自动（默认） | 已解锁 → **直接烧**（不动熔丝）；未解锁 → 自动解锁 |
| 只烧录 | 给自己烧过的舵机升级固件，**绝不动熔丝** |
| 强制解锁 + 烧录 | 全新原厂舵机第一次刷（**整片擦除**，不可恢复） |

点【▶ 一键烧录】→ 走 ①连接 →（必要时）②整片擦除 → ③写熔丝 → ④**断电重上电**（会停下来等你点【继续】）
→ ⑤烧录 → ⑥校验 → ⑦设 ID + 写标准配置 → ⑧快照。

★ 烧录时程序会**自动把串口断开**（SWD 会把内核停住，串口和它不能同时用），烧完自动接回。

---

## 三、包里都有什么

```
microduck_servo_gui_mac/
├── run_gui.command          ← 双击这个
├── scs_gui.py               ← 上位机本体（三页）
├── flash_gui.py             ← 第 3 页复用的烧录逻辑
├── 舵机使用说明书.md / .html ← 完整说明书（界面右上角按钮直接打开）
├── md2html.py               ← 改完 md 重新生成 html：python3 md2html.py 舵机使用说明书.md
├── ours.bin                 ← 可直接烧的单文件镜像（bootloader + app，v8.04_dbg）
├── setid.py / setreg.py / restore_cfg.py / cfgsnap.py / fwcheck.py   ← 命令行小工具
├── flash_bin.sh / flash_bin_stlink.sh        ← 烧录（CMSIS-DAP / ST-Link）
├── dsu_erase.tcl / fix_userrow2.tcl / samd_local.cfg   ← 解锁用（整片擦除 + 写熔丝）
└── loopback_test.py         ← 总线回环自测（把适配器 TX-RX 短接后跑）
```

接线、**短接（CLK→GND 上电）**、协议帧格式、整张寄存器表、常见报错对照，全在说明书里。
