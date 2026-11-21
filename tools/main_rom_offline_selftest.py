#!/usr/bin/env python3
"""B122: main/拡張ROMだけを組み、ディスク・公式資料なしで境界を実行検査。"""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'tools/asm')]
import build_main_rom as build
import memmap
import z80text
from b2_make_boot_probe import Z80Mini
from ext_bank.make_ext_rom_banks import compose_bank_text
from memmap_selftest import check_map, check_sources
from check_ext_bank_layout import check_bank


class CPU(Z80Mini):
    """単体検査用。未対応命令は失敗。割込み・バンク機器は模擬しない。"""
    def __init__(self, rom):
        super().__init__(bytes(rom).ljust(65536, b'\0'))
        self.sp = 0xE500
        self.t = 0
        self.ins = 0xFF
        self.in_ports = []
        self.outs = []

    def flag(self, value):
        self.f = (value & 0xA8) | (0x40 if not value else 0) | (4 if value.bit_count()%2 == 0 else 0)

    def cond(self, i):
        return [not self.f&64, bool(self.f&64), not self.f&1, bool(self.f&1),
                not self.f&4, bool(self.f&4), not self.f&128, bool(self.f&128)][i]

    def get(self, i):
        return self.m[self.hl()] if i == 6 else self.reg_get(i)

    def put(self, i, v):
        if i == 6: self.wr(self.hl(), v)
        else: self.reg_set(i, v)

    def step(self):
        self.cur_pc = self.pc
        op = self.fetch()
        if op in (0, 0xF3, 0xFB):
            self.t += 4
            if op != 0: self.iff = int(op == 0xFB)
        elif 0x40 <= op < 0x80 and op != 0x76:
            self.put((op>>3)&7, self.get(op&7)); self.t += 7 if 6 in ((op>>3)&7,op&7) else 4
        elif op&0xC7 == 6:
            self.put((op>>3)&7, self.fetch()); self.t += 10 if (op>>3)&7 == 6 else 7
        elif op in (1,17,33,49):
            v=self.fetch16(); self.t += 10
            if op==49: self.sp=v
            else: [self.set_bc,self.set_de,self.set_hl][op>>4](v)
        elif op in (3,19,35,11,27,43):
            i=op>>4; [self.set_bc,self.set_de,self.set_hl][i]([self.bc,self.de,self.hl][i]()+(-1 if op&8 else 1)); self.t+=6
        elif op in (9,25,41,57):
            v=[self.bc(),self.de(),self.hl(),self.sp][op>>4]; old=self.hl(); self.set_hl(old+v)
            self.f=(self.f&0xC4)|(self.h&0x28)|(int(old+v>65535)); self.t+=11
        elif op&0xC6 == 4:
            i=(op>>3)&7; old=self.get(i); v=(old+(-1 if op&1 else 1))&255; carry=self.f&1
            self.flag(v); self.f=(self.f&~1)|carry; self.put(i,v); self.t+=11 if i==6 else 4
        elif op in (0x22,0x2A,0x32,0x3A):
            addr=self.fetch16(); self.t+=16 if op in (0x22,0x2A) else 13
            if op==0x22: self.wr(addr,self.l); self.wr(addr+1,self.h)
            elif op==0x2A: self.set_hl(self.m[addr]|self.m[addr+1]<<8)
            elif op==0x32: self.wr(addr,self.a)
            else: self.a=self.m[addr]
        elif op in (0x12,0x1A):
            if op==0x12: self.wr(self.de(),self.a)
            else: self.a=self.m[self.de()]
            self.t+=7
        elif 0x80 <= op < 0xA0:
            value=self.get(op&7); old=self.a; sub=bool(op&16)
            if sub: self.a=self._sub_flags(old,value)
            else:
                self.a=(old+value)&255; self.flag(self.a); self.f|=int(old+value>255)
            self.t+=7 if op&7==6 else 4
        elif 0xA0 <= op <= 0xBF or op in (0xE6,0xEE,0xF6,0xFE):
            v=self.fetch() if op>=0xC0 else self.get(op&7); kind=(op>>3)&3
            self.t+=7 if op>=0xC0 or op&7==6 else 4
            if kind==3: self._sub_flags(self.a,v)
            else:
                self.a=[self.a&v,self.a^v,self.a|v][kind]; self.flag(self.a)
                if kind==0: self.f|=16
        elif op in (0x37,0x3F):
            self.f=(self.f&0xC4)|(self.a&0x28)|(1 if op==0x37 else (self.f&1)^1); self.t+=4
        elif op==0xEB: v=self.hl(); self.set_hl(self.de()); self.set_de(v); self.t+=4
        elif op in (0xC5,0xD5,0xE5,0xF5): self.push16([self.bc,self.de,self.hl,self.af][(op>>4)&3]()); self.t+=11
        elif op in (0xC1,0xD1,0xE1,0xF1): [self.set_bc,self.set_de,self.set_hl,self.set_af][(op>>4)&3](self.pop16()); self.t+=10
        elif op==0xC9 or op&0xC7==0xC0:
            take=op==0xC9 or self.cond((op>>3)&7); self.t+=10 if op==0xC9 else 11 if take else 5
            if take: self.pc=self.pop16()
        elif op & 0xC7 == 0xC7:
            self.push16(self.pc); self.pc=op&0x38; self.t+=11
        elif op in (0xC3,0xCD) or op&0xC7==0xC2:
            dest=self.fetch16(); self.t+=17 if op==0xCD else 10
            if op==0xCD: self.push16(self.pc)
            if op in (0xC3,0xCD) or self.cond((op>>3)&7): self.pc=dest
        elif op in (0x18,0x20,0x28,0x30,0x38,0x10):
            off=self.fetch(); take=op==0x18 or op!=0x10 and self.cond((op>>3)&3)
            if op==0x10: self.b=(self.b-1)&255; take=bool(self.b)
            self.t+=(13 if take else 8) if op==0x10 else (12 if take else 7)
            if take: self.pc=(self.pc+(off if off<128 else off-256))&65535
        elif op in (0xDD,0xFD):
            reg='ix' if op==0xDD else 'iy'; sub=self.fetch()
            if sub==0x21: setattr(self,reg,self.fetch16()); self.t+=14
            elif sub==0xE5: self.push16(getattr(self,reg)); self.t+=15
            elif sub==0xE1: setattr(self,reg,self.pop16()); self.t+=14
            else: raise AssertionError((hex(self.cur_pc),hex(op),hex(sub)))
        elif op==0xCB:
            sub=self.fetch(); assert 0x40<=sub<0x80
            self.f=(self.f&1)|16|(0 if self.get(sub&7)&(1<<((sub>>3)&7)) else 64|4); self.t+=8
        elif op==0xED:
            sub=self.fetch()
            if sub==0x79: self.outs.append((self.c,self.a)); self.t+=12
            elif sub in (0x43,0x53):
                addr=self.fetch16(); value=self.bc() if sub==0x43 else self.de()
                self.wr(addr,value&255); self.wr(addr+1,value>>8); self.t+=20
            elif sub in (0x4B,0x5B):
                addr=self.fetch16(); value=self.m[addr]|self.m[addr+1]<<8
                (self.set_bc if sub==0x4B else self.set_de)(value); self.t+=20
            elif sub==0xA0:
                self.wr(self.de(),self.m[self.hl()]); self.set_hl(self.hl()+1); self.set_de(self.de()+1); self.set_bc(self.bc()-1); self.t+=16
            elif sub==0xB0:
                n=self.bc()
                for _ in range(n): self.wr(self.de(),self.m[self.hl()]); self.set_hl(self.hl()+1); self.set_de(self.de()+1)
                self.set_bc(0); self.f&=0xC1; self.t+=21*n-5
            elif sub==0x52:
                old=self.hl(); v=self.de()+(self.f&1); r=(old-v)&65535; self.set_hl(r)
                self.f=(64 if r==0 else 0)|(1 if old<v else 0)|2; self.t+=15
            elif sub==0x57:
                carry=self.f&1; self.a=self.i; self.flag(self.a); self.f=(self.f&~5)|carry|(4 if self.iff else 0); self.t+=9
            elif sub==0x47: self.i=self.a; self.t+=9
            else: raise AssertionError((hex(self.cur_pc),'ED',hex(sub)))
        elif op in (0xDB,0xD3):
            port=self.fetch(); self.t+=11
            if op==0xDB: self.in_ports.append(port); self.a=self.ins
            else: self.outs.append((port,self.a))
        else: raise AssertionError(f'未対応命令 {op:02X} at {self.cur_pc:04X}')

    def run_to(self, stop, limit=200000):
        for _ in range(limit):
            if self.pc==stop: return
            self.step()
        raise AssertionError(f'実行上限 pc={self.pc:04X}')

    def call(self, address, stop=0xFFFF):
        self.push16(stop); self.pc=address; self.run_to(stop)


