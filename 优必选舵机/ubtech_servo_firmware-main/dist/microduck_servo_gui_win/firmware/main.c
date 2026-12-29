/* ============================================================================
 *  飞特 SCS 系列兼容舵机固件  ——  SAMD10D14AMU（xaobao 驱动板）
 *
 *  目标：把这块原厂板子换成我们自己的程序，但对上位机【完全表现为一颗飞特 SCS 舵机】。
 *
 *  硬件（都是本机上实测确认过的）：
 *    - 电位器   PA15 = AIN7，0..4095 ↔ 轴 0..360°（≈0.0879°/count，和飞特同刻度）
 *    - H 桥     PA03 = nSLEEP（高电平使能）、PA04 = PH（方向）、
 *               PA05 = EN（TCC0/WO1 **硬件 PWM**，20kHz，1200 档；见 USE_HW_PWM）
 *    - LED ×3   PA17 / PA22 / PA23，高电平点亮
 *    - 总线     PA16 = SERCOM1 PAD2（mux C），收发同一根脚（RXPO=2）
 *    - 晶振     板上 24MHz **有源**晶振（XTALEN=0）
 *
 *  坑（踩过的，别再犯）：
 *    ★ 这颗芯片的 SERCOM 实际是 MSB-first，总线上要 LSB-first ⇒ 收发每个字节都要 rev8()
 *    ★ adc_init 里绝不能再动 GCLK0，否则 24MHz 被踢回 8MHz，波特率全偏
 *    ★ 开机等晶振的循环必须喂狗（WDT 是 ALWAYSON）
 *    ★ 一帧之后要留静默再收下一帧 / 回 ACK，不能自己猛发
 *
 *  协议（对照真机寄存器 dump 核对过；★ 16 位寄存器我们按【高字节在前】，
 *        和飞特官方文档的"低位在前"相反 —— 这是已知偏差，见 put_u16 上面那段注释）：
 *    FF FF ID LEN INSTR [ADDR DATA...] CK      CK = ~(ID..最后一字节) & 0xFF
 *    LEN 含 INSTR..CK；16 位寄存器【高字节在前】
 *    INSTR: 1=PING 2=READ 3=WRITE 4=REG_WRITE 5=ACTION 6=RESET 0x82=SYNC_READ 0x83=SYNC_WRITE
 *    常用寄存器（**完整表见 上位机寄存器页 / 舵机使用说明书.md §7**）：
 *      3/4=版本 5=ID 6=波特率码 7=回读延时 8=应答开关 9-10=角度下限 11-12=角度上限
 *      13=过温阈值 14/15=过压/欠压阈值 16-17=最大力矩 21/22/23=P/D/I 24=最小启动力
 *      26/27=正转/反转死区 29=方向开关 33=模式 37=速度阻尼 39=临近目标限速
 *      40=扭矩使能 41=加速度 42-43=目标位置(力矩模式=目标电流mA) 44-45=目标时间
 *      46-47=目标速度 48=锁 56-57=当前位置 58-59=当前速度 60-61=当前负载
 *      62=电压 63=温度 64-65=估计电流镜像 66=移动标志 67=碰撞标志镜像 69-70=当前电流
 *      71=规划减速 73-74=上电目标位置(0xFFFF=保持当前) 75=方向自检结果 76=总线驱动模式
 *      82=位置重映射 83-86=行程窗口 87=PWM 频率档 88=换向消隐 89=刹车联锁
 *      100=LED状态(只读) 104=LED调试钩子 105=消隐阈值 107=LED掩码 108=ADC普查通道
 *      112-113=原始电流×8 114-115=施加占空比 119=LED效果 121-122=估计电流
 *      123=碰撞标志 124/125=碰撞阈值/窗口 126=力矩软限速 127=重力前馈
 * ==========================================================================*/

#include <stdint.h>
#define SIMPLE_LOOP 0   /* 1 = 简化对照（误差×增益直接出占空比），0 = 完整算法 */

/* ★ 总线接收用中断（IRQ10 = SERCOM1）。
 *   收益：字节一到就进环形缓冲，主循环算多久（ADC、Flash 擦写、delay）都不漏帧。
 *   之前"一开就 HardFault"的两个真原因：
 *     ① 向量表只有 27 项 —— 后来补到 32 项（IRQ0..15 全在表内）；
 *     ② 使能之前没清 pending，SERCOM 里的残留标志会立刻打进来。
 *   现在按"清标志 → INTENSET → NVIC ISER"的顺序使能，见 uart_init()。
 *   置 0 就退回原来那套"PWM 循环里轮询"的版本，两边都留着。 */
#define USE_RX_IRQ 1

extern uint32_t _estack;
extern uint32_t _sidata, _sdata, _edata, _sbss, _ebss;

/* ---------------- 寄存器地址表（和真机一致） ---------------- */
#define R_VERSION_L    3
#define R_VERSION_H    4
/* ★★ 固件版本号（寄存器 3/4 报出去的那个）：**每次改固件都要手动改这两行**。
 *   之前这里一直写死 5.27 没跟着动 ⇒ 读回来是 "5.27"、实际跑的是 v5.48，
 *   舵机一多就没法分辨"这颗里到底是哪版"（只能靠行为指纹，见 ~/fw_ver_check.py）。
 *   约定：R_VERSION_L = 主版本，R_VERSION_H = 次版本（飞特那套读法是"5.48"）。 */
#define FW_VER_MAJOR   5u
#define FW_VER_MINOR   55u
#define R_ID           5
#define R_BAUD         6
#define R_RETURN_DELAY 7
#define R_RESPONSE     8
#define R_MIN_ANGLE_H  9
#define R_MIN_ANGLE_L  10
#define R_MAX_ANGLE_H  11
#define R_MAX_ANGLE_L  12
#define R_MAX_TEMP     13
#define R_MAX_VOLT     14
#define R_MIN_VOLT     15
#define R_MAX_TORQUE_H 16
#define R_MAX_TORQUE_L 17
#define R_P            21
#define R_D            22
#define R_I            23
#define R_START_FORCE  24
#define R_CW_DEAD      26
#define R_CCW_DEAD     27
#define R_MODE         33
#define R_TORQUE_EN    40
#define R_ACC          41
#define R_GOAL_POS_H   42
#define R_GOAL_POS_L   43
#define R_GOAL_TIME_H  44
#define R_GOAL_TIME_L  45
#define R_GOAL_SPEED_H 46
#define R_GOAL_SPEED_L 47
#define R_LOCK         48
#define R_PRESENT_POS_H 56
#define R_PRESENT_POS_L 57
#define R_PRESENT_SPD_H 58
#define R_PRESENT_SPD_L 59
#define R_PRESENT_LOAD_H 60
#define R_PRESENT_LOAD_L 61
#define R_VOLTAGE      62
#define R_TEMP         63
#define R_MOVING       66
#define R_CURRENT_H    69
#define R_CURRENT_L    70

/* ★ PWM 频率档放在独立的 87 号寄存器（原来借用 70 号 —— 那是个真 bug）：
 *   70 号同时是【电流低字节】，控制环每个周期都在 put_u16(R_CURRENT_H, R_CURRENT_L, load)，
 *   于是"存进 Flash 的频率档"实际存下来的是当时的电流低字节；下次上电
 *   tcc0_set_freq(那个字节) 有 3/256 的概率拿到 1/2/3 ⇒ PWM 变成 26.7k/40k/16k。
 *   而控制节拍 = CTL_DIV / PWM 频率（pwm_period() 里数 TCC0 溢出），
 *   所有按 0.4ms 标定的常量（速度、加减速、目标时间）会整体偏 25%~50%。
 *   14 颗舵机一起上电时至少一颗踩中的概率 ≈15%，对强化学习是致命的。
 *   现在 70 号回归"只读电流低字节"，频率档独占 87 号（0=20k 1=26.7k 2=40k 3=16k）。 */
#define R_PWM_FREQ     87

/* ★ 换向消隐拍数（88 号）：方向位一翻转，先给 duty=0 等这么多控制拍再驱动。
 *   默认 1×TICK_K = **3 拍**（≈1.3ms @0.4ms/拍；v5.27 起从"老 1.3ms 时代的 5 拍"
 *   降到 3 拍 —— 见 dir_lock 那行：`reg[R_BLANK] ? reg[R_BLANK] : 1*TICK_K`）。
 *   为什么要有它：H 桥在换向瞬间直接反接会"顶死/嗡嗡响、过一会才动"。
 *   但**它也是"中速档过冲"的头号嫌疑**：末段只要指令符号来回翻，
 *   每翻一次就白送 6ms 空挡，反向刹车全被掐掉（实测控制器确实在发 −31% 反向占空比，
 *   可实际减速度只有加速的 15%）。
 *   0 = 用默认 15 拍；0xFF = 关掉消隐（A/B 实验用）。 */
#define R_BLANK        88

/* 0..4095 位置重映射：82 = 开关（0=关，位置就是电位器 counts；1=开，0/4095 就是行程两端）
 * 83-86 = 行程窗口（16 位、高字节在前；默认 0xFFFF = 用角度下限/上限 9-12） */
#define R_REMAP    82
#define R_WIN_LO_H 83
#define R_WIN_LO_L 84
#define R_WIN_HI_H 85
#define R_WIN_HI_L 86

#define REGN           128          /* 96..127 给调试旋钮/高分辨率读数用 */

#define INSTR_PING       1
#define INSTR_READ       2
#define INSTR_WRITE      3
#define INSTR_REG_WRITE  4
#define INSTR_ACTION     5
#define INSTR_RESET      6
#define INSTR_SYNC_READ  0x82
#define INSTR_SYNC_WRITE 0x83

#define BCAST          0xFE

/* 调试区：固定在 0x20000800（和上一版一致，方便调试器读） */
struct blob {
    uint32_t magic;
    uint32_t counter;
    uint32_t status;
    uint32_t boots;
    uint32_t rx_frames;
    uint32_t rx_err;
    uint32_t tx_frames;
    uint32_t pot_raw;
    uint32_t pos_now;
    uint32_t duty;
    uint32_t goal;
    uint32_t err_sum;
    uint32_t last_instr;
    uint32_t last_addr;
    uint32_t last_len;
    uint32_t pad[8];
    uint32_t ch_pin[10];     /* 普查用到的 ADC 通道号 */
    uint32_t ch_off[10];     /* 电机不驱动时的读数 */
    uint32_t ch_on[10];      /* 电机 60% 占空比转动时的读数 */
    /* 阶跃记录器：目标一变就连续记录 60 个控制周期，用来定位"指令到开始动"的延迟 */
    /* 记录器缩小到 16 条：60 条时 960 字节会撞到栈（0x20001000 向下生长），
     * 导致固件跑飞、命令不响应 —— 这是我这轮踩的坑。 */
    uint32_t rec_tgt[16];
    uint32_t rec_pos[16];
    uint32_t rec_duty[16];
    uint32_t rec_vel[16];
    uint32_t rec_dir[16];
};

__attribute__((section(".testdata"), used))
volatile struct blob g = { .magic = 0xC0DE1234u };
/* 调试：ISR 里累加的"收到多少字节"（和 rx_frames 一起看，
 * 就能分清"字节根本没到"还是"到了但校验不过"） */
static volatile uint32_t rx_bytes = 0u;
static volatile uint32_t rx_hw_err = 0u;   /* SERCOM 的 ERROR 标志次数（帧错误/溢出/奇偶） */
static volatile uint32_t rx_starts = 0u;   /* 起始位被检测到的次数（RXS） */

/* ---------------- 寄存器文件（RAM 版，掉电不保存） ---------------- */
static uint8_t reg[REGN];
static uint8_t g_err = 0;        /* 回帧错误码：0x04=过温 0x20=过流 0x08=过压 0x02=欠压 */
static uint16_t g_tmp_ref = 0;   /* 上电时的温度传感器基准（当 25℃） */
/* 参数保存（定义在文件后面）—— 这里必须先声明，否则 C 会当成"隐式非 static" */
static void cfg_save(void);
static int  reg_is_cfg(uint8_t addr);
static void nvm_wait(void);
static void nvm_init(void);
static void cfg_erase(void);
static void cfg_touch(void);     /* 只置"脏"标志，真正擦写由主循环延迟合并 */
/* "配置可能变脏"的门闩：sram_write() 在配置寄存器的值确实变了时抬起它。
 * 变量本身定义在文件后半部分（cfg_tick 旁边）；这里先声明，因为 sram_write 比它早。
 * ★ 为什么需要这个门闩：cfg_tick 里"和已保存快照逐字节比"是正确但费时的做法，
 *   每拍都扫 30 个字节，实测把控制节拍从 0.4418ms 拖到 0.4810ms（-9%）。
 *   抬门闩之后，没人写配置的那些拍是零开销。 */
static uint8_t cfg_suspect;
static uint16_t baud_trim(uint16_t base);   /* 波特率微调（寄存器 77） */
static void protocol_poll(void);            /* 帧解析（quiet_listen 诊断里要用） */
/* 配置区（Flash 最后一页）和 NVMCTRL 寄存器映射都在文件后半部分定义；
 * 这里只保留 cfg_save/cfg_erase 的前置声明（上面那几行）。 */

static void regs_default(void)
{
    for (int i = 0; i < REGN; i++)
        reg[i] = 0;
    reg[R_VERSION_L] = FW_VER_MAJOR; reg[R_VERSION_H] = FW_VER_MINOR;  /* 版本 = FW_VER_*
                                                         * （原来是写死的 5.27，已经不跟版本走了；
                                                         *   现在读 3/4 就能看出烧的是哪版）
                                                         * （5.14 = 76=1 时【真放手 + 打开内部上拉】，
                                                         *   按 ref_xaobao_servo_hack 第 8 节：单总线靠
                                                         *   每个节点自己的上拉提供空闲高电平）
                                                         * （5.13 = 76=1 时连 SERCOM 的 TXEN 一起
                                                         *   关掉，空闲才是真高阻 —— 多机总线必需）
     * （5.11 = PWM 频率档搬到 87 号寄存器，
                                                         *         修掉"上电随机变控制周期"那个坑；
                                                         *   5.12 = 速度阻尼 150→250 + 刻度×2，
                                                         *         修掉"中速档过冲 6~9°"） */
    /* ★ 默认 ID = 0（广播地址，和原厂/UBT 系列一致）：
     *   刚烧完的舵机默认就在 0 上 —— 上位机不用先知道它是几号，直接对 0 发指令就能改 ID/参数；
     *   0 号舵机同时接受"发给 0"和"广播 0xFE"两种帧。
     *   （以前默认 20 是为了躲开线上真飞特舵机用的 1/2/3，但对"刚烧完还不知道 ID"的场景很不顺手：
     *    20 也是个普通 ID，两颗新舵机同时上电就撞车，反而更难处理。） */
    reg[R_ID]        = 0;
    reg[R_BAUD]      = 0;                               /* 0 = 1M（默认；1=500k 2=250k 3=128k） */
    reg[R_RETURN_DELAY] = 0;
    reg[R_RESPONSE]  = 1;                               /* 应答打开 */
    /* ★ 位置按【12 位原始量程】0..4095（精度比 0..1023 高 4 倍）
     *   4095 counts ↔ 整圈 360° ⇒ 1 count ≈ 0.0879°（和飞特同刻度：
     *   飞特 0..1023 步 ↔ 360°，0.352°/步，正好比我们粗 4 倍） */
    /* ★ 实测可用行程：电位器两端各有一段"读数不变"的饱和区，
     *   真实可用的读数区间约 540 ~ 3800（不是 0~4095）。
     *   把它们写进角度上下限寄存器，并在下面把目标位置夹紧，
     *   这样上位机就算发 4000 / 0 也不会让电机死顶、触发过流保护。 */
    reg[R_MIN_ANGLE_H] = 0x02; reg[R_MIN_ANGLE_L] = 0x1C;   /* 540  */
    reg[R_MAX_ANGLE_H] = 0x0E; reg[R_MAX_ANGLE_L] = 0xD8;   /* 3800 */
    /* ★ 过温阈值默认 0 = 不启用：这颗芯片的内部温度传感器没有出厂校准
     * （整片擦除把它抹了），实测噪声就有 ±100℃ 量级，拿它做保护会误卸力。
     * 想用过温保护就把 13 号寄存器设成非 0（并且知道那个读数是趋势、不是温度计）。 */
    reg[R_MAX_TEMP]  = 0;
    reg[R_MAX_VOLT]  = 90;
    reg[R_MIN_VOLT]  = 60;
    reg[R_MAX_TORQUE_H] = 0x03; reg[R_MAX_TORQUE_L] = 0xE8; /* 1000 */
    /* PID 默认值：加"速度前馈 + 小死区(±3)"后重扫的最优 = P=4 / D=4
     * （超调 +5 counts、稳态误差 +0.7 counts、无漂移） */
    /* ★★ 出厂 PID（2026-09-26 寻优定稿，见 tools/mac_tune.py 的测试组）：
     *   在 ID19 那颗上扫了 P=4/6/9/12/16/20/24、D=2/4/6/8、阻尼 150/200/250、死区 4/6/8，
     *   每档跑完整测试组（随机走位 20 次 + 阶跃 sp0/sp500 + 稳态抖动 + 50Hz 正弦跟踪 + 低速平滑）
     *   并两次重复确认。结论：**P 单调改善到 20 见顶**（24 开始回落），
     *   对比旧默认 P6/D4/阻尼250：随机走位误差中位 4.0 vs 5.5 counts、
     *   到位 356~359ms vs 379~381ms、**50Hz 跟踪 RMS 43~46 vs 55~71 counts**。
     *   ★ 阻尼后来又动过一次（2026-09-27）：默认从 150 降到 DAMP_K=80，并改成
     *     "按场景三档"——巡航 80(reg37) / 刹车段 32(reg90) / 末段制动 150(reg120)。
     *     所以"取 150"是当时的结论，**现在 reg37=0 走的是 80**（见 DAMP_K 那段注释）。 */
    reg[R_P] = 20; reg[R_D] = 8; reg[R_I] = 0;
    reg[R_START_FORCE] = 0;
    /* ★ 死区默认 6 counts（≈0.5°）：不是随便定的 —— 实测扫描出来的。
     *   死区 2 时位置环会进入"极限环"：目标到位后围绕目标 ±10 counts 一直来回抖
     *   （齿轮间隙 + 静摩擦，P 环在这么小的死区里停不住）；
     *   死区 6 时稳态误差 −5..−2 counts、峰峰 3 counts，安静且不抖。
     *   想更紧就往下调（寄存器 26/27），但机械公差在，调到 2~3 会开始抖。 */
    reg[R_CW_DEAD] = 6; reg[R_CCW_DEAD] = 6;
    reg[R_PWM_FREQ] = 0;      /* PWM 频率档默认 20kHz（见 R_PWM_FREQ 的注释） */
    reg[R_BLANK] = 0;         /* 换向消隐默认 1×TICK_K=3 拍（≈1.3ms）；调试时可改 */
    /* ★★ 调试旋钮的"关"值必须显式写上：reg[] 是先全部清零再填默认值的，
     *   而 reg108 的语义是"0xFF = 关"，不清零就等于一上电就开着 ADC 普查、
     *   把辅助流水线（电流/电压/温度）停掉 —— 我踩过一次，害得连续几轮
     *   "电流永远是 0"的测量全部作废。 */
    reg[108] = 0xFFu;
    reg[109] = 0u;
    reg[110] = 0u;
    reg[111] = 0u;
    /* ★ 总线驱动模式默认 1 = 平时高阻（多机总线必需）：v5.14 起这个模式才真正可用
     *   （发完关 TXEN + 开内部上拉给总线撑空闲电平，见 uart_init 的注释）。
     *   默认 0（一直推挽驱动）只能在"总线上只有一颗舵机"时工作，两颗就会互相顶。 */
    reg[76] = 1;
    reg[89] = 0;              /* 刹车联锁：0=关（=老行为）1=开；见控制段 reg[89] 注释 */
    reg[R_MODE] = 0;                                    /* 0 = 位置伺服 */
    reg[R_TORQUE_EN] = 1;
    reg[R_ACC] = 0;
    reg[R_LOCK] = 1;
    /* ★ 上电不再"归中"：目标位置默认由启动代码设成【当前实际位置】（见 Reset_Handler），
     *   避免机械安装有偏差时上电被硬拽到中位。
     *   73-74 = 可选的"上电目标位置"（0xFFFF = 保持当前位置，默认） */
    reg[73] = 0xFF; reg[74] = 0xFF;
    /* 0..4095 重映射（82）：位置寄存器 0 = 行程最低、4095 = 行程最高（像普通舵机/原厂固件）。
     * ★ 默认【关】：默认关时"位置 = 电位器 counts、0..4095 = 360°"和飞特同刻度，
     *   现有上位机/验收脚本（都按这个约定写）不用改。要 0/4095 两端可用就写 82=1。
     * 行程窗口 83-86 默认 0xFFFF = 用角度下限/上限（540/3800）。 */
    reg[R_REMAP] = 0;
    reg[R_WIN_LO_H] = 0xFF; reg[R_WIN_LO_L] = 0xFF;
    reg[R_WIN_HI_H] = 0xFF; reg[R_WIN_HI_L] = 0xFF;
    /* ★★ 状态 LED（PA17/PA22/PA23，高电平点亮）：
     *   107 = 用哪几颗（bit0/1/2），默认 0 ⇒ 代码按"三颗都用"处理；
     *   119 = 效果，**0 = 原厂那套"3 位二进制计数器"（默认，会看见三颗灯在数，= 芯片在跑）**；
     *         1=常亮 2=常灭 3=心跳 4=碰撞指示 5=总线活动 6=点名双闪 7=故障指示 8=流水灯
     *         （见 led_tick；"插着调试器就灭灯"由 104 号钩子负责，不是 119=0 的效果。）
     *   （这两个寄存器不进 cfg_regs —— 那样会改配置页布局、把老配置的校验和弄失效。） */
    reg[107] = 0u;      /* 0 = 三颗都用 */
    reg[119] = 0u;      /* 0 = 原厂那种 3 位二进制计数器（"芯片在跑"指示，默认） */
    reg[100] = 0u;      /* 只读：DHCSR 快照（led_tick 每拍刷新） */
    reg[104] = 1u;      /* bit0=1（默认）：检测到调试器（ST-Link/CMSIS-DAP）就灭灯 */
}

/* ★ 16 位寄存器的字节序 —— 这里要看清，别被"飞特是小端"误导：
 *   本固件的 put_u16/get_u16 是【高字节在前】（低位地址放 v>>8），
 *   我们的上位机、setid/setreg/restore_cfg/cfgsnap、以及手册里的示例
 *   全都按这个约定写的（例：写位置 2048 = 0x0800 → 先 0x08 后 0x00）。
 *
 *   ⚠ 已知偏差：飞特官方文档的 SYNC READ/WRITE 例子里写的是"低位字节在前"
 *   （例 8 里 2048 是 `00 08`）。所以**真飞特主机**按官方文档发 16 位数据时，
 *   和我们这颗要差一个字节序；要完全对齐就改这两个函数 + 全套工具一起改
 *   （见 项目框架与执行计划.md §22.64 附近的记录）。目前以"我们全套工具自洽"为准。 */
static void put_u16(uint8_t hi, uint8_t lo, uint16_t v)
{
    reg[hi] = (uint8_t)(v >> 8);
    reg[lo] = (uint8_t)(v & 0xFFu);
}

static uint16_t get_u16(uint8_t hi, uint8_t lo)
{
    return (uint16_t)(((uint16_t)reg[hi] << 8) | reg[lo]);
}

/* ---------------- 位置寄存器 0..4095 ←→ 电位器 counts 的可选重映射 ----------------
 * 问题：这颗舵机的角度传感器有效摆幅只有约 540..3800 counts（行程 288°），
 *       所以"位置寄存器"天生用不到 0 和 4095 两端（原厂固件也一样，它把协议位置
 *       0..252 映射到内部 180..936 就是这个道理）。
 * 解决：寄存器 82 = 1 时开重映射 ——
 *       上位机写 0..4095 ⇒ 线性映射到【整段可用行程】；读回的位置也映射回 0..4095。
 *       ⇒ 0 和 4095 上下都真的能用，像普通舵机一样（代价：°/count 不再是飞特那个 0.0879°）。
 * 行程窗口默认取"角度下限/上限(9-12)"；要单独指定就用寄存器 83-86（16 位，高字节在前）。
 * 默认 82 = 0（关），保持和飞特一样的角度刻度；要这个功能写 82=1 即可（会存进 Flash）。 */
static uint32_t udiv32(uint32_t n, uint32_t d);   /* 定义在后面 */

static uint16_t remap_lo(void)
{
    uint16_t w = get_u16(R_WIN_LO_H, R_WIN_LO_L);
    return (w == 0xFFFFu) ? get_u16(R_MIN_ANGLE_H, R_MIN_ANGLE_L) : w;
}

static uint16_t remap_hi(void)
{
    uint16_t w = get_u16(R_WIN_HI_H, R_WIN_HI_L);
    return (w == 0xFFFFu) ? get_u16(R_MAX_ANGLE_H, R_MAX_ANGLE_L) : w;
}

/* 传感器 counts → 寄存器 0..4095 */
static uint16_t sensor2reg(uint16_t sensor)
{
    if (!reg[R_REMAP])
        return sensor;
    int32_t lo = (int32_t)remap_lo(), hi = (int32_t)remap_hi();
    int32_t span = hi - lo;
    if (span < 16)
        return sensor;
    int32_t v = (int32_t)sensor - lo;
    if (v < 0) v = 0;
    if (v > span) v = span;
    return (uint16_t)udiv32((uint32_t)v * 4095u, (uint32_t)span);
}

/* 寄存器 0..4095 → 传感器 counts */
static uint16_t reg2sensor(uint16_t r)
{
    if (!reg[R_REMAP])
        return r;
    int32_t lo = (int32_t)remap_lo(), hi = (int32_t)remap_hi();
    int32_t span = hi - lo;
    if (span < 16)
        return r;
    if (r > 4095u) r = 4095u;
    return (uint16_t)(lo + (int32_t)udiv32((uint32_t)r * (uint32_t)span, 4095u));
}

/* 速度类寄存器（46 等，单位"寄存器 counts/s"）→ 传感器 counts/s。
 * 重映射开时"1 个寄存器 count"= span/4095 个传感器 count，所以速度也要按同样比例折算，
 * 否则上位机说 1000 步/s、实际会快 1/0.8 = 25%（实测轮模式偏差正好 +25%）。 */
static uint32_t reg_spd2sensor(uint32_t sp)
{
    if (!reg[R_REMAP])
        return sp;
    int32_t span = (int32_t)remap_hi() - (int32_t)remap_lo();
    if (span < 16)
        return sp;
    return udiv32(sp * (uint32_t)span, 4095u);
}

/* 传感器速度 → 寄存器速度（上报用） */
static uint32_t sensor_spd2reg(uint32_t v)
{
    if (!reg[R_REMAP])
        return v;
    int32_t span = (int32_t)remap_hi() - (int32_t)remap_lo();
    if (span < 16)
        return v;
    return udiv32(v * 4095u, (uint32_t)span);
}

/* ---------------- 底层寄存器 ---------------- */
#define REG8(a)  (*(volatile uint8_t  *)(a))
#define REG16(a) (*(volatile uint16_t *)(a))
#define REG32(a) (*(volatile uint32_t *)(a))

#define NVIC_ISER   0xE000E100u   /* 中断使能 */
#define NVIC_ICPR   0xE000E280u   /* 清 pending */

#define GCLK_BASE   0x40000C00u
#define PM_BASE     0x40000400u
#define PORT_BASE   0x41004400u
#define ADC_BASE    0x42002000u
#define WDT_BASE    0x40001000u
#define SYSCTRL_BASE 0x40000800u
#define NVMCTRL_BASE 0x41004000u
#define SERCOM1_BASE 0x42000C00u
#define SERCOM0_BASE 0x42000800u

