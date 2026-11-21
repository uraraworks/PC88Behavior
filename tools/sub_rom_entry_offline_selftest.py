#!/usr/bin/env python3
"""既存の固定入口を自作CPU・合成FDCだけで検査する。外部素材を読まない。"""
from collections import deque
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/l3_service'))
from subrom_atn_selftest import CPU, sub


class FDC:
    def __init__(self, sectors=1):
        self.commands, self.pending, self.results = [], [], deque()
        self.data = deque()
        self.sectors = sectors
        self.pattern = bytes((i * 37 + 19) & 255 for i in range(256 * sectors))
        self.cylinder = 0

    def read(self, port):
        if port == 0xFA:
            return 0xC0 if self.data or self.results else 0x80
        if port == 0xFB:
            queue = self.data if self.data else self.results
            assert queue, '準備されていないFDCデータを読んだ'
            return queue.popleft()
        assert port == 0xF8
        assert not self.data, '全データを読む前にTCを発行した'
        return 0

    def write(self, port, value):
        if port in (0xF7, 0xF8):
            return
        assert port == 0xFB, (port, value)
        self.pending.append(value)
        command = self.pending[0]
        count = {0x0F: 3, 0x08: 1, 0x04: 2, 0x46: 9}[command]
        if len(self.pending) != count:
            return
        packet = self.pending
        self.commands.append(packet)
        self.pending = []
        assert not self.results and not self.data
        if command == 0x0F:
            self.cylinder = packet[2]
        elif command == 0x08:
            self.results.extend((0x20, self.cylinder))
        elif command == 0x04:
            self.results.append(0x38)
        else:
            self.data.extend(self.pattern)
            self.results.extend((0, 0, 0, *packet[2:6]))


def invoke(rom, entry, bc=0xA500, de=0x235A, hl=0x6543, peer=None):
    cpu = CPU(rom, peer)
    for index, pair in ((0, bc), (2, de), (4, hl)):
        cpu.put_pair(index, pair)
    cpu.r[7], cpu.f = 0x81, 0xFF
    cpu.push(0x7000)
    cpu.run(entry, 0x7000)
    assert cpu.sp == 0x7FFE, '入口のスタック復元失敗'
    return cpu


def check_seek(rom):
    # 境界前後だけでなくD全域。C>=4はSEEK/F8を出さずSENSEだけ行う。
    for c in (0, 1, 3, 4, 0x80, 0xFF):
        for d in range(256):
            peer = FDC()
            cpu = invoke(rom, 0x7D6, 0xA500 | c, d * 256 + 0x5A, peer=peer)
            expected = []
            if c < 4 and d < 0x7F:
                expected = [[0x0F, c, d >> 1], [8]]
            assert peer.commands == expected + [[4, c]], (c, d)
            assert [(p, v) for p, v in cpu.outputs if p == 0xF8] == (
                [(0xF8, 7 if d < 0x3F else 15)] if c < 4 else [])
            assert (cpu.pair(0), cpu.pair(2), cpu.pair(4)) == (
                0xA500 | c, d * 256 + 0x5A, 0x6543)
            assert (cpu.r[7], cpu.f) == (0, 0x44)


def main():
    rom, used = sub.build()
    check_seek(rom)
    # 圧縮したF8閾値を1だけ壊す陽性対照。
    broken = bytearray(rom)
    site = sub._LAST_ASM.labels['ENTRY_SEEK'] + 6
    assert broken[site:site + 2] == bytes((0xC6, 0xC1))
    broken[site + 1] = 0xC0
    try:
        check_seek(broken)
    except AssertionError:
        pass
    else:
        raise AssertionError('F8閾値の故障を検出できない')
    for entry in (0x2B4, 0x35B):
        cpu = invoke(rom, entry)
        assert cpu.pair(0) == 0xA500 and cpu.pair(2) == 0x235A
        assert cpu.pair(4) == 0x6543 and cpu.f == 0x44
        assert cpu.r[7] == (8 if entry == 0x35B else 0)
        assert cpu.outputs == ([(0xF7, 8)] if entry == 0x35B else [])
    for result, af in (((0, 0, 0, 1, 0, 1, 1), (0, 0x54)),
                       ((0x40, 0, 0, 1, 0, 1, 1), (0x40, 0x01))):
        peer = FDC()
        peer.results.extend(result)
        cpu = invoke(rom, 0x263, peer=peer)
        assert bytes(cpu.mem[0x7F0D:0x7F14]) == bytes(result)
        assert (cpu.r[7], cpu.f) == af
        assert (cpu.pair(0), cpu.pair(2), cpu.pair(4)) == (0xA500, 0x235A, 0x6543)
    for track in (1, 2, 0x25):
        peer = FDC()
        cpu = CPU(rom, peer)
        cpu.put_pair(0, 0x0100)
        cpu.put_pair(2, track * 256 + 3)
        cpu.mem[sub.LOGICAL_TRACK_FLAGS] = 1
        cpu.push(0x7000)
        cpu.run(0x48F, 0x7000)
        assert cpu.sp == 0x7FFE
        assert bytes(cpu.mem[sub.SECTOR_BUF:sub.SECTOR_BUF + 256]) == peer.pattern
        assert peer.commands == [[15, 0, track >> 1], [8], [4, 0],
                                 [0x46, (track & 1) * 4, track >> 1,
                                  track & 1, 3, 1, 16, 14, 255]]
    print(f'PASS: 既存固定入口・SEEK 1536条件・F8故障検出・048F合成読出し（{used}/2048B）')


if __name__ == '__main__':
    main()
