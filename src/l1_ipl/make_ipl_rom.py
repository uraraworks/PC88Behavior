#!/usr/bin/env python3
"""
make_ipl_rom.py — L1 IPL（起動時のハードウェア初期化）の N88.ROM を組み立てる

根拠は `docs/spec/l1-ipl.md` **だけ**である。測定ログ（`measurements/`）も
公式 ROM も参照していない。仕様書 付録A の初期化区間 350 件と第3節の定常状態
7 件を、このファイルに `SPEC_INIT` / `SPEC_STEADY` として転記してある。

  なぜ Python でバイト列を組むのか:
  この環境に Z80 アセンブラが無い。外部依存ゼロなら第三者が
  `make_ipl_rom.py` とRAM正典 `memmap.py` を同梱し、
  `python3 make_ipl_rom.py <出力先>` で同じ ROM を再生成できる。
  出自の主張が「信じてくれ」ではなく再現性で立つ。

  ここで出力するバイト列はすべて自分で書いたものである。
  公式 ROM のバイト列は一切含まない。

## 二重の検査

1. **組み立て時**: OUT を出すヘルパが「出す予定の OUT 列」を同時に記録し、
   ROM を書き出す前に `SPEC_INIT` と一致することを検査する。ループや
   サブルーチンに畳んだ箇所も、畳んだ回数ぶん記録される。
   ここが落ちれば ROM は書き出されない。
2. **実行時**: `q88measure --io-log` で実際に走らせ、`tools/cmp_io.py` で
   基準と比較する（仕様書 第7節）。

1 だけでは「そう出すつもりのコードを書いた」ことしか言えない。
2 まで通って初めて「実際にそう出た」になる。

## 構造にした箇所と、していない箇所

意味が読めている箇所（パレット、USART 初期化、CRTC/DMA、拡張 ROM スキャン、
キースキャン）はループ・サブルーチンにした。**意味が読めていない箇所**
——特にポート 32/71 の 4th ROM バンク切り替えが延々と続く区間——は、
`out_range()` で付録A の該当範囲をそのまま並べている。
公式版はその切り替えの間に 4th ROM 内のルーチンを呼んでいるはずだが、
自作 IPL には呼ぶ相手が居ない。**分かったふりをせず、範囲参照のまま残す。**

## メモリ配置について

番地は自由である（仕様書 第0節 / `docs/PLAN.md` ゴール A）。
公式 ROM がどの番地に何を置いているかは知らないし、合わせる必要も無い。
"""

import argparse
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import memmap

# M7段階0: .asm書き出し(--emit-asm-dir)用の共通ヘルパ。tools/asm/ はこの
# リポジトリ内のツールでpython3だけで完結する（外部依存を増やさない）。
# ただし本ファイル自身の方針（冒頭docstring）は「外部依存ゼロで、第三者が
# `python3 make_ipl_rom.py <出力先>` だけで同じROMを再生成できる」こと
# なので、tools/asm/ を伴わずにこのファイルとmemmap.pyをコピーして実行しても
# ROM生成そのものは動かなければならない。見つかれば使い、無ければ
# --emit-asm-dir 未使用時は無害なフォールバックで動作し、使用時だけ
# 分かりやすいエラーで終了する（下記 _require_asm_emit）。
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent.parent / "tools" / "asm"))
try:
    from asm_emit import (  # noqa: E402
        count_kinds, hex8, hex16, install_note_templates, note_data, note_raw_db, render_asm,
    )
    _ASM_EMIT_AVAILABLE = True
except ImportError:
    _ASM_EMIT_AVAILABLE = False

    def hex8(v):  # noqa: E302
        return f"0x{v & 0xFF:02X}"

    def hex16(v):
        return f"0x{v & 0xFFFF:04X}"

    def note_raw_db(self, bs):
        """asm_emit不在時は何も記録しない（バイト生成には無関係）。"""
        return

    def note_data(self, bs):
        """asm_emit不在時はフックせずそのまま db() を発行する。"""
        self.db(*bs)

    def install_note_templates(cls, templates):
        """asm_emit不在時は命令メソッドをラップしない（バイト列は不変）。"""
        return

    def render_asm(asm_obj, header_comment=""):
        raise RuntimeError(
            "--emit-asm-dir には tools/asm/asm_emit.py が必要です"
            "（このファイル単体のコピーには含まれていません）")

    def count_kinds(asm_obj):
        raise RuntimeError(
            "--emit-asm-dir には tools/asm/asm_emit.py が必要です"
            "（このファイル単体のコピーには含まれていません）")

# M7段階0（後半）陽性対照専用: 設定すると out() が命令メソッド経由(out_a)
# ではなく db() を直接呼ぶようになる（バイト列は変えない）。
# asm_selftest.sh が「コード中の生db 0件」検査自体の検出力を確かめるために使う。
_INJECT_RAW_DB = os.environ.get("PC88_ASM_INJECT_RAW_DB") == "1"

# build_n88() が作った Asm インスタンスを main() から参照するための側路
# （--emit-asm 用。既存の呼び出し元の関数シグネチャ・戻り値は変えない）。
_LAST_ASM = None

# --------------------------------------------------------------------------
# 仕様書からの転記（docs/spec/l1-ipl.md 付録A）
# --------------------------------------------------------------------------

