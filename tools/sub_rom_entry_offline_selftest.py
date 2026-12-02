#!/usr/bin/env python3
"""既存の固定入口を自作CPU・合成FDCだけで検査する。外部素材を読まない。"""
from collections import deque
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/l3_service'))
from subrom_atn_selftest import CPU as BaseCPU, Peer, sub


class CPU(BaseCPU):
    # 固定入口・再試行を含め、B126の保守的な32B見積りを超えないこと。
    lowest_sp = sub.STACK

    def push(self, value):
        super().push(value)
        assert self.sp >= sub.STACK - sub.STACK_REQUIRED
        CPU.lowest_sp = min(CPU.lowest_sp, self.sp)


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
        count = {0x03: 3, 0x07: 2, 0x0F: 3, 0x08: 1, 0x04: 2, 0x46: 9}[command]
        if len(self.pending) != count:
            return
        packet = self.pending
        self.commands.append(packet)
        self.pending = []
        assert not self.results and not self.data
        if command == 0x03:
            pass
        elif command == 0x07:
            self.cylinder = 0
        elif command == 0x0F:
            self.cylinder = packet[2]
        elif command == 0x08:
            self.results.extend((0x20, self.cylinder))
        elif command == 0x04:
            self.results.append(0x38)
        else:
            self.data.extend(self.pattern)
            self.results.extend((0, 0, 0, *packet[2:6]))


def invoke(rom, entry, bc=0xA500, de=0x235A, hl=0x6543, peer=None, flags=0xFF):
    cpu = CPU(rom, peer)
    for index, pair in ((0, bc), (2, de), (4, hl)):
        cpu.put_pair(index, pair)
    cpu.r[7], cpu.f = 0x81, flags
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


def check_multi(rom):
    # 実媒体を開かず、各セクタの内容が異なる合成FDCを相手に実命令を走らせる。
    for count, track, sector, dest in (
            (16, 1, 1, 0x4000), (5, 2, 1, 0x4100), (5, 0x25, 3, 0x4321),
            (1, 0, 16, 0x50FF), (2, 3, 15, 0x5201)):
        for mode in ('CALL', 'JP'):
            peer = FDC(count)
            peer.pattern = bytes((i * 37 + (i >> 8) * 17 + track * 11 + sector) & 255
                                 for i in range(count * 256))
            cpu = CPU(rom, peer)
            cpu.put_pair(0, count << 8)
            cpu.put_pair(2, track << 8 | sector)
            cpu.put_pair(4, dest)
            cpu.r[7], cpu.f = 0xA5, 0xFF
            cpu.mem[dest - 1:dest + count * 256 + 1] = bytes([0xCC]) * (count * 256 + 2)
            # 論理トラック設定と旧要求に依存せず、毎回DからC/Hを生成する。
            cpu.mem[sub.LOGICAL_TRACK_FLAGS] = 0
            cpu.mem[sub.REQ_UNIT_HEAD] = 0xFF
            if mode == 'CALL':
                cpu.mem[0x7100:0x7103] = bytes((0xCD, 0xD5, 2))
                cpu.run(0x7100, 0x7103)
            else:
                # 読み込んだ先頭へRETする、B123の初回JPを再現する。
                cpu.push(dest)
                cpu.mem[0x7100:0x7103] = bytes((0xC3, 0xD5, 2))
                cpu.run(0x7100, dest)
            assert (cpu.pair(0), cpu.pair(2), cpu.pair(4), cpu.sp) == (
                count << 8, track << 8 | sector, dest, 0x7FFE)
            assert (cpu.r[7], cpu.f) == (0, 0x54)
            assert bytes(cpu.mem[dest:dest + count * 256]) == peer.pattern
            assert cpu.mem[dest - 1] == cpu.mem[dest + count * 256] == 0xCC
            assert peer.commands == [[15, 0, track >> 1], [8], [4, 0],
                                     [0x46, (track & 1) * 4, track >> 1,
                                      track & 1, sector, 1, 16, 14, 255]]
            # MSRポーリングを除く全I/Oを、コマンド→データ→TC→結果まで照合。
            expected = [(0xD3, 0xF8, 7)]
            for command, result in zip(peer.commands[:3],
                                       ([], [0x20, track >> 1], [0x38])):
                expected += [(0xD3, 0xFB, x) for x in command]
                expected += [(0xDB, 0xFB, x) for x in result]
            expected += [(0xD3, 0xF7, 8)]
            expected += [(0xD3, 0xFB, x) for x in peer.commands[-1]]
            expected += [(0xDB, 0xFB, x) for x in peer.pattern]
            expected += [(0xDB, 0xF8, 0)]
            expected += [(0xDB, 0xFB, x) for x in (0, 0, 0, track >> 1,
                                                 track & 1, sector, 1)]
            assert [event[1:] for event in cpu.events if event[2] != 0xFA] == expected
            assert not peer.data and not peer.results


