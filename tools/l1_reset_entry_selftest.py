#!/usr/bin/env python3
"""自作L1と、指定された本番main ROMのリセット入口を検査する。"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src" / "l1_ipl"))
import make_ipl_rom


def check(rom, main):
    assert len(rom) == 0x8000
    assert rom[:4] == bytes.fromhex("F3 C3 A0 01")  # DI; JP 01A0
    assert rom[0x1A0:0x1A3] == bytes.fromhex("31 C8 F3")  # LD SP,F3C8
    assert rom[0x1A3] == 0xC3  # JP MAIN
    assert int.from_bytes(rom[0x1A4:0x1A6], "little") == main
    assert rom[4:7] == bytes([0xC3, main & 255, main >> 8])


for stage in (None, "P0", "P2", "P3", "P4"):
    rom, _, _ = make_ipl_rom.build_n88(stage)
    check(rom, make_ipl_rom._LAST_ASM.labels["MAIN"])

if len(sys.argv) > 1:
    import json
    rom = pathlib.Path(sys.argv[1]).read_bytes()
    labels = json.loads(pathlib.Path(sys.argv[2]).read_text())["labels"]
    assert labels["RESET_STUB"] == 0x1A0
    check(rom, labels["MAIN"])

print("PASS: リセット入口・スタック・開始先")
