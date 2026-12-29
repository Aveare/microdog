#include "mega8_fw.h"

// STM32F103 Blue Pill as a standalone AVR ISP programmer.
// Wiring to the Mega8 ISP header:
//   PB12 -> RST (pin 4)
//   PB13 -> SCK (pin 3)
//   PB14 -> MISO (pin 2)
//   PB15 -> MOSI (pin 1)
//   GND  -> GND (pin 6)
// Power the servo board separately (7.4 V) and common GND.

#define PIN_RST   PB12
#define PIN_SCK   PB13
#define PIN_MISO  PB14
#define PIN_MOSI  PB15
#define PIN_LED   PC13

volatile uint32_t g_status = 0;
volatile uint32_t g_fail_addr = 0;
volatile uint8_t  g_sig0 = 0, g_sig1 = 0, g_sig2 = 0;
volatile uint8_t  g_enter = 0;
volatile uint8_t  g_got = 0, g_want = 0;

static inline void isp_delay() {
  delayMicroseconds(10);
}

static uint8_t isp_xfer(uint8_t b) {
  uint8_t r = 0;
  for (int i = 7; i >= 0; --i) {
    digitalWrite(PIN_MOSI, (b >> i) & 1);
    isp_delay();
    digitalWrite(PIN_SCK, HIGH);
    isp_delay();
    r = (uint8_t)((r << 1) | (digitalRead(PIN_MISO) ? 1 : 0));
    digitalWrite(PIN_SCK, LOW);
    isp_delay();
  }
  return r;
}

static uint8_t isp_cmd(uint8_t a, uint8_t b, uint8_t c, uint8_t d) {
  isp_xfer(a);
  isp_xfer(b);
  isp_xfer(c);
  return isp_xfer(d);
}

static void isp_enter() {
  digitalWrite(PIN_RST, LOW);
  delay(20);
  isp_xfer(0xAC);
  isp_xfer(0x53);
  g_enter = isp_xfer(0x00);
  isp_xfer(0x00);
  delay(20);
}

static void isp_leave() {
  digitalWrite(PIN_RST, HIGH);
  delay(20);
}

static uint8_t isp_read_sig(uint8_t idx) {
  return isp_cmd(0x30, 0x00, idx, 0x00);
}

static void isp_chip_erase() {
  isp_cmd(0xAC, 0x80, 0x00, 0x00);
  delay(30);
}

static void isp_write_page(uint16_t byte_addr, const uint8_t *p) {
  uint16_t base_word = byte_addr >> 1;
  for (uint8_t w = 0; w < 32; ++w) {
    uint16_t wa = base_word + w;
    isp_cmd(0x40, (uint8_t)(wa >> 8), (uint8_t)wa, p[2 * w]);
    isp_cmd(0x48, (uint8_t)(wa >> 8), (uint8_t)wa, p[2 * w + 1]);
  }
  isp_cmd(0x4C, (uint8_t)(base_word >> 8), (uint8_t)base_word, 0x00);
  delay(6);
}

static uint8_t isp_read_flash(uint16_t addr) {
  uint16_t wa = addr >> 1;
  uint8_t lo = isp_cmd(0x20, (uint8_t)(wa >> 8), (uint8_t)wa, 0x00);
  uint8_t hi = isp_cmd(0x28, (uint8_t)(wa >> 8), (uint8_t)wa, 0x00);
  return (addr & 1) ? hi : lo;
}

void setup() {
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, HIGH);
  pinMode(PIN_RST, OUTPUT);
  digitalWrite(PIN_RST, HIGH);
  pinMode(PIN_SCK, OUTPUT);
  digitalWrite(PIN_SCK, LOW);
  pinMode(PIN_MOSI, OUTPUT);
  digitalWrite(PIN_MOSI, LOW);
  pinMode(PIN_MISO, INPUT);

  delay(150);
  isp_enter();
  g_sig0 = isp_read_sig(0);
  g_sig1 = isp_read_sig(1);
  g_sig2 = isp_read_sig(2);

  if (g_sig0 != 0x1E || g_sig1 != 0x93 || g_sig2 != 0x07) {
    g_status = 0xE0010000UL | ((uint32_t)g_sig0 << 8) | g_sig2;
    isp_leave();
    return;
  }

  isp_chip_erase();
  for (uint16_t addr = 0; addr < 8192; addr += 64) {
    isp_write_page(addr, &MEGA8_FW[addr]);
  }

  for (uint16_t addr = 0; addr < 8192; ++addr) {
    uint8_t got = isp_read_flash(addr);
    if (got != MEGA8_FW[addr]) {
      g_fail_addr = addr;
      g_got = got;
      g_want = MEGA8_FW[addr];
      g_status = 0xBAD00000UL;
      isp_leave();
      return;
    }
  }

  g_status = 0x600D0000UL;
  isp_leave();
}

void loop() {
  bool ok = (g_status == 0x600D0000UL);
  digitalWrite(PIN_LED, ok ? LOW : HIGH);
  delay(ok ? 500 : 100);
  digitalWrite(PIN_LED, HIGH);
  delay(ok ? 500 : 100);
}
