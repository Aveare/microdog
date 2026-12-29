
#include <stdint.h>
#define SIMPLE_LOOP 0

#define USE_RX_IRQ 1

extern uint32_t _estack;
extern uint32_t _sidata, _sdata, _edata, _sbss, _ebss;

#define R_VERSION_L    3
#define R_VERSION_H    4

#define FW_VER_MAJOR   1u
#define FW_VER_MINOR   11u   /* v1.11: 进死区就清微分器 —— 治"跑完策略暂停后关节自激抖动" */

#ifndef DEBUG_BUILD
#define DEBUG_BUILD 0
#endif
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

#define R_PWM_FREQ     87

#define R_BLANK        88

#define R_REMAP    82
#define R_WIN_LO_H 83
#define R_WIN_LO_L 84
#define R_WIN_HI_H 85
#define R_WIN_HI_L 86

#define REGN           162

#define INSTR_PING       1
#define INSTR_READ       2
#define INSTR_WRITE      3
#define INSTR_REG_WRITE  4
#define INSTR_ACTION     5
#define INSTR_RESET      6
#define INSTR_SYNC_READ  0x82
#define INSTR_SYNC_WRITE 0x83

#define INSTR_BOOT       0x0A

#define BCAST          0xFE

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
    uint32_t ch_pin[10];
    uint32_t ch_off[10];
    uint32_t ch_on[10];

    uint32_t rec_tgt[16];
    uint32_t rec_pos[16];
    uint32_t rec_duty[16];
    uint32_t rec_vel[16];
    uint32_t rec_dir[16];
};

__attribute__((section(".testdata"), used))
volatile struct blob g = { .magic = 0xC0DE1234u };

static volatile uint32_t rx_bytes = 0u;
static volatile uint32_t rx_hw_err = 0u;
static volatile uint32_t rx_starts = 0u;

static uint8_t reg[REGN];
static uint8_t g_err = 0;
static uint16_t g_tmp_ref = 0;

/* v1.06: LED 全总线同步用的三个量（详细说明见 led_tick 上方那段）——
   放在这里是因为 sram_write(写 reg119 时置 g_led_sync) 比 led_tick 早很多。 */
static uint32_t g_hw_ms = 0u;              /* 硬件 1ms 计数（SysTick，单调递增、永不重置） */
static uint32_t g_led_phase0 = 0u;         /* LED 相位基准：写 reg119 时 = g_hw_ms */
static volatile uint8_t g_led_sync = 0u;   /* 1 = 请求相位归零 */

static void cfg_save(void);
static int  reg_is_cfg(uint8_t addr);
static void nvm_wait(void);
static void nvm_init(void);
static void cfg_erase(void);
static void cfg_touch(void);
static void boot_flag_set(void);
static void sys_reset(void);
static void jump_to_bootloader(void);

static uint8_t cfg_suspect;

static uint8_t g_boot_flag = 0u;
static uint16_t baud_trim(uint16_t base);
static void protocol_poll(void);

static void regs_default(void)
{
    for (int i = 0; i < REGN; i++)
        reg[i] = 0;
    reg[R_VERSION_L] = FW_VER_MAJOR; reg[R_VERSION_H] = FW_VER_MINOR;

    reg[R_ID]        = 0;
    reg[R_BAUD]      = 0;
    reg[R_RETURN_DELAY] = 0;
    reg[R_RESPONSE]  = 1;

    reg[R_MIN_ANGLE_H] = 0x02; reg[R_MIN_ANGLE_L] = 0x1C;
    reg[R_MAX_ANGLE_H] = 0x0E; reg[R_MAX_ANGLE_L] = 0xD8;

    reg[R_MAX_TEMP]  = 0;
    reg[R_MAX_VOLT]  = 130;
    reg[R_MIN_VOLT]  = 60;
    reg[R_MAX_TORQUE_H] = 0x03; reg[R_MAX_TORQUE_L] = 0xE8;

    /* v9.29: 位置环 = 飞特 STS3215 那套（P/D/I + 最低启动力），默认值也用飞特的：
       P=32 D=32 I=0（飞特 I=4，但我们静摩擦 ~10% 比它大一个量级，开 I 必憋成
       极限环，实测末差 -35 counts/pp 57）最低启动力=16（EEPROM 0x18 原值）。
       另外新增三个"飞特参数"的寄存器：28=微分分频(原 0x51 的 20 拍；我们控制拍
       ≈0.45ms，取 40 拍≈18ms —— 与原注释写的"≈8ms"不符，v1.11 更正；电位器噪声大
       所以阈值 32 从原 0x50 的 2 放宽到 4)、32=微分阈值、35=I 限幅(原 0x19)。
       ★v1.11：这 18ms 的零阶保持会在 f≈28Hz 处把 D 退化成"纯 P"（负阻尼），
       所以 `control_update` 里补了"进死区就清微分器"。分频本身**不动**（已验收过）。
       v1.06 起 reg39「接近段 √限速」已整段删除
       （与梯形 dstop 重复），速度上限只剩【目标速度】46/47 一处。 */
    reg[R_P] = 32; reg[R_D] = 32; reg[R_I] = 0;
    reg[R_START_FORCE] = 16;
    reg[28] = 40u;
    reg[32] = 4u;
    reg[35] = 0u;

    reg[R_CW_DEAD] = 4; reg[R_CCW_DEAD] = 4;

    /* v9.26: 巡航阻尼 64 → 16。原来 64 把行进中的出力按掉一半 ⇒ 顶速只有
       3024 counts/s(272°/s)；16 时 4676 counts/s(421°/s)、2600 counts 行程
       695→1202ms，落地质量不变（见验收表）。 */
    /* ★v1.11 审计：37 / 80 / 90 / 91 这四格**全固件没有任何地方读**（旧版"巡航阻尼/
       前馈系数"的遗留），但它们仍在 cfg_regs[] 里 ⇒ 每颗舵机白占 4 字节 EEPROM、
       而且"阻尼改了没用"就是这么来的（改的是死旋钮）。
       这里**故意保持原值、不下线**：一是掉电保存的布局不动（一旦删就是新版本布局、
       老舵机升级要迁移），二是将来若要重建速度阻尼可以直接捡回来用。 */
    reg[37] = 16u;      /* 未使用（旧"巡航阻尼"） */
    reg[90] = 48u;      /* 未使用（旧"前馈系数"） */
    reg[91] = 128u;     /* 未使用（旧"前馈系数"） */

    reg[150] = 0xFFu;   /* v9.19: 软着陆默认关（实测拖慢流式） */

    reg[144] = 0u;

    reg[105] = 0xFFu;

    reg[134] = 100u;   /* v1.02: 库仑摩擦项(10% 占空比台阶)，配合 reg135 做速度前馈 */
    reg[143] = 0xFFu;
    reg[105] = 90u;

    reg[139] = 0u;
    reg[R_PWM_FREQ] = 0;
    reg[R_BLANK] = 0;

    reg[103] = 0xFFu;

    reg[108] = 0xFFu;
    reg[109] = 0u;
    reg[110] = 0u;
    reg[111] = 0u;

    reg[76] = 1;
    reg[89] = 0;
    reg[R_MODE] = 0;
    reg[R_TORQUE_EN] = 1;
    reg[R_ACC] = 0;
    reg[R_LOCK] = 1;

    reg[73] = 0xFF; reg[74] = 0xFF;

    reg[R_REMAP] = 0;
    reg[R_WIN_LO_H] = 0xFF; reg[R_WIN_LO_L] = 0xFF;
    reg[R_WIN_HI_H] = 0xFF; reg[R_WIN_HI_L] = 0xFF;

    reg[107] = 0u;
    reg[119] = 0u;
    reg[100] = 0u;
    reg[104] = 1u;

    reg[92] = 77u;
    reg[93] = 12u;

    reg[131] = 2u;
    reg[80] = 35u;      /* 未使用（旧前馈系数；与 37/90/91 一样只占 cfg 布局，见上） */
    reg[81] = 77u;
    reg[71] = 0xFFu;   /* v1.05: 关掉旧的 √ 减速律（改由梯形 dstop 唯一负责减速） */
    reg[135] = 112u;
}

static void put_u16(uint8_t hi, uint8_t lo, uint16_t v)
{
    reg[hi] = (uint8_t)(v >> 8);
    reg[lo] = (uint8_t)(v & 0xFFu);
}

static uint16_t get_u16(uint8_t hi, uint8_t lo)
{
    return (uint16_t)(((uint16_t)reg[hi] << 8) | reg[lo]);
}

static uint32_t udiv32(uint32_t n, uint32_t d);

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

static uint32_t reg_spd2sensor(uint32_t sp)
{
    if (!reg[R_REMAP])
        return sp;
    int32_t span = (int32_t)remap_hi() - (int32_t)remap_lo();
    if (span < 16)
        return sp;
    return udiv32(sp * (uint32_t)span, 4095u);
}

static uint32_t sensor_spd2reg(uint32_t v)
{
    if (!reg[R_REMAP])
        return v;
    int32_t span = (int32_t)remap_hi() - (int32_t)remap_lo();
    if (span < 16)
        return v;
    return udiv32(v * 4095u, (uint32_t)span);
}

#define REG8(a)  (*(volatile uint8_t  *)(a))
#define REG16(a) (*(volatile uint16_t *)(a))
#define REG32(a) (*(volatile uint32_t *)(a))

#define NVIC_ISER   0xE000E100u
#define NVIC_ICPR   0xE000E280u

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

#define PIN_POT   15u
#define PIN_CURR  10u
#define PIN_NSLEEP 3u
#define PIN_PH     4u
#define PIN_EN     5u
#define PIN_BUS    16u

#define PIN_LED0   17u
#define PIN_LED1   22u
#define PIN_LED2   23u
#define LED_BITS   ((1u << PIN_LED0) | (1u << PIN_LED1) | (1u << PIN_LED2))

static void wdt_feed(void) { REG8(WDT_BASE + 0x08) = 0xA5; }

#define RXBUF_SZ 512u
static volatile uint8_t rxbuf[RXBUF_SZ];
static volatile uint8_t rx_head = 0, rx_tail = 0;
static volatile uint8_t rx_seen = 0;

static void delay(volatile uint32_t n)
{
    while (n--) {
        if ((n & 0x3FFu) == 0u)
            wdt_feed();
        __asm__ volatile("nop");
    }
}

static const uint8_t REV4[16] = {
    0x0u, 0x8u, 0x4u, 0xCu, 0x2u, 0xAu, 0x6u, 0xEu,
    0x1u, 0x9u, 0x5u, 0xDu, 0x3u, 0xBu, 0x7u, 0xFu
};

static inline uint8_t rev8(uint8_t b)
{
    return (uint8_t)((REV4[b & 0x0Fu] << 4) | REV4[b >> 4]);
}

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

    if (REG32(SYSCTRL_BASE + 0x0Cu) & 0x01u) {
        REG16(NVMCTRL_BASE + 0x04u) =
            (uint16_t)((REG16(NVMCTRL_BASE + 0x04u) & ~0x001Eu) | (1u << 1));
        gclk_wait();
        GCLK_GENCTRL = (0x0u << 8) | (1u << 16) | (1u << 17);
        gclk_wait();
        g.status = 0x24u;
        return;
    }

    static const uint16_t mode[2] = {
        (uint16_t)((1u << 1) | (1u << 2) | (1u << 11) | (0xFu << 12) | (7u << 8)),
        (uint16_t)((1u << 1) | (0u << 2) | (7u << 8)),
    };

    for (uint32_t m = 0; m < 2u; m++) {
        for (uint32_t attempt = 0; attempt < 2u; attempt++) {
            REG16(SYSCTRL_BASE + 0x10u) = mode[m];
            uint32_t n = 600000u;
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
    g.status = 0x84u;
}

static int adc_init(void)
{
    if (!gclk_wait()) return 0;
    GCLK_CLKCTRL = (uint16_t)((0x13u << 0) | (0u << 8) | (1u << 14));
    if (!gclk_wait()) return 0;
    PM_APBCMASK |= (1u << 8);

    ADC_CTRLA = 1u;
    { uint32_t n = 50000u; while ((ADC_CTRLA & 1u) && n--) ; }

    ADC_REFCTRL = (uint8_t)((0x2u << 0) | (1u << 7));
    ADC_AVGCTRL = 0x00u;
    ADC_SAMPCTRL = 0x3Fu;
    ADC_CTRLB = (uint16_t)((0x2u << 8) | (0x0u << 4));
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

#define ADC_MUX_TEMP 0x18u

#define AUX_CURR 1u
#define AUX_VOLT 2u
#define AUX_TEMP 3u

#define AUX_EVERY 1u

static uint32_t aux_which = AUX_CURR;
static uint32_t aux_stage = 0u;
static uint32_t aux_div   = 0u;
static uint16_t aux_cur   = 0u;
static uint16_t aux_volt  = 0u;
static uint16_t aux_tmp   = 0u;

static uint16_t pot_fixed = 2048u;
static uint16_t cur_zero  = 368u;

static int aux_adc_pump(void)
{
    if (aux_stage == 1u) {

        ADC_INTFLAG = 1u;
        ADC_SWTRIG  = (1u << 1);
        aux_stage = 2u;
        return 0;
    }
    if (aux_stage == 2u) {
        if (ADC_INTFLAG & 1u) {
            uint16_t v = (uint16_t)(ADC_RESULT & 0x0FFFu);
            if (aux_which == AUX_CURR)      aux_cur  = v;
            else if (aux_which == AUX_VOLT) aux_volt = v;
            else                            aux_tmp  = v;
        }
        aux_stage = 0u;
    }
    return 1;
}

static void aux_adc_begin(void)
{
    if (aux_stage)
        return;
    if (reg[108] != 0xFFu)
        return;
    if (++aux_div < AUX_EVERY)
        return;
    aux_div = 0u;

    aux_which = (aux_which == AUX_CURR) ? AUX_VOLT
              : (aux_which == AUX_VOLT) ? AUX_TEMP
              : AUX_CURR;
    uint32_t mux = (aux_which == AUX_CURR) ? 0u
                 : (aux_which == AUX_VOLT) ? 8u
                 : ADC_MUX_TEMP;

    ADC_INPUTCTRL = mux | (0x18u << 8) | (0xFu << 24);
    { uint32_t n = 400u; while ((ADC_STATUS & 0x80u) && n--) ; }
    ADC_INTFLAG = 1u;
    ADC_SWTRIG  = (1u << 1);
    aux_stage = 1u;
}

static void uart_init(void)
{
    gclk_wait();
    GCLK_CLKCTRL = (uint16_t)((0x0Fu << 0) | (0u << 8) | (1u << 14));
    gclk_wait();
    PM_APBCMASK |= (1u << 3);

    REG8(SERCOM1_BASE + 0x00u) = 0x01u;
    { uint32_t n = 20000u; while ((REG8(SERCOM1_BASE) & 1u) && n--) ; }
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & 1u) && n--) ; }

    REG32(SERCOM1_BASE + 0x04u) = (1u << 16) | (1u << 17);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }

    REG16(SERCOM1_BASE + 0x0Cu) = baud_trim(
        (reg[R_BAUD] == 0u) ? 0x5555u :
        (reg[R_BAUD] == 4u) ? 0xEC56u :
        (reg[R_BAUD] == 2u) ? 0xD555u :
        (reg[R_BAUD] == 3u) ? 0xEA27u : 0xAAAAu);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }

    REG32(SERCOM1_BASE + 0x00u) = (1u << 1) | (1u << 2) | (1u << 16) |
                                  (0u << 13) | (2u << 20);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 1)) && n--) ; }

    uint8_t v = PORT_PMUX(PIN_BUS);
    v = (uint8_t)((v & 0xF0u) | 0x02u);
    PORT_PMUX(PIN_BUS) = v;

    PORT_PINCFG(PIN_BUS) = 0x43u;

    PORT_DIRSET = (1u << PIN_BUS);

    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_OUTSET = (1u << PIN_BUS);

        PORT_PINCFG(PIN_BUS) = 0x47u;
        PORT_DIRCLR = (1u << PIN_BUS);
    }

