// Minimal SCS bootloader for the cheap xaobao ATmega8 servo.
// Lives at 0x1C00..0x1FFF. The app enters it with:
//   FF FF ID 03 84 55 CHK
// Bootloader commands (SCS frames):
//   0x84             hello/ack
//   0x85 55 AA       erase app pages 0x0000..0x1BFF
//   0x86 addr_hi addr_lo + 64 bytes   write one page
//   0x87 addr_hi addr_lo + 64 bytes   verify one page
//   0x88 55          jump to app 0x0000
//   0x89             info -> "M8"

#include <avr/io.h>
#include <avr/interrupt.h>
#include <avr/boot.h>
#include <avr/eeprom.h>
#include <avr/pgmspace.h>
#include <util/delay.h>
#include <stdint.h>

#ifndef F_CPU
#define F_CPU 14745600UL
#endif

#define BAUDRATE 921600UL
#define UBRR_VAL ((F_CPU + 4UL * BAUDRATE) / (8UL * BAUDRATE) - 1)
#define APP_END 0x1C00

static uint8_t my_id;
static uint8_t buf[80];

static uint8_t checksum(const uint8_t *p, uint8_t n) {
    uint8_t s = 0;
    while (n--) s += *p++;
    return (uint8_t)~s;
}

static void uart_init(void) {
    UBRRH = (uint8_t)(UBRR_VAL >> 8);
    UBRRL = (uint8_t)UBRR_VAL;
    UCSRA = (1 << U2X);
    UCSRC = (1 << URSEL) | (1 << UCSZ1) | (1 << UCSZ0);
    UCSRB = (1 << RXEN) | (1 << TXEN);
}

static uint8_t getb(void) {
    while (!(UCSRA & (1 << RXC))) { }
    return UDR;
}

static void tx_byte(uint8_t b) {
    while (!(UCSRA & (1 << UDRE))) { }
    UDR = b;
}

static void tx_frame(const uint8_t *body, uint8_t n) {
    PORTD &= ~(1 << PD2);
    PORTD |= (1 << PD3);
    _delay_us(50);
    tx_byte(0xFF);
    tx_byte(0xFF);
    for (uint8_t i = 0; i < n; ++i) tx_byte(body[i]);
    tx_byte(checksum(body, n));
    while (!(UCSRA & (1 << TXC))) { }
    UCSRA |= (1 << TXC);
    _delay_us(200);
    PORTD |= (1 << PD2);
    PORTD &= ~(1 << PD3);
}

static void send_status(uint8_t err) {
    uint8_t b[3] = { my_id, 2, err };
    tx_frame(b, 3);
}

static void send_read(const uint8_t *data, uint8_t n) {
    uint8_t b[24];
    if (n > 20) n = 20;
    b[0] = my_id;
    b[1] = (uint8_t)(n + 2);
    b[2] = 0;
    for (uint8_t i = 0; i < n; ++i) b[3 + i] = data[i];
    tx_frame(b, (uint8_t)(3 + n));
}

static void flash_page(uint16_t addr, const uint8_t *data) {
    boot_page_erase(addr);
    boot_spm_busy_wait();
    for (uint8_t i = 0; i < 32; ++i) {
        uint16_t w = (uint16_t)data[2 * i] | ((uint16_t)data[2 * i + 1] << 8);
        boot_page_fill(addr + 2 * i, w);
    }
    boot_page_write(addr);
    boot_spm_busy_wait();
    boot_rww_enable();
}

static void erase_app(void) {
    for (uint16_t a = 0; a < APP_END; a += 64) {
        boot_page_erase(a);
        boot_spm_busy_wait();
    }
    boot_rww_enable();
}

int main(void) {
    cli();
    UCSRB &= ~(1 << RXCIE);

    DDRB = (1 << PB1);
    PORTB = (1 << PB0);
    DDRC = 0;
    DDRD = (1 << PD1) | (1 << PD2) | (1 << PD3) | (1 << PD5) | (1 << PD6) | (1 << PD7);
    PORTD = (1 << PD2) | (1 << PD5) | (1 << PD7);

    uart_init();

    uint8_t eid = eeprom_read_byte((const uint8_t *)0);
    my_id = (eid == 0xFF || eid == 0 || eid > 240) ? 1 : eid;

    while (1) {
        while (getb() != 0xFF) { }
        while (getb() != 0xFF) { }
        uint8_t id = getb();
        uint8_t len = getb();
        if (len < 2 || len > 76) continue;
        buf[0] = id;
        buf[1] = len;
        for (uint8_t i = 0; i < len; ++i) buf[2 + i] = getb();
        if (checksum(buf, (uint8_t)(len + 1)) != buf[2 + len - 1]) continue;
        if (id != my_id && id != 0xFE) continue;

        uint8_t instr = buf[2];
        uint8_t *p = &buf[3];
        uint8_t plen = (uint8_t)(len - 2);

        switch (instr) {
        case 0x84:
            send_status(0);
            break;
        case 0x85:
            if (plen >= 2 && p[0] == 0x55 && p[1] == 0xAA) {
                erase_app();
                send_status(0);
            } else {
                send_status(1);
            }
            break;
        case 0x86: {
            if (plen < 66) { send_status(1); break; }
            uint16_t addr = ((uint16_t)p[0] << 8) | p[1];
            if (addr >= APP_END || (addr & 63)) { send_status(1); break; }
            flash_page(addr, &p[2]);
            send_status(0);
            break;
        }
        case 0x87: {
            if (plen < 66) { send_status(1); break; }
            uint16_t addr = ((uint16_t)p[0] << 8) | p[1];
            if (addr >= APP_END) { send_status(1); break; }
            uint8_t ok = 1;
            for (uint8_t i = 0; i < 64; ++i) {
                if (pgm_read_byte(addr + i) != p[2 + i]) { ok = 0; break; }
            }
            send_status(ok ? 0 : 1);
            break;
        }
        case 0x88:
            if (plen >= 1 && p[0] == 0x55) {
                asm volatile("ldi r30, 0x00\n\t"
                             "ldi r31, 0x00\n\t"
                             "ijmp");
            }
            break;
        case 0x89: {
            uint8_t info[2] = { 'M', '8' };
            send_read(info, 2);
            break;
        }
        default:
            send_status(1);
            break;
        }
    }
}