def assemble(text, path):
    path.write_text(text); obj=z80text.Assembler(); obj.assemble(path); return obj


def bank_object(bank, labels, work):
    overrides={eq:labels[lab] for attr in dir(build) if attr.startswith('EXT_BANK') and attr.endswith('ADDR_LABELS')
               for eq,lab in getattr(build,attr).items() if lab in labels}
    return assemble(compose_bank_text(ROOT/f'src/ext_bank/bank{bank}.asm',overrides,labels['MBF_ADD']), work/f'bank{bank}.asm')


def b124_cases(rom):
    for iff in (0, 1):
        for af in (0, 0x19FF, 0xA681, 0xFFFF):
            for entry in (0x4047, 0x71D9):
                c=CPU(rom); c.iff=iff; c.set_af(af); c.set_bc(0xBEEF)
                c.set_de(0xAB78); c.set_hl(0x4321); c.ix=0x1357; c.iy=0x2468
                c.m[0xF00C:0xF014]=b'\xA5'*8
                c.call(entry)
                assert (c.af(),c.bc(),c.de(),c.hl()) == ((0x0B10,2,0x26,0xF013) if entry==0x4047 else (0x0110,2,0x78,0xF013))
                assert (c.ix,c.iy,c.sp,c.iff)==(0x1357,0x2468,0xE500,1)
                assert not c.outs and not c.in_ports
                assert c.m[0xF00C:0xF014] == (b'\xA5'+bytes(6)+b'\xA5' if entry==0x4047 else b'\xA5'*8)
            for pointer in (0,0xEFCD,0xE800):
                c=CPU(rom); c.iff=iff; c.set_af(af); c.ix=0x1357; c.iy=0x2468
                c.m[0xE6CB:0xE6CD]=pointer.to_bytes(2,'little')
                c.m[0xEFCC:0xEFD4]=b'\xA5'*8
                c.m[0xE7FF:0xE807]=b'\xA5'*8
                c.call(0x35D9)
                assert (c.a,c.bc(),c.de(),c.hl(),c.ix,c.iy,c.sp,c.iff)==(0x1F,0,0xEFD9,0xEFD2,0x1357,0x2468,0xE500,iff)
                assert c.m[0xEFCC:0xEFD4]==b'\xA5'+bytes(6)+b'\xA5', '35D9: 固定輪の範囲・隣接バイト'
                assert c.m[0xE7FF:0xE807]==(b'\xA5'+bytes(3)+b'\xA5'*4 if pointer==0xE800 else b'\xA5'*8), '35D9: 指定輪の範囲・隣接バイト'
                assert not c.outs and not c.in_ports
    print('PASS: B124 3入口・レジスタ・IFF・時計固定値・輪の消去')


