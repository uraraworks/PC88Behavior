#!/usr/bin/env python3
"""自作ROMだけで0x12/0x15のATN境界・送出時間・容量圧縮を検査する。"""
from pathlib import Path
import hashlib
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_subrom as sub


class CPU:
    """検査経路のZ80命令をバイト列から実行する。未知命令は失敗する。"""

    def __init__(self, rom, io=None):
        self.mem = bytearray(65536)
        self.mem[:len(rom)] = rom
        self.r = [0] * 8              # B,C,D,E,H,L,(HL),A
        self.f = 0
        self.pc, self.sp = 0, 0x7FFE
        self.io = io
        self.outputs = []
        self.tstates = 0
        self.events = []

    def pair(self, i):
        return self.r[i] * 256 + self.r[i + 1]

    def put_pair(self, i, value):
        self.r[i:i + 2] = [(value >> 8) & 255, value & 255]

    def byte(self):
        v = self.mem[self.pc]
        self.pc = (self.pc + 1) & 65535
        return v

    def word(self):
        lo = self.byte()
        return lo | self.byte() << 8

    def read16(self, addr):
        return self.mem[addr] | self.mem[(addr + 1) & 65535] << 8

    def write16(self, addr, v):
        self.mem[addr] = v & 255
        self.mem[(addr + 1) & 65535] = v >> 8

    def push(self, v):
        self.sp = (self.sp - 2) & 65535
        self.write16(self.sp, v)

    def pop(self):
        v = self.read16(self.sp)
        self.sp = (self.sp + 2) & 65535
        return v

    def get(self, i):
        return self.mem[self.pair(4)] if i == 6 else self.r[i]

    def put(self, i, v):
        if i == 6:
            self.mem[self.pair(4)] = v
        else:
            self.r[i] = v

    def logic(self, value, half=0):
        self.r[7] = value & 255
        self.f = ((value & 0xA8) | (0x40 if value == 0 else 0)
                  | (4 if value.bit_count() % 2 == 0 else 0) | half)

    def cond(self, n):
        return (not self.f & 0x40, bool(self.f & 0x40),
                not self.f & 1, bool(self.f & 1))[n]

    def cycles(self, op):
        """公開Z80命令のT数。分岐は実行前のフラグ/レジスタから数える。"""
        if 0x40 <= op < 0x80:
            return 7 if (op & 7) == 6 or (op >> 3) & 7 == 6 else 4
        if op & 0xC7 == 6:
            return 10 if (op >> 3) & 7 == 6 else 7
        if op in (1, 0x11, 0x21, 0x31):
            return 10
        if op in (3, 0x13, 0x23, 0x0B, 0x1B, 0x2B):
            return 6
        if op & 0xC6 == 4:
            return 11 if (op >> 3) & 7 == 6 else 4
        if op in (0x12, 0x1A, 0xB6, 0xBE):
            return 7
        if op in (0x22, 0x2A):
            return 16
        if op in (0x32, 0x3A):
            return 13
        if op in (0xC6, 0xE6, 0xF6, 0xFE):
            return 7
        if op == 0xCB:
            return 15 if self.mem[self.pc] & 7 == 6 else 8
        if op in (0xC5, 0xD5, 0xE5, 0xF5):
            return 11
        if op in (0xC1, 0xD1, 0xE1, 0xF1, 0xC9):
            return 10
        if op == 0xE3:
            return 19
        if op in (0xC3, 0xC2, 0xCA, 0xD2, 0xDA):
            return 10
        if op == 0xCD:
            return 17
        if op == 0x10:
            return 13 if self.r[0] != 1 else 8
        if op in (0x18, 0x20, 0x28, 0x30, 0x38):
            return 12 if op == 0x18 or self.cond((op >> 3) & 3) else 7
        if op in (0xC0, 0xC8, 0xD0, 0xD8):
            return 11 if self.cond((op >> 3) & 3) else 5
        if op & 0xC7 == 0xC7:
            return 11
        if op == 0xE9:
            return 4
        if op == 0xED:
            return {0x4D: 14, 0x52: 15}.get(self.mem[self.pc], 8)
        if op in (0xDB, 0xD3, 0x19):
            return 11
        if op in (0, 7, 0x0F, 0x1F, 0xB0, 0xB1, 0xB3, 0xB7,
                  0xAF, 0xA7, 0xB8, 0xBA, 0xBB, 0xBC, 0xEB, 0xF3, 0xFB,
                  0x80, 0x84, 0x9F, 0x37):
            return 4
        if op == 0xA6:
            return 7
        raise AssertionError(f'未対応時間 {op:02X} at {self.pc - 1:04X}')

    def run(self, start, stop, limit=400000):
        self.pc = start
        for _ in range(limit):
            if self.pc == stop:
                return
            pc, op = self.pc, self.byte()
            self.tstates += self.cycles(op)
            if op == 0:
                pass
            elif 0x40 <= op < 0x80 and op != 0x76:
                self.put((op >> 3) & 7, self.get(op & 7))
            elif op & 0xC7 == 6:
                self.put((op >> 3) & 7, self.byte())
            elif op in (1, 0x11, 0x21, 0x31):
                v = self.word()
                if op == 0x31:
                    self.sp = v
                else:
                    self.put_pair((op >> 3) & 6, v)
            elif op in (3, 0x13, 0x23, 0x0B, 0x1B, 0x2B):
                i = (op >> 3) & 6
                self.put_pair(i, self.pair(i) + (-1 if op & 8 else 1))
            elif op == 0x19:  # ADD HL,DE
                old, n = self.pair(4), self.pair(2)
                self.put_pair(4, old + n)
                self.f = ((self.f & 0xC4) | (self.r[4] & 0x28)
                          | (1 if old + n > 65535 else 0)
                          | (0x10 if (old & 4095) + (n & 4095) > 4095 else 0))
            elif op & 0xC6 == 4:  # INC/DEC r（受信ヘッダ・WRITEループも検査）
                i, down = (op >> 3) & 7, bool(op & 1)
                old, carry, saved_a = self.get(i), self.f & 1, self.r[7]
                value = (old + (-1 if down else 1)) & 255
                self.logic(value)
                self.f = ((self.f & ~0x15) | carry | (2 if down else 0)
                          | (4 if old == (128 if down else 127) else 0)
                          | (0x10 if (old & 15) == (0 if down else 15) else 0))
                self.r[7] = saved_a
                self.put(i, value)
            elif op in (0xC6, 0x80, 0x84):  # ADD A,n / B / H
                old, n = self.r[7], self.byte() if op == 0xC6 else self.get(op & 7)
                value = (old + n) & 255
                self.logic(value)
                self.f = ((self.f & ~0x15) | (1 if old + n > 255 else 0)
                          | (0x10 if (old & 15) + (n & 15) > 15 else 0)
                          | (4 if (~(old ^ n) & (old ^ value)) & 128 else 0))
            elif op in (0x12, 0x1A):
                if op == 0x12:
                    self.mem[self.pair(2)] = self.r[7]
                else:
                    self.r[7] = self.mem[self.pair(2)]
            elif op in (0x22, 0x2A, 0x32, 0x3A):
                addr = self.word()
                if op == 0x22:
                    self.write16(addr, self.pair(4))
                elif op == 0x2A:
                    self.put_pair(4, self.read16(addr))
                elif op == 0x32:
                    self.mem[addr] = self.r[7]
                else:
                    self.r[7] = self.mem[addr]
            elif op in (0xE6, 0xF6, 0xB0, 0xB1, 0xB3, 0xB6, 0xB7, 0xAF, 0xA7, 0xA6):
                a = self.r[7]
                if op == 0xE6:
                    self.logic(a & self.byte(), 0x10)
                elif op == 0xF6:
                    self.logic(a | self.byte())
                elif op == 0xAF:
                    self.logic(0)
                elif op == 0xA7:
                    self.logic(a, 0x10)
                elif op == 0xA6:
                    self.logic(a & self.get(6), 0x10)
                else:
                    self.logic(a | self.get(op & 7))
            elif op == 0x9F:  # SBC A,A
                carry = self.f & 1
                self.r[7], self.f = (255, 0xBB) if carry else (0, 0x42)
            elif op == 0x37:  # SCF
                self.f = (self.f & 0xC4) | (self.r[7] & 0x28) | 1
            elif op in (0xFE, 0xB8, 0xBA, 0xBB, 0xBC, 0xBE):
                n, a = self.byte() if op == 0xFE else self.get(op & 7), self.r[7]
                result = (a - n) & 255
                self.f = ((result & 0x80) | (n & 0x28) | 2
                          | (0x40 if a == n else 0) | (1 if a < n else 0)
                          | (0x10 if (a ^ n ^ result) & 16 else 0)
                          | (4 if (a ^ n) & (a ^ result) & 128 else 0))
            elif op in (7, 0x0F, 0x1F):
                a, carry = self.r[7], self.f & 1
                if op == 7:
                    bit, a = a >> 7, ((a << 1) | (a >> 7)) & 255
                else:
                    bit, a = a & 1, (a >> 1) | ((a & 1 if op == 15 else carry) << 7)
                self.r[7], self.f = a, (self.f & 0xC4) | (a & 0x28) | bit
            elif op == 0xCB:
                ext = self.byte()
                if ext == 0x38:  # SRL B
                    old, saved_a = self.r[0], self.r[7]
                    self.logic(old >> 1, old & 1)
                    self.r[0], self.r[7] = old >> 1, saved_a
                    continue
                if 0x40 <= ext < 0x80:  # BIT b,r（レジスタとAは保存）
                    bit = 1 << ((ext >> 3) & 7)
                    value = self.get(ext & 7)
                    self.f = ((self.f & 1) | 0x10 | (value & 0x28)
                              | (0x44 if not value & bit else 0)
                              | (0x80 if bit == 0x80 and value & bit else 0))
                    continue
                assert 0x80 <= ext <= 0xFF, (pc, ext)
                bit = 1 << ((ext >> 3) & 7)
                value = self.get(ext & 7)
                self.put(ext & 7, value | bit if ext >= 0xC0 else value & ~bit)
            elif op in (0xC5, 0xD5, 0xE5, 0xF5):
                self.push(self.r[7] << 8 | self.f if op == 0xF5 else self.pair((op >> 3) & 6))
            elif op in (0xC1, 0xD1, 0xE1, 0xF1):
                v = self.pop()
                if op == 0xF1:
                    self.r[7], self.f = v >> 8, v & 255
                else:
                    self.put_pair((op >> 3) & 6, v)
            elif op == 0xE3:
                v = self.read16(self.sp)
                self.write16(self.sp, self.pair(4))
                self.put_pair(4, v)
            elif op == 0xEB:
                de = self.pair(2)
                self.put_pair(2, self.pair(4))
                self.put_pair(4, de)
            elif op in (0xC3, 0xC2, 0xCA, 0xD2, 0xDA, 0xCD):
                target = self.word()
                if op == 0xCD:
                    self.push(self.pc)
                if op in (0xC3, 0xCD) or self.cond((op >> 3) & 3):
                    self.pc = target
            elif op == 0x10:  # DJNZ
                delta = self.byte()
                self.r[0] = (self.r[0] - 1) & 255
                if self.r[0]:
                    self.pc = (self.pc + (delta if delta < 128 else delta - 256)) & 65535
            elif op in (0xF3, 0xFB):  # DI/EI（このCPUモデルは割込みを自動発生しない）
                pass
            elif op in (0x18, 0x20, 0x28, 0x30, 0x38):
                delta = self.byte()
                if op == 0x18 or self.cond((op >> 3) & 3):
                    self.pc = (self.pc + (delta if delta < 128 else delta - 256)) & 65535
            elif op in (0xC9, 0xC0, 0xC8, 0xD0, 0xD8):
                if op == 0xC9 or self.cond((op >> 3) & 3):
                    self.pc = self.pop()
            elif op & 0xC7 == 0xC7:
                self.push(self.pc)
                self.pc = op & 0x38
            elif op == 0xE9:
                self.pc = self.pair(4)
            elif op == 0xED:
                ext = self.byte()
                if ext == 0x52:  # SBC HL,DE（要求09/03の終端比較）
                    old, n, carry = self.pair(4), self.pair(2), self.f & 1
                    result = old - n - carry
                    value = result & 65535
                    self.put_pair(4, value)
                    self.f = ((value >> 8 & 0xA8) | 2
                              | (0x40 if value == 0 else 0)
                              | (1 if result < 0 else 0)
                              | (0x10 if (old ^ n ^ value) & 0x1000 else 0)
                              | (4 if (old ^ n) & (old ^ value) & 0x8000 else 0))
                elif ext == 0x4D:  # RETI（自己検査から明示的に割込みを注入）
                    self.pc = self.pop()
                else:
                    assert ext in (0x46, 0x56)  # IM 0/1
            elif op in (0xDB, 0xD3):
                port = self.byte()
                if op == 0xDB:
                    self.r[7] = self.io.read(port)
                else:
                    self.outputs.append((port, self.r[7]))
                    if self.io:
                        self.io.write(port, self.r[7])
                self.events.append((self.tstates, op, port, self.r[7]))
            else:
                raise AssertionError(f'未対応命令 {op:02X} at {pc:04X}')
        raise AssertionError('実行上限（待ち合い）')