# 初期化区間の OUT 列 350 件。発生順。番号は付録A の行番号に対応する。
SPEC_INIT = [
    (0x53,0xFF), (0x32,0xA8), (0x54,0x80), (0x54,0xC0), (0x54,0x00), (0x54,0x40),  # 1-6
    (0x55,0x07), (0x55,0x40), (0x56,0x37), (0x56,0x40), (0x57,0x3F), (0x57,0x40),  # 7-12
    (0x58,0x00), (0x58,0x47), (0x59,0x07), (0x59,0x47), (0x5A,0x37), (0x5A,0x47),  # 13-18
    (0x5B,0x3F), (0x5B,0x47), (0x32,0xA9), (0x71,0xFF), (0xE6,0x00), (0x30,0x22),  # 19-24
    (0x40,0x11), (0x31,0x00), (0xEB,0x00), (0x31,0x00), (0x30,0x23), (0x40,0x19),  # 25-30
    (0x51,0x00), (0x68,0xA0), (0x64,0xC8), (0x64,0xF3), (0x65,0x5F), (0x65,0x89),  # 31-36
    (0x50,0xCE), (0x50,0x93), (0x50,0x73), (0x50,0x38), (0x50,0x13), (0x51,0x43),  # 37-42
    (0x68,0xE4), (0x51,0x20), (0x40,0x11), (0x31,0x00), (0x30,0x23), (0x40,0x19),  # 43-48
    (0x51,0x00), (0x68,0xA0), (0x64,0xC8), (0x64,0xF3), (0x65,0x5F), (0x65,0x89),  # 49-54
    (0x50,0xCE), (0x50,0x93), (0x50,0x73), (0x50,0x38), (0x50,0x13), (0x51,0x43),  # 55-60
    (0x68,0xE4), (0x51,0x20), (0x40,0x11), (0xC1,0x00), (0xC3,0x00), (0xC1,0x00),  # 61-66
    (0xC3,0x00), (0xC1,0x00), (0xC3,0x00), (0xC1,0x40), (0xC3,0x40), (0xC1,0x4E),  # 67-72
    (0xC3,0x4E), (0xC1,0x10), (0xC3,0x10), (0xC8,0xFF), (0xCA,0xFF), (0xE4,0xFF),  # 73-78
    (0x32,0xA9), (0x71,0xFF), (0x71,0xFE), (0x32,0xA9), (0x54,0x00), (0x54,0x40),  # 79-84
    (0x55,0x07), (0x55,0x40), (0x56,0x38), (0x56,0x40), (0x57,0x3F), (0x57,0x40),  # 85-90
    (0x58,0x00), (0x58,0x47), (0x59,0x07), (0x59,0x47), (0x5A,0x38), (0x5A,0x47),  # 91-96
    (0x5B,0x3F), (0x5B,0x47), (0x54,0x80), (0x54,0xC0), (0x53,0x00), (0x5C,0x00),  # 97-102
    (0x5F,0x00), (0x5D,0x00), (0x5F,0x00), (0x5E,0x00), (0x5F,0x00), (0x32,0xA8),  # 103-108
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFE), (0x31,0x19), (0x40,0x01), (0x31,0x19),  # 109-114
    (0x53,0xF0), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0xE6,0x02), (0x32,0xAA),  # 115-120
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0xE6,0x03), (0x32,0xAA), (0x71,0xFE),  # 121-126
    (0x32,0xA9), (0x71,0xFF), (0x31,0x19), (0xE4,0x02), (0xE4,0xFF), (0x31,0x19),  # 127-132
    (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0xE6,0x03), (0x32,0xAA),  # 133-138
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFE),  # 139-144
    (0x32,0xA8), (0x71,0xFE), (0x32,0xA9), (0x71,0xFE), (0x71,0xFF), (0x32,0xA9),  # 145-150
    (0x71,0xFF), (0x31,0x19), (0xE4,0x02), (0xF8,0x00), (0xF8,0x00), (0xE6,0x02),  # 151-156
    (0xE4,0xFF), (0x31,0x19), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF),  # 157-162
    (0x31,0x19), (0xE4,0x01), (0x51,0x80), (0x50,0x00), (0x50,0x00), (0xE4,0xFF),  # 163-168
    (0x31,0x19), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x71,0xFD),  # 169-174
    (0x71,0xFF), (0x71,0xFB), (0x71,0xFF), (0x71,0xF7), (0x71,0xFF), (0x71,0xEF),  # 175-180
    (0x71,0xFF), (0x71,0xDF), (0x71,0xFF), (0x71,0xBF), (0x71,0xFF), (0x71,0x7F),  # 181-186
    (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF),  # 187-192
    (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9),  # 193-198
    (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE),  # 199-204
    (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA),  # 205-210
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF),  # 211-216
    (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF),  # 217-222
    (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9),  # 223-228
    (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF),  # 229-234
    (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9),  # 235-240
    (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE),  # 241-246
    (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA),  # 247-252
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF),  # 253-258
    (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF),  # 259-264
    (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9),  # 265-270
    (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF),  # 271-276
    (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9),  # 277-282
    (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE),  # 283-288
    (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA),  # 289-294
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF),  # 295-300
    (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF),  # 301-306
    (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xA9),  # 307-312
    (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9), (0x71,0xFF),  # 313-318
    (0x31,0x19), (0xE4,0x01), (0x51,0x80), (0x50,0x12), (0x50,0x01), (0xE4,0xFF),  # 319-324
    (0x31,0x19), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE),  # 325-330
    (0x32,0xA9), (0x71,0xFF), (0x32,0xA9), (0x71,0xFF), (0x71,0xFF), (0x32,0xAA),  # 331-336
    (0x71,0xFE), (0x32,0xA9), (0x71,0xFF), (0x32,0xAA), (0x71,0xFE), (0x32,0xA9),  # 337-342
    (0x71,0xFF), (0x31,0x19), (0xE4,0x01), (0x51,0x81), (0x50,0x16), (0x50,0x01),  # 343-348
    (0xE4,0xFF), (0x31,0x19),                                                      # 349-350
]

# 定常状態（351 件目以降）。仕様書 第3節・付録A 末尾。
SPEC_STEADY = [
    (0x31,0x19), (0xE4,0x01), (0x51,0x81), (0x50,0x16), (0x50,0x01),
    (0xE4,0xFF), (0x31,0x19),
]

# 付録A の 344-350 が定常状態の 7 件と一致する。つまり初期化本体は 343 件で、
# 定常ループの 1 周目がそのまま 344-350 になる。ここで確かめておく。
assert SPEC_INIT[343:] == SPEC_STEADY, "付録A 末尾7件が定常状態と一致しない"

INIT_BODY = 343   # 定常ループに入るまでに出す OUT の件数

# --------------------------------------------------------------------------
# ROM の形と、意味の分かっているポート
# --------------------------------------------------------------------------

N88_SIZE = 0x8000   # 32KB。0000-7FFF に載る
DISK_SIZE = 0x0800  # サブ CPU 用。ディスクを使わないので止まるだけ
FILL = 0x00

STACK = memmap.addresses()["MM_STACK_TOP"]  # CPUスタックの上端

P_SYSCTRL1 = 0x30   # OUT: システムコントロール(1) / IN: DIP スイッチ(1)
P_SYSCTRL2 = 0x31   # OUT: システムコントロール(2) / IN: DIP スイッチ(2)
P_MODE     = 0x32   # モード指定・4th ROM バンク（第5c節）
P_STROBE   = 0x40   # IN: bit5 = VRTC（第5a節①）
P_CRTC_DAT = 0x50
P_CRTC_CMD = 0x51
P_DISPMIX  = 0x53   # 画面の重ね合わせ。0=表示する
P_PAL      = 0x54   # 54-5B の 8 スロット
P_GVRAM    = 0x5C   # 5C/5D/5E = GVRAM0/1/2 選択、5F = メイン RAM 選択
P_DMA_ADDR = 0x64   # CH-2（CRTC 用）アドレス
P_DMA_TC   = 0x65   # CH-2 ターミナルカウント
P_DMA_MODE = 0x68
P_EXTROM   = 0x71   # 拡張 ROM バンク。b0-b7 が ROM1〜ROM8
P_USART1   = 0xC1
P_USART2   = 0xC3
P_KANJI_END = 0xEB
P_INTSTAT  = 0xE4
P_INTMASK  = 0xE6

P_KEY_TOP  = 0x0B   # キースキャン。0B から 00 へ降順（第3節・第4b節）
P_KEY_N    = 12