def b124_fault_cases(rom, obj):
    # 入口の配置+1だけでなく、本体のクリア先/量を独立に壊す。
    start=obj.labels['ENTRY_35D9']; end=start+64
    for pattern, offset, value, reason in (
        (bytes.fromhex('21 CD EF 06 06'), 4, 7, '35D9: 固定輪の範囲・隣接バイト'),
        (bytes.fromhex('21 CD EF 06 06'), 1, 0xCE, '35D9: 固定輪の範囲・隣接バイト'),
    ):
        at=rom.index(pattern,start,end)+offset; broken=bytearray(rom); broken[at]=value
        try: b124_cases(broken)
        except AssertionError as exc: assert str(exc)==reason, str(exc)
        else: raise AssertionError('35D9: +1故障を見逃した')
    for entry in (0x35D9,0x4047,0x71D9):
        broken=bytearray(rom); broken[entry:entry+4]=b'\xC9'+rom[entry:entry+3]
        try: b124_cases(broken)
        except AssertionError: pass
        else: raise AssertionError(f'{entry:04X}: 入口+1故障を見逃した')
    print('PASS: 35D9のクリア量+1/開始+1を隣接バイトで検出、B124の3入口+1を拒否')


def b125_cases(rom, obj, work):
    a=memmap.addresses()
    for name,base in (('DOUBLE_WORK',0xE6BF),('ARRAY_WORK',0xE662),('PAINT_BITMAP_MIDDLE',0xE6C1)):
        broken=tuple(replace(r,base=base) if r.name==name else r for r in memmap.REGIONS)
        assert any('E6C1〜E6C3予約との衝突' in e for e in check_map(broken)),name
    # 全出力時に控えが同じ、IFF/全レジスタを保つ。Nへの切替後も同じ命令が見える。
    for port,entry,shadow in ((0x31,8,0xE6C2),(0x40,0x20,0xE6C1)):
        for iff in (0,1):
            for value in range(256):
                c=CPU(rom); c.iff=iff; c.set_af(value<<8|0xA5); c.set_bc(0x1234); c.set_de(0x5678); c.set_hl(0x9ABC)
                c.m[0xE6C1:0xE6C4]=b'\x71\x19\x37'; c.call(entry)
                assert (c.af(),c.bc(),c.de(),c.hl(),c.sp,c.iff)==(value<<8|0xA5,0x1234,0x5678,0x9ABC,0xE500,iff)
                assert c.outs==[(port,value)] and c.m[shadow]==value
                assert c.m[0xE6C3]==0x37
    # 生成IPL/N中継・main・拡張の全直接出力をlistingで検査。
    objects=[obj]
    for name in ('n_relay_gen.asm','n_complex_relay_gen.asm','n_rom_gen.asm'):
        other=z80text.Assembler(); other.assemble(work/name); objects.append(other)
    for bank in range(4): objects.append(bank_object(bank,obj.labels,work))
    for other in objects:
        for pc,chunk,_,raw in other.listing:
            if len(chunk)==2 and chunk[0]==0xD3 and chunk[1] in (0x31,0x40):
                assert pc < 0x38, (pc,raw)
                assert rom[pc-3:pc]==bytes([0x32,0xC2 if chunk[1]==0x31 else 0xC1,0xE6])
    # 起動IPLの最初の控えも本体を通す。待機・画面処理は省略して各出力点を単独実行。
    for pc,chunk,_,raw in obj.listing:
        if raw.strip() in ('RST MM_PORT31_WRITE','RST MM_PORT40_WRITE'):
            c=CPU(rom); c.pc=pc; c.a=0x19; c.iff=0; c.step(); c.run_to(pc+1)
            assert c.m[0xE6C2 if chunk==b'\xCF' else 0xE6C1]==0x19
    # OUT文の可変ポートも実行する。
    for port in (0x30,0x31,0x40,0x54):
        c=CPU(rom); c.c=port; c.e=0x19; c.call(obj.labels['RECORD_OUT'])
        assert c.outs==[(port,0x19)]
        if port in (0x31,0x40): assert c.m[0xE6C2 if port==0x31 else 0xE6C1]==0x19
    print('PASS: ポート31/40各256値×IFF2状態・全出力箇所・可変OUT・予約衝突の陰性対照')


