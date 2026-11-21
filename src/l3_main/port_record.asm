; OUT文の可変ポート。リセットスタブ後の既存の空きへ置く。
    ORG 0x1A6
PORT_RECORD_OUT:
    LD A,C
    CP 0x31
    JR Z,record_out_31
    CP 0x40
    JR Z,record_out_40
    CP 0x30
    LD A,E
    JR NZ,record_out_write
    LD (MM_SCR_P30),A
record_out_write:
    OUT (C),A
    RET
record_out_31:
    LD A,E
    LD (MM_SCR_P31),A
    RST MM_PORT31_WRITE
    RET
record_out_40:
    LD A,E
    RST MM_PORT40_WRITE
    RET
    DS 0x200-$