def check_pair(rom):
    for words, dest, delay in ((1, 0x40FF, 0), (0x400, 0x5000, 0),
                                (0x400, 0x4001, 7)):
        peer = Peer(delay=delay)
        cpu = CPU(rom, peer)
        pattern = bytes((i * 73 + (i >> 8) * 19) & 255 for i in range(words * 2))
        cpu.mem[dest:dest + words * 2] = pattern
        cpu.put_pair(0, 0x08A5)
        cpu.put_pair(2, words)
        cpu.put_pair(4, dest)
        cpu.mem[0x7100:0x7103] = bytes((0xCD, 0x7B, 7))
        for i in range(words):
            cpu.r[7], cpu.f = 0xA5, 0xFF
            cpu.run(0x7100, 0x7103)
            assert len(peer.data) == (i + 1) * 2
            assert (cpu.pair(4), cpu.pair(2), cpu.r[7], cpu.f, cpu.sp) == (
                dest + (i + 1) * 2, words - i - 1, 2, 0x54, 0x7FFE)
            assert cpu.pair(0) == 0x08A5
        assert bytes(peer.data) == pattern
        assert all(port in (0xFD, 0xFF) for port, _ in cpu.outputs)


def check_read_retry(rom, labels):
    # HL復元位置の圧縮を検証。再試行は同じ先頭を上書きし、9回で止まる。
    class RetryFDC(FDC):
        def __init__(self, failures):
            super().__init__(2)
            self.failures, self.reads = failures, 0

        def write(self, port, value):
            before = len(self.commands)
            super().write(port, value)
            if len(self.commands) > before and self.commands[-1][0] == 0x46:
                self.reads += 1
                self.results[0] = 0x40 if self.reads <= self.failures else 0
                self.pattern = bytes((i * 37 + self.reads) & 255 for i in range(512))
                self.data = deque(self.pattern)

    for failures in (0, 1, 8, 9):
        peer = RetryFDC(failures)
        cpu = CPU(rom, peer)
        dest = 0x4123
        cpu.mem[dest - 1:dest + 513] = bytes([0xCC]) * 514
        cpu.mem[sub.REQ_HDR + 4], cpu.mem[sub.REQ_HDR + 6] = 0, 1
        cpu.put_pair(4, dest)
        cpu.put_pair(2, ((dest >> 8) + 2) * 256 + 16)
        cpu.push(0x7000)
        cpu.run(labels['FDC_READ_SECTORS'], 0x7000, limit=1000000)
        assert peer.reads == min(failures + 1, 9)
        assert bytes(cpu.mem[dest:dest + 512]) == peer.pattern
        assert cpu.mem[dest - 1] == cpu.mem[dest + 512] == 0xCC
        assert cpu.pair(4) == dest and cpu.sp == 0x7FFE
        if failures < 9:
            assert cpu.r[7] == 0


def check_request_return(rom, labels, offset=0, entry=0xC1):
    # JP/CALLのいずれも呼出し元のスタックを破棄して要求待ちへ入る。
    # 活性フラグが立った場合もSP復帰を検証する。次要求は別途未検証。
    for active in (0, 1):
        for mode in ('JP', 'CALL'):
            cpu = CPU(rom, Peer())
            cpu.mem[sub.ENTRY_REQUEST_ACTIVE] = active
            cpu.sp = 0x7FF0  # 呼出し前からSPを崩し、JPでも再設定を検証する
            cpu.mem[0x7100:0x7103] = bytes((0xC3 if mode == 'JP' else 0xCD, entry + offset, 0))
            cpu.run(0x7100, labels['_request_wait_atn'])
            assert cpu.sp == sub.STACK


