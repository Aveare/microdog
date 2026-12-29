# 白菜总线舵机（ATmega8）SCS 固件

把某宝 11.5 元包邮的白牌 UBTECH 仿制总线舵机（ATmega8 + A3950 + 电位器）
改成 **飞特 SCS 协议兼容**，可以直接挂到 MicroDuck 的 921600 总线上，
用现有的 `runtime/scs_bus.py` / 上位机 / 步态策略驱动。

本目录是**自包含**的：固件源码、已编译 hex、bootloader、STM32 烧录器、
标定/验收/压测脚本、接线与烧录文档全在这里。

---

## 1. 目录

| 路径 | 说明 |
|---|---|
| `app/mega8_scs.c` | 舵机应用固件源码（SCS 协议 + 900Hz 控制环） |
| `app/mega8_scs.hex` | 已编译好的 app（烧 0x0000，约 3.5KB） |
| `app/mega8_full.hex` / `.bin` | **含 bootloader 的 8KB 全景镜像**，给 USBasp / TL866 / avrdude 一次性烧录 |
| `app/mega8_scs.elf` | 带符号的 elf，方便反汇编 |
| `app/build.ps1` | 一键编译（调用本机 Arduino AVR 工具链） |
| `boot/mega8_boot.c` | 1KB bootloader 源码，固定放在 0x1C00–0x1FFF |
| `boot/mega8_boot.hex` | bootloader hex |
| `stm32_isp/stm32_avrisp_auto.ino` | STM32F103 当 AVR ISP 编程器（上电自动烧 Mega8） |
| `stm32_isp/mega8_fw.h` | 烧进 STM32 的 8KB 全景镜像（app + boot） |
| `stm32_isp/build/` | 已编译的 STM32 hex/bin/elf |
| `tools/` | 信号线升级 / 合成镜像 / 调参 / 验收 / 5 分钟动态测试 |
| `docs/` | 接线与烧录、协议与寄存器、开发记录 |
| `test/` | 5 分钟动态测试原始 CSV |

---

## 2. 一句话上手

已经烧好固件的舵机，接 3 根线（**7.4V / GND / 信号**），串口 **921600 8N1**，
ID 默认 **1**，寄存器布局见 [`docs/协议与寄存器.md`](docs/协议与寄存器.md)。

```python
from runtime.scs_bus import ScsBus
bus = ScsBus("COM3", baud=921600)
bus.write_regs(1, 40, [1])          # 使能
bus.write_pos(1, 2048, 0, 0)        # 走到中位
print(bus.read_pos_speed(1))        # (位置, 速度)
```

---

## 3. 固件特性

- **控制环 900 Hz**（ATmega8 Timer0 /64：14.7456MHz ÷ 64 ÷ 256 = 900.9 Hz）
- **PWM 7.2 kHz**（Timer1 8 位快速 PWM，/8）
- 位置：电位器 ADC2，10 位 → 4 次中值 + 一阶 IIR
- 控制：P + 反向刹车 + 死区滞环，堵转保护
- 905 Hz 采样下稳态**完全不出力、0 counts 抖动**
- 多字节寄存器**全部大端**，和 `runtime/scs_bus.py` 一致
- `speed=0` = 不限速；`speed>0` 按 counts/s 限速
- 方向 / Kp / Kd / 最小最大占空比 / 死区都能**总线在线调**，写 `reg49=0xA5` 存 EEPROM
- **控制表地址完全对齐 SAMD10 / 飞特 SCS**（v2.3），上位机 69 项寄存器全部可读
- `reg3/4` 读固件版本（当前 `02 03`）
- `reg33` 工作模式：**0=位置伺服、1=轮速、3=力矩**
- `0x84 0x55` 进 bootloader（0x1C00），支持信号线升级

### 默认参数（标准控制表）

```
reg21 P=20    reg22 D=8    reg23 I=0
reg16 最大力矩=1000（=255 满占空比）
reg24 最小启动力=0（→22）
reg26/27 死区=2/2
reg29 方向=0
reg33 模式=0（位置）
reg9/11 限位=24/4080
```

内部换算：**Kp = P×5 = 100**，**Kd = D×17 = 136**。占空比算法：

```
duty = |err| * Kp / 16          # 误差 >16 counts 即 100%
brake = |v4| * Kd / 4           # 冲过头时反向刹车
```

---

## 4. 实测性能

台架实测（单颗，7.4V，COM3 @921600）：

