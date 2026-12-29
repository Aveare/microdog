# 正确写 SAMD User Row：先用 EAR(0x05) 擦辅助行（否则页没擦，写只能把 1 清成 0），
# 再写 BOOTPROT=7（不保护）+ WDT 熔丝关闭 = 0xD8E0C8F7。
# 依据：项目日志 22.47.2 第 3/4 条。
init
at91samd dsu_reset_deassert
halt

echo "BEFORE      = [mdw 0x00804000 1]"
echo "NVM STATUS  = [mdw 0x41004018 1]"

echo "--- 1) EAR(0x05) 擦辅助行 ---"
mww 0x41004018 0x00000018
mww 0x4100401C 0x00402000
mww 0x41004000 0x0000A505
echo "EAR 后 STATUS = [mdw 0x41004018 1]"
echo "EAR 后 USER   = [mdw 0x00804000 1]"

echo "--- 2) 写干净的 User Row（BOOTPROT=7, WDT 关）---"
mww 0x41004018 0x00000018
mww 0x4100401C 0x00402000
mww 0x41004000 0x0000A544
mww 0x00804000 0xD8E0C8F7
mww 0x00804004 0xFFFFFFFF
mww 0x00804008 0xFFFFFFFF
mww 0x0080400C 0xFFFFFFFF
mww 0x00804010 0xFFFFFFFF
mww 0x00804014 0xFFFFFFFF
mww 0x00804018 0xFFFFFFFF
mww 0x0080401C 0xFFFFFFFF
mww 0x4100401C 0x00402000
mww 0x41004000 0x0000A506
echo "写后 USER   = [mdw 0x00804000 1]"
echo "写后 STATUS = [mdw 0x41004018 1]"
echo FIX2_DONE
shutdown