VRTC_BIT   = 0x20   # IN 40 の bit5


# --------------------------------------------------------------------------
# ごく小さな Z80 アセンブラ
# --------------------------------------------------------------------------

class Asm:
    """バイト列とラベルを組み立てつつ、「出す予定の OUT 列」を記録する。"""

    def __init__(self, org=0x0000):
        self.code = bytearray()
        self.org = org
        self.labels = {}
        self.fixups = []
        self.expect = []
        self._sinks = [self.expect]
        # M7段階0・--emit-asm用（既定は空リストのまま集めるだけで、
        # 書き出さなければ既存のバイト生成には一切影響しない）。
        self._emit_asm = []
        self._note_suppress = 0

    # ---- 位置とラベル ----
    @property
    def pc(self):
        return self.org + len(self.code)

    def label(self, name):
        if name in self.labels:
            raise ValueError(f"ラベル重複: {name}")
        self.labels[name] = self.pc

    def db(self, *bs):
        note_raw_db(self, bs)
        for b in bs:
            if not 0 <= b <= 0xFF:
                raise ValueError(f"バイト範囲外: {b:#x}")
            self.code.append(b)

    def data(self, *bs):
        """テーブルデータ・番地合わせの詰め物用。命令ではないことを
        明示して db() を発行する（M7段階0後半: asm_emit.note_data 参照）。
        .asm への書き出しは従来どおり `db` 疑似命令のまま。"""
        note_data(self, bs)

    def _abs(self, name):
        self.fixups.append((len(self.code), name, "abs"))
        self.db(0x00, 0x00)

    def _rel(self, name):
        self.fixups.append((len(self.code), name, "rel"))
        self.db(0x00)

    def resolve(self):
        for pos, name, kind in self.fixups:
            if name not in self.labels:
                raise ValueError(f"未定義ラベル: {name}")
            addr = self.labels[name]
            if kind == "abs":
                self.code[pos] = addr & 0xFF
                self.code[pos + 1] = (addr >> 8) & 0xFF
            elif kind == "hi8":
                self.code[pos] = (addr >> 8) & 0xFF
            else:
                delta = addr - (self.org + pos + 1)
                if not -128 <= delta <= 127:
                    raise ValueError(f"相対ジャンプが届かない: {name} ({delta})")
                self.code[pos] = delta & 0xFF

    # ---- 記録の付け替え（サブルーチン本体を組むとき用）----
    class _Capture:
        def __init__(self, asm):
            self.asm = asm
            self.taken = []

        def __enter__(self):
            self.asm._sinks.append(self.taken)
            return self

        def __exit__(self, *exc):
            self.asm._sinks.pop()
            return False

    def capture(self):
        return Asm._Capture(self)

    def record(self, port, value):
        self._sinks[-1].append((port, value))

    def record_all(self, pairs):
        self._sinks[-1].extend(pairs)

    # ---- 命令 ----
    def di(self):       self.db(0xF3)
    def ei(self):       self.db(0xFB)
    def ret(self):      self.db(0xC9)
    def reti(self):     self.db(0xED, 0x4D)
    def retn(self):     self.db(0xED, 0x45)
    def inc_hl(self):   self.db(0x23)
    def inc_c(self):    self.db(0x0C)
    def dec_c(self):    self.db(0x0D)
    def ld_a_hl(self):  self.db(0x7E)
    def out_c_a(self):  self.db(0xED, 0x79)
    def in_a_c(self):   self.db(0xED, 0x78)

    def ld_a(self, n):   self.db(0x3E, n)
    def ld_b(self, n):   self.db(0x06, n)
    def ld_c(self, n):   self.db(0x0E, n)
    def and_a(self, n):  self.db(0xE6, n)
    def ld_sp(self, nn): self.db(0x31, nn & 0xFF, (nn >> 8) & 0xFF)
    def ld_hl_nn(self, nn): self.db(0x21, nn & 0xFF, nn >> 8)
    def ld_de_nn(self, nn): self.db(0x11, nn & 0xFF, nn >> 8)
    def ld_bc_nn(self, nn): self.db(0x01, nn & 0xFF, nn >> 8)
    def ld_hl_byte(self, n): self.db(0x36, n)
    def cp_hl(self): self.db(0xBE)
    def ldir(self): self.db(0xED, 0xB0)
    def ld_hl(self, name):  self.db(0x21); self._abs(name)
    def call(self, name):   self.db(0xCD); self._abs(name)
    def jp(self, name):     self.db(0xC3); self._abs(name)
    def jp_nz(self, name):  self.db(0xC2); self._abs(name)
    def jr(self, name):     self.db(0x18); self._rel(name)
    def jr_nz(self, name):  self.db(0x20); self._rel(name)
    def jr_z(self, name):   self.db(0x28); self._rel(name)
    def djnz(self, name):   self.db(0x10); self._rel(name)
    def halt(self):      self.db(0x76)
    def im2(self):        self.db(0xED, 0x5E)
    def ld_i_a(self):     self.db(0xED, 0x47)

    def dw(self, name):
        """label のアドレスを 2 バイト（下位・上位）でそのまま置く。

        IM 2 のベクタテーブル用。命令ではなく生データなので op コード無し。
        """
        self._abs(name)

    def ld_a_hi(self, name):
        """LD A, <label の上位バイト>。ベクタテーブルのページを I に積むために使う。"""
        self.db(0x3E)
        self.fixups.append((len(self.code), name, "hi8"))
        self.db(0x00)

    def in_port(self, port):
        """IN A,(port)。IN は適合条件に入らない（第6節）ので記録しない。"""
        self.db(0xDB, port)

    def xor_a(self):
        """XOR A（A を 0 にする）。フォント見本のアトリビュートクリア用。"""
        self.db(0xAF)

    def st_a(self, addr):
        """LD (addr),A。番地は固定のハード定数（テキストVRAM等）で、ラベル
        解決を経由しない即値アドレス。OUT ではないので record() は呼ばない
        ——付録Aの適合条件（OUT列比較。第6節）には一切影響しない。"""
        self.db(0x32, addr & 0xFF, (addr >> 8) & 0xFF)

    def out_a(self, port):
        """OUT (port),A。"""
        self.db(0xD3, port)

    def push_bc(self): self.db(0xC5)
    def pop_bc(self):  self.db(0xC1)
    def push_af(self): self.db(0xF5)
    def pop_af(self):  self.db(0xF1)
    def push_de(self): self.db(0xD5)
    def pop_de(self):  self.db(0xD1)
    def push_hl(self): self.db(0xE5)
    def pop_hl(self):  self.db(0xE1)
    def push_ix(self): self.db(0xDD, 0xE5)
    def pop_ix(self):  self.db(0xDD, 0xE1)
    def push_iy(self): self.db(0xFD, 0xE5)
    def pop_iy(self):  self.db(0xFD, 0xE1)

    # ---- OUT（記録つき）----
    def out(self, port, value):
        self.ld_a(value)
        if _INJECT_RAW_DB:
            # M7段階0後半・陽性対照専用: out_a()（命令メソッド）を経由
            # せず db() を直接呼ぶ。バイト列は同一だが、.asm書き出し上は
            # "raw"（生db）として記録される（asm_selftest.sh の
            # 「コード中の生db 0件」検査の検出力確認用）。
            self.db(0xD3, port)
        else:
            self.out_a(port)
        self.record(port, value)

    def out_seq(self, pairs):
        for port, value in pairs:
            self.out(port, value)

    def align_page(self):
        """次のラベルが 256 バイト境界（下位バイト 0）に来るまで埋める。

        IM 2 のベクタテーブルは `(I<<8) | (level<<1)` で参照されるため、
        テーブルの先頭アドレスの下位バイトが 0 でなければならない。
        """
        while self.pc & 0xFF:
            self.data(FILL)

    def out_range(self, lo, hi):
        """付録A の lo 番から hi 番（1始まり・両端含む）をそのまま並べる。

        意味が読めていない区間で使う。範囲を明示することで、
        どこを理解せずに置いたのかが後から分かる。
        """
        self.out_seq(SPEC_INIT[lo - 1:hi])


