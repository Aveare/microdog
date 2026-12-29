// SCS-compatible firmware for the cheap xaobao ATmega8 bus servo.  FW v2.3
// Target: ATmega8 @ 14.7456 MHz, A3950, pot on ADC2 (PC2).
//
// v2.3 (2026-10-21): 寄存器表完全对齐 SAMD10 固件 / 飞特 SCS 控制表
//   * regs[128]（原来只有 64，上位机读 63 以后全是 0）
//   * 33=工作模式（0 位置 / 1 轮速 / 3 力矩）
//   * 29=方向开关、26/27=正/反死区、3/4=版本、5=ID、8=应答、9-12=限位、
//     16/17=最大力矩、21/22/23=P/D/I、24=最小启动力、48=锁
//   * RX 缓冲扩到 128 字节（原来 32，13 颗的 SYNC_WRITE 帧根本收不全）

#include <avr/io.h>
#include <avr/interrupt.h>
#include <avr/eeprom.h>
#include <util/delay.h>
#include <stdint.h>
#include <string.h>

#ifndef F_CPU
#define F_CPU 14745600UL
#endif

#define FW_VER_MAJOR 2
#define FW_VER_MINOR 3

#define MY_ID_DEFAULT 1
#define BAUDRATE 921600UL
#define UBRR_VAL ((F_CPU + 4UL * BAUDRATE) / (8UL * BAUDRATE) - 1)

#define BOOT_ADDR_L 0x00
#define BOOT_ADDR_H 0x1C

#define INSTR_PING       1
#define INSTR_READ       2
#define INSTR_WRITE      3
#define INSTR_SYNC_WRITE 0x83

// ---- 标准控制表地址（和 SAMD10 / SCS 完全一致）----
#define R_VERSION_L    3
#define R_VERSION_H    4
#define R_ID           5
#define R_BAUD         6
#define R_RETURN_DELAY 7
#define R_RESPONSE     8
#define R_MIN_ANGLE    9
#define R_MAX_ANGLE    11
#define R_MAX_TEMP     13
#define R_MAX_VOLT     14
#define R_MIN_VOLT     15
#define R_MAX_TORQUE   16
#define R_P            21
#define R_D            22
#define R_I            23
#define R_START_FORCE  24
#define R_CW_DEAD      26
#define R_CCW_DEAD     27
#define R_DIR          29
#define R_MODE         33
#define R_DAMP         37
#define R_NEAR_LIMIT   39
#define R_TORQUE       40
#define R_ACCEL        41
#define R_GOAL_POS     42
#define R_GOAL_TIME    44
#define R_GOAL_SPEED   46
#define R_LOCK         48
#define R_SAVE         49
#define R_PRESENT_POS  56
#define R_PRESENT_SPEED 58
#define R_PRESENT_LOAD 60
#define R_VOLTAGE      62
#define R_TEMP         63
#define R_CURRENT_MIRROR 64
#define R_MOVING       66
#define R_COLL_MIRROR  67
#define R_CURRENT      69
#define R_POWERON_GOAL 73
#define R_AUTODIR      75
#define R_BUS_MODE     76
#define R_REMAP        82
#define R_WIN_LO       83
#define R_WIN_HI       85
#define R_PWM_FREQ     87
#define R_BLANK        88
#define R_BRAKE_LOCK   89
#define R_BRAKE_DAMP   90
#define R_BRAKE_TH     91
#define R_OBS_A        92
#define R_OBS_B        93
#define R_TRACK_BUF    94
#define R_KICK         97
#define R_HOLD_N       98
#define R_HOLD_TH      99
#define R_LED_STATUS   100
#define R_LED_DEBUG    104
#define R_BLANK_TH     105
#define R_LED_MASK     107
#define R_ADC_SCAN     108
#define R_CURRENT_RAW  112
#define R_DUTY_OUT     114
#define R_LED_FX       119
#define R_CURRENT_EST  121
#define R_COLLISION    123
#define R_COLL_TH      124
#define R_COLL_WIN     125
#define R_TORQUE_LIMIT 126
#define R_GRAV_FF      127

#define REGN 128