def check_result(rom, entry):
    # 正常・ヘッド1・ST0/ST1/ST2の異常を、MSR→FBの順序まで照合する。
    for result in ((0, 0, 0, 1, 0, 1, 1), (4, 0, 0, 1, 1, 16, 1),
                   (0x40, 0, 0, 2, 0, 3, 1), (0, 0x80, 0, 3, 1, 4, 1),
                   (0, 0, 0x20, 4, 0, 5, 1)):
        peer = FDC()
        peer.results.extend(result)
        cpu = CPU(rom, peer)
        cpu.put_pair(0, 0xA5C3); cpu.put_pair(2, 0x235A); cpu.put_pair(4, 0x6543)
        cpu.mem[0x7F0C:0x7F15] = bytes([0xCC]) * 9
        cpu.push(0x7000)
        cpu.run(entry, 0x7000)
        assert bytes(cpu.mem[0x7F0D:0x7F14]) == bytes(result)
        assert cpu.mem[0x7F0C] == cpu.mem[0x7F14] == 0xCC
        value = (result[0] & 0xC0) | result[1] | result[2]
        assert cpu.r[7] == value and bool(cpu.f & 1) == bool(value)
        expected_f = ((value & 0xA8) | (4 if value.bit_count() % 2 == 0 else 0)
                      | (0x50 if not value else 1))
        assert cpu.f == expected_f
        assert (cpu.pair(0), cpu.pair(2), cpu.pair(4), cpu.sp) == (
            0xA5C3, 0x235A, 0x6543, 0x7FFE)
        assert not peer.results and not cpu.outputs
        assert [e[1:] for e in cpu.events] == [
            event for value in result for event in ((0xDB, 0xFA, 0xC0), (0xDB, 0xFB, value))]


def check_unit_head(rom):
    for c in range(256):
        for d in range(256):
            cpu = invoke(rom, 0x40E, bc=0xA500 | c, de=d << 8 | 0x5A,
                         flags=(c ^ d))
            assert cpu.r[7] == ((d & 1) << 2) | (c & 3), (c, d, cpu.r[7])
            assert (cpu.pair(0), cpu.pair(2), cpu.pair(4)) == (
                0xA500 | c, d << 8 | 0x5A, 0x6543)
            assert not cpu.events


def check_window_lengths(rom, labels):
    # 確定長0は未観測種として常にNZ。表を直接比較する圧縮の境界を検査。
    lengths = {0: 1, 3: 1, 2: 5, 6: 1, 7: 1, 0x0B: 5, 0x0D: 4, 0x0E: 7,
               0x11: 5, 0x12: 1, 0x14: 2, 0x17: 2}
    for head in range(0x18):
        for pos in range(256):
            cpu = CPU(rom)
            cpu.mem[sub.WINDOW_RUN_HEAD] = head
            cpu.mem[sub.WINDOW_RUN_POS] = pos
            cpu.push(0x7000)
            cpu.run(labels['WINDOW_RUN_COMPLETE'], 0x7000)
            assert bool(cpu.f & 0x40) == (head in lengths and pos == lengths[head])
            assert cpu.sp == 0x7FFE and not cpu.events