# --------------------------------------------------------------------------
# M7段階0・--emit-asm: 命令メソッド名 → z80text.py が読めるテキストへの
# 変換テーブル。db()/_abs()/_rel() の中身には一切触れず、「呼び出し前後の
# self.pc の差分＝そのメソッドが書いたバイト数」だけを利用する
# （tools/asm/asm_emit.py 参照）。ここに無いメソッド、および db() を直接
# 呼んでいる箇所（テーブルデータ等）は素の db 疑似命令として書き出される。
# --------------------------------------------------------------------------
_ASM_TEMPLATES = {
    "di": lambda: "DI",
    "ei": lambda: "EI",
    "ret": lambda: "RET",
    "reti": lambda: "RETI",
    "retn": lambda: "RETN",
    "inc_hl": lambda: "INC HL",
    "inc_c": lambda: "INC C",
    "dec_c": lambda: "DEC C",
    "ld_a_hl": lambda: "LD A,(HL)",
    "out_c_a": lambda: "OUT (C),A",
    "in_a_c": lambda: "IN A,(C)",
    "ld_a": lambda n: f"LD A,{hex8(n)}",
    "ld_b": lambda n: f"LD B,{hex8(n)}",
    "ld_c": lambda n: f"LD C,{hex8(n)}",
    "and_a": lambda n: f"AND {hex8(n)}",
    "ld_sp": lambda nn: f"LD SP,{hex16(nn)}",
    "ld_hl_nn": lambda nn: f"LD HL,{hex16(nn)}",
    "ld_de_nn": lambda nn: f"LD DE,{hex16(nn)}",
    "ld_bc_nn": lambda nn: f"LD BC,{hex16(nn)}",
    "ld_hl_byte": lambda n: f"LD (HL),{hex8(n)}",
    "cp_hl": lambda: "CP (HL)",
    "ldir": lambda: "LDIR",
    "ld_hl": lambda name: f"LD HL,{name}",
    "call": lambda name: f"CALL {name}",
    "jp": lambda name: f"JP {name}",
    "jp_nz": lambda name: f"JP NZ,{name}",
    "jr": lambda name: f"JR {name}",
    "jr_nz": lambda name: f"JR NZ,{name}",
    "jr_z": lambda name: f"JR Z,{name}",
    "djnz": lambda name: f"DJNZ {name}",
    "halt": lambda: "HALT",
    "im2": lambda: "IM 2",
    "ld_i_a": lambda: "LD I,A",
    "dw": lambda name: f"DW {name}",
    # LD A,(label>>8) — IM2ベクタテーブルのページをIへ積む用（hi8フィックスアップ）。
    # label は16bitなので label>>8 は常に0-255に収まり、追加のマスクは不要。
    "ld_a_hi": lambda name: f"LD A,{name}>>8",
    "in_port": lambda port: f"IN A,({hex8(port)})",
    "xor_a": lambda: "XOR A",
    "st_a": lambda addr: f"LD ({hex16(addr)}),A",
    "out_a": lambda port: f"OUT ({hex8(port)}),A",
    "push_bc": lambda: "PUSH BC",
    "pop_bc": lambda: "POP BC",
    "push_af": lambda: "PUSH AF",
    "pop_af": lambda: "POP AF",
    "push_de": lambda: "PUSH DE",
    "pop_de": lambda: "POP DE",
    "push_hl": lambda: "PUSH HL",
    "pop_hl": lambda: "POP HL",
    "push_ix": lambda: "PUSH IX",
    "pop_ix": lambda: "POP IX",
    "push_iy": lambda: "PUSH IY",
    "pop_iy": lambda: "POP IY",
}
install_note_templates(Asm, _ASM_TEMPLATES)


# --------------------------------------------------------------------------
# サブルーチン
# --------------------------------------------------------------------------

def sub_wait_vrtc(a):
    """VRTC（垂直帰線）の立ち上がり/立ち下がりを待つ。

    仕様書 第5a節①: `IN 40` の bit5 が VRTC。P2 で値が `CC` → `EC` に
    変わるまで読み続けていた待ちの正体。**回数はタイミング依存なので
    適合条件ではない**（第2節 P2 の注記）。
    """
    a.label("WAIT_VRTC_HIGH")
    a.in_port(P_STROBE)
    a.and_a(VRTC_BIT)
    a.jr_z("WAIT_VRTC_HIGH")
    a.ret()

    a.label("WAIT_VRTC_LOW")
    a.in_port(P_STROBE)
    a.and_a(VRTC_BIT)
    a.jr_nz("WAIT_VRTC_LOW")
    a.ret()


def sub_palette(a):
    """HL のテーブルから 54-5B へ 2 バイトずつ書く。

    仕様書 第5c節: アナログ 512 色モード。b7-6 が 00=PR/PB、01=PG。
    P0 と P3 で 3・7 組目だけ値が違う（37 → 38）。**なぜ違うかは
    仕様書でも未解決**なので、テーブルを 2 つ持つ形にして理由を埋めない。
    """
    a.label("PALETTE")
    a.ld_c(P_PAL)
    a.ld_b(8)
    a.label("_pal_loop")
    a.ld_a_hl(); a.out_c_a(); a.inc_hl()      # PR/PB
    a.ld_a_hl(); a.out_c_a(); a.inc_hl()      # PG
    a.inc_c()
    a.djnz("_pal_loop")
    a.ret()


def palette_outs(table):
    """PALETTE が出す OUT 列（16 件）を求める。"""
    return [(P_PAL + i, table[2 * i + k]) for i in range(8) for k in (0, 1)]


