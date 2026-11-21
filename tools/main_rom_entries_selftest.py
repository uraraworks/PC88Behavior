#!/usr/bin/env python3
"""公開入口生成と、生成の有無によるROM一致を検査する。"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run():
    with tempfile.TemporaryDirectory(prefix='main-entries-') as temp:
        generated, baseline = Path(temp) / 'generated', Path(temp) / 'baseline'
        subprocess.run([sys.executable, str(ROOT / 'src/build_main_rom.py'), str(generated)],
                       check=True, stdout=subprocess.DEVNULL)
        # 同じソース・同じ条件で一覧出力のみを無効にし、全ROMをバイト比較する。
        code = ('import sys; sys.path.insert(0, "src"); import build_main_rom as b; '
                'b.write_public_entries = lambda *args: None; '
                'sys.argv = ["build_main_rom.py", sys.argv[1]]; b.main()')
        subprocess.run([sys.executable, '-c', code, str(baseline)], cwd=ROOT,
                       check=True, stdout=subprocess.DEVNULL)
        roms = {p.name for p in baseline.glob('*.ROM')}
        assert roms and roms == {p.name for p in generated.glob('*.ROM')}
        for name in roms:
            assert (generated / name).read_bytes() == (baseline / name).read_bytes(), name
        data = json.loads((generated / 'N88.entries.json').read_text(encoding='utf-8'))
        addresses = data['main']
        assert data['version'] == 1 and data['source'].startswith('PC88Behavior ')
        assert addresses == sorted(set(addresses))
        assert all(type(a) is int and 0 <= a < len((generated / 'N88.ROM').read_bytes()) for a in addresses)
        spec = (ROOT / 'docs/spec/main-rom-entry.md').read_text(encoding='utf-8')
        table = spec.split('## 1. 入口一覧（観測）', 1)[1].split('\n###', 1)[0]
        expected = {int(x, 16) for x in re.findall(r'^\|\s*([0-9A-F]{4})\s*\|', table, re.M)}
        assert expected and expected <= set(addresses), expected - set(addresses)
        assert set(range(0, 0x40, 8)) | {0x66} <= set(addresses)
    print('公開入口とROM一致: OK')


if __name__ == '__main__':
    run()
