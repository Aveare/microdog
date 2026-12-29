# MicroDuck 舵机上位机（免安装版）

三页一体：**单舵机调试** / **总线总览（所有舵机）** / **烧录固件**。
使用说明、寄存器表、协议、接线和**短接**方法都在**程序里**（右上角 **📖 说明书** 一键打开）——
`microduck_servo_gui_mac.app` / `舵机上位机.exe` 里已经带了完整说明书、固件和全部烧录脚本。

> 这是**免安装**版：Python、Tk、pyserial、助手脚本都打进去了，**对方什么都不用装**。
> 只有"烧录固件"这一项还需要系统里有 **openocd**（见下）。

---

## 一、怎么用

### macOS

1. 解压得到 `舵机上位机.app`，拖到"应用程序"或放桌面，**双击**；
2. ⚠ 第一次可能被 Gatekeeper 拦（提示"无法打开，因为来自身份不明的开发者"或"已损坏"）：
   - 右键 → **打开** → 再点"打开"；或者终端里一句：
     ```bash
     xattr -dr com.apple.quarantine ~/Desktop/舵机上位机.app
     ```
3. 这个包是 **Apple Silicon（arm64）** 版。Intel Mac 请用脚本版（`microduck_servo_gui_mac.zip`）。

### Windows

1. 解压得到 `舵机上位机.exe`，双击即可（不用装 Python）；
2. 第一次运行 Windows 可能弹 SmartScreen（"Windows 已保护你的电脑"）→
   点 **更多信息 → 仍要运行**。

---

## 二、前两页：插上就能用

1. 把 USB-TTL 总线适配器插上 → 界面【刷新】；
2. 选串口（Win=`COMx`，Mac=`/dev/cu.usbmodem*`）→ 波特率 **1000000** → 【连接】；
3. 填 ID → 【PING】/【读全部】确认在线，然后拖滑条就能动。

第 2 页【总线总览】会自动扫出总线上所有舵机，一颗一行 + 一个滑条；
还有"随机同步发送"（一条 SYNC_WRITE 让所有舵机同时动）用来演示。

---

## 三、第 3 页：烧录（这一项还需要 openocd）

免安装版**不带 openocd**（它是独立程序、体积也不小），所以烧录前要给它一个 openocd：

| 系统 | 做法 |
|---|---|
| **macOS** | `brew install open-ocd` —— 程序会自动找到 `/opt/homebrew/bin/openocd` |
| **Windows** | 下 OpenOCD 压缩包，解压后把 `openocd.exe` 那一层目录放到**程序旁边**（变成 `openocd\bin\openocd.exe`），或者设环境变量 `MICRODUCK_OPENOCD=D:\...\openocd.exe` |

程序启动时会自动找（环境变量 → 程序旁边 `openocd\` → PATH → 常见安装位置）；找不到时
第 3 页点烧录会明确提示，前两页不受影响。

另外还需要调试器：**CMSIS-DAP（free-dap，免驱）** 或 **ST-Link**（Windows 要装官方驱动）。
⚠ **原厂锁片（没解锁过的新舵机）解锁只能用 CMSIS-DAP** —— ST-Link 走 HLA 通道，
拿不到 DAP 直写，做不到整片擦除。已解锁的舵机 ST-Link 一样能烧。

烧录步骤：点【▶ 一键烧录】→ ①连接 →（必要时）②整片擦除 → ③写熔丝 → ④**断电重上电**（会停下来等你点【继续】）
→ ⑤烧录 → ⑥校验 → ⑦设 ID + 写标准配置 → ⑧快照。烧录时程序会**自动把串口断开**，烧完自动接回。

---

## 四、其它

* 换了别的固件：第 3 页的"固件"框直接填路径（默认用程序里带的 `ours.bin`）。
* **固件源码也在包里**（程序内的 `tools/firmware/`：`main.c` / `link.ld` / `README_固件.md`）——
  想改固件的话，用**脚本版**那个包（源码摆在明面上），编译命令见 `samd10_servo/README_固件.md`。
* 命令行工具（`setid.py` / `setreg.py` / `cfgsnap.py` / `fwcheck.py`）在脚本版的包里；
  免安装版把它们打包在程序内部，界面上的按钮调的就是它们。
* 界面右上角 **📖 说明书** 就是随包的完整文档（含协议、寄存器全表、常见报错对照）。