#if USE_RX_IRQ
    REG8(SERCOM1_BASE + 0x18u) = 0xFFu;
    (void)REG8(SERCOM1_BASE + 0x28u);
    REG32(NVIC_ICPR) = (1u << 10);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }
    REG8(SERCOM1_BASE + 0x16u) = 0x04u;
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }
    __asm__ volatile("dsb" ::: "memory");
    REG32(NVIC_ISER) = (1u << 10);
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
    if (REG8(SERCOM1_BASE + 0x18u) & 0x04u) {
        *out = rev8(REG8(SERCOM1_BASE + 0x28u));
        return 1;
    }
    return 0;
}
#endif

void SERCOM1_Handler(void)
{
    uint8_t fl = REG8(SERCOM1_BASE + 0x18u);
    if (fl & 0x80u) {
        rx_hw_err++;
        REG8(SERCOM1_BASE + 0x18u) = 0x80u;
    }
    if (fl & 0x04u) {
        uint8_t b = rev8(REG8(SERCOM1_BASE + 0x28u));
        rx_seen = 1u;
        rx_bytes++;
        uint8_t nh = (uint8_t)((rx_head + 1u) & (RXBUF_SZ - 1u));
        if (nh != rx_tail) {
            rxbuf[rx_head] = b;
            rx_head = nh;
        } else {
            g.ch_pin[0]++;
        }
    }
}

#define PWM_STEPS 300u

static uint32_t g_duty = 0;
static uint32_t g_dir = 0;
static uint32_t g_nsleep = 0;

static uint32_t dbg_applied_duty = 0u;
static uint8_t  dbg_kick_on = 0u;
static uint8_t  dbg_holding = 0u;

static uint8_t  g_mode_lock = 0u;
static uint8_t  g_last_mode = 0xFFu;
static int32_t  g_cur_est_ma = 0;
static int32_t  g_vel_est = 0;

#if DEBUG_BUILD
static uint8_t  rec_state = 0u;
static uint8_t  rec_i = 0u;
static uint8_t  rec_div = 0u;
static uint16_t rec_flips = 0u;
static uint16_t rec_blank = 0u;
static uint16_t rec_ticks = 0u;
static uint16_t rec_peak = 0u;
static uint8_t  rec_prev_dir = 9u;
#endif

#if DEBUG_BUILD
#define TRACE_N     96u
static uint32_t trace_buf[TRACE_N];
static uint8_t  trace_dir[TRACE_N / 8u];
static uint32_t trace_idx = TRACE_N;
static uint16_t trace_last_goal = 0xFFFFu;
static uint8_t  trace_last_ol = 0u;
#endif

static uint16_t dbg_pos = 0u, dbg_tgt = 0u, dbg_goal = 0u;

static uint32_t dbg_n_oc = 0u, dbg_n_stall = 0u, dbg_n_hold = 0u, dbg_n_norm = 0u;
#if DEBUG_BUILD
static void trace_push(uint16_t p, uint16_t t, uint16_t gl, uint32_t duty_now);
#endif

#if DEBUG_BUILD
static void trace_push(uint16_t p, uint16_t t, uint16_t gl, uint32_t duty_now)
{
    uint32_t pc;
    if (trace_last_goal != gl || trace_last_ol != reg[95]) {
        trace_last_goal = gl; trace_last_ol = reg[95]; trace_idx = 0u;
    }
    if (trace_idx >= TRACE_N)
        return;
    (void)duty_now;
    pc = duty_now & 0x7Fu;
    trace_buf[trace_idx] = (uint32_t)p | ((uint32_t)t << 12) | (pc << 24)
                         | ((g_nsleep ? 1u : 0u) << 31);
    if (g_dir)
        trace_dir[trace_idx >> 3] |= (uint8_t)(1u << (trace_idx & 7u));
    else
        trace_dir[trace_idx >> 3] &= (uint8_t)~(1u << (trace_idx & 7u));
    trace_idx++;
}
#endif

static void tcc0_set_freq(uint8_t code);

#define USE_HW_PWM 1

#define CTL_DIV   8u

#define CTL_MS100 48u
#define SPD_K     59u
#define SPD_S     8u
#define TICK_K    3u
#define FF_K      112u
#define FF_K_LEGACY_NOTE  68u
#define DEC_K     1u

/* v1.06: 原来是"reg49 旋钮"（默认 70 ⇒ 70×25.6 = 1792 Q8 = 7 counts/tick）。
   删旋钮时把它的默认值固化成常数 —— **改的是旋钮，不是行为**：
   它是规划器【参考速度】的物理上限（7 counts/tick = 14581 counts/s），
   而电机实测顶速只有 4394 counts/s（2.1 counts/tick），所以它本来就不限制实际速度；
   但去掉它会让参考速度上限变成 16 counts/tick，参考跑得更远、位置环跟踪误差变大
   ⇒ 会动到已经验收过的落地/末段表现。所以保留这个值，只是不再可配。 */
#define VMAX_Q8_CAP 1792

#define BRK_A_Q4  32u
#define DAMP_K    80u
#define TCC0_BASE   0x42001400u
#define TCC0_CTRLA  REG32(TCC0_BASE + 0x00u)
#define TCC0_SYNCBUSY REG32(TCC0_BASE + 0x08u)
#define TCC0_INTFLAG REG32(TCC0_BASE + 0x2Cu)
#define TCC0_WAVE   REG32(TCC0_BASE + 0x3Cu)
#define TCC0_PER    REG32(TCC0_BASE + 0x40u)
#define TCC0_CCB1   REG32(TCC0_BASE + 0x74u)
#define PWM_PERIOD_CK 1199u

static void tcc0_init(void)
{
    gclk_wait();
    GCLK_CLKCTRL = (uint16_t)((0x11u << 0) | (0u << 8) | (1u << 14));
    gclk_wait();
    PM_APBCMASK |= (1u << 5);

    TCC0_CTRLA = 1u;
    { uint32_t n = 20000u; while ((TCC0_CTRLA & 1u) && n--) ; }
    TCC0_WAVE = (2u << 0);

    uint8_t v = PORT_PMUX(PIN_EN);
    v = (uint8_t)((v & 0x0Fu) | 0x50u);
    PORT_PMUX(PIN_EN) = v;
    PORT_PINCFG(PIN_EN) = 0x01u;
    PORT_DIRSET = (1u << PIN_EN);

    TCC0_CTRLA = (1u << 1) | (0u << 8);
    { uint32_t n = 20000u; while ((TCC0_SYNCBUSY & 1u) && n--) ; }
    tcc0_set_freq(reg[R_PWM_FREQ]);
    TCC0_CCB1 = 0u;
}

static uint16_t pwm_k = 4u;

static uint32_t g_ctl_div = CTL_DIV;

static void tcc0_set_freq(uint8_t code)
{
    uint16_t per;
    uint32_t k;
    switch (code) {
    case 1:  per = 899u;  k = 3u; break;
    case 2:  per = 599u;  k = 2u; break;
    case 3:  per = 1499u; k = 5u; break;
    case 4:  per = 299u;  k = 1u; break;
    default: per = 1199u; k = 4u; break;
    }
    TCC0_CTRLA &= ~(1u << 1);
    { uint32_t n = 20000u; while ((TCC0_SYNCBUSY & 1u) && n--) ; }
    TCC0_PER = per;
    pwm_k = k;

    g_ctl_div = 9600u / ((uint32_t)per + 1u);
    if (g_ctl_div < 1u) g_ctl_div = 1u;
    TCC0_CCB1 = 0u;
    TCC0_CTRLA |= (1u << 1);
    { uint32_t n = 20000u; while ((TCC0_SYNCBUSY & 1u) && n--) ; }
}

static void pwm_apply(uint32_t duty300)
{
    if (!g_nsleep)
        duty300 = 0u;
    if (duty300 > PWM_STEPS)
        duty300 = PWM_STEPS;
    TCC0_CCB1 = duty300 * (uint32_t)pwm_k;
}

static void hbridge_init(void)
{

    for (uint32_t p = 0; p < 32u; p++)
        PORT_PINCFG((uint8_t)p) = 0x02u;
    PORT_DIRSET = (1u << PIN_NSLEEP) | (1u << PIN_PH) | (1u << PIN_EN);
    PORT_OUTCLR = (1u << PIN_NSLEEP) | (1u << PIN_PH) | (1u << PIN_EN);
}

static uint16_t baud_trim(uint16_t base)
{
    int32_t t = (int8_t)reg[77];
    if (t == 0)
        return base;
    if (t > 12) t = 12;
    if (t < -12) t = -12;
    int32_t d = (int32_t)(65536u - base);

    d = d + (int32_t)((d >> 8) * t);
    if (d < 1) d = 1;
    if (d > 65535) d = 65535;
    return (uint16_t)(65536 - d);
}

#if DEBUG_BUILD

static void bus_burst(void)
{
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) |= (1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    }
    PORT_DIRSET = (1u << PIN_BUS);
    for (uint32_t i = 0; i < 1000u; i++)
        uart_tx(0x33u);
    for (uint32_t i = 0; i < 20000u; i++)
        wdt_feed();
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRCLR = (1u << PIN_BUS);
    }
    reg[79] = 0u;
}
#endif

#if DEBUG_BUILD

static void bus_selftest(void)
{
    uint32_t got0 = rx_bytes, err0 = rx_hw_err;
    if (reg[76]) {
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
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRCLR = (1u << PIN_BUS);
    }
    reg[78] = 0u;
}
#endif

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

#if DEBUG_BUILD

static void quiet_listen(void)
{
    reg[72] = 0u;
    for (uint32_t i = 0; i < 1500000u; i++) {
        if ((i & 63u) == 0u) wdt_feed();
        protocol_poll();
    }
}
#endif

static void uart_set_baud(uint8_t code)
{
    uint16_t b;
    switch (code) {
    case 0:  b = 0x5555u; break;
    case 1:  b = 0xAAAAu; break;
    case 2:  b = 0xD555u; break;
    case 3:  b = 0xEA27u; break;
    case 4:  b = 0xEC56u; break;
    default: b = 0xAAAAu; break;
    }
    b = baud_trim(b);

    REG32(SERCOM1_BASE + 0x00u) &= ~(1u << 1);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 1)) && n--) ; }
    REG16(SERCOM1_BASE + 0x0Cu) = b;
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n--) ; }
    REG32(SERCOM1_BASE + 0x00u) |= (1u << 1);
    { uint32_t n = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 1)) && n--) ; }
}

#if !USE_RX_IRQ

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