// EEPROM
#define EE_ID    0
#define EE_P     1
#define EE_D     2
#define EE_I     3
#define EE_FORCE 4
#define EE_MAGIC 5
#define EE_CWDB  6
#define EE_CCWDB 7
#define EE_DIR   8
#define EE_TQH   9
#define EE_TQL   10
#define EE_MAGIC_VAL 0x5B

static volatile uint8_t regs[REGN];

static volatile uint8_t rxq[128];
static volatile uint8_t rq_head = 0, rq_tail = 0;
static uint8_t rxbuf[128];
static uint8_t rxlen = 0;
static volatile uint8_t frame_ready = 0;
static volatile uint8_t frame_busy = 0;
static uint8_t frame[128];

static uint8_t my_id = MY_ID_DEFAULT;

static volatile uint16_t pos10 = 512;
static uint16_t med_a = 512, med_b = 512;
static volatile int16_t pos_hist[4];
static volatile uint8_t hist_i = 0;
static volatile int16_t v4 = 0;
static volatile int32_t goal_fx = 512L << 8;
static volatile uint8_t adc_busy = 0;
static volatile uint8_t fw_fault = 0;
static volatile uint16_t tick_count = 0;
static volatile uint8_t tick_flag = 0;
static uint16_t last_rx_tick = 0;
static uint8_t step_ticks = 1;

static uint8_t torque_enable = 1;
static uint8_t dir_invert = 0;
static uint8_t kp_gain = 100;
static uint8_t kd_gain = 136;
static uint8_t ki_gain = 0;
static uint8_t min_pwm = 22;
static uint8_t max_pwm = 255;
static uint8_t dead_cw = 2, dead_ccw = 2;
static uint8_t response_en = 1;
static uint8_t mode_pos = 0;
static int16_t stall_pos = 0;
static uint16_t stall_ticks = 0;
static uint8_t settled = 0;
static int32_t integ = 0;
static int32_t wheel_integ = 0;
static uint16_t tick_div = 0;

static uint8_t checksum(const uint8_t *p, uint8_t n) {
    uint8_t s = 0;
    while (n--) s += *p++;
    return (uint8_t)~s;
}

static uint16_t get16(uint8_t addr) {
    return ((uint16_t)regs[addr] << 8) | regs[addr + 1];
}
static void set16(uint8_t addr, uint16_t v) {
    regs[addr] = (uint8_t)(v >> 8);
    regs[addr + 1] = (uint8_t)(v & 0xFF);
}

static void uart_init(void) {
    UBRRH = (uint8_t)(UBRR_VAL >> 8);
    UBRRL = (uint8_t)UBRR_VAL;
    UCSRA = (1 << U2X);
    UCSRC = (1 << URSEL) | (1 << UCSZ1) | (1 << UCSZ0);
    UCSRB = (1 << RXCIE) | (1 << RXEN) | (1 << TXEN);
}

static void tx_byte(uint8_t b) {
    while (!(UCSRA & (1 << UDRE))) { }
    UDR = b;
}

static void tx_frame(const uint8_t *body, uint8_t body_len) {
    PORTD &= ~(1 << PD2);
    PORTD |= (1 << PD3);
    _delay_us(200);
    tx_byte(0xFF); tx_byte(0xFF);
    for (uint8_t i = 0; i < body_len; ++i) tx_byte(body[i]);
    tx_byte(checksum(body, body_len));
    while (!(UCSRA & (1 << TXC))) { }
    UCSRA |= (1 << TXC);
    _delay_us(100);
    PORTD |= (1 << PD2);
    PORTD &= ~(1 << PD3);
}

static void send_ack(void) {
    uint8_t b[3] = { my_id, 2, 0 };
    tx_frame(b, 3);
}

static void send_read(const uint8_t *data, uint8_t n) {
    uint8_t b[40];
    if (n > 32) n = 32;
    b[0] = my_id;
    b[1] = (uint8_t)(n + 2);
    b[2] = 0;
    for (uint8_t i = 0; i < n; ++i) b[3 + i] = data[i];
    tx_frame(b, (uint8_t)(3 + n));
}