class Peer:
    """独立したmain側モデル。偶数境界ではATNを遅らせる腕も検査する。"""

    def __init__(self, cut=None, delay=0, first_ack=False, params=None):
        self.cut, self.delay, self.first_ack = cut, delay, first_ack
        self.data, self.fe, self.polls = [], 2, 0
        self.request = [0x0D, 0x70, 0]  # 打ち切った直後に別要求を実行
        self.receiving = False
        self.params = None if params is None else list(params)

    def read(self, port):
        if port == 0xFE:
            if self.fe == 0:
                self.polls += 1
                if self.polls > self.delay:
                    self.fe = 8 if len(self.data) == self.cut else 2
            return self.fe
        assert port == 0xFC and self.request
        if self.params is not None:
            return self.params.pop(0)
        return self.request.pop(0)

    def write(self, port, value):
        if port == 0xFD:
            self.data.append(value)
        elif port == 0xFF:
            if value == 9:
                self.fe = (8 | (4 if self.first_ack else 0)) if len(self.data) == self.cut else 4
            elif value == 8:
                self.fe, self.polls = 0, 0
            elif value == 0x0A and not self.receiving and len(self.data) == self.cut:
                self.fe, self.polls = 0, 0
            elif value == 0x0B:
                self.receiving, self.fe = True, 9
            elif value == 0x0D and self.receiving:
                self.fe = 0 if self.params is not None else 8
            elif value == 0x0C and self.params == []:
                self.params, self.receiving, self.fe = None, False, 2


