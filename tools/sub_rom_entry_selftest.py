#!/usr/bin/env python3
"""sub-rom-entry第6版の確定範囲だけを実Z80で検査する。公式素材は使わない。"""
import os
from pathlib import Path
import re
import subprocess
import struct
import sys

repo, work, core = map(Path, sys.argv[1:])
sys.path[:0] = [str(repo), str(repo / 'tools/asm')]
from src.l3_service import make_subrom as sub
import z80text

assert not any(k.startswith('PC88_REF_') for k in os.environ)
rom, used = sub.build()
a = sub._LAST_ASM
public = {0x10: 'RECV_BYTE', 0x18: 'SEND_BYTE', 0x20: 'FDC_OUT',
          0xed: 'ENTRY_REQUEST', 0x2a7: 'FDC_OUT', 0x2b4: 'ENTRY_CALCULATE',
          0x35b: 'ENTRY_F7', 0x48f: 'ENTRY_READ', 0x7d6: 'ENTRY_SEEK',
          0x263: 'ENTRY_FDC_RESULT', 0x6a6: 'ENTRY_RECV_FOUR',
          0x2d5: 'ENTRY_READ_MULTI', 0x77b: 'ENTRY_SEND_PAIR'}


def check_layout(image, expected=rom, layout=a):
    assert image[0x2db:0x2dd] == bytes((0xd6, 0x07))
    for addr, target in public.items():
        # 入口は直置きにもなり得るためJPの形を要求しない。生成時の
        # 固定入口と命令列を照合し、戻り規約は後続の実行・故障注入で検査する。
        assert layout.labels[f'PIN_{addr:04X}'] == addr
        assert image[addr:addr+3] == expected[addr:addr+3], f'{addr:04X}: 入口不一致'
        # 入口から対象への接続は生成器側の固定入口検査で保証する。
        assert sub.PINNED_ENTRIES[addr] == target
        assert layout.labels[target] < 0x800
    assert image[0x2a4:0x2a7] == bytes((0x32, 0x0c, 0x7f))
    for addr in (0x10, 0x18, 0x20):
        assert addr + 3 <= (addr & ~7) + 8
    assert not sub.find_fetch_window_straddles(layout)
    assert not sub.find_out_of_window_blocks(layout)
    assert layout.labels['PIN_0263'] == 0x263 and layout.labels['PIN_06A6'] == 0x6a6
    assert used <= 0x800


check_layout(rom)
# 新入口と06A6から呼ぶ受信ルーチンには、IFF/IMを変更する命令を置かない。
# 0263のEI腕はFDCの保留IRQを受理し得るため、外部割込みによるIFF解除と
# 入口自身の副作用を分け、無割込み時の保存は全到達命令でも確認する。
def check_interrupt_neutral(start):
    records = {pc: (size, text) for kind, pc, size, text in a._emit_asm
               if kind == 'instr'}
    pending, visited = [a.labels[start]], set()
    while pending:
        pc = pending.pop()
        if pc in visited:
            continue
        visited.add(pc)
        size, text = records[pc]
        assert text not in ('DI', 'EI') and not text.startswith('IM ')
        if text in ('RET', 'RETI'):
            continue
        if text.startswith(('JP ', 'JR ', 'CALL ', 'DJNZ ')):
            pending.append(a.labels[text.split()[-1].split(',')[-1]])
            if text.startswith(('JP ', 'JR ')) and ',' not in text:
                continue
        elif text.startswith('RST '):
            pending.append(int(text.split()[1]))
        pending.append(pc + size)

for entry in ('ENTRY_FDC_RESULT', 'ENTRY_RECV_FOUR'):
    check_interrupt_neutral(entry)
# 入口回避の分岐をPIO待ちに挟まない。条件・1周の命令列を独立した定数で検査。
waits = {
    'WAIT_FE_RECV_DATA_READY': (1, 0x28),
    'WAIT_FE_RECV_ACK_DONE': (1, 0x20),
    'WAIT_FE_SEND_RECV_READY': (2, 0x28),
    'WAIT_FE_SEND_ACK_DONE': (4, 0x28),
    'WAIT_FE_SEND_STATUS_CLEAR': (4, 0x20),
}
for options in ({}, {'fast_no_disk_response_ready': True}, {'early_response_after': 5},
                *({f'inject_m6ib_b{i}': True} for i in range(1, 6))):
    variant, variant_used = sub.build(**options)
    layout = sub._LAST_ASM
    assert variant_used <= 0x800
    for name, (mask, branch) in waits.items():
        pc = layout.labels[name]
        assert variant[pc:pc+7] == bytes((0xdb,0xfe,0xe6,mask,branch,0xfa,0xc9))
    assert variant[0x2db:0x2dd] == bytes((0xd6, 0x07))
    # 入口直置きはJPに限定できない。配置先と先頭命令を照合し、
    # 実行時の戻り規約は後続のCALL/JPと故障注入で検査する。
    check_layout(variant, variant, layout)
for addr in (*public, 0x2a4, 0x2db):
    broken = bytearray(rom)
    broken[addr:addr+4] = bytes((0,)) + broken[addr:addr+3]
    try:
        check_layout(broken)
    except AssertionError:
        pass
    else:
        raise AssertionError(f'{addr:04X}: 配置+1故障が通過')
print('配置・RST枠・フェッチ窓・全入口の配置+1故障: PASS', flush=True)

source = (repo / 'src/l3_main/main_sub_read.asm').read_text()
primitives = source[source.index('MAIN_SUB_WAIT_SET:'):source.index('; PAIR陰性対照用。')]
# 受信後のDAC解除まで待つ相手でも成立することを同時検査。
primitives = primitives.replace(
    '    OUT (0FFh),A\n    IN A,(0FEh)\n    OR A\n    RET',
    '    OUT (0FFh),A\n    LD C,4\n    CALL MAIN_SUB_WAIT_CLEAR\n    RET C\n    OR A\n    RET', 2)