#define GCLK_STATUS   REG8 (GCLK_BASE + 0x01)
#define GCLK_CLKCTRL  REG16(GCLK_BASE + 0x02)
#define GCLK_GENCTRL  REG32(GCLK_BASE + 0x04)
#define PM_APBAMASK   REG32(PM_BASE   + 0x18)
#define PM_APBCMASK   REG32(PM_BASE   + 0x20)

#define PORT_DIR      REG32(PORT_BASE + 0x00)
#define PORT_DIRCLR   REG32(PORT_BASE + 0x04)
#define PORT_DIRSET   REG32(PORT_BASE + 0x08)
#define PORT_OUT      REG32(PORT_BASE + 0x10)
#define PORT_OUTCLR   REG32(PORT_BASE + 0x14)
#define PORT_OUTSET   REG32(PORT_BASE + 0x18)
#define PORT_IN       REG32(PORT_BASE + 0x20)
#define PORT_PMUX(n)  REG8 (PORT_BASE + 0x30u + ((n) >> 1))
#define PORT_PINCFG(n) REG8(PORT_BASE + 0x40u + (n))

#define ADC_CTRLA     REG8 (ADC_BASE + 0x00)
#define ADC_REFCTRL   REG8 (ADC_BASE + 0x01)
#define ADC_AVGCTRL   REG8 (ADC_BASE + 0x02)
#define ADC_SAMPCTRL  REG8 (ADC_BASE + 0x03)
#define ADC_CTRLB     REG16(ADC_BASE + 0x04)
#define ADC_SWTRIG    REG8 (ADC_BASE + 0x0C)
#define ADC_INPUTCTRL REG32(ADC_BASE + 0x10)
#define ADC_INTFLAG   REG8 (ADC_BASE + 0x18)
#define ADC_STATUS    REG8 (ADC_BASE + 0x19)
#define ADC_RESULT    REG16(ADC_BASE + 0x1A)

/* 引脚 */
#define PIN_POT   15u     /* 电位器 AIN7 */
#define PIN_CURR  10u     /* 电流采样候选（AIN8，待标定） */
#define PIN_NSLEEP 3u
#define PIN_PH     4u
#define PIN_EN     5u
#define PIN_BUS    16u
/* ---------------- 状态 LED：PA17 / PA22 / PA23，高电平点亮 ----------------
 * 原厂固件拿这三颗灯做分组闪烁；我们的固件以前【完全没碰过它们】
 * ⇒ 换成我们的固件之后灯就不亮了（用户反馈的"LED 用不起来"就是这个原因）。
 * 现在：**正常开机就亮**。
 * 另外挂了一个"调试器相关就灭灯"的钩子（寄存器 104 bit0，默认开）：
 *   判据是 Cortex-M 的 `DHCSR.C_DEBUGEN`（0xE000EDF0 的 bit0）。
 *   ★★ 但**实测它救不了"ST-Link 插着"这个场景**，别再幻想：
 *      · 只把 ST-Link（或 CMSIS-DAP）插在 USB 上、没有工具在跑 → 电气上什么都不驱动，
 *        C_DEBUGEN = 0（实测 reg100=0x70，灯亮）；
 *      · OpenOCD 只 `init` 不 halt → C_DEBUGEN 仍然是 0；
 *      · OpenOCD `halt` 的那一刻 C_DEBUGEN 才变 1，可**固件这时已经被停住了、
 *        根本没机会去灭灯**（实测暂停瞬间 PORT.OUT 仍是 111）。
 *   ⇒ 用 MCU 自己**检测不到"ST-Link 连着电脑"**。这个钩子只对"调试器一直把
 *      C_DEBUGEN 置着、同时又让芯片跑"的调试器有效（例如 pyOCD 的行为）。
 *      真要"插上电脑就灭灯"，得走硬件：把 ST-Link 的 3.3V 引到 PA6/PA11/PA14
 *      （这三个脚实测是空的），固件读那个脚 —— 需要用户确认后再做。
 *   寄存器 100 只读：低 4 位 = DHCSR，高 4 位 = 现在实际点亮着哪几颗（bit4/5/6 = PA17/22/23）。
 * 并且可以用寄存器调：
 *   reg[119] = 效果：0 原厂计数器(默认) / 1 常亮 / 2 常灭 / 3 心跳 / 4 碰撞指示
 *                    / 5 总线活动 / 6 点名双闪 / 7 故障指示 / 8 流水灯
 *   reg[107] = 用哪几颗：bit0=PA17 bit1=PA22 bit2=PA23（0 或 >7 都按"三颗都用"）
 * ★ 这三颗脚别处没用（PMUX 只配过 PA16 总线 和 PA05 的 H 桥 EN），是干净的纯 GPIO。 */
#define PIN_LED0   17u
#define PIN_LED1   22u
#define PIN_LED2   23u
#define LED_BITS   ((1u << PIN_LED0) | (1u << PIN_LED1) | (1u << PIN_LED2))

static void wdt_feed(void) { REG8(WDT_BASE + 0x08) = 0xA5; }

/* 环形接收缓冲：用位与代替除法；放在最前面，adc_read 里也要用它。
 * ★ 从 128 加到 512：主循环一拍 ≈0.4ms，1 Mbps 下这一拍最多进来 ≈50 字节，
 *   老的 128 缓冲在"边收边算"时会被写满丢掉整段（实测灌 500 帧只收到 161）。
 *   512 够吸收十几拍的量，突然来一大串（SYNC 广播）也不会丢。 */
#define RXBUF_SZ 512u
static volatile uint8_t rxbuf[RXBUF_SZ];
static volatile uint8_t rx_head = 0, rx_tail = 0;
static volatile uint8_t rx_seen = 0;    /* ISR 里置 1：主循环用它判断"总线上刚有过流量" */
/* ★ 自己发出去的字会从自己的 RX 回来（TX/RX 同一根脚）。
 *   不去动 SERCOM 的 RXEN（那颗芯片 CTRLA 的位不能随写随生效），
 *   改成"数着丢"：发送前记下要发几个字节，ISR 收到的头 N 个字节直接扔，
 *   之后才是上位机的命令。这比"盲延时+flush"精确，也不会把下一条命令吃掉。 */

static void delay(volatile uint32_t n)
{
    while (n--) {
        if ((n & 0x3FFu) == 0u)
            wdt_feed();
        __asm__ volatile("nop");
    }
}

/* 比特反序：这颗芯片 SERCOM 实际 MSB-first，总线上要 LSB-first。
 * ★ 改成 16 项"半字节"查表：两次查表 + 一次移位 + 一次或，
 *   比原来逐位翻转少 3~4 条指令。1 Mbps 下每个字节只有 10µs，
 *   ISR 里省下的时间直接换成"能收多快不漏"。 */
static const uint8_t REV4[16] = {
    0x0u, 0x8u, 0x4u, 0xCu, 0x2u, 0xAu, 0x6u, 0xEu,
    0x1u, 0x9u, 0x5u, 0xDu, 0x3u, 0xBu, 0x7u, 0xFu
};

static inline uint8_t rev8(uint8_t b)
{
    return (uint8_t)((REV4[b & 0x0Fu] << 4) | REV4[b >> 4]);
}

/* ---------------- 时钟：24MHz 有源晶振 ---------------- */
static int gclk_wait(void)
{
    uint32_t n = 50000u;
    while ((GCLK_STATUS & 0x80u) && n--) {
        if ((n & 0xFFu) == 0u) wdt_feed();
    }
    return n != 0u;
}

static void clock_24m(void)
{
    /* 实测：板上这颗先按"无源晶振"(XTALEN=1) 更容易起振（xosc_mode 读回是 1），
     * 所以两种模式都试，谁能起振就用谁 —— 和之前跑通的那版一致。 */
    static const uint16_t mode[2] = {
        (uint16_t)((1u << 1) | (1u << 2) | (1u << 11) | (0xFu << 12) | (7u << 8)),
        (uint16_t)((1u << 1) | (0u << 2) | (7u << 8)),
    };

    for (uint32_t m = 0; m < 2u; m++) {
        for (uint32_t attempt = 0; attempt < 2u; attempt++) {
            REG16(SYSCTRL_BASE + 0x10u) = mode[m];
            uint32_t n = 600000u;                    /* 起步时 CPU 只跑 ~1MHz，别等太久 */
            while (!(REG32(SYSCTRL_BASE + 0x0Cu) & 0x01u) && n--) {
                if ((n & 0x3FFFu) == 0u) wdt_feed();
            }
            if (REG32(SYSCTRL_BASE + 0x0Cu) & 0x01u) {
                REG16(NVMCTRL_BASE + 0x04u) =
                    (uint16_t)((REG16(NVMCTRL_BASE + 0x04u) & ~0x001Eu) | (1u << 1));
                gclk_wait();
                GCLK_GENCTRL = (0x0u << 8) | (1u << 16) | (1u << 17);
                gclk_wait();
                g.status = 0x24u;
                return;
            }
            REG16(SYSCTRL_BASE + 0x10u) = 0x0000u;
            delay(200000u);
        }
    }
    g.status = 0x84u;                                /* 晶振没起来（退回 RC 继续跑） */
}

/* ---------------- ADC ---------------- */
static int adc_init(void)
{
    if (!gclk_wait()) return 0;
    GCLK_CLKCTRL = (uint16_t)((0x13u << 0) | (0u << 8) | (1u << 14));   /* ADC */
    if (!gclk_wait()) return 0;
    PM_APBCMASK |= (1u << 8);

    ADC_CTRLA = 1u;
    { uint32_t n = 50000u; while ((ADC_CTRLA & 1u) && n--) ; }

    /* 参考 = INTVCC1(VDDANA/2) + GAIN=1/2x ⇒ 满量程 = VDDANA（比例式，和电位器一致） */
    ADC_REFCTRL = (uint8_t)((0x2u << 0) | (1u << 7));
    ADC_AVGCTRL = 0x00u;
    ADC_SAMPCTRL = 0x3Fu;
    ADC_CTRLB = (uint16_t)((0x2u << 8) | (0x0u << 4));   /* DIV4, 12bit */
    ADC_SWTRIG = 1u;
    { uint32_t n = 50000u; while ((ADC_STATUS & 0x80u) && n--) ; }
    ADC_CTRLA |= (1u << 1);
    { uint32_t n = 50000u; while ((ADC_STATUS & 0x80u) && n--) ; }
    return 1;
}

static uint16_t adc_read(uint32_t muxpos)
{
    ADC_INPUTCTRL = (muxpos << 0) | (0x18u << 8) | (0xFu << 24);
    { uint32_t n = 50000u; while ((ADC_STATUS & 0x80u) && n--) ; }
    ADC_INTFLAG = 1u;
    ADC_SWTRIG  = (1u << 1);
    uint32_t n = 30000u;
    while (!(ADC_INTFLAG & 1u) && n--) {
#if !USE_RX_IRQ
        /* ★ 等 ADC 的同时也把总线上的字节收进来，不然这 30us 会吃掉一个字节、
         *   整帧作废（之前"隔一帧才回一次"就是这个原因） */
        if (REG8(SERCOM1_BASE + 0x18u) & 0x04u) {
            uint8_t b = rev8(REG8(SERCOM1_BASE + 0x28u));
            uint8_t nh = (uint8_t)((rx_head + 1u) & (RXBUF_SZ - 1u));
            if (nh != rx_tail) { rxbuf[rx_head] = b; rx_head = nh; }
        }
#endif
        if ((n & 0x3FFu) == 0u) wdt_feed();
    }
    return (uint16_t)(ADC_RESULT & 0x0FFFu);
}

/* 内部温度传感器的 MUXPOS：这颗芯片（SAMD10/SAMD11）= 0x18。
 * ★ 注意：这颗芯片的**内部温度传感器不能当温度计用** ——
 *   ① 旧代码写的 0x1E 是保留值，读回来接近满量程（4000）的假数据；
 *   ② 改用正确的 0x18 之后，读数在 1800~2020 之间乱跳（±100 counts），
 *      而这个通道的刻度只有 ~0.8 counts/℃ ⇒ 噪声就是 ±100℃；
 *   ③ 数据手册要求它用 INT1V(1.0V) 参考，但整片擦除把 1V 参考的出厂校准
 *      一起抹了，实测那样读到的是 2 counts 的垃圾。
 *   ⇒ 所以温度只当作"大致的冷热趋势"显示，**过温保护默认关闭**
 *     （寄存器 13 = 0 = 不启用；真要过温保护建议外挂 NTC/DS18B20）。
 *   如果哪天接上外置传感器，把这个通道换成对应的 AINx 即可。 */
#define ADC_MUX_TEMP 0x18u

/* ---- 辅助 ADC 流水线：电流 PA2/AIN0、电压 PA10/AIN8、内部温度 轮流 ----
 * ★ 关键顺序（之前那版电流卡死/漂就是因为没按这个来）：
 *     每拍开头  harvest()：把【上一拍触发】的那一路结果取回来
 *     然后       adc_read(7)：读电位器（会重新写 INPUTCTRL、并等它转换完）
 *     最后       trigger()  ：到点了才触发下一路辅助转换
 *   触发排在电位器之后 ⇒ 两个转换永远不会同时抢 ADC；
 *   而且触发之后【不等待】，这一拍就结束了 ⇒ 控制环里没有任何阻塞。
 *
 * ★★ 还有一条实测出来的坑：**换通道之后的第一笔转换是"旧值"**（上一次那个通道的），
 *    所以每一路都要【连采两笔、只用第二笔】。以前只有"电位器"这条路径踩过这个坑
 *    （关键读数要连读几次取最后一笔），辅助通道没做 —— 结果就是"电流 0.84A、
 *    温度 125℃"这种假数据（温度假超限还会把舵机卸力）。
 *    实现：pass=1 的第一笔丢掉 → 下一拍 pass=2 用同一通道再转一次才采信。 */
#define AUX_CURR 1u
#define AUX_VOLT 2u
#define AUX_TEMP 3u
/* ★ 2026-09-26 改 1 → 16：辅助通道（电流/电压/温度）根本不需要 400Hz，但它每抢一次
 *   ADC 就会让【电位器那一拍读不到】。原来 AUX_EVERY=1 时，辅助每路要 2 拍，
 *   结果是"电位器隔一拍才读一次（1.25kHz）+ 另一拍直接用旧值（零阶保持台阶）" ——
 *   而位置环的 D 项和速度估计都是对位置差分，在台阶上算导数必然抖，
 *   这正是"P 只能加到 20、阻尼一大就振"的根因。
 *   改成 16 后：15/16 的拍子都有新电位器读数（≈2.2kHz），辅助每 6.4ms 刷新一次。 */
#define AUX_EVERY 1u

static uint32_t aux_which = AUX_CURR;  /* 当前这一路 */
static uint32_t aux_stage = 0u;        /* 0=空闲 1=第一笔(要丢)在转 2=第二笔(采信)在转 */
static uint32_t aux_div   = 0u;
static uint16_t aux_cur   = 0u;
static uint16_t aux_volt  = 0u;
static uint16_t aux_tmp   = 0u;
static uint16_t cur_zero  = 368u;   /* 零电流基准：上电时自动标定（见 Reset_Handler） */

/* 每拍开头调用。返回值：
 *   1 = 这一拍可以读电位器（ADC 空着）
 *   0 = 这一拍 ADC 被"辅助第二笔"独占，电位器这次不读（位置沿用上一次，只差 1 拍 ≈0.4ms）
 */
static int aux_adc_pump(void)
{
    if (aux_stage == 1u) {
        /* 第一笔已经转完，但换通道后的第一笔是旧值 ⇒ 丢掉，并且【不再动 MUX】，
         * 直接把第二笔发出去（MUX 不变，所以第二笔才是真值）。 */
        ADC_INTFLAG = 1u;
        ADC_SWTRIG  = (1u << 1);
        aux_stage = 2u;
        return 0;
    }
    if (aux_stage == 2u) {
        if (ADC_INTFLAG & 1u) {     /* 第二笔到了，采信 */
            uint16_t v = (uint16_t)(ADC_RESULT & 0x0FFFu);
            if (aux_which == AUX_CURR)      aux_cur  = v;
            else if (aux_which == AUX_VOLT) aux_volt = v;
            else                            aux_tmp  = v;
        }
        aux_stage = 0u;
    }
    return 1;
}

/* 电位器那次转换【结束之后】调用：到点就把下一路辅助通道的第一笔发出去 */
static void aux_adc_begin(void)
{
    if (aux_stage)
        return;
    if (reg[108] != 0xFFu)          /* ADC 普查模式：让位，别抢 ADC */
        return;
    if (++aux_div < AUX_EVERY)
        return;
    aux_div = 0u;

    /* 轮转到下一路 */
    aux_which = (aux_which == AUX_CURR) ? AUX_VOLT
              : (aux_which == AUX_VOLT) ? AUX_TEMP
              : AUX_CURR;
    uint32_t mux = (aux_which == AUX_CURR) ? 0u
                 : (aux_which == AUX_VOLT) ? 8u
                 : ADC_MUX_TEMP;

    ADC_INPUTCTRL = mux | (0x18u << 8) | (0xFu << 24);
    { uint32_t n = 400u; while ((ADC_STATUS & 0x80u) && n--) ; }   /* 等 INPUTCTRL 同步 */
    ADC_INTFLAG = 1u;
    ADC_SWTRIG  = (1u << 1);
    aux_stage = 1u;
}

/* ---------------- 总线 UART：SERCOM1 @500k，PA16 同脚收发 ---------------- */
static void uart_init(void)
{
    gclk_wait();
    GCLK_CLKCTRL = (uint16_t)((0x0Fu << 0) | (0u << 8) | (1u << 14));   /* SERCOM1 */
    gclk_wait();
    PM_APBCMASK |= (1u << 3);

    REG8(SERCOM1_BASE + 0x00u) = 0x01u;                  /* SWRST */
    { uint32_t n = 20000u; while ((REG8(SERCOM1_BASE) & 1u) && n--) ; }
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & 1u) && n--) ; }

    /* ★ TXEN / RXEN 在【CTRLB】的 bit16/bit17（ASF 头文件：
     *   SERCOM_USART_CTRLB_TXEN_Pos = 16 / _RXEN_Pos = 17）。
     *   我一度以为它们属于 CTRLA 并"修"过 —— 结果接收直接哑掉，
     *   这里回退成正确写法。（CTRLA 只放 ENABLE/MODE/SAMPR/RXPO。） */
    REG32(SERCOM1_BASE + 0x04u) = (1u << 16) | (1u << 17);   /* TXEN | RXEN */
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }

    /* ★ 用【16x 过采样】而不是 8x：8x 时每个位只采 3 个点，
     *   对波特率误差的容忍度只有 ±2% 左右；上位机那个 USB-TTL（CDC/CH340）
     *   在 1M 下的实际波特率一偏，命令方向就有 20~30% 的帧被读错或读丢
     *   （实测：命令方向 148/200，而舵机→上位机方向 200/200，完全是不对称的）。
     *   16x 每比特采 16 个点、取中间三个判决，容差 ~±5%，同样的硬件立刻稳。
     *   算术模式下 16x：BAUD = 65536*(1 - 16*f/24e6)
     *     1M   → 65536*(1-0.66667) = 0x5555
     *     500k → 0xAAAA   250k → 0xD555   128k → 0xEA27 */
    REG16(SERCOM1_BASE + 0x0Cu) = baud_trim(
        (reg[R_BAUD] == 0u) ? 0x5555u :
        (reg[R_BAUD] == 4u) ? 0xEC56u :
        (reg[R_BAUD] == 2u) ? 0xD555u :
        (reg[R_BAUD] == 3u) ? 0xEA27u : 0xAAAAu);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }

    /* ENABLE | MODE=USART_INT_CLK | TXEN(bit16) | SAMPR=0(16x) | RXPO=2(收发同一根脚)
     * ★ 实测：CTRLA 的 bit16 和 CTRLB 的 bit16/17 都要写 —— 只写一边接收会哑掉。 */
    REG32(SERCOM1_BASE + 0x00u) = (1u << 1) | (1u << 2) | (1u << 16) |
                                  (0u << 13) | (2u << 20);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 1)) && n--) ; }

    /* 引脚交给 SERCOM1 PAD2（mux C），并且使能输入缓冲（RX 要用） */
    uint8_t v = PORT_PMUX(PIN_BUS);
    v = (uint8_t)((v & 0xF0u) | 0x02u);
    PORT_PMUX(PIN_BUS) = v;
    /* PMUXEN=1 + INEN=1（不开内部上拉：这颗芯片的内部上拉只有 20~50kΩ，
     * 配上总线电容的上升时间 2~5µs，在 1 Mbps（1µs/位）下根本来不及拉高，
     * 实测反而多出帧错误。总线该由外面的强上拉/驱动决定电平）。 */
    PORT_PINCFG(PIN_BUS) = 0x03u;
    /* ★ 平时把总线脚放成【输入/高阻】，只有自己发的时候才驱动它。
     *   这颗芯片 TX/RX 是同一根脚，如果一直推挽驱动（原来的写法），
     *   上位机发命令时就会和舵机的"空闲高电平"顶牛 —— 实测命令方向
     *   10~20% 的帧被顶坏（校验错/整帧丢失），表现就是"有时候发指令没反应"。
     *   应答方向不受影响（那时只有舵机在驱动），所以读一直是好的。 */
    PORT_DIRSET = (1u << PIN_BUS);

    /* 接收通道选择（寄存器 71；默认 0 = 还是用 PA16） */
    /* ★ 总线驱动模式（寄存器 76）：默认 0 = 一直推挽驱动总线
     *   （实测这条总线上"谁都不驱动"时是低电平 = 没有有效上拉，
     *    所以必须由舵机自己把空闲电平拉高，否则收不到任何东西）；
     *   76 = 1 = 平时放手（高阻）、只在发送时接管 —— 只有在自己给总线加了
     *   上拉电阻（1k~4.7k 到 VCC）之后才这么设，多颗舵机挂同一条总线时应该用这个。 */
    /* ★★ 76=1（多机总线，飞特/白牌单总线的正确做法，见 ref_xaobao_servo_hack 第 8 节）：
     *   信号线是 TX/RX 分时复用的同一根 TTL 线，"同一时刻只有一个节点发送，所有节点同时监听"；
     *   空闲高电平由【每个节点自己的上拉】提供（原作者自制通信板用 10K 电阻，1Mbps 无压力）。
     *   所以放手时必须三件事一起做，缺一个都不行：
     *     ① 关 SERCOM 的 TXEN —— 否则 TX 仍驱动这根脚（PINCFG 复用给 SERCOM 后，
     *        只清 PORT 方向是没用的，实测：另一颗按住复位就 100/100，一跑起来就全挂）；
     *     ② 打开内部上拉（PULLEN）—— 给总线提供空闲高电平；PULLEN 的拉的方向由 OUT 位给，
     *        所以先把 OUT 置 1，再把 PINCFG 设成 PMUXEN|INEN|PULLEN = 0x07；
     *     ③ 方向设成输入（真高阻），自己发的时候才接管。 */
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);      /* CTRLB.TXEN = 0 */
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_OUTSET = (1u << PIN_BUS);                   /* 上拉方向 = 高 */
        PORT_PINCFG(PIN_BUS) = 0x07u;                    /* PMUXEN|INEN|PULLEN */
        PORT_DIRCLR = (1u << PIN_BUS);
    }

    /* ★ 使能接收中断（IRQ10 = SERCOM1）。顺序：
     *   ① 清 SERCOM 的全部中断标志（含读一次 DATA 把 RXC 落地）
     *   ② 清 NVIC 里 IRQ10 的 pending
     *   ③ INTENSET.RXC，并等 SYNCBUSY 落下去（同步到 APB 时钟域）
     *   ④ 最后才 NVIC ISER ⇒ 到这一步链路已经全部就绪，不会一开就炸 */
#if USE_RX_IRQ
    REG8(SERCOM1_BASE + 0x18u) = 0xFFu;              /* INTFLAG：写 1 清除 */
    (void)REG8(SERCOM1_BASE + 0x28u);                /* 读一次 DATA，彻底清掉 RXC */
    REG32(NVIC_ICPR) = (1u << 10);                   /* 清 pending */
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }
    REG8(SERCOM1_BASE + 0x16u) = 0x04u;              /* INTENSET.RXC */
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }
    __asm__ volatile("dsb" ::: "memory");
    REG32(NVIC_ISER) = (1u << 10);                   /* NVIC：使能 IRQ10 */
    __asm__ volatile("dsb" ::: "memory");
#endif
}

static void uart_tx(uint8_t b)
{
    uint32_t n = 20000u;
    while (!(REG8(SERCOM1_BASE + 0x18u) & 0x01u) && n--) {
        if ((n & 0x3FFu) == 0u) wdt_feed();
    }
    REG8(SERCOM1_BASE + 0x28u) = rev8(b);
}

#if !USE_RX_IRQ
static int uart_rx_pop(uint8_t *out)
{
    if (REG8(SERCOM1_BASE + 0x18u) & 0x04u) {     /* RXC */
        *out = rev8(REG8(SERCOM1_BASE + 0x28u));
        return 1;
    }
    return 0;
}
#endif

/* ★ 总线接收中断（IRQ 10）：字节一到就搬进环形缓冲。
 *   只做这一件事，几微秒返回；这样主循环里 ADC/控制算多久都不会漏字节。
 *   读 DATA 会自动清 RXC 标志。 */
/* ★★【试过、已回退】用 SysTick 时间戳 + 中断里测帧尾 + 空转补偿来压 SYNC_READ 的
 *   时间片（目标：14 颗一轮 11.6ms → 3.5ms，把每颗 0.8ms 的档位压到 0.25ms）。
 *   结果：所有变体都让同步读失败（跳过率 18%~100%），固件最后直接 HardFault：
 *     · PC 停在 Default_Handler，xPSR 的 IPSR = 3（HardFault）
 *     · 异常帧里 PC = 0x13a，正是本 ISR 的 `pop {r4,r5,r7,pc}`
 *       ⇒ 【ISR 的返回地址在栈上被写坏】；栈指针 0x20000fe0 正常、没有溢出迹象
 *   中途排掉的两个坑（结论有效，下次做别再踩）：
 *     ① 时间基准不能用"每个字节都刷新"的时间戳：第二颗舵机在等自己档位时会先收到
 *        第一颗的应答字节，基准被顶掉 ⇒ 必须只记【请求帧尾】那一瞬；
 *     ② delay() 每单位的实际时长随编译/CPU 频率/flash 等待周期变 ⇒ 写死常数必错；
 *        在 Reset_Handler 里标定（1MHz、无等待周期）和 24MHz 下运行也不一致。
 *   ⇒ 方向是对的，但必须【一次只改一处】：先只加"读 SysTick"跑通，再加帧尾，
 *     再加补偿。一次改三处 ⇒ HardFault 定位成本极高。当前保持验证过的版本。 */

void SERCOM1_Handler(void)
{
    uint8_t fl = REG8(SERCOM1_BASE + 0x18u);
    if (fl & 0x80u) {                              /* INTFLAG.ERROR（粘性，必须清） */
        rx_hw_err++;
        REG8(SERCOM1_BASE + 0x18u) = 0x80u;        /* 写 1 清除，否则永远置着 */
    }
    if (fl & 0x04u) {                              /* INTFLAG.RXC */
        uint8_t b = rev8(REG8(SERCOM1_BASE + 0x28u));
        rx_seen = 1u;
        rx_bytes++;
        uint8_t nh = (uint8_t)((rx_head + 1u) & (RXBUF_SZ - 1u));
        if (nh != rx_tail) {
            rxbuf[rx_head] = b;
            rx_head = nh;
        } else {
            g.ch_pin[0]++;          /* ★ 环形缓冲满 → 这个字节被丢掉了（计数用来看是不是固件丢的） */
        }
    }
}

/* ---------------- H 桥 / 软件 PWM ---------------- */
#define PWM_STEPS 300u       /* 300 档，每档 4 个 nop ≈ 767Hz~1kHz（软件 PWM） */

/* H 桥驱动量（提前声明：TCC0 的 pwm_apply 要用到） */
static uint32_t g_duty = 0;
static uint32_t g_dir = 0;
static uint32_t g_nsleep = 0;
/* ★ 2026-09-26 深夜：高速追踪记录器要用的"本拍真正加在 H 桥上的占空比"。
 *   pwm_period 里算完（含换向消隐）就存这里，control_update 里记进追踪缓冲。 */
