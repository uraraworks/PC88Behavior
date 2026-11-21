; 003B〜0065の既存の空き。PAINTバンクの容量を保つ。
    ORG 0x3B
MAIN_PA_MAPV:                        ; 仮想C000〜FE7F→固定域4つと空きヒープ
    LD A,H
    CP 0C4h
    LD DE,MM_PA_BITMAP_LOW-MM_GVRAM_BASE
    JR C,pt_mapped
    CP MM_PA_VIDEO_TAIL>>8
    LD DE,MM_PA_BITMAP_TEMP-MM_PA_VIDEO_SECOND
    JR C,pt_middle
    CP 0CCh
    LD DE,MM_PA_BITMAP_TAIL-MM_PA_VIDEO_TAIL
    JR C,pt_mapped
    LD DE,(MM_PA_MAP)
pt_mapped:
    ADD HL,DE
    RET

; E6C1以降の一時ビットだけ3B先へ送る（末尾はED02）。
pt_middle:
    CP MM_PA_VIDEO_SECOND>>8
    JR NZ,pt_skip_shadow
    LD A,L
    CP MM_PAINT_BITMAP_TEMP_SIZE
    JR C,pt_mapped
pt_skip_shadow:
    INC DE
    INC DE
    INC DE
    JR pt_mapped

    DS 0x66-$
