# 舵机固件（SAMD10）—— v5.55

一颗 **ATSAMD10D14AMU** 上的单文件固件：把原厂驱动板换成我们自己的程序，
对上位机**完全表现为一颗飞特 SCS 系列舵机**（帧格式/指令集/控制表地址都对齐）。

**寄存器全表、协议示例、接线和短接方法，见随包的 `舵机使用说明书.md`（§6 协议 / §7 控制表）。**

## 文件

| 文件 | 说明 |
|---|---|
| `main.c` | 全部固件代码（单文件，约 3400 行，注释密度很高） |
| `link.ld` | 链接脚本（`.testdata` 放在 0x20000800，给调试器读运行状态） |
| `ours.bin` | 已经编好、正在舵机里跑的那份（13682 字节，v5.55） |

## 怎么编译（macOS 上验证过）

```bash
# 需要 Homebrew clang + lld：  brew install llvm lld
export PATH=/opt/homebrew/opt/llvm/bin:/opt/homebrew/bin:$PATH
clang --target=arm-none-eabi -mcpu=cortex-m0plus -mthumb -Os \
      -ffreestanding -fno-builtin -Wall -Wextra -nostdlib -nostartfiles \
      -fuse-ld=lld -T link.ld -Wl,--gc-sections -o fw.elf main.c
llvm-objcopy -O binary fw.elf fw.bin
```

编出来的 `fw.bin` 用上位机第 3 页（或旧的网页版烧录工具）烧进去即可。
**只改注释不会改变二进制**（可以编完对比 sha256 确认）。

## 烧录 / 调试

* 接线：舵机的**方形 5 针口** = `GND / VCC / DIO(SWDIO) / CLK(SWCLK) / RST`；
  烧录只要接 **GND + DIO + CLK** 三根（RST 可不接，**VCC 千万别接**调试器的 3.3V）。
* 连不上时用**短接**：把 **CLK 和 GND 短接 → 上电 → 松开**，再点烧录（原理见说明书 §3.3）。
* 给**原厂锁片**解锁（整片擦除 + 写熔丝）**只能用 CMSIS-DAP**；ST-Link 走 HLA 通道做不到。

## 版本

固件版本号写在 `main.c` 顶部的 `FW_VER_MAJOR` / `FW_VER_MINOR`（寄存器 3/4 读出来就是它）。
当前 **v5.55**。改固件时记得一起改这两行（以前忘记改过，导致"读回来是 5.27、实际跑 5.48"）。