static uint32_t dbg_applied_duty = 0u;
static uint8_t  dbg_kick_on = 0u;        /* 调试：本拍是否在"起步踢一脚" */
static uint8_t  dbg_holding = 0u;        /* 调试：本拍是否在"保持"（零占空比） */
/* ★★ 模式切换保护（2026-09-27）—— 见 sram_write / control_update 里的说明：
 *   位置模式(33=0)和力矩模式(33=3)【共用 42-43】，但语义完全不同
 *   （位置模式 = 目标位置 0..4095；力矩模式 = 目标电流 带符号 mA）。
 *   只切 33 而不更新 42 ⇒ 上一个模式的数值被当成新模式的单位继续用。
 *   实测：位置停在 2048 时只写 33=3，舵机按"2048mA"把占空比顶到 100%、
 *   0.5 秒把轴推走 1525 counts；力矩模式(42=0)只写 33=0，目标位置成了 0、
 *   被限位夹到 540，轴从 3813 冲到 1074。⇒ 切模式后【必须】收到一次对应的目标值才放行。 */
static uint8_t  g_mode_lock = 0u;        /* 1 = 刚切过模式，还没收到目标值 ⇒ 先滑行 */
static uint8_t  g_last_mode = 0xFFu;
static int32_t  g_cur_est_ma = 0;        /* 估计电流（mA，带符号）：见电流估计器 */
static int32_t  g_vel_est = 0;           /* 位置净位移得到的转速估计（counts/s，带符号） */

/* ---------------- 到达段"飞行记录器"（专查中速档过冲，用 SWD 读 blob 里的 rec_*） ----------------
 * 目的：看清"末段到底发生了什么" —— 是规划点冲过头，还是实际位置跟不上/刹不住，
 *       以及方向位翻转次数、被换向消隐掐掉多少拍（这两个数是"反向刹车能力只有 15%"的主嫌）。
 * 触发：目标一变就清零；|goal−pos| 首次 < 200 counts 时开始记，每 4 拍一条，共 16 条 ≈ 25.6ms。 */
static uint8_t  rec_state = 0u;      /* 0=等触发 1=记录中 2=记满 */
static uint8_t  rec_i = 0u;
static uint8_t  rec_div = 0u;
static uint16_t rec_flips = 0u;      /* 目标变化以来 g_dir 翻转次数 */
static uint16_t rec_blank = 0u;      /* 同上期间被消隐掐掉 duty 的拍数 */
static uint16_t rec_ticks = 0u;      /* 同上期间控制拍数 */
static uint16_t rec_peak = 0u;       /* 记录段内 |pos−goal| 的最大值（≈过冲） */
static uint8_t  rec_prev_dir = 9u;

/* ================= 高速追踪记录器（2026-09-26 深夜加，专查"小阶跃为什么慢"）=================
 * 背景：实测 40 counts（3.5°）的小阶跃要 40ms 才走完，而且前 24ms 位置一动不动 ——
 *       但把制动规划(71)/临近限速(39)/换向消隐(88)/阻尼(37) 一个个关掉，结果**完全不变**。
 *       说明问题不在这些旋钮上，必须直接看"舵机每一拍到底输出了多少占空比"。
 *
 * ★ 关键：**每条控制拍都记一条**，所以在主循环里统一调用（而不是在 control_update 里），
 *   否则任何"提前 return"的保护分支都会让时间轴断裂、看不出真实耗时。
 * 缓冲区放在 .bss 里（由链接器安排），地址通过 g.pad[7] 暴露给调试器。
 * 格式：每控制拍 1 个 uint32（控制周期 0.4ms）：
 *        [11:0]  pos（电位器 counts）
 *        [23:12] tgt（规划点）
 *        [30:24] ★【TCC0_CCB1 >> 3】= 硬件比较寄存器真正拿到的值（等效 %，0..150）
 *                （原来是 duty_now 等效%，但实测"记录值 53% 却不动"，
 *                  所以直接读硬件寄存器，把"软件算了但没写进去"这种情况排除掉）
 *        [31]    g_nsleep（0 时 pwm_apply 会把占空比强按成 0 —— 这是关键嫌疑）
 *        ★ g_dir 单独按位存 trace_dir[]（128 位 = 16 字节），不占主字。
 * 触发：goal 一变就从第 0 条开始记；128 条（≈51ms）记满就冻结。
 * 用法：先 `wr(94,1)` 开追踪，给一个阶跃，等 200ms，再用 SWD dump（地址见 g.pad[7]）。
 */
#define TRACE_N     96u
static uint32_t trace_buf[TRACE_N];
static uint8_t  trace_dir[TRACE_N / 8u];
static uint32_t trace_idx = TRACE_N;
static uint16_t trace_last_goal = 0xFFFFu;
static uint8_t  trace_last_ol = 0u;
/* control_update 里每拍更新，供主循环记录（避免早退分支漏记） */
static uint16_t dbg_pos = 0u, dbg_tgt = 0u, dbg_goal = 0u;
/* 早退原因计数（暴露到 g.ch_pin[2..6]，看保护有没有在偷偷掐力） */
static uint32_t dbg_n_oc = 0u, dbg_n_stall = 0u, dbg_n_hold = 0u, dbg_n_norm = 0u;
static void trace_push(uint16_t p, uint16_t t, uint16_t gl, uint32_t duty_now);

static void trace_push(uint16_t p, uint16_t t, uint16_t gl, uint32_t duty_now)
{
    uint32_t pc;
    if (trace_last_goal != gl || trace_last_ol != reg[95]) {
        trace_last_goal = gl; trace_last_ol = reg[95]; trace_idx = 0u;
    }
    if (trace_idx >= TRACE_N)
        return;
    (void)duty_now;
    pc = duty_now & 0x7Fu;                    /* 由调用方决定记什么：占空比 或 某通道 ADC>>5 */
    trace_buf[trace_idx] = (uint32_t)p | ((uint32_t)t << 12) | (pc << 24)
                         | ((g_nsleep ? 1u : 0u) << 31);
    if (g_dir)
        trace_dir[trace_idx >> 3] |= (uint8_t)(1u << (trace_idx & 7u));
    else
        trace_dir[trace_idx >> 3] &= (uint8_t)~(1u << (trace_idx & 7u));
    trace_idx++;
}

static void tcc0_set_freq(uint8_t code);      /* PWM 频率档（寄存器 70） */

/* ★ TCC0 硬件 PWM（2026-09-26）：
 *   原来 PWM 是主循环里 300 步 busy-loop 翻 PA05，占满 CPU、频率只有 ~1kHz、
 *   还会被接收中断扰动（波形抖动）。PA05 本身就是 **TCC0/WO1（mux F）**，
 *   所以只要把引脚复用到 TCC0、配好周期/比较值，波形就由硬件自动产生：
 *     · 20kHz（24MHz ÷ 1200）—— 空心杯电机该跑的频段，纹波/发热/可听声都小
 *     · 占空比分辨率 1200 档（内部仍用 0..300 的刻度，输出时 ×4）
 *     · CPU 释放出来（控制环已经从 1.3ms 提到 0.4ms，见下面的 CTL_DIV）
 *   固件开关：USE_HW_PWM=1 用 TCC0；=0 回到软件 bit-bang（两份代码都留着）。 */
#define USE_HW_PWM 1
/* ★ 控制节拍：每 CTL_DIV 个 PWM 周期跑一次控制环。
 *   26 → 20kHz/26 ≈ 769Hz（1.3ms，老标定）
 *    8 → 20kHz/8  = 2.5kHz（0.4ms，提速后）
 *   速度/时间/计数类常量都要跟着这个改，下面三个宏就是"重标定"用的：
 *     CTL_MS10 ：控制周期（0.1ms 为单位）→ 目标时间换算式里用
 *     SPD_K/S  ：速度档换算 vmax16 = (sp*SPD_K)>>SPD_S（1.3ms 时是 336/12）
 *     TICK_K   ：与老 1.3ms 的倍数，用来把"按拍计数"的常量（消隐、堵转判定）换算 */
#define CTL_DIV   8u
#define CTL_MS10  4u
#define SPD_K     104u
#define SPD_S     12u
#define TICK_K    3u
#define FF_K      68u          /* 速度前馈系数：out += vel16*FF_K/256（单位：占空比% / (counts/控制周期)）
                               * ★ 重标定（2026-09-26）：用轮模式开环实测"占空比 ↔ 转速"曲线
                               *   5%→157、6%→211、9%→320、12%→422、18%→656 counts/s
                               *   ⇒ 斜率 ≈ 35.5 counts/s 每 1% 占空比 = 0.0142 counts/周期 每 1%
                               *   ⇒ 满占空比 ≈ 1.42 counts/周期（3550 counts/s）。所以 FF_K ≈ 70。
                               *   原来写 174（≈2.5 倍）⇒ 规划速度只要 >0.57 counts/周期 前馈就把输出顶到
                               *   100% 占空比，速度规划/制动完全失去权限：实测 300 counts 阶跃冲过头
                               *   35 counts、再花 130ms 拉回来（"到位后在目标附近晃"的根因）。 */
#define DEC_K     8u          /* 制动规划系数：接近目标时 vmax ≤ sqrt(2·DEC_K·d_rem)（1/256 单位） */
/* ★ 临近目标限速系数（Q4：16 = 1.0 = 1/256 counts/周期² 的减速度）。
 *   v_cmd 被压到 ≤ sqrt(2·a·剩余距离)。它决定"末段用多大的减速度逼近目标"。
 *   ★★ 2026-09-27 实测（sp=0 全速 1500→2500，各 6 次中位）：
 *        旧默认(=2.0) 过冲 40 counts(3.47°) 到位 316ms
 *        =1.0         过冲 20 counts(1.76°) 到位 326ms   ← 取这个
 *        更细的 Q4 让"1.0 以下"也能试（0.5 / 0.75），见下。
 *   寄存器 39 = 系数×16（0 = 默认 16=1.0；255 = 关掉限速）。 */
#define BRK_A_Q4  8u              /* = 0.5（见上面的实测表：全速过冲 1.23° / 到位 361ms） */
#define DAMP_K    80u         /* 速度阻尼（**巡航档**）。★2026-09-27 从 150 降到 80：
                               *   实测"中速走位不顺"的根因就是这个增益把速度估计的量化
                               *   放大成 ±10% 的占空比台阶（sp=500 巡航段占空比标准差
                               *   150→55~61、120→45.6、80→34~39）。
                               *   末段/跟踪那一档不受影响（|vel16| < 128 时用 reg90=32）。
                               *   代价（单调取舍，实测）：sp=0 过冲 1.23°→1.32°、
                               *   综合评分 102.5→105.3；换中速平滑度 +25%。
                                *   想更顺就把 reg37 调到 80，想更准就调回 150。
                                *   规律：这个"阻尼"作用在【速度跟踪误差】上
                                *   （v_meas=(err_prev−err)*32 = 实际速度 − 规划速度），
                                *   增益越大 → 速度估计的量化被放大得越多 → 中速巡航的
                                *   占空比台阶越大（上面那组实测就是这个规律）。
                                * 寄存器 37 可运行时改（255 = 关；值域 1..254）。 */
#define TCC0_BASE   0x42001400u
#define TCC0_CTRLA  REG32(TCC0_BASE + 0x00u)
#define TCC0_SYNCBUSY REG32(TCC0_BASE + 0x08u)
#define TCC0_INTFLAG REG32(TCC0_BASE + 0x2Cu)
#define TCC0_WAVE   REG32(TCC0_BASE + 0x3Cu)
#define TCC0_PER    REG32(TCC0_BASE + 0x40u)
#define TCC0_CCB1   REG32(TCC0_BASE + 0x74u)   /* CCB[1]：比较缓冲，周期边界生效 */
#define PWM_PERIOD_CK 1199u                 /* 24MHz/(1199+1) = 20kHz */

static void tcc0_init(void)
{
    gclk_wait();
    GCLK_CLKCTRL = (uint16_t)((0x11u << 0) | (0u << 8) | (1u << 14));   /* TCC0 ← GCLK0 */
    gclk_wait();
    PM_APBCMASK |= (1u << 5);                                           /* TCC0 APB 时钟 */

    TCC0_CTRLA = 1u;                                                    /* SWRST */
    { uint32_t n = 20000u; while ((TCC0_CTRLA & 1u) && n--) ; }
    TCC0_WAVE = (2u << 0);                                              /* WAVEGEN = NPWM（单斜率） */

    /* PA05 → TCC0/WO1（mux F = 5；PA05 是奇数脚 ⇒ 用 PMUX 的高半字节） */
    uint8_t v = PORT_PMUX(PIN_EN);
    v = (uint8_t)((v & 0x0Fu) | 0x50u);
    PORT_PMUX(PIN_EN) = v;
    PORT_PINCFG(PIN_EN) = 0x01u;                                        /* PMUXEN=1 */
    PORT_DIRSET = (1u << PIN_EN);

    TCC0_CTRLA = (1u << 1) | (0u << 8);                                 /* ENABLE + DIV1 */
    { uint32_t n = 20000u; while ((TCC0_SYNCBUSY & 1u) && n--) ; }
    tcc0_set_freq(reg[R_PWM_FREQ]);                                     /* 频率档（87 号寄存器） */
    TCC0_CCB1 = 0u;
}

/* PWM 频率档（寄存器 87）：
 *   0 = 20.0kHz（默认）  1 = 26.7kHz  2 = 40kHz  3 = 16kHz
 * 这四个档的"占空比换算系数"(PER+1)/300 都是整数（4/3/2/5），不用做除法。
 * 滋滋声若来自 PWM 纹波，提到 40kHz 基本就听不见了。 */
static uint16_t pwm_k = 4u;              /* 占空比换算：CCB1 = duty300 × k */

static void tcc0_set_freq(uint8_t code)
{
    uint16_t per;
    uint32_t k;
    switch (code) {
    case 1:  per = 899u;  k = 3u; break;      /* 24MHz/900  = 26.7kHz */
    case 2:  per = 599u;  k = 2u; break;      /* 24MHz/600  = 40kHz   */
    case 3:  per = 1499u; k = 5u; break;      /* 24MHz/1500 = 16kHz   */
    default: per = 1199u; k = 4u; break;      /* 24MHz/1200 = 20kHz   */
    }
    TCC0_CTRLA &= ~(1u << 1);                                 /* 先停 */
    { uint32_t n = 20000u; while ((TCC0_SYNCBUSY & 1u) && n--) ; }
    TCC0_PER = per;
    pwm_k = k;
    TCC0_CCB1 = 0u;
    TCC0_CTRLA |= (1u << 1);                                  /* 再开 */
    { uint32_t n = 20000u; while ((TCC0_SYNCBUSY & 1u) && n--) ; }
}

/* 把内部 0..300 的占空比写进 TCC0；关力时直接给 0 */
static void pwm_apply(uint32_t duty300)
{
    if (!g_nsleep)
        duty300 = 0u;
    if (duty300 > PWM_STEPS)
        duty300 = PWM_STEPS;
    TCC0_CCB1 = duty300 * (uint32_t)pwm_k;                    /* 0..PER */
}

static void hbridge_init(void)
{
    /* PA03 / PA04 / PA05 都是普通 GPIO 输出 */
    for (uint32_t p = 0; p < 32u; p++)
        PORT_PINCFG((uint8_t)p) = 0x02u;
    PORT_DIRSET = (1u << PIN_NSLEEP) | (1u << PIN_PH) | (1u << PIN_EN);
    PORT_OUTCLR = (1u << PIN_NSLEEP) | (1u << PIN_PH) | (1u << PIN_EN);
}

/* ★ 波特率微调（寄存器 77，有符号，单位 0.4%，范围 -12..+12）：
 *   适配器/上位机的实际波特率和我们 24MHz 晶振算出来的值可能差 1~3%，
 *   16x 模式下 BAUD = 65536 - d，其中 d 正比于波特率 ⇒ 按比例缩放 d。
 *   0 = 不微调（默认）。 */
static uint16_t baud_trim(uint16_t base)
{
    int32_t t = (int8_t)reg[77];
    if (t == 0)
        return base;
    if (t > 12) t = 12;
    if (t < -12) t = -12;
    int32_t d = (int32_t)(65536u - base);
    /* 不用除法（freestanding 下没有 __aeabi_uidiv）：d/256 ≈ d/250 */
    d = d + (int32_t)((d >> 8) * t);
    if (d < 1) d = 1;
    if (d > 65535) d = 65535;
    return (uint16_t)(65536 - d);
}

/* ★ 连发测试（寄存器 79 置 1 触发）：连着发 1000 个 0x33，让上位机去数收到多少。 */
static void bus_burst(void)
{
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) |= (1u << 16);       /* 76=1：发之前把 TXEN 打开 */
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    }
    PORT_DIRSET = (1u << PIN_BUS);
    for (uint32_t i = 0; i < 1000u; i++)
        uart_tx(0x33u);
    for (uint32_t i = 0; i < 20000u; i++)
        wdt_feed();
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);      /* 发完真放手 */
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRCLR = (1u << PIN_BUS);
    }
    reg[79] = 0u;
}

/* ★ 总线自环自检（寄存器 78 置 1 触发）：TX/RX 同一根脚，自己发 500 字节看收回多少。
 *   结果放 pad[3]（发出）/ pad[4]（收回）/ pad[6]（硬件错误）。 */
static void bus_selftest(void)
{
    uint32_t got0 = rx_bytes, err0 = rx_hw_err;
    if (reg[76]) {                                       /* 76=1：自环测试也要先接管总线 */
        REG32(SERCOM1_BASE + 0x04u) |= (1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    }
    PORT_DIRSET = (1u << PIN_BUS);
    REG32(SERCOM1_BASE + 0x04u) |= (1u << 17);
    for (uint32_t i = 0; i < 500u; i++)
        uart_tx(0x33u);
    for (uint32_t i = 0; i < 200000u; i++)
        wdt_feed();
    g.pad[3] = 500u;
    g.pad[4] = rx_bytes - got0;
    g.pad[6] = rx_hw_err - err0;
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);      /* 真放手 */
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRCLR = (1u << PIN_BUS);
    }
    reg[78] = 0u;
}

/* 32 位整数除法（freestanding 下没有 __aeabi_uidiv）：只在"目标时间"换算时用一次，
 * 一次约 30µs，发生在指令刚下发的时刻，不影响接收。 */
static uint32_t udiv32(uint32_t n, uint32_t d)
{
    if (d == 0u) return 0u;
    uint32_t q = 0u, r = 0u;
    for (int32_t i = 31; i >= 0; i--) {
        r = (r << 1) | ((n >> i) & 1u);
        if (r >= d) { r -= d; q |= (1u << i); }
    }
    return q;
}

/* 整数平方根（逐位法，16 次循环）：梯形速度规划里算"减速距离"用。
 * freestanding 环境没有 math 库，也没法用浮点。 */
static uint32_t isqrt32(uint32_t n)
{
    uint32_t r = 0u, bit = 1u << 30;
    while (bit > n)
        bit >>= 2;
    while (bit) {
        if (n >= r + bit) {
            n -= r + bit;
            r = (r >> 1) + bit;
        } else {
            r >>= 1;
        }
        bit >>= 2;
    }
    return r;
}

/* ★ 诊断用：寄存器 72 置 1 → 主循环进入"只听不算"约 2 秒
 *   （完全不跑 ADC/PWM/控制环，只收字节 + 喂狗）。
 *   如果这时候丢字节消失了 ⇒ 丢字节是被我们自己的控制环挤掉的（程序问题）。 */
static void quiet_listen(void)
{
    reg[72] = 0u;
    for (uint32_t i = 0; i < 1500000u; i++) {
        if ((i & 63u) == 0u) wdt_feed();   /* 别每圈都喂：写 WDT.CLEAR 会停 CPU */
        protocol_poll();
    }
}

static void uart_set_baud(uint8_t code)
{
    uint16_t b;
    switch (code) {
    case 0:  b = 0x5555u; break;   /* 1M   @24MHz 16x */
    case 1:  b = 0xAAAAu; break;   /* 500k */
    case 2:  b = 0xD555u; break;   /* 250k */
    case 3:  b = 0xEA27u; break;   /* 128k */
    case 4:  b = 0xEC56u; break;   /* 115200（诊断用：标准波特率下上位机更准） */
    default: b = 0xAAAAu; break;
    }
    b = baud_trim(b);
    /* 8x 过采样下改 BAUD 要"先关 USART → 写 → 再开"，只等 SYNCBUSY 有时不生效 */
    REG32(SERCOM1_BASE + 0x00u) &= ~(1u << 1);          /* ENABLE = 0 */
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 1)) && n--) ; }
    REG16(SERCOM1_BASE + 0x0Cu) = b;
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }
    REG32(SERCOM1_BASE + 0x00u) |= (1u << 1);           /* ENABLE = 1 */
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 1)) && n--) ; }
}

#if !USE_RX_IRQ
/* 环形接收缓冲：只存"待解析"的原始字节，主循环里消费 */
static void rx_push(uint8_t b)
{
    uint8_t nh = (uint8_t)((rx_head + 1u) & (RXBUF_SZ - 1u));
    if (nh != rx_tail) {
        rxbuf[rx_head] = b;
        rx_head = nh;
    }
}
#endif

static int rx_pop(uint8_t *b)
{
    if (rx_tail == rx_head)
        return 0;
    *b = rxbuf[rx_tail];
    rx_tail = (uint8_t)((rx_tail + 1u) & (RXBUF_SZ - 1u));
    return 1;
}

/* 跑一个"控制拍"= CTL_DIV 个 20kHz PWM 周期 ≈0.4ms（实测 0.44ms），期间一直轮询总线 */
static void pwm_period(void)
{
    rec_ticks++;
    if (g_nsleep) {
        PORT_OUTSET = (1u << PIN_NSLEEP);
    } else {
        PORT_OUTCLR = (1u << PIN_NSLEEP);
    }
    if (g_dir)
        PORT_OUTSET = (1u << PIN_PH);
    else
        PORT_OUTCLR = (1u << PIN_PH);

    /* ★ 换向消隐：方向一翻转，先停 5 个 PWM 周期（约 6.5ms）再驱动。
     *   否则 H 桥在换向瞬间会"刹车/顶死"，表现就是"先嗡嗡响、过一会才动"。 */
    static uint32_t last_dir = 99u;
    static uint32_t dir_lock = 0;
    uint32_t duty_now = g_duty;
    static uint32_t last_duty = 0u;
    if (g_dir != last_dir) {
        last_dir = g_dir;
        /* 消隐拍数可由寄存器 88 调（0 = 默认 5×TICK_K；0xFF = 关） */
        /* ★ 2026-09-27：默认从 2×TICK_K 缩到 1×TICK_K（6→3 拍）。
         *   实测（sp=0 全速 1500→2500，各 6 次中位）：消隐关掉/减半能把过冲从 2.0° 压到 1.36°，
         *   因为换向刹车那 2.5ms 的"零驱动"正好发生在最需要减速的时候。
         *   H 桥（PH/EN 型）自己带死区，这段消隐只是"等电流衰减"，不需要那么长。 */
        dir_lock = (reg[R_BLANK] == 0xFFu) ? 0u
                 : (reg[R_BLANK] ? (uint32_t)reg[R_BLANK] : (1u * TICK_K));
        /* ★★★ 2026-09-26 深夜：**从"没在出力"的状态换向不需要消隐**。
         *   追踪实测（开环 53% 直驱的逐拍记录）：起步头 15 拍占空比被消隐强按成 0，
         *   也就是每次起步白丢 6.2ms —— 这是"指令下去要等一会儿才动"的最大来源之一。
         *   消隐的本意是"换向前等桥里的电流关断"，可上一拍根本没出力时桥里没有电流，
         *   等这段纯属浪费。⇒ 只在上一拍真的在驱动时才消隐。 */
        /* ★★ 2026-09-27：再收紧一条 —— 只有"上一拍确实在较大电流下驱动"时才消隐。
         *   低速走位（sp≈100 ⇒ 占空比 10~20%）时位置环的修正会频繁改方向，
         *   每翻一次就白丢 6 拍（2.5ms）⇒ 实测速度在 130↔780 counts/s 之间一顿一顿。
         *   低占空比时桥里电流很小，没有"等它关断"的必要。
         *   旋钮：寄存器 105 = 触发消隐的最小上一拍占空比（0 = 默认 60 ≈20%，0xFF = 永远消隐）。 */
        uint32_t bthr = (reg[105] == 0xFFu) ? 0u
                      : (reg[105] ? (uint32_t)reg[105] : 60u);
        if (last_duty <= bthr)
            dir_lock = 0u;
    }
    if (dir_lock) {
        dir_lock--;
        rec_blank++;                 /* 记账：这一拍的反向刹车被消隐吃掉了 */
        duty_now = 0u;
    }
    last_duty = duty_now;
    dbg_applied_duty = duty_now;     /* ★ 追踪记录器用：本拍真正加在 H 桥上的占空比 */
#if USE_HW_PWM
    /* ★ 占空比交给 TCC0（硬件），这里只等一个"控制节拍"：
     *   20kHz ⇒ 50µs 一个 PWM 周期，等 **CTL_DIV=8** 个 = **0.4ms**（提速后的控制周期）。
     *   （老标定是等 26 个 = 1.3ms；那时所有速度/时间常量都按 1.3ms 算，
     *     提速后用 CTL_MS10 / SPD_K / TICK_K 三个宏重标定了。）
     *   ★ 这里【绝不喂狗】：写 WDT.CLEAR 会把 CPU 停住等同步，正好掐掉接收中断
     *     （2026-09-26 那个"上位机→舵机丢 9%"的真根因）。喂狗留给主循环每拍一次。 */
    pwm_apply(duty_now);
    {
        uint32_t n = 0u;
        while (n < CTL_DIV) {
            if (TCC0_INTFLAG & 0x01u) {          /* OVF */
                TCC0_INTFLAG = 0x01u;            /* 写 1 清 */
                n++;
            }
        }
    }
#else
    for (uint32_t i = 0; i < PWM_STEPS; i++) {
        if (g_nsleep && i < duty_now)
            PORT_OUTSET = (1u << PIN_EN);
        else
            PORT_OUTCLR = (1u << PIN_EN);

#if !USE_RX_IRQ
        /* 每一步都收一次总线：500k 下一个字节 20us，PWM 一步约 4~5us，绝不会漏 */
        if (uart_rx_pop(&b))
            rx_push(b);
#endif

        for (volatile uint32_t k = 0; k < 4u; k++)
            __asm__ volatile("nop");
    }
    PORT_OUTCLR = (1u << PIN_EN);
#endif
}

/* ---------------- SCS 协议 ---------------- */
static void send_frame(const uint8_t *body, uint8_t n)   /* body = ID..最后一个数据字节 */
{
    uint8_t s = 0;
    for (uint8_t i = 0; i < n; i++)
        s = (uint8_t)(s + body[i]);
    /* ★ 发送期间把 RX 关掉（RXEN 在 CTRLB bit17）：自己的回声不进 RX。
     *   实测这是目前最稳的做法 —— 留着 RXEN 收自己的回声时，回声帧会污染
     *   解析状态机，主机帧的校验错会从 0.4% 飙到 34%。 */
    REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 17);      /* CTRLB.RXEN = 0 */
    { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    if (reg[76]) {
        /* ★★ 76=1（多机总线）时必须把 SERCOM 的 TXEN 也打开/关掉：
         *   只动 PORT 方向是不够的 —— 引脚复用给 SERCOM 且 TXEN=1 时，
         *   SERCOM 的 TX 依然在驱动这根脚。实测铁证：
         *     把另一颗舵机【按在复位里】(引脚真高阻) → 同步读 100/100 全通；
         *     另一颗一跑起来（哪怕 reg[76]=1、PORT.DIR=0）→ 立刻全挂。
         *   ⇒ 只有把 TXEN 关掉，空闲时才是真的高阻，多颗才能挂同一条总线。 */
        REG32(SERCOM1_BASE + 0x04u) |= (1u << 16);   /* CTRLB.TXEN = 1 —— 接管总线 */
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRSET = (1u << PIN_BUS);
    }
    uart_tx(0xFFu); uart_tx(0xFFu);
    for (uint8_t i = 0; i < n; i++)
        uart_tx(body[i]);
    uart_tx((uint8_t)(~s));
    /* 等最后一个字节真正移出去（TXC） */
    {
        uint32_t t = 20000u;
        while (!(REG8(SERCOM1_BASE + 0x18u) & 0x02u) && t--)   /* INTFLAG.TXC */
            ;
    }

    REG32(SERCOM1_BASE + 0x04u) |= (1u << 17);       /* CTRLB.RXEN = 1 */
    { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);  /* CTRLB.TXEN = 0 —— 真放手（高阻） */
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRCLR = (1u << PIN_BUS);
    }
    g.tx_frames++;
}

