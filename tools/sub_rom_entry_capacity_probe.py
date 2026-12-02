#!/usr/bin/env python3
"""B123/B132の実装済み入口と0x800フェッチ窓を、自作ROMだけで検査する。

旧版の51B追加仮組立（最小2074B）は実装前の見積りだった。
現在は共通化・直置き・空白配置を含む本番ビルドを検査する。
ROM/媒体ファイルを読み書きしない。
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/l3_service'))
import make_subrom as sub


def main():
    rom, used = sub.build()
    a = sub._LAST_ASM
    assert a.labels['ENTRY_UNIT_HEAD'] == 0x040E
    for addr, target in ((0x002A, 'SUB_REQUEST_PUBLIC_RETURN'),
                         (0x0045, 'ENTRY_FDC_RESULT')):
        assert rom[addr] == 0xC3
        assert int.from_bytes(rom[addr + 1:addr + 3], 'little') == a.labels[target]
    assert a.labels['ENTRY_READ_MULTI'] == 0x02D5
    assert a.labels['ENTRY_SEND_PAIR'] == 0x077B
    assert rom[0x02DB:0x02DD] == bytes((0xD6, 0x07))
    assert used <= sub.SUB_ROM_FETCH_WINDOW
    assert not sub.find_fetch_window_straddles(a)
    assert not sub.find_out_of_window_blocks(a)
    print(f'PASS: 002A/0045/040E/02D5/077B実装 {used}/2048B、空き{2048 - used}B'
          f'（旧最小仮組立2074Bから{2074 - used}B削減）')


if __name__ == '__main__':
    main()