class RequestPeer:
    """1バイトSENDの各DAV立上りとFD書込みを別々に数える相手。"""
    def __init__(self, request, fdc=None, delay=0):
        self.request = deque(request)
        self.fdc = fdc or FDC()
        self.fe = 8
        self.data = []
        self.handshakes = 0
        self.completed = 0
        self.delay = delay
        self.polls = 0

    def read(self, port):
        if port == 0xFC:
            assert self.request, '要求外の受信'
            return self.request.popleft()
        if port == 0xFE:
            if not self.fe:
                self.polls += 1
                if self.polls > self.delay:
                    self.fe = 2
            return self.fe
        return self.fdc.read(port)

    def write(self, port, value):
        if port == 0xFD:
            self.data.append(value)
        elif port == 0xFF:
            if value == 0x0B:
                self.fe = 9
            elif value == 0x0D:
                self.fe = 8
            elif value == 0x0C:
                self.fe = 8 if self.request else 2
            elif value == 9:
                self.handshakes += 1
                assert len(self.data) == self.handshakes, 'DAVあたりのFD書込み数'
                self.fe = 4
            elif value == 8:
                assert len(self.data) == self.handshakes, 'ACK後の余分なFD書込み'
                self.completed += 1
                self.fe, self.polls = 0, 0
        else:
            self.fdc.write(port, value)


def check_initialize_and_send(rom, labels):
    expected_init = [[3, 0xDF, 2]]
    for drive in (0, 1):
        expected_init += [[7, drive], [8], [15, drive, 0], [8], [7, drive], [8]]
    expected_init += [[7, 2], [8]]
    # 起動入口も同じ初期化を呼び、PIOの起動交換は一度だけ。
    boot_peer = RequestPeer([0])
    boot = CPU(rom, boot_peer)
    boot.run(labels['BOOT_HANDSHAKE'], labels['MAIN_LOOP'])
    assert boot_peer.fdc.commands == expected_init and not boot_peer.data
    boot_fdc = [e[1:] for e in boot.events if e[2] in (0xFA, 0xFB)]
    for count in (1, 2, 7, 16):
        for delay in (0, 7):
            peer = RequestPeer([0])
            cpu = CPU(rom, peer)
            cpu.run(labels['RECV_DISPATCH'], labels['_request_wait_atn'])
            assert not peer.request and not peer.data
            assert peer.fdc.commands == expected_init
            assert [e[1:] for e in cpu.events if e[2] in (0xFA, 0xFB)] == boot_fdc
            assert cpu.sp == sub.STACK
            # 同じRAM/CPUを使い、00後の17、0D、002A復帰、02、03を実行する。
            peer = RequestPeer([0x17, 1])
            cpu.io = peer
            cpu.run(labels['_request_wait_atn'], labels['IDLE_DISPATCH'])
            assert not peer.request and not peer.data
            assert cpu.mem[sub.LOGICAL_TRACK_FLAGS] == 1
            peer = RequestPeer([0x0D, 0x70, 0])
            cpu.io = peer
            cpu.mem[0x7000:0x7003] = bytes((0xC3, 0x2A, 0))
            cpu.run(labels['RECV_DISPATCH'], 0x7000)
            assert not peer.request and not peer.data and cpu.sp == 0x8000
            cpu.run(0x7000, labels['_request_wait_atn'])
            fdc = FDC(count)
            fdc.pattern = bytes((i * 37 + (i >> 8) * 19 + count) & 255
                                for i in range(count * 256))
            peer = RequestPeer([2, count, 0, 3, 1], fdc)
            cpu.io = peer
            cpu.run(labels['_request_wait_atn'], labels['IDLE_DISPATCH'])
            assert not peer.request and not peer.data
            assert fdc.commands == [[15, 0, 1], [8], [4, 0],
                                    [0x46, 4, 1, 1, 1, 1, 16, 14, 255]]
            buffer = bytes(cpu.mem[sub.SECTOR_BUF:sub.SECTOR_BUF + count * 256])
            assert buffer == fdc.pattern
            peer = RequestPeer([3], delay=delay)
            cpu.io = peer
            cpu.run(labels['RECV_DISPATCH'], labels['SUB_REQUEST_RETURN'], limit=1000000)
            assert not peer.request and not peer.fdc.commands
            assert bytes(peer.data) == buffer
            assert len(peer.data) == peer.handshakes == peer.completed == count * 256
            assert cpu.mem[sub.SECTOR_READY] == 0
            cpu.run(labels['SUB_REQUEST_RETURN'], labels['_request_wait_atn'])
            # 完送後も無応答要求を受け付け、余分なデータを返さない。
            peer = RequestPeer([0x17, 0])
            cpu.io = peer
            cpu.run(labels['_request_wait_atn'], labels['IDLE_DISPATCH'])
            assert not peer.request and not peer.data
            assert cpu.mem[sub.LOGICAL_TRACK_FLAGS] == 0
    # CALL 00EDからの00/03も呼出元へ戻す。
    for request in (0, 3):
        peer = RequestPeer([])
        peer.fe = 2
        cpu = CPU(rom, peer)
        cpu.r[7] = request
        cpu.mem[sub.READ_END_HI] = (sub.SECTOR_BUF >> 8) + 1
        cpu.mem[sub.SECTOR_BUF:sub.SECTOR_BUF + 256] = bytes(range(256))
        cpu.push(0x7000)
        cpu.run(0xED, 0x7000)
        assert cpu.sp == sub.STACK and cpu.mem[sub.ENTRY_REQUEST_ACTIVE] == 0
        assert peer.fdc.commands == (expected_init if request == 0 else [])
        assert peer.data == ([] if request == 0 else list(range(256)))


