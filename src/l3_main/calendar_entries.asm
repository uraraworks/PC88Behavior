; B124: 時計のハード仕様が不足するため、I/Oを行わない暫定入口。
ENTRY_4047:
    XOR A
    LD HL,0xF00D
    LD B,6
_entry_4047_clear:
    LD (HL),A
    INC HL
    DJNZ _entry_4047_clear
    LD DE,0x0026
    LD C,2
    LD A,0x10
    AND A
    LD A,0x0B
    EI
    RET

ENTRY_71D9:
    LD D,0
    LD BC,0x0002
    LD HL,0x0110
    PUSH HL
    POP AF
    LD HL,0xF013
    EI
    RET

; 切替可能な制御ブロックも空にする。マスクと輪のアドレスは保持。
ENTRY_35D9:
    LD HL,(MM_GAME_WA_E6CB)
    LD A,H
    OR L
    JR Z,_entry_35d9_fixed
    XOR A
    LD (HL),A
    INC HL
    LD (HL),A
    INC HL
    LD (HL),A
_entry_35d9_fixed:
    XOR A
    LD HL,MM_GAME_WA_EFCD
    LD B,6
_entry_35d9_loop:
    LD (HL),A
    INC HL
    DJNZ _entry_35d9_loop
    LD BC,0
    LD DE,0xEFD9
    LD HL,MM_GAME_WA_EFD2
    LD A,0x1F
    RET