static void motor_write(uint8_t duty, uint8_t dir_up) {
    if (duty == 0) { OCR1A = 0; return; }
    uint8_t phase = dir_up ^ dir_invert;
    if (phase) PORTD &= ~(1 << PD6);
    else       PORTD |=  (1 << PD6);
    OCR1A = duty;
}

static void apply_settings(void) {
    uint16_t mt = get16(R_MAX_TORQUE);
    if (mt > 1000) mt = 1000;
    max_pwm = (uint8_t)((mt * 255UL) / 1000UL);
    if (mt == 1000) max_pwm = 255;

    uint8_t p = regs[R_P];
    uint16_t kp = (uint16_t)p * 5;
    if (kp == 0) kp = 1;
    if (kp > 255) kp = 255;
    kp_gain = (uint8_t)kp;

    uint16_t kd = (uint16_t)regs[R_D] * 17;
    if (kd > 255) kd = 255;
    kd_gain = (uint8_t)kd;
    ki_gain = regs[R_I];

    min_pwm = regs[R_START_FORCE] ? regs[R_START_FORCE] : 22;
    if (min_pwm > max_pwm) min_pwm = max_pwm;

    dead_cw = regs[R_CW_DEAD] > 20 ? 20 : regs[R_CW_DEAD];
    dead_ccw = regs[R_CCW_DEAD] > 20 ? 20 : regs[R_CCW_DEAD];
    dir_invert = regs[R_DIR] ? 1 : 0;
    torque_enable = regs[R_TORQUE] ? 1 : 0;
    response_en = regs[R_RESPONSE] ? 1 : 0;
    mode_pos = regs[R_MODE];
}

static void position_step(void) {
    uint16_t gp = get16(R_GOAL_POS);
    uint16_t lo = get16(R_MIN_ANGLE), hi = get16(R_MAX_ANGLE);
    if (lo > hi) { uint16_t t = lo; lo = hi; hi = t; }
    if (gp < lo) gp = lo;
    if (gp > hi) gp = hi;
    uint16_t goal10 = (uint16_t)(gp >> 2);
    uint16_t sp = get16(R_GOAL_SPEED);

    if (sp) {
        uint16_t step_fx = (uint16_t)(sp / 14);
        if (step_fx < 1) step_fx = 1;
        step_fx = (uint16_t)(step_fx * step_ticks);
        int32_t tgt = (int32_t)goal10 << 8;
        if (goal_fx < tgt) { goal_fx += step_fx; if (goal_fx > tgt) goal_fx = tgt; }
        else if (goal_fx > tgt) { goal_fx -= step_fx; if (goal_fx < tgt) goal_fx = tgt; }
    } else {
        goal_fx = (int32_t)goal10 << 8;
    }

    int16_t geff = (int16_t)(goal_fx >> 8);
    int16_t err = geff - (int16_t)pos10;
    int16_t ae = (err < 0) ? -err : err;
    int16_t av = (v4 < 0) ? -v4 : v4;
    int16_t db = (err >= 0) ? dead_cw : dead_ccw;
    uint8_t duty = 0;
    uint8_t dir_up = (err >= 0);

    if (!settled && ae <= db) settled = 1;
    if (settled && ae > (int16_t)(db * 2U)) settled = 0;

    if (settled) {
        duty = 0;
        integ = 0;
    } else if (ae > db) {
        uint8_t braking = ((err > 0 && v4 < 0) || (err < 0 && v4 > 0)) && av > 0;
        if (braking) {
            uint32_t d = ((uint32_t)av * kd_gain) >> 2;
            if (d < min_pwm) d = min_pwm;
            if (d > max_pwm) d = max_pwm;
            duty = (uint8_t)d;
            dir_up = (v4 < 0);
        } else {
            uint16_t aec = (ae > 255) ? 255 : (uint16_t)ae;
            uint32_t d = ((uint32_t)aec * kp_gain) >> 4;
            if (ki_gain) {
                integ += err;
                if (integ > 8000) integ = 8000;
                if (integ < -8000) integ = -8000;
                d += (uint32_t)((integ * (int32_t)ki_gain) >> 9);
            }
            if (d < min_pwm) d = min_pwm;
            if (d > max_pwm) d = max_pwm;
            duty = (uint8_t)d;
        }
    } else if (((err > 0 && v4 < 0) || (err < 0 && v4 > 0)) && av > 0) {
        uint32_t d = ((uint32_t)av * kd_gain) >> 2;
        if (d < min_pwm) d = min_pwm;
        if (d > max_pwm) d = max_pwm;
        duty = (uint8_t)d;
        dir_up = (v4 < 0);
    }

    if (duty >= 180) {
        int16_t dp2 = (int16_t)pos10 - stall_pos;
        if (dp2 <= 1 && dp2 >= -1) { if (stall_ticks < 2000) stall_ticks++; }
        else { stall_pos = (int16_t)pos10; stall_ticks = 0; }
        if (stall_ticks > 400) { duty = 0; fw_fault |= 0x02; regs[R_COLLISION] |= 0x01; }
    } else {
        stall_ticks = 0;
        stall_pos = (int16_t)pos10;
        fw_fault &= (uint8_t)~0x02;
        regs[R_COLLISION] &= (uint8_t)~0x01;
    }

    motor_write(duty, dir_up);
    int16_t load = (int16_t)((dir_up ^ dir_invert) ? duty : -duty);
    set16(R_PRESENT_LOAD, (uint16_t)load);
}

