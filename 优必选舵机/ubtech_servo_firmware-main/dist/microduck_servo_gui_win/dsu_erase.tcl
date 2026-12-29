# 按项目日志 22.47.2 的步骤：DAP 直写 DSU CTRL_EXT 触发【整片擦除】，绕过 target 对象
#   （secured/unexamined 时 openocd 的 at91samd chip-erase 发不出去，只能这么打）
#   1) 0x41000000 <- 0x02   解 PAC1 写保护（secured 芯片上失败属正常）
#   2) 0x41002100 <- 0x10   DSU CTRL_EXT.CE = bit4  → 整片擦除
# 之后必须再跑 at91samd dsu_reset_deassert，否则内核被 DSU 按在复位里（TAR 粘在 0xE000EDF0）
init

proc wr {addr val} {
    if {[catch {m0.dap apreg 0 0x04 $addr}]} { return "TAR失败" }
    if {[catch {m0.dap apreg 0 0x0C $val}]}  { return "DRW失败" }
    return "OK"
}
proc rd {addr} {
    if {[catch {m0.dap apreg 0 0x04 $addr}]} { return "TAR失败" }
    if {[catch {set v [m0.dap apreg 0 0x0C]}]} { return "读失败" }
    return $v
}

echo "APID          = [m0.dap apid 0]"
echo "擦前 TAR      = [m0.dap apreg 0 0x04]"
echo "擦前 SRAM     = [rd 0x20000000]"
echo "擦前 FLASH    = [rd 0x00000000]"
echo "擦前 DID(外)  = [rd 0x41002108]"
echo "1) 解 PAC1    = [wr 0x41000000 0x00000002]"
echo "2) DSU CE     = [wr 0x41002100 0x00000010]"
sleep 800
echo "擦后 TAR      = [m0.dap apreg 0 0x04]"
echo "擦后 SRAM     = [rd 0x20000000]"
echo "擦后 FLASH    = [rd 0x00000000]"
echo DSU_ERASE_DONE
shutdown