| 项 | 结果 |
|---|---|
| 固件版本 | `02 03` |
| 总线读取 | 中位 **0.55 ms**，p99 0.85 ms，1000 次 995 成功 |
| 5 分钟动态压测 | 14797 次采样**只丢 1 帧**，0 次卡死 |
| 阶跃 130° | 峰值 ≈355°/s（59 RPM），过冲 2.8–5.3°，终误差 ≤4 counts |
| 60° 行程 | **0.198–0.207 s/60°** |
| 0.2 Hz ±79° 正弦 | 增益 100.3%，滞后 3.6° |
| 1 Hz ±53° 正弦 | 增益 101.5%，滞后 18.9° |
| 静止保持 | 峰峰 **0 counts**，出力 0/1430 |
| SYNC_WRITE | 目标 1800 → 到位 176–1804 |
| 限速 speed=1000 | 800 counts 用 0.82 s |

行程：**0–4095 ↔ 0–360°**（用户口径，0.08789°/count）；
实测机械端点 24 / 4080（≈2.1° / 358.6°），两端各留 1–2° 不要用满。

---

## 5. 接线

详细见 [`docs/接线与烧录.md`](docs/接线与烧录.md)。

### 正常使用（3 根线）

| 舵机 | 接到 |
|---|---|
| 电源 + | 7.4–8.4V（2S 锂电） |
| 电源 − | GND（必须和 USB 串口共地） |
| 信号 | CH343 半双工总线板信号 |

### 烧 STM32（ST-Link，4 根）

| ST-Link | STM32 Blue Pill |
|---|---|
| 3.3V | 3.3V |
| SWDIO | PA13 |
| SWCLK | PA14 |
| GND | GND |

### STM32 → Mega8 ISP（5 根）

舵机板上是**单排 6 脚**，**第 1 脚是方形焊盘（方脚）**：

![Mega8 ISP 排针定义](docs/isp_pinout.png)

```
┌────┬────┬────┬────┬────┬────┐
│ 1  │ 2  │ 3  │ 4  │ 5  │ 6  │
│ ■  │ ○  │ ○  │ ○  │ ○  │ ○  │   ■ = 方形焊盘 = 第1脚
└────┴────┴────┴────┴────┴────┘
 MOSI MISO SCK RST VCC GND
```

| Mega8 ISP 脚位 | 信号 | 接 STM32 |
|---|---|---|
| **1（方脚 ■）** | **MOSI** | **PB15** |
| **2** | **MISO** | **PB14** |
| **3** | **SCK** | **PB13** |
| **4** | **RST** | **PB12** |
| **5** | VCC | **不接**（舵机 7.4V 单独供电） |
| **6** | **GND** | **GND** |

Mega8 由 7.4V 单独供电，**必须和 STM32 共地**。

---

## 6. 烧录

三种方式，见 [`docs/接线与烧录.md`](docs/接线与烧录.md)。

### A. 信号线升级（日常，最方便）

bootloader 已在 0x1C00 时：

```powershell
python tools\mega8_signal_upgrade.py --port COM3 --hex app\mega8_scs.hex
```

约 35 秒，52 页写入+逐页校验，不碰 0x1C00 的 bootloader。

### B. ST-Link → STM32 → Mega8（首次 / 救砖）

```powershell
# 1) 编译 STM32（Arduino IDE 或 arduino-cli）
arduino-cli compile --fqbn "STMicroelectronics:stm32:GenF1:pnum=BLUEPILL_F103C8,upload_method=OpenOCDSTLink" ^
  --output-dir stm32_isp\build stm32_isp

# 2) ST-Link 烧 STM32
openocd -f interface/stlink.cfg -f target/stm32f1x.cfg ^
  -c "program stm32_isp/build/stm32_avrisp_auto.ino.hex verify reset exit"
```

STM32 复位后自动：

1. 50kHz ISP 读 Mega8 签名（应为 `1E 93 07`）
2. 整片擦除
3. 写入 8KB（app + bootloader）
4. 逐字节校验
5. `g_status`（`0x200000a4`）= **`0x600D0000`** 表示成功

整个过程约 **90–110 秒**，期间 Mega8 被按在复位。

### C. 更新 STM32 里的镜像

改完 `app/mega8_scs.hex` 后：

```powershell
python tools\make_mega8_fw_header.py
arduino-cli compile ...   # 同上
openocd ... program ...   # 同上
```