static void wheel_step(void) {
    int16_t cmd = (int16_t)get16(R_GOAL_POS) - 2048;   // 2048 = 停
    int16_t tv = (int16_t)(cmd * 2);                    // counts/s
    int16_t vm = (int16_t)(v4 * 900);
    int16_t ev = tv - vm;

    wheel_integ += ev;
    if (wheel_integ > 20000) wheel_integ = 20000;
    if (wheel_integ < -20000) wheel_integ = -20000;
    if (tv == 0) { wheel_integ = 0; }

    int32_t u = (tv / 16) + (ev / 32) + (wheel_integ / 256);
    uint8_t dir_up = (u >= 0);
    int32_t a = (u >= 0) ? u : -u;
    if (a > max_pwm) a = max_pwm;
    if (tv == 0 && vm == 0) a = 0;
    motor_write((uint8_t)a, dir_up);
    int16_t load = (int16_t)((dir_up ^ dir_invert) ? a : -a);
    set16(R_PRESENT_LOAD, (uint16_t)load);
}

static void torque_step(void) {
    int16_t cmd = (int16_t)get16(R_GOAL_POS);           // ±1000
    if (cmd > 1000) cmd = 1000;
    if (cmd < -1000) cmd = -1000;
    int32_t d = ((int32_t)cmd * max_pwm) / 1000;
    uint8_t dir_up = (d >= 0);
    int32_t a = (d >= 0) ? d : -d;
    if (a > max_pwm) a = max_pwm;
    motor_write((uint8_t)a, dir_up);
    int16_t load = (int16_t)((dir_up ^ dir_invert) ? a : -a);
    set16(R_PRESENT_LOAD, (uint16_t)load);
}

static void control_step(void) {
    if (!torque_enable) {
        OCR1A = 0;
        set16(R_PRESENT_LOAD, 0);
        return;
    }
    if (mode_pos == 1) { wheel_step(); return; }
    if (mode_pos == 3) { torque_step(); return; }
    position_step();
}

static void control_tick(void) {
    static uint16_t last_tick = 0;
    uint16_t dt = (uint16_t)(tick_count - last_tick);
    last_tick = tick_count;
    if (dt == 0) dt = 1;
    if (dt > 20) dt = 20;
    step_ticks = (uint8_t)dt;

    int16_t prev = pos_hist[hist_i];
    pos_hist[hist_i] = (int16_t)pos10;
    hist_i = (uint8_t)((hist_i + 1) & 3);
    v4 = (int16_t)pos10 - prev;

    control_step();

    set16(R_PRESENT_POS, (uint16_t)(pos10 << 2));
    set16(R_PRESENT_SPEED, (uint16_t)(int16_t)(v4 * 900));
    set16(R_DUTY_OUT, (uint16_t)OCR1A);
    set16(R_CURRENT, 0);
    set16(R_CURRENT_MIRROR, 0);
    set16(R_CURRENT_EST, 0);
    set16(R_CURRENT_RAW, 0);
    regs[R_MOVING] = (OCR1A != 0) ? 1 : 0;
    regs[R_COLL_MIRROR] = regs[R_COLLISION];
    if (++tick_div >= 400) {
        tick_div = 0;
        regs[R_VOLTAGE] = 74;
        regs[R_TEMP] = 25;
    }
}