def check_memory_send(rom, labels):
    # 1.11b: 番地・長さは上位先行。FDとDAV/ACKを独立に数え、
    # ページごとにも異なる自作パターンで番地/長さの取り違えを検出する。
    for address, length in ((0x5000, 0x400), (0x4000, 1), (0x40FF, 0x102),
                            (0x7FFF, 1), (0x5000, 0)):
        for delay in (0, 7):
            peer = RequestPeer([0x0B, address >> 8, address & 255,
                                length >> 8, length & 255], delay=delay)
            cpu = CPU(rom, peer)
            pattern = bytes((i * 73 + (i >> 8) * 19 + 37) & 255
                            for i in range(length))
            cpu.mem[address:address + length] = pattern
            cpu.run(labels['RECV_DISPATCH'], labels['SUB_REQUEST_RETURN'], limit=1000000)
            assert not peer.request and not peer.fdc.commands
            assert bytes(peer.data) == pattern, '0BのRAM内容が一致しない'
            assert len(peer.data) == peer.handshakes == peer.completed == length
            assert sum(p == 0xFD for p, _ in cpu.outputs) == length
            cpu.run(labels['SUB_REQUEST_RETURN'], labels['_request_wait_atn'])
            assert cpu.sp == sub.STACK
            # 続く無応答要求も受け付ける。
            cpu.io = following = RequestPeer([0x17, 1])
            cpu.run(labels['_request_wait_atn'], labels['IDLE_DISPATCH'])
            assert not following.request and not following.data
            assert cpu.mem[sub.LOGICAL_TRACK_FLAGS] == 1

    # 公開00EDからの0Bも同じ送信を行い、呼出元へ戻る。
    peer = RequestPeer([0x50, 0, 4, 0])
    cpu = CPU(rom, peer)
    pattern = bytes((i * 73 + (i >> 8) * 19 + 37) & 255 for i in range(1024))
    cpu.mem[0x5000:0x5400] = pattern
    cpu.r[7] = 0x0B
    cpu.push(0x7000)
    cpu.run(0xED, 0x7000, limit=1000000)
    assert bytes(peer.data) == pattern and peer.handshakes == peer.completed == 1024
    assert not peer.request and not peer.fdc.commands
    assert cpu.sp == sub.STACK and cpu.mem[sub.ENTRY_REQUEST_ACTIVE] == 0

    # ROMの観測表（l3-subrom 1.24）と表外のST3 fallbackを維持する。
    # 3FFF/8000もRAMの範囲判定に混入しないこと。
    for address, value, sense in ((0x075F, 0x77, False), (0x07EF, 0xEF, False),
                                  (0x07EE, 0, False), (0x0700, 0x38, True),
                                  (0x3FFF, 0x38, True), (0x8000, 0x38, True)):
        peer = RequestPeer([0x0B, address >> 8, address & 255, 0, 1])
        cpu = CPU(rom, peer)
        cpu.run(labels['RECV_DISPATCH'], labels['IDLE_DISPATCH'])
        cpu.run(labels['SEND_DISPATCH'], labels['REQUEST_DONE'])
        assert not peer.request
        assert peer.data == [value]
        assert peer.handshakes == peer.completed == 1
        assert peer.fdc.commands == ([[4, address & 1]] if sense else [])