def sub_usart(a):
    """C1/C3 に同じ値を 6 組。8251 の初期化手順（仕様書 第5b節）。

    ダミー書き込み 3 回 → 40（内部リセット）→ モード指定 → コマンド。
    ポート名を知る前に採った測定値が 8251 の手順と独立に一致した箇所。
    """
    a.label("USART")
    a.ld_hl("T_USART")
    a.ld_b(6)
    a.label("_usart_loop")
    a.ld_a_hl()
    a.out_a(P_USART1)
    a.out_a(P_USART2)
    a.inc_hl()
    a.djnz("_usart_loop")
    a.ret()


T_USART = (0x00, 0x00, 0x00, 0x40, 0x4E, 0x10)
USART_OUTS = [(p, v) for v in T_USART for p in (P_USART1, P_USART2)]


def sub_screen_init(a):
    """P2 — テキスト画面を DMA で CRTC に流す設定（仕様書 第5a節②）。

    **2 回実行される。理由は仕様書 第8節で未解決のまま。**
    理由を推測せず、サブルーチンにして 2 回呼ぶ形で回数だけ合わせる。
    """
    a.label("SCREEN_INIT")
    a.call("WAIT_VRTC_HIGH")
    a.out_seq([
        (P_SYSCTRL2, 0x00),
        (P_SYSCTRL1, 0x23),
        (P_STROBE,   0x19),
    ])
    a.call("WAIT_VRTC_LOW")
    a.call("WAIT_VRTC_HIGH")
    a.out_seq([
        (P_CRTC_CMD, 0x00),
        (P_DMA_MODE, 0xA0),   # 全チャネル禁止にしてから触る
        (P_DMA_ADDR, 0xC8),   # CH-2 の DMA アドレス F3C8（テキスト VRAM）
        (P_DMA_ADDR, 0xF3),
        (P_DMA_TC,   0x5F),   # ターミナルカウント
        (P_DMA_TC,   0x89),
        (P_CRTC_DAT, 0xCE),   # CRTC パラメータ 5 バイト
        (P_CRTC_DAT, 0x93),
        (P_CRTC_DAT, 0x73),
        (P_CRTC_DAT, 0x38),
        (P_CRTC_DAT, 0x13),
        (P_CRTC_CMD, 0x43),   # CRTC コマンド
        (P_DMA_MODE, 0xE4),   # EN=0100 = CH-2 のみ許可
        (P_CRTC_CMD, 0x20),
    ])
    a.call("WAIT_VRTC_LOW")
    a.call("WAIT_VRTC_HIGH")
    a.out(P_STROBE, 0x11)
    a.ret()


def sub_extrom_scan(a):
    """拡張 ROM スキャン（付録A 174-188）。

    `71` の b0-b7 が ROM1〜ROM8（第5a節）。ビット 1 から 7 まで 0 を
    歩かせ、そのつど FF に戻している。各スロットの有無を見る形に読める。
    b0（FE）は直前のバンク切り替えが触っている。
    テーブル 15 件をそのまま流す。
    """
    a.label("EXTROM_SCAN")
    a.ld_hl("T_EXTROM")
    a.ld_c(P_EXTROM)
    a.ld_b(len(T_EXTROM))
    a.label("_ext_loop")
    a.ld_a_hl()
    a.out_c_a()
    a.inc_hl()
    a.djnz("_ext_loop")
    a.ret()


T_EXTROM = (0xFD, 0xFF, 0xFB, 0xFF, 0xF7, 0xFF, 0xEF, 0xFF,
            0xDF, 0xFF, 0xBF, 0xFF, 0x7F, 0xFF, 0xFF)
EXTROM_OUTS = [(P_EXTROM, v) for v in T_EXTROM]


def sub_group(a):
    """付録A 189-314 で 18 回繰り返される 7 件の組。

    形は「32/71 でバンクを切り替えて戻す」の 2 回ぶんに 71<-FF が 1 つ
    余ったもの。**18 回何をしているのかは分からない。** 公式版は 4th ROM
    内のルーチンを呼んでいるはずだが、自作 IPL には呼ぶ相手が居ない。
    切り替えの列だけを再現する。
    """
    a.label("GROUP")
    a.out_seq([
        (P_MODE, 0xAA), (P_EXTROM, 0xFE),
        (P_MODE, 0xA9), (P_EXTROM, 0xFF),
        (P_MODE, 0xA9), (P_EXTROM, 0xFF),
        (P_EXTROM, 0xFF),
    ])
    a.ret()


GROUP_REPEAT = 18


def sub_keyscan(a):
    """キースキャン。0B から 00 へ降順に 12 ポート（仕様書 第4b節）。

    押されているビットが 0。IN なので適合条件には入らない。
    """
    a.label("KEYSCAN")
    a.ld_c(P_KEY_TOP)
    a.ld_b(P_KEY_N)
    a.label("_key_loop")
    a.in_a_c()
    a.dec_c()
    a.djnz("_key_loop")
    a.ret()


def sub_safe_vector(a):
    """使わないベクタ（RS232C/RTC）の受け皿。

    仕様書は VSYNC（level=1）だけを使う。IM 2 のベクタテーブルは
    level=0（RS232C）と level=2（RTC）のぶんも埋めておかないと、
    万一それらが立ったときに未定義領域へ飛んで暴走する。
    何もせず割り込みを再許可して戻るだけにしておく。
    """
    a.label("SAFE_VEC")
    a.ei()
    a.reti()