static void reply_ack(void)
{
    uint8_t body[3];
    body[0] = reg[R_ID];
    body[1] = 2u;          /* LEN = INSTR + ERROR + CK */
    body[2] = g_err;       /* 真实错误码 */
    send_frame(body, 3);
}

static void reply_data(uint8_t addr, uint8_t len)
{
    uint8_t body[4 + 32];
    if (len > 32u) len = 32u;
    body[0] = reg[R_ID];
    body[1] = (uint8_t)(len + 2u);
    body[2] = g_err;                       /* 错误码 */
    for (uint8_t i = 0; i < len; i++)
        body[3u + i] = (uint8_t)((addr + i < REGN) ? reg[addr + i] : 0u);
    send_frame(body, (uint8_t)(3u + len));
}

static void sram_write(uint8_t addr, const uint8_t *d, uint8_t n)
{
    for (uint8_t i = 0; i < n; i++) {
        uint8_t a = (uint8_t)(addr + i);
        /* #11 锁：寄存器 48 置 1 时，禁止改写"配置类"寄存器（真舵机就是这样锁 EEPROM） */
        if (reg[R_LOCK] && a != R_LOCK && reg_is_cfg(a))
            continue;
        if (a < REGN) {
            /* ★★ 2026-09-27：配置寄存器【真的变了】就抬门闩。
             *   以前普通 WRITE 走这条路径却从不置脏，只有 REG_WRITE+ACTION 会 ——
             *   用 WRITE 改 P/ID/波特率掉电就丢（实测：写 P=22、SWD 复位后还是 20）。 */
            if (reg_is_cfg(a) && reg[a] != d[i])
                cfg_suspect = 1u;
            reg[a] = d[i];
            /* ★★ 模式切换保护（和 g_mode_lock 的注释一起看）：
             *   写"模式寄存器"发现模式真的变了 ⇒ 上锁，等一次对应的目标值才放行。
             *   写在 sram_write 里（而不是控制环里）是为了让【同一帧里的多字节写】也算数：
             *   SYNC_WRITE 用 addr=33 一次写 33..43 时，循环先写 33（上锁）、再写 42（解锁），
             *   控制环永远看不到中间的"错配"状态。 */
            if (a == R_MODE) {
                if (reg[R_MODE] != g_last_mode) {
                    g_last_mode = reg[R_MODE];
                    g_mode_lock = 1u;
                }
            }
            /* 收到目标值（位置 42-43 / 速度 46-47）就解锁 */
            if ((a >= R_GOAL_POS_H && a <= R_GOAL_POS_L) ||
                (a >= R_GOAL_SPEED_H && a <= R_GOAL_SPEED_L))
                g_mode_lock = 0u;
        }
    }
}

/* #8 REG_WRITE(4) 只暂存，ACTION(5) 才真正生效（真舵机是这么用的） */
static uint8_t g_pend_addr = 0;
static uint8_t g_pend_len = 0;
static uint8_t g_pend_data[8];
static uint8_t g_pend_valid = 0;

/* 处理一个完整帧（buf = ID 开头，含 CK，长度 n） */
static void handle_frame(const uint8_t *buf, uint8_t n)
{
    if (n < 3u) { g.rx_err++; return; }
    uint8_t id = buf[0];
    uint8_t s = 0;
    for (uint8_t i = 0; i < (uint8_t)(n - 1u); i++)
        s = (uint8_t)(s + buf[i]);
    if ((uint8_t)(~s) != buf[n - 1u]) { g.rx_err++; return; }   /* 校验不对 */

    if (id != reg[R_ID] && id != BCAST) { g.rx_err++; return; }

    uint8_t instr = buf[2];
    g.last_instr = instr;
    g.last_addr = buf[3];
    g.last_len = buf[1];
    g.rx_frames++;

    switch (instr) {
    case INSTR_PING:
        if (id != BCAST) reply_ack();
        break;

    case INSTR_READ:
        if (n >= 4u && id != BCAST)
            reply_data(buf[3], buf[4]);
        break;

    case INSTR_WRITE:
        if (n >= 4u)
            sram_write(buf[3], &buf[4], (uint8_t)(n - 5u));
        if (id != BCAST && reg[R_RESPONSE])
            reply_ack();
        /* 波特率码写进来之后立刻生效（回完 ACK 再切，免得主机收不到应答）
         * 码值：0=1M  1=500k  2=250k  3=128k */
        if (buf[3] == R_BAUD)
            uart_set_baud(reg[R_BAUD]);
        if (buf[3] == 77)                 /* 波特率微调：立刻重新套用 */
            uart_set_baud(reg[R_BAUD]);
        if (buf[3] == R_PWM_FREQ) {       /* PWM 频率档：立刻切换 */
            tcc0_set_freq(reg[R_PWM_FREQ]);
            cfg_touch();                  /* 存下来，下次上电还是这一档 */
        }

    case INSTR_REG_WRITE:      /* #8 只暂存，不生效 */
        if (n >= 5u) {
            g_pend_addr = buf[3];
            uint8_t cnt = (uint8_t)(n - 5u);
            if (cnt > 8u) cnt = 8u;
            g_pend_len = cnt;
            for (uint8_t i = 0; i < cnt; i++)
                g_pend_data[i] = buf[4u + i];
            g_pend_valid = 1u;
        }
        if (id != BCAST && reg[R_RESPONSE])
            reply_ack();
        break;

    case INSTR_ACTION:
        if (g_pend_valid) {                       /* #8 现在才真正写进去 */
            sram_write(g_pend_addr, g_pend_data, g_pend_len);
            if (g_pend_addr == R_BAUD)
                uart_set_baud(reg[R_BAUD]);
            if (reg_is_cfg(g_pend_addr))
                cfg_touch();
            g_pend_valid = 0u;
        }
        if (id != BCAST) reply_ack();
        break;

    case INSTR_RESET:
        regs_default();
        /* ★ 真舵机的 RESET 就是"恢复出厂"：这里顺手把 Flash 配置区擦掉，
         *   否则复位后又会把保存的参数读回来（以前那个坑）。 */
        cfg_erase();
        if (id != BCAST) reply_ack();
        break;

    /* 同步写：不回答。params = ADDR LEN [ID DATA...]... */
    case INSTR_SYNC_WRITE: {
        uint8_t addr = buf[3];
        uint8_t per  = buf[4];
        uint8_t i = 5u;
        while ((uint8_t)(i + 1u + per) <= (uint8_t)(n - 1u)) {
            if (buf[i] == reg[R_ID])
                sram_write(addr, &buf[i + 1u], per);
            i = (uint8_t)(i + 1u + per);
        }
        break;
    }

    /* 同步读（原厂 SCS 没有，我们自己加上）：params = ADDR LEN ID... */
    case INSTR_SYNC_READ: {
        uint8_t addr = buf[3];
        uint8_t len  = buf[4];
        uint8_t slot = 0;
        uint8_t me = 0xFFu;
        /* ★ 帧内布局：handle_frame 收到的是 &buf[2]，所以
         *     [0]=ID [1]=LEN [2]=INSTR [3]=addr [4]=len [5..]=ID列表 [n-1]=CK
         *   ⇒ ID 列表从下标 5 开始（★ 我曾经"修"成 7，结果把 ID1 整颗跳过、
         *     两颗全都不应答 —— 记在这儿别再犯）。 */
        for (uint8_t i = 5u; i < (uint8_t)(n - 1u); i++, slot++) {
            if (buf[i] == reg[R_ID]) { me = slot; break; }
        }
        if (me != 0xFFu) {
            /* ★★ 按官方 SYNC READ 语义：回复按请求里的 ID 顺序依次返回。
             *   每颗从【自己处理到这一帧的那一刻】开始 delay ⇒ 主循环的 0.44ms
             *   相位抖动必须被时间片盖住，否则两颗的应答会重叠。 */
            /* 时间片 1300（≈0.8ms）：必须 >主循环相位抖动(0.44ms)+帧长(0.18ms)。
             * ★ 实测验过的取值：900（≈0.54ms）会撞、1300 不撞；14 颗一轮 ≈11.6ms，
             *   在 50Hz 的 20ms 预算内。想再快就得做"定时器驱动应答"的改造 ——
             *   那次尝试的结论和坑都记在上面那段注释里。 */
            delay((uint32_t)me * 1300u + 300u);
            reply_data(addr, len);
        }
        break;
    }

    default:
        g.rx_err++;
        break;
    }
}

/* 非阻塞解析：状态机把字节拼成帧 */
static void protocol_poll(void)
{
    static uint8_t buf[64];
    static uint8_t idx = 0;
    static uint8_t need = 0;
    uint8_t b;

    while (rx_pop(&b)) {
        if (need == 0u) {
            if (idx == 0u) {
                if (b == 0xFFu) buf[idx++] = b;
            } else if (idx == 1u) {
                if (b == 0xFFu) idx = 2u;
                else idx = 0u;
            } else {
                buf[idx++] = b;
                if (idx == 4u) {
                    /* buf = FF FF ID LEN，总长 = 2(头) + LEN */
                    need = (uint8_t)(4u + buf[3]);
                    if (need > 62u) { idx = 0; need = 0; }
                }
            }
        } else {
            buf[idx++] = b;
            if (idx >= need) {
                handle_frame(&buf[2], (uint8_t)(need - 2u));
                idx = 0; need = 0;
            }
        }
    }
}

/* ---------------- 位置环 ---------------- */
static int32_t i_sum = 0;
static int32_t last_err = 0;
static int32_t g_pos_sign = 1;   /* dir=1 时位置变大就是 +1（开机自动测） */
static int32_t g_dir_inv = 0;    /* 寄存器 29 = 1 时把方向反过来（调试/救急用） */
/* α-β 观测器状态（v5.22，见 control_update 里的说明）：位置估计(Q8)、速度估计(1/256 c/周期)、
 * 上一拍施加的带符号占空比（%，已折算到"位置正方向"） */
static int32_t g_obs_p = 0, g_obs_v = 0, g_obs_duty = 0;