def request12(rom, labels, length, cut=None, delay=0, first_ack=False,
              entry=False, receive=True):
    """READ済みの合成バッファから実際の12要求・次要求までを実行する。"""
    peer = Peer(cut, delay, first_ack,
                params=[0x12] if receive and not entry else None)
    if receive and not entry:
        peer.fe = 8
    cpu = CPU(rom, peer)
    cpu.mem[sub.SECTOR_BUF:sub.SECTOR_BUF + length] = bytes(
        (i * 7 + 13) & 255 for i in range(length))
    cpu.mem[sub.SECTOR_READY] = 1
    cpu.mem[sub.READ_END_HI] = (sub.SECTOR_BUF + length) >> 8
    cpu.mem[sub.BOOT_READ_PAIR_STAGE] = 5
    cpu.mem[sub.POST_BULK_ACTIVE] = 0x12
    cpu.mem[sub.DATA_RESPONSE_CLOSED] = 0x12
    cpu.r[7] = 0x12
    if entry:
        cpu.push(0x7000)
        start, stop = 0xED, 0x7000
    else:
        start = labels['RECV_DISPATCH' if receive else '_post_read_received_12']
        stop = 0x7000 if cut is not None else labels['_single_response_sent']
    cpu.run(start, stop, limit=1000000)
    expected = length if cut is None else cut
    assert bytes(peer.data) == bytes((i * 7 + 13) & 255 for i in range(expected))
    assert cpu.mem[sub.RESP_ACTIVE] == 0
    if entry:
        assert cpu.sp == 0x7FFE and cpu.mem[sub.ENTRY_REQUEST_ACTIVE] == 0
        assert peer.request == [0x0D, 0x70, 0]  # 次要求はCALL元が扱う
    elif cut is not None:
        assert not peer.request and cpu.sp == 0x8000
    return cpu