ISR(TIMER0_OVF_vect) {
    tick_count++;
    if (adc_busy) {
        uint16_t v = ADC;
        adc_busy = 0;
        uint16_t m;
        if ((med_a <= med_b && med_b <= v) || (v <= med_b && med_b <= med_a)) m = med_b;
        else if ((med_b <= med_a && med_a <= v) || (v <= med_a && med_a <= med_b)) m = med_a;
        else m = v;
        med_a = med_b; med_b = v;
        if (m > pos10 + 200 || m + 200 < pos10) m = pos10;
        int16_t dp = (int16_t)m - (int16_t)pos10;
        pos10 = (uint16_t)((int16_t)pos10 + (dp >> 2));
    }
    ADCSRA |= (1 << ADSC);
    adc_busy = 1;
    tick_flag = 1;
}

ISR(USART_RXC_vect) {
    uint8_t b = UDR;
    uint8_t n = (uint8_t)((rq_head + 1) & 127);
    if (n != rq_tail) { rxq[rq_head] = b; rq_head = n; }
}

static void poll_rx(void) {
    while (rq_tail != rq_head) {
        uint8_t b = rxq[rq_tail];
        rq_tail = (uint8_t)((rq_tail + 1) & 127);
        last_rx_tick = tick_count;
        if (rxlen == 0) { if (b == 0xFF) rxbuf[rxlen++] = b; continue; }
        if (rxlen == 1) { if (b == 0xFF) rxbuf[rxlen++] = b; else rxlen = 0; continue; }
        if (rxlen < sizeof(rxbuf)) rxbuf[rxlen++] = b;
        if (rxlen >= 4) {
            uint8_t len = rxbuf[3];
            if (len < 2) { rxlen = 0; continue; }
            uint16_t total = (uint16_t)len + 4;
            if (total > sizeof(rxbuf)) { rxlen = 0; continue; }
            if (rxlen >= total) {
                if (checksum((const uint8_t *)&rxbuf[2], (uint8_t)(len + 1)) == rxbuf[total - 1]) {
                    if (!frame_busy) {
                        for (uint16_t i = 0; i < total; ++i) frame[i] = rxbuf[i];
                        frame_ready = 1;
                    }
                }
                rxlen = 0;
            }
        }
    }
}

static void save_settings(void) {
    eeprom_update_byte((uint8_t *)EE_ID, my_id);
    eeprom_update_byte((uint8_t *)EE_P, regs[R_P]);
    eeprom_update_byte((uint8_t *)EE_D, regs[R_D]);
    eeprom_update_byte((uint8_t *)EE_I, regs[R_I]);
    eeprom_update_byte((uint8_t *)EE_FORCE, regs[R_START_FORCE]);
    eeprom_update_byte((uint8_t *)EE_CWDB, regs[R_CW_DEAD]);
    eeprom_update_byte((uint8_t *)EE_CCWDB, regs[R_CCW_DEAD]);
    eeprom_update_byte((uint8_t *)EE_DIR, regs[R_DIR]);
    uint16_t mt = get16(R_MAX_TORQUE);
    eeprom_update_byte((uint8_t *)EE_TQH, (uint8_t)(mt >> 8));
    eeprom_update_byte((uint8_t *)EE_TQL, (uint8_t)(mt & 0xFF));
    eeprom_update_byte((uint8_t *)EE_MAGIC, EE_MAGIC_VAL);
}

static uint8_t is_config_addr(uint8_t a) {
    return (a >= 5 && a <= 29) || (a >= 71 && a <= 94) || (a >= 104 && a <= 127);
}