static void control_update(void)
{
    /* ★ 辅助 ADC 流水线：多数拍"读电位器 + 起一路辅助"，
     *   但辅助的【第二笔】那一拍必须独占 ADC（电位器会改 MUX、把第二笔弄脏）。
     *   独占时位置沿用上一次的读数 —— 只差 1 拍 ≈0.4ms，对位置环没有影响。 */
    static uint16_t pot_hold = 2048u;
    static int32_t  pot_step = 0;          /* 拍间位置增量。⚠️ 现在【没人读它】："一阶外推"
                                            * 试过又回退了（见下面 else 分支的说明），这里
                                            * 只是把量留着，下次要再试外推时直接用，别以为是
                                            * 正在生效的功能（编译器 -Wunused-but-set 会提醒）。 */
    uint16_t pot;
    if (aux_adc_pump()) {
        pot = adc_read(7u);                   /* PA15 = AIN7 */
        pot_hold = pot;
        aux_adc_begin();                      /* 电位器转换结束，才轮到辅助通道 */
    } else {
        /* ★ 辅助通道独占 ADC 的那 2 拍：沿用上次读数（保持）。
         *   ⚠️ 试过"一阶外推"（pot_hold + pot_step）：外推值又被喂回 4 点滑动平均，
         *   形成正反馈 —— 位置估计会自己跑偏，位置环误判"已到位"而松力，
         *   停一下再补 → sp=500 过冲从 1.8° 恶化到 11~19°。已回退成保持。
         *   因为 AUX_EVERY=16，这种"台阶拍"只占 2/16，对 D 项的影响比原来小得多。 */
        pot = pot_hold;
    }
    /* ★ 电位器均值滤波（4 点滑动平均，照原厂固件的做法）：
     *   抑制测量抖动 → 不会在目标附近反复小幅修正（那会有"微弱电流声"） */
    static uint16_t fbuf[4] = { 2048u, 2048u, 2048u, 2048u };
    static uint8_t  fi = 0;
    fbuf[fi] = pot;
    fi = (uint8_t)((fi + 1u) & 3u);
    uint16_t pos = (uint16_t)(((uint32_t)fbuf[0] + fbuf[1] + fbuf[2] + fbuf[3]) >> 2);
    static uint16_t pos_last = 2048u;
    pot_step = (int32_t)pos - (int32_t)pos_last;      /* 拍间增量（外推已回退，暂无人读） */
    pos_last = pos;

    /* ================= α-β 速度观测器（v5.22）=================
     * 原来的速度估计 = 8 拍差分"量化过的位置"（v_meas=(err_prev-err)*32）：
     *   分辨率只有 32/8 = 4（1/256 counts/周期）一档、还带 ~1.6ms 相位滞后，
     *   阻尼增益一大就把量化噪声放大成抖动/振荡 —— 这是"增益上不去"的根因。
     * 观测器融合两路信息：
     *   ① 执行器模型：占空比 → 稳态转速（前馈标定 1% 占空比 ≈ 35.5 counts/s = 3.64/256 counts/周期）
     *   ② 位置测量（v5.22 起每拍都有新读数，见 AUX_EVERY 的改动）
     * ⇒ 低噪声、低延迟的速度估计 g_obs_v（1/256 counts/周期）。
     * 旋钮：寄存器 92 = α×256（0 = 关，默认关；建议 ~77 = 0.30）
     *       寄存器 93 = β×256（默认 6 ≈ 0.023） */
    if (reg[92] != 0u) {
        int32_t beta = reg[93] ? (int32_t)reg[93] : 6;
        /* g_obs_duty 是"3 档/1%"的占空比（0..300 刻度），
         * 1% = 3 档 ≈ 35.5 counts/s = 3.64（1/256 c/周期）⇒ ×(310/256) 即得 Q8 速度。
         * ★ 不能写除法：freestanding 没有 __aeabi_idiv（编译期就报未定义符号）。 */
        int32_t v_ss = (g_obs_duty * 310) >> 8;        /* Q8 counts/周期 */
        g_obs_v += (v_ss - g_obs_v) >> 5;              /* 一阶执行器模型，K=1/32 */
        g_obs_p += g_obs_v;                            /* 位置预测（Q8） */
        int32_t r = ((int32_t)pos << 8) - g_obs_p;     /* 量测残差（Q8 counts） */
        g_obs_p += (r * (int32_t)reg[92]) >> 8;        /* 位置校正 */
        g_obs_v += (r * beta) >> 8;                    /* 速度校正 */
    } else {
        g_obs_p = (int32_t)pos << 8;
        g_obs_v = 0;
        g_obs_duty = 0;
    }
    /* 寄存器空间(0..4095) → 传感器 counts（重映射关时原样返回） */
    uint16_t goal = reg2sensor(get_u16(R_GOAL_POS_H, R_GOAL_POS_L));
    /* ★ 目标位置夹紧到【实测可用行程】内，避免死顶 + 触发过流保护 */
    /* ★ 目标位置夹紧【只对位置模式】做：力矩模式（33=3）下 42-43 是"目标电流 mA"，
     *   被限位 540..3800 一夹就成了 540 ⇒ 力矩目标永远是 540mA（实测就是这么跑飞的）。
     *   轮模式（33=1）也不该受位置限位影响。 */
    if (reg[R_MODE] == 0u) {
        uint16_t lo = get_u16(R_MIN_ANGLE_H, R_MIN_ANGLE_L);
        uint16_t hi = get_u16(R_MAX_ANGLE_H, R_MAX_ANGLE_L);
        if (hi > 4095u) hi = 4095u;
        if (lo > hi) lo = 0u;
        if (goal < lo) goal = lo;
        if (goal > hi) goal = hi;
        put_u16(R_GOAL_POS_H, R_GOAL_POS_L, sensor2reg(goal));   /* 回写到寄存器空间 */
    }
    g.pot_raw = pot;
    /* ★ 调试：ADC 通道普查（寄存器 108 = 要测的 MUXPOS，0xFF = 关；上电默认 0xFF）。
     *   打开时把该通道【原始值】写进 g.pot_raw（调试器读 / 追踪器录）。
     *   ★★ 必须同时把辅助流水线停掉（aux_stage=0 + aux_adc_begin 里直接 return），
     *   否则两个转换互相抢 ADC/改 MUX，读数全是垃圾 —— 我第一版就是这么误判的。
     *   只动调试字段、不动位置环用的 pot ⇒ 普查时舵机行为不受影响。 */
    if (reg[108] != 0xFFu && reg[108] <= 0x1Fu) {
        g.pot_raw = adc_read(reg[108]);
        aux_stage = 0u;
    }
    /* ★ 多通道观察（寄存器 110 = 1）：每拍把 8 个候选通道各读一次，放进 g.ch_pin[]，
     *   调试器一次 dump 就能同时拿到 8 路 + 位置 ⇒ 可以"随便捏/松"事后按位置分组统计，
     *   不用卡时间。代价是每拍多花 ~240µs（控制环变慢），只用于排查。 */
    if (reg[110] != 0u) {
        static const uint8_t mw[8] = {0u, 3u, 4u, 5u, 7u, 8u, 9u, 0x18u};
        for (uint32_t k = 0; k < 8u; k++)
            g.ch_pin[k] = adc_read(mw[k]);
        aux_stage = 0u;
    }
    g.pos_now = pos;
    g.goal = goal;
    dbg_pos  = pos;                   /* ★ 追踪记录器用（每拍都更新，含所有早退路径） */
    dbg_goal = goal;
    /* ★ goal 连续多少拍没变（2026-09-26 深夜）：用来区分"上位机在连续流式发目标"
     *   和"给一个静态目标" —— 前者不许进"保持"（否则每 20ms 都要重新起步，
     *   实测这就是跟踪滞后的最大来源）。 */
    static uint32_t goal_age = 999u;
    {
        static uint16_t g_prev = 0xFFFFu;
        if (g_prev != goal) { g_prev = goal; goal_age = 0u; }
        else if (goal_age < 60000u) goal_age++;
    }
    put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos));   /* 反馈也回到寄存器空间 */

    /* ---- 电流 / 负载 / 电压 / 温度：数据来自上面那条非阻塞流水线 ---- */
    {
        /* ★ 零电流基准 = 上电时自动标定的 cur_zero（见 Reset_Handler）。
         *   为什么不能写死 368：实测这颗板子的电流采样是【中点偏置的双向采样】，
         *   H 桥使能与否、静置还是转动，读数都在 ~1900 上下（1800~1950）。
         *   原来按 368 当零点 ⇒ 静置就报 0.84A，离 0.95A 过流阈值只差一点，
         *   舵机会莫名其妙卸力（"发个角度就没反应"）。 */
        int32_t d = (int32_t)aux_cur - (int32_t)cur_zero;
        if (d < 0) d = 0;
        /* #3 电流标定：按官方 2A 满量程。实测 0A ≈ raw 368、满量程 4095 ⇒ 约 0.054%/count。
         * 这里用"10mA 为单位"：2.00A = 200。 */
        /* ================= 电流估计器（2026-09-27）=================
         * ★ 这颗板子【没有电流采样】（反编译原厂固件只采电位器、DRV8838 也没有电流/故障输出，
         *   上面的 aux_cur 那一路实测恒定不变）⇒ 电流只能用电机模型反算：
         *
         *     I ≈ (V × 占空比 − Ke × ω) / R
         *
         *   · V      = reg[62]（实测电压，0.1V）
         *   · 占空比 = g_obs_duty（带符号的施加占空比，0..±300）
         *   · ω      = 位置 80 拍（≈33ms）净位移 EMA（counts/s，带符号）
         *   · Ke     = 空载标定：8.9V / 3733 counts/s ⇒ 0.002384 V/(counts/s)
         *              （含 H 桥压降的等效值）
         *   · R      = 电机 11.46Ω（万用表实测）+ H 桥 ~0.5Ω ≈ 12Ω
         *              ⚠ 厂家把这颗标称 **20 kg·cm**（50 g，用户称过）；若按那个标称反推
         *                （kt≈1.43 N·m/A）堵转电流该有 ≈1.37A、R≈6Ω —— 和万用表
         *                测的 11.46Ω 对不上。见 项目框架与执行计划.md §22.64.4。
         *                这里**仍按实测的 12Ω** 折算（力控标定就是按它做的），
         *                所以报告的电流在"高扭矩"工况下可能偏小一半左右。
         *   精度 ±20~30%（R 随温度漂、Ke 有批次差、摩擦/齿隙没法建模），
         *   但足够做"当前电流显示 / 过流保护 / 力矩模式 / 碰撞检测"。
         *   ★ 空载时电流本来就接近 0，信噪比最差；带载反而准。 */
        static uint16_t vel_prev = 0u;
        static uint8_t  vel_n = 0u;
        if (++vel_n >= 80u) {
            int32_t dv = (int32_t)pos - (int32_t)vel_prev;
            vel_prev = pos; vel_n = 0u;
            /* ★★ 电位器 0↔4095 回绕【解卷绕】（2026-09-27 补，比之前的"夹紧"正确）：
             *   这颗舵机没有机械限位，连续旋转时读数会突然从 4095 跳回 0（或反之），
             *   净位移瞬间变成 ±4095 ⇒ 速度/电动势估计被带飞。
             *
             *   之前是直接"夹到 ±150"—— 实测证明这不够：回绕时 dv=−4095 被夹成 −150，
             *   符号是【反的】⇒ emf 项和 V·duty 相加，估计电流瞬间冲到 +742mA 的假值
             *   （开环 50% 实测：回绕前 ~20mA，回绕那一拍 742mA）。
             *
             *   正确做法：先判断"这是不是回绕"，是就把 ±4096 补回去，再夹紧兜底。
             *   依据：80 拍（≈35ms）物理上最多走 ~140 counts（4000 counts/s 硬件极限），
             *   所以 |dv| > 2048 只可能是回绕（半量程），绝不是真实运动。 */
            if (dv >  2048) dv -= 4096;
            if (dv < -2048) dv += 4096;
            if (dv >  150) dv =  150;
            if (dv < -150) dv = -150;
            g_vel_est += ((dv * 30) - g_vel_est) >> 1;  /* 33ms 净位移 → counts/s，再平滑 */
        }
        /* ★★ 这里【现算】带符号占空比，不要用 g_obs_duty —— 那条变量是在位置环里赋值的，
         *   而"开环调试路径"和"力矩模式"都在那行之前就 return 了 ⇒ 估计电流恒为 0
         *   （实测：堵转 50% 占空比、理论 375mA，估计值只有 0mA，害得整轮标定数据作废）。 */
        int32_t duty3 = (g_dir ? (int32_t)g_duty : -(int32_t)g_duty)
                      * ((g_pos_sign > 0) ? 1 : -1);    /* 带符号（0..±300） */
        int32_t vs_mV3 = (int32_t)reg[R_VOLTAGE] * duty3;          /* V×3 的 mV */
        /* ★ Ke 重标定（2026-09-27）：原来用"8.9V/3733"=0.002384，但那把【摩擦电流×R】
         *   也当成电动势了 ⇒ Ke 偏高 8%，高速时模型算出"负电流"（实测 −850mA）。
         *   用两档标定消掉摩擦项（100%→3733 counts/s、50%→1705 counts/s）：
         *     ΔV = Ke·Δω ⇒ Ke = (8.9−4.45)/(3733−1705) = 0.002194
         *   取 0.0022（Q10：2206）。 */
        int32_t emf_mV3 = (g_vel_est * 2206 * 3) >> 10;            /* Ke×ω×3 的 mV */
        int32_t net_mV3 = vs_mV3 - emf_mV3;
        int32_t i_ma = (net_mV3 * 28) >> 10;                       /* /36.6 ≈ /(3×12Ω) */
        /* ★★ 物理上限钳位（2026-09-27）：电流不可能超过 V/R（堵转电流）。
         *   实测证据：大阶跃换向那一瞬估计值冲到 −1516 mA，而 8.8V/12Ω 的物理上限
         *   只有 ~730mA；同时电源被拉到 5.5V。原因是速度估计用 80 拍（35ms）净位移，
         *   换向瞬间它还是"上一个方向"的值 ⇒ emf 项和 V·duty 变成【相加】。
         *   这个假尖峰有两个害处：
         *     ① 上位机"当前电流"跳变（用户看得到）；
         *     ② 会被过流保护当成真过流去卸力（阈值 load≥120 即 |I|≥1193mA）——
         *        正是"运动中途突然卸一下力"的来源之一。
         *   上限按实测电压算：V_mV/R，用 (v×17)>>1 = v×8.5 逼近 v×100/12=8.33
         *   （freestanding 没有 __aeabi_idiv，不能用除法）。下限 100mA 兜底。 */
        {
            int32_t imax = ((int32_t)reg[R_VOLTAGE] * 17) >> 1;
            if (imax < 100) imax = 100;
            if (i_ma >  imax) i_ma =  imax;
            if (i_ma < -imax) i_ma = -imax;
        }
        g_cur_est_ma = i_ma;                            /* 调试/上报用（带符号 mA） */
        put_u16(121u, 122u, (uint16_t)i_ma);            /* ★ 估计电流（mA，带符号 16 位） */
        /* ★★ 镜像到 64-65（2026-09-27）：一次 SYNC_READ 就能把
         *   "位置+速度+负载+电压+温度+估计电流+移动+碰撞"全读回来。
         *   原来估计电流(121-122)和碰撞(123)离状态块(56-63)太远，一次同步读拿不全，
         *   只能发【两条】—— 2 颗就要 2 次往返≈3.4ms，14 颗就是 23.4ms，
         *   直接超过 50Hz 的 20ms 预算。64/65/67/68 本来就是空的，正好用。
         *   （121-122 保留为"主地址"，两边内容一样，旧文档/脚本不用改。） */
        put_u16(64u, 65u, (uint16_t)i_ma);
        int32_t load = (i_ma < 0) ? -i_ma : i_ma;
        load = (load * 103) >> 10;                      /* /10（≈×0.1006，避免除法） */
        if (load > 200) load = 200;
        put_u16(R_PRESENT_LOAD_H, R_PRESENT_LOAD_L, (uint16_t)load);
        put_u16(R_CURRENT_H, R_CURRENT_L, (uint16_t)load);
        /* ★ 2026-09-27：把电流通道的【低噪声原始读数】也放到寄存器空间（112-113，×8），
         *   这样上位机不用 SWD 就能看到 1/8 count 分辨率的原始值 —— 用来判定
         *   "这一路到底有没有电流信号"（2A 满量程的中点偏置采样，0.75A 堵转
         *   应该推动 ~1400 counts，绝不是几 counts）。
         *   实现：对 aux_cur 做 K=1/64 的一阶滑动平均（噪声 ±10 counts → 平均后 <2），
         *   再把平均值 ×8 上报（低 8 位放 112，高 8 位放 113）。 */
        {
            static uint32_t ic_acc = 0u;
            if (ic_acc == 0u) ic_acc = (uint32_t)aux_cur << 6;
            ic_acc += (uint32_t)aux_cur - (ic_acc >> 6);   /* K = 1/64 滑动平均 */
            put_u16(112u, 113u, (uint16_t)((ic_acc >> 3) & 0xFFFFu));
        }

        /* #9 电压：PA10 = AIN8 是【电池分压】——实测 8V→2515、6V→1888（正好 0.75×），
         * 满量程 4095 ≈ 13.0V，换算 0.1V 单位 = raw × 130 / 4096。 */
        uint32_t v10 = ((uint32_t)aux_volt * 130u) >> 12;
        reg[R_VOLTAGE] = (uint8_t)(v10 > 255u ? 255u : v10);
        g_err &= (uint8_t)~(0x02u | 0x08u);
        if (reg[R_MIN_VOLT] && v10 < (uint32_t)reg[R_MIN_VOLT]) g_err |= 0x02u;   /* 欠压 */
        if (reg[R_MAX_VOLT] && v10 > (uint32_t)reg[R_MAX_VOLT]) g_err |= 0x08u;   /* 过压 */

        /* ★ 温度(63)：只给"大致冷热趋势"。
         *   这颗芯片的内部温度传感器实测不可信（详见 ADC_MUX_TEMP 那段注释）：
         *   读数在 1800~2020 之间乱跳，而这个通道的刻度只有 ~0.8 counts/℃
         *   ⇒ 单次值的误差就有 ±100℃。
         *   这里做"每 0.33 秒更新一次的一阶低通"，读数按"上电时刻 = 25℃"的相对值给。
         *   只在噪声里取趋势，别当温度计看。 */
        static uint32_t tdiv = 0u, tf = 0u, hot_n = 0u;
        if (++tdiv >= 256u) {                    /* 256 拍 × 0.4ms ≈ 0.10s */
            tdiv = 0u;
            if (aux_tmp != 0u) {
                if (tf == 0u) {
                    tf = aux_tmp;
                } else {
                    int32_t dv = (int32_t)aux_tmp - (int32_t)tf;
                    tf = (uint32_t)((int32_t)tf + (dv >> 2));   /* 低通：8 次 ≈ 2.7s */
                }
            }
        }
        if (g_tmp_ref == 0u && tf != 0u)
            g_tmp_ref = (uint16_t)tf;
        {
            /* 温度传感器是负温度系数：越热读数越小 ⇒ 用 (上电值 - 当前值)。 */
            int32_t c = 25;
            if (g_tmp_ref != 0u && tf != 0u) {
                int32_t dv = (int32_t)g_tmp_ref - (int32_t)tf;
                /* ★ 死区 150 counts：把那个 ±100 counts 的噪声挡住，
                 *   噪声范围内就报 25℃（干净的"常温"），只有趋势明显变了才报高。 */
                if (dv > 150 || dv < -150) {
                    c = 25 + (int32_t)(((dv > 0 ? dv - 150 : dv + 150) * 5) >> 2);
                }
            }
            if (c < 0) c = 0;
            if (c > 125) c = 125;
            reg[R_TEMP] = (uint8_t)c;
        }
        /* 过温：默认【关闭】（寄存器 13 = 0）。要启用必须连续 3 秒超阈值才卸力，
         * 避免那个 ±100℃ 的噪声把舵机误卸力。 */
        if (reg[R_MAX_TEMP] && reg[R_TEMP] >= reg[R_MAX_TEMP]) {
            if (hot_n < 6000u) hot_n++;
            if (hot_n > 2300u) {
                g_nsleep = 0; g_duty = 0; reg[R_MOVING] = 0;
                g_err |= 0x04u;
                g.status = 0x36u;
                return;
            }
        } else {
            hot_n = 0u;
            g_err &= (uint8_t)~0x04u;
        }

        /* ★★ 过流阈值：**下面代码里用的是 `load >= 120`**，按 0~200 = 0~2A 的刻度
         *   ⇒ **≈1.19A**（换算过来 ≈1.70 N·m = 17.4 kg·cm，用标定的 kt=1.4324）。
         *   （这里原来写"0.95A"是更早一版的值，代码后来调到 120 了 —— 注释已更正。）
         *   ⚠ 仿真在 8V 下允许到 1.868 N·m = 19.0 kg·cm（1.30A），比这个阈值高约 10%
         *     ⇒ "仿真里能顶住、真机到 ~1.7 N·m 就卸力"。这个差**本轮决定先不动固件**
         *     （用户：舵机固件已定死，不改）；要处理就在仿真侧把力上限夹到 1.70 N·m。
         *     见 项目框架与执行计划.md §22.64.4。 */
        /* ★ 启动消隐：刚刚从"不动"变成"要动"的头 ~30ms 内不看过流。
         *   实测堵转只有 ~0.8A（按 11.46Ω 估），而起步浪涌会冲过阈值 → 原来会一触发
         *   就卸力、反复试探，表现就是"指令下去 100ms 不动、然后才走"。 */
        static uint32_t move_age = 99;
        if (g_duty > 0 && move_age > 8u * TICK_K)
            move_age = 0;                        /* 重新起步：消隐计数清零 */
        else if (g_duty == 0)
            move_age = 99;                       /* 停着：下次一动就重新计 */
        else if (move_age < 99u)
            move_age++;
        /* ★ 阈值放到 load ≥ 120（≈1.0A，按"raw 4095 = 2A"那套刻度）：
         *   电流那一路的绝对刻度没有台架标定过（只知道零点 ≈1900），
         *   所以这里只用来兜住"明显异常的大电流"；真正靠谱的堵转判定是下面
         *   那条"位置不动 300ms"（它不依赖电流刻度）。 */
        if (load >= 120 && move_age > 6u * TICK_K) {      /* 且已过启动消隐期（约 30ms） */
            g_nsleep = 0; g_duty = 0; reg[R_MOVING] = 0;
            g_err |= 0x20u;
            g.status = 0x37u;
            dbg_n_oc++;
            return;
        }
        g_err &= (uint8_t)~0x20u;
    }

    /* ================= 碰撞 / 堵转检测（2026-09-27）=================
     * 原理（不依赖任何电流采样）：**在"确实在出力"的时候，位置却持续跟不上** ⇒ 被外力顶住。
     *   · 占空比已经不小（≥20%）说明我们在使劲推；
     *   · |目标 − 实际| 持续超过阈值 ⇒ 推不动（被撞/被夹/卡死）。
     * 判据与旋钮：
     *   reg[124] = 误差阈值 counts（0 = 默认 30 ≈2.4°）
     *   reg[125] = 需要连续多少拍（0 = 默认 20 ≈ 8ms）
     * 结果：reg[123] bit0 = 碰撞/堵转标志（**上位机写 0 清除**）；bit1 = 被顶的方向。
     * 说明：不自动卸力（避免"一撞就瘫"），由上位机/策略决定怎么反应。 */
    {
        static uint32_t push_n = 0u, coll_t = 0u, coll_hold = 0u;
        static uint16_t push_pos = 0u;
        static uint8_t  coll_latch = 0u;
        int32_t ce = (int32_t)goal - (int32_t)pos;
        int32_t ace = (ce < 0) ? -ce : ce;
        int32_t cthr = reg[124] ? (int32_t)reg[124] : 30;
        /* ★ 曾经想把占空比门限做成"60 + |reg127|×3"，理由是重力前馈占了 20% 就该把门限
         *   抬到 40%。**实测证明这条路是错的**：reg127 是直接加在带符号输出上的前馈，
         *   稳态时位置环会用反向输出把它抵消掉 —— 写 reg127=+60 的实测结果是
         *   【位置顶偏 +200 counts、而上报的净占空比回到 0】（−60 对称）。
         *   也就是说"补偿了重力"的舵机在目标点附近的净占空比本来就是 ~0，
         *   抬门限只会把接触检测变迟钝。⇒ 门限固定 20%。 */
        const int32_t dthr = 60;                      /* 0..300 刻度（60 = 20%） */
        /* ★ 上位机写 0 ⇒ 清除（锁存位一起清） */
        /* ★ 64-65=估计电流、67=碰撞标志的【镜像】（见上面 put_u16(64) 的说明）：
         *   67 是给"一条 SYNC_READ 读全"用的；两个地址写 0 都能清除。 */
        if (reg[123] == 0u || reg[67] == 0u) {
            coll_latch = 0u; coll_hold = 0u; reg[123] = 0u;
        }
        if (++coll_t >= 10u) {                      /* 10 拍 ≈ 4.3ms 一个窗口 */
            coll_t = 0u;
            /* 判据第一层："在使劲推、误差还大"（只看误差会误判：正常快速走位时
             * 跟随误差本来就有几十~200 counts，规划点跑在前面）。 */
            if (g_nsleep && (int32_t)g_duty >= dthr && ace > cthr) {
                if (push_n == 0u) push_pos = pos;   /* 开始计时：记下起点 */
                if (push_n < 100000u) push_n++;
            } else {
                push_n = 0u;
            }
            /* ★★ "没动"要按【整个确认窗口的累计位移】判，不能只看每一拍的净位移：
             *   电位器噪声有 ±3~4 counts，逐拍比就会出现"这一拍 2、下一拍 5"的假跳动
             *   ⇒ 计数被反复清零、标志一闪一闪（实测：轴明明被顶死在 1144、占空比 51%，
             *   reg123 还在 0x07 / 0x04 之间来回跳）。改成跟"开始推的那一刻的位置"比：
             *   48ms 真被顶住就几乎不动（≤8 counts），真在走的话 48ms 至少几十 counts。 */
            uint32_t need = reg[125] ? (uint32_t)reg[125] : 12u;
            if (push_n >= need) {
                int32_t dsp = (int32_t)pos - (int32_t)push_pos;
                if (dsp < 0) dsp = -dsp;
                if (dsp <= 8) {
                    /* ★★ 2026-09-27 修：bit0 原来一旦置起就【再也不清】（只有上位机写 0
                     *   才清），于是"碰撞过后"reg123 会一直读 0x01 —— 50Hz 策略拿到的
                     *   是个永远为真的假信号。现在拆成三个语义：
                     *     bit0 = 当前正在顶/堵（跟着条件走，条件消失 ~250ms 后自动撤销）
                     *     bit1 = 被顶的方向（跟 bit0 一起撤销）
                     *     bit2 = 锁存：自上次"写 0 清除"以来发生过碰撞（给事件型检测用）
                     *   上位机写 0 依旧能立刻清掉全部三位。 */
                    coll_latch = 1u;
                    coll_hold = 0u;
                    reg[123] = (uint8_t)(1u | (ce < 0 ? 2u : 0u) | 4u);
                } else {
                    push_n = 0u;                /* 其实在动 ⇒ 不是碰撞 */
                }
            }
            if ((reg[123] & 1u) && push_n < need) {
                if (++coll_hold >= 62u)         /* 250ms 消抖 */
                    reg[123] = (uint8_t)(coll_latch ? 4u : 0u);
            }
            reg[67] = reg[123];                 /* 镜像到 67（给同步读用） */
        }
    }

    if (!reg[R_TORQUE_EN]) {
        g_nsleep = 0; g_duty = 0;
        reg[R_MOVING] = 0;
        i_sum = 0; last_err = 0;
        g.status = 0x31u;
        return;
    }
    g_nsleep = 1;

    /* ★★★ 调试：开环固定占空比直驱（2026-09-26 深夜加）
     *   起因：40 counts 小阶跃的逐拍追踪显示"施加 53% 占空比、nSLEEP=1、方向不变，
     *   位置却 12ms 一动不动；之后占空比降到 15~20% 反而开始走"。物理上讲不通，
     *   所以必须开环验证一次"占空比 → 转速"。
     *   寄存器 95 = 0 关；bit7 = 方向（1 = 与 g_pos_sign 反向）；低 7 位 = 占空比 %（1..100）。
     *   注意：这条只在调试时用，正常跑必须保持 reg[95] = 0。 */
    /* ★ 安全钥匙：必须【另一个寄存器 106 = 0xA5】才进这条路径 ——
     *   防止上位机误写一个字节（比如整块写寄存器）就把舵机切到"绕过全部保护的开环直驱"。
     *   ★ 曾经把钥匙放在 reg95 的 bit6，结果 0..100 的占空比被 6 位截断
     *     （100% → 36%），量出来的"空载速度"全是错的。钥匙必须独立寄存器。 */
    /* ★★ 安全兜底（2026-09-27 补）：开环调试路径绕过了位置环、也就绕过了
     *   "位置不动就卸力"的堵转保护；而这颗板子没有电流采样 ⇒ 过流保护本来就无效。
     *   实测教训：连续长时间开环 100% 堵住输出轴，舵机可能过热/掉线（我已经踩过一次）。
     *   ⇒ 强制 3 秒自动停机（约 7200 拍）；要再驱动必须重新写一次寄存器 95。
     *   计时在"本次开始驱动"时清零（用 prev 标志检测 0→非0 的跳变）。 */
    static uint32_t ol_ticks = 0u;
    static uint8_t  ol_active = 0u;
    if (reg[106] == 0xA5u && reg[95] != 0u) {
        if (ol_active == 0u) { ol_ticks = 0u; ol_active = 1u; }   /* 新一次驱动：重新计时 */
        uint32_t d = (uint32_t)(reg[95] & 0x7Fu);
        if (ol_ticks < 1000000u) ol_ticks++;
        /* 上限可用寄存器 117 调：0 = 默认 3s（约 7200 拍）；0xFF = 不限（只在受控测试时用）。 */
        {
            uint32_t olim = (reg[117] == 0xFFu) ? 1000000u
                          : (reg[117] ? (uint32_t)reg[117] * 2400u : 7200u);
        if (ol_ticks > olim) {
            reg[95] = 0u;
            g_duty = 0u;
            g_nsleep = 0u;
            ol_active = 0u;
            return;
        }
        }
        if (d > 100u) d = 100u;
        g_dir = (reg[95] & 0x80u) ? 1u : 0u;
        g_duty = d * 3u;
        /* ★ 上报施加的占空比（2026-09-27 补）：开环路径原来漏了这句，reg114 一直是 0，
         *   害得"电流估计自洽性追踪"把 V×duty 算成 0、整个分析跑偏。
         *   其它分支（力矩模式 line ~1915、位置环 line ~2681）都有报，这里也必须报。 */
        put_u16(114u, 115u, g_duty);
        reg[R_MOVING] = 1;
        dbg_n_norm++;
        return;
    }
    ol_active = 0u;          /* 没在开环驱动：下次再开环就重新计时 */

    /* ★★ 模式切换保护（2026-09-27）：刚切过模式、还没收到对应的目标值 ⇒ 先滑行（松力）。
     *   不加这段的实测后果：位置模式停在 2048 → 只写 reg33=3（不动 reg42）⇒ 舵机把
     *   "目标位置 2048"当成"目标电流 2048mA"⇒ 占空比顶到 100%、0.5s 把轴推走 1525 counts；
     *   反方向同理（力矩 42=0 → 只写 33=0 ⇒ 目标位置成了 0 ⇒ 被限位夹到 540，轴从 3813
     *   冲到 1074）。两种都是"切个模式就把关节甩出去"，在机器人上不能接受。
     *   放行条件：主机写一次 42-43（位置/力矩目标）或 46-47（速度目标）。
     *   ⇒ 上位机的正确用法：**切模式的那一瞬就把目标一起写过去**（两帧紧挨着）。
     *   那时候只会多滑行 1 拍（0.44ms），实测占空比 max 9、位置只动 1 count。 */
    if (g_mode_lock) {
        g_nsleep = 0u;              /* 输出桥关断 = 自由/滑行，不给任何力 */
        g_duty = 0u;
        reg[R_MOVING] = 0u;
        g.status = 0x3Cu;
        g_err &= (uint8_t)~0x20u;
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos));
        return;
    }

    /* ---- #2 运动规划：不再"直接跳到目标"，而是按【速度上限 + 加速度上限】 */
    /* #11 轮模式（模式寄存器 33 = 1）：不做位置环，直接按目标速度(46-47)恒速转；
     * 方向由"目标位置 vs 当前位置"给出（这样上位机不用新指令就能换向）。 */
    if (reg[R_MODE] == 1u) {
        int32_t sp = (int32_t)get_u16(R_GOAL_SPEED_H, R_GOAL_SPEED_L);
        sp = (int32_t)reg_spd2sensor((uint32_t)sp);        /* 寄存器 counts/s → 传感器 counts/s */
        int32_t wdir = ((int32_t)goal > (int32_t)pos) ? 1 : -1;
        /* ★ 轮模式改成【闭环恒速】。原来直接 duty = (sp>>4)×3 是开环：占空比↔转速的
         *   个体差异（电压/温度/摩擦/装配）全都不管，实测同一指令 300 能从 650 飘到
         *   780 counts/s。现在 = 占空比前馈 + 实测转速的积分修正，闭环到目标 counts/s。
         *   速度语义对齐飞特：46-47 = 0~1000，1000 = 满速。实测曲线（本机 @9V）：
         *     占空比 5%→157、9%→320、12%→422、18%→656 counts/s
         *   ⇒ 斜率 ≈ 35.5 counts/s 每 1% 占空比 ⇒ 满占空比 ≈ 3550 counts/s。 */
        static int32_t  w_trim = 0;             /* 积分修正（占空比 %） */
        static uint16_t w_last = 0xFFFFu;
        static uint16_t w_n = 0;
        static int32_t  w_dir = 0;
        if (sp <= 0) {
            g_duty = 0; reg[R_MOVING] = 0;
            g.status = 0x38u;
            w_trim = 0; w_last = 0xFFFFu; w_n = 0;
            return;
        }
        if (sp > 1000) sp = 1000;
        if (w_dir != wdir) {                    /* 换向就把积分和前一次采样清掉 */
            w_trim = 0; w_last = 0xFFFFu; w_n = 0; w_dir = wdir;
        }
        /* 实测转速：100 拍（≈40ms）的净位移（窗口长一点，抵消电位器 ±3 counts 的噪声） */
        if (w_last == 0xFFFFu)
            w_last = pos;
        if (++w_n >= 100u) {
            int32_t net = (int32_t)pos - (int32_t)w_last;
            if (net < 0) net = -net;
            int32_t vm = net * 25;               /* 净位移/40ms → counts/s */
            int32_t vt = (sp * 227) >> 6;         /* 目标 counts/s（≈ 3.55×sp） */
            w_trim += (vt - vm) >> 7;            /* 误差/128 → 占空比 % */
            if (w_trim >  35) w_trim =  35;
            if (w_trim < -25) w_trim = -25;
            w_last = pos; w_n = 0;
        }
        int32_t duty_pc = (sp * 103) >> 10;      /* 前馈：sp=1000 → 100% */
        duty_pc += w_trim;
        if (duty_pc < 0)   duty_pc = 0;
        if (duty_pc > 100) duty_pc = 100;
        g_duty = (uint32_t)duty_pc * 3u;
        if (wdir > 0) g_dir = (g_pos_sign > 0) ? 1u : 0u;
        else          g_dir = (g_pos_sign > 0) ? 0u : 1u;
        reg[R_MOVING] = 1;
        g.status = 0x39u;
        return;
    }
    static uint16_t tgt = 0xFFFFu;
    static int32_t  vel = 0;
    /* ================= 力矩模式（寄存器 33 = 3，2026-09-27）=================
     * 上位机把【目标力矩】写进 42-43（带符号 16 位，单位 = 估计电流 mA），
     * 固件用估计电流做 PI 闭环 → 输出占空比；位置由外力（重力/接触）决定。
     * 这正是 MuJoCo 里 actuator 的形式（给力矩 → 算加速度），RL 的 sim-to-real 顺很多。
     * 精度受估计器限制（±20~30%），够做柔顺/重力补偿/受力控制，不够精确力控。 */
    if (reg[R_MODE] == 3u) {
        /* ★ 寄存器里的原始目标（带符号 mA）。积分清零只认它 —— 见下面 iacc_q8 那段的说明。 */
        int32_t it_raw = (int32_t)(int16_t)get_u16(R_GOAL_POS_H, R_GOAL_POS_L);
        int32_t it = it_raw;
        /* ★★ 结构说明（第二版，2026-09-27）：**必须"模型前馈 + 慢积分"，不能纯积分**。
         *   原因：估计电流的反馈来自"33ms 净位移"，滞后很大（~17ms）。
         *   第一版用 iacc += (it - i_est)>>3（时间常数 8 拍 = 3ms）⇒ 环路自激，
         *   实测舵机直接跑飞（位置 507→3679 来回、i_est ±1000mA 乱跳）。
         *   现在：占空比 = (I·R + Ke·ω)/V 的模型前馈（占空比% = (it×12 + emf_mV)/v10）
         *        + 一个很慢的积分（>>7 ≈ 0.4ms×128 = 51ms 时间常数）修模型误差。
         *   这样开环就已经给出大致正确的力，积分只做小幅修正 ⇒ 稳定。 */
        int32_t v10v = reg[R_VOLTAGE] ? (int32_t)reg[R_VOLTAGE] : 90;
        int32_t emf_mV = (g_vel_est * 2384) >> 10;
        /* ★ 速度限制（防跑飞）：力矩模式下空载就是一直加速（物理如此，真舵机也一样），
         *   超过 reg[126]（0 = 默认 3200 counts/s）就把"目标电流"按比例压下来做个软限速，
         *   否则舵机会一路冲到电位器末端回绕、位置读数崩掉。
         *   0xFF = 不限速（想要"纯力矩源"时用）。 */
        if (reg[126] != 0xFFu) {
            int32_t vlim = reg[126] ? (int32_t)reg[126] * 25 : 3200;   /* reg126 单位 ≈100 counts/s */
            int32_t av = (g_vel_est < 0) ? -g_vel_est : g_vel_est;
            if (av > vlim) {
                /* ★ 超速就给【反向电流】去刹车 —— 只按比例缩放目标电流不够：
                 *   空载时"模型需要 100% 占空比"却只有 ~70mA 电流，速度会一直顶在硬件上限。
                 *   允许负电流才是真正的速度限制（真舵机的 torque 模式也是这样）。 */
                int32_t over = av - vlim;
                if (over > 300) over = 300;
                it = (g_vel_est > 0) ? -over : over;
            }
        }
        int32_t num = it * 12 + emf_mV;                 /* mV（I·R + 反电动势）*/
        uint32_t an = (uint32_t)(num < 0 ? -num : num);
        int32_t duty = (int32_t)udiv32(an, (uint32_t)v10v);
        if (num < 0) duty = -duty;
        static int32_t iacc_q8 = 0, ilast = 0;
        /* ★★ 积分清零【只能认寄存器里的目标】，不能认被软限速改过的 it：
         *   软限速介入时会把 it 换成反向刹车电流，若拿 it 判"目标变了"，
         *   限速一介入积分就被反复清零 ⇒ 稳态误差再也修不回来
         *   （实测：reg126=100 时目标 +300 只稳到 248mA，而 +150 能稳到 147mA ——
         *    区别就是 +300 更容易顶到限速、积分被清得更勤）。 */
        if (ilast != it_raw) { iacc_q8 = 0; ilast = it_raw; }   /* 目标一变就清积分（防绕） */
        /* ★★ 2026-09-27：积分改成 Q8 累加器。
         *   原来是 `iacc += (it - i_est) >> 7` —— 只要 |误差| < 128mA，>>7 的结果就是 0，
         *   【积分完全不动作】⇒ 稳态误差可以一直停在 ±127mA。
         *   实测证据（自由轴、目标 +300）：i_est 稳在 236~238mA，差 21%；目标 −150 时
         *   又偏成 −165~−201。这不是标定问题，是整数截断 —— 前馈再准也补不掉。
         *   现在把误差直接累加到 Q8（×128）累加器、应用时再 >>7：
         *     Ki 不变（约 128 拍修 1% 占空比），但没有截断死区 ⇒ 稳态误差能收敛到 0。
         *   大误差（≥128mA）时两种写法完全一样 ⇒ 不会破坏已经验证过的稳定性。 */
        iacc_q8 += (it - g_cur_est_ma);
        if (iacc_q8 >  (25 << 7)) iacc_q8 =  (25 << 7);
        if (iacc_q8 < -(25 << 7)) iacc_q8 = -(25 << 7);
        duty += iacc_q8 >> 7;
        if (duty > 100)  duty = 100;
        if (duty < -100) duty = -100;
        int32_t ps3 = ((int32_t)reg[29] ? -g_pos_sign : g_pos_sign);
        g_dir = (duty > 0) ? ((ps3 > 0) ? 1u : 0u) : ((ps3 > 0) ? 0u : 1u);
        g_duty = (uint32_t)((duty < 0) ? -duty : duty) * 3u;
        put_u16(114u, 115u, g_duty);                    /* 调试：施加占空比（力矩模式也要报） */
        /* ★★ 必须更新 g_obs_duty（带符号施加占空比）—— 电流估计器 I=(V·duty−Ke·ω)/R 用它。
         *   本分支在位置环那行赋值之前就 return 了，漏了这一步会让估计电流恒为 0、
         *   力矩闭环完全失效（实测：100% 占空比、i_est 只有 ±4mA）。 */
        g_obs_duty = (g_dir ? (int32_t)g_duty : -(int32_t)g_duty)
                   * ((g_pos_sign > 0) ? 1 : -1);
        g_nsleep = 1u;
        reg[R_MOVING] = 1;
        g.status = 0x3Bu;
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos));
        return;
    }
    /* ================= 目标流式前馈 SFF（v5.26，2026-09-26 深夜）=================
     * ★★ 为什么必须加：逐拍追踪 + 开环对照实验把"50Hz 跟踪差 2.6°"的原因定死了 ——
     *   ① 现在的规划器对【每个】新目标都跑一遍"√(2·a·d) 制动曲线"，到点速度归零 ⇒
     *      每 20ms 就在路点上"停车"，下一个目标再重新起步；
     *   ② 而这台齿轮箱从静止起步要 ~8ms 破静摩擦、速度时间常数 ≈20ms；
     *   ⇒ 每次起步都要重新加速，20ms 的周期根本不够，永远差一个周期。拟合出来就是
     *     "纯延迟 40ms、增益 1.00"（延迟 ≈ 1 个指令周期，增益 1 是因为最后总会追上）。
     *
     *   解法：检测"上位机在连续流式发目标"（goal 每隔固定拍数就变一次），
     *   这时**不要让规划点自己造一条曲线**，而是：
     *       规划点 = 目标（tgt = goal），前馈速度 = 目标自己的速度（Δgoal/Δt）
     *   于是舵机变成"速度前馈 + 位置修正"的跟踪器，不再在每个路点停车。
     *   目标一稳定下来（超过 3 个周期没动）就自动退回原来的规划器 —— 静态定位行为不变。
     *   旋钮：寄存器 101 = 0xFF 关掉 SFF（用于 A/B）。 */
    static uint16_t s_prev = 0xFFFFu;
    static uint16_t s_last = 0xFFFFu;
    static uint32_t s_age = 9999u;      /* 距上次目标更新的拍数 */
    static uint32_t s_hold = 0u;        /* 流式模式剩余拍数 */
    static int32_t  s_vff = 0;          /* 目标速度前馈（Q8 counts/拍） */
    if (s_prev != goal) {
        /* ★ 只有【目标更新得足够密】（< 240 拍 ≈ 100ms）才算"上位机在流式发目标"。
         *   否则会把"隔了很久才来的一个静态阶跃"也当成流式 —— 那样 s_hold 会被设成
         *   s_age×3+30（几十万拍），舵机就长时间跑在"无规划、不限速、可保持"的流式分支里，
         *   实测直接导致静态定位过冲 25 counts、随机走位超时（评分 219 → 947）。
         *   这是我这轮踩的坑，别把窗口放大。 */
        if (s_prev != 0xFFFFu && s_age > 1u && s_age < 240u) {
            int32_t d = (int32_t)goal - (int32_t)s_last;
            uint32_t ad = (uint32_t)(d < 0 ? -d : d);
            int32_t v = (int32_t)udiv32(ad << 8, s_age);      /* Q8 counts/拍 */
            if (d < 0) v = -v;
            s_vff += (v - s_vff) >> 1;                        /* 轻度平滑（一阶，K=1/2） */
            s_hold = s_age * 2u + 24u;                        /* 约 2.5 个周期没新目标就退出 */
            if (s_hold > 300u) s_hold = 300u;
        } else {
            s_vff = 0;                                        /* 静态目标：前馈清零 */
            s_hold = 0u;
        }
        s_last = goal;
        s_prev = goal;
        s_age = 0u;
    } else if (s_age < 60000u) {
        s_age++;
    }
    if (s_hold) s_hold--;
    int s_streaming = (reg[101] != 0xFFu) && (s_hold != 0u);
    /* ★ 速度改成 1/16 count 定标（VSH=4）+ 分数累加器：
     *   原来速度是整数 count/周期 ⇒ 最慢只能 1 count/周期（≈63°/s），
     *   比这更慢的"目标时间"指令就走不成（会早到/不匀）。定标之后可以做到任意慢且匀。 */
    #define VSH 8