def check_normal_timing(rom, labels):
    # 1.11a実装後の要求12受付後〜完送までの全IN/OUT (T数, 命令, ポート, 値)。
    # 変更前と値・順序は全件一致。アイドルの冗長状態読取り除去とSEND末尾の
    # 状態アクセス共有化で時刻だけ変更。遅延0は1組7T短縮、遅延7は待ちの
    # アイドル反復分も短縮（詳細はsub-rom-entry 1.11a）。
    expected = {
        (256, 0): (144492, '5985e6fbe9f8786b15d29d2d42a78be16a331a78c8c9af7ed9cbe3f4ce8dcef9'),
        (256, 7): (194022, '5adec3065ceb1a1374e9c878bce96779943a2023838ce0e4dcf48c9a5473d96b'),
        (512, 0): (287596, '82ce88ed1b7458b7521deced052600683c0527225e4bf8a36b9a6ae287624817'),
        (512, 7): (387046, '4d233349957d09bf9234105df117690f7052a05f291874caf1bf84478a2b6776'),
        (1792, 0): (1003116, '905cbac9cfc97b6b6ed388218bfd90167285612c02baadb2e09a31a0b1719d6b'),
        (1792, 7): (1352166, 'd033d6802ea3a1650f07a4df6f3e1362784541a4ef80c0b12334cb941c4b67f4'),
        (4096, 0): (2291052, '032e14b9c5508148a350a709881aaaf76eed3e786bd24a3423d783cbebd152b1'),
        (4096, 7): (3089382, '82b4ca62fcdda45ca6f86be4e856ea1e5f2d0173f9940009e815fcb556675001'),
    }
    for (length, delay), (total, digest) in expected.items():
        cpu = request12(rom, labels, length, delay=delay, receive=False)
        assert cpu.tstates == total, (length, delay, cpu.tstates, total)
        assert hashlib.sha256(json.dumps(cpu.events).encode()).hexdigest() == digest
    # NOP 4Tを読み捨てLD A,(HL) 7Tへ替える。値・I/O順を変えない遅延故障。
    broken = bytearray(rom)
    site = labels['_send_pair_ack_check'] - 1
    assert broken[site] == 0
    broken[site] = 0x7E
    control = request12(rom, labels, 256, receive=False)
    fault = request12(broken, labels, 256, receive=False)
    assert [e[1:] for e in control.events] == [e[1:] for e in fault.events]
    assert fault.tstates == control.tstates + 128 * 3
    assert fault.events != control.events


