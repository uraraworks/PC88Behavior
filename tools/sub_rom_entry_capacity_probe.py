#!/usr/bin/env python3
"""B123の未実装2入口をメモリ内で仮組立てし、容量不足を再現する。

ROMファイルは出力しない。動作検証済み実装として扱わない。
51Bの共通処理利用案について、077B直置きと空白への移動も比較する。
"""
from pathlib import Path
import sys
import types

source_path = Path(__file__).resolve().parents[1] / 'src/l3_service/make_subrom.py'
sys.path.insert(0, str(source_path.parent))
source = source_path.read_text()


def trial(move_multi, pair_layout):
    text = source
    movable = []
    if move_multi:
        movable.append('("ENTRY_READ_MULTI", "ENTRY_SEND_PAIR")')
    if pair_layout == 'movable':
        movable.append('("ENTRY_SEND_PAIR", "ENTRY_FDC_RESULT")')
    if movable:
        marker = '    for start, end in (("FDC_READ_256",'
        assert text.count(marker) == 1
        text = text.replace(marker, '    for start, end in (' +
                            ',\n                       '.join(movable) +
                            ',\n                       ("FDC_READ_256",')
    if pair_layout == 'inline':
        marker = '    for start, end in (("ENTRY_FDC_RESULT",'
        assert text.count(marker) == 1
        text = text.replace(marker,
                            '    for start, end in (("ENTRY_SEND_PAIR", "ENTRY_FDC_RESULT"),\n'
                            '                       ("ENTRY_FDC_RESULT",')
    module = types.ModuleType('b123_capacity_trial')
    module.__file__ = str(source_path)
    exec(compile(text, str(source_path), 'exec'), module.__dict__)
    original = module.emit_result_entries
    baseline_size = module.build_subrom().logical_code_size if not movable and pair_layout == 'linear' else None

    def additions(a):
        a.label('ENTRY_READ_MULTI')
        a.push_bc(); a.push_de(); a.push_hl()
        a.call('ENTRY_SEEK'); a.call('F7_PULSE')
        a.ld_a_e(); a.ld_mem_a(module.REQ_HDR + 6)
        a.ld_a_d(); a.and_a(1); a.ld_mem_a(module.REQ_H)
        a.rlca(); a.rlca(); a.ld_mem_a(module.REQ_UNIT_HEAD)
        a.ld_a_d(); a.or_a(); a.rra(); a.ld_mem_a(module.REQ_HDR + 4)
        a.ld_a_b(); a.add_a_h(); a.ld_d_a(); a.ld_e(16)
        a.call('FDC_READ_SECTORS')
        a.pop_hl(); a.pop_de(); a.pop_bc()
        a.xor_a(); a.and_reg_a(); a.ret()
        a.label('ENTRY_SEND_PAIR')
        # SEND_DATA_ENDのANDによるA=0/F=54を引き継ぐ案。
        a.call('SEND_BUFFER_PAIR'); a.dec_de(); a.ld_a(2); a.ret()
        return original(a)

    module.emit_result_entries = additions
    module.PINNED_ENTRIES.update({0x2D5: 'ENTRY_READ_MULTI', 0x77B: 'ENTRY_SEND_PAIR'})
    asm = module.build_subrom()
    asm.resolve()
    if baseline_size is not None:
        assert asm.logical_code_size - baseline_size == 51
    used = len(asm.code)
    print(f'02D5移動={move_multi} 077B配置={pair_layout}: {used}B / 超過{max(0, used - 2048)}B')
    return used


if __name__ == '__main__':
    best = min(trial(move, pair) for move in (False, True)
               for pair in ('linear', 'movable', 'inline'))
    print(f'最小仮組立={best}B、0x800窓に対する不足={max(0, best - 2048)}B')