static uint8_t overlaps(uint8_t addr, uint8_t plen, uint8_t a) {
    return addr <= a && (uint8_t)(addr + plen - 1) >= a;
}

static void handle_frame(void) {
    if (!frame_ready) return;
    frame_ready = 0;
    frame_busy = 1;
    uint8_t id = frame[2];
    uint8_t len = frame[3];
    uint8_t instr = frame[4];
    uint8_t plen = (uint8_t)(len - 2);
    uint8_t *p = &frame[5];

    if (id != my_id && id != 0xFE) { frame_busy = 0; return; }

    if (instr == 0x84) {
        if (plen >= 1 && p[0] == 0x55) {
            OCR1A = 0; cli();
            asm volatile("ldi r30, %0\n\tldi r31, %1\n\tijmp" :: "M"(BOOT_ADDR_L), "M"(BOOT_ADDR_H));
        }
        frame_busy = 0; return;
    }
    if (instr == INSTR_PING) {
        if (id != 0xFE) send_ack();
        frame_busy = 0; return;
    }
    if (instr == INSTR_READ) {
        if (plen >= 2 && id != 0xFE) {
            uint8_t addr = p[0], n = p[1];
            uint8_t out[32];
            if (n > sizeof(out)) n = sizeof(out);
            uint8_t sreg = SREG; cli();
            for (uint8_t i = 0; i < n; ++i) {
                uint8_t a = (uint8_t)(addr + i);
                out[i] = (a < REGN) ? regs[a] : 0;
            }
            SREG = sreg;
            send_read(out, n);
        }
        frame_busy = 0; return;
    }
    if (instr == INSTR_WRITE) {
        if (plen >= 1 && id != 0xFE) {
            uint8_t addr = p[0];
            uint8_t locked = (regs[R_LOCK] && addr != R_LOCK && is_config_addr(addr));
            if (!locked) {
                for (uint8_t i = 1; i < plen; ++i) {
                    uint8_t a = (uint8_t)(addr + i - 1);
                    if (a < REGN) regs[a] = p[i];
                }
                if (addr == R_ID && plen >= 2 && regs[R_ID] > 0 && regs[R_ID] <= 253) {
                    my_id = regs[R_ID];
                    eeprom_update_byte((uint8_t *)EE_ID, my_id);
                }
                if (overlaps(addr, plen, R_RESPONSE) || overlaps(addr, plen, R_MAX_TORQUE) ||
                    overlaps(addr, plen, R_P) || overlaps(addr, plen, R_D) ||
                    overlaps(addr, plen, R_I) || overlaps(addr, plen, R_START_FORCE) ||
                    overlaps(addr, plen, R_CW_DEAD) || overlaps(addr, plen, R_CCW_DEAD) ||
                    overlaps(addr, plen, R_DIR) || overlaps(addr, plen, R_MODE) ||
                    overlaps(addr, plen, R_TORQUE) || overlaps(addr, plen, R_LOCK))
                    apply_settings();
                if (addr <= R_SAVE && (uint8_t)(addr + plen) > R_SAVE && regs[R_SAVE] == 0xA5)
                    save_settings();
            }
            if (response_en) send_ack();
        }
        frame_busy = 0; return;
    }
    if (instr == INSTR_SYNC_WRITE) {
        if (plen >= 2) {
            uint8_t addr = p[0], item = p[1];
            if (item) {
                uint8_t n = (uint8_t)((plen - 2) / (item + 1));
                for (uint8_t k = 0; k < n; ++k) {
                    uint8_t sid = p[2 + k * (item + 1)];
                    if (sid == my_id) {
                        for (uint8_t j = 0; j < item; ++j) {
                            uint8_t a = (uint8_t)(addr + j);
                            if (a < REGN) regs[a] = p[3 + k * (item + 1) + j];
                        }
                    }
                }
                apply_settings();
            }
        }
        frame_busy = 0; return;
    }
    frame_busy = 0;
}