static int32_t  vel16 = 0;        /* 定点速度（1/16 count/周期） */
    static int32_t  vfrac = 0;        /* 分数累加器 */
    static int32_t  dbg_vmax = 0;                   /* 调试：暴露到内存用（dbg_vel 没人读，删掉） */
    /* α-β 观测器状态（跨函数用，所以放文件级；定义见下面 control_update 内） */
    /* ★ 规划是否已进入【制动段】（vmax 被 sqrt(2·DEC·剩余距离) 压下来）。
     *   下面位置环要用它做"刹车联锁"（见控制段 reg[89]）。 */
    static int8_t   g_plan_dec = 0;
    if (tgt == 0xFFFFu)
        tgt = goal;
    if (s_streaming) {
        /* ★ 流式：目标点直接跟目标，前馈速度 = 目标自己的速度（见上面 SFF 的说明）。
         *   这里不做任何"制动曲线"——正因为那条曲线会让每个路点都停一下。 */
        int32_t v = s_vff;
        tgt = goal;
        if (v >  420) v =  420;              /* Q8：硬件满速 ≈ 1.64 counts/拍 */
        if (v < -420) v = -420;
        vel16 = v;
        vfrac = 0;
        g_plan_dec = 0;
        dbg_vmax = v;
        vel = vel16 >> VSH;
    } else {
    /* #12 按"目标时间(44-45, 单位 ms)"到位：用移位近似算所需速度（避免除法） */
    static uint16_t last_goal = 0xFFFFu;
    static int32_t  vmax_time = 0;
    if (last_goal != goal) {
        last_goal = goal;
        /* 飞行记录器：目标一变就重新开始（计数器清零、等 trigger） */
        rec_state = 0u; rec_i = 0u; rec_div = 0u;
        rec_flips = 0u; rec_blank = 0u; rec_ticks = 0u; rec_peak = 0u;
        rec_prev_dir = 9u;
        uint32_t tm = get_u16(R_GOAL_TIME_H, R_GOAL_TIME_L);
        if (tm != 0u) {
            uint32_t d = ((int32_t)goal > (int32_t)tgt)
                       ? (uint32_t)((int32_t)goal - (int32_t)tgt)
                       : (uint32_t)((int32_t)tgt - (int32_t)goal);
            /* ★ 原来用 d >> log2(tm/2) 近似，小距离/长时间时误差巨大，
             *   而且把"每周期步进"当成 2ms 周期算 —— 实测给 800ms 只走 20 几个 counts。
             *   现在按真实控制周期 1.3ms 精确算：
             *       每周期 counts = 距离 × 1.3ms / 目标时间
             *   即 vmax_time = d*13 / (tm*10)（用自带的 udiv32，不依赖 libgcc）。 */
            uint32_t v = udiv32(d * CTL_MS10 * (1u << VSH), tm * 10u);  /* ×16 ⇒ 1/16 定标 */
            vmax_time = (int32_t)(v == 0u ? 1u : v);
            if (vmax_time < 1) vmax_time = 1;
        } else {
            vmax_time = 0;
        }
    }
    {
        uint32_t sp = reg_spd2sensor(get_u16(R_GOAL_SPEED_H, R_GOAL_SPEED_L));
        uint32_t ac = reg[R_ACC];
        /* ★ 46-47 按飞特官方：单位"步/s"、范围 0~1000；飞特 1 步 = 0.352°
         *   （0..1023 步 ↔ 360°）。我们的 1 count = 0.0879°（0..4095 ↔ 360°），
         *   分辨率细 4 倍 ⇒ 这里按【角度等效】换算：把 sp（步/s）折成本机 counts/拍。 */
        /* ★ 速度寄存器按【步/s，0~1000】解释，1000 = 硬件满速。
         *   实测本机满速 ≈ 4000 counts/s；控制周期 0.4ms ⇒ 1.56 counts/拍。
         *   所以 1000 档要映射到 ≈1.56 counts/拍：
         *     vmax = ((sp × SPD_K) >> SPD_S) << (VSH-4)  = ((sp×104)>>12)<<(VSH-4)
         *     sp=1000 → 25 → 25<<(VSH-4) = 400（1/256 单位）= 1.5625 counts/拍 ✓
         *   （老标定是 sp×207>>13 = sp/39.6 @1.3ms/拍，换成 0.4ms 后会快 3 倍多，
         *     所以重标成 104/12 —— 见上面 SPD_K/SPD_S 的注释。） */
        int32_t vmax = (sp == 0u) ? (16 << VSH)
                                 : (int32_t)(((sp * SPD_K) >> SPD_S) << (VSH - 4));
        if (vmax < 1) vmax = 1;
        /* ★ 规划速度不得超过【硬件真实上限】：实测满速 ≈4000 counts/s
         *   ⇒ 0.4ms 控制周期 = 1.6 counts/周期 = 410（1/256 单位）。
         *   原来夹的是 60 counts/周期（≈150000 counts/s = 硬件 40 倍！）——
         *   于是规划点一直在"飞"，位置全靠误差硬拽、还带超调。 */
        if (vmax > (int32_t)(1.6 * 256)) vmax = (int32_t)(1.6 * 256);
        if (vmax_time > 0 && vmax_time < vmax)                 /* 目标时间更严就用它 */
            vmax = vmax_time;
        /* ★★★ 2026-09-26 深夜：制动曲线/方向改用【真实剩余距离 goal−pos】，
         *   不再用"规划点自己的剩余距离 goal−tgt"。
         *   实测铁证（sp=0 全速 1000 counts 阶跃的飞行记录）：
         *     规划点跑到 2469（离目标只剩 31 counts）→ 规划器立刻按 √(2·a·31) 刹车、速度归零；
         *     而实际位置还在 2252，**离目标差 248 counts**。之后只能靠位置环那点有限权限
         *     慢慢往里蹭（末段 ~1200 counts/s 爬 100ms+），惯性还把位置带过目标 35 counts。
         *   规划点比实际位置跑得快是这里结构性的毛病：规划器是开环的，它不管位置跟不跟得上。
         *   用真实剩余距离后：位置还远就继续全速、位置进了制动距离才减速，末段自然收口。
         *   旋钮：寄存器 102 = 0xFF 退回老行为（用 goal−tgt）。 */
        int32_t dir;
        uint32_t drem;
        if (reg[102] == 0xFFu) {
            dir = ((int32_t)goal > (int32_t)tgt) ? 1
                : (((int32_t)goal < (int32_t)tgt) ? -1 : 0);
            drem = (dir > 0) ? (uint32_t)((int32_t)goal - (int32_t)tgt)
                             : (uint32_t)((int32_t)tgt - (int32_t)goal);
        } else {
            int32_t dtrue = (int32_t)goal - (int32_t)pos;
            dir = (dtrue > 0) ? 1 : ((dtrue < 0) ? -1 : 0);
            drem = (uint32_t)(dtrue < 0 ? -dtrue : dtrue);
        }
        /* ★ 提前减速（制动规划）：接近目标时把"允许速度"压到 sqrt(2·DEC_K·剩余距离)，
         *   让规划点在目标处速度自然归零。没有它的时候，规划点是"瞬间跳到目标然后停"，
         *   电机带着惯性冲过去 → 靠 P/D 硬拉回来：实测 300 counts 阶跃过冲 35 counts，
         *   而且 |err|≤8 的到位时间被甩尾拖到 250~430ms（"到位慢、到位后在目标附近晃"）。
         *   单位：vmax 是 1/256 counts/周期、DEC_K 是 1/256 counts/周期²、d_rem 是 counts
         *   ⇒ v_dec = sqrt(2·DEC_K·d_rem·256)。DEC_K=8 对应"满速约 41 counts 开始减速"。 */
        /* 调试用旋钮：寄存器 71 = 制动系数（0 = 用默认 DEC_K；0xFF = 关掉制动规划），
         * 这样不用反复烧录就能 A/B 对比不同制动强度。 */
        g_plan_dec = 0;
        if (dir != 0 && reg[71] != 0xFFu) {
            uint32_t dk = reg[71] ? (uint32_t)reg[71] : (uint32_t)DEC_K;
            uint32_t v_dec = isqrt32(2u * dk * drem * (1u << VSH));
            if ((int32_t)v_dec < vmax) {
                g_plan_dec = 1;                          /* 规划正在按制动曲线减速 */
                vmax = (int32_t)v_dec;
            }
            if (vmax < 1) vmax = 1;
        }
        /* ★ acc=0（默认）时给更大的加速度上限：原来 4 太软 ——
         *   规划速度要 4 个控制周期才爬满，起步因此慢 ~50ms。 */
        /* ★ 加速度映射改了：原来 ac>>6 —— 上位机填 200 时只剩 alim=3，
         *   规划速度要 5~6 个控制周期才爬到满速（≈30ms+），这就是我们比原厂
         *   慢一倍的主因之一。改成 4 + ac>>4：ac=200 → 16（很快），
         *   仍然保留"ac 越大越柔和"的趋势。 */
        /* 加速度（1/256 counts/周期²）。★ 注意：另一版试过"按物理加速度 6 标定 + 梯形减速"，
         *   实测反而变慢（起步 24ms 不变、行程被拖长），而且改完出现 1 秒级卡顿，
         *   已回退。保持下面这套"大加速度 + 规划点直接停"的做法 —— 实测干净停在目标、无超调。 */
        int32_t alim = (((ac == 0u) ? 16 : (int32_t)(4u + (ac >> 4))) << VSH) * TICK_K;
        if (alim < 1) alim = 1;
        if (dir == 0) {
            vel16 = 0;
            vfrac = 0;
        } else {
            /* ★ 修 bug：原来是 vel += (vel < dir*vmax) ? alim : -alim，
             *   当 vel 已经等于 vmax 时会去【减】它 → 速度在 +vmax/-vmax 之间来回跳，
             *   规划点一会儿加一会儿减，位置几乎不动（慢速移动"一卡一卡"的真根因；
             *   快速移动也被腰斩一半，只是被电机上限掩盖了）。
             *   正确做法：朝目标速度 vt 靠拢、到了就保持。 */
            int32_t vt = dir * vmax;
            if (vel16 < vt) { vel16 += alim; if (vel16 > vt) vel16 = vt; }
            else if (vel16 > vt) { vel16 -= alim; if (vel16 < vt) vel16 = vt; }
            /* 分数累加：把 1/16 count 的余量攒起来，攒够 1 个整 count 才动规划点 */
            vfrac += vel16;
            int32_t step = vfrac >> VSH;
            vfrac -= step << VSH;
            tgt = (uint16_t)((int32_t)tgt + step);
            dbg_vmax = vmax;
            if ((dir > 0 && (int32_t)tgt > (int32_t)goal) ||
                (dir < 0 && (int32_t)tgt < (int32_t)goal)) {
                tgt = goal;
                vel16 = 0;
                vfrac = 0;
            }
        }
        vel = vel16 >> VSH;                    /* 前馈/上报用的整数速度 */
    }
    /* ★★★ 补前馈（2026-09-26 深夜）：规划点已经停在目标上、但实际位置还差很远时，
     *   原来的规划器会把前馈速度归零（vel16=0），此后只剩位置环那点有限权限（out≈25%），
     *   实测就是"末段 200 多 counts 慢慢往里蹭 100ms+"、还因为到得太快而冲过目标。
     *   这里按【真实剩余距离 |goal−pos| 的制动曲线 √(2·DEC·d)】继续给前馈，
     *   位置远就全速、近了才按能刹住的曲线减速 —— 前端不再丢速度，末段自然收口。
     *   旋钮：寄存器 103 = 0xFF 关掉这条补充前馈。 */
    if (!s_streaming && reg[103] != 0xFFu && (int32_t)tgt == (int32_t)goal) {
        int32_t dt2 = (int32_t)goal - (int32_t)pos;
        uint32_t ad2 = (uint32_t)(dt2 < 0 ? -dt2 : dt2);
        if (ad2 > 8u) {
            uint32_t dk2 = reg[71] ? (uint32_t)reg[71] : (uint32_t)DEC_K;
            uint32_t v2 = isqrt32(2u * dk2 * ad2 * (1u << VSH));
            int32_t vv = (dt2 > 0) ? (int32_t)v2 : -(int32_t)v2;
            if (vv >  410) vv =  410;
            if (vv < -410) vv = -410;
            vel16 = vv;
            vel = vel16 >> VSH;
        }
    }
    }   /* ← 结束"非流式（原规划器）"分支；流式分支见上面 if (s_streaming) */
    int32_t err = (int32_t)tgt - (int32_t)pos;      /* 跟踪规划点 */
    /* ★★ 只给【比例项】用的夹紧误差：规划点(tgt)会跑到实际位置前面很多（实测往下走时
     *   pos 领先 tgt 689 counts），那个大误差让比例项顶满、还和"按目标定方向"打架。
     *   ★ 注意：**不能**动 `err` 本身 —— 阻尼项/微分项靠 err 的逐拍变化估计速度，
     *     一旦把 err 夹成常数，阻尼就变成 0（这正是上一版往上 0.18°、往下却 1.76° 的原因）。 */
    int32_t err_p = err;
    {
        int32_t dgoal = (int32_t)goal - (int32_t)pos;
        if (dgoal >= 0) {
            if (err_p > dgoal) err_p = dgoal;
            if (err_p < 0)     err_p = 0;
        } else {
            if (err_p < dgoal) err_p = dgoal;
            if (err_p > 0)     err_p = 0;
        }
    }
#if SIMPLE_LOOP
    /* ★ 简化对照实验：绕开规划器/前馈/迟滞/摩擦补偿，直接"误差×增益=占空比"，
     *   用来判断那 100ms 到底是不是我加的这些机制造成的。 */
    {
        int32_t e = (int32_t)goal - (int32_t)pos;
        int32_t o = e * 2;
        if (o > 100) o = 100;
        if (o < -100) o = -100;
        if (o > 0) g_dir = (g_pos_sign > 0) ? 1u : 0u;
        else if (o < 0) g_dir = (g_pos_sign > 0) ? 0u : 1u;
        if (o < 0) o = -o;
        g_nsleep = reg[R_TORQUE_EN] ? 1u : 0u;
        g_duty = (uint32_t)o * 3u;
        reg[R_MOVING] = (o > 0) ? 1u : 0u;
        put_u16(R_PRESENT_SPD_H, R_PRESENT_SPD_L, (uint16_t)(o * 10u));
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos));   /* 别漏：位置反馈要更新 */
        return;
    }
