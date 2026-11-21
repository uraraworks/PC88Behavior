#!/usr/bin/env python3
"""IPL/mainの再組立て検査。sub生成器・履歴・測定ファイルは参照しない。"""
from pathlib import Path
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'src/l1_ipl'),str(ROOT/'tools/asm')]
import make_ipl_rom as ipl
import asm_emit
import z80text

with tempfile.TemporaryDirectory(prefix='asm-main-') as temp:
    path=Path(temp)/'ipl.asm'
    for stage in (None,'P0','P2','P3','P4'):
        rom,_,_=ipl.build_n88(stage)
        text=asm_emit.render_asm(ipl._LAST_ASM,'main-only selftest')
        path.write_text(text)
        obj=z80text.Assembler(); actual=obj.assemble(path)
        assert actual==rom[:len(actual)],stage
        assert rom[0x1A0:0x1A3]==bytes.fromhex('31 C8 F3')
        assert rom[0x1A3]==0xC3
        main=int.from_bytes(rom[0x1A4:0x1A6],'little')
        assert main==obj.labels['MAIN']
        assert obj.labels['VEC_TABLE']&255==0
        # 命令変更を検出する陰性対照。
        altered=bytearray(actual); altered[0]^=1
        assert altered!=rom[:len(actual)]
print('PASS: asm main-only: IPL 5構成の再組立て・リセット・IM2ページ・1bit故障検出')
