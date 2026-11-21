#!/usr/bin/env python3
"""公式・ディスク・外部コア不要の数値/文字列機械語検査。"""
from fractions import Fraction
from main_rom_offline_selftest import CPU, bank_object
import memmap
from l4_mbf_oracle import encode_mbf, mbf8_bytes


class NumericCPU(CPU):
    def arithmetic(self, left, right, carry=0, subtract=False, bits=8):
        mask=(1<<bits)-1; sign=1<<(bits-1)
        total=left-right-carry if subtract else left+right+carry
        result=total&mask
        overflow=((left^right)&(left^result)&sign) if subtract else (~(left^right)&(left^result)&sign)
        self.f=(result&sign and 128)|(64 if result==0 else 0)|((result>>(bits-8))&0x28)|(16 if (left^right^result)&(1<<(bits-4)) else 0)|(4 if overflow else 0)|(2 if subtract else 0)|int(total<0 or total>mask)
        return result

    def step(self):
        self.cur_pc=self.pc; op=self.m[self.pc]
        if 0x80<=op<0xA0 or op in (0xC6,0xCE,0xD6,0xDE,0xFE) or 0xB8<=op<=0xBF:
            self.fetch(); right=self.fetch() if op>=0xC0 else self.get(op&7)
            subtract=bool(op&16); carry=(self.f&1) if op&8 and not (0xB8<=op<=0xBF or op==0xFE) else 0
            value=self.arithmetic(self.a,right,carry,subtract)
            if not (0xB8<=op<=0xBF or op==0xFE): self.a=value
        elif op&0xC6==4:
            self.fetch(); i=(op>>3)&7; old=self.get(i); carry=self.f&1
            self.put(i,self.arithmetic(old,1,subtract=bool(op&1))); self.f=(self.f&~1)|carry
        elif op in (0x07,0x0F,0x17,0x1F):
            self.fetch(); old=self.a; carry=self.f&1
            bit=old>>7 if op in (7,0x17) else old&1
            self.a=((old<<1)|(carry if op==0x17 else bit))&255 if op in (7,0x17) else (old>>1)|((carry if op==0x1F else bit)<<7)
            self.f=(self.f&0xC4)|(self.a&0x28)|bit
        elif op==0x2F:
            self.fetch(); self.a^=255; self.f=(self.f&0xC5)|(self.a&0x28)|18
        elif op==0xCB and self.m[self.pc+1]<0x40:
            self.fetch(); sub=self.fetch(); i=sub&7; kind=sub>>3; old=self.get(i); carry=self.f&1
            bit=old>>7 if kind in (0,2,4,6) else old&1
            value=[(old<<1)|bit,(old>>1)|(bit<<7),(old<<1)|carry,(old>>1)|(carry<<7),old<<1,(old>>1)|(old&128),(old<<1)|1,old>>1][kind]&255
            self.flag(value); self.f|=bit; self.put(i,value)
        elif op in (0xDD,0xFD) and self.m[self.pc+1] not in (0x21,0xE5,0xE1):
            self.fetch(); sub=self.fetch(); reg='ix' if op==0xDD else 'iy'
            if sub in (0x23,0x2B): setattr(self,reg,(getattr(self,reg)+(1 if sub==0x23 else -1))&65535)
            elif sub==0xE9: self.pc=getattr(self,reg)
            elif sub==0xE3:
                old=getattr(self,reg); setattr(self,reg,self.m[self.sp]|self.m[self.sp+1]<<8); self.wr(self.sp,old&255); self.wr(self.sp+1,old>>8)
            else:
                d=self.fetch(); addr=(getattr(self,reg)+(d if d<128 else d-256))&65535
                if sub==0x36: self.wr(addr,self.fetch())
                elif 0x46<=sub<=0x7E and sub&7==6: self.reg_set((sub>>3)&7,self.m[addr])
                elif 0x70<=sub<=0x77: self.wr(addr,self.reg_get(sub&7))
                else: raise AssertionError(f'未対応indexed {sub:02X}')
        elif op==0xED and self.m[self.pc+1] in (0x44,0x42,0x52,0x62,0x72,0x4A,0x5A,0x6A,0x7A):
            self.fetch(); sub=self.fetch()
            if sub==0x44: self.a=self.arithmetic(0,self.a,subtract=True)
            else:
                value=[self.bc(),self.de(),self.hl(),self.sp][(sub>>4)&3]
                self.set_hl(self.arithmetic(self.hl(),value,self.f&1,subtract=not bool(sub&8),bits=16))
        elif op in (0xE9,0xF9,0xE3):
            self.fetch()
            if op==0xE9: self.pc=self.hl()
            elif op==0xF9: self.sp=self.hl()
            else:
                old=self.hl(); self.set_hl(self.m[self.sp]|self.m[self.sp+1]<<8); self.wr(self.sp,old&255); self.wr(self.sp+1,old>>8)
        else: super().step()