def check_bulk_compression(rom, labels):
    class BulkPeer:
        def __init__(self):
            self.fe = 0

        def read(self, port):
            assert port == 0xFE
            return self.fe

        def write(self, port, value):
            if port == 0xFF and value in (8, 9):
                self.fe = value & 1

    cpu = CPU(rom, BulkPeer())
    cpu.mem[0x4400:0x7400] = bytes(
        (i * 73 + (i >> 8) * 19 + 37) & 255 for i in range(0x3000))
    cpu.run(labels['BULK_SEND'], labels['IDLE_DISPATCH'], limit=600000)
    # 圧縮前の自作ROMの全I/O列。バルク内のCALL/RET時間は比較対象外。
    events = [event[1:] for event in cpu.events]
    assert len(events) == 39451
    assert hashlib.sha256(json.dumps(events).encode()).hexdigest() == (
        'fb742ff8808000ae4df1e5dd20d36b729b96923a1eb9811b7f084762a2ad0ea8')
    assert cpu.sp == sub.STACK and cpu.pair(0) == 0
    assert cpu.pair(4) == sub.REQ_HDR
    for addr in (sub.RUN_LEN, sub.WINDOW_RUN_POS, sub.EXCHANGE3_REQUEST_ACTIVE,
                 sub.RESP_ACTIVE, sub.SECTOR_READY, sub.EXCHANGE3_RESPONSE_PENDING):
        assert cpu.mem[addr] == 0
    assert cpu.mem[sub.POST_BULK_ACTIVE] == 1


def check_build_variants():
    waits = {
        'WAIT_FE_RECV_DATA_READY': (1, 0x28),
        'WAIT_FE_RECV_ACK_DONE': (1, 0x20),
        'WAIT_FE_SEND_RECV_READY': (2, 0x28),
        'WAIT_FE_SEND_ACK_DONE': (4, 0x28),
        'WAIT_FE_SEND_STATUS_CLEAR': (4, 0x20),
    }
    for options in ({}, {'fast_no_disk_response_ready': True},
                    *({'early_response_after': n} for n in (3, 5, 6, 12)),
                    *({f'inject_m6ib_b{i}': True} for i in range(1, 6)),
                    {'inject_m6ie_single_read': True}, {'inject_m6ie_nops_only': True}):
        rom, used = sub.build(**options)
        labels = sub._LAST_ASM.labels
        assert used <= 2048, options
        for name, (mask, branch) in waits.items():
            pc = labels[name]
            assert rom[pc:pc + 7] == bytes((0xDB, 0xFE, 0xE6, mask, branch, 0xFA, 0xC9))
        for addr, target in sub.PINNED_ENTRIES.items():
            if isinstance(target, str) and target != 'INLINE_FDC_READ':
                if labels[target] != addr:
                    if addr == 0x28:
                        assert rom[addr] == 0x18
                        delta = int.from_bytes(rom[addr + 1:addr + 2], 'little', signed=True)
                        assert addr + 2 + delta == labels[target]
                    else:
                        assert rom[addr] == 0xC3
                        assert int.from_bytes(rom[addr + 1:addr + 3], 'little') == labels[target]
        assert rom[0x2DB:0x2DD] == bytes((0xD6, 0x07))