def check_request_faults(rom, labels):
    for label, old, new in (('REQUEST_INITIALIZE', 0xCD, 0x00),
                             ('_general_range_send', 0x7E, 0xAF)):
        broken = bytearray(rom)
        site = labels[label]
        assert broken[site] == old
        if old == 0xCD:
            broken[site:site + 3] = bytes(3)  # 00のFDC初期化を飛ばす
        else:
            broken[site] = new  # 03が読みバッファでなく0を送る
        try:
            check_initialize_and_send(broken, labels)
        except AssertionError:
            pass
        else:
            raise AssertionError(f'要求の故障を検出できない: {label}')
    broken = bytearray(rom)
    site = labels['_general_range_send']
    assert broken[site] == 0x7E
    broken[site] = 0xAF  # RAM読取りをXOR Aへ替えて0を送る故障。
    try:
        check_memory_send(broken, labels)
    except AssertionError:
        pass
    else:
        raise AssertionError('0BのRAM読取り故障を検出できない')


def main():
    rom, used = sub.build()
    labels = sub._LAST_ASM.labels
    check_request_return(rom, labels)
    check_request_return(rom, labels, entry=0x2A)
    check_unit_head(rom)
    check_window_lengths(rom, labels)
    # 装置バイトのヘッド位置をbit2からbit3へずらす故障。
    broken = bytearray(rom)
    site = labels['ENTRY_UNIT_HEAD'] + 6
    assert broken[site:site + 2] == bytes((0xF6, 4))
    broken[site + 1] = 8
    try:
        check_unit_head(broken)
    except AssertionError:
        pass
    else:
        raise AssertionError('040Eのヘッドビットずれを検出できない')
    # 入口+1で公開復帰を飛ばしても、SPの再設定が失われることを検出する。
    try:
        check_request_return(rom, labels, offset=1)
    except (AssertionError, RuntimeError):
        pass
    else:
        raise AssertionError('00C1の入口+1故障を検出できない')
    broken = bytearray(rom)
    broken[0xC2:0xC4] = labels['SUB_REQUEST_RETURN'].to_bytes(2, 'little')
    try:
        check_request_return(broken, labels)
    except (AssertionError, RuntimeError):
        pass
    else:
        raise AssertionError('00C1の旧復帰経路の故障を検出できない')
    check_initialize_and_send(rom, labels)
    check_memory_send(rom, labels)
    check_request_faults(rom, labels)
    check_multi(rom)
    check_pair(rom)
    check_read_retry(rom, labels)
    # 座標変換・語数更新の故障をそれぞれ本検査が検出すること。
    for site, opcode, check in ((labels['_read_decode_logical'] + 1, 0, check_multi),
                                (labels['ENTRY_SEND_PAIR'] + 3, 0, check_pair)):
        broken = bytearray(rom)
        broken[site] = opcode
        try:
            check(broken)
        except AssertionError:
            pass
        else:
            raise AssertionError('B123入口の故障を検出できない')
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
    # 035Bの+1はXOR Aを飛ばすが、F7出力と書込みは正常に見える。
    # 実走側と同じ入力F=01と正常F=44を比較して欠落を捉える。
    assert invoke(rom, 0x35B, flags=1).f == 0x44
    cpu = invoke(rom, 0x35C, flags=1)
    assert cpu.f != 0x44, '035Bの入口+1故障を検出できない'
    for entry in (0x45, 0x263):
        check_result(rom, entry)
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
    print(f'PASS: 0B RAM1024バイト/FD1024回/単発送信/故障検出/ROM応答維持・00共通初期化/無応答/後続要求・03単発送信/読込量/故障検出・002A復帰・040E全65536組/故障検出・0045結果7バイト・既存固定入口・SEEK 1536条件・F8故障検出・048F/02D5合成読出し・077B連続送出（{used}/2048B、最低SP={CPU.lowest_sp:04X}）')


if __name__ == '__main__':
    main()