def check_numeric(rom,obj,work):
    a=memmap.addresses(); sentinel=b'\x71\x19\x37'
    def encoded(x): return mbf8_bytes(*encode_mbf(Fraction(x),56))
    values=[0,1,-1,2,-2,Fraction(1,2),Fraction(-3,4),65535,Fraction(1,128),2**30]
    count=0
    for name,op in [('DADD',lambda x,y:x+y),('DSUB',lambda x,y:x-y),('DMUL',lambda x,y:x*y),('DDIV',lambda x,y:x/y)]:
        for x in values:
            for y in values:
                if name=='DDIV' and not y: continue
                c=NumericCPU(rom); c.m[0xE6C1:0xE6C4]=sentinel
                c.m[a['MM_MBF_DOUBLE_RAM_BASE']:a['MM_MBF_DOUBLE_RAM_BASE']+16]=encoded(x)+encoded(y)
                c.call(obj.labels['MBF_'+name])
                result=bytes(c.m[a['MM_MBF_DRES_RAM']:a['MM_MBF_DRES_RAM']+8])
                assert result==encoded(op(x,y)), (name,x,y,result.hex(),encoded(op(x,y)).hex())
                assert c.m[0xE6C1:0xE6C4]==sentinel
                count+=1
    print(f'PASS: 倍精度四則{count}件（独立Fraction期待値）、E6C1〜E6C3保持')
    for text in ('0#','1#','-1#','123.5#','-0.125#','65535#'):
        c=NumericCPU(rom); c.m[0xE6C1:0xE6C4]=sentinel
        c.m[a['MM_FIN_BUF']:a['MM_FIN_BUF']+len(text)]=text.encode(); c.m[a['MM_FIN_LEN']]=len(text)
        c.call(obj.labels['MBF_DFIN'])
        assert c.m[a['MM_MBF_DRES_RAM']:a['MM_MBF_DRES_RAM']+8]==encoded(Fraction(text[:-1])),text
        assert c.m[0xE6C1:0xE6C4]==sentinel
        c.m[a['MM_MBF_DOUBLE_RAM_BASE']:a['MM_MBF_DOUBLE_RAM_BASE']+8]=encoded(Fraction(text[:-1]))
        c.call(obj.labels['MBF_DFOUT'])
        size=c.m[a['MM_LN_DFOUT_LEN']]; result=bytes(c.m[a['MM_LN_DFOUT_BUF']:a['MM_LN_DFOUT_BUF']+size]).decode()
        # DFOUTは絶対値本文のみ。符号はPRINT側の契約（mbf_double.asm）。
        assert Fraction(result.replace('D','E'))==abs(Fraction(text[:-1])),(text,result)
        if Fraction(text[:-1]): assert bool(c.m[a['MM_DFOUT_SIGN']]) == (Fraction(text[:-1])<0)
        assert c.m[0xE6C1:0xE6C4]==sentinel
    print('PASS: 倍精度DFIN/DFOUT 6件・予約保持')
    bank=bank_object(3,obj.labels,work); labels={k.upper():v for k,v in bank.labels.items()}
    def string_cpu():
        c=NumericCPU(rom); c.m[0x6000:0x8000]=bank.code[0x6000:0x8000].ljust(8192,b'\0'); c.m[0xE6C1:0xE6C4]=sentinel
        return c
    for size in (0,1,254,255):
        for char in (0,32,255):
            c=string_cpu(); c.b=size; c.a=char; c.m[a['MM_RUN_STR_TMP_BUF']:a['MM_RUN_STR_TMP_BUF']+255]=b'\xA5'*255
            c.call(labels['S9_REPEAT'])
            assert c.m[a['MM_RUN_STR_TMP_LEN']]==size
            assert c.m[a['MM_RUN_STR_TMP_BUF']:a['MM_RUN_STR_TMP_BUF']+255]==bytes([char])*size+b'\xA5'*(255-size)
            assert c.m[0xE6C1:0xE6C4]==sentinel
    cases=[(b'',b'',1),(b'abc',b'',1),(b'abc',b'a',1),(b'abcabc',b'bc',3),(b'x'*254+b'y',b'y',1),(b'abc',b'z',1)]
    for target,needle,start in cases:
        c=string_cpu(); c.m[a['MM_RUN_STR_ARG1_BUF']:a['MM_RUN_STR_ARG1_BUF']+len(target)]=target
        c.m[a['MM_RUN_STR_TMP_BUF']:a['MM_RUN_STR_TMP_BUF']+len(needle)]=needle
        c.m[bank.symtab['S9_TARGET_LEN']]=len(target); c.m[a['MM_RUN_STR_TMP_LEN']]=len(needle)
        c.m[a['MM_ERROR_FLAG']]=0; c.push16(start); c.pc=labels['S9_INSTR_RESTORED']; c.run_to(labels['S9_SET_INT'])
        expected=0 if start>len(target) else target.find(needle,start-1)+1
        assert c.hl()==expected,(target,needle,start,c.hl(),expected)
        assert c.m[0xE6C1:0xE6C4]==sentinel
    print('PASS: STRING$/SPACE$反復0/1/254/255B・INSTR境界6件・予約保持')
    bank=bank_object(2,obj.labels,work); labels={k.upper():v for k,v in bank.labels.items()}
    for ndim,extents,indices in ((1,[3],[2]),(2,[3,4],[2,3]),(32,[1]*32,[0]*32)):
        c=NumericCPU(rom); c.m[0x6000:0x8000]=bank.code[0x6000:0x8000].ljust(8192,b'\0'); c.m[0xE6C1:0xE6C4]=sentinel
        c.m[0x900D:0x900F]=bytes([ndim,8]); c.m[0x900F:0x900F+2*ndim]=b''.join(x.to_bytes(2,'little') for x in extents)
        c.m[a['MM_AR_NDIM']]=ndim; c.m[a['MM_AR_ARGS']:a['MM_AR_ARGS']+2*ndim]=b''.join(x.to_bytes(2,'little') for x in indices)
        c.set_hl(0x9000); c.call(labels['AR_ELEM'])
        offset=0; stride=1
        for extent,index in zip(extents,indices): offset+=stride*index; stride*=extent
        assert c.hl()==0x900F+2*ndim+offset*8
        assert c.m[0xE6C1:0xE6C4]==sentinel
    print('PASS: 配列1/2/32次元の要素解決・予約保持')