def numeric_cases(rom,obj,work):
    from main_rom_numeric_selftest import check_numeric
    check_numeric(rom,obj,work)


def hook_cases(rom, obj, work):
    from main_l3_boot_selftest import check_boot
    check_boot(rom,obj)
    labels=obj.labels
    assert not check_map(), check_map()
    for name, oldbase, oldsize in (('LIST',0xECB2,208),('STRCMP',0xECB2,256),('PAINT_BITMAP_TEMP',0xE600,2048)):
        broken=tuple(replace(r,base=oldbase,size=oldsize) if r.name==name else r for r in memmap.REGIONS)
        assert any('ED36フック予約との衝突' in err for err in check_map(broken)),name
    assert not check_sources(ROOT/'src'), check_sources(ROOT/'src')
    for addr, name in build.PINNED_ENTRIES.items():
        assert rom[addr:addr+3]==bytes([0xC3,labels[name]&255,labels[name]>>8])
    # 初期化を繰り返し実行し、予約の後ろ9Bを変えずRETだけ戻す。
    c=CPU(rom)
    for before in (0,0xC3,0xFF):
        c.m[0xED36:0xED40]=bytes([before])+bytes(range(9)); c.pc=labels['SCREEN_MAIN']
        c.step(); c.step()
        assert c.m[0xED36:0xED40]==b'\xC9'+bytes(range(9))
    for name in ('MAIN','RESET_STUB','VEC_TABLE','VSYNC_HANDLER','SCREEN_MAIN',
                 'BOOT_SECTOR_START','BOOT_SECTOR_RETURN','BOOT_SECTOR_BASIC','EXT_BANK_CALL'):
        assert labels[name]<0x6000, name
    assert labels['RESET_STUB']==0x1A0 and labels['VEC_TABLE']&255==0
    assert rom[:4]==bytes.fromhex('F3 C3 A0 01')
    assert rom[0x1A0:0x1A3]==bytes.fromhex('31 C8 F3')
    assert int.from_bytes(rom[0x1A4:0x1A6],'little')==labels['MAIN']
    # 起動前の共通初期化呼出しと、BASIC/ディスク両分岐を実バイトで確認。
    prefix=rom[labels['MAIN']:labels['STEADY_WAIT']]
    assert bytes([0xCD,labels['SCREEN_MAIN']&255,labels['SCREEN_MAIN']>>8]) in prefix
    for basic in (False,True):
        c=CPU(rom); c.m[0xED36]=0xC9; c.pc=labels['BOOT_SECTOR_START']; c.ins=8 if basic else 0
        read=labels['MAIN_SUB_READ_KNOWN_RETRY']; c.m[read:read+2]=b'\xAF\xC9'
        c.m[memmap.addresses()['MM_MAIN_SUB_SECTOR_BUF']]=0xC9
        c.run_to(labels['BOOT_SECTOR_BASIC'] if basic else 0xC000)
        assert c.m[0xED36]==0xC9
        if not basic:
            assert c.hl()==0xC000 and c.bc()==1 and c.de()==0xC100 and c.iff==1
    print('PASS: RAM衝突・固定入口・リセット再初期化・BASIC/ディスク分岐（合成セクタRAM）')
    # 変更前の先頭経路を独立に組んで、共通画面処理直前までのT数を比較。
    old=assemble('''ORG 0x1000
PUSH AF
PUSH BC
LD BC,14468
CALL wait
POP BC
POP AF
PUSH AF
CALL 0xED36
LD HL,0xE60D
CALL restore
CALL restore
CALL restore
CALL restore
INC HL
POP AF
LD H,A
LD L,0x54
PUSH HL
LD HL,0
PUSH HL
LD HL,0xFF80
PUSH HL
LD HL,0xE616
PUSH HL
JP common
restore: IN A,(0x71)
OUT (0x71),A
OUT (0x71),A
INC HL
INC HL
RET
wait: DEC BC
LD A,B
OR C
JR NZ,wait
RET
common: NOP
''',work/'old-7071.asm')
    oldcpu=CPU(old.code); oldcpu.m[0xED36]=0xC9; oldcpu.pc=0x1000; oldcpu.run_to(old.labels['common'])
    for af,hl in ((0,0),(0x5591,0x1234),(0xFFFF,0xFFFF),(0xA500,1)):
        for changed in (False,True):
            c=CPU(rom); c.set_af(af); c.set_hl(hl); c.ix=0x789A; c.iy=0xBCDE
            c.push16(0xFFFF); c.pc=labels['ENTRY_7071']; c.m[0xED36]=0xC9
            seen=[]; returns=[]
            for _ in range(100000):
                if c.pc==labels['ENTRY_6F6B_COMMON']: break
                if c.pc==0xED36:
                    seen.append((c.af(),c.bc(),c.de(),c.hl())); returns.append(c.m[c.sp]|c.m[c.sp+1]<<8)
                    if changed: c.set_af(0); c.set_bc(0xBAD); c.set_de(0xBAD); c.set_hl(0xBAD)
                c.step()
            else: raise AssertionError('7071が共通画面処理へ到達しない')
            assert seen==[(0xFF91,2,0,(hl-1)&65535)]*4, seen
            assert len(set(returns))==1
            assert c.t==oldcpu.t,(c.t,oldcpu.t)
            for name in ('SCREEN_MODE_APPLY','EXT_BANK_CALL','CLS_SCREEN'): c.m[labels[name]]=0xC9
            c.run_to(0xFFFF)
            assert (c.af(),c.bc(),c.de(),c.hl(),c.ix,c.iy,c.sp,c.iff)==((af&0xFF00)|0x54,0,0xFF80,0xE616,0x789A,0xBCDE,0xE500,1)
    print('PASS: 7071 4入力×RET/レジスタ変更、4回・同じ戻り先・AF/BC/DE/HL・戻り規約・追加576T相殺')