static void pwm_period(void)
{
#if DEBUG_BUILD
    rec_ticks++;
#endif
    if (g_nsleep) {
        PORT_OUTSET = (1u << PIN_NSLEEP);
    } else {
        PORT_OUTCLR = (1u << PIN_NSLEEP);
    }
    if (g_dir)
        PORT_OUTSET = (1u << PIN_PH);
    else
        PORT_OUTCLR = (1u << PIN_PH);

    static uint32_t last_dir = 99u;
    static uint32_t dir_lock = 0;
    uint32_t duty_now = g_duty;
    static uint32_t last_duty = 0u;
    if (g_dir != last_dir) {
        last_dir = g_dir;

        dir_lock = (reg[R_BLANK] == 0xFFu) ? 0u
                 : (reg[R_BLANK] ? (uint32_t)reg[R_BLANK] : (1u * TICK_K));

        uint32_t bthr = (reg[105] == 0xFFu) ? 0u
                      : (reg[105] ? (uint32_t)reg[105] : 60u);
        if (last_duty <= bthr)
            dir_lock = 0u;
    }
    if (dir_lock) {
        dir_lock--;
#if DEBUG_BUILD
        rec_blank++;
#endif
        duty_now = 0u;
    }
    last_duty = duty_now;
    dbg_applied_duty = duty_now;
    /* v1.07 ★ 删掉这两行探针 —— 它们写的是 reg[69]/reg[70]，
       而那两个地址是【负载上报】(R_CURRENT_H/L = put_u16(69,70,load))
       ⇒ 每拍先在 pwm_period 里被写成"占空比/EN 标志"，再到 report 里被负载覆盖，
       上位机读到的 69/70 就成了随机值。这两条信息现在有正规通道：
       施加占空比 = 114/115，EN/方向 = 116(状态位) + 70? 不用了，看 g.status 即可。 */
#if USE_HW_PWM

    pwm_apply(duty_now);
    {
        uint32_t n = 0u;
        while (n < g_ctl_div) {
            if (TCC0_INTFLAG & 0x01u) {
                TCC0_INTFLAG = 0x01u;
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

        if (uart_rx_pop(&b))
            rx_push(b);
#endif

        for (volatile uint32_t k = 0; k < 4u; k++)
            __asm__ volatile("nop");
    }
    PORT_OUTCLR = (1u << PIN_EN);
#endif
}

static void send_frame(const uint8_t *body, uint8_t n)
{
    uint8_t s = 0;
    for (uint8_t i = 0; i < n; i++)
        s = (uint8_t)(s + body[i]);

    REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 17);
    { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    if (reg[76]) {

        REG32(SERCOM1_BASE + 0x04u) |= (1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRSET = (1u << PIN_BUS);
    }
    uart_tx(0xFFu); uart_tx(0xFFu);
    for (uint8_t i = 0; i < n; i++)
        uart_tx(body[i]);
    uart_tx((uint8_t)(~s));

    {
        uint32_t t = 20000u;
        while (!(REG8(SERCOM1_BASE + 0x18u) & 0x02u) && t--)
            ;
    }

    REG32(SERCOM1_BASE + 0x04u) |= (1u << 17);
    { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
    if (reg[76]) {
        REG32(SERCOM1_BASE + 0x04u) &= ~(1u << 16);
        { uint32_t n2 = 20000u; while ((REG32(SERCOM1_BASE + 0x1Cu) & (1u << 2)) && n2--) ; }
        PORT_DIRCLR = (1u << PIN_BUS);
    }
    g.tx_frames++;
}

static void reply_ack(void)
{
    uint8_t body[3];
    body[0] = reg[R_ID];
    body[1] = 2u;
    body[2] = g_err;
    send_frame(body, 3);
}

static void reply_data(uint8_t addr, uint8_t len)
{
    uint8_t body[4 + 32];
    if (len > 32u) len = 32u;
    body[0] = reg[R_ID];
    body[1] = (uint8_t)(len + 2u);
    body[2] = g_err;
    for (uint8_t i = 0; i < len; i++)
        body[3u + i] = (uint8_t)((addr + i < REGN) ? reg[addr + i] : 0u);
    send_frame(body, (uint8_t)(3u + len));
}

static void sram_write(uint8_t addr, const uint8_t *d, uint8_t n)
{
    for (uint8_t i = 0; i < n; i++) {
        uint8_t a = (uint8_t)(addr + i);

        if (reg[R_LOCK] && a != R_LOCK && reg_is_cfg(a) &&
            a != R_TORQUE_EN && a != R_MODE && a != R_ACC)
            continue;
        if (a < REGN) {

            /* ★★★ 2026-10-13 v1.10：**运行时寄存器不触发 Flash 保存**
               （照飞特原厂 + 玩家 kissqy 的 "No EEPROM writes" 口径）

               为什么：40(扭矩使能) / 41(加速度) / 48(锁) 是**运行时**量 ——
               上位机每次【连接】都要写 48=0 → 40=1 → 48=1，【断开】又要写 40=0。
               原来这三格只要值一变就标 cfg_suspect ⇒ 触发一次 **Flash 擦页+写页**
               （控制环停摆十几毫秒 + 磨损）⇒ 表现就是"一连接抖一下"，
               而且"上位机断开过一次 ⇒ 4 0 被存成 0 ⇒ 下次上电不使能"。

               这里只是**不标 dirty**：EEPROM 布局、页面里已有的值、掉电保存行为
               全都不变（真正的配置项 P/D/限位/ID/方向 照旧会存）。
               注：48(锁) 本来就是个会话级保护位，不该落盘；33(模式) 保留保存 ——
               切模式是显式动作、且要跨上电生效。 */
            if (reg_is_cfg(a) && reg[a] != d[i] &&
                a != R_TORQUE_EN && a != R_ACC && a != R_LOCK)
                cfg_suspect = 1u;
            reg[a] = d[i];

            if (a == R_MODE) {
                if (reg[R_MODE] != g_last_mode) {
                    g_last_mode = reg[R_MODE];
                    g_mode_lock = 1u;
                }
            }

            /* v1.06: 写 LED 效果寄存器(119) ⇒ 相位归零。
               ⇒ 上位机**广播写一次 reg119（ID=254）**，全总线同时从 0 起算同一个花样
               （写成同一个值也算数：这里不看值有没有变，只看"有人写了 119"）。 */
            if (a == 119u)
                g_led_sync = 1u;

            if ((a >= R_GOAL_POS_H && a <= R_GOAL_POS_L) ||
                (a >= R_GOAL_SPEED_H && a <= R_GOAL_SPEED_L))
                g_mode_lock = 0u;
        }
    }
}

static uint8_t g_pend_addr = 0;
static uint8_t g_pend_len = 0;
static uint8_t g_pend_data[8];
static uint8_t g_pend_valid = 0;

static void handle_frame(const uint8_t *buf, uint8_t n)
{
    if (n < 3u) { g.rx_err++; return; }
    uint8_t id = buf[0];
    uint8_t s = 0;
    for (uint8_t i = 0; i < (uint8_t)(n - 1u); i++)
        s = (uint8_t)(s + buf[i]);

    uint8_t chk = (uint8_t)(0xFFu ^ (uint32_t)s);
    if (chk != buf[n - 1u]) { g.rx_err++; return; }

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

        if (buf[3] == R_BAUD)
            uart_set_baud(reg[R_BAUD]);
        if (buf[3] == 77)
            uart_set_baud(reg[R_BAUD]);
        if (buf[3] == R_PWM_FREQ) {
            tcc0_set_freq(reg[R_PWM_FREQ]);
            cfg_touch();
        }

        break;

    case INSTR_REG_WRITE:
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
        if (g_pend_valid) {
            sram_write(g_pend_addr, g_pend_data, g_pend_len);
            if (g_pend_addr == R_BAUD)
                uart_set_baud(reg[R_BAUD]);
            if (reg_is_cfg(g_pend_addr))
                cfg_touch();
            g_pend_valid = 0u;
        }
        if (id != BCAST) reply_ack();
        break;

    case INSTR_BOOT:
        boot_flag_set();
        if (id != BCAST)
            reply_ack();
        delay(4000);

        g_nsleep = 0u;
        g_duty = 0u;

        sys_reset();
        break;

    case INSTR_RESET:
        regs_default();

        cfg_erase();
        if (id != BCAST) reply_ack();
        break;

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

    case INSTR_SYNC_READ: {
        uint8_t addr = buf[3];
        uint8_t len  = buf[4];
        uint8_t slot = 0;
        uint8_t me = 0xFFu;

        for (uint8_t i = 5u; i < (uint8_t)(n - 1u); i++, slot++) {
            if (buf[i] == reg[R_ID]) { me = slot; break; }
        }
        if (me != 0xFFu) {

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

static void protocol_poll(void)
{

    static uint8_t buf[128];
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

                    need = (uint8_t)(4u + buf[3]);
                    if (need > 126u) { idx = 0; need = 0; }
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

/* v9.28: 飞特控制律的状态（原来那套 i_sum/last_err 已随旧环一起删掉）
   s_div/s_e_prev/s_de: 微分分频器与误差差分；s_integ/s_out_res/s_i_res: 积分与两路反饱和残差 */
static int32_t s_div = 0, s_e_prev = 0, s_de = 0;
static int32_t s_integ = 0, s_out_res = 0, s_i_res = 0;
static int32_t g_pos_sign = 1;
static int32_t g_dir_inv = 0;

static int32_t g_obs_p = 0, g_obs_v = 0, g_obs_duty = 0;
static int32_t g_vmeas = 0;
static uint8_t g_at_rest = 1u;
static int32_t rep_filt_q8 = -1;

static void control_update(void)
{

    uint16_t pot = pot_fixed;

    static uint16_t fbuf[4] = { 2048u, 2048u, 2048u, 2048u };
    static uint8_t  fi = 0;

    static uint16_t m5[5] = {2048u, 2048u, 2048u, 2048u, 2048u};
    static uint8_t  m5i = 0u;
    m5[m5i] = pot;
    m5i = (uint8_t)((m5i + 1u) & 7u);
    if (m5i >= 5u) m5i = 0u;
    {

        uint16_t t[5];
        for (uint8_t i = 0; i < 5u; i++) t[i] = m5[i];
        for (uint8_t i = 1u; i < 5u; i++) {
            uint16_t v = t[i];
            int8_t j = (int8_t)(i - 1);
            while (j >= 0 && t[j] > v) { t[j + 1] = t[j]; j--; }
            t[j + 1] = v;
        }
        pot = t[2];
    }
    fbuf[fi] = pot;
    fi = (uint8_t)((fi + 1u) & 3u);
    uint16_t pos = (uint16_t)(((uint32_t)fbuf[0] + fbuf[1] + fbuf[2] + fbuf[3]) >> 2);

    {

        static uint16_t pos_h = 0xFFFFu;
        uint16_t hs = (uint16_t)(reg[152] ? reg[152] : 1u);
        if (pos_h == 0xFFFFu) {
            pos_h = pos;
        } else {
            uint16_t dpos = (uint16_t)((pos > pos_h) ? (pos - pos_h) : (pos_h - pos));
            if (dpos >= hs) pos_h = pos;
        }
        pos = pos_h;
    }

    uint16_t pos_raw = pos;
    if (reg[92] != 0u) {
        int32_t beta = reg[93] ? (int32_t)reg[93] : 6;

        int32_t v_ss = (g_obs_duty * 310) >> 8;
        /* v9.26: 同一类"截断死区"——(v_ss-g_obs_v)>>5 只要差值 <32 就永远是 0，
           观测器速度跟不上，低速/静止段的位置估计被拖住。改成 Q5 定点累加。 */
        {
            static int32_t g_obs_v_q = 0;
            g_obs_v_q += (((int32_t)v_ss << 5) - g_obs_v_q) >> 5;
            g_obs_v = g_obs_v_q >> 5;
        }
        g_obs_p += g_obs_v;
        int32_t r = ((int32_t)pos_raw << 8) - g_obs_p;
        g_obs_p += (r * (int32_t)reg[92]) >> 8;
        g_obs_v += (r * beta) >> 8;
    } else {
        g_obs_p = (int32_t)pos_raw << 8;
        g_obs_v = 0;
        g_obs_duty = 0;
    }

    uint16_t goal = reg2sensor(get_u16(R_GOAL_POS_H, R_GOAL_POS_L));

    if (reg[R_MODE] == 0u) {
        uint16_t lo = get_u16(R_MIN_ANGLE_H, R_MIN_ANGLE_L);
        uint16_t hi = get_u16(R_MAX_ANGLE_H, R_MAX_ANGLE_L);
        if (hi > 4095u) hi = 4095u;
        if (lo > hi) lo = 0u;
        if (goal < lo) goal = lo;
        if (goal > hi) goal = hi;
        put_u16(R_GOAL_POS_H, R_GOAL_POS_L, sensor2reg(goal));
    }
    g.pot_raw = pot;

    if (reg[108] != 0xFFu && reg[108] <= 0x1Fu) {
        g.pot_raw = adc_read(reg[108]);
        aux_stage = 0u;
    }
#if DEBUG_BUILD

    if (reg[110] != 0u) {
        static const uint8_t mw[8] = {0u, 3u, 4u, 5u, 7u, 8u, 9u, 0x18u};
        for (uint32_t k = 0; k < 8u; k++)
            g.ch_pin[k] = adc_read(mw[k]);
        aux_stage = 0u;
    }
#endif
    g.pos_now = pos;
    g.goal = goal;
    dbg_pos  = pos;
    dbg_goal = goal;

    static uint32_t goal_age = 999u;
    {
        static uint16_t g_prev = 0xFFFFu;
        if (g_prev != goal) { g_prev = goal; goal_age = 0u; }
        else if (goal_age < 60000u) goal_age++;
    }

    {
        uint16_t pos_rep = pos;
        if (reg[92] != 0u) {
            int32_t q = (g_obs_p + 128) >> 8;
            if (q < 0) q = 0;
            if (q > 4095) q = 4095;
            pos_rep = (uint16_t)q;
        }

        {
            uint32_t sh = reg[131];
            if (sh >= 8u) {
                rep_filt_q8 = (int32_t)pos_rep << 8;
            } else if (rep_filt_q8 < 0) {
                rep_filt_q8 = (int32_t)pos_rep << 8;
            } else {
                rep_filt_q8 += (((int32_t)pos_rep << 8) - rep_filt_q8) >> sh;
                pos_rep = (uint16_t)((rep_filt_q8 + 128) >> 8);
            }
        }

        {
            /* ★ v1.09（2026-10-13，用户："失能读取不到位置呢"）：
               原来只要 `g_at_rest==1` 且 reg153≠1 就把上报位置**钉死**在锁存值上。
               而 `g_at_rest` 只在 control_update 末尾（失能时早就 return 了）更新 ⇒
               失能后它永远停在"上次使能时静止"的那个 1 ⇒ 手掰关节、读数一动不动
               （现象就是"失能读不到位置"）。
               现在两道门：
                 ① 失能（40=0）不锁位 —— 手掰就是要看真实位置；
                 ② 实测位置相对上次锁存时挪了 ≥2 counts 也立刻放锁（使能但被人推着走同理）。 */
            static uint16_t pos_latch = 0xFFFFu;
            static uint16_t pos_latch_raw = 0xFFFFu;
            int32_t d_raw = (int32_t)pos - (int32_t)pos_latch_raw;
            uint8_t moved = (uint8_t)((pos_latch_raw == 0xFFFFu) ||
                                      (d_raw >= 2) || (d_raw <= -2));
            if (reg[153] != 1u && g_at_rest && reg[R_TORQUE_EN] != 0u && !moved) {
                if (pos_latch == 0xFFFFu) pos_latch = pos_rep;
                pos_rep = pos_latch;
            } else {
                pos_latch = pos_rep;
                pos_latch_raw = pos;
            }
        }
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos_rep));
    }

    {

        int32_t d = (int32_t)aux_cur - (int32_t)cur_zero;
        if (d < 0) d = 0;

        static uint16_t vel_prev = 0u;
        static uint8_t  vel_n = 0u;
        if (++vel_n >= 80u) {
            int32_t dv = (int32_t)pos - (int32_t)vel_prev;
            vel_prev = pos; vel_n = 0u;

            if (dv >  2048) dv -= 4096;
            if (dv < -2048) dv += 4096;
            if (dv >  150) dv =  150;
            if (dv < -150) dv = -150;
            g_vel_est += ((dv * 30) - g_vel_est) >> 1;
        }

        int32_t duty3 = (g_dir ? (int32_t)g_duty : -(int32_t)g_duty)
                      * ((g_pos_sign > 0) ? 1 : -1);
        int32_t vs_mV3 = (int32_t)reg[R_VOLTAGE] * duty3;

        int32_t emf_mV3 = (g_vel_est * 2206 * 3) >> 10;
        int32_t net_mV3 = vs_mV3 - emf_mV3;
        int32_t i_ma = (net_mV3 * 28) >> 10;

        {
            int32_t imax = ((int32_t)reg[R_VOLTAGE] * 17) >> 1;
            if (imax < 100) imax = 100;
            if (i_ma >  imax) i_ma =  imax;
            if (i_ma < -imax) i_ma = -imax;
        }
        g_cur_est_ma = i_ma;
        put_u16(121u, 122u, (uint16_t)i_ma);

        put_u16(64u, 65u, (uint16_t)i_ma);
        int32_t load = (i_ma < 0) ? -i_ma : i_ma;
        load = (load * 103) >> 10;
        if (load > 200) load = 200;
        put_u16(R_PRESENT_LOAD_H, R_PRESENT_LOAD_L, (uint16_t)load);
        put_u16(R_CURRENT_H, R_CURRENT_L, (uint16_t)load);

        {
            /* ★ v1.07 搬到 140/141：原来写 112/113，而 113 从 v1.05 起是
               【I 项门控掩码】(reg[113])(默认 0x27) —— 每拍上报把它冲掉，
               于是"过压/过温/堵转冻结积分"这道门就变成了随机值。 */
            static uint32_t ic_acc = 0u;
            if (ic_acc == 0u) ic_acc = (uint32_t)aux_cur << 6;
            ic_acc += (uint32_t)aux_cur - (ic_acc >> 6);
            put_u16(140u, 141u, (uint16_t)((ic_acc >> 3) & 0xFFFFu));
        }

        uint32_t v10 = ((uint32_t)aux_volt * 130u) >> 12;
        reg[R_VOLTAGE] = (uint8_t)(v10 > 255u ? 255u : v10);

    put_u16(147u, 148u, (uint16_t)(aux_volt & 0x0FFFu));

    {
        static uint16_t vminh = 0xFFFFu, vmaxh = 0u;
        uint16_t vr = (uint16_t)(aux_volt & 0x0FFFu);
        if (reg[160] == 0u) { vminh = vr; vmaxh = vr; }
        if (vr < vminh) vminh = vr;
        if (vr > vmaxh) vmaxh = vr;
        put_u16(156u, 157u, vminh);
        put_u16(158u, 159u, vmaxh);

        reg[160] = 1u;
    }
        g_err &= (uint8_t)~(0x02u | 0x08u);
        if (reg[R_MIN_VOLT] && v10 < (uint32_t)reg[R_MIN_VOLT]) g_err |= 0x02u;
        if (reg[R_MAX_VOLT] && v10 > (uint32_t)reg[R_MAX_VOLT]) g_err |= 0x08u;

        static uint32_t tdiv = 0u, tf = 0u, hot_n = 0u;
        if (++tdiv >= 256u) {
            tdiv = 0u;
            if (aux_tmp != 0u) {
                if (tf == 0u) {
                    tf = aux_tmp;
                } else {
                    int32_t dv = (int32_t)aux_tmp - (int32_t)tf;
                    tf = (uint32_t)((int32_t)tf + (dv >> 2));
                }
            }
        }
        if (g_tmp_ref == 0u && tf != 0u)
            g_tmp_ref = (uint16_t)tf;
        {

            int32_t c = 25;
            if (g_tmp_ref != 0u && tf != 0u) {
                int32_t dv = (int32_t)g_tmp_ref - (int32_t)tf;

                if (dv > 150 || dv < -150) {
                    c = 25 + (int32_t)(((dv > 0 ? dv - 150 : dv + 150) * 5) >> 2);
                }
            }
            if (c < 0) c = 0;
            if (c > 125) c = 125;
            reg[R_TEMP] = (uint8_t)c;
        }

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

        static uint32_t move_age = 99;
        if (g_duty > 0 && move_age > 8u * TICK_K)
            move_age = 0;
        else if (g_duty == 0)
            move_age = 99;
        else if (move_age < 99u)
            move_age++;

        if (load >= 120 && move_age > 6u * TICK_K) {
            g_nsleep = 0; g_duty = 0; reg[R_MOVING] = 0;
            g_err |= 0x20u;
            g.status = 0x37u;
            dbg_n_oc++;
            return;
        }
        g_err &= (uint8_t)~0x20u;
    }

    if (!reg[R_TORQUE_EN]) {
        g_nsleep = 0; g_duty = 0;
        reg[R_MOVING] = 0;
        s_div = 0; s_e_prev = 0; s_de = 0;
        s_integ = 0; s_out_res = 0; s_i_res = 0;
        g.status = 0x31u;
        /* ★ v1.09：失能也要**把读数刷成实时值**，别让上位机看到失能前的残留。
           位置（56/57）在上面已经按"不锁位"的逻辑写好；这里补速度/占空比/状态位。 */
        put_u16(R_PRESENT_SPD_H, R_PRESENT_SPD_L, 0u);
        put_u16(114u, 115u, 0u);
        reg[116] = 0u;
        return;
    }
    g_nsleep = 1;

    /* v1.08 ★ 删掉「开环占空比模式」（原来：106=0xA5 + 95 写占空比%|方向，117 是超时）。

       为什么删（2026-10-12 实测，ID14）：
         · 固件侧一切正常：临时探针测到 pwm_period 真的把占空比写进了 PWM（reg55=90 对应 30%）、
           nSLEEP=1、方向位随 bit7 正确翻转 —— 但**电机在两个方向都不转**；
         · 同一轮里轮模式（33=1，sp=500）用同样的桥状态是能转的（位置 2051→2321）；
         · 当时输出轴上装着夹具/可能被手按住，所以**没能定位**到底是固件还是外部卡住 ——
           反正没人用这个模式，按决定直接移除，不再为它花时间。
       ⇒ 寄存器 95 / 106 / 117 从此是"无实现"（写它没有任何效果；三者都不在掉电保存清单里，
         所以删掉不影响 EEPROM 布局，也不用迁移）。要"直接给占空比"的场合请用：
         · 轮模式（33=1，目标速度写 46/47）；或 · 力矩模式（33=3，见上面的开环力矩说明）。 */
    dbg_n_norm++;

    reg[51] = (uint8_t)(reg[R_MODE] * 100u + g_mode_lock);   /* v1.07 调试：mode*100+lock */
    if (g_mode_lock) {
        g_nsleep = 0u;
        g_duty = 0u;
        reg[R_MOVING] = 0u;
        g.status = 0x3Cu;
        g_err &= (uint8_t)~0x20u;
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos));
        return;
    }

    if (reg[R_MODE] == 1u) {
        int32_t sp = (int32_t)get_u16(R_GOAL_SPEED_H, R_GOAL_SPEED_L);
        sp = (int32_t)reg_spd2sensor((uint32_t)sp);
        int32_t wdir = ((int32_t)goal > (int32_t)pos) ? 1 : -1;

        static int32_t  w_trim = 0;
        static uint16_t w_last = 0xFFFFu;
        static uint16_t w_n = 0;
        static int32_t  w_dir = 0;
        /* v1.04 ★ 轮模式跨"行程空隙"的多圈处理（用户方案：一圈定检查点、跳过空隙）
           电位器一圈里有一段读不到（空隙/死区），连续旋转到那里时位置读数会跳变。
           做法：把空隙当"检查点"——
             · 空隙内：位置不可信 ⇒ 冻结速度环(PI)、只给前馈占空比(开环推过去)，
                       同时按方向推进虚拟位置；
             · 出空隙：按旋转方向给圈数 ±1，虚拟位置 = 圈数*4096 + 电位器读数，
                       于是**每圈经过空隙就又重新对齐一次**，多圈位置始终连续。
           空隙窗口复用窗口寄存器 82~85：reg82/83=空隙下限(默认 700)、reg84/85=空隙上限(默认 3760)。 */
        static int32_t w_turns = 0;
        static int32_t w_virt  = 0;
        static uint8_t w_gap   = 0;
        int32_t glo = (int32_t)get_u16(R_WIN_LO_H, R_WIN_LO_L);
        int32_t ghi = (int32_t)get_u16(R_WIN_HI_H, R_WIN_HI_L);
        if (glo >= ghi || glo < 0) { glo = 700; ghi = 3760; }
        int32_t in_gap = ((int32_t)pos <= glo || (int32_t)pos >= ghi) ? 1 : 0;
        if (in_gap) {
            w_gap = 1;
            w_virt += (wdir > 0) ? 10 : -10;      /* 空隙里按方向盲推（0.48ms*10≈每拍 10 counts） */
        } else {
            if (w_gap) { w_gap = 0; w_turns += (wdir > 0) ? 1 : -1; }
            int32_t v = w_turns * 4096 + (int32_t)pos;
            if (w_virt == 0) w_virt = v;
            w_virt = v;
        }
        put_u16(136u, 137u, (uint16_t)(w_virt & 0xFFFFu));   /* 多圈位置（低16位）上报 */
        if (sp <= 0) {
            g_duty = 0; reg[R_MOVING] = 0;
            g.status = 0x38u;
            w_trim = 0; w_last = 0xFFFFu; w_n = 0;
            return;
        }
        if (sp > 1000) sp = 1000;
        if (w_dir != wdir) {
            w_trim = 0; w_last = 0xFFFFu; w_n = 0; w_dir = wdir;
        }

        if (w_last == 0xFFFFu)
            w_last = pos;
        if (!in_gap && ++w_n >= 100u) {
            int32_t net = (int32_t)pos - (int32_t)w_last;
            if (net < 0) net = -net;
            int32_t vm = net * 25;
            int32_t vt = sp;              /* v1.06: 与位置模式同刻度 —— 目标速度 = sp counts/s */
            w_trim += (vt - vm) >> 7;
            if (w_trim >  35) w_trim =  35;
            if (w_trim < -25) w_trim = -25;
            w_last = pos; w_n = 0;
        }
        if (in_gap) { w_last = pos; w_n = 0; }   /* 空隙里不更新速度环（读数不可信） */
        /* v1.03: 轮模式占空比刻度按实测重标。旧式 (sp*103)>>10 ⇒ sp=1000 就给 100%
           占空比，而位置环实测"1000 counts/s ≈ 31% 占空比、4400 counts/s ≈ 100%"，
           于是 sp≤300(≈20% 占空比) 根本跨不过静摩擦、轴纹丝不动。
           改成"库仑 10% + 粘滞 sp*90/4400"线性前馈，残余由 w_trim(PI) 补：
             duty_pc = 10 + (sp*21)>>10   （sp=1000→31%、sp=2000→52%、sp=4000→92%） */
        int32_t duty_pc = 5 + (int32_t)(((uint32_t)sp * 10u) >> 10);   /* v1.06 轮模式空载实测标定 */
        duty_pc += w_trim;
        if (duty_pc < 0)   duty_pc = 0;
        if (duty_pc > 100) duty_pc = 100;
        g_duty = (uint32_t)duty_pc * 3u;
        put_u16(114u, 115u, g_duty);          /* v1.04: 轮模式也要上报施加占空比(原来漏了, 上位机看着是0) */
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg((uint16_t)((uint32_t)pos & 0x0FFFu)));
        /* v1.06: 轮模式方向与位置模式相反（实测 sp>0 走负方向）⇒ 取反 */
        int32_t ps2 = ((int32_t)reg[29] ? g_pos_sign : -g_pos_sign);
        if (wdir > 0) g_dir = (ps2 > 0) ? 1u : 0u;
        else          g_dir = (ps2 > 0) ? 0u : 1u;
        reg[R_MOVING] = 1;
        g.status = 0x39u;
        reg[36] = (uint8_t)(duty_pc & 0xFF);   /* v1.07 调试：轮模式 duty_pc */
        reg[50] = (uint8_t)(sp & 0xFF);        /* v1.07 调试：轮模式解析出的 sp 低字节 */
        return;
    }
    static uint16_t tgt = 0xFFFFu;
    static int32_t  vel = 0;

    if (reg[R_MODE] == 3u) {

        int32_t it_raw = (int32_t)(int16_t)get_u16(R_GOAL_POS_H, R_GOAL_POS_L);
        int32_t it = it_raw;

        int32_t v10v = reg[R_VOLTAGE] ? (int32_t)reg[R_VOLTAGE] : 90;
        /* ★ v1.08：emf 系数改成和**上报电流模型**同一个刻度。
           上报那边是 `emf_mV3 = (g_vel_est*2206*3)>>10`、`i_ma=(V_0.1V·duty−emf)·28/1024`
           （这套刻度是 2026-10-12 用万用表在 0.70A 那个点校过的，见 CHANGELOG）。
           原来这里写的是 `2384`（=2.33/单位）—— 比上报那套小 2.8 倍，
           于是前馈严重低估反电动势 ⇒ 同一目标电流会给出**大好几倍**的电压
           （实测：给 300mA，上报就顶到 926mA 的钳位）。 */
        int32_t emf_mV = (g_vel_est * 6618) >> 10;   /* = 2206*3，与上报模型一致 */

        if (reg[126] != 0xFFu) {
            int32_t vlim = reg[126] ? (int32_t)reg[126] * 25 : 3200;
            int32_t av = (g_vel_est < 0) ? -g_vel_est : g_vel_est;
            if (av > vlim) {

                int32_t over = av - vlim;
                if (over > 300) over = 300;
                it = (g_vel_est > 0) ? -over : over;
            }
        }
        /* v1.08 ★ 力矩模式改成"**开环力矩**"，删掉原来那个 PI。

           原来这里是：duty = (it*12 + emf)/V 再叠一个 PI（iacc += it − g_cur_est_ma），
           想用"估计电流"闭环。实测（2026-10-12，ID14）：
             · 目标 0 mA 时输出 82% 占空比、**轴自己加速跑**（位置 +1498/0.8s）；
             · 目标 ±500 mA 时转向不跟符号、估计电流读数在 918 ↔ −935 之间翻。
           根因：`g_cur_est_ma` 不是一个**测量**值，而是"电压×占空比 − 反电动势"算出来的
           *模型*值（而且 emf 用的是滞后滤波估计）⇒ 拿它做闭环 = **正反馈自激**。
           （板上那条"电流 ADC"通道实测没接真电流：失能/保持/走动读数只差 ±2%。）

           改成开环后行为可预期：
             duty[%] = (目标mA × R_model + emf_mV) / V(0.1V)
           R_model = 12Ω 是和**上报电流模型**（`i_ma=(V·duty−emf)·28/1024`，等价 R≈12.2Ω）
           同一套刻度 —— 实测这个上报模型与万用表读数在 0.70A 那个点吻合（±10%）。
           目标 0 mA + 静止 ⇒ duty=0（不再自己跑）；转动中目标 0 ⇒ 只给 emf 的电平 ⇒ 自由滑行。 */
        int32_t duty;
        if (it_raw == 0 && it == 0) {
            /* ★ 目标就是 0 mA 且限速没介入 ⇒ **不驱动**（duty=0）。
               物理上"0 力矩"和"加 emf 电平让它滑行"是一回事（都不出力），但 duty=0 时
               上报的电流才是真的 0（否则模型会按 (V·duty−emf) 假报出几百 mA）。 */
            duty = 0;
        } else {
            /* duty3 = (目标mA·1024/28 + emf)/V_0.1V —— 1024/28≈36.6，取 36（差 1.5%）。
               这就是把"上报模型"反解出来：它在 duty3=300、V=11.0V、静止时给 ~900mA。 */
            int32_t num = it * 36 + emf_mV;
            uint32_t an = (uint32_t)(num < 0 ? -num : num);
            duty = (int32_t)udiv32(an, (uint32_t)v10v);
            if (num < 0) duty = -duty;
        }
        if (duty > 100)  duty = 100;
        if (duty < -100) duty = -100;
        int32_t ps3 = ((int32_t)reg[29] ? -g_pos_sign : g_pos_sign);
        g_dir = (duty > 0) ? ((ps3 > 0) ? 1u : 0u) : ((ps3 > 0) ? 0u : 1u);
        g_duty = (uint32_t)((duty < 0) ? -duty : duty) * 3u;
        put_u16(114u, 115u, g_duty);

        g_obs_duty = (g_dir ? (int32_t)g_duty : -(int32_t)g_duty)
                   * ((g_pos_sign > 0) ? 1 : -1);
        g_nsleep = 1u;
        reg[R_MOVING] = 1;
        g.status = 0x3Bu;
        put_u16(R_PRESENT_POS_H, R_PRESENT_POS_L, sensor2reg(pos));
        return;
    }

    static uint16_t s_prev = 0xFFFFu;
    static uint16_t s_last = 0xFFFFu;
    static uint32_t s_age = 9999u;
    static uint32_t s_hold = 0u;
    static int32_t  s_vff = 0;

    static uint16_t gh[8];
    static int32_t  v_stream = 0;
    static uint8_t  gt = 0u, gi = 0u, gn = 0u;
    if (gn == 0u) { for (uint8_t i = 0; i < 8u; i++) gh[i] = goal; }
    if (++gt >= 16u) {
        gt = 0u;
        int32_t d = (int32_t)goal - (int32_t)gh[gi];
        if (d >  2048) d -= 4096;
        if (d < -2048) d += 4096;
        gh[gi] = goal;
        if (++gi >= 8u) gi = 0u;
        if (gn < 8u) gn++;
        else v_stream = d * 2;
    }
    if (s_prev != goal) {

        if (s_prev != 0xFFFFu && s_age > 1u && s_age < 240u) {
            int32_t d = (int32_t)goal - (int32_t)s_last;
            uint32_t ad = (uint32_t)(d < 0 ? -d : d);
            int32_t v = (int32_t)udiv32(ad << 8, s_age);
            if (d < 0) v = -v;
            (void)v;

            static int32_t v_str_lp = 0;
            v_str_lp += (v_stream - v_str_lp) >> 5;
            s_vff = v_str_lp;
            s_hold = s_age * 2u + 24u;
            if (s_hold > 300u) s_hold = 300u;
        } else {
            s_vff = 0;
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

    #define VSH 8
static int32_t  vel16 = 0;
static int32_t  vel_q24 = 0;   /* v1.04: 速度累加器 Q24，实现真正的加速度限制 */
    static int32_t  vfrac = 0;
    static int32_t  dbg_vmax = 0;

    static int8_t   g_plan_dec = 0;
    if (tgt == 0xFFFFu)
        tgt = goal;
    if (s_streaming) {

        int32_t v = s_vff;
        tgt = goal;

        if (v >  563) v =  563;
        if (v < -563) v = -563;
        vel16 = v;
        vfrac = 0;
        g_plan_dec = 0;
        dbg_vmax = v;
        vel = vel16 >> VSH;
    } else {

    static uint16_t last_goal = 0xFFFFu;
    static int32_t  vmax_time = 0;
    static uint32_t tm_ticks = 0u;
    static uint32_t tm_t0 = 0u;
    if (last_goal != goal) {
        last_goal = goal;
#if DEBUG_BUILD

        rec_state = 0u; rec_i = 0u; rec_div = 0u;
        rec_flips = 0u; rec_blank = 0u; rec_ticks = 0u; rec_peak = 0u;
        rec_prev_dir = 9u;
#endif
        uint32_t tm = get_u16(R_GOAL_TIME_H, R_GOAL_TIME_L);
        if (tm != 0u) {

            tm_ticks = udiv32(tm * 100u, CTL_MS100);
            if (tm_ticks < 1u) tm_ticks = 1u;
            tm_t0 = g.counter;
        } else {
            tm_ticks = 0u;
        }
    }

    if (tm_ticks != 0u) {
        uint32_t el = g.counter - tm_t0;
        uint32_t rem = (el >= tm_ticks) ? 1u : (tm_ticks - el);
        int32_t dr = (int32_t)goal - (int32_t)pos;
        if (dr < 0) dr = -dr;
        uint32_t v = udiv32((uint32_t)dr * (1u << VSH), rem);
        vmax_time = (int32_t)(v == 0u ? 1u : v);
        if (vmax_time < 1) vmax_time = 1;
    } else {
        vmax_time = 0;
    }
    {
        uint32_t sp = reg_spd2sensor(get_u16(R_GOAL_SPEED_H, R_GOAL_SPEED_L));
        uint32_t ac = reg[R_ACC];

        int32_t vmax;
        if (sp == 0u) {
            /* v9.29: 回到原值 16 counts/tick。限到 1 的时候顶速只有 3300 counts/s
               （位置环是"跟踪"参考的，参考跑不快手臂就快不了）；放开后由下面
               的 √ 距离限速负责落地减速，实测 368ms / 5200 counts/s。 */
            vmax = (16 << VSH);
        } else {
            /* v1.04c 速度单位按飞特重标：飞特 1 单位 = 1/1024 转每秒 = 0.352°/s
               （它们量程 0-1023、设 1000 就接近顶速）；换算到我们 1 count=0.09°
               就是 3.9 counts/s 每单位 ⇒ vmax_q8 = (sp*31)>>6。
               （曾被写成 1 单位=1 count/s=0.09°/s，设 1000 只有 90°/s = 顶速 23%，
                 又慢又卡在静摩擦区 —— 用户实测"设 1000 比 0 慢很多且顿挫"就是它。）
               Q8 换算：1 count/tick = 2083 counts/s（拍 0.48ms）⇒ 3.9 counts/s = 0.479 Q8 */
            vmax = (int32_t)(((uint32_t)sp * 31u) >> 6);
            if (vmax < 1) vmax = 1;
        }
        if (vmax < 1) vmax = 1;

        /* v1.06: reg49 旋钮删除（它和【目标速度】46/47 重复，飞特也没有第二道上限），
           默认值固化成 VMAX_Q8_CAP（理由见该宏的注释：保住 v1.05 已验证的规划行为）。 */
        if (vmax > (int32_t)VMAX_Q8_CAP) vmax = (int32_t)VMAX_Q8_CAP;
        if (vmax_time > 0 && vmax_time < vmax)
            vmax = vmax_time;

        /* v1.06: 删掉 reg39「接近段 √距离限速」整段。它算的是 v_ref=sqrt(2·a·d) 的连续式
           减速律，和下面梯形规划器的【离散停车距离 dstop】(v1.05 抄飞特 FUN_08002dd0) 是
           同一件事的第二套实现 —— 两套并存只会互相压速度（当年它的默认值就是 0xFF=关）。
           飞特只有一套：就是加速度那个增量（我们的 dstop）。 */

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

        {
            static uint8_t  m_run = 0u;
            static uint16_t m_calm = 0u;
            uint32_t band = (reg[132] == 0xFFu) ? 0u
                          : (reg[132] ? (uint32_t)reg[132] : 24u);

            if (s_streaming || goal_age < 500u) band = 0u;
            if (band == 0u) {
                m_run = 1u; m_calm = 0u;
            } else if (drem > band) {
                m_run = 1u; m_calm = 0u;
            } else if (m_run) {
                if (++m_calm > 25u) { m_run = 0u; m_calm = 0u; }
            }
            if (!m_run) {
                dir = 0;
                tgt = goal;   /* v9.21: 规划器停稳后把内部目标对齐到真正的 goal —— 否则会停在离目标 8~12 counts 处（0.7~1.1°，超出 0.5° 容差） */
            }
        }

        g_plan_dec = 0;
        if (dir != 0 && reg[71] != 0xFFu) {
            uint32_t dk = reg[71] ? (uint32_t)reg[71] : (uint32_t)DEC_K;
            uint32_t v_dec = isqrt32(2u * dk * drem * (1u << VSH));
            if ((int32_t)v_dec < vmax) {
                g_plan_dec = 1;
                vmax = (int32_t)v_dec;
            }
            if (vmax < 1) vmax = 1;
        }

        /* v1.04 ★ 对齐飞特：加速度寄存器 1 单位 = 1000 counts/s²（线性），0 = 最大。
           原来 alim=((16)<<8)*3 一直大到"一拍就顶速" ⇒ 加速度寄存器**完全没作用**
           （实测 ac=0/16/64/128 峰值与全程一模一样）。飞特的加速度就是"每拍速度增量"，
           在轨迹发生器里真的限制速度爬升。这里用 Q24 速度累加器实现同样效果：
             1 个 Q24 单位/拍 = (1/2^24) counts/tick 每拍 = 258 counts/s²（按 0.48ms 拍）
             ac*1000 counts/s² ⇒ alim24 = ac*1000/258 ≈ ac*39/10 */
        /* v1.04b 量纲修正：1 个寄存器单位 = 1000 counts/s^2  =>  alim24 = ac*3866
           （1 counts/tick^2 = 4.34e6 counts/s^2，Q24 1 单位 = 0.259 counts/s^2）
           ac=0 不再当无限（旧值 20000000）：给实测能力 60000 counts/s^2（232000），
           否则参考速度一步到位、机械跟着 jerk，就是用户说的[一路顿挫/中途停车]。 */
        int32_t alim24 = (ac == 0u) ? 232000 : (int32_t)((uint32_t)ac * 3866u);
        if (alim24 < 1) alim24 = 1;
        if (dir == 0) {
            vel16 = 0;
            vfrac = 0;
            vel_q24 = 0;
        } else {

            int32_t vt = dir * vmax;
            int32_t vt24 = vt << 16;
            /* v1.04 按飞特重做：先算"停车距离"，够近就减速（干净的梯形规划）。
               飞特在 FUN_08002f24 里用 FUN_08002dd0 算"以当前速度减到 0 的距离"，
               剩余距离 <= 它就转减速。等价式：d_stop = v^2/(2a)，Q 定点写成
                 vel16^2 * 128 / alim24
               （vel16 = Q8 counts/tick，alim24 = Q24 counts/tick^2）。
               旧写法只看目标速度、不看剩余距离 ⇒ 参考匀速撞到 goal 才急停，
               于是到手冲一下再拉回，低速时就是"一路顿挫、像中途停了好几次车"。 */
            uint32_t dref2 = (dir > 0) ? (uint32_t)((int32_t)goal - (int32_t)tgt)
                                       : (uint32_t)((int32_t)tgt - (int32_t)goal);
            int32_t vmag = (vel16 < 0) ? -vel16 : vel16;
            /* v1.05 ★ 停车距离换成飞特那种"离散逐拍和"（FUN_08002dd0）：
               连续式 v²/2a 在拍数 n≤5 时会多算 ~30%（n=3 时 4.5 vs 3 counts）⇒ 提前刹；
               离散式 a·n(n+1)/2（我们"先加后走"所以是 n+1，飞特 n-1，只差半拍）。
               n>512 时离散与连续几乎一样，回退连续式以免溢出（M0+ 上不做 64 位乘）。 */
            uint32_t n_ticks = ((uint32_t)vmag << 16) / (uint32_t)alim24;
            uint32_t dstop;
            if (n_ticks <= 512u) {
                dstop = (uint32_t)(((uint32_t)(alim24 >> 8) *
                                    (n_ticks * (n_ticks + 1u))) >> 17u);
            } else {
                dstop = ((uint32_t)vmag * (uint32_t)vmag * 128u) / (uint32_t)alim24;
                dstop += 2u;
            }
            if (dref2 <= dstop) {
                vel_q24 -= alim24;                       /* 刹车段：每拍退一个增量 */
                if (dir > 0 && vel_q24 < 0) vel_q24 = 0;
                if (dir < 0 && vel_q24 > 0) vel_q24 = 0;
            } else if (vel_q24 < vt24) {
                vel_q24 += alim24; if (vel_q24 > vt24) vel_q24 = vt24;
            } else if (vel_q24 > vt24) {
                vel_q24 -= alim24; if (vel_q24 < vt24) vel_q24 = vt24;
            }
            vel16 = vel_q24 >> 16;

            vfrac += vel16;
            int32_t step = vfrac >> VSH;
            vfrac -= step << VSH;
            tgt = (uint16_t)((int32_t)tgt + step);
            dbg_vmax = vmax;
            if ((dir > 0 && (int32_t)tgt > (int32_t)goal) ||
                (dir < 0 && (int32_t)tgt < (int32_t)goal)) {
                tgt = goal;
                vfrac = 0;
            }
        }
        vel = vel16 >> VSH;
    }

    if (!s_streaming && reg[103] != 0xFFu && (int32_t)tgt == (int32_t)goal) {
        int32_t dt2 = (int32_t)goal - (int32_t)pos;
        uint32_t ad2 = (uint32_t)(dt2 < 0 ? -dt2 : dt2);
        if (ad2 > 8u) {
            uint32_t dk2 = reg[71] ? (uint32_t)reg[71] : (uint32_t)DEC_K;
            uint32_t v2 = isqrt32(2u * dk2 * ad2 * (1u << VSH));
            int32_t vv = (dt2 > 0) ? (int32_t)v2 : -(int32_t)v2;

            if (vv >  563) vv =  563;
            if (vv < -563) vv = -563;
            vel16 = vv;
            vel = vel16 >> VSH;
        }
    }
    }

    if (!s_streaming && reg[150] != 0u && reg[150] != 0xFFu) {
        int32_t dff = (int32_t)goal - (int32_t)pos;
        if (dff < 0) dff = -dff;
        {
            uint32_t shf = reg[150] ? (uint32_t)reg[150] : 1u;
            if (shf > 6u) shf = 6u;
            int32_t limff = dff << shf;
            if (limff < 64) limff = 64;
            if (vel16 >  limff) vel16 =  limff;
            if (vel16 < -limff) vel16 = -limff;
            vel = vel16 >> VSH;
        }
    }
    /* ============================================================
       v9.28 ★ 位置环 = 飞特 STS3215 控制律（整段照搬）
       出处（本机反编译 sts3215_decompiled.c / sts3215_disasm.txt）：
         主链   FUN_0800385c
         死区   FUN_08003734   e = err - 死区（从误差里"扣掉"，不是进死区就归零）
         微分   FUN_080037a8   每 EEPROM[0x51] 拍算一次**误差差分**，|差分|<EEPROM[0x50] 清零
         积分   FUN_08003770   integ += (e - 输出饱和残差 - I限幅残差)
         P      FUN_080037e8   (P*e)>>2
         D      FUN_08003844   (D*de)>>3
         I      FUN_08003800   (I*integ)/500，再按 EEPROM[0x19] 限幅并留残差
         合成   FUN_0800385c   duty = P+D+I;  duty ±= 最低启动力(EEPROM[0x18]);
                              钳 ±力矩上限(EEPROM[0x30]);  残差回馈给积分器
       飞特出厂默认：P=32 D=32 I=4 最低启动力=16 死区=2/2 分频=20拍 阈值=2
       只有两处按我们的工况改了默认（都留了寄存器，可写回飞特原值）：
          微分分频 reg[28] = 40：我们控制拍 ≈0.45ms（见 CTL_DIV/TCC0：8×50µs），
                                 40 拍 ≈ 18ms（★旧注释写"100 拍 / 48ms"和"40 拍≈8ms"
                                 都是错的，v1.11 更正 —— 实际默认值是 40 拍、约 18ms）；
          微分阈值 reg[32] = 4 counts：他们是磁编码器，我们是电位器（静止 pp 4~10 counts）。
       ★v1.11 注意这 18ms 零阶保持在 ≈28Hz 处把 D 退化成"纯 P"（负阻尼），
         所以死区内必须清微分器（见 control_update 里的 v1.11 段）。
       内部单位：0~1000 = 0~100% 占空比，最后 /10 变成我们的 out(0~100)。
       ============================================================ */
    int32_t e_raw = (int32_t)tgt - (int32_t)pos;
    int32_t db_cw  = (int32_t)(reg[R_CW_DEAD]  ? reg[R_CW_DEAD]  : 1u);
    int32_t db_ccw = (int32_t)(reg[R_CCW_DEAD] ? reg[R_CCW_DEAD] : 1u);
    int32_t err;
    if (e_raw < -db_ccw)      err = e_raw + db_ccw;
    else if (e_raw > db_cw)   err = e_raw - db_cw;
    else                      err = 0;
    int32_t band_hold = (err == 0) ? 1 : 0;

    {
        int32_t dvn = reg[28] ? (int32_t)reg[28] : 100;
        if (++s_div >= dvn) {
            s_div = 0;
            int32_t dd = err - s_e_prev;
            s_e_prev = err;
            int32_t ad = (dd < 0) ? -dd : dd;
            int32_t dthr = reg[32] ? (int32_t)reg[32] : 4;
            s_de = (ad < dthr) ? 0 : dd;
        }
        /* ★★ v1.11（2026-10-13）修"跑完策略暂停后关节自激抖动" —— 死区内把微分器清零。

           现象（用户实测）：跑策略时正常，**一暂停**就有几颗关节以 17~28 Hz 小幅自激
           （峰峰 17~40 counts ≈ 1.5~3.5°，占空比 0~117 来回打）；单独控制一颗不抖、
           轻按会抖、用力按住不抖；**失能再使能就不抖**、重新上电也不抖。

           根因：D 项的差分**只在每 reg[28] 拍（默认 40 拍 ≈ 18ms）算一次**，其余每一拍
           都在用它算 `d_term = D*s_de/8`（零阶保持）。于是
             ① 死区内（err==0，关节已经到位）只要 s_de 还没被刷新，d_term 就**非零**，
                再叠上最低启动力 ⇒ "没有误差却在出力"。2026-10-13 实测（带载关节）：
                err==0 的样本里仍在出力的比例 = ID2 9.8%（更早一次抓到 27%）、ID4 18.5%；
                同一颗把 D 写 0 后降到 0.8% ⇒ 就是 D 项。空载的 yaw 关节一直是 0~0.4%
                —— 和"轻按会抖、用力按不抖（要有负载顶在死区边上）"完全吻合。
                这股力把关节慢慢推出死区 ⇒ 又有新差分 ⇒ 自维持。
             ② 在 f ≈ 1/(2×18ms) ≈ 28Hz 处，零阶保持把 D 从"阻尼"退化成"纯 P"
                （相位退化 180°）⇒ 负阻尼 ⇒ 正好是实测到的 17~28Hz。
               实测峰值位置：17 Hz（ID2）。

           为什么"失能再使能"会好：失能分支（下面 40=0 那段）清的就是
           `s_div/s_e_prev/s_de`（+ I 的两个残差）—— 本行把**同一件事做成连续的**：
           只要进了死区就清，等价于每次到位都"失能再使能"一次。

           为什么不改别的：不动 P/D/死区/最低启动力/分频这些**已经过验收的整定值**
           （v5.21 的跟随 RMS 27~28 counts、落地 319ms、过冲 1.76° 都是在这些值上测的）。
           本行只在 `err == 0` 时起作用 ⇒ 行进/落地/末段行为完全不变，
           只把"到位之后"那一段的残余出力去掉。

           reg[161] = 1 可**回退**成本行生效前的行为，方便 A/B 复现（见 servo_probe.py）。 */
        if (band_hold && reg[161] != 1u) {
            s_e_prev = 0;
            s_de = 0;
        }
    }

    int32_t i_term = 0;
    {
        int32_t gi = (int32_t)reg[R_I];
        /* v1.05 ★ 补飞特那两道积分门控（FUN_08003770）：
             门② `(eep[0x13] & eep[0x41]) == 0` —— 参数掩码 & 状态位。
                  0x13 默认 0x27 = bit0/1/2/5；状态位 bit0=过压、bit2=过温、bit5=堵转
                  （见 FUN_08001d4c / FUN_08001da0 / FUN_08001eac 的置位处）
                  ⇒ 过压/过温/堵转 任一置位就**冻结积分**（这才是他们"憋大→蹦一下"不会发生的原因）
             门① `*DAT_080037a4 == 0` —— RAM 20000610 的全局标志（反编译只见到读，
                  写它的代码没被递归下降覆盖）⇒ 我们按"失能/非正常模式"等价实现，
                  并保留 reg[113] 可覆盖，后续可再核对。
            reg[113] = 掩码覆盖（0 = 用默认 0x27，0xFF = 关掉这道门，便于 A/B） */
        int32_t i_mask = (reg[113] == 0xFFu) ? 0 : (reg[113] ? (int32_t)reg[113] : 0x27);
        int32_t i_stat = 0;
        if (g_err & 0x02u) i_stat |= 0x01;      /* 欠压 */
        if (g_err & 0x08u) i_stat |= 0x01;      /* 过压（同一类，飞特也是 bit0） */
        if (g_err & 0x04u) i_stat |= 0x04;      /* 过温 */
        if (g_err & 0x20u) i_stat |= 0x20;      /* 堵转/过流 */
        int32_t i_frozen = (reg[R_TORQUE_EN] == 0u) || ((i_mask & i_stat) != 0);
        if (gi != 0 && !i_frozen) {
            s_integ += (err - s_out_res - s_i_res);
            if (s_integ >  4000000) s_integ =  4000000;
            if (s_integ < -4000000) s_integ = -4000000;
            int32_t t = gi * s_integ;
            i_term = (t >= 0) ? (int32_t)udiv32((uint32_t)t, 500u)
                              : -(int32_t)udiv32((uint32_t)(-t), 500u);
            int32_t icl = (int32_t)reg[35] * 4;
            if (icl > 0) {
                int32_t ic = i_term;
                if (ic >  icl) ic =  icl;
                if (ic < -icl) ic = -icl;
                s_i_res = i_term - ic;
                i_term = ic;
            } else {
                s_i_res = 0;
            }
        } else if (gi == 0) {
            s_integ = 0;
            s_i_res = 0;
        }
    }

    int32_t p_term = ((int32_t)reg[R_P] * err) >> 2;
    int32_t d_term = ((int32_t)reg[R_D] * s_de) >> 3;

    /* v1.02 ★ 速度前馈（只在"还在路上"时生效）：
       纯 P 环低速时跨不过静摩擦（我们约 10% 占空比），所以 <200 counts/s 会一顿一顿、
       甚至跟不上参考。这里按**参考速度**补一个占空比，让低速也能平滑匀速：
         ff = |vel16| * reg135 / 64        （reg135 默认 100 ⇒ 顶速时≈100%）
       两道保护，确保**不影响已验收的位置/落地**：
         1) vel16 是"规划器参考速度"，tgt 到 goal 后它=0 ⇒ 本项自动归零，落地不参与；
         2) 再加一道"离目标还有 >60 counts"的门，末端减速段完全不进这一项。
       reg135=0 或 0xFF 时本项关闭（退回 v1.01 行为）。 */
    int32_t ff_term = 0;
    {
        int32_t ffk = (int32_t)reg[135];
        /* reg134 = 库仑(摩擦)项：机构要动起来必须先跨过的占空比台阶（我们实测 ≈10%）
           reg135 = 粘滞项系数：占空比随速度线性增长（默认 100 ⇒ 顶速时刚好≈100%） */
        int32_t f0 = (reg[134] == 0xFFu) ? 0 : (reg[134] ? (int32_t)reg[134] : 100);
        if ((ffk > 0 && ffk != 0xFF) && vel16 != 0) {
            int32_t dref = (int32_t)goal - (int32_t)tgt;
            if (dref < 0) dref = -dref;
            if (dref > 60) {                     /* 末端减速段不参与 ⇒ 不影响落地 */
                int32_t vv = vel16;
                int32_t amag = (vv < 0) ? -vv : vv;
                int32_t ff = f0 + ((amag * ffk) >> 6);
                ff_term = (vv > 0 ? 1 : -1) * ff;
            }
        }
    }

    int32_t duty = p_term + d_term + i_term + ff_term;
    int32_t punch = (int32_t)reg[R_START_FORCE];
    if (duty > 0)      duty += punch;
    else if (duty < 0) duty -= punch;

    uint32_t maxt = get_u16(R_MAX_TORQUE_H, R_MAX_TORQUE_L);
    if (maxt > 1000u) maxt = 1000u;
    /* 量纲：寄存器 16/17(maxt) 与 reg81 的历史含义是"PWM 步数上限"（300 步 = 100%），
       而这里是飞特的 0~1000 刻度（1000 = 100%）⇒ 要 ×10/3。
       （之前漏了这步，上限被当成 300⇒实际只有 30% 占空比，顶速掉一半。） */
    int32_t lim1000 = (int32_t)(((maxt * (reg[81] ? (uint32_t)reg[81] : 77u)) >> 8) * 10u / 3u);
    if (lim1000 > 1000) lim1000 = 1000;
    if (lim1000 < 5) lim1000 = 5;
    int32_t outc = duty;
    if (outc >  lim1000) outc =  lim1000;
    if (outc < -lim1000) outc = -lim1000;
    s_out_res = duty - outc;

    int32_t out = (outc < 0) ? -outc : outc;
    out = (out + 5) / 10;

    g.err_sum = (uint32_t)s_integ;

    {
        static uint32_t idle_n = 0u;
        static uint16_t iprev = 0xFFFFu;

        if (reg[151] != 2u) {
            idle_n = 0u; iprev = pos;
        } else {
            if (iprev == 0xFFFFu) iprev = pos;
            if (pos != iprev || out != 0u) {
                iprev = pos; idle_n = 0u;
            } else if (idle_n < 100000u) {
                idle_n++;
            }

            if (idle_n > 2500u) g_nsleep = 0u;
        }
    }

    g_dir_inv = (int32_t)reg[29];

    int32_t ps = (g_dir_inv ? -g_pos_sign : g_pos_sign);

    g_dir = (outc > 0) ? ((ps > 0) ? 1u : 0u) : ((ps > 0) ? 0u : 1u);

    g.pad[0] = (uint32_t)out;
    g.pad[3] = g_dir;

    g_duty = (uint32_t)out * 3u;

    g_obs_duty = (g_dir ? (int32_t)g_duty : -(int32_t)g_duty)
               * ((g_pos_sign > 0) ? 1 : -1);

    reg[R_MOVING] = band_hold ? 0u : 1u;
    dbg_tgt = (uint16_t)tgt;
    dbg_holding = (uint8_t)band_hold;

    put_u16(114u, 115u, dbg_applied_duty);
    reg[116] = (uint8_t)((dbg_holding ? 1u : 0u) | (s_streaming ? 2u : 0u)
                       | (g_plan_dec ? 4u : 0u) | (dbg_kick_on ? 8u : 0u));

    {

        int32_t v_plan = (vel16 * 80) >> (2 + VSH - 4);
        if (v_plan < 0) v_plan = -v_plan;
        v_plan = (int32_t)sensor_spd2reg((uint32_t)v_plan);
        if (v_plan > 1000) v_plan = 1000;
        put_u16(136u, 137u, (uint16_t)v_plan);
        int32_t v = v_plan;

        if (reg[92] != 0u) {
            int32_t vm = reg[139] ? g_obs_v : g_vmeas;
            if (vm < 0) vm = -vm;
            if (vm < 8) vm = 0;
            v = (vm * 80) >> (2 + VSH - 4);
            v = (int32_t)sensor_spd2reg((uint32_t)v);
            if (v > 1000) v = 1000;
        }
        put_u16(R_PRESENT_SPD_H, R_PRESENT_SPD_L, (uint16_t)v);
    }
    g_at_rest = (band_hold && g_duty == 0u) ? 1u : 0u;
    g.status = band_hold ? 0x32u : 0x33u;

    /* ★ v1.07 调试探针：全部搬到**没人用**的地址，别再压在协议寄存器上
       （原来 68/69 被三处不同含义同时写：pwm 探针、轮模式调试、vel16；
        97/98/99 又是协议表里"有名字"的地址，读起来自相矛盾）。
       现在这块探针区（只读、掉电不回）：
         30=out(0~100)  31=err(带符号)  34=duty(限幅前)  38=生效死区  54=状态打包
         50=轮模式 sp 低字节   51=mode*100+lock   36=轮模式 duty_pc
         145/146 = 规划器内部目标 tgt（高字节在 145）
         154/155 = 规划器参考速度 vel16（Q8 counts/tick，高字节在 154）
         140/141 = 原始电流×8（低噪声 aux_cur 累加，高字节在 140）
       pos 不再单开探针：协议里的"当前位置"56/57 就是它。 */
    reg[145] = (uint8_t)(tgt >> 8); reg[146] = (uint8_t)tgt;
    reg[154] = (uint8_t)((uint16_t)vel16 >> 8); reg[155] = (uint8_t)vel16;
    reg[30] = (uint8_t)out;
    reg[31] = (uint8_t)err;
    reg[34] = (uint8_t)duty;
    reg[38] = (uint8_t)db_cw;
    reg[54] = (uint8_t)((band_hold ? 1u : 0u) | (g_at_rest ? 2u : 0u)
                      | (s_streaming ? 4u : 0u) | ((int32_t)goal_age > 500 ? 8u : 0u));
}

#define CFG_ADDR   0x3F00u
#define NVM_CTRLA  REG16(NVMCTRL_BASE + 0x00u)
#define NVM_CTRLB  REG32(NVMCTRL_BASE + 0x04u)
#define NVM_INTFLAG REG8(NVMCTRL_BASE + 0x14u)
#define NVM_STATUS REG16(NVMCTRL_BASE + 0x18u)
#define NVM_ADDR   REG32(NVMCTRL_BASE + 0x1Cu)

#define NVM_CMD_ER   0x02u
#define NVM_CMD_WP   0x04u
#define NVM_CMD_PBC  0x44u

static const uint8_t cfg_regs[] = {

    5, 6, 9, 10, 11, 12, 13, 16, 17, 21, 22, 23, 24, 26, 27, 33, 40, 41, 48
    , 29, 73, 74
    , 82, 83, 84, 85, 86
    , 75
    , 76
    , 87
    , 88
    , 89
    , 37
    , 71
};
#define CFG_N (sizeof(cfg_regs) / sizeof(cfg_regs[0]))

static void nvm_wait(void)
{
    uint32_t n = 400000u;
    while (!(NVM_INTFLAG & 0x01u) && n--)
        wdt_feed();
}

static void nvm_cmd(uint8_t cmd)
{
    nvm_wait();
    NVM_CTRLA = (uint16_t)((uint16_t)cmd | (uint16_t)(0xA5u << 8));
    nvm_wait();
}

static void nvm_init(void)
{
    NVM_CTRLB = (NVM_CTRLB & ~0x0000019Eu) | (1u << 1) | (1u << 7);
}

static void cfg_erase(void)
{
    NVM_ADDR = (uint32_t)(CFG_ADDR >> 1);
    nvm_cmd(NVM_CMD_ER);
}

static volatile uint8_t cfg_dirty = 0u;
static uint32_t cfg_dirty_at = 0u;
static uint32_t bus_last_at = 0u;

static uint8_t cfg_shadow[CFG_N];
static uint8_t cfg_shadow_valid = 0u;

static uint8_t cfg_last[CFG_N];
#define CFG_DELAY_TICKS 400u
#define CFG_IDLE_TICKS  100u
#define CFG_FORCE_TICKS 8000u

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

    if (since_write > CFG_DELAY_TICKS &&
        (since_bus > CFG_IDLE_TICKS || since_write > CFG_FORCE_TICKS)) {
        cfg_dirty = 0u;

        if (cfg_shadow_valid) {
            uint8_t same = 1u;
            for (uint32_t i = 0; i < CFG_N; i++) {
                if (cfg_shadow[i] != reg[cfg_regs[i]]) { same = 0u; break; }
            }
            if (same)
                return;
        }
        cfg_save();
        cfg_shadow_snap();
    }
}

static void cfg_save(void)
{
    uint8_t buf[64];
    /* ★ v1.10 自检用：Flash 保存次数（饱和计数），放在没人用的 96 号 RAM 寄存器里。
       验证"连接/断开不再写 Flash"就是读它：改前每颗连接 +1，改后应保持不变。 */
    if (reg[96] < 255u)
        reg[96]++;
    for (uint32_t i = 0; i < 64u; i++)
        buf[i] = 0xFFu;

    buf[0] = 0xC0u; buf[1] = 0xDEu; buf[2] = 0x5Au; buf[3] = 0x04u;

    buf[39] = 11u;  /* 配置格式版本（★旧注释写"→ 10"，但代码一直是 11，v1.11 更正注释）：
                       与 cfg_load 里的 `if (buf[39] != 11u)` 成对 —— 老配置（≠11）
                       会被整成飞特 STS3215 那套位置环整定值（见 cfg_load 末尾）。 */
    uint8_t sum = 0;
    for (uint32_t i = 0; i < CFG_N; i++) {
        buf[4u + i] = reg[cfg_regs[i]];
        sum = (uint8_t)(sum + reg[cfg_regs[i]]);
    }

    buf[38] = g_boot_flag;
    buf[63] = sum;

    cfg_erase();

    nvm_cmd(NVM_CMD_PBC);
    for (uint32_t i = 0; i < 16u; i++) {
        uint32_t w = (uint32_t)buf[4u * i]
                   | ((uint32_t)buf[4u * i + 1u] << 8)
                   | ((uint32_t)buf[4u * i + 2u] << 16)
                   | ((uint32_t)buf[4u * i + 3u] << 24);
        REG32(CFG_ADDR + 4u * i) = w;
    }
    NVM_ADDR = (uint32_t)(CFG_ADDR >> 1);
    nvm_cmd(NVM_CMD_WP);

    g.pad[7] = (uint32_t)(((const uint8_t *)CFG_ADDR)[0] << 8) | ((const uint8_t *)CFG_ADDR)[1];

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
    if (buf[0] != 0xC0u || buf[1] != 0xDEu || buf[2] != 0x5Au || buf[3] != 0x04u)
        return;
    uint8_t sum = 0;
    for (uint32_t i = 0; i < CFG_N; i++)
        sum = (uint8_t)(sum + buf[4u + i]);
    if (sum != buf[63])
        return;
    for (uint32_t i = 0; i < CFG_N; i++)
        reg[cfg_regs[i]] = buf[4u + i];
    g_boot_flag = buf[38];

    if (buf[39] != 11u) {
        /* v9.29: 位置环换成飞特 STS3215 那套 ⇒ 整定值整体换新 */
        reg[R_P] = 32u; reg[R_D] = 32u; reg[R_I] = 0u;
        reg[R_START_FORCE] = 16u;
        reg[R_CW_DEAD] = 4u; reg[R_CCW_DEAD] = 4u;
        reg[134] = 100u;   /* v1.02: 库仑摩擦项，配合速度前馈 */
        reg[80] = 35u;
    reg[81] = 77u;
    reg[71] = 0xFFu;   /* v1.05: 关掉旧的 √ 减速律（改由梯形 dstop 唯一负责减速） */
    reg[135] = 112u;
        reg[37] = 16u;
    reg[90] = 48u;
    reg[91] = 128u;
        reg[71] = 0xFFu;   /* v1.05: 关掉旧的 √ 减速律（改由梯形 dstop 唯一负责减速） */
        reg[R_PWM_FREQ] = 0u;
        cfg_touch();
    }
}

static int reg_is_cfg(uint8_t addr)
{
    for (uint32_t i = 0; i < CFG_N; i++)
        if (cfg_regs[i] == addr)
            return 1;
    return 0;
}

#define BOOT_FLAG_MAGIC 0xA5u

static void boot_flag_set(void)
{
    g_boot_flag = BOOT_FLAG_MAGIC;
    cfg_save();
}

static void sys_reset(void)
{
    REG32(0xE000ED0Cu) = 0x05FA0004u;
    for (volatile uint32_t i = 0; i < 400000u; i++) {
        wdt_feed();
    }
}

static void jump_to_bootloader(void)
{
    __asm volatile ("cpsid i" ::: "memory");
    REG32(0xE000ED08u) = 0u;
    uint32_t sp = REG32(0x00000000u);
    uint32_t pc = REG32(0x00000004u);
    if (sp < 0x20000000u || sp > 0x20001000u) {
        sys_reset();
        return;
    }
    __asm volatile ("msr msp, %0" :: "r"(sp));
    __asm volatile ("dsb");
    ((void (*)(void))pc)();
    for (;;) { wdt_feed(); }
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

static void led_init(void)
{
    PORT_PINCFG(PIN_LED0) = 0u;
    PORT_PINCFG(PIN_LED1) = 0u;
    PORT_PINCFG(PIN_LED2) = 0u;
    PORT_DIRSET = LED_BITS;
    PORT_OUTSET = LED_BITS;
}

/* ===========================================================================
   v1.06 ★ 硬件独立时基（SysTick，自由运行、不开中断）+ LED 全总线同步

   旧写法的问题：效果相位直接用主循环计数 g.counter。每颗舵机的循环负载不同
   （协议收帧、ADC、观测器、cfg_tick），同一时刻各自的 g.counter 相差几百上千
   ⇒ 同一个花样在总线上"各亮各的"（用户看到的现象）。

   新写法两步：
     ① 相位基准换成这个 1ms 硬件时基（SysTick, Cortex-M0+ 核心外设，
        TICKINT=0 不产生中断 ⇒ 不动中断/优先级，零风险）。它只跟 24MHz 晶体
        走（clock_24m 起的是 XOSC），与总线负载无关 ⇒ 各舵机之间只有 ±30ppm
        的晶体偏差（一分钟 <2ms，肉眼不可见）。
     ② 写 LED 效果寄存器(119) 时把相位基准拉到当前时刻（g_led_sync）⇒ 相位从 0
        重新起算。于是上位机**广播写一次 reg119（ID=254）**，全总线在同一时刻
        从 0 开始同一个花样 —— 这就是"同步"。
   注意：效果 5（总线活动）问的是"离上一帧多久"，本来就是每颗自己的事，
   继续用 g.counter（下面的 gt）。
   =========================================================================== */
#define SYST_CSR  REG32(0xE000E010u)   /* bit0 ENABLE / bit1 TICKINT / bit2 CLKSOURCE / bit16 COUNTFLAG */
#define SYST_RVR  REG32(0xE000E014u)
#define SYST_CVR  REG32(0xE000E018u)

static void hw_time_init(void)
{
    SYST_RVR = 23999u;                     /* 24MHz / 24000 = 1ms 一个周期 */
    SYST_CVR = 0u;
    SYST_CSR = (1u << 2) | (1u << 0);      /* CLKSOURCE=核心时钟, ENABLE=1, TICKINT=0（不开中断） */
}

static void hw_time_tick(void)             /* 每轮主循环调用一次（循环 ~0.4ms < 1ms） */
{
    if (SYST_CSR & (1u << 16))             /* COUNTFLAG：读 CSR 顺带清标志 */
        g_hw_ms++;
}

static void led_tick(void)
{

    uint32_t dcsr = REG32(0xE000EDF0u);
    uint32_t mask3 = reg[107] ? (uint32_t)reg[107] : 7u;
    if (mask3 > 7u) mask3 = 7u;

    if (g_led_sync) {                      /* v1.06: 有人写了 reg119 ⇒ 相位归零（全总线同步点） */
        g_led_sync = 0u;
        g_led_phase0 = g_hw_ms;
    }
    uint32_t t  = g_hw_ms - g_led_phase0;  /* 相位（ms）：全总线同一个数 */
    uint32_t gt = g.counter;               /* 本机循环计数：只给"总线活动"用 */
    uint8_t bits;
    if ((reg[104] & 1u) && (dcsr & 1u)) {
        bits = 0u;
    } else

    switch (reg[119]) {
    case 0u: {
        /* 原厂计数器：0.1s 一步、8 步一轮(0.8s)。v1.06 起单位是 **ms**（原来是循环拍数，
           总线一忙周期就变、全总线也对不齐）。 */
        static uint8_t  cnt = 0u;
        static uint32_t cnt_at = 0u;
        if ((uint32_t)(t - cnt_at) >= 100u) {
            cnt_at = t;
            cnt = (uint8_t)((cnt + 1u) & 7u);
        }
        bits = (uint8_t)(cnt & mask3);
        break;
    }
    case 1u:
        bits = (uint8_t)mask3;
        break;
    case 2u:
        bits = 0u;
        break;
    case 3u:
        /* 心跳：亮 0.1s / 周期 0.8s（原来是 256 拍亮 / 2048 拍周期，按 0.4ms 折算） */
        bits = (uint8_t)(((t % 800u) < 100u) ? mask3 : 0u);
        break;
    case 4u:
        bits = (uint8_t)((reg[123] & 1u) ? mask3 : 0u);
        break;
    case 5u:
        /* 总线活动：看到帧后亮 ~44ms（110 拍×0.4ms）。这一项本来就是"每颗自己的活动"，
           所以照旧用本机循环计数 gt，不跟全总线相位走。 */
        bits = (uint8_t)(((uint32_t)(gt - bus_last_at) < 110u) ? mask3 : 0u);
        break;
    case 6u: {
        /* 点名双闪：亮 0.2s、灭 0.2s、亮 0.2s、灭 1.0s（周期 1.6s） */
        uint32_t p = t % 1600u;
        bits = (uint8_t)(((p < 200u) || (p >= 400u && p < 600u)) ? mask3 : 0u);
        break;
    }
    case 7u:
        /* 故障指示：64ms 亮 / 64ms 灭（原来是 51ms，按 0.4ms 折算取整） */
        bits = (uint8_t)(g_err ? (((t % 128u) < 64u) ? mask3 : 0u) : mask3);
        break;
    case 8u: {
        /* 流水灯：0.2s 走一颗 */
        static uint8_t  rot = 0u;
        static uint32_t rot_at = 0u;
        if ((uint32_t)(t - rot_at) >= 200u) {
            rot_at = t;
            rot++;
            if (rot >= 3u) rot = 0u;
        }
        uint8_t one = (uint8_t)(1u << rot);
        bits = (uint8_t)((mask3 & one) ? one : 0u);
        break;
    }
    default:
        bits = (uint8_t)mask3;
        break;
    }
    uint32_t m = 0u;
    if (bits & 1u) m |= (1u << PIN_LED0);
    if (bits & 2u) m |= (1u << PIN_LED1);
    if (bits & 4u) m |= (1u << PIN_LED2);
    PORT_OUTSET = m;
    PORT_OUTCLR = LED_BITS & ~m;

    reg[100] = (uint8_t)((dcsr & 0x0Fu) | (uint8_t)(bits << 4));
}

void Reset_Handler(void);
void Default_Handler(void);
void SERCOM1_Handler(void);

__attribute__((section(".vectors"), used))

const void *g_vectors[32] = {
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

    PM_APBAMASK |= (1u << 4);
    wdt_feed();

    clock_24m();
    nvm_init();

    adc_init();
    regs_default();
    cfg_load();
    cfg_shadow_snap();

    if (g_boot_flag == BOOT_FLAG_MAGIC) {
        g_boot_flag = 0u;
        g.ch_off[8] = 0xB0070001u;
    } else {
        g.ch_off[8] = 0xB0070000u;
    }
    g_last_mode = reg[R_MODE];
    led_init();
    hw_time_init();          /* v1.06: 起 1ms 硬件时基（SysTick 自由运行，不开中断） */

    {
        uint16_t pot0 = adc_read(7u);
        if (pot0 == 0u || pot0 > 4095u)
            pot0 = 2048u;
        uint16_t po = (uint16_t)(((uint16_t)reg[73] << 8) | reg[74]);
        if (po == 0xFFFFu)
            po = pot0;
        uint16_t lo = (uint16_t)(((uint16_t)reg[R_MIN_ANGLE_H] << 8) | reg[R_MIN_ANGLE_L]);
        uint16_t hi = (uint16_t)(((uint16_t)reg[R_MAX_ANGLE_H] << 8) | reg[R_MAX_ANGLE_L]);
        if (lo > hi) { uint16_t t = lo; lo = hi; hi = t; }
        if (po < lo) po = lo;
        if (po > hi) po = hi;
        put_u16(R_GOAL_POS_H, R_GOAL_POS_L, sensor2reg(po));
    }
    hbridge_init();
#if USE_HW_PWM
    tcc0_init();
#endif
    uart_init();

    {
        uint32_t s = 0;
        for (uint32_t i = 0; i < 8u; i++) {
            (void)adc_read(0u);
            s += adc_read(0u);
        }
        cur_zero = (uint16_t)(s >> 3);
        g.pad[5] = cur_zero;
    }

    if (reg[75] == 1u || reg[75] == 2u) {
        g_pos_sign = (reg[75] == 1u) ? 1 : -1;
        g.pad[6] = 0x2200u;
    } else {
        uint16_t p0 = (uint16_t)(adc_read(7u) >> 2);
        g_duty = 60u; g_dir = 1u; g_nsleep = 1u;
        for (uint32_t i = 0; i < 600u; i++) {
            pwm_period();
            wdt_feed();
        }
        uint16_t p1 = (uint16_t)(adc_read(7u) >> 2);
        g_duty = 0u; g_nsleep = 0u; g_dir = 0u;
        for (uint32_t i = 0; i < 100u; i++) {
            pwm_period();
            wdt_feed();
        }

        int32_t d = (int32_t)p1 - (int32_t)p0;
        if (d >= 2 || d <= -2) {
            g_pos_sign = (d > 0) ? 1 : -1;
            reg[75] = (g_pos_sign > 0) ? 1u : 2u;
            cfg_touch();
            g.pad[6] = 0x2100u;
        } else {

            g.pad[6] = 0x2300u;
        }
    }
    g.status = 0x21u;

    uint32_t tick = 0;
    for (;;) {
        wdt_feed();
        hw_time_tick();      /* v1.06: 把 SysTick 的 1ms 进位累加到 g_hw_ms（LED 相位时基） */
        pwm_period();

        if (aux_stage == 0u) {
            pot_fixed = adc_read(7u);
            aux_adc_begin();
        } else {
            aux_adc_pump();
        }
        protocol_poll();
        if (rx_seen) {
            rx_seen = 0u;
            bus_last_at = g.counter;
        }
#if DEBUG_BUILD
        if (reg[78])
            bus_selftest();
        if (reg[79])
            bus_burst();
        if (reg[72])
            quiet_listen();
#endif
        g.pad[1] = rx_bytes;
        g.pad[2] = rx_hw_err;
        g.ch_pin[1] = rx_starts;

        g.ch_pin[8] = aux_cur;
        g.ch_pin[9] = cur_zero;
        g.ch_pin[0] = (uint32_t)(g_vel_est & 0xFFFF);

        {
            static uint32_t csum = 0u, ccnt = 0u;
            if (reg[111] != 0u) { csum += aux_cur; ccnt++; }
            else                { csum = 0u; ccnt = 0u; }
            g.ch_on[0] = csum;
            g.ch_on[1] = ccnt;
        }
        g.counter++;
        if (++tick >= 1u) {
            tick = 0;
            control_update();
            protocol_poll();
        }

#if DEBUG_BUILD
        if (reg[94]) {

            trace_push(dbg_pos, dbg_tgt, dbg_goal,
                       reg[109] ? (uint32_t)((g.pot_raw >> 5) & 0x7Fu)
                                : ((REG32(0x42001474u) >> 3) & 0x7Fu));
            g.pad[7] = (uint32_t)trace_buf;
            g.ch_pin[2] = dbg_n_oc;
            g.ch_pin[3] = dbg_n_stall;
            g.ch_pin[4] = dbg_n_hold;
            g.ch_pin[5] = dbg_n_norm;
            g.ch_pin[6] = trace_idx;
            g.ch_pin[7] = (uint32_t)trace_dir;
        }
#endif

        cfg_tick();
        led_tick();
    }
}

void Default_Handler(void)
{
    for (;;)
        ;
}