def main():
    rom, used = sub.build()
    labels = sub._LAST_ASM.labels
    assert used <= 2048
    assert not sub.find_fetch_window_straddles(sub._LAST_ASM)
    assert not sub.find_out_of_window_blocks(sub._LAST_ASM)
    assert rom[0x29A:0x2A4] == bytes.fromhex('DB FA E6 80 28 FA DB FB C9 00')
    # ASM表記も独立した既存アセンブラで再組立てし、新規命令を含め全バイト照合。
    import z80text
    asm = z80text.Assembler()
    asm.lines = [z80text.parse_line(i, line) for i, line in
                 enumerate(sub.render_asm(sub._LAST_ASM).splitlines(), 1)]
    asm.pass1(asm.lines)
    asm.resolve_equs()
    asm.pass2(asm.lines)
    assert asm.code == rom[:used]
    # 四種類のインライン操作を全引数・複数のAFで検査。保存対象は全バイト比較。
    for operand in range(256):
        for af in (0, 0xFFFF, 0xA55A, 0x0181):
            cpu = CPU(rom)
            cpu.r = [0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0, af >> 8]
            cpu.f = af & 255
            cpu.mem[0x7000:0x7002] = bytes((0xF7, operand))
            # 状態ページの移動先で全インライン引数を検査する。
            addr = sub.HDR_PTR | (operand & 63)
            cpu.mem[addr] = operand ^ 0xA5
            cpu.run(0x7000, 0x7002)
            mode = operand & 0xC0
            assert cpu.r[:6] == [0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC]
            assert cpu.sp == 0x7FFE
            expected = (operand ^ 0xA5) if mode in (0, 0xC0) else (operand & 63 if mode == 64 else af >> 8)
            assert cpu.r[7] == expected
            if mode == 0xC0:
                assert cpu.f == ((expected & 0xA8) | (64 if not expected else 0)
                                 | (4 if expected.bit_count() % 2 == 0 else 0))
            else:
                assert cpu.f == af & 255
            assert cpu.mem[addr] == (af >> 8 if mode == 128 else operand ^ 0xA5)
            assert cpu.outputs == ([(255, operand & 63)] if mode == 64 else [])
    # 06A6: HLを使わないF=10設定でも全レジスタ・SPを保持する。
    for values in ([0, 0, 0, 0], [255, 128, 32, 255], [1, 2, 3, 4]):
        peer = Peer()
        peer.request = list(values)
        cpu = CPU(rom, peer)
        cpu.put_pair(4, 0xABCD)
        cpu.push(0x7000)
        cpu.run(0x6A6, 0x7000)
        assert cpu.r[:4] == list(values) and cpu.pair(4) == 0xABCD
        assert (cpu.r[7], cpu.f, cpu.sp) == (values[-1], 0x10, 0x7FFE)
    # 0/2/4だけを進める圧縮判定。未使用の状態値も含め全256値で照合する。
    advance = labels['_advance_boot_read_pair_stage']
    stage_start = rom.rfind(bytes((0xF7, sub.BOOT_READ_PAIR_STAGE & 63, 0xFE, 5)),
                           advance - 16, advance)
    assert stage_start >= 0
    for stage in range(256):
        cpu = CPU(rom)
        cpu.mem[sub.BOOT_READ_PAIR_STAGE] = stage
        cpu.run(stage_start, labels['_boot_read_pair_stage_done'])
        assert cpu.mem[sub.BOOT_READ_PAIR_STAGE] == stage + (stage in (0, 2, 4))
    pattern = bytes((i * 7 + 13) & 255 for i in range(4096))
    for length, cut in [(4096, n) for n in (1, 2, 255, 256, 257, 4095, 4096)] + [(n, None) for n in (0, 1, 16, 256, 512)]:
        expected = cut if cut is not None else length - length % 2
        for delay in (0, 7):
            for first_ack in (False, True):
                peer = Peer(cut if cut is not None else expected, delay, first_ack)
                cpu = CPU(rom, peer)
                cpu.mem[0x5000:0x6000] = pattern
                cpu.r[0] = 0x15
                cpu.put_pair(4, 0x5000)
                cpu.put_pair(2, length + 1)
                cpu.run(labels['_general_load_check'], 0x7000)
                assert bytes(peer.data) == pattern[:expected], (length, cut, delay)
                assert not peer.request and cpu.sp == 0x8000
    # 00EDからの要求にも同じ打ち切りを適用し、CALL元のスタックへ正しく戻す。
    for cut in (1, 256, None):
        peer = Peer(cut, delay=7, params=[0x50, 0, 0x10, 0])
        cpu = CPU(rom, peer)
        cpu.mem[0x5000:0x6000] = pattern
        cpu.r[7] = 0x15
        cpu.push(0x7000)
        cpu.run(0xED, 0x7000)
        assert bytes(peer.data) == (pattern[:cut] if cut is not None else pattern)
        assert cpu.sp == 0x7FFE and cpu.mem[sub.ENTRY_REQUEST_ACTIVE] == 0
    # 通常読み応答のBはFE bit1=1。0x12もATNなら1件目で止め、なければ2件。
    for b in range(256):
        if not b & 2:
            continue
        for cut in (1, None):
            peer = Peer(cut, first_ack=True)
            cpu = CPU(rom, peer)
            cpu.mem[0x5000:0x5002] = pattern[:2]
            cpu.r[0], cpu.r[1] = b, 0xA5
            cpu.put_pair(2, 0x1357)
            cpu.put_pair(4, 0x5000)
            cpu.push(0x7000)
            cpu.run(labels['SEND_BUFFER_PAIR'], 0x7000)
            count = cut or 2
            assert bytes(peer.data) == pattern[:count]
            assert cpu.pair(0) == b * 256 + 0xA5 and cpu.pair(2) == 0x1357
            assert cpu.pair(4) == 0x5000 + count and cpu.sp == 0x7FFE
    # B121の256件境界と1696件、奇数境界、最後の境界、遅れて立つATN。
    for cut in (1, 2, 255, 256, 257, 1696, 4095, 4096):
        for delay in (0, 7):
            for first_ack in (False, True):
                request12(rom, labels, 4096, cut, delay, first_ack)
    for cut in (1, 256, None):
        request12(rom, labels, 4096, cut, delay=7, entry=True)
    # 偶数境界・奇数境界それぞれのATN判定を壊すと検出できること。
    for label, cut in (('_idle_atn_check', 256), ('_send_pair_first_ack', 1)):
        broken = bytearray(rom)
        site = labels[label] + (2 if cut == 256 else 4)
        assert broken[site] == 0xC2
        broken[site:site + 3] = b'\0\0\0'
        try:
            request12(broken, labels, 4096, cut, delay=7)
        except AssertionError:
            pass
        else:
            raise AssertionError(f'0x12のATN無視故障を検出できない: {cut}')
    # ATN検査を無効化した故障版は256件で次要求へ戻れない。
    broken = bytearray(rom)
    site = labels['_request15_next_pair'] + 2
    assert broken[site:site + 2] == bytes((0xE6, 10))
    broken[site + 1] = 2
    peer = Peer(256, delay=7)
    cpu = CPU(broken, peer)
    cpu.r[0] = 0x15
    cpu.put_pair(4, 0x5000)
    cpu.put_pair(2, 4097)
    try:
        cpu.run(labels['_general_load_check'], 0x7000, limit=40000)
    except AssertionError as exc:
        assert str(exc) == '実行上限（待ち合い）'
    else:
        raise AssertionError('ATN無視故障を検出できない')
    check_normal_timing(rom, labels)
    check_bulk_compression(rom, labels)
    check_build_variants()
    print(f'PASS: 状態アクセス・12/15のATN境界/遅延・次要求・00ED・通常送出全I/O時刻・バルク圧縮・故障検出（{used}/2048B）')


if __name__ == '__main__':
    main()