#endif
    /* ★ 阶跃记录器：目标一变就开始记，每控制周期一条，共 60 条。
     *   事后用调试器读 g.rec_* 四次数组就能看清"起步那几毫秒发生了什么"。 */
    {
        /* ★ 记录器改用【固定绝对地址 0x20000C00】：4 个区各 16 条，读的时候不会再算错偏移。
         *   +0x00 目标 tgt / +0x40 位置 pos / +0x80 占空比 duty / +0xC0 电流采样 aux_cur */
        volatile uint32_t *rec = (volatile uint32_t *)0x20000C00u;
        static uint16_t rec_last = 0xFFFFu;
        static uint32_t rec_i = 16u;
        if (rec_last != goal) { rec_last = goal; rec_i = 0u; }
        if (0) {   /* 记录器暂时关掉 */
            (void)rec;
        }
        /* ★ 地址和高速追踪缓冲重叠（0x20000B00..0x20000D00），开追踪(reg94)时让路 */
        if (reg[94] == 0u && rec_i < 16u) {
            rec[rec_i]        = tgt;
            rec[16u + rec_i]  = pos;
            rec[32u + rec_i]  = g_duty;
            rec[48u + rec_i]  = aux_cur;
            rec[64u + rec_i]  = PORT_OUT;   /* ★ 记录 PA03/PA04/PA05 的实际输出寄存器状态：
                                             *   看 nSLEEP/PH/EN 在起步那几毫秒里有没有被打断 */
            rec[80u + rec_i]  = PORT_IN;    /* ★ 同周期记录引脚数字电平（bit15 = PA15 电位器）：
                                             *   和 ADC 原始值对照，判断"ADC 读数是否滞后于真实电平" */
            rec_i++;
        }
    }
    /* 调试：把规划中间量写进 blob，运行时用调试器读（g.last_* 这几个字段是诊断用的） */
    g.duty      = g_duty;
    g.err_sum   = err;
    g.last_instr = tgt;
    g.last_addr  = (uint32_t)(vel & 0xFFFF);
    g.last_len   = (uint32_t)dbg_vmax;

    /* ★ 堵转判定：用【窗口净位移】而不是逐拍位移。
     *   控制环提到 0.4ms 之后，快速移动时每拍只走 1~2 counts，而电位器的噪声就有
     *   ±2~3 counts —— 逐拍比会把"正在快速移动"判成堵转、反复卸力（实测快档因此慢 3 倍）。
     *   改成每 50 拍（0.4ms×50 = 20ms）比一次：净位移（噪声正负抵消）对规划位移。
     *   要它动（|err| > 40）且占空比已经不小（≥10%）却基本没跟上 → 累计 25 次（≈500ms）卸力。 */
    {
        static uint16_t win_start = 0xFFFFu;
        static int32_t  win_expect = 0;
        static uint32_t win_n = 0;
        static uint32_t stall_n = 0;
        if (win_start == 0xFFFFu)
            win_start = pos;
        win_expect += (vel16 < 0 ? -vel16 : vel16) >> VSH;   /* 这窗内规划应走的 counts */
        if (++win_n >= 50u) {
            int32_t net = (int32_t)pos - (int32_t)win_start;
            if (net < 0) net = -net;
            if ((err > 40 || err < -40) && (int32_t)g_duty >= 30 &&
                net * 2 < win_expect) {
                if (stall_n < 100u) stall_n++;
            } else {
                stall_n = 0;
            }
            win_start = pos;
            win_expect = 0;
            win_n = 0;
            if (stall_n > 25u) {                              /* 25 × 20ms = 500ms */
                g_nsleep = 0; g_duty = 0; reg[R_MOVING] = 0;
                g_err |= 0x20u;
                g.status = 0x3Au;
                stall_n = 0;
                dbg_n_stall++;
                return;
            }
        }
    }
    int32_t dead = (err > 0) ? (int32_t)reg[R_CCW_DEAD] : (int32_t)reg[R_CW_DEAD];
    if (dead < 1) dead = 1;

    /* ★ 迟滞：进入"保持"用 ±dead(3)，但退出保持要超过 ±8 ——
     *   否则误差在死区边缘来回穿越，会一直给一点点占空比（就是那个"电流声"）。 */
    static uint8_t holding = 0;
    /* 退出"保持"的门槛随死区放大（死区 2 → 8；死区 6 → 12），
     * 保证"保持"和"出力"两个状态之间有一段真正的迟滞，不会在边界上来回跳。 */
    int32_t hold_out = dead + 6;
    if (hold_out < 8) hold_out = 8;
    /* 每拍都更新"8 拍净位移"（= 实测速度的粗估），供下面判断"能不能收力"用 */
    static uint16_t hp_pos8[8] = {0};
    static uint8_t  hp_i8 = 0;
    hp_pos8[hp_i8] = pos;
    hp_i8 = (uint8_t)((hp_i8 + 1u) & 7u);
    int32_t net8 = (int32_t)pos - (int32_t)hp_pos8[hp_i8];
    if (net8 < 0) net8 = -net8;
    if (holding) {
        /* ★ 只要"规划点在动"（tgt 还没追到 goal）就立刻退出保持 ——
         *   否则低速时规划点每周期只推进 1~2 counts，位置环会因为 |err|≤3
         *   一直待在"保持"里不出力，看起来就是"不动 / 只往一边挪"。 */
        /* ★ reg127（重力前馈）非 0 时强制退出保持 —— holding 是【锁存】状态，
         *   只改"进入"条件不够（实测：写 +12% 前馈后位置纹丝不动、占空比 0）。 */
        if (err > hold_out || err < -hold_out || tgt != goal || reg[127] != 0u)
            holding = 0;
    } else if (err <= dead && err >= -dead && tgt == goal
               && !s_streaming
               /* ★ 有重力前馈（reg127 ≠ 0）时【不许进保持】：前馈是"我要一直出力"的指令，
                *   进保持就等于把力撤了（实测：写 reg127=+12% 后位置纹丝不动、占空比 0）。 */
               && reg[127] == 0u
               && goal_age > (reg[98] ? ((reg[98] == 0xFFu) ? 60000u : (uint32_t)reg[98])
                                     : 80u)) {
        /* ★★ 进"保持"前必须确认【真的慢下来了】——这是全速到位过冲的真根因：
         *   原来只要 |err| ≤ 死区(6) 就立刻 holding → 占空比归零；
         *   而全速（≈3500 counts/s = 1.4 counts/拍）冲进 6 counts 时电机还在飞，
         *   一收力就纯惯性滑行 25~30 counts（实测过冲 2.2~4.8°），然后才反向拉回。
         *   现在用 8 拍（3.2ms）的净位移当速度：|净位移| ≥ 3 counts（≈940 counts/s）就不许进保持，
         *   继续让 PID/阻尼出力刹车 → 停下来再收力。 */
        if (net8 < 3)
            holding = 1;                       /* 已经慢下来（<≈940 counts/s）才收力 */
    }

    /* ★ "顶不动就收力"：|err| 不大、但位置已经 ~200ms 一动不动 ——
     *   说明这一点点占空比根本推不动输出轴（静摩擦 + 齿轮间隙），
     *   继续给只会让电机嗡嗡响、发热、还轻微抖（用户听到的就是那个"微弱的电流声"）。
     *   实测例子：目标 1054、停在 1048，差 6 counts（≈0.5°）时一直给 5% 占空比。
     *   判据：位置连续 150 拍（≈200ms）变化 ≤1 count 且 |err| ≤ 20 ⇒ 直接进"保持"。
     *   一旦位置被外力推动超过 8 counts，上面的迟滞会立刻退出保持重新出力。 */
    if (!holding) {
        static uint16_t hp_last = 0xFFFFu;
        static uint32_t hp_n = 0;
        int32_t e2 = (err < 0) ? -err : err;
        if (hp_last != 0xFFFFu) {
            int32_t dp = (int32_t)pos - (int32_t)hp_last;
            if (dp < 0) dp = -dp;
            if (dp <= 1 && e2 <= 12)
                hp_n++;
            else
                hp_n = 0u;
        }
        hp_last = pos;
        if (hp_n > 300u * TICK_K) {            /* ≈400ms 还一动不动才认输 */
            holding = 1u;
            hp_n = 0u;
            g.pad[4] = 0x3500u;    /* 调试标记：这次是"顶不动收力"进的保持 */
        }
    }
    if (holding) {
        /* ★★★ 2026-09-27 修"带负载来回抽动"：
         *   原来 holding 直接把占空比清零 = **完全松力**。有负载时轴被推走 → 误差涨过迟滞
         *   门槛(dead+6) → 控制环重新出力 → 冲回目标 → 又进保持松力 → 负载再推走……
         *   实测（人手恒定轻压）：位置峰峰 30 counts(2.44°)、88% 时间占空比为 0、
         *   还夹着"起步踢一脚"的 70% 占空比脉冲（那就是肉眼看到的"抽动"）。
         *   ⇒ **保持不再是"松手"，而是"低增益位置环 + 最低占空比"**：
         *     小负载被主动顶住（像真舵机），代价是目标附近会有极轻微的电流声。
         *   旋钮：寄存器 118 = 保持力下限 %（0 = 退回旧行为：占空比清零；0xFF 同 0）。 */
        /* ★★ 2026-09-27 第二轮修正：**不能用"下限 + 比例"** —— 电位器噪声 ±3 counts，
         *   噪声一越过 ±1 门槛就给出 ~9% 占空比（刚好在"能推动"的边缘）⇒ 无负载时反而
         *   被噪声推着左右微动（用户实测："无负载在微弱抖，有负载不抖"）。
         *   ⇒ 改成**纯软比例保持**：误差小的时候占空比小到根本推不动（<4%，低于静摩擦
         *   门槛），误差大了力才线性上来；既不会在噪声上打转，又能顶住负载。
         *   旋钮：寄存器 118 = 保持环增益（Q2：mag% = |err| × 值 / 4）。
         *         默认 5（误差 12 counts 时 15%）；0 = 退回旧的"保持即松力"行为。 */
        {
            /* ★★ 关键（第三版，实测结论）：**保持环必须用【低通后的位置】算误差**。
             *   电位器噪声 ±3 counts 会让"瞬时误差"的符号不断翻转 ⇒ 任何直接按
             *   瞬时误差符号出力的保持环都会跟着噪声左右推（无负载也在微弱抖，实测
             *   占空比中位 5~10%、位置峰峰 21~30 counts）。
             *   改成 8 拍一阶低通（≈3ms 滞后，对"保持"完全无所谓）之后：
             *     · 静止时低通位置几乎不动 ⇒ 误差稳定 ⇒ 出力稳定（力矩低于静摩擦门槛，
             *       不会真动）—— 不再抖；
             *     · 加负载时低通误差持续偏大 ⇒ 连续、平滑地把轴顶回去 —— 不来回抽。
             *   力的大小：mag% = |低通误差| × 增益 / 4，上限 25%。
             *   旋钮：寄存器 118 = 增益（Q2，默认 7 ⇒ 误差 6 counts 给 10.5%）。 */
            static int32_t hpos_q8 = 0;
            /* ★ 默认【关】（0 = 松力 = 旧的稳定行为）：纯比例保持环实测会自激
             *   （10Hz 极限环，位置峰峰能到 34 counts，SCS 回归直接 2 项失败）。
             *   要开就先给个小增益（1..10），并且必须用带阻尼的结构重做 —— 见 §7.-9。 */
            uint32_t hk = (reg[118] == 0xFFu) ? 0u : (uint32_t)reg[118];
            if (hpos_q8 == 0)
                hpos_q8 = (int32_t)pos << 8;
            hpos_q8 += (((int32_t)pos << 8) - hpos_q8) >> 3;      /* K = 1/8 低通 */
            if (hk != 0u) {
                int32_t he = (int32_t)tgt - (hpos_q8 >> 8);
                int32_t ahe = (he < 0) ? -he : he;
                /* mag% = |低通误差| × 增益 / 4；增益默认 7 ⇒ 误差 6 counts 给 10.5%。
                 * ★ 试过再加一个"+4%"的固定下限（想帮末段刹车）：实测空载立刻又开始微抖
                 *   （占空比 6~7% 一直在推，超过静摩擦门槛的 2/3），而过冲一点没改善
                 *   （1.71/1.89° vs 不加下限的 1.76/1.93°）⇒ 不加下限。
                 *   结论：**保持环不能用"下限"，只能纯比例**，否则就在静摩擦门槛附近来回蹭。 */
                int32_t mag = (ahe * (int32_t)hk) >> 2;
                if (mag > 25) mag = 25;
                if (mag > 0) {
                    int32_t ps2 = ((int32_t)reg[29] ? -g_pos_sign : g_pos_sign);
                    g_dir = (he > 0) ? ((ps2 > 0) ? 1u : 0u) : ((ps2 > 0) ? 0u : 1u);
                    g_duty = (uint32_t)mag * 3u;
                    dbg_holding = 1u;
                    put_u16(114u, 115u, (uint16_t)((uint32_t)mag * 3u));
                    reg[116] = (uint8_t)(0x11u | (s_streaming ? 2u : 0u));
                    reg[R_MOVING] = 0;
                    put_u16(R_PRESENT_SPD_H, R_PRESENT_SPD_L, 0);
                    g.status = 0x32u;
                    return;
                }
            }
        }
        g_duty = 0;
        dbg_holding = 1u;
        put_u16(114u, 115u, 0u);                       /* 调试：施加占空比 */
        reg[116] = (uint8_t)(1u | (s_streaming ? 2u : 0u));   /* 调试：状态位 */
        reg[R_MOVING] = 0;
        i_sum = 0;
        last_err = err;
        put_u16(R_PRESENT_SPD_H, R_PRESENT_SPD_L, 0);
        g.status = 0x32u;
        dbg_tgt = (uint16_t)tgt;
        dbg_n_hold++;
        return;
    }

    /* ================= 位置环 → 速度指令（级联结构）=================
     * ★★ 为什么必须这样：原来"方向按误差方向定、幅值按 P/前馈/阻尼 合成"，
     *   两边不是同一个数 → 阻尼/刹车算出的正输出（本该"往上刹"）会被当成"往下的油门"，
     *   实测把阻尼 60→200，下方向过冲从 2.0° 涨到 5.0°（刹车越猛越糟）= 铁证。
     *   现在：
     *     v_cmd = 规划速度 vel16 + 位置修正 corr − 实测速度阻尼
     *     占空比 out = FF(v_cmd)、  方向 = out 的符号
     *   ⇒ **方向与幅值同源**：阻尼一旦超过前馈，v_cmd 自然变号 → 变成真正的反向刹车。
     *   ⇒ 位置修正被夹在"规划速度 ±(50%|v| + 下限)"内 → 慢速指令不会再被位置环顶穿。
     *   单位：全部是 1/256 counts/控制周期（0.4ms）。FF_K = 占空比% / (counts/周期)。 */
    /* 位置修正：P 走 err_p（夹到"离目标多远"以内），D 走逐拍误差变化 */
    int32_t corr = ((int32_t)reg[R_P] * err_p
                    + (int32_t)reg[R_D] * (err - last_err)) >> 3;
    /* ★ 修正权限（对称，综合测试台验证过的形态）。
     *   试过"负向（刹车）放宽到 -1.5 c/周期"：单看逻辑更对，但综合测试台多次重复测出
     *   更糟的结果 —— sp=500 过冲从 8° 变成 19°，还出现稳态极限环（偏 24~-66、峰峰 63~74）。
     *   结论：这台舵机的**反向制动能力本身有限**（实测减速度只有 0.0074 c/周期² ≈ 加速的 15%），
     *   给再大的反向指令也吃不掉，反而激起振荡。所以维持对称限幅。 */
    int32_t corr_max = (vel16 < 0 ? -vel16 : vel16) >> 1;      /* 规划速度的 50% */
    if (corr_max < 96) corr_max = 96;
    if (corr >  corr_max) corr =  corr_max;
    if (corr < -corr_max) corr = -corr_max;
    /* ★★ 刹车联锁（寄存器 89：0=关 1=开）——"规划减速旋钮为什么完全没用"的答案：
     *   位置修正的权限是 max(|vel16|/2, 96) = 0.375 counts/周期，**比规划减速本身的量还大**，
     *   于是规划好不容易把速度减下来，P 项立刻又把它加回去（实测 DEC 8→1 过冲毫无变化）。
     *   触发条件：规划已进入制动段（g_plan_dec，见规划器）⇒ 位置环只准刹车不准加油。
     *   好处：规划曲线真正生效，末段速度按"这台舵机真能刹住"的曲线走；
     *   代价：进入制动段后不再"追赶规划点"（但规划点自己会走完，最终仍会被 P 项收进死区）。 */
    if (reg[89] != 0u && g_plan_dec && corr > 0)
        corr = 0;
    int32_t v_cmd = vel16 + corr;
    /* 实测速度阻尼（8 拍窗口估速度；只在"规划在动/刚停 60 拍内"生效，静止不介入） */
    {
        static int32_t  err_prev = 0;
        static uint8_t  dn = 0;
        static uint16_t damp_hold = 0;
        if (vel16 != 0)
            damp_hold = 60u;
        else if (damp_hold)
            damp_hold--;
        if (++dn >= 8u) { err_prev = err; dn = 0u; }
        if (damp_hold && reg[37] != 0xFFu) {
            int32_t dk = reg[37] ? (int32_t)reg[37] : (int32_t)DAMP_K;
            /* ★★ 刹车段阻尼增强（寄存器 90，0 = 关；v5.19）：找参数时发现"阻尼"是个取舍 ——
             *   小(150) 跟踪好但末段刹车弱（sp≈500 过冲 1.8~5.8°），
             *   大(250) 刹车好但跟踪差（50Hz 跟踪 RMS 从 4.2° 退到 6.3°），
             *   因为阻尼作用在"速度跟踪误差"上：跟踪时它放大滞后，刹车时它才是刹车。
             *   ⇒ 按【规划速度】分档：规划还在快走（|vel16| ≥ 32 = 0.125 c/周期）用低阻尼，
             *     规划已经减速/停住（|vel16| < 32）临时切到 reg[90] 的阻尼值去刹车。 */
            /* 阈值与增幅都可调：寄存器 91 = 规划速度阈值（0 = 默认 128 = 0.5 c/周期 ≈1250 counts/s），
             *   寄存器 90 = 刹车段阻尼（0 = 默认 32 = 等效老刻度 64；0xFF = 关掉这个增强）。
             *   实测（每次完整测试组、两次重复）：
             *     关   → 50Hz 跟踪 RMS 45~46 counts、到位 350~363ms
             *     32   → **跟踪 RMS 27~28**、到位 331~338ms  ← 取这个
             *     64/96→ 跟踪 32~39（增幅太大反而放大滞后）
             *   注：sp≈500 的偶发大过冲（约 17% 概率 6~6.6°）在 0/32/64/96 各档都出现，
             *   且到位时间/首动时间都正常 ⇒ 是低速段的机械粘滑，不是控制参数能压的。 */
            {
                int32_t thr = reg[91] ? (int32_t)reg[91] : 128;
                int32_t bk = (reg[90] == 0xFFu) ? 0
                           : (reg[90] ? (int32_t)reg[90] : 32);
                if (bk != 0 && vel16 > -thr && vel16 < thr)
                    dk = bk;
                /* ★★ 2026-09-27：三档调度（"分场景的动态 PID"）。
                 *   实测背景（sp=500 中速走位，巡航段"施加占空比"标准差，各 3 次）：
                 *       巡航阻尼 150 → 52.8/55.9/54.7（抖）   80 → 34.8/34.6/33.8（顺）
                 *   但直接把全局阻尼降到 80，末段刹车变弱（sp=0 过冲 1.23°→1.41°）。
                 *   所以按**场景**分三档，而不是按一个速度阈值：
                 *     ① 流式跟踪（上位机在连续发目标，s_streaming）→ reg90（默认 32）：
                 *        它是"速度跟踪"场景，阻尼大了反而放大滞后（v5.19~v5.21 的结论）。
                 *     ② 末段制动（不流式 + 规划速度低 + 剩余距离 < 80 counts）→ reg120（默认 150）：
                 *        这是"要停住"，阻尼越大刹得越干净。
                 *     ③ 其余（任何速度的匀速巡航）→ reg37（默认 80）：顺滑。
                 *   注意 ② 必须排除流式：流式跟踪时"剩余距离"只有 10~40 counts，
                 *   光看距离会把跟踪也判成"末段"（实测那样会把跟踪从 0.75° 弄到 1.06°）。 */
                {
                    int32_t drem_now = (int32_t)goal - (int32_t)pos;
                    if (drem_now < 0) drem_now = -drem_now;
                    if (!s_streaming && vel16 > -thr && vel16 < thr && drem_now < 80) {
                        int32_t eb = (reg[120] == 0xFFu) ? dk
                                   : (reg[120] ? (int32_t)reg[120] : 150);
                        dk = eb;
                    }
                }
            }
            /* v5.22：优先用观测器速度（低噪声低延迟）；没开观测器时退回老的 8 拍差分 */
            int32_t v_meas = (reg[92] != 0u) ? (g_obs_v - vel16)
                                            : ((err_prev - err) * 32);
            /* ★ 阻尼直接用实测速度（综合测试台多次重复验证过的形态）。
             *   试过改成"作用在速度误差 (v_meas−v_plan) 上"：巡航时前馈更有权限看着更对，
             *   但 8 拍估速有 ~1.6ms 相位滞后，150 的增益立刻进不稳定区 ——
             *   实测过冲从 0.35°（sp=0）恶化到 13°、sp=500 到 38°；降到 60 也仍有 10~11°。
             *   要改成那种结构必须把内环（速度环）整体重新整定 + 多次重复验证，不能只改一行。 */
            /* ★ 2026-09-26 末：改成 >> (VSH-1) 把增益刻度放大一倍 ——
             *   实测 sp=500 过冲：增益 150 → 6.9°/7.6°，200 → 3.3°/4.5°，250 → 2.9°/3.5°，
             *   寄存器只有 1 字节（255 还是"关"的约定），所以要再往上试就得放大刻度。
             *   （见 tools/mac_ab_knob.py 的扫描数据 ~/ab_damp2.txt） */
            v_cmd -= (v_meas * dk) >> (VSH - 1);
        }
    }
    /* 积分项（默认 I=0，留作低速黏滑补偿） */
    i_sum += err;
    if (i_sum > 3000) i_sum = 3000;
    if (i_sum < -3000) i_sum = -3000;
    /* ★ 临近目标"按剩余距离限速"——★ 现在限制的是【速度指令】而不是占空比：
     *   原来限的是占空比，而占空比在级联里 = FF(v_cmd)，位置环随时可以再加回来；
     *   限 v_cmd 才是真正限速（"按目标时间/按速度"的运动也能正确在末段减速）。
     *   ★ 只限"朝目标方向"的速度，反向（刹车）不限 —— 否则快到目标时刹车也被掐掉就冲过去了。 */
    {
        int32_t drem_s = (int32_t)goal - (int32_t)pos;
        int32_t ad = (drem_s < 0) ? -drem_s : drem_s;
        /* ★ 流式模式下必须关掉这条"按剩余距离限速"：它是为"逼近一个静止目标"设计的
         *   （v ≤ √(2·a·剩余距离)），而流式跟踪时"剩余距离"只是跟踪滞后，
         *   用它限速会把速度前馈整个掐掉（实测就是"永远差一个周期"）。 */
        if (ad > 0 && reg[39] != 0xFFu && !s_streaming) {
            /* bk 是 Q4：16 = 1.0。v_allow(Q8 counts/拍) = sqrt(2·(bk/16/256)·d·256²) = sqrt(32·bk·d) */
            uint32_t bk = reg[39] ? (uint32_t)reg[39] : (uint32_t)BRK_A_Q4;
            uint32_t v_allow = isqrt32(32u * bk * (uint32_t)ad);
            if (drem_s > 0) { if (v_cmd >  (int32_t)v_allow) v_cmd =  (int32_t)v_allow; }
            else            { if (v_cmd < -(int32_t)v_allow) v_cmd = -(int32_t)v_allow; }
        }
    }
    /* 前馈：速度指令 → 占空比（符号即方向） */
    /* ★ 注意括号：>> 的优先级低于 +，写成 "a >> VSH + b" 会变成 "a >> (VSH+b)"（I 项一开就炸） */
    int32_t out = ((v_cmd * (int32_t)FF_K) >> VSH)
                + ((((int32_t)reg[R_I] >> 3) * i_sum) >> 3);
    /* ★ 重力补偿前馈（2026-09-27）：寄存器 127 = 带符号占空比 %（-100..100），
     *   直接加在【带符号输出】上（方向逻辑在下面，所以前馈会把方向一起带过去）。
     *   上位机/策略可以按 cos 模型算出每条腿该给多少，写进来即可；
     *   效果：静止时不用靠位置误差去"顶重力"，下垂更小、位置更稳。 */
    out += (int32_t)(int8_t)reg[127];
    /* （"临近目标限速"已挪到上面的速度指令处，这里不再重复限制占空比） */
    last_err = err;
    g.err_sum = i_sum;

    g_dir_inv = (int32_t)reg[29];                 /* 方向开关（0/1） */
    int32_t ps = (g_dir_inv ? -g_pos_sign : g_pos_sign);
    /* ★★★ 方向 = 速度指令/输出的符号（与幅值同源）—— 这是级联结构的核心：
     *   阻尼/刹车把 v_cmd 推成反向时，方向自然翻转 → 真的在刹车，而不是"拿刹车当油门"。
     *   （之前两种写法各对一半：按 out 符号定方向，在没有级联、比例项能顶满时会出现
     *     "往下发却冲到上端点"的失控；按误差定方向则刹车方向被固定死，下方向过冲翻倍。） */
    g_dir = (out > 0) ? ((ps > 0) ? 1u : 0u) : ((ps > 0) ? 0u : 1u);
    /* ★ 调试用：把【带符号的 PID 输出】和【最终方向位】写进 blob，运动途中用调试器读，
     *   用来定位"往下发却往上走"这类方向问题（pad[0]=out, pad[1]=g_dir）。 */
    g.pad[0] = (uint32_t)out;      /* pad[0]：带符号 PID 输出（pad[1]/[2] 被 ISR 计数占用） */
    g.pad[3] = g_dir;              /* pad[3]：最终方向位 */
    /* 记录本拍真正施加的带符号占空比（折算到"位置正方向"），下一拍喂给观测器 */
    g_obs_duty = (g_dir ? (int32_t)g_duty : -(int32_t)g_duty)
               * ((g_pos_sign > 0) ? 1 : -1);

    /* ---------------- 飞行记录器：到达段逐拍采样（rec_* 的声明见文件上方） ----------------
     * 触发点用【规划点首次到达目标】的那一刻 —— 那正是"开始刹车"的瞬间，
     * 之后 16 条 × 每 4 拍（1.6ms）= 25.6ms，正好盖住"刹停 + 过冲 + 回抽"。
     * rec_flips / rec_blank / rec_ticks 是**整段运动**的累计值（目标一变就清零）：
     *   翻转次数多、消隐拍数占比高 ⇒ 反向刹车被换向消隐掐掉了（中速档过冲的主嫌）。 */
    {
        if (rec_prev_dir != 9u && (uint32_t)rec_prev_dir != g_dir)
            rec_flips++;
        rec_prev_dir = (uint8_t)g_dir;

        /* 触发点：|goal−pos| 首次 < 250 counts（含整个末段制动），每 8 拍记一条 = 51ms 窗口。
         * 这样能看到"规划点在减速、实际位置跟不跟得上、占空比有没有跟着降"。 */
        if (rec_state == 0u) {
            int32_t d0 = (int32_t)goal - (int32_t)pos;
            if (d0 < 0) d0 = -d0;
            if (d0 < 250) {
                rec_state = 1u; rec_i = 0u; rec_div = 0u; rec_peak = 0u;
                g.ch_off[5] = (uint32_t)vel16;      /* 触发瞬间的规划速度 */
                g.ch_off[6] = (uint32_t)pos;        /* 触发瞬间的实际位置 */
                g.ch_off[7] = 0xFFFFu;              /* "规划点到目标"发生在第几条 */
            }
        }
        if (rec_state == 1u && (int32_t)tgt == (int32_t)goal && g.ch_off[7] == 0xFFFFu
            && rec_div == 0u)
            g.ch_off[7] = rec_i;                    /* 规划点走完的那一刻 */
        if (rec_state == 1u) {
            int32_t d = (int32_t)pos - (int32_t)goal;
            if (d < 0) d = -d;
            if (d > (int32_t)rec_peak) rec_peak = (uint16_t)d;
            if (rec_div == 0u) {
                if (rec_i < 16u) {
                    g.rec_pos[rec_i]  = pos;
                    g.rec_tgt[rec_i]  = tgt;
                    g.rec_vel[rec_i]  = (uint32_t)vel16;
                    g.rec_duty[rec_i] = (uint32_t)out;   /* 带符号占空比：负 = 反向刹车 */
                    g.rec_dir[rec_i]  = g_dir;
                    rec_i++;
                }
                if (rec_i >= 16u) rec_state = 2u;
            }
            rec_div = (uint8_t)((rec_div + 1u) & 7u);
        }
        g.ch_off[0] = rec_flips;
        g.ch_off[1] = rec_blank;
        g.ch_off[2] = rec_ticks;
        g.ch_off[3] = rec_peak;
        g.ch_off[4] = rec_i;
    }
    if (out < 0) out = -out;

    /* ★ 低速顺滑化（库仑摩擦补偿）：只要判定"该动"（已出死区），就给一个能克服
     *   静摩擦的最小占空比。否则小误差时占空比只有 1~3%，电机不转、误差继续涨、
     *   涨到能动时又"窜"一下 —— 这就是低速一顿一顿、不流畅的根源。 */
    /* ★ 库仑摩擦补偿：只要出了死区就给最低 10% 占空比。
     *   实测：误差 6 counts 时纯比例只给 ~6% 占空比，电机根本推不动 ——
     *   结果是"停在目标前 6~20 counts 一直嗡嗡响、就是不到位"。
     *   原来这条只在 |err|>30 时生效，所以小误差区一直顶不动（那是错的）。
     *   现在有下面"顶不动就收力"的兜底，小误差也敢给这个下限。 */
    /* ★ 只在【规划点已经追到目标】(tgt == goal，即末段微调/保持阶段) 才给这个下限：
     *   运动过程中不能给 —— 10% 占空比≈430 counts/s，比"按目标时间慢走"的指令还快，
     *   会把慢速运动变成"一下一下窜"（实测目标时间 800ms 变成 1066ms 且瞬时速度 4 倍于指令）。 */
    if (out > 0 && out < 10 && tgt == goal)
        out = 10;

    /* ★★★ 破静摩擦"起步踢一脚"（v5.26）
     *   实测（开环 53% 直驱的逐拍记录）：这颗齿轮箱从静止起步要 ~8ms 才破开静摩擦，
     *   而 50Hz 跟踪一个指令周期只有 20ms ⇒ 起步那 8ms 直接变成跟踪滞后，
     *   拟合出来就是"纯延迟 40ms、增益 1.00"那个现象。
     *   判据：位置连续 K 拍几乎没动，而 |err_p| 已经明显大于死区
     *   ⇒ 给 N 拍高占空比把它踢起来，之后交回正常 PID。
     *   旋钮：96 = 踢力%（0 默认 70，0xFF 关）；97 = 踢几拍（0 默认 12 ≈ 5ms）；
     *        98 = "位置不动"判定拍数（0 默认 6 ≈ 2.5ms）；99 = 触发门槛 counts（0 默认 12） */
    {
        static uint16_t kp_prev = 0xFFFFu;
        static uint32_t k_still = 0u, k_left = 0u;
        int32_t kdp = (int32_t)pos - (int32_t)kp_prev;
        int32_t kthr = (int32_t)(reg[99] ? reg[99] : 12u);
        if (kdp < 0) kdp = -kdp;
        if (kp_prev == 0xFFFFu) kdp = 0;
        kp_prev = pos;
        if (kdp <= 1) { if (k_still < 100000u) k_still++; } else k_still = 0u;

        if (k_left)
            k_left--;
        else if (reg[96] != 0xFFu && k_still >= (reg[98] ? (uint32_t)reg[98] : 6u)
                 && (err_p > kthr || err_p < -kthr)
                 /* ★ 2026-09-27：只在【目标刚变过】的窗口里踢（流式跟踪 / 起步）。
                  *   目标是静态时（goal_age 大）不踢 —— 否则带着恒定负载时，
                  *   位置被压住不动就反复触发 70% 占空比的踢力脉冲，看起来就是"来回抽动"。 */
                 && goal_age < 150u
                 /* ★★ 2026-09-27 第二条：**只在"主机没限速"时踢**。
                  *   实测（慢速走位 sp=100 的逐拍记录）：主机限速慢走时，位置被摩擦卡一下
                  *   误差就超阈值 ⇒ 触发 70% 占空比脉冲 ⇒ 一顿一顿（巡航段占空比
                  *   从 1~10% 突跳到 70%，std 70；关掉踢力后 std 降到 22）。
                  *   但踢力对 **50Hz 流式跟踪** 是必需的（实测 0.82° vs 关掉 1.23°）。
                  *   ⇒ 用"目标速度寄存器 == 0 且目标时间 == 0"当判据：
                  *     这是"你给我尽快过去" / 流式目标（RL、tune 的跟踪项），允许踢；
                  *     主机一旦设了速度或时间（受控走位），就不许踢。 */
                 && get_u16(R_GOAL_SPEED_H, R_GOAL_SPEED_L) == 0u
                 && get_u16(R_GOAL_TIME_H, R_GOAL_TIME_L) == 0u)
            k_left = (reg[97] ? (uint32_t)reg[97] : 12u);

        if (k_left) {
            uint32_t lvl = reg[96] ? (uint32_t)reg[96] : 70u;
            if (lvl > 100u) lvl = 100u;
            /* 只在"朝着目标方向在出力"时补力；正在反向刹车时绝不补 */
            if (err_p != 0 && ((v_cmd > 0) == (err_p > 0)) && out < (int32_t)lvl)
                out = (int32_t)lvl;
        }
        dbg_kick_on = (k_left != 0u) ? 1u : 0u;
    }

    /* 力矩上限：寄存器 17-18（0..1000）换算成占空比 */
    uint32_t maxt = get_u16(R_MAX_TORQUE_H, R_MAX_TORQUE_L);
    if (maxt > 1000u) maxt = 1000u;
    /* 力矩上限 0..1000 → 占空比 0..100（用移位近似，避免除法） */
    uint32_t lim = (maxt * 26u) >> 8;      /* ≈ maxt/9.85，满力矩时正好 100 */
    if (lim > PWM_STEPS) lim = PWM_STEPS;
    if (lim < 5u) lim = 5u;
    if ((uint32_t)out > lim) out = (int32_t)lim;
    /* ★ 删掉"误差>24 就给满力"这条：它会让误差在 24 附近来回穿越时
     *   输出在 PID 值与 100% 之间跳变 = 明显的抖。那条本来是为了"更快起步"，
     *   后来证实 107ms 是我测量脚本的偏差，根本不需要它。 */
    if (out < 0) out = 0;
    g_duty = (uint32_t)out * 3u;

    /* #10 最小启动力（寄存器 24）：误差已出死区但计算占空比很小时，
     * 给一个下限去克服齿轮/电机的静摩擦，避免"想动却抖不动"。 */
    if (reg[R_START_FORCE]) {
        uint32_t mind = ((uint32_t)reg[R_START_FORCE] * 26u) >> 8;
        if (mind > PWM_STEPS) mind = PWM_STEPS;
        if (g_duty < mind) g_duty = mind;
    }

    reg[R_MOVING] = 1;
    dbg_tgt = (uint16_t)tgt;
    dbg_n_norm++;
    dbg_holding = 0u;
    /* ★ 调试（2026-09-27）：把"本拍真正施加的占空比(0..300)"和一组状态位放到寄存器空间，
     *   上位机 1kHz 就能看到控制环在干什么，用来定位"带负载来回抽动"：
     *     114-115 = 施加占空比（0..300，= 100% ×3）
     *     116     = bit0 保持在收力 / bit1 流式 / bit2 规划制动段 / bit3 起步踢力在用
     *   （blob 里也留了 pad[7] 之外的空位，调试器读也行。） */
    put_u16(114u, 115u, dbg_applied_duty);
    reg[116] = (uint8_t)((dbg_holding ? 1u : 0u) | (s_streaming ? 2u : 0u)
                       | (g_plan_dec ? 4u : 0u) | (dbg_kick_on ? 8u : 0u));
    /* 当前速度(58-59)：用【和 46 同一个尺度 0~1000】报规划速度，
     * 这样上位机可以直接对照"命令多少 / 实际跑到多少"。
     * 46 的换算现在是 counts/拍 = sp × SPD_K >>> SPD_S = sp×104/4096
     *   ⇒ 反算 sp ≈ vel × 4096/104 ≈ vel × 39.4（定点乘 158 实现，见下一行代码）。 */
    {
        int32_t v = (vel16 * 158) >> (2 + VSH - 4);  /* ≈ vel × 39.5（定点换算） */
        if (v < 0) v = -v;
        v = (int32_t)sensor_spd2reg((uint32_t)v);      /* 上报也折算回寄存器 counts/s */
        if (v > 1000) v = 1000;
        put_u16(R_PRESENT_SPD_H, R_PRESENT_SPD_L, (uint16_t)v);
    }
    g.status = 0x33u;
}

/* ---------------- 启动 ---------------- */
/* ---- 参数掉电保存：用 Flash 最后一页（0x3F00，64 字节）当配置区 ----
 * 存：magic + 一串"要保存的寄存器" + 校验和。写页之前必须先擦页。
 *
 * ★★ 这里原来有一处【严重错位】，是"参数存不住"的真根因（照着 ASF 的
 *    samd11 头文件逐条核对出来的）：
 *
 *     寄存器            正确偏移 | 旧代码写成 | 后果
 *     CTRLA  CMD+CMDEX    0x00   |   ——       | 命令从来没被写进 CTRLA
 *     CTRLB  RWS/MANW     0x04   |   0x04     | 命令被塞进这里 → 不执行
 *     INTFLAG.READY       0x14   |   ——       | 等不到 READY 就往下跑
 *     STATUS bit1=LOAD    0x18   |   0x12     | 读的是保留地址，永远"不忙"
 *     ADDR（字地址）       0x1C   |   0x14     | 目标地址写进了 INTFLAG
 *
 *   结果：从来没有真正擦过页，只在"页缓冲自动写"那条歪路上靠 AND 落盘
 *   —— 第一次能存（那页本来就是 FF），之后越存越烂，最后校验不过，
 *   表现就是"参数改了、断电又变回去"。
 *
 *   另外 CMDEX 必须带钥匙 0xA5，否则命令只是写进寄存器、并不执行。 */
#define CFG_ADDR   0x3F00u
#define NVM_CTRLA  REG16(NVMCTRL_BASE + 0x00u)   /* CMD[6:0] + CMDEX[15:8]=0xA5 */
#define NVM_CTRLB  REG32(NVMCTRL_BASE + 0x04u)   /* RWS[4:1] MANW[7] */
#define NVM_INTFLAG REG8(NVMCTRL_BASE + 0x14u)   /* bit0 = READY */
#define NVM_STATUS REG16(NVMCTRL_BASE + 0x18u)   /* bit1 = LOAD */
#define NVM_ADDR   REG32(NVMCTRL_BASE + 0x1Cu)   /* 字地址 = 字节地址 >> 1 */

#define NVM_CMD_ER   0x02u     /* Erase Row：擦掉 ADDR 所在那一行 */
#define NVM_CMD_WP   0x04u     /* Write Page：把页缓冲写进 ADDR 所在那一页 */
#define NVM_CMD_PBC  0x44u     /* Page Buffer Clear */

static const uint8_t cfg_regs[] = {
    /* 注意：应答开关(8)【不在】这里 —— 它要能随时改，不能被 lock 挡住 */
    /* ★ 16/17 = 最大扭矩（对齐飞特 SCS：0x10/0x11 低字节在前的高 16 位）。
     *   2026-09-27 修：这里原来是 17,18，而控制环读的是 R_MAX_TORQUE_H/L = 16/17
     *   ⇒ 存进去的是 0x03E8、读出来的是 0x0303 = 771，力矩上限被误算成 78% 占空比。
     *   工具 cfgwrite.py / restore_cfg.py 也一起改（见工具里同样的注释）。 */
    5, 6, 9, 10, 11, 12, 13, 16, 17, 21, 22, 23, 24, 26, 27, 33, 40, 41, 48
    , 29, 73, 74    /* 方向开关、上电目标位置 也保存 */
    , 82, 83, 84, 85, 86   /* 0..4095 重映射开关 + 行程窗口（都存 Flash） */
    , 75            /* 75 = 方向自检结果（1=正 2=反 0=还没测过）：存下来就不再上电推一次 */
    , 76            /* 76 = 总线驱动模式（0=一直驱动[默认] 1=平时高阻，见 uart_init） */
    , 87            /* 87 = PWM 频率档（0=20k 1=26.7k 2=40k 3=16k），上电生效
                     *      ★ 原来是 70 —— 70 是电流低字节，会被控制环覆盖，必须搬走 */
    , 88            /* 88 = 换向消隐拍数（0=默认 15 拍；0xFF=关）—— 调中速档过冲用的 */
    , 89            /* 89 = 刹车联锁（0=关 1=开）—— 调中速档过冲用的 */
};
#define CFG_N (sizeof(cfg_regs) / sizeof(cfg_regs[0]))