int main(void) {
    DDRB = (1 << PB1);
    PORTB = (1 << PB0);
    DDRC = 0;
    DDRD = (1 << PD1) | (1 << PD2) | (1 << PD3) | (1 << PD5) | (1 << PD6) | (1 << PD7);
    PORTD = (1 << PD2) | (1 << PD5) | (1 << PD7);

    TCCR1A = (1 << COM1A1) | (1 << WGM10);
    TCCR1B = (1 << WGM12) | (1 << CS11);
    OCR1A = 0;

    TCCR0 = (1 << CS01) | (1 << CS00);   // /64 = 900.9Hz（ATmega8 没有 /32）
    TIMSK |= (1 << TOIE0);

    ADMUX = (1 << REFS0) | 2;
    ADCSRA = (1 << ADEN) | (1 << ADPS2) | (1 << ADPS1) | (1 << ADPS0);  // /128

    uart_init();

    memset((void *)regs, 0, sizeof(regs));

    uint8_t eid = eeprom_read_byte((const uint8_t *)EE_ID);
    if (eid == 0xFF || eid == 0 || eid > 240) eid = MY_ID_DEFAULT;
    my_id = eid;

    regs[R_VERSION_L] = FW_VER_MAJOR;
    regs[R_VERSION_H] = FW_VER_MINOR;
    regs[R_ID] = my_id;
    regs[R_BAUD] = 4;                 // 4 = 自定义 921600
    regs[R_RESPONSE] = 1;
    set16(R_MIN_ANGLE, 24);
    set16(R_MAX_ANGLE, 4080);
    set16(R_MAX_TORQUE, 1000);
    regs[R_P] = 20;
    regs[R_D] = 8;
    regs[R_I] = 0;
    regs[R_START_FORCE] = 0;
    regs[R_CW_DEAD] = 2;
    regs[R_CCW_DEAD] = 2;
    regs[R_DIR] = 0;
    regs[R_MODE] = 0;
    regs[R_TORQUE] = 1;
    regs[R_LOCK] = 1;
    set16(R_POWERON_GOAL, 0xFFFF);
    regs[R_BUS_MODE] = 1;
    regs[R_PWM_FREQ] = 0;

    if (eeprom_read_byte((const uint8_t *)EE_MAGIC) == EE_MAGIC_VAL) {
        uint8_t v;
        v = eeprom_read_byte((const uint8_t *)EE_P);       if (v) regs[R_P] = v;
        v = eeprom_read_byte((const uint8_t *)EE_D);       if (v) regs[R_D] = v;
        regs[R_I] = eeprom_read_byte((const uint8_t *)EE_I);
        regs[R_START_FORCE] = eeprom_read_byte((const uint8_t *)EE_FORCE);
        v = eeprom_read_byte((const uint8_t *)EE_CWDB);    if (v) regs[R_CW_DEAD] = v;
        v = eeprom_read_byte((const uint8_t *)EE_CCWDB);   if (v) regs[R_CCW_DEAD] = v;
        regs[R_DIR] = eeprom_read_byte((const uint8_t *)EE_DIR);
        uint16_t mt = ((uint16_t)eeprom_read_byte((const uint8_t *)EE_TQH) << 8) |
                      eeprom_read_byte((const uint8_t *)EE_TQL);
        if (mt) set16(R_MAX_TORQUE, mt);
    }

    apply_settings();

    for (uint8_t i = 0; i < 8; ++i) {
        ADCSRA |= (1 << ADSC);
        while (ADCSRA & (1 << ADSC)) { }
        pos10 = ADC;
    }
    for (uint8_t i = 0; i < 4; ++i) pos_hist[i] = (int16_t)pos10;
    set16(R_PRESENT_POS, (uint16_t)(pos10 << 2));
    set16(R_PRESENT_LOAD, 0);

    uint16_t pg = get16(R_POWERON_GOAL);
    set16(R_GOAL_POS, (pg != 0xFFFF) ? pg : get16(R_PRESENT_POS));
    goal_fx = (int32_t)pos10 << 8;

    sei();
    while (1) {
        poll_rx();
        if (rxlen && (uint16_t)(tick_count - last_rx_tick) > 40) rxlen = 0;
        if (tick_flag) { tick_flag = 0; control_tick(); }
        handle_frame();
    }
}
