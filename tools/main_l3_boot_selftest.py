#!/usr/bin/env python3
"""L3起動の分岐・受渡し・RET復帰を合成RAMだけで検査（媒体を作らない）。"""
from types import SimpleNamespace
import memmap
import build_main_rom as build
from main_rom_offline_selftest import CPU


def check_boot(rom,obj):
    labels=obj.labels; a=memmap.addresses()
    for skip,failed in ((True,False),(False,True),(False,False)):
        c=CPU(rom); c.pc=labels['BOOT_SECTOR_START']; c.ins=8 if skip else 0
        c.m[0xE6C1:0xE6C4]=b'\x01\x19\x07'
        c.m[labels['MAIN_SUB_READ_KNOWN_RETRY']:labels['MAIN_SUB_READ_KNOWN_RETRY']+2]=b'\x37\xC9' if failed else b'\xAF\xC9'
        sector=bytes([0xC9])+bytes((i^0xA5) for i in range(1,256))
        c.m[a['MM_MAIN_SUB_SECTOR_BUF']:a['MM_MAIN_SUB_SECTOR_BUF']+256]=sector
        c.run_to(labels['BOOT_SECTOR_BASIC'] if skip or failed else 0xC000)
        if not skip and not failed:
            assert c.m[0xC000:0xC100]==sector
            assert (c.af(),c.bc(),c.de(),c.hl(),c.ix,c.iy,c.sp,c.iff,c.i)==(0x100,1,0xC100,0xC000,0xFFFF,0xFFFF,0xE5F4,1,0xF3)
            assert int.from_bytes(c.m[c.sp:c.sp+2],'little')==labels['BOOT_SECTOR_RETURN']
            c.run_to(labels['BOOT_SECTOR_BASIC'])
            assert c.sp==a['MM_STACK_TOP'] and c.i==labels['VEC_TABLE']>>8
        assert c.m[0xE6C1:0xE6C4]==b'\x01\x19\x07'
        assert not c.outs
    for checker,names in ((build.check_ext_bank_relay_below_window,build.EXT_BANK_INTERRUPT_SAFE_LABELS),
                          (build.check_ext_bank_callable_labels_below_window,build.EXT_BANK_CALLABLE_RESIDENT_LABELS)):
        checker(obj)
        broken=dict(labels); broken[next(iter(names))]=0x6000
        try: checker(SimpleNamespace(labels=broken))
        except SystemExit: pass
        else: raise AssertionError('L1/L3常駐窓の6000侵入を見逃した')
    print('PASS: L3起動の抑止/読出し失敗/256B受渡し/RET復帰、L1/L3窓侵入の陰性対照')