def sub_vsync_handler(a):
    """VSYNC 割り込みハンドラ。仕様書 第3節・付録A 344-350 の 7 件の OUT。

    第3版第3節: 割り込み受理のたびに `intr_level` が 0 に落ちる
    （ハーネスのコア `src/intr.c` の仕様。ROM とは無関係）ので、
    末尾で `E4 ← FF` を出さないと次の VSYNC を受け取れない。
    受理時に IFF（Z80 の割り込み許可フラグ）も落ちるので、
    `EI` も末尾で出し直す。

    VRTC（`IN 40`）は待たない——待つ理由が無い。割り込みそのものが
    「次のフレームが来た」の合図なので、ポーリングは不要。
    これが適合条件③（定常状態に `IN 40` が現れないこと）の実装側の理由。

    ## レジスタ退避（潜在不具合の修正、docs/spec/ext-rom-bank.md 開発時に発覚）

    このハンドラ（と、build_main_rom.py がここへ挿入する L3_VSYNC_HOOK
    以下の呼び出し木——KEY_READ・KEY_REPEAT_TICK・LINE_PUTCHAR・
    LINE_FINISH・SET_CURSOR、さらにRETURN経由で実行されるBASIC本体）は
    AF/BC/DE/HL/IX/IYを自由に使うが、従来は一切PUSH/POPしていなかった。

    通常時（本体codebaseの既存コードが一切EIを呼ばない構成）は、
    VSYNC_HANDLER自身の`EI`が実行されるまでIFF（割り込み許可）が
    0のままなので、このハンドラの実行区間そのものが多重割り込みされず、
    結果的にレジスタ非退避でも壊れなかった——**「常に安全」ではなく
    「たまたま、このハンドラの外でEIを呼ぶコードが存在しなかったから
    壊れなかった」**という暗黙の前提に支えられていた。

    拡張ROMバンクの自己検査（EXT_BANK_LOOP_TEST、定常状態STEADY_WAITから
    EIしたまま多数回呼ぶ）でこの前提を破ったところ、実際に
    ワークレジスタ（当初BC/DEに置いていた中継ルーチンの退避値）が
    このハンドラに壊された（tools/ext_bank_selftest.shで検出、
    docs/spec/ext-rom-bank.md 実装コミットのログ参照）。「拡張ROMバンク
    固有の話」ではなく、**割り込みを有効にしたままハンドラの外の
    レジスタ状態を跨ぐ設計であれば、拡張ROMバンクの有無に関わらず
    いつでも起こりうる潜在不具合**だったため、ハンドラ全体を
    PUSH/POPで包んで対称的に安全にする（呼び出し元がどんな前提で
    EIしていても、このハンドラは呼び出し元のレジスタを一切変えずに
    戻る）。裏レジスタ(EXX/EX AF,AF')はこのリポジトリのどのコードも
    使っていない（grep済み）ので対象外。
    """
    a.label("VSYNC_HANDLER")
    a.push_af()
    a.push_bc()
    a.push_de()
    a.push_hl()
    a.push_ix()
    a.push_iy()
    a.out_seq([
        (P_SYSCTRL2, 0x19),
        (P_INTSTAT,  0x01),                  # ハンドラ実行中はレベルを1に下げる
        (P_CRTC_CMD, 0x81),                  # LOAD CURSOR POSITION（表示）
        (P_CRTC_DAT, 0x16),                  # X = 22 桁目
        (P_CRTC_DAT, 0x01),                  # Y = 1 行目
    ])
    a.in_port(P_CRTC_CMD)                    # READ STATUS（IN 51）
    a.call("KEYSCAN")                        # IN 0B..00
    a.out_seq([
        (P_INTSTAT,  0xFF),                  # 次の VSYNC を受け取れる状態に戻す
        (P_SYSCTRL2, 0x19),
    ])
    a.pop_iy()
    a.pop_ix()
    a.pop_hl()
    a.pop_de()
    a.pop_bc()
    a.pop_af()
    a.ei()
    a.ret()


# --------------------------------------------------------------------------
# フォント見本（--font-sample。L2 検証専用。L1 の適合条件には無関係）
# --------------------------------------------------------------------------

TEXT_BASE   = memmap.addresses()["MM_TEXT_BASE"]  # テキストVRAM先頭
TEXT_COLS   = 80       # 1行の文字数（同 第0節）
TEXT_STRIDE = 120      # 1行の間隔 = 80桁 + 40アトリビュート（同 第0節・第2節）


ATTR_BYTES = 40   # 1行あたりのアトリビュートバイト数（docs/spec/l1-ipl.md 第0節・第2節）