disk = work / 'own.d88'
subprocess.run([sys.executable, str(repo / 'tools/make_l3_testdisk.py'), str(disk),
                '--cylinders', '40', '--double-sided', '--sectors-per-track', '16'],
               check=True, capture_output=True)


def assemble(path, source):
    path.write_text(source)
    return z80text.Assembler().assemble(path)


def data(name, values):
    return name + ':\n' + '\n'.join('    DB ' + ','.join(map(str, values[i:i+32]))
                                    for i in range(0, len(values), 32)) + '\n'


def run(entry, *, mode='CALL', fault=False, disk2=False, value=0x35, flags=1,
        expected_return=True, sweep=False, received=(0x81, 0x42, 0xe3, 0x24),
        iff=False, im=0, d=0x23, c=None, sector=1, mutation=None, bulk=False,
        head=0, channel='entry', queries=1, read_sector=5, read_source='entry', poll=False,
        sectors=1):
    c = (0 if entry == 0x7d6 else 0x34) if c is None else c
    name = f'{entry:04x}_{mode}_{fault}_{disk2}_{value}_{flags}_{sweep}_{len(received)}_{iff}_{im}_{d}_{c}_{sector}_{mutation}_{bulk}_{head}_{channel}_{queries}_{read_sector}_{read_source}_{poll}'
    case = work / name
    case.mkdir(exist_ok=True)
    target = entry + int(fault)
    transfer = f'    {mode} {target}\n'
    if mode == 'INDIRECT':
        transfer = '    CALL INDIRECT_CALL\n    JR RETURNED\nINDIRECT_CALL:\n    LD HL,(002DBh)\n    PUSH HL\n    LD HL,03456h\n    RET\n'
    elif mode == 'JP':
        transfer = f'    LD HL,RETURNED\n    PUSH HL\n    LD HL,03456h\n    JP {target}\n'
    elif mode == 'RST' and fault:
        # RSTのオペランドは8の倍数のみ。ROM側の入口を1ずらして同じRSTを実行。
        transfer = f'    RST {entry}\n'
    if read_source == 'main':
        assert entry == 0x48f and channel == 'main'
        transfer = ''
    prepare = ''
    if bulk:
        values = {sub.REQ_HDR+1: 1, sub.REQ_HDR+2: 0, sub.REQ_HDR+4: 2, sub.REQ_HDR+6: 3}
        values.update({0x7b00+i: v for i,v in enumerate(((sub.REQ_HDR & 255)+4,(sub.REQ_HDR & 255)+6,2,0,0x50,1))})
        prepare = ''.join(f'    LD A,{v}\n    LD ({address}),A\n' for address,v in values.items())
        transfer = '    LD HL,07B00h\n' + transfer
    if entry == 0x263:
        # 起動で初期化済みのFDCへ自作媒体C=0,H=head,R=sector,N=1のREAD DATA。
        # 本体256バイトだけを消費し、結果7バイトを公開入口へ残す。
        prepare = ''.join(f'    LD A,{v}\n    RST 020h\n'
                          for v in (0x46, head << 2, 0, head, sector, 1, sector, 0x0e, 0xff))
        if sector == 1:
            prepare += '''    LD B,0
READ_BODY:
    IN A,(0FAh)
    AND 0C0h
    CP 0C0h
    JR NZ,READ_BODY
    IN A,(0FBh)
    DJNZ READ_BODY
    IN A,(0F8h)
RESULT_READY:
    IN A,(0FAh)
    AND 0C0h
    CP 0C0h
    JR NZ,RESULT_READY
'''
    if entry == 0x263 and sector != 1:
        prepare += 'RESULT_READY:\n    IN A,(0FAh)\n    AND 0D0h\n    CP 0D0h\n    JR NZ,RESULT_READY\n'
    if entry == 0xed:
        prepare += ''.join(f'    LD A,{v}\n    LD ({0x7b00+i}),A\n'
                           for i, v in enumerate((0x31,0x82,0,0xff,0x55,0xa6)))
    if entry == 0xed and value == 0x12:
        prepare += f'''    LD A,012h
    LD ({sub.POST_BULK_ACTIVE}),A
    LD A,051h
    LD ({sub.READ_END_HI}),A
    LD HL,05000h
    LD B,0
FILL_RESPONSE:
    LD A,L
    XOR 05Ah
    LD (HL),A
    INC HL
    DJNZ FILL_RESPONSE
'''
    if entry == 0x7d6:
        # SEEKが参照する装置バイトを現行の要求ヘッダに置く。
        prepare += f'    LD A,1\n    LD ({sub.REQ_HDR + 2}),A\n'
    if entry == 0x77b:
        prepare += '    LD HL,04000h\n    LD (HL),081h\n    INC HL\n    LD (HL),042h\n'
    if mutation == 'seek_register':
        assert rom[0x7d6:0x7d9] == bytes((0x79, 0xfe, 4))
        # 上書きするLD A,C / CP 4をRAMで実行し、本体の続きへ移る。
        code = (0xcd, 0x05, 0x7b, 0x24, 0xc9, 0x79, 0xfe, 4, 0xc3, 0xd9, 0x07)
        prepare += ''.join(f'    LD A,{v}\n    LD ({0x7b00+i}),A\n' for i, v in enumerate(code))
    probe = '    ORG 07800h\n' + prepare + '''
    LD A,0A5h
    LD (07F0Bh),A
    LD (07F0Ch),A
    LD (07F14h),A
    LD BC,01234h
    LD DE,02345h
    LD HL,03456h
    LD IX,04567h
    LD IY,05678h
    LD A,03Ah
    LD I,A
    LD HL,INPUT_AF
    PUSH HL
    POP AF
    LD HL,03456h
''' .replace('INPUT_AF', str((value << 8) | flags)).replace('LD DE,02345h', f'LD DE,{(d << 8) | 0x45}').replace('LD BC,01234h', f'LD BC,{0x1200 | c}') + (
        f'    IM {im}\n    {"EI" if iff else "DI"}\n    NOP\n'
        if entry in (0x263, 0x6a6) else '') + ('    CALL 006A6h\n' if entry == 0x48f and read_source == 'entry' else '') + transfer + '''RETURNED:
    LD (07A00h),BC
    LD (07A02h),DE
    LD (07A04h),HL
    LD (07A06h),IX
    LD (07A08h),IY
    LD (07A0Ah),SP
    PUSH AF
    POP HL
    LD (07A0Ch),HL
    LD A,(07F0Bh)
    LD (07A0Eh),A
    LD A,(07F0Ch)
    LD (07A0Fh),A
    LD A,I
    LD (07A10h),A
    LD HL,07A00h
    LD B,17
SEND_REPORT:
    LD A,(HL)
    RST 018h
    INC HL
    DJNZ SEND_REPORT
    JP 000C1h
'''
    if entry == 0x2d5:
        probe = probe.replace(f'LD BC,{0x1200 | c}', f'LD BC,{sectors << 8}')
        probe = probe.replace(f'LD DE,{(d << 8) | 0x45}', f'LD DE,{(d << 8) | sector}')
        probe = probe.replace('LD HL,03456h', 'LD HL,04000h')
        probe = probe.replace('    JP 000C1h\n', f'''    LD HL,04000h
    LD C,{sectors}
MULTI_PAGE:
    LD B,0
MULTI_BYTE:
    LD A,(HL)
    RST 018h
    INC HL
    DJNZ MULTI_BYTE
    DEC C
    JR NZ,MULTI_PAGE
    JP 000C1h
''')
    if entry == 0x77b:
        probe = probe.replace(f'LD BC,{0x1200 | c}', 'LD BC,00882h')
        probe = probe.replace(f'LD DE,{(d << 8) | 0x45}', 'LD DE,3')
        probe = probe.replace('LD HL,03456h', 'LD HL,04000h')
    report_size = 25 if entry == 0x263 else 17
    if entry == 0x2d5:
        report_size += 256 * sectors
    if entry == 0x263:
        probe = probe.replace('    LD HL,07A00h\n    LD B,17',
            '    LD HL,07F0Dh\n    LD DE,07A11h\n    LD BC,8\n    LDIR\n'
            '    LD HL,07A00h\n    LD B,25')
    if entry == 0xed:
        # 00EDが戻した受信準備を、検査専用のレジスタ報告送信中は下げる。
        # 次の通常要求が報告後の00C1より先に送信される競合を防ぐ。
        probe = probe.replace('    LD HL,07A00h\n    LD B,17',
                              '    LD A,00Ah\n    OUT (0FFh),A\n'
                              '    LD HL,07A00h\n    LD B,17')
    if entry == 0x48f:
        # 手製送信でバッファを読むだけでは要求状態の欠落を見逃す。
        # 06/12自身でmainへ送り、各RETをRAMプローブの目印で区切る。
        tail = '    LD A,060h\n    OUT (0F9h),A\n'
        if channel != 'main':
            tail += ('    LD A,6\n    CALL 000EDh\n'
                     '    LD A,061h\n    OUT (0F9h),A\n') * queries
        if channel == 'entry':
            if read_sector <= 16:
                tail += ('    LD A,012h\n    CALL 000EDh\n'
                         '    LD A,062h\n    OUT (0F9h),A\n')
            tail += '    JP 000C1h\n'
        else:
            # 公開復帰00C1は未完READを畳むため、通常の要求待ちへ直接移る。
            # 00ED(06)が0Bで受信準備を済ませた場合は、その受信へ進む。
            target = 'RECV_DISPATCH' if channel == 'mixed' else 'IDLE_DISPATCH'
            tail += f'    JP {a.labels[target]}\n'
        probe = probe.replace('    JP 000C1h\n', tail)
    if bulk:
        probe = probe.replace('    JP 000C1h\n', '    LD HL,05000h\n    LD C,2\nBULK_PAGE:\n    LD B,0\nBULK_BYTE:\n    LD A,(HL)\n    RST 018h\n    INC HL\n    DJNZ BULK_BYTE\n    DEC C\n    JR NZ,BULK_PAGE\n    JP 000C1h\n')
        report_size += 512
    if sweep:
        probe = probe.replace('    ORG 07800h\n',
            '    ORG 07800h\n    XOR A\n    LD (07A20h),A\n    LD (07A21h),A\nPROBE_START:\n')
        probe = probe.replace(f'    LD HL,{(value << 8) | flags}\n',
            '    LD A,(07A20h)\n    LD H,A\n    LD A,(07A21h)\n    LD L,A\n')
        probe = probe.replace('    JP 000C1h\n',
            '    LD A,(07A20h)\n    INC A\n    LD (07A20h),A\n    JP NZ,PROBE_START\n'
            '    LD A,(07A21h)\n    INC A\n    LD (07A21h),A\n    CP 2\n    JP NZ,PROBE_START\n'
            '    JP 000C1h\n')
    payload = assemble(case / 'probe.asm', probe)[0x7800:]
    # ORGを含むアセンブラの結果は原点分を含まない。
    assert len(payload) < 0x200
    commands = bytes((12, 0x78, 0, len(payload) >> 8, len(payload) & 255)) + payload
    commands += bytes((13, 0x78, 0))
    extra = ''
    if entry == 0x10:
        extra = '    LD A,06Dh\n    CALL MAIN_SUB_SEND\n    JP C,FAIL\n'
    if entry == 0x6a6 or (entry == 0x48f and read_source == 'entry'):
        if entry == 0x48f:
            received = (1, 0, 2, read_sector)
        extra = ''.join(f'    LD A,{v}\n    CALL MAIN_SUB_SEND\n    JP C,FAIL\n'
                        for v in received)
    response_size = 0
    if entry == 0x77b:
        extra += '    LD HL,09000h\n    CALL MAIN_SUB_RECV_PAIR\n    JP C,FAIL\n'
        response_size = 2
    if entry == 0xed:
        params = {6: (), 9: (0x7b,0,0x7b,6), 0x15: (0x7b,0,0,6), 0x12: ()}[value]
        extra = ''.join(f'    LD A,{v}\n    CALL MAIN_SUB_SEND{"_CONT" if i else ""}\n    JP C,FAIL\n'
                        for i, v in enumerate(params))
        response_size = 1 if value == 6 else (256 if value == 0x12 else 6)
        if value in (0x12, 0x15):
            extra += ('    LD HL,09000h\n    CALL MAIN_SUB_RECV_PAIR\n    JP C,FAIL\n') * (response_size // 2)
        else:
            extra += ('    CALL MAIN_SUB_RECV\n    JP C,FAIL\n    LD (09000h),A\n') * response_size
    count = 17 * 512 if sweep else report_size + (entry == 0x18)
    main_source = '''    ORG 0
    DI
    LD SP,0FFF0h
    XOR A
    CALL MAIN_SUB_SEND
    JP C,FAIL
    LD HL,COMMANDS
    LD BC,COMMANDS_END-COMMANDS-3
    CALL SEND_RUN
    LD BC,3
    CALL SEND_RUN
''' + extra + f'    LD BC,{count}\n' + '''RECEIVE:
    PUSH BC
    CALL MAIN_SUB_RECV
    POP BC
    JP C,FAIL
    LD (09000h),A
    DEC BC
    LD A,B
    OR C
    JR NZ,RECEIVE
    LD A,1
    LD (09002h),A
STOP:
    JR STOP
FAIL:
    LD A,1
    LD (09003h),A
    JR STOP
SEND_RUN:
    LD A,(HL)
    PUSH BC
    CALL MAIN_SUB_SEND
    POP BC
    JP C,FAIL
    JR ADVANCE
SEND_NEXT:
    LD A,(HL)
    PUSH BC
    CALL MAIN_SUB_SEND_CONT
    POP BC
    JP C,FAIL
ADVANCE:
    INC HL
    DEC BC
    LD A,B
    OR C
    JR NZ,SEND_NEXT
    RET
MAIN_SUB_TIMEOUT_LIMIT EQU 65535
''' + primitives + data('COMMANDS', commands) + 'COMMANDS_END:\n'
    if entry == 0xed:
        # 00ED帰還後に通常の要求も送り、呼出し専用の終了状態が残らないことを確認。
        following = ''.join(f'    LD A,{v}\n    CALL MAIN_SUB_SEND{"_CONT" if i else ""}\n    JP C,FAIL\n'
                            for i, v in enumerate((9,0,0,0,2)))
        following += ('    CALL MAIN_SUB_RECV\n    JP C,FAIL\n    LD (09000h),A\n') * 2
        main_source = main_source.replace('    LD A,1\n    LD (09002h),A', following + '    LD A,1\n    LD (09002h),A')
    if entry == 0x48f:
        following = ''
        if read_source == 'main':
            following += ''.join(f'    LD A,{v}\n    CALL MAIN_SUB_SEND{"_CONT" if i else ""}\n    JP C,FAIL\n'
                                 for i,v in enumerate((2,1,0,2,read_sector)))
        for _ in range(queries):
            if channel == 'main':
                following += '    LD A,6\n    CALL MAIN_SUB_SEND\n    JP C,FAIL\n'
            following += '    CALL MAIN_SUB_RECV\n    JP C,FAIL\n    LD (09000h),A\n'
        if poll:
            assert channel == 'main'
            # 12をまだ出さず受信準備だけ上げてもデータが出ないことを確認。
            following += '    CALL MAIN_SUB_RECV\n    JP NC,FAIL\n'
        if read_sector <= 16:
            if channel != 'entry':
                following += '    LD A,012h\n    CALL MAIN_SUB_SEND\n    JP C,FAIL\n'
            following += ('    LD HL,09000h\n    CALL MAIN_SUB_RECV_PAIR\n    JP C,FAIL\n') * 128
        main_source = main_source.replace('    LD A,1\n    LD (09002h),A', following + '    LD A,1\n    LD (09002h),A')
        response_size = queries + (256 if read_sector <= 16 else 0)
    main = assemble(case / 'main.asm', main_source)
    (case / 'N88.ROM').write_bytes(main + bytes(0x8000-len(main)))
    image = bytearray(rom)
    if mode == 'INDIRECT' and fault:
        image[0x2db] += 1
    if mode == 'RST' and fault:
        image[entry:entry+4] = bytes((0,)) + image[entry:entry+3]
    if mutation == 'dispatch':
        image[a.labels['ENTRY_REQUEST']] = 0xc9
    elif mutation == 'return':
        # 正しい応答のあと、通常の要求待ちへ流す故障。
        for label in ('SUB_REQUEST_RETURN', 'REQUEST_DONE'):
            pc = a.labels[label]
            assert image[pc:pc+3] == bytes((0xf7, (sub.ENTRY_REQUEST_ACTIVE & 255) | 0xc0, 0xc0))
            image[pc+2] = 0
    elif mutation in ('flags', 'status_or', 'carry', 'status_mask'):
        if mutation == 'flags':
            pc = next(pc for kind, pc, size, text in a._emit_asm
                      if kind == 'instr' and text == 'AND A')
            image[pc] = 0xb7          # Hだけを壊す
        elif mutation == 'status_or':
            pc = next(pc for kind, pc, size, text in a._emit_asm
                      if kind == 'instr' and text == 'OR (HL)')
            image[pc] = 0            # ST1を含めない旧推定を検出
        elif mutation == 'status_mask':
            pc = a.labels['ENTRY_FDC_RESULT']
            pos = image.index(bytes((0xe6, 0xc0)), pc)
            image[pos:pos+2] = bytes(2)  # ヘッド1を異常にする旧規則
        else:
            image[a.labels['_entry_result_error']] = 0
    elif mutation in ('cylinder', 'device', 'c_limit', 'd_limit', 'motor', 'seek_flags', 'sense'):
        if mutation == 'cylinder':
            pc = a.labels['_entry_seek_motor']
            pos = image.index(bytes((0xb7, 0x1f)), pc)
            image[pos+1] = 0
        elif mutation == 'device':
            pc = a.labels['ENTRY_SEEK']
            pos = image.index(bytes((0x79, 0xe7)), pc)
            image[pos] = 0xaf
        elif mutation == 'c_limit':
            pc = a.labels['ENTRY_SEEK']
            image[pc+3:pc+5] = bytes(2)
        elif mutation == 'd_limit':
            pc = a.labels['_entry_seek_motor']
            pos = image.index(bytes((0xfe, 0x7f)), pc)
            image[pos+2:pos+4] = bytes(2)
        elif mutation == 'motor':
            pc = a.labels['ENTRY_SEEK']
            pos = image.index(bytes((0xe6, 8)), pc)
            image[pos+1] = 0
        elif mutation == 'sense':
            image[a.labels['_entry_seek_sense']] = 0xc9
        else:
            pc = a.labels['_entry_seek_sense']
            pos = image.index(bytes((0xaf, 0xc9)), pc)
            image[pos] = 0x3c
    elif mutation == 'seek_register':
        # RAM上のラッパーで正しいSEEKの後にHLだけを壊す。
        image[0x7d6:0x7d9] = bytes((0xc3, 0x00, 0x7b))
    elif mutation in ('read_skip', 'read_arg', 'read_data'):
        pc = a.labels['ENTRY_READ']
        if mutation == 'read_skip':
            image[pc] = 0xc9
        elif mutation == 'read_arg':
            pos = image.index(bytes((0x73,)), pc)
            image[pos] = 0x72         # Rの代わりにT
        else:
            pc = a.labels['_bulk_read_byte']
            pos = image.index(bytes((0x77,)), pc)
            image[pos] = 0           # RAMへの格納を省く
    elif mutation == 'read_state':
        pc = a.labels['_general_read_buffer']
        assert image[pc:pc+2] == bytes((0x3e, 6))
        image[pc+1] = 1             # 読めても06/12待ちにならない旧状態
    elif mutation == 'status_data':
        pc = a.labels['_post_read_received_06']
        target = a.labels['_post_read_received_12']
        image[pc:pc+3] = bytes((0xc3, target & 255, target >> 8))
    elif mutation == 'status_gate':
        pc = a.labels['_post_read_received_06']
        pos = image.index(bytes((0xf7, (sub.DATA_RESPONSE_CLOSED & 255) | 0x80)), pc)
        image[pos:pos+2] = bytes(2)  # 状態応答後の自動送出を再び許す故障
    (case / 'DISK.ROM').write_bytes(image)
    args = [str(repo / 'tools/harness/frontend/q88measure'), '--core', str(core),
            '--rom-dir', str(case), '--frames', '600' if sweep or entry == 0x2d5 else '120', '--sub-cpu-mode', '2',
            '--disk', str(disk), '--io-log', str(case / 'io'),
            '--mem-write-log', str(case / 'mem'), '--mem-write-range', '9000-9003']
    if disk2:
        args += ['--disk2', str(disk)]
    # 未帰還の陰性対照では回収地点（最初の報告送信）自体へ届かない。
    if entry in (0x263, 0x6a6) and expected_return and not fault:
        args += ['--sub-snapshot', str(case / 'snap'), '--sub-snapshot-at-fc', '0']
    result = subprocess.run(args, capture_output=True, timeout=120)
    if result.returncode:
        # 画面本文を表示せず、フロントエンドの診断だけを報告する。
        errors = [line for line in result.stderr.decode(errors='replace').splitlines()
                  if line.startswith('[q88measure]')]
        raise AssertionError(f'{name}: 実行器失敗 rc={result.returncode} {errors}')
    writes = []
    for line in (case / 'mem').read_text().splitlines():
        m = re.fullmatch(r'\s*\d+\s+\d+\s+[0-9a-fA-F]+\s+(900[0123])\s+([0-9a-fA-F]{2})\s*', line)
        if m:
            writes.append((int(m[1], 16), int(m[2], 16)))
    report = bytes(v for addr, v in writes if addr in (0x9000, 0x9001))
    done = (0x9002, 1) in writes
    events = []
    for line in (case / 'io').read_text().splitlines():
        m = re.match(r'\s*\d+\s+\d+\s+\d+\s+sub\s+(IN|OUT)\s+([0-9a-fA-F]{4})\s+([0-9a-fA-F]{2})\s+([0-9a-fA-F]{4})', line)
        if m:
            events.append((m[1], int(m[2], 16)&255, int(m[3], 16), int(m[4],16)))
    # ロード/実行要求受信の最後(0D,78,00)に対応するDAC解除で起動I/Oを除く。
    starts = [i for i, e in enumerate(events) if e[:3] == ('OUT', 0xff, 0x0c)]
    assert len(starts) >= 1 + len(commands), f'{name}: プローブをロードできない'
    events = events[starts[len(commands)] + 1:]
    if fault or mutation:
        # 正常契約を満たさないことを後段の同じ判定で検証する。
        return done, report, events
    if not expected_return:
        assert not done and not report, f'{name}: 待機せず戻った'
        return done, report, events
    assert done and len(report) == count + response_size + (2 if entry == 0xed else 0), f'{name}: 完了/長さ不一致 {done}/{len(report)}'
    if entry in (0x263, 0x6a6):
        regs = struct.unpack('<18H', (case / 'snap').read_bytes()[-36:])
        # このコアの通常EI/DIはIFF欄で検査する。
        assert (regs[14], regs[16]) == (int(iff), im), f'{name}: IFF/IM不一致'
    return done, report, events


def validate(entry, done, report, events, value, flags, d=0x23, c=0, sector=1,
             head=0, channel='entry', queries=1, read_sector=5, read_source='entry', poll=False,
             sectors=1):
    assert done
    if entry == 0x2d5:
        expected = b''.join(bytes(((d >> 1)*97 + s*57 + i*7 + 13) & 255 for i in range(256))
                            for s in range(sector, sector + sectors))
        assert report[17:] == expected, '02D5の格納データ不一致'
        commands = [v for direction,p,v,_ in events if direction == 'OUT' and p == 0xfb]
        assert commands == [15,0,d >> 1,8,4,0,0x46,(d & 1)*4,d >> 1,d & 1,sector,1,16,14,255], '02D5のFDC引数不一致'
        assert report[:6] == bytes((0,sectors,sector,d,0,0x40))
        assert report[12:14] == bytes((0x54,0))
        report = report[:17]
    if entry == 0x77b:
        assert report[:2] == bytes((0x81,0x42)), '077Bの送信データ不一致'
        report = report[2:]
        assert report[:6] == bytes((0x82,8,2,0,2,0x40))
        assert report[12:14] == bytes((0x54,2))
    if entry == 0xed:
        expected = (bytes((0x80,)) if value == 6 else
                    bytes(i ^ 0x5a for i in range(256)) if value == 0x12 else
                    bytes((0x31,0x82,0,0xff,0x55,0xa6)))
        assert report[-2:] == rom[:2], '帰還後の通常要求が失敗'
        report = report[:-2]
        assert report[:len(expected)] == expected, '要求応答がmainへ届かない'
        report = report[len(expected):]
    if entry == 0x263:
        assert len(report) == 25
        result = report[17:24]
        assert report[24] == 0xa5, '結果領域直後を破壊'
        report = report[:17]
        fdc = [(d,p,v) for d,p,v,_ in events if p in (0xfa,0xfb)]
        assert [v for d,p,v in fdc if d == 'OUT' and p == 0xfb] == [
            0x46,head << 2,0,head,sector,1,sector,0x0e,0xff]
        reads = [v for d,p,v in fdc if d == 'IN' and p == 0xfb]
        assert len(reads) == (256 if sector == 1 else 0) + 7 and result == bytes(reads[-7:])
        assert (result[0] >> 2) & 1 == head, 'ヘッド条件が成立していない'
        status = (result[0] & 0xc0) | result[1] | result[2]
        assert (status == 0) == (sector == 1), 'FDCの正常/異常が想定と異なる'
        assert [(d,p) for d,p,_ in fdc[-14:]] == [('IN',0xfa),('IN',0xfb)] * 7
        f, returned_a = report[12:14]
        assert returned_a == status, 'Aが(ST0 AND C0) OR ST1 OR ST2でない'
        assert bool(f & 4) == (status.bit_count() % 2 == 0), 'P/Vがパリティでない'
        assert bool(f & 1) == bool(status), 'Cyの正常/異常不一致'
        if not status:
            assert f & 0x50 == 0x50, '正常結果のZ/H不一致'
        assert report[15] == 0xa5, '結果領域直前を破壊'
    if entry == 0x6a6:
        assert report[:4] == bytes((0x42,0x81,0x24,0xe3))
        assert report[4:6] == bytes((0x56,0x34))
        assert report[12:14] == bytes((0x10,0x24))
        recv = [(d,p,v) for d,p,v,_ in events if p in (0xfc,0xff)]
        expected = []
        for v in (0x81,0x42,0xe3,0x24):
            expected += [('OUT',0xff,0x0b),('OUT',0xff,0x0a),('IN',0xfc,v),
                         ('OUT',0xff,0x0d),('OUT',0xff,0x0c)]
        assert recv[:len(expected)] == expected, '4バイト受信手順不一致'
    if entry == 0x18:
        assert sum(d == 'OUT' and p == 0xfd for d,p,_,_ in events) == 18
        assert report[0] == value
        report = report[1:]
    if entry == 0x48f:
        expected = (bytes((2 * 97 + read_sector * 57 + i * 7 + 13) & 255 for i in range(256))
                    if read_sector <= 16 else b'')
        assert len(report) == 17 + queries + len(expected)
        status = 0xc0 if expected else 0x81
        assert report[17:17+queries] == bytes((status,)) * queries, '06の状態応答が不一致'
        assert report[17+queries:] == expected, '12で全256バイトがmainに届かない'
        marks = [(i,v) for i,(direction,p,v,pc) in enumerate(events)
                 if direction == 'OUT' and p == 0xf9 and 0x7800 <= pc < 0x7a00]
        assert [v for _,v in marks] == ([0x60] + [0x61]*queries + ([0x62] if expected else [])
                                      if channel == 'entry' else
                                      [0x60] + [0x61]*queries if channel == 'mixed' else [0x60]), '06/12がRETしない'
        # 048F自体は送らず、戻ったあとの報告だけが17バイト。
        assert sum(direction == 'OUT' and p in (0xfc,0xfd)
                   for direction,p,_,_ in events[:marks[0][0]]) == 17
        start = marks[0][0] + 1
        if channel == 'main':
            ends = [i for i,(direction,p,v,_) in enumerate(events)
                    if i >= start and direction == 'IN' and p == 0xfc and v in (6,0x12)][1:]
            if not expected:
                ends.append(len(events))
        else:
            ends = [i for i,v in marks if v == 0x61]
        assert len(ends) == queries
        for end in ends:
            segment = events[start:end]
            outputs = [(p,v) for direction,p,v,_ in segment if direction == 'OUT' and p in (0xfc,0xfd)]
            assert outputs == [(0xfd,status)], '06が状態1バイト以外を送った'
            index = next(i for i,e in enumerate(segment) if e[:2] == ('OUT',0xfd))
            phases = [v for direction,p,v,_ in segment[index+1:] if direction == 'OUT' and p == 0xff]
            end_phases = [9,8] if channel == 'main' and not expected and end == len(events) else [9,8,11]
            assert phases[:len(end_phases)] == end_phases, '06の送信手順不一致'
            start = end + 1
        report = report[:17]
    assert len(report) == 17
    assert report[10:12] == bytes((0, 0x80)), 'SP不一致'
    if entry in (0x10, 0x18, 0x20, 0x2a4, 0x2a7, 0x2b4, 0x35b, 0x263):
        assert report[:6] == bytes((0x34,0x12,0x45,0x23,0x56,0x34))
    if entry in (0x10, 0x18, 0x20, 0x2a4, 0x2a7, 0x2b4, 0x263, 0x6a6):
        assert report[6:10] == bytes((0x67,0x45,0x78,0x56))
        assert report[16] == 0x3a
    if entry == 0x10:
        assert report[13] == 0x6d
    if entry in (0x20, 0x2a4, 0x2a7):
        assert report[12:14] == bytes((flags, value)), 'AF不一致'
        assert report[15] == (value if entry == 0x2a4 else 0xa5)
        fdc = [(d,p,v) for d,p,v,pc in events if p in (0xfa,0xfb)]
        assert fdc and fdc[0][:2] == ('IN', 0xfa)
        assert [(d,p,v) for d,p,v in fdc if p == 0xfb] == [('OUT',0xfb,value)]
    if entry == 0x2b4:
        assert report[12:14] == bytes((0x44,0))
        assert not any(p in (0xf7,0xf8,0xfa,0xfb) for _,p,_,_ in events)
    if entry == 0x35b:
        # 自作ROMは入口でXOR Aを実行する。+1でこれを飛ばすとFが入力値のまま残る。
        # Fの一般的な公式規約ではなく、既知入力に対する自作版の回帰検査。
        assert report[12] == 0x44, '035B: F不一致'
        outputs = [v for d,p,v,_ in events if d == 'OUT' and p == 0xf7]
        assert outputs == [report[13]]
        assert report[14] != 0xa5  # 書込値の関係そのものは仕様未確定
    if entry == 0x7d6:
        assert report[:6] == bytes((c, 0x12, 0x45, d, 0x56, 0x34)), 'BC/DE/HLを破壊'
        assert report[13] == 0 and report[12] & 0x44 == 0x44, 'A/Z/PV不一致'
        operations = [(p,v) for direction,p,v,_ in events
                      if direction == 'OUT' and p in (0xf8,0xfb)]
        expected = [] if c >= 4 else [(0xf8, 7 if d < 0x3f else 15)]
        if c < 4 and d < 0x7f:
            expected += [(0xfb,15), (0xfb,c), (0xfb,d >> 1), (0xfb,8)]
        expected += [(0xfb,4), (0xfb,c)]
        assert operations == expected, 'シーク条件/装置/FDC手順不一致'
    if entry == 0x48f:
        commands = [v for direction,p,v,_ in events if direction == 'OUT' and p == 0xfb]
        assert commands == [15,0,2,8,4,0] + [0x46,0,2,0,read_sector,1,16,14,255] * (1 if expected else 9), '読みのFDC引数/回数不一致'
        if not expected:
            assert sum(direction == 'OUT' and p in (0xfc,0xfd)
                       for direction,p,_,_ in events) == 17 + queries, '異常時にデータを送った'
            return
        fdc = [(direction,p,v) for direction,p,v,_ in events if p in (0xf7,0xf8,0xfb)]
        assert fdc[:4] == [('OUT',0xf8,7),('OUT',0xfb,15),('OUT',0xfb,0),('OUT',0xfb,2)]
        read_start = fdc.index(('OUT',0xfb,0x46))
        assert fdc[read_start-1] == ('OUT',0xf7,8), 'READ前のF7なし'
        reads = [v for direction,p,v in fdc if direction == 'IN' and p == 0xfb]
        assert len(reads) == 2 + 1 + 256 + 7, 'FDC読出し回数不一致'
        assert reads[3:259] == list(expected), 'FDC実データ不一致'
        tail = fdc[read_start+9:]
        assert tail[256][0:2] == ('IN',0xf8), 'データ直後のTCなし'
        assert tail[257:] == [('IN',0xfb,v) for v in reads[-7:]], '結果後に余分なFDC操作'


for entry in (*public, 0x2a4):
    value = 6 if entry == 0xed else (4 if entry in (0x20,0x2a4,0x2a7) else 0x35)
    flags = 1
    args = dict(value=value, flags=flags, disk2=entry == 0x48f)
    result = run(entry, **args)
    validate(entry, *result, value, flags)
    result = run(entry, fault=True, **args)
    try:
        validate(entry, *result, value, flags)
    except (AssertionError, IndexError):
        pass
    else:
        raise AssertionError(f'{entry:04X}: 入口+1故障を検出できない')
    print(f'{entry:04X}: RAMプローブ・レジスタ・I/O・入口+1故障 PASS', flush=True)
for mode, d, sectors, sector in (('CALL', 1, 16, 1), ('CALL', 2, 5, 1),
                                  ('JP', 0x25, 2, 3)):
    validate(0x2d5, *run(0x2d5, mode=mode, d=d, sectors=sectors, sector=sector),
             0x35, 1, d=d, sectors=sectors, sector=sector)
print('02D5: CALL/JP・ヘッド0/1・複数セクタの実媒体読込み PASS', flush=True)
# ROM内のポインタをRAMプローブが読み、CALL経由で入口へ移る。
result = run(0x7d6, mode='INDIRECT', disk2=True)
validate(0x7d6, *result, 0x35, 1)
result = run(0x7d6, mode='INDIRECT', fault=True, disk2=True)
try:
    validate(0x7d6, *result, 0x35, 1)
except (AssertionError, IndexError):
    pass
else:
    raise AssertionError('02DB: ポインタ+1故障を検出できない')
print('02DB: 間接CALL・ポインタ+1故障 PASS', flush=True)
for entry in (0x10,0x18,0x20):
    value = 4 if entry == 0x20 else 0x35
    validate(entry, *run(entry, mode='RST', value=value), value, 1)
for entry in (0xed,0x2a7,0x48f,0x7d6):
    value = 6 if entry == 0xed else 4
    validate(entry, *run(entry, mode='JP', value=value, disk2=True), value, 1)
# 全A×F=00/01の確定範囲を一つのRAMプローブで連続検査する。
done, report, events = run(0x2b4, sweep=True)
for index in range(512):
    validate(0x2b4, done, report[index*17:(index+1)*17], events, index & 255, index >> 8)
print('02B4: 全256入力×F=00/01・全512回の保存レジスタ PASS', flush=True)
# 出力値とFの一般則は未確定なので、測定範囲内での入力非依存だけを検査。
baseline = None
for value in (0,1,0x35,0x80,0xff):
    for flags in (0,1,0x40,0xff):
        result = run(0x35b, value=value, flags=flags, mode='JP')
        validate(0x35b, *result, value, flags)
        if baseline is None:
            baseline = result[1]
        assert result[1] == baseline
print('035B: 既知20入力の戻り値一致・F7出力 PASS', flush=True)
for entry in (0x263, 0x6a6):
    for iff in (False, True):
        if entry == 0x263 and iff:
            continue  # 保留IRQのない命令経路は上の静的検査で確認
        for im in (0, 1, 2):
            if not iff and im == 0:
                continue  # 上の通常腕と同じ
            validate(entry, *run(entry, iff=iff, im=im), 0x35, 1)
_, _, events = run(0x6a6, received=(0x81,0x42,0xe3), expected_return=False)
assert sum(d == 'IN' and p == 0xfc for d,p,_,_ in events) == 3
assert sum(d == 'OUT' and p == 0xff and v == 0x0c for d,p,v,_ in events) == 3
print('0263/06A6: IFF・IM保存、06A6の3バイト待機 PASS', flush=True)
for entry in (0x20,0x2a4,0x2a7):
    validate(entry, *run(entry, value=0x80, flags=0xff), 0x80, 0xff)

# 要求応答とRET、各入口の独立した規約を個別に壊す。
for value in (6, 9, 0x12, 0x15):
    for mode in ('CALL', 'JP'):
        validate(0xed, *run(0xed, value=value, mode=mode, flags=0xff), value, 0xff)
    for mutation in ('dispatch', 'return'):
        result = run(0xed, value=value, mutation=mutation)
        try:
            validate(0xed, *result, value, 1)
        except (AssertionError, IndexError):
            pass
        else:
            raise AssertionError(f'00ED {value:02X}: {mutation}故障が通過')
print('00ED: 06/09/12/15応答・CALL/JP帰還・ディスパッチ/RET故障 PASS', flush=True)
def reject_fault(entry, mutation, **options):
    result = run(entry, mutation=mutation, **options)
    try:
        validate(entry, *result, 0x35, 1, **options)
    except (AssertionError, IndexError):
        return
    raise AssertionError(f'{entry:04X}: {mutation}故障が通過')

for head in (0, 1):
    for sector in (1, 17):
        validate(0x263, *run(0x263, sector=sector, head=head), 0x35, 1,
                 sector=sector, head=head)
reject_fault(0x263, 'flags')
reject_fault(0x263, 'status_or', sector=17)
reject_fault(0x263, 'carry', sector=17)
reject_fault(0x263, 'status_mask', head=1)
for c in (0, 1, 3, 4, 5, 0xff):
    for d in (0, 1, 2, 0x3f, 0x7e, 0x7f, 0x80, 0xff):
        validate(0x7d6, *run(0x7d6, c=c, d=d, disk2=True), 0x35, 1, c=c, d=d)
for mutation, options in (
        ('cylinder', {}), ('device', {'c':1}), ('c_limit', {'c':4}),
        ('d_limit', {'d':0x7f}), ('motor', {'d':0x80}),
        ('sense', {}), ('seek_flags', {}), ('seek_register', {})):
    reject_fault(0x7d6, mutation, **options)
for mutation in ('read_skip', 'read_arg', 'read_data', 'read_state', 'status_data'):
    reject_fault(0x48f, mutation)
for channel in ('entry', 'main', 'mixed'):
    for queries in (1, 2):
        validate(0x48f, *run(0x48f, channel=channel, queries=queries), 0x35, 1,
                 channel=channel, queries=queries)
    for mutation in ('read_state', 'status_data'):
        reject_fault(0x48f, mutation, channel=channel)
    validate(0x48f, *run(0x48f, channel=channel, read_sector=17), 0x35, 1,
             channel=channel, read_sector=17)
for read_sector in (5, 17):
    options = dict(channel='main', read_source='main', read_sector=read_sector)
    validate(0x48f, *run(0x48f, **options), 0x35, 1, **options)
validate(0x48f, *run(0x48f, channel='main', poll=True), 0x35, 1, channel='main', poll=True)
reject_fault(0x48f, 'status_gate', channel='main', poll=True)
print('0263ヘッド0/1の正常・異常・07D6境界48条件・048F→06→12の実通信と再照会・故障注入 PASS', flush=True)
# 容量削減したバルク経路も、自作媒体の2セクタとFDC引数で独立に検査。
for mutation in (None, 'read_data'):
    done, report, events = run(a.labels['_bulk_read_do'], bulk=True, mutation=mutation)
    expected = b''.join(bytes((2*97 + sector*57 + i*7 + 13) & 255 for i in range(256))
                        for sector in (3, 4))
    commands = [v for direction,p,v,_ in events if direction == 'OUT' and p == 0xfb]
    assert done and len(report) == 17+512 and report[10:12] == bytes((0,0x80))
    assert commands == [15,0,2,8,4,0,0x46,0,2,0,3,1,4,14,255]
    assert (report[17:] == expected) == (mutation is None), 'バルク内容/格納故障の検出不一致'
print('容量削減: バルク2セクタ・FDC引数・格納故障 PASS', flush=True)
print(f'sub_rom_entry_selftest: PASS（使用{used}B、残り{0x800-used}B）', flush=True)