def basic_cases(rom, obj, work):
    a=memmap.addresses(); banks={i:bank_object(i,obj.labels,work) for i in (1,3)}
    def cpu(bank):
        c=CPU(rom); c.m[0x6000:0x8000]=banks[bank].code[0x6000:0x8000].ljust(8192,b'\0')
        c.m[0xED36:0xED40]=b'\xC3'+bytes(range(9)); c.m[0xE6C1:0xE6C4]=b'\x71\x19\x37'; return c
    # PAINTの全16000バイトの写像。予約に入らず、重複せず、境界の前後も正しい。
    l={k.upper():v for k,v in banks[1].labels.items()}; c=cpu(1); heap=0x9000; c.m[a['MM_PA_MAP']:a['MM_PA_MAP']+2]=((heap-0xCC00)&65535).to_bytes(2,'little')
    mapped=[]
    for i in range(16000):
        c.set_hl(0xC000+i); c.call(l['PT_MAPV']); mapped.append(c.hl())
    assert mapped==list(range(0x8000,0x8400))+list(range(0xE600,0xE6C1))+list(range(0xE6C4,0xED03))+list(range(0xED40,0xEE40))+list(range(heap,heap+12928))
    assert len(set(mapped))==16000 and not set(range(0xED36,0xED40))&set(mapped)
    c=cpu(1); c.m[0x8000:0x8400]=b'\xA5'*1024; c.m[0xE600:0xEE40]=b'\xA5'*0x840
    sentinel=b'\xC3'+bytes(range(9)); c.m[0xED36:0xED40]=sentinel; c.m[0xE6C1:0xE6C4]=b'\x71\x19\x37'
    c.m[a['MM_HEAP_END']:a['MM_HEAP_END']+2]=heap.to_bytes(2,'little')
    c.m[a['MM_PA_BITMAP_HEAP']:a['MM_PA_BITMAP_HEAP']+2]=(32).to_bytes(2,'little')
    c.pc=l['PT_SPACE']; c.run_to(l['PT_SEED'])
    for lo,hi in ((0x8000,0x8400),(0xE600,0xE6C1),(0xE6C4,0xED03),(0xED40,0xEE40),(heap,heap+32)): assert c.m[lo:hi]==bytes(hi-lo)
    assert c.m[0xED36:0xED40]==sentinel and c.m[0xE6C1:0xE6C4]==b'\x71\x19\x37'
    # 移設した末尾比較も一致/上下バイト不一致を検査。
    for end,value in ((0xC123,0xC123),(0xC123,0xC124),(0xC123,0xC223)):
        c.m[a['MM_PA_E']:a['MM_PA_E']+2]=end.to_bytes(2,'little'); c.set_hl(value); c.call(l['PT_ISLAST']); assert bool(c.f&64)==(end==value)
    for rows in (0,1,3,8):
        for mono in (0,1):
            tile=bytes(range(24)); c.m[a['MM_PA_TILE']:a['MM_PA_TILE']+24]=tile
            c.m[a['MM_PA_NR']]=rows; c.m[a['MM_GFX_MONO']]=mono
            for y in (0,1,7,8,199):
                c.m[a['MM_PA_PF']:a['MM_PA_PF']+3]=b'\xA5'*3
                c.a=y; c.call(l['PT_SETROW'])
                expected=b'\xA5'*3 if not rows else bytes([tile[y%rows]])*3 if mono else tile[3*(y%rows):3*(y%rows)+3]
                assert c.m[a['MM_PA_PF']:a['MM_PA_PF']+3]==expected
                # カラー側の既存LDI 3回はCも減らす。変更前の戻り値を保つ。
                assert c.a==((y-3)&255 if rows and not mono else y)
    print('PASS: PAINT全16000B写像・分割消去・ED36とE6C1〜E6C3保持・移設比較・タイル40条件')
    l={k.upper():v for k,v in banks[3].labels.items()}
    for text in (b'"'+b'x'*78+b'"',b"'"+b'x'*79,b'"a":"b"'):
        c=cpu(3); c.m[a['MM_LINE_BUF']:a['MM_LINE_BUF']+len(text)]=text; c.m[a['MM_VAR_LINELEN']]=len(text)
        c.call(l['LISTNUM_ENTRY']); assert c.m[a['MM_LINE_BUF']:a['MM_LINE_BUF']+len(text)]==text and not c.f&1
        assert c.m[0xED36:0xED40]==sentinel and c.m[0xE6C1:0xE6C4]==b'\x71\x19\x37'
    # 左辺の退避本体と比較ループ。空文字・符号なし・長さ255の末尾差を含む。
    for left,right in ((b'',b''),(b'',b'a'),(b'ab',b'a'),(b'\x80',b'\x7f'),(b'x'*255,b'x'*254+b'y')):
        for mask in (1,2,4,3,5,6):
            c=cpu(3); c.m[a['MM_RUN_STR_TMP_BUF']:a['MM_RUN_STR_TMP_BUF']+len(left)]=left; c.m[a['MM_RUN_STR_TMP_LEN']]=len(left)
            c.pc=l['S9E_HAVE_LEFT']; c.run_to(l['S9E_LCOPIED'])
            assert c.m[a['MM_S9E_L_BUF']:a['MM_S9E_L_BUF']+len(left)]==left
            c.m[a['MM_RUN_STR_TMP_BUF']:a['MM_RUN_STR_TMP_BUF']+len(right)]=right
            c.b=len(left); c.c=len(right); c.set_hl(a['MM_S9E_L_BUF']); c.set_de(a['MM_RUN_STR_TMP_BUF']); c.push16(mask<<8)
            c.pc=l['S9E_LOOP']; c.run_to(l['S9E_SET'])
            order=1 if left<right else 4 if left>right else 2
            assert c.hl()==(65535 if order&mask else 0)
            assert c.m[0xED36:0xED40]==sentinel and c.m[0xE6C1:0xE6C4]==b'\x71\x19\x37'
    print('PASS: LIST最大80文字・文字列比較255文字/全6演算・ED36とE6C1〜E6C3保持')


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--work-dir',type=Path); args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pc88-b122-',dir=args.work_dir) as temp:
        work=Path(temp); romdir=work/'rom'; asmwork=work/'asm'; log=work/'build.log'
        env={**os.environ,'PC88_BUILD_DATE':'2026-11-21','PC88_BUILD_REV':'unknown','PYTHONDONTWRITEBYTECODE':'1'}
        with log.open('w') as out:
            result=subprocess.run([sys.executable,str(ROOT/'src/build_main_rom.py'),str(romdir),'--main-only','--work-dir',str(asmwork)],stdout=out,stderr=out,env=env)
        if result.returncode:
            print('\n'.join(line for line in log.read_text().splitlines() if 'error' in line.lower() or 'エラー' in line)); raise SystemExit(result.returncode)
        obj=z80text.Assembler(); obj.assemble(asmwork/'n88_main_gen.asm'); rom=(romdir/'N88.ROM').read_bytes()
        nrom=(romdir/'N88N.ROM').read_bytes()
        assert len(rom)==len(nrom)==32768
        assert nrom[8:0x38]==rom[8:0x38], 'N表示中の出力ヘルパがmainと異なる'
        for bank in range(4):
            name=f'N88_{bank}.ROM'
            check_bank((romdir/name).read_bytes(),json.loads((romdir/'ext_bank_layout'/f'{name}.json').read_text()),bank)
        b124_cases(rom); b125_cases(rom,obj,asmwork); b124_fault_cases(rom,obj); numeric_cases(rom,obj,work); hook_cases(rom,obj,work); basic_cases(rom,obj,work)
        print('PASS: main/N各32KB・拡張各8KB、L1/L3窓検査（ビルド内）')

if __name__=='__main__': main()
