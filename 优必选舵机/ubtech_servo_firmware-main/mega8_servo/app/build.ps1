# 编译 ATmega8 舵机固件（Windows）
# 需要 Arduino AVR 工具链：%LOCALAPPDATA%\Arduino15\packages\arduino\tools\avr-gcc\*\bin
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

$gccDir = Get-ChildItem "$env:LOCALAPPDATA\Arduino15\packages\arduino\tools\avr-gcc" -Directory |
    Sort-Object Name -Descending | Select-Object -First 1
if (-not $gccDir) { throw "找不到 avr-gcc，请先装 Arduino AVR Boards" }
$bin = Join-Path $gccDir.FullName "bin"

& "$bin\avr-gcc.exe" -mmcu=atmega8 -DF_CPU=14745600UL -Os -Wall -Wextra `
    -o "$here\mega8_scs.elf" "$here\mega8_scs.c"
if ($LASTEXITCODE -ne 0) { throw "编译失败" }

& "$bin\avr-objcopy.exe" -O ihex -R .eeprom "$here\mega8_scs.elf" "$here\mega8_scs.hex"
& "$bin\avr-size.exe" "$here\mega8_scs.elf"

Write-Host ""
Write-Host "生成: $here\mega8_scs.hex" -ForegroundColor Green
Write-Host "下一步: python tools\mega8_signal_upgrade.py --port COM3 --hex app\mega8_scs.hex"