/* Flash 就绪：INTFLAG.READY（不是 STATUS.BUSY —— 这颗芯片没有 BUSY 位） */
static void nvm_wait(void)
{
    uint32_t n = 400000u;
    while (!(NVM_INTFLAG & 0x01u) && n--)
        wdt_feed();
}

/* 发一条 NVM 命令：CMD + CMDEX(0xA5)，命令前后都等 READY */
static void nvm_cmd(uint8_t cmd)
{
    nvm_wait();
    NVM_CTRLA = (uint16_t)((uint16_t)cmd | (uint16_t)(0xA5u << 8));
    nvm_wait();
}

/* 初始化：RWS = 1 个等待周期（24MHz 必须）、MANW = 1（手动写页，不用"自动写"） */
static void nvm_init(void)
{
    NVM_CTRLB = (NVM_CTRLB & ~0x0000019Eu) | (1u << 1) | (1u << 7);
}

/* 擦掉配置区所在的整行（0x3F00 是 16KB flash 的最后一行，绝不会碰到固件） */
static void cfg_erase(void)
{
    NVM_ADDR = (uint32_t)(CFG_ADDR >> 1);
    nvm_cmd(NVM_CMD_ER);
}

/* ★ 参数保存防抖（cfg_save 一次要擦写一整页 Flash，阻塞几十毫秒）：
 *   写配置寄存器时只置一个"脏"标志 + 记下当时的节拍，
 *   真正的擦写交给主循环，在"最后一次改动之后约 0.5s"统一做一次。
 *   好处：① 上位机连着改好几个参数只擦一次，不再是每写一个就卡一次；
 *         ② 不再卡在"ACK 刚发完、主机马上发下一条"的窗口里（那会丢帧）。 */
static volatile uint8_t cfg_dirty = 0u;
static uint32_t cfg_dirty_at = 0u;
static uint32_t bus_last_at = 0u;     /* 最近一次收到总线字节的节拍 */
/* ★★ 已保存参数的影子副本（2026-09-27）：脏检测从"谁碰了就置脏"改成"和影子比"。
 *   起因是两个实测到的真 bug：
 *     ① 普通 WRITE(3) 写完【根本不置脏】—— cfg_touch() 只有 ACTION(5) 那条路会调，
 *        所以用 WRITE 改 ID/波特率/P 掉电就丢（上位机最容易踩这个）；
 *     ② "每次都 unlock→write→lock"的上位机（我这个标定脚本就是这么写的）会让
 *        reg48 来回 0/1，如果按"碰了就脏"记账，每写一个参数就要擦一次 Flash
 *        （几十毫秒阻塞 + 清 RX，还会把总线上的字节吃掉）。
 *   改成影子比较后：只有"最终值真的变了"才存，两个问题一起解决。 */
static uint8_t cfg_shadow[CFG_N];
static uint8_t cfg_shadow_valid = 0u;
/* cfg_last = 上一拍看到的寄存器值。用它做"变化沿"检测：
 * ★ 第一版写成"每拍都拿 shadow 比、比出不同就 cfg_touch()"—— 结果 cfg_dirty_at
 *   每拍都被刷新，since_write 永远是 0 ⇒ 防抖条件永远不满足，【一个参数都存不下去】
 *   （实测：普通 WRITE 改 P=22，SWD 复位后还是 20）。必须只在"值发生变化"的那一刻刷新计时。 */
static uint8_t cfg_last[CFG_N];
#define CFG_DELAY_TICKS 400u          /* 控制周期 ≈0.4ms ⇒ 约 0.16s */
#define CFG_IDLE_TICKS  100u          /* 总线安静这么久才敢擦写（≈40ms） */
#define CFG_FORCE_TICKS 8000u         /* 实在一直有流量也要存（≈3.2s） */

/* 记录"当前已保存的内容"（cfg_load 之后、cfg_save 之后各调一次） */
static void cfg_shadow_snap(void)
{
    for (uint32_t i = 0; i < CFG_N; i++) {
        cfg_shadow[i] = reg[cfg_regs[i]];
        cfg_last[i]   = reg[cfg_regs[i]];
    }
    cfg_shadow_valid = 1u;
}

static void cfg_touch(void)
{
    cfg_dirty = 1u;
    cfg_dirty_at = g.counter;
}

static void cfg_tick(void)
{
    /* 只有"确实写过配置寄存器"才做一次快照比较（没人写的时候零开销） */
    if (cfg_suspect) {
        cfg_suspect = 0u;
        if (cfg_shadow_valid) {
            uint8_t changed = 0u;
            for (uint32_t i = 0; i < CFG_N; i++) {
                uint8_t v = reg[cfg_regs[i]];
                if (cfg_last[i] != v)
                    changed = 1u;
                cfg_last[i] = v;
            }
            /* ★ 只比较"变化沿"：上位机 unlock→write→lock 会让 48 来回 0/1，
             *   但最终值等于已保存值 ⇒ changed 只在真正改了内容时为 1，不会每写一次就擦 Flash。 */
            if (changed)
                cfg_touch();
        } else {
            cfg_touch();
        }
    }
    if (!cfg_dirty)
        return;
    uint32_t since_write = (uint32_t)(g.counter - cfg_dirty_at);
    uint32_t since_bus   = (uint32_t)(g.counter - bus_last_at);
    /* ★ 必须等"最后一次改动 0.5s"且"总线安静 130ms"才擦写：
     *   擦写 Flash 会把 CPU 停住几十毫秒，这期间到达的字节会丢
     *   —— 表现就是"改完参数、紧接着发的那条指令没反应"（实测踩过）。
     *   机器人跑 50Hz 策略时总线几乎不安静，所以再给一个 10 秒兜底。 */
    if (since_write > CFG_DELAY_TICKS &&
        (since_bus > CFG_IDLE_TICKS || since_write > CFG_FORCE_TICKS)) {
        cfg_dirty = 0u;            /* 先清标志：万一擦写期间又有改动，能再排一次 */
        /* ★ 落盘前再确认一次：当前内容如果和"已保存的内容"【已经完全一致】，
         *   就没必要擦 Flash。会被这里挡掉的情形：
         *     · 上位机 unlock(0)→write→lock(1) —— reg48 来回跳但最终值没变；
         *     · 标定脚本中途切模式 33=3 → 33=0 —— 内容和开机时一样。
         *   擦写一次要阻塞几十毫秒、还会清掉 RX 缓冲（总线正忙时会造成一次丢帧），
         *   而且 Flash 擦写次数有限 —— 能省就省。 */
        if (cfg_shadow_valid) {
            uint8_t same = 1u;
            for (uint32_t i = 0; i < CFG_N; i++) {
                if (cfg_shadow[i] != reg[cfg_regs[i]]) { same = 0u; break; }
            }
            if (same)
                return;
        }
        cfg_save();
        cfg_shadow_snap();         /* ★ 存完立刻更新影子，否则会一直判成"还有变化"永远擦写 */
    }
}

static void cfg_save(void)
{
    uint8_t buf[64];
    for (uint32_t i = 0; i < 64u; i++)
        buf[i] = 0xFFu;
    /* ★ 版本号 0x02：5.11 把"PWM 频率档"从 70 搬到 87，配置块布局变了 ——
     *   旧块（0x01）必须被拒绝，否则会把当年当频率档存下来的电流字节当配置读进来。 */
    buf[0] = 0xC0u; buf[1] = 0xDEu; buf[2] = 0x5Au; buf[3] = 0x02u;
    uint8_t sum = 0;
    for (uint32_t i = 0; i < CFG_N; i++) {
        buf[4u + i] = reg[cfg_regs[i]];
        sum = (uint8_t)(sum + reg[cfg_regs[i]]);
    }
    buf[63] = sum;

    /* 1) 擦行（不先擦就只能靠 AND 改位，越写越烂） */
    cfg_erase();
    /* 2) 清页缓冲 → 装 64 字节 → 写页 */
    nvm_cmd(NVM_CMD_PBC);
    for (uint32_t i = 0; i < 16u; i++) {
        uint32_t w = (uint32_t)buf[4u * i]
                   | ((uint32_t)buf[4u * i + 1u] << 8)
                   | ((uint32_t)buf[4u * i + 2u] << 16)
                   | ((uint32_t)buf[4u * i + 3u] << 24);
        REG32(CFG_ADDR + 4u * i) = w;                   /* 填页缓冲 */
    }
    NVM_ADDR = (uint32_t)(CFG_ADDR >> 1);
    nvm_cmd(NVM_CMD_WP);
    /* 3) 自检：写进去的东西能不能原样读回来（校验和不对就说明写失败了） */
    g.pad[7] = (uint32_t)(((const uint8_t *)CFG_ADDR)[0] << 8) | ((const uint8_t *)CFG_ADDR)[1];
    /* ★ 擦写 Flash 会阻塞十几毫秒，这期间的半帧会把解析状态机带偏 ——
     *   保存完把 SERCOM 里的残字节和我自己的环形缓冲一起清掉。 */
    for (uint32_t i = 0; i < 400u; i++) {
        if (REG8(SERCOM1_BASE + 0x18u) & 0x04u)
            (void)REG8(SERCOM1_BASE + 0x28u);
        else
            break;
    }
    rx_tail = rx_head;
}

static void cfg_load(void)
{
    const uint8_t *buf = (const uint8_t *)CFG_ADDR;
    if (buf[0] != 0xC0u || buf[1] != 0xDEu || buf[2] != 0x5Au || buf[3] != 0x02u)
        return;
    uint8_t sum = 0;
    for (uint32_t i = 0; i < CFG_N; i++)
        sum = (uint8_t)(sum + buf[4u + i]);
    if (sum != buf[63])
        return;
    for (uint32_t i = 0; i < CFG_N; i++)
        reg[cfg_regs[i]] = buf[4u + i];
}

static int reg_is_cfg(uint8_t addr)
{
    for (uint32_t i = 0; i < CFG_N; i++)
        if (cfg_regs[i] == addr)
            return 1;
    return 0;
}

static void data_bss_init(void)
{
    uint32_t *src = &_sidata;
    uint32_t *dst = &_sdata;
    while (dst < &_edata)
        *dst++ = *src++;
    for (dst = &_sbss; dst < &_ebss;)
        *dst++ = 0u;
}

/* ---------------- 状态 LED ---------------- */
static void led_init(void)
{
    PORT_PINCFG(PIN_LED0) = 0u;      /* 纯 GPIO：关 PMUXEN/INEN/PULLEN */
    PORT_PINCFG(PIN_LED1) = 0u;
    PORT_PINCFG(PIN_LED2) = 0u;
    PORT_DIRSET = LED_BITS;          /* 三个脚都配成输出 */
    PORT_OUTSET = LED_BITS;          /* 高电平点亮 ⇒ 开机先把三颗都点亮 */
}

static void led_tick(void)
{
    /* ★★ 调试器钩子：DHCSR.C_DEBUGEN（0xE000EDF0 的 bit0）。
     *   reg[104] bit0 = 1（默认）启用；置 0 就忽略调试器、永远按效果走。
     *   ★ 实测局限（见文件头的长注释）：只插着 ST-Link 不驱动任何线 ⇒ C_DEBUGEN=0；
     *     被 halt 时 C_DEBUGEN 才=1，但那时固件已经不跑了、没机会灭灯。
     *     所以这个钩子只在"调试器一直置着 C_DEBUGEN 又让芯片跑"时才生效（如 pyOCD）。 */
    uint32_t dcsr = REG32(0xE000EDF0u);
    uint32_t mask3 = reg[107] ? (uint32_t)reg[107] : 7u;
    if (mask3 > 7u) mask3 = 7u;      /* 只认低 3 位 */
    uint32_t t = g.counter;
    uint8_t bits;
    if ((reg[104] & 1u) && (dcsr & 1u)) {
        bits = 0u;                                  /* 有调试器在控制 ⇒ 三颗全灭 */
    } else
    /* ★ 所有周期都用 2 的幂（2048/4096/256/512 拍）——
     *   freestanding 没有 __aeabi_idiv，除以 2263 这种常数会报未定义符号。 */
    switch (reg[119]) {
    case 0u: {                                  /* 0 = 【原厂做法，默认】3 位二进制计数器 */
        /* 反编译原厂固件（文档 §22.47.9，Timer0 中断 0xf8c~0xfb0）：
         *   counter = (counter + 1) & 7;  PORTB[5:3] = counter;
         * 也就是三颗灯跑 000→001→010→…→111 循环，当"芯片在跑"的指示。
         * 板级对应关系是 PA17/PA22/PA23 ↔ 原厂 MEGA8 的 PB3/PB4/PB5。
         * 节拍取 256 拍 ≈112ms 一步 ⇒ 约 9 步/s，看得见在数、又不刺眼。 */
        static uint8_t  cnt = 0u;
        static uint32_t cnt_at = 0u;
        if ((uint32_t)(t - cnt_at) >= 256u) {
            cnt_at = t;
            cnt = (uint8_t)((cnt + 1u) & 7u);
        }
        bits = (uint8_t)(cnt & mask3);
        break;
    }
    case 1u:                                    /* 1 = 常亮 */
        bits = (uint8_t)mask3;
        break;
    case 2u:                                    /* 2 = 常灭（关闭） */
        bits = 0u;
        break;
    case 3u:                                    /* 3 = 心跳：亮 0.11s + 灭 0.79s，周期 ≈0.9s */
        bits = (uint8_t)(((t & 2047u) < 256u) ? mask3 : 0u);
        break;
    case 4u:                                    /* 4 = 碰撞指示：顶住时亮，平时灭 */
        bits = (uint8_t)((reg[123] & 1u) ? mask3 : 0u);
        break;
    case 5u:                                    /* 5 = 总线活动：收到帧后亮 ≈50ms */
        bits = (uint8_t)(((uint32_t)(t - bus_last_at) < 110u) ? mask3 : 0u);
        break;
    case 6u: {                                  /* 6 = 点名双闪：亮/灭/亮/灭 各 0.23s，然后停 0.9s */
        uint32_t p = t & 4095u;
        bits = (uint8_t)(((p < 512u) || (p >= 1024u && p < 1536u)) ? mask3 : 0u);
        break;
    }
    case 7u:                                    /* 7 = 故障指示：正常常亮；有错误位就快闪(~4Hz) */
        bits = (uint8_t)(g_err ? (((t & 255u) < 128u) ? mask3 : 0u) : mask3);
        break;
    case 8u: {                                  /* 8 = 流水灯：三颗轮流亮（每 0.23s 换一颗） */
        static uint8_t  rot = 0u;
        static uint32_t rot_at = 0u;
        if ((uint32_t)(t - rot_at) >= 512u) {
            rot_at = t;
            rot++;
            if (rot >= 3u) rot = 0u;
        }
        uint8_t one = (uint8_t)(1u << rot);
        bits = (uint8_t)((mask3 & one) ? one : 0u);
        break;
    }
    default:                                    /* 未知值 ⇒ 当常亮 */
        bits = (uint8_t)mask3;
        break;
    }
    uint32_t m = 0u;
    if (bits & 1u) m |= (1u << PIN_LED0);
    if (bits & 2u) m |= (1u << PIN_LED1);
    if (bits & 4u) m |= (1u << PIN_LED2);
    PORT_OUTSET = m;
    PORT_OUTCLR = LED_BITS & ~m;
    /* 只读镜像（寄存器 100）：低 4 位 = DHCSR（bit0 C_DEBUGEN / bit1 C_HALT / bit2 C_STEP），
     * 高 4 位 = 现在实际点亮着哪几颗（bit4=PA17 bit5=PA22 bit6=PA23）。
     * ⇒ 上位机/脚本读一个字节就能同时知道"有没有调试器"和"灯到底亮没亮"，
     *   不用去碰 SWD（碰 SWD 本身就会把 C_DEBUGEN 置起来，污染判断）。 */
    reg[100] = (uint8_t)((dcsr & 0x0Fu) | (uint8_t)(bits << 4));
}

void Reset_Handler(void);
void Default_Handler(void);
void SERCOM1_Handler(void);       /* 总线接收中断：IRQ 10 */

__attribute__((section(".vectors"), used))
/* Cortex-M0+ 向量表：0=栈顶 1=Reset，2..15 = 系统异常/保留，
 * 外部中断 IRQ n ⇒ 表里第 16+n 项。SERCOM1 是 IRQ10 ⇒ 第 26 项。 */
const void *g_vectors[32] = {          /* ★ 补齐到 32 项：IRQ0..IRQ15 都在表内，
                                        *   任何更高编号中断（哪怕误触发）也不会读到表外 */
    [0]  = (const void *)&_estack,
    [1]  = (const void *)Reset_Handler,
    [2 ... 25] = (const void *)Default_Handler,
        [26] = (const void *)SERCOM1_Handler,
    [27 ... 31] = (const void *)Default_Handler,
};

void Reset_Handler(void)
{
    data_bss_init();

    if (g.magic != 0xC0DE1234u) {
        g.magic = 0xC0DE1234u;
        g.boots = 0u;
    }
    g.boots++;
    g.counter = 0u;
    g.status = 0x11u;
    g.rx_frames = 0u; g.rx_err = 0u; g.tx_frames = 0u;

    PM_APBAMASK |= (1u << 4);        /* WDT */
    wdt_feed();

    clock_24m();
    nvm_init();                 /* Flash：RWS=1 + 手动写页（参数保存要用） */
    /* ★★ 这两行必须放在 clock_24m()/nvm_init() 【之后】！
     *   第一版放在最前面（复位默认 1MHz、而且 24MHz 下 flash 有等待周期），
     *   delay() 每单位的实际时长跟在 24MHz 下测的完全不同 ⇒ 换算系数错 ⇒
     *   SYNC_READ 的补偿算错、跳过率飙到 33%。 */
    adc_init();
    regs_default();
    cfg_load();                 /* ★ 从 Flash 读回上次保存的参数（ID/波特率/限位/PID…） */
    cfg_shadow_snap();          /* ★ 记下"已保存的内容"，之后靠它做脏检测 */
    g_last_mode = reg[R_MODE];  /* ★ 模式切换保护的基准：开机时的模式不算"切换" */
    led_init();                 /* ★ 状态 LED：三颗都配成输出并点亮（原厂固件没换过来之前一直不亮） */
    /* ★ 上电目标位置：默认【保持当前位置】（不归中、不动），
     *   只有把寄存器 73-74 设成具体值（≠0xFFFF）时才上电就走到那个位置。
     *   这样机械安装有偏差时不会一上电就被硬拽到中位。 */
    {
        uint16_t pot0 = adc_read(7u);            /* PA15 = 电位器 */
        if (pot0 == 0u || pot0 > 4095u)
            pot0 = 2048u;
        uint16_t po = (uint16_t)(((uint16_t)reg[73] << 8) | reg[74]);
        if (po == 0xFFFFu)
            po = pot0;                            /* 默认：锁在当前位置 */
        uint16_t lo = (uint16_t)(((uint16_t)reg[R_MIN_ANGLE_H] << 8) | reg[R_MIN_ANGLE_L]);
        uint16_t hi = (uint16_t)(((uint16_t)reg[R_MAX_ANGLE_H] << 8) | reg[R_MAX_ANGLE_L]);
        if (lo > hi) { uint16_t t = lo; lo = hi; hi = t; }
        if (po < lo) po = lo;
        if (po > hi) po = hi;
        put_u16(R_GOAL_POS_H, R_GOAL_POS_L, sensor2reg(po));   /* 上电目标也写寄存器空间 */
    }
    hbridge_init();
#if USE_HW_PWM
    tcc0_init();          /* PA05（H 桥 EN）交给 TCC0 硬件 PWM：20kHz */
#endif
    uart_init();

    /* ---- 电流采样零点自标定：此刻 H 桥是关的（nSLEEP=0 / EN=0），电机里没有电流，
     *      读出来的就是"零电流"基准。这颗板子的采样是【中点偏置的双向采样】，
     *      零电流读数实测在 ~1900（不是 368 —— 写死 368 会让静置就显示 0.84A）。 */
    {
        uint32_t s = 0;
        for (uint32_t i = 0; i < 8u; i++) {
            (void)adc_read(0u);          /* 换通道后第一笔是旧值，丢掉 */
            s += adc_read(0u);
        }
        cur_zero = (uint16_t)(s >> 3);
        g.pad[5] = cur_zero;             /* 调试：标定出来的零点 */
    }

    /* ---- 方向自检：20% 占空比推 150ms，看电位器往哪边走 ----
     * ★ 这一段会【真的推动输出轴】（约 5°），所以只做一次：
     *   结果写进 Flash 配置里的 75 号寄存器（1 = 正、2 = 反、0 = 还没测过）。
     *   之后每次上电直接读回，不再动 —— 装在机器人上就不会"一上电就抽一下"。 */
    if (reg[75] == 1u || reg[75] == 2u) {
        g_pos_sign = (reg[75] == 1u) ? 1 : -1;
        g.pad[6] = 0x2200u;                     /* 调试：方向来自 Flash，没做自检 */
    } else {
        uint16_t p0 = (uint16_t)(adc_read(7u) >> 2);
        g_duty = 20u; g_dir = 1u; g_nsleep = 1u;
        for (uint32_t i = 0; i < 300u; i++) {   /* 300 个 PWM 周期 ≈ 150ms */
            pwm_period();
            wdt_feed();                         /* ★ 喂狗放在【PWM 热循环之外】：
                                                 *   写 WDT.CLEAR 会跨时钟域同步、把 CPU 停住，
                                                 *   塞进 PWM 热循环里会周期性掐掉接收中断
                                                 *   （实测就是它导致"上位机→舵机"丢 9% 字节）。
                                                 *   这里每次 pwm_period()（≈0.4ms）喂一次。 */
        }
        uint16_t p1 = (uint16_t)(adc_read(7u) >> 2);
        g_duty = 0u; g_nsleep = 0u; g_dir = 0u;
        for (uint32_t i = 0; i < 100u; i++) {
            pwm_period();
            wdt_feed();
        }
        if (p1 > p0) g_pos_sign = 1;
        else if (p1 < p0) g_pos_sign = -1;
        reg[75] = (g_pos_sign > 0) ? 1u : 2u;   /* 记下来，下一次就不用再推了 */
        cfg_touch();                            /* 延迟到主循环里擦写（防抖） */
        g.pad[6] = 0x2100u;                     /* 调试：这次做了方向自检 */
    }
    g.status = 0x21u;

    /* （原来这里有一段"开机自动普查电流采样脚"的调试代码：把 10 个候选 ADC 通道
     *   各读两次、结果放进 g.ch_*。电流脚后来已经确认是 PA2/AIN0，这段死代码删掉，
     *   结构体里的 ch_* 字段先留着，需要时还能用调试器读。） */
    uint32_t tick = 0;
    for (;;) {
        wdt_feed();
        pwm_period();
        protocol_poll();
        if (rx_seen) {               /* 总线刚有流量：记下来，擦写要避开这段 */
            rx_seen = 0u;
            bus_last_at = g.counter;
        }
        if (reg[78])                 /* 寄存器 78 置 1 → 跑一次总线自环自检 */
            bus_selftest();
        if (reg[79])                 /* 寄存器 79 置 1 → 连发 1000 字节（上位机数收多少） */
            bus_burst();
        if (reg[72])                 /* 寄存器 72 置 1 → 只听不算 2 秒（诊断用） */
            quiet_listen();
        g.pad[1] = rx_bytes;         /* 调试：ISR 收到的字节总数 */
        g.pad[2] = rx_hw_err;        /* 调试：SERCOM 帧错误/溢出次数 */
        g.ch_pin[1] = rx_starts;     /* 调试：检测到起始位的次数（配合 pad[1] 看） */
        /* ★ 调试（2026-09-27）：把电流采样链路的三个原始量暴露出来，判"电流到底是不是活的"。
         *   ch_pin[8] = aux_cur（辅助流水线采到的电流通道原始值）
         *   ch_pin[9] = cur_zero（上电标定的零点）
         *   若 aux_cur 跟着驱动变、而寄存器 69/70 的 load 不变 ⇒ 是换算/上报的问题，
         *   不是硬件没有采样 —— 那就有条件做力控/碰撞检测。 */
        g.ch_pin[8] = aux_cur;
        g.ch_pin[9] = cur_zero;
        g.ch_pin[0] = (uint32_t)(g_vel_est & 0xFFFF);   /* 调试：速度估计 counts/s */
        /* ★ 电流灵敏度测量（2026-09-27）：寄存器 111 = 1 时，把 aux_cur 累加平均，
         *   和 / 次数 放进 g.ch_on[0]/ch_on[1]，调试器读出来就是"低噪声的平均读数"。
         *   用它测【静止 vs 堵转】的原始 counts 差 ⇒ 直接算出 counts/A，
         *   一句话回答"这路到底是不是电流采样"。
         *   为什么必须累加平均：单次采样噪声 ±10 counts，几千次平均后 <0.3 count，
         *   即使信号很弱（几 counts）也能分辨。 */
        {
            static uint32_t csum = 0u, ccnt = 0u;
            if (reg[111] != 0u) { csum += aux_cur; ccnt++; }
            else                { csum = 0u; ccnt = 0u; }
            g.ch_on[0] = csum;      /* 和 */
            g.ch_on[1] = ccnt;      /* 次数；reg111=0 时两者都是 0 */
        }
        g.counter++;
        if (++tick >= 1u) {          /* ★ 每一拍（pwm_period() ≈0.4ms）都做一次位置环：
                                      *   控制周期从最早的 5.2ms → 1.3ms → 现在的 0.4ms，
                                      *   串口侧响应也跟着同步变快 */
            tick = 0;
            control_update();
            protocol_poll();         /* ★ 再取一次：控制环里花了 100µs 的话，
                                      *   这一拍进来的字节不至于憋到下一拍（1 Mbps 下很关键） */
        }
        /* ★ 高速追踪记录器：**每拍都记一条**（主循环里调用，早退分支也不会漏）。
         *   放在最后：dbg_pos/tgt/goal 是本拍控制环算出来的，dbg_applied_duty 是本拍
         *   pwm_period 真正加在 H 桥上的占空比（含换向消隐）。 */
        if (reg[94]) {
            /* 记录内容：默认 = 本拍真正施加的占空比（TCC0_CCB1>>3，等效 %）；
             * 寄存器 109 = 1 时改成记"普查通道的原始 ADC 值 >> 5"（7 位，0..127），
             * 用来在 2.4kHz 上看某个通道的波形（例如起步浪涌）。 */
            trace_push(dbg_pos, dbg_tgt, dbg_goal,
                       reg[109] ? (uint32_t)((g.pot_raw >> 5) & 0x7Fu)
                                : ((REG32(0x42001474u) >> 3) & 0x7Fu));
            g.pad[7] = (uint32_t)trace_buf;      /* 调试器按这个指针 dump */
            g.ch_pin[2] = dbg_n_oc;
            g.ch_pin[3] = dbg_n_stall;
            g.ch_pin[4] = dbg_n_hold;
            g.ch_pin[5] = dbg_n_norm;
            g.ch_pin[6] = trace_idx;
            g.ch_pin[7] = (uint32_t)trace_dir;
        }
        /* ★ 延迟合并的配置保存（见 cfg_touch / CFG_DELAY_TICKS）。
         *   放在这里而不是 handle_frame 里，是因为擦写 Flash 会阻塞几十毫秒 ——
         *   要躲开"主机连续发命令"的窗口。
         *   （原来这里还有一段"每 2 秒把 0~19 号 ADC 通道各读 3 次"的排查代码，
         *     它会把辅助 ADC 流水线的转换打断、还白占 2~3ms，已经删掉。） */
        cfg_tick();
        led_tick();                 /* 状态 LED：按寄存器 119 的模式 / 107 的掩码刷新 */
    }
}

void Default_Handler(void)
{
    for (;;)
        ;
}