def emit_font_sample(a, base=TEXT_BASE, cols=TEXT_COLS, stride=TEXT_STRIDE):
    """テキストVRAMへ文字コード 0x20-0xFF (224種) を並べて書き込む。

    L2（docs/spec/l2-font.md）で作った FONT.ROM の字形が「font_mem に届いた」
    だけでなく「画面のピクセルまで出た」ことを、実際にハーネスで走らせて
    確認するための土台。OUT を一切使わない（LD (nn),A のみ）ので、
    付録Aの適合条件（第6節、OUT列の比較）には影響しない——L1の検証と
    このフォント見本は無関係に両立する。

    アトリビュートバイト（1行あたり ATTR_BYTES バイト、文字域の直後）を
    書く直前に明示的にAを0クリアする処理は無い。xor_a()（A=0）は全体の
    先頭で1回だけ呼び、その後は各行「アトリビュート40バイトを書く→文字
    80バイトを書く」をそのままなぞるだけなので、実際に0になるのは1行目の
    アトリビュートだけである。2行目以降のアトリビュート域には、直前の行の
    最後の文字コードがAに残ったままの値がそのまま書かれる（RAM初期値に
    依存はしないが、行ごとの明示的な0クリアでもない）。この事実は
    vram_dump_selftest.sh / mem_write_log_selftest.sh を実測して初めて
    分かった（コミット 04201be）。
    """
    codes = list(range(0x20, 0x100))          # 224種
    rows = -(-len(codes) // cols)              # ceil(224/80) = 3
    a.xor_a()                                   # A=0（アトリビュートクリア用）
    idx = 0
    for r in range(rows):
        row_base = base + r * stride
        for i in range(ATTR_BYTES):
            a.st_a(row_base + cols + i)
        for c in range(cols):
            code = codes[idx] if idx < len(codes) else 0x20   # 使い切ったら空白で埋める
            a.ld_a(code)
            a.st_a(row_base + c)
            idx += 1


# --------------------------------------------------------------------------
# 本体
# --------------------------------------------------------------------------

def build_n88(stop_after=None, font_sample=False):
    """N88.ROM を組み立てる。

    stop_after: 途中段階の ROM を作るための指定（"P0"/"P2"/"P3"/"P4"/None）。
                仕様書 第6節「実装の順序」に従って段階的に比較するために使う。
                指定した段階まで出したら、そこで止まって無限ループに入る。
    """
    a = Asm(0x0000)
    global _LAST_ASM
    _LAST_ASM = a   # M7段階0・--emit-asm用（main()から参照する側路）

    # ---- リセットベクタ ----
    a.di()
    a.jp("RESET_STUB")
    # 旧入口の JP を残し、以降の固定配置を変えない。
    a.jp("MAIN")

    # 0038h / 0066h。RST 38h（IM1固定ベクタ）と NMI は使わない設計だが、
    # 飛び込んだときに暴走しないよう戻れるようにしておく。
    # （定常状態の駆動には IM 2 を使う。ベクタテーブルは別に置く——下記）
    while a.pc < 0x0038:
        a.data(FILL)
    a.ei(); a.reti()
    while a.pc < 0x0066:
        a.data(FILL)
    a.retn()

    # ---- サブルーチン ----
    sub_wait_vrtc(a)
    sub_palette(a)
    sub_usart(a)
    sub_extrom_scan(a)
    sub_keyscan(a)
    sub_safe_vector(a)
    with a.capture() as cap:
        sub_screen_init(a)
    screen_outs = list(cap.taken)
    with a.capture() as cap:
        sub_group(a)
    group_outs = list(cap.taken)
    with a.capture() as cap:
        sub_vsync_handler(a)
    vsync_outs = list(cap.taken)

    # ---- テーブル ----
    a.label("T_USART");  a.data(*T_USART)
    a.label("T_EXTROM"); a.data(*T_EXTROM)
    # パレット。仕様書 第5c節の表。並びは PR/PB, PG の 2 バイト × 8 スロット。
    T_PAL_P0 = (0x00,0x40, 0x07,0x40, 0x37,0x40, 0x3F,0x40,
                0x00,0x47, 0x07,0x47, 0x37,0x47, 0x3F,0x47)
    T_PAL_P3 = (0x00,0x40, 0x07,0x40, 0x38,0x40, 0x3F,0x40,
                0x00,0x47, 0x07,0x47, 0x38,0x47, 0x3F,0x47)
    a.label("T_PAL_P0"); a.data(*T_PAL_P0)
    a.label("T_PAL_P3"); a.data(*T_PAL_P3)

    # 00A0 は既存サブルーチンと重なるため、ベクタページ手前の
    # 空きに置く。0002 は JP の下位バイト A0 になる。
    if a.pc > 0x01A0:
        raise ValueError("リセットスタブが既存配置と重なる")
    while a.pc < 0x01A0:
        a.data(FILL)
    a.label("RESET_STUB")
    a.ld_sp(STACK)
    a.jp("MAIN")

    # ---- IM 2 ベクタテーブル ----
    # `(I<<8) | (level<<1)` で参照される（level: 0=RS232C, 1=VSYNC, 2=RTC。
    # ハーネスのコア `src/intr.c` の割り当て。ROM の内容とは無関係）。
    # 参照される側の下位バイトが 0 でなければならないので 256 バイト境界に置く。
    a.align_page()
    a.label("VEC_TABLE")
    a.dw("SAFE_VEC")        # level 0 (RS232C) — 使わない
    a.dw("VSYNC_HANDLER")   # level 1 (VSYNC)  — これだけ使う
    a.dw("SAFE_VEC")        # level 2 (RTC)    — 使わない

    # ======================================================================
    a.label("MAIN")

    # ---- P0. リセット直後（付録A 1-22）----
    a.in_port(P_SYSCTRL1)                    # DIP スイッチ(1)
    a.out(P_DISPMIX, 0xFF)                   # 全プレーン非表示（第5a節④）
    a.in_port(P_SYSCTRL2)                    # DIP スイッチ(2)
    a.out(P_MODE, 0xA8)                      # PMODE=1 アナログ512色（第5c節）
    a.out(P_PAL, 0x80)                       # バックグラウンド BR/BB = 0
    a.out(P_PAL, 0xC0)                       # バックグラウンド BG = 0
    a.ld_hl("T_PAL_P0"); a.call("PALETTE")
    a.record_all(palette_outs(T_PAL_P0))
    a.out(P_MODE, 0xA9)                      # 4th ROM バンク 1
    a.out(P_EXTROM, 0xFF)
    a.in_port(P_SYSCTRL1)
    a.in_port(P_SYSCTRL2)
    a.in_port(0x09)                          # キースキャンの1つ（第2節 P0 末尾）
    if stop_after == "P0":
        return _finish(a, 22)

    # ---- P1. 画面初期化の前置き（付録A 23-27。1 回だけ）----
    a.out_seq([
        (P_INTMASK,   0x00),                 # 割り込み全マスク
        (P_SYSCTRL1,  0x22),
        (P_STROBE,    0x11),
        (P_SYSCTRL2,  0x00),
        (P_KANJI_END, 0x00),                 # 漢字 ROM 読み出し終了
    ])

    # ---- P2. 画面初期化（付録A 28-63）。2 回実行する ----
    for _ in range(2):
        a.call("SCREEN_INIT")
        a.record_all(screen_outs)
    if stop_after == "P2":
        return _finish(a, 63)

    # 起動済みの場合だけ3面を消去。既存のP3が面選択をRAMへ戻す。
    # 電源投入時は各16バイト区画が均一。RAMだけを読み、I/Oは出さない。
    for index, address in enumerate((0x8000, 0x9000, 0xA000, 0xB000,
                                     0xC000, 0xD000, 0xE000, 0xF210, 0xFFB0)):
        a.ld_hl_nn(address); a.ld_a_hl(); a.ld_b(15)
        a.label(f"_ram_check_{index}")
        a.inc_hl(); a.cp_hl()
        a.jp_nz("_warm_boot")
        a.djnz(f"_ram_check_{index}")
    a.jp("_cold_boot")
    a.label("_warm_boot")
    for port in (0x5C, 0x5D, 0x5E):
        a.xor_a(); a.out_a(port)
        # C000-FFFF の16 KiBをLDIRで0埋め。
        a.ld_hl_nn(0xC000); a.ld_hl_byte(0); a.ld_de_nn(0xC001)
        a.ld_bc_nn(0x3FFF); a.ldir()
    a.xor_a(); a.out_a(0x5F)
    a.label("_cold_boot")

    # ---- P3. 周辺の初期化とパレット再設定（付録A 64-107）----
    a.call("USART"); a.record_all(USART_OUTS)          # 64-75
    a.out_seq([
        (0xC8, 0xFF),                        # RS-232C ch.1 使用禁止ゲート
        (0xCA, 0xFF),                        # 同 ch.2
        (P_INTSTAT, 0xFF),
    ])
    a.out_range(79, 82)                      # 32/71 の操作。意味は不明
    a.ld_hl("T_PAL_P3"); a.call("PALETTE")   # 83-98
    a.record_all(palette_outs(T_PAL_P3))
    a.out_seq([
        (P_PAL, 0x80), (P_PAL, 0xC0),        # バックグラウンドカラー
        (P_DISPMIX, 0x00),                   # 全プレーン表示
        # GVRAM0/1/2 を順に選んでメイン RAM に戻す（第5c節）
        (P_GVRAM + 0, 0x00), (P_GVRAM + 3, 0x00),
        (P_GVRAM + 1, 0x00), (P_GVRAM + 3, 0x00),
        (P_GVRAM + 2, 0x00), (P_GVRAM + 3, 0x00),
    ])
    if stop_after == "P3":
        return _finish(a, 107)

    # ---- P4. 割り込みの許可（付録A 108-188）----
    # 108-173 は 32/71 のバンク切り替えに割り込み設定が挟まる区間。
    # 切り替えが何を呼んでいるのかが分からないので、範囲参照で置く。
    # 読める部分だけ注記する:
    #   112-115  31<-19 / 40<-01 / 31<-19 / 53<-F0  画面を表示状態にする
    #   119      E6<-02  VRMF（VRTC 割り込み）のみ許可
    #   124,137  E6<-03  RTMF + VRMF
    #   154-155  F8<-00  FDC 制御
    #   165-167  51<-80 / 50<-00 / 50<-00  CRTC カーソル位置
    a.out_range(108, 173)
    a.call("EXTROM_SCAN"); a.record_all(EXTROM_OUTS)   # 174-188
    if stop_after == "P4":
        return _finish(a, 188)

    # ---- 189-314. 7 件 × 18 回 ----
    a.ld_b(GROUP_REPEAT)
    a.label("_group_loop")
    a.push_bc()                              # GROUP は B を壊さないが保険
    a.call("GROUP")
    a.pop_bc()
    a.djnz("_group_loop")
    for _ in range(GROUP_REPEAT):
        a.record_all(group_outs)

    # ---- 315-343. 残りの初期化 ----
    a.out_range(315, 343)

    # ---- フォント見本（--font-sample。L2の画面ピクセル検証専用）----
    # 画面ハードウェアの初期化が終わった直後、割り込みを有効にする前に
    # テキストVRAMへ書き込む。OUTを一切使わないので付録Aの適合条件には
    # 影響しない（emit_font_sample のdocstring参照）。
    if font_sample:
        emit_font_sample(a)

    # ---- 定常状態は VSYNC 割り込み駆動（仕様書 第3版 第3節・第6節③）----
    # 第3節: 公式版はフレーム27（この直後）から毎フレームちょうど1回、
    # IM 2 / level 1（VSYNC）の割り込みを受理している。`IN 40`（VRTC の
    # ポーリング）は定常状態に一切現れない——これが適合条件③。
    # IM 2 を有効にし、ベクタテーブルのページを I に積んでから EI する。
    # 実際の 7 件の OUT は VSYNC_HANDLER（割り込みハンドラ）が出す。
    a.ld_a_hi("VEC_TABLE")
    a.ld_i_a()
    a.im2()
    a.ei()
    # 付録A 344-350（＝定常状態の1周目）は、EI 直後に実際に届く最初の
    # VSYNC 割り込みでハンドラが出す。組み立て時検査（このリストが
    # SPEC_INIT と一致するかの検査）のためにここで1回ぶん記録する——
    # 実行時にはハーネスの `--io-log` が本物の受理・発行を記録する
    # （第7節。二重の検査の「1」と「2」の役割分担どおり）。
    a.record_all(vsync_outs)
    a.label("STEADY_WAIT")
    a.halt()                                 # 次の VSYNC まで待つ
    a.jp("STEADY_WAIT")

    return _finish(a, len(SPEC_INIT))


def _finish(a, n_expected):
    """予定した OUT 列を検査してから ROM イメージを返す。

    ここが落ちたら ROM は書き出さない。**物差しを通らないものを
    作らない**（docs/PLAN.md）。
    """
    a.label("HALT_LOOP")
    a.jr("HALT_LOOP")
    a.resolve()

    want = SPEC_INIT[:n_expected]
    got = a.expect
    if got != want:
        n = min(len(want), len(got))
        i = next((k for k in range(n) if want[k] != got[k]), n)
        raise SystemExit(
            f"組み立て時検査で不一致: {i+1} 件目\n"
            f"  仕様書: {_fmt(want[i] if i < len(want) else None)}\n"
            f"  生成器: {_fmt(got[i] if i < len(got) else None)}\n"
            f"  件数 仕様書={len(want)} 生成器={len(got)}"
        )

    if len(a.code) > N88_SIZE:
        raise SystemExit(f"ROM に収まらない: {len(a.code)} > {N88_SIZE}")

    rom = bytearray([FILL] * N88_SIZE)
    rom[:len(a.code)] = a.code
    return rom, len(a.code), len(got)


def _fmt(p):
    return "(なし)" if p is None else f"OUT {p[0]:02X} <- {p[1]:02X}"


def build_disk():
    """サブ CPU 用。ディスクを使わないので何もせず止まる。

    仕様書 第1節: ディスクを入れない限りサブ CPU は 1 命令も実行しない。
    """
    rom = bytearray([FILL] * DISK_SIZE)
    rom[0x0000:0x0002] = bytes([0x18, 0xFE])   # JR $
    return rom


def main():
    ap = argparse.ArgumentParser(
        description="L1 IPL の N88.ROM を組み立てる（docs/spec/l1-ipl.md 第6節）",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir", help="ROM を書き出すディレクトリ")
    ap.add_argument("--stop-after", choices=["P0", "P2", "P3", "P4"], default=None,
                    help="途中段階まで出して止める（第6節「実装の順序」の段階比較用）")
    ap.add_argument("--font-sample", action="store_true",
                    help="テキストVRAMへ文字コード0x20-0xFFを並べて書き込む"
                         "（L2 のフォント検証用。L1 の適合条件には影響しない）")
    ap.add_argument("--emit-asm-dir", type=pathlib.Path, default=None,
                    help="M7段階0: 発行した命令を N88.asm/DISK.asm として"
                         "書き出す（tools/asm/z80text.py で組み直せる）。"
                         "既定のROM出力バイトには影響しない。")
    args = ap.parse_args()

    if args.emit_asm_dir is not None and not _ASM_EMIT_AVAILABLE:
        print("エラー: --emit-asm-dir には tools/asm/asm_emit.py が必要です"
              "（このファイルを単独でコピーして実行する場合は使えません）",
              file=sys.stderr)
        return 1

    rom, used, n_out = build_n88(args.stop_after, font_sample=args.font_sample)
    d = pathlib.Path(args.outdir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "N88.ROM").write_bytes(rom)
    (d / "DISK.ROM").write_bytes(build_disk())

    if args.emit_asm_dir is not None:
        args.emit_asm_dir.mkdir(parents=True, exist_ok=True)
        (args.emit_asm_dir / "N88.asm").write_text(
            render_asm(_LAST_ASM, "make_ipl_rom.py が発行した命令の書き出し（N88.ROM）"),
            encoding="utf-8")
        # build_disk() は Asm を使わない生バイト列（JR $ + 残りFILL）なので、
        # 手書きではなくその場で構成要素から機械的に組み立てる。
        disk_asm = (
            "; make_ipl_rom.py が発行した命令の書き出し（DISK.ROM）\n"
            "; build_disk() は Asm を使わない直書きバイト列のため、その構成\n"
            "; （JR $ 2バイト + 残りを0で埋める）をそのままテキスト化した。\n"
            f"    org {hex16(0)}\n"
            "DISK_START:\n"
            "    jr DISK_START\n"
            f"    ds {DISK_SIZE - 2},{hex8(FILL)}\n"
        )
        (args.emit_asm_dir / "DISK.asm").write_text(disk_asm, encoding="utf-8")
        print(f"書き出した: {args.emit_asm_dir/'N88.asm'} / {args.emit_asm_dir/'DISK.asm'}")
        c = count_kinds(_LAST_ASM)
        print(f"STATS N88 instr={c['instr']} data={c['data']} raw={c['raw']}")

    stage = args.stop_after or "全段階"
    print(f"生成した: {d/'N88.ROM'} ({N88_SIZE} bytes, コード {used} bytes)")
    print(f"生成した: {d/'DISK.ROM'} ({DISK_SIZE} bytes)")
    print(f"段階: {stage} / 組み立て時検査 OK（OUT {n_out} 件が付録A と一致）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
