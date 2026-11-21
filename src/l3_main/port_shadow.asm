; B125: A/flags・汎用レジスタ・IFFを保持。main/Nの同一番地へ置く。
    ORG 0x08
PORT31_WRITE:
    PUSH AF
    LD A,I
    DI
    JP PO,port31_disabled
    POP AF
    LD (MM_GAME_WA_E6C2),A
    OUT (0x31),A
    EI
    RET
port31_disabled:
    POP AF
    LD (MM_GAME_WA_E6C2),A
    OUT (0x31),A
    RET
    ORG 0x20
PORT40_WRITE:
    PUSH AF
    LD A,I
    DI
    JP PO,port40_disabled
    POP AF
    LD (MM_GAME_WA_E6C1),A
    OUT (0x40),A
    EI
    RET
port40_disabled:
    POP AF
    LD (MM_GAME_WA_E6C1),A
    OUT (0x40),A
    RET
    DS 0x38-$
