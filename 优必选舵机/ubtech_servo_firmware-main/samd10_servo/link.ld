/* app（v6.12 起）：搬到 0x0C00，前面 3KB 留给 bootloader。
 *   bootloader 复位后设 VTOR=0x0C00 再跳进来，所以这里的向量表就是运行期的向量表。
 *   上限 0x3300 = 0x3F00-0x0C00：参数区（0x3F00）必须留在 app 之外，
 *   app 长过 0x3F00 会被链接器直接拦下来（不会静默盖掉参数区）。
 *   16KB Flash = boot 3KB + app 12.75KB + 参数区 256B。
 *   （v6.11 及以前是 boot 2KB + app@0x0800；2026-10-07 为 bootloader 的
 *    中断接收扩到 3KB —— 4KB 会把 app 挤爆，3KB 刚好两边都有余量。） */
ENTRY(Reset_Handler)

MEMORY
{
  FLASH (rx) : ORIGIN = 0x00000C00, LENGTH = 0x3300
  RAM  (rwx) : ORIGIN = 0x20000000, LENGTH = 4K
}

_estack = ORIGIN(RAM) + LENGTH(RAM);

SECTIONS
{
  .text : {
    KEEP(*(.vectors))
    *(.text*)
    *(.rodata*)
    /* ★ 必须对齐：.data 的装载地址紧跟 .text，Cortex-M0+ 不支持非对齐访问，
     *   不对齐时 data_bss_init() 会非对齐读 Flash ⇒ 一开机 HardFault
     *   （详见 releases/v6.00_lowratio/阶段B_v6.00_结果.md 第 11 条）。 */
    . = ALIGN(4);
  } > FLASH

  .data : {
    _sdata = .;
    *(.data*)
    _edata = .;
  } > RAM AT> FLASH
  _sidata = LOADADDR(.data);

  .bss (NOLOAD) : {
    _sbss = .;
    *(.bss*) *(COMMON)
    _ebss = .;
  } > RAM

  .testdata 0x20000800 (NOLOAD) : {
    KEEP(*(.testdata))
    . = ALIGN(4);
  } > RAM
}