> ⚠️ STM32 每次上电都会重写 Mega8。改完 app 一定要同步更新 STM32 镜像，
> 否则断电重启会把 Mega8 覆盖回旧版。

### D. 其他编程器（USBasp / Arduino / AVRISP / TL866 …）

这颗是 ATmega8，凡是支持 AVR ISP 的编程器都能用。先生成含 bootloader 的
8KB 全景镜像：

```powershell
python tools\make_full_image.py     # -> app/mega8_full.hex / .bin
```

| 设备 | 命令 / 要点 |
|---|---|
| **USBasp** | `avrdude -c usbasp -p m8 -B 12 -U flash:w:app\mega8_full.hex:i` |
| **Arduino Uno/Nano（ArduinoISP）** | `avrdude -c arduino -P COM4 -b 19200 -p m8 -U flash:w:app\mega8_full.hex:i` |
| **AVRISP mkII** | `avrdude -c avrisp2 -P usb -p m8 -U flash:w:app\mega8_full.hex:i` |
| **USBtinyISP** | `avrdude -c usbtiny -p m8 -U flash:w:app\mega8_full.hex:i` |
| **Atmel-ICE / JTAGICE3** | `-c atmelice_isp` / `-c jtag3isp` |
| **CH341A / Bus Pirate** | `-c ch341a` / `-c buspirate` |
| **树莓派 GPIO** | `avrdude -c linuxgpio -p m8 -U flash:w:app\mega8_full.hex:i` |
| **TL866II Plus / T48** | 拆下 ATmega8 放 ZIF 座，选 ATmega8，写 `mega8_full.bin` |

> 商用编程器是标准 **2x3** 排针，本板是 **1x6**，转接表见
> [`docs/接线与烧录.md`](docs/接线与烧录.md) 第六节。
> 全部按 5V 逻辑；板子已供电时**不要再接编程器的 VCC**，只接 GND+信号；
> **不要动熔丝位**。

---

## 7. 工具

| 命令 | 用途 |
|---|---|
| `python tools/mega8_signal_upgrade.py --port COM3 --hex app/mega8_scs.hex` | 信号线升级 |
| `python tools/make_mega8_fw_header.py` | 生成 STM32 用的 8KB 镜像头 |
| `python tools/mega8_tune.py --target 2000 --kp 96 --kd 140` | 在线调参 + 打阶跃 |
| `python tools/mega8_acceptance.py --port COM3` | 10 项验收（版本/总线/阶跃/稳态/SYNC_WRITE/限速/EEPROM） |
| `python tools/mega8_dynamic_5min.py --secs 300` | 5 分钟 6 工况动态压测 |
| `python tools/mega8_dynamic_report.py test/xxx.csv` | 按工况算增益/相位/稳定时间 |

---

## 8. 踩坑记录（重要）

1. **bootloader 固定在 0x1C00–0x1FFF**：app 只能写到 0x1BFF 以下。
   升级工具按 hex 实际长度写，不要再用"写满 112 页"的旧流程。
2. **进 bootloader 的 `ijmp` 必须是 0x1C00**。写成 0x0E00 会跑进空区再绕回
   0x0000，表现为"发完命令没反应，过一会儿又好了"。
3. **ATmega8 的 Timer0 没有 /32 档**：`CS01|CS00` = /64 = 900Hz，
   不是 1801Hz。按 1801 换算会让 speed 只有标称的 43%。
4. **ISR 不能太长**：1801Hz 控制运算放中断里会把 921600 的接收字节挤掉
   （实测丢 4%）。现在中断只做 ADC+滤波，控制放主循环，并且控制优先于 UART 应答。
5. **回帧后 RX 要尽快打开**：主机收到回帧会立刻发下一条，
   关着 RX 太久会把下一条请求的头吃掉。
6. **多字节寄存器读要原子**：ISR 更新 56/57 时主循环读到一半会蹦出几千的假位置。
7. **写目标位置的 6 字节会覆盖 speed**：SCS 的 42–47 是 位置+时间+速度，
   只写位置时 speed 会被写成 0（=不限速）。要限速必须一次写全。

---

## 9. 许可

本目录代码为本项目自研，随仓库 LICENSE。原始 UBTECH 固件分析参考
[`xaobao_cheap_bus_servo_hack_record`](https://gitee.com/alicedodo/xaobao_cheap_bus_servo_hack_record)。
