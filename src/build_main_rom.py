#!/usr/bin/env python3
"""
build_main_rom.py — M7段階2a: ディスク無しで自作バナー→Ok→カーソルまで
出す自作ROM一式（N88.ROM / DISK.ROM / FONT.ROM）を組み立てる。

## 出所

- **N88.ROM の起動処理(L1)部分**: `src/l1_ipl/make_ipl_rom.py` の
  `build_n88()` が発行する命令列（docs/spec/l1-ipl.md 付録Aと組み立て時に
  一致検査済み）を、`tools/asm/asm_emit.py` の `render_asm()` で
  Z80アセンブリのテキストへ書き出したもの。段Aではmake_ipl_rom.pyの
  RAM定数をsrc/memmap.py参照に変更したが、生成する命令列は同じである。
- **画面出力(main側L3)部分**: `src/l3_main/screen.asm`（docs/spec/l3-main.md
  だけを見て書いた新規コード）。
- 両者を `tools/asm/z80text.py`（自作Z80テキストアセンブラ）で1本に
  組み上げる。挿入点は「画面ハードウェア初期化が終わり、IM2/EIで定常状態へ
  入る直前」（`src/l1_ipl/make_ipl_rom.py` の `emit_font_sample()` と同じ
  挿入点）。ここへの CALL 追加は OUT を1つも増やさないので、
  L1 の適合条件（docs/spec/l1-ipl.md 第6節、OUT列だけの比較）には無関係。

- **DISK.ROM**: `src/l3_service/make_subrom.py`（既存・無変更）。
- **FONT.ROM**: `src/l2_font/make_font_rom.py`（既存・無変更。
  vendor/unscii・vendor/misaki の字形データを使う。私物の公式ROMではないので
  CLAUDE.md「パスの扱い」の環境変数縛りの対象外——tools/verify_l2.sh と
  同じ扱い）。

## 使い方

    python3 src/build_main_rom.py <出力先ディレクトリ>
    python3 src/build_main_rom.py <出力先> --extra-lines 25   # スクロール試験
    python3 src/build_main_rom.py <出力先> --inject-address-fault   # 故障注入（自己検査用）
"""

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools" / "asm"))
sys.path.insert(0, str(REPO / "src" / "l1_ipl"))

import asm_emit  # noqa: E402
import make_ipl_rom  # noqa: E402
import z80text  # noqa: E402
import memmap  # noqa: E402

N88_SIZE = make_ipl_rom.N88_SIZE
FILL = make_ipl_rom.FILL

SCREEN_ASM = REPO / "src" / "l3_main" / "screen.asm"
KEYBOARD_ASM = REPO / "src" / "l3_main" / "keyboard.asm"
VSYNC_REGCHECK_ASM = REPO / "src" / "l3_main" / "vsync_regcheck.asm"
KEY_TABLE_ASM = REPO / "src" / "l3_main" / "key_table_gen.asm"
MAIN_SUB_READ_ASM = REPO / "src" / "l3_main" / "main_sub_read.asm"
DISK_READ_RETRY_ASM = REPO / "src" / "l3_main" / "disk_read_retry.asm"
MAIN_SUB_READ_CHR_ASM = REPO / "src" / "l3_main" / "main_sub_read_chr.asm"

# M7段階3b: BASIC核(直接モードPRINT)。src/l4_basic/*.asm・生成物。
L4_TOKENS_ASM = REPO / "src" / "l4_basic" / "tokens.asm"
L4_PRINT_DISPATCH_ASM = REPO / "src" / "l4_basic" / "print_dispatch.asm"
L4_ERRORS_ASM = REPO / "src" / "l4_basic" / "errors.asm"
L4_LEXER_ASM = REPO / "src" / "l4_basic" / "lexer.asm"
L4_MBF_ASM = REPO / "src" / "l4_basic" / "mbf_single.asm"
# M7段階4b-3: 倍精度(mbf_double.asm)を連結する。ヘッダコメントのとおり
# mbf_single.asmの直後に連結して1アセンブル単位にする前提(DA_*/DB_*等
# mbf_single.asm定義済みシンボルを参照する)。
L4_MBF_DOUBLE_ASM = REPO / "src" / "l4_basic" / "mbf_double.asm"
L4_INTERP_ASM = REPO / "src" / "l4_basic" / "interp.asm"
# M7段階5a: プログラムモード(行の入力・保存・LIST・NEW)。program.asm
L4_PROGRAM_ASM = REPO / "src" / "l4_basic" / "program.asm"
# M7段階5b: RUNとプログラムの実行(GOTO/FOR/GOSUB/STOP/変数)。run.asm
L4_RUN_ASM = REPO / "src" / "l4_basic" / "run.asm"
L4_FILES_ASM = REPO / "src" / "l4_basic" / "files.asm"
L4_LOAD_ASM = REPO / "src" / "l4_basic" / "load.asm"
L4_SAVE_ASM = REPO / "src" / "l4_basic" / "save.asm"
L4_LOAD_GAP_ASM = REPO / "src" / "l4_basic" / "load_gap.asm"

# 拡張ROMバンク(4th ROM)の土台。docs/spec/ext-rom-bank.md 参照。
EXT_BANK_DIR = REPO / "src" / "ext_bank"
EXT_BANK_RELAY_ASM = EXT_BANK_DIR / "relay.asm"
EXT_BANK_SELFTEST_ASM = EXT_BANK_DIR / "selftest.asm"
EXT_BANK_WINCALL_PROBE_ASM = EXT_BANK_DIR / "wincall_probe.asm"

# 故障注入（tools/l4_basic_selftest.sh の陰性対照用）。
# 数値の前置空白(正/0のとき)を出す2行(PUSH HLとLD A,' ')を削り、
# 書式が崩れることを確かめる。
L4_SIGN_SPACE_FAULT_OLD = "_l4pn_pos:\n    PUSH HL\n    LD A,' '\n    CALL PRINT_CHAR\n    POP HL"
L4_SIGN_SPACE_FAULT_NEW = "_l4pn_pos:\n    NOP"

# 故障注入: ゾーン幅(interp.asmのZONE_WIDTH EQU 14)を変える。
L4_ZONE_WIDTH_FAULT_OLD = "ZONE_WIDTH EQU 14"
L4_ZONE_WIDTH_FAULT_NEW = "ZONE_WIDTH EQU 10"

# 故障注入: L4_TOKEN_TABLE(tokens.asm)のABSエントリの語長フィールドを
# 3→2に壊す(トークン値自体を変えるだけでは、LEX_SELFTESTが「期待値」も
# 同じ壊れた表から読むため自己参照的に一致してしまい検出できないと判明
# した。語長を壊すと、自己一致に使う語の切り出し長・トークン位置の計算
# 自体がずれるため、LEX_MATCH_WORDの独立な探索結果と食い違い、検出できる)。
L4_TOKEN_FAULT_OLD = '    db 3, "ABS", 0x88'
L4_TOKEN_FAULT_NEW = '    db 2, "ABS", 0x88'

# 故障注入: Missing operand(22、l4-basic.md 第6.1.1節)の判定を外す。
# _l4factor_bad_missingでのERROR_KIND=22の代入だけを削り、被演算子が
# 無いまま式が終わった場合も既定のSyntax error(2)のまま出るようにする。
L4_MISSING_OPERAND_FAULT_OLD = "_l4factor_bad_missing:\n    LD A,22\n    LD (ERROR_KIND),A\n_l4factor_bad_ret:"
L4_MISSING_OPERAND_FAULT_NEW = "_l4factor_bad_missing:\n_l4factor_bad_ret:"

# 挿入点の目印。render_asm() の出力に必ず1回だけ現れる
# （make_ipl_rom.build_n88() の「IM2ベクタページをIへ積む」直前）。
INSERT_MARK = "    LD A,VEC_TABLE>>8"

# 故障注入（tools/l3_main_selftest.sh の陰性対照用）。
# 番地の式（addr = TEXT_BASE + row*STRIDE + col、l3-main.md 第2節）を
# 1バイトずらす。screen.asm 側の該当行はこの文字列で一意に現れる。
FAULT_OLD = "    LD HL,TEXT_BASE\n    LD (VAR_ROWBASE),HL"
FAULT_NEW = "    LD HL,TEXT_BASE+1\n    LD (VAR_ROWBASE),HL"

# M7段階2b: VSYNCハンドラ(make_ipl_rom.sub_vsync_handler)が固定で出す
# カーソル位置(X=22,Y=1)の2個のOUTを、keyboard.asmのL3_VSYNC_HOOK呼び出しへ
# 置き換える。make_ipl_rom.py自体は無変更（render_asm()の出力テキストへの
# 置換であり、INSERT_MARK/FAULT_OLDと同じ手法）。置き換え後もVSYNC
# ハンドラ内のOUT(0x50)は2回のまま(l3-main.mdの番地の式に無関係、
# L1側のCRTCコマンド書式(l1-ipl.md第5d節)のパラメータ2バイトという構造は
# 変わらない)。
#
# 置換前後でバイト数を8バイトのまま変えない（CALL nn=3バイト+NOP×5）。
# render_asm()はmake_ipl_rom.pyがPythonの2パスアセンブラで内部的に確定した
# バイト位置を書き出したものであり、IM2ベクタテーブル直前の詰め物
# （align_page()）は「次のラベルが256バイト境界に来るまで」計算された
# **固定件数**の db として書き出される（z80textの再アセンブル時に
# 動的再計算されるわけではない）。ここでバイト数を変えると詰め物の数が
# 合わなくなり、VEC_TABLEが256バイト境界からずれ、IM2の割り込みベクタ
# 引き（(I<<8)|レベル）が完全に外れて暴走する（実機で確認済み。
# 5バイト短いCALL単体に置き換えたところ、VSYNC割り込みが初めて発生する
# 箇所でCPUが無関係な番地へ飛び、L1適合検査①が344件目で全く別内容に
# 化けて不合格になった）。バイト数を揃えることでこれを避けている。
CURSOR_OLD = "    LD A,0x16\n    OUT (0x50),A\n    LD A,0x01\n    OUT (0x50),A"
CURSOR_NEW = "    CALL L3_VSYNC_HOOK\n    NOP\n    NOP\n    NOP"
# WIDTH（l4-program.md 5.6.5）: 20行は0x19・25行は0x39を、垂直同期のたびにポート0x31へ出す。
# ハンドラが出す2個の「LD A,0x19／OUT (0x31),A」（各4バイト）を、RAMの現在値を読む形
# （各5バイト）へ置き換える。増える2バイトぶん、上のCURSOR_NEWのNOPを2個減らして
# 全体のバイト数を保つ（VEC_TABLEの256バイト境界を動かさない。上の長い注記と同じ理由）。
P31_OLD = "    LD A,0x19\n    OUT (0x31),A\n"
P31_NEW = "    LD A,(MM_N_ACTIVE)\n    AND 4\n    LD B,A\n    LD A,(MM_SCR_P31)\n    OR B\n    OUT (0x31),A\n"

# 故障注入（陰性対照専用、tools/vsync_regcheck_selftest.sh）。VSYNC_HANDLER
# 冒頭・末尾のレジスタ退避(PUSH/POP、src/l1_ipl/make_ipl_rom.py
# sub_vsync_handlerの「レジスタ退避」節参照)を無効化し、修正前の
# 「一切PUSH/POPしない」状態を再現する。バイト数を1:1のNOPへ置き換える
# ことで揃える(PUSH AF/BC/DE/HLは1バイト×4、PUSH IX/IYは2バイト×2で
# 計8バイト、POP側も同型に8バイト。CURSOR_OLD/NEWと同じ理由——
# VEC_TABLEの256バイト境界整列はPython側の2パスアセンブラが確定した
# レイアウトなので、置換後もバイト数を変えてはいけない)。
VSYNC_PUSH_OLD = "    PUSH AF\n    PUSH BC\n    PUSH DE\n    PUSH HL\n    PUSH IX\n    PUSH IY"
VSYNC_PUSH_NEW = "    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP"
VSYNC_POP_OLD = "    POP IY\n    POP IX\n    POP HL\n    POP DE\n    POP BC\n    POP AF"
VSYNC_POP_NEW = "    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP"

# カーソル追従の故障注入（tools/l3_main_selftest.sh --cursor-fault 相当）。
# SET_CURSOR(keyboard.asm)のCOL/ROWの出力順を1バイトずらす。
# （40桁のX＝2×桁の分岐を SET_CURSOR に足したため、COL出力とROW出力が隣り合わなくなった。
#  ROW出力の側（直後が RET）を1ずらす形に対象を変えた。）
CURSOR_FAULT_OLD = "    LD A,(VAR_ROW)\n    OUT (50h),A\n    RET"
CURSOR_FAULT_NEW = "    LD A,(VAR_ROW)\n    INC A\n    OUT (50h),A\n    RET"

# M7段階3b追記2: 故障注入（SPACE(09H:6)のエコー前進を無効化し、段階3b
# までの「SPACEは書かない」変種へ戻す。l3-main.md 第9節末尾の追記の
# 検出力の陰性対照）。SPACE判定のビット比較先を存在しない値(7、
# SPACE_BITは6)に変え、_kr_not_space側へ必ず抜けさせる(分岐そのものを
# 削ると別の構造に化けるため、判定条件だけを外す)。抜けた後は通常の
# コード表参照に進むが、port 0x09 は BASE_CODE_TAB 等どの表にも
# エントリが無い(0x00=無視)ため、結果的に元の「無視する」挙動に戻る。
KEYBOARD_SPACE_FAULT_OLD = (
    "    LD A,C\n"
    "    CP SPACE_PORT\n"
    "    JR NZ,_kr_not_space\n"
    "    LD A,B\n"
    "    CP SPACE_BIT"
)
KEYBOARD_SPACE_FAULT_NEW = (
    "    LD A,C\n"
    "    CP SPACE_PORT\n"
    "    JR NZ,_kr_not_space\n"
    "    LD A,B\n"
    "    CP 7"
)

# 故障注入（tools/l3_main_selftest.sh の陰性対照用）。BASE_CODE_TAB の
# Q(04H:1、l3-main.md第9節)の1エントリだけを変える
# （tools/gen_l3_key_table.py --check で検査済みの表を、生成後に
# 1バイトだけ壊す）。
KEY_TABLE_FAULT_OLD = "    DB 0x70, 0x71, 0x72, 0x73, 0x74, 0x75, 0x76, 0x77"
KEY_TABLE_FAULT_NEW = "    DB 0x70, 0x51, 0x72, 0x73, 0x74, 0x75, 0x76, 0x77"

# M7段階2c: 故障注入（SHIFT_CODE_TAB のQ(04H:1)エントリを変える）。
# CAPS_CODE_TABとSHIFT_CODE_TABは04:1の行(0x50,0x51,...)が同一の内容
# なので、直前のGRPH由来の行(0x7E始まり、SHIFT_CODE_TABにしか無い)を
# 含めて3行まとめて置換対象にし、一意に絞る。
KEY_TABLE_SHIFT_FAULT_OLD = (
    "    DB 0x7E, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47\n"
    "    DB 0x48, 0x49, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E, 0x4F\n"
    "    DB 0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57"
)
KEY_TABLE_SHIFT_FAULT_NEW = (
    "    DB 0x7E, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47\n"
    "    DB 0x48, 0x49, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E, 0x4F\n"
    "    DB 0x50, 0x99, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57"
)

# M7段階2c: 故障注入（既定の属性域DEFAULT_ATTRの先頭バイトを変える。
# l3-main.md 第14節nonzero_patternの検出力の陰性対照）。
# （WIDTH実装でDEFAULT_ATTRの40バイト表をCLEAR_ROWの繰り返しに替えたため、
#  位置バイト0x80を0x81に変える形で既定の並びを壊す。）
DEFAULT_ATTR_FAULT_OLD = (
    "_cr_attr:\n"
    "    LD (HL),080h"
)
DEFAULT_ATTR_FAULT_NEW = (
    "_cr_attr:\n"
    "    LD (HL),081h"
)

# M7段階2c: 故障注入（スクロール範囲を第15節fkey_row_reservedの
# USABLE_ROWS基準からやめ、予約行の1行先まで巻き込んでコピーする）。
# STRIDE*(ROWS-1)ではLDIRの書き込み範囲(2280バイト)がたまたま正常時の
# 連続書き込み長と同じ大きさになり検出力が無かった(クリア分の120バイトが
# LDIR範囲に内包されて別ランに分かれるだけで、2280バイトのランは残る)ため、
# ROWS(=20)そのものを使い2400バイトへずらす(初期化クリアと同じ大きさに
# 重なるほうを選び、"2280バイトのランが無くなる"という明確な違いにする)。
# （CONSOLE実装で書き写しをバンク0 wb_scroll へ移したため、mainのSCROLLで窓の下端の行の
#  あとにもう1行〔下の行＝予約行〕を余計に消す形にする。起動時は書き写し2160バイト＋消去120バイトの
#  連続2280バイトに、さらに120バイトが続いて2400バイトの連続になり、2280バイトの連続が消える。）
SCROLL_RANGE_FAULT_OLD = "    CALL EXT_BANK_CALL\n    JP CLEAR_ROW"
SCROLL_RANGE_FAULT_NEW = "    CALL EXT_BANK_CALL\n    CALL CLEAR_ROW\n    JP CLEAR_ROW"

# 故障注入: 第16節HOME/CLR(08H:0)のSHIFT分岐を反転する（自己検査の陰性
# 対照専用。tools/l3_screen_editor_selftest.sh）。無修飾=clear/SHIFT=home
# という対応が壊れたことを検出できるかを確かめる。
EDITKEY_HOME_CLR_FAULT_OLD = (
    "_kr_home_or_clr:\n"
    "    LD A,(KEY_NEW+MOD_PORT)\n"
    "    BIT SHIFT_BIT,A\n"
    "    JR NZ,_kr_do_clr"
)
EDITKEY_HOME_CLR_FAULT_NEW = (
    "_kr_home_or_clr:\n"
    "    LD A,(KEY_NEW+MOD_PORT)\n"
    "    BIT SHIFT_BIT,A\n"
    "    JR Z,_kr_do_clr"
)

# 故障注入: 第4.2版第8節「キーリピート」の遅延を255フレームへ引き伸ばし、
# テストで使う程度の長押し(数百フレーム未満)では実質発火しないようにする
# （自己検査の陰性対照専用。tools/l3_screen_editor_selftest.sh）。
KEY_REPEAT_DELAY_FAULT_OLD = "KEY_REPEAT_DELAY    EQU 30"
KEY_REPEAT_DELAY_FAULT_NEW = "KEY_REPEAT_DELAY    EQU 255"

# 拡張ROMバンク: 定常状態(STEADY_WAIT、IM2/I/EI設定済み)に入った直後の
# 挿入点。--enable-ext-bank-selftestのときだけ、ここへ
# EXT_BANK_LOOP_TEST(割り込みを有効にしたまま多数回EXT_BANK_CALLを
# 呼ぶ自己検査)の呼び出しを差し込む。STEADY_WAITはHALT/JPで毎フレーム
# 回るループなので、呼び出し先は自前で「実行済みフラグ」を見て
# 2回目以降は素通りする(src/ext_bank/selftest.asm EXT_BANK_LOOP_TEST)。
STEADY_WAIT_MARK = "STEADY_WAIT:\n"

# 起動用セクタの受け渡し（docs/spec/l3-boot-sector.md 第2版）。配布ビルドで
# IM2/EIの設定直後・STEADY_WAITの手前に1回だけ通る位置へ差し込む（MAINから
# JPで入りCALLを積んでいない位置なので、ここのSPは常にMM_STACK_TOP）。
# 窓(0x6000-0x7FFF)より手前のL1域に置かれるので、起動用セクタのコードが
# 戻ってくる番地(BOOT_SECTOR_RETURN)も窓の外になる。
#
# 仕様が決めていることと、ここで自作として決めたこと:
# - READを頼む前に IN 40 の bit3 を見る。1なら sub に何も頼まず（ポートFC〜FFに
#   触れず）BASICへ進む。0のときだけ READを頼む（第1.4.1節）。見るのはここでの
#   1回だけで、VRTCの待ちとは兼ねない（読みの回数は自由とされている。自作の判断）。
# - 読むのはドライブ1の(0,0,1)の256バイト、置く先はC000〜C0FF（第1.1節）。
#   bit3=0 で読めなければ起動用セクタは実行せずBASICへ進む（ディスク無しは bit3 で先に分かれる。第1.2節・第1.4節）。
#   読めない4形でBASICへ進むのは自作の判断（第6節7で判定外）。
# - 入口の状態は第2節の表のとおり（AF=0100 BC=0001 DE=C100 HL=C000
#   IX=IY=FFFF SP=E5F4 割り込み許可 I=F3）。
# - I=F3 のまま割り込みを受けられるよう、F300〜F305 に自作のベクタ3語を置く
#   （置き場は自作の判断。F248〜F3C7はCPUスタック域で、受け渡し中は使っていない）。
# - スタックの先頭には「戻ればBASICへ進む」番地を積む。値は合わせない（第3.2節）。
# - 戻ったら SP・I を自作の値へ戻し、バナーとOkを出してBASICへ進む。RAMの作業域は
#   初期化し直さない（自作の判断）。
# - 読み込みから受け渡しの間は MM_IK_TICK=1（フックの再入扱い）にして、VSYNCフックが
#   キー入力・行編集を動かさないようにする（自作の判断。割り込み自体は止めない）。
BOOT_SECTOR_TEXT = """\
; ---- 起動用セクタの受け渡し（docs/spec/l3-boot-sector.md 第2版）----
BOOT_SECTOR_START:
    IN A,(040h)
    BIT 3,A
    JR NZ,BOOT_SECTOR_BASIC     ; bit3=1: 起動を試みない。FC〜FFに触れずBASICへ（第1.4.1節）
    LD A,001h
    LD (MM_IK_TICK),A           ; 受け渡しが終わるまでフックはBASICの入力処理をしない
    XOR A                       ; ドライブ1（bit0=0）の(0,0,1)
    CALL MAIN_SUB_READ_KNOWN_RETRY
    JR C,BOOT_SECTOR_BASIC      ; 読めない: 実行せずBASICへ（第1.2節）
    LD HL,MM_MAIN_SUB_SECTOR_BUF
    LD DE,0C000h
    LD BC,256
    LDIR                        ; 読み込み先 C000〜C0FF（第1.1節）
    DI
    LD HL,SAFE_VEC
    LD (0F300h),HL              ; level 0
    LD (0F304h),HL              ; level 2
    LD HL,VSYNC_HANDLER
    LD (0F302h),HL              ; level 1
    LD A,0F3h
    LD I,A                      ; I=F3（第2節）
    LD SP,0E5F6h
    LD HL,BOOT_SECTOR_RETURN
    PUSH HL                     ; SP=E5F4、先頭2バイトは戻ればBASICへ進む番地（第3.2節）
    XOR A                       ; 読み込んだドライブ1（サブへの要求と同じ番号）
    LD (0EC85h),A              ; 起動ドライブ番号。文字列連結の一時領域と重なる
    LD HL,00100h
    PUSH HL
    POP AF                      ; AF=0100
    LD BC,00001h
    LD DE,0C100h
    LD HL,0C000h
    LD IX,0FFFFh
    LD IY,0FFFFh
    EI                          ; 割り込み許可のまま渡す（第2節）
    JP 0C000h
BOOT_SECTOR_RETURN:
    DI
    LD SP,MM_STACK_TOP
    LD A,VEC_TABLE>>8
    LD I,A
BOOT_SECTOR_BASIC:
    DI
    CALL SCREEN_BANNER
    XOR A
    LD (MM_IK_TICK),A
    EI
"""
BOOT_SECTOR_MARK = "STEADY_WAIT:\n"
SCREEN_BANNER_MARK = "SCREEN_BANNER:\n"

# 拡張ROMバンク: 中継ルーチン(EXT_BANK_CALL)・割り込み処理
# (VSYNC_HANDLER・L3_VSYNC_HOOK)が窓(0x6000-0x7FFF)の外に無ければ
# ならない(docs/spec/ext-rom-bank.md 第2節 制約1・2)。ROM_VERSION予約
# 番地の検査(assemble()内)と同じ「ビルド時に機械的に落とす」流儀で
# 検査する。
EXT_BANK_WINDOW_START = 0x6000
EXT_BANK_INTERRUPT_SAFE_LABELS = (
    "VSYNC_HANDLER", "L3_VSYNC_HOOK", "EXT_BANK_CALL", "EXT_BANK_JUMP_HL",
    "EXT_BANK_MAIN_CALL", "_ext_bank_main_jump", "EXT_BANK_CALL_CAPTURE")

# 拡張ROMバンク: バンク側ルーチンから1回CALLして戻ってよい常駐部ルーチン
# 一覧(docs/spec/ext-rom-bank.md 第2節 制約3(a)〜(c)、
# docs/notes/ext2-relay-to-resident-results.md で測定済み)。まずは単精度の
# 四則演算・比較・FIN/FOUT等、mbf_single.asm の公開ラベル(内部ヘルパは
# 含めない)。いずれも既存の配置(案C、既存モジュールの配置は動かさない)で
# 既に0x6000未満にある(実測: 最も番地の大きいMBF_FOUTでも0x2503付近、
# 窓の先頭0x6000まで大きな余白がある)。制約3(b)(c)(=呼び先が0x71/0x32・
# EXT_BANK_CALLへ触れない、1回CALLされて戻るだけ)は個々の呼び出し側の
# 設計規律であり、ここでは(a)(番地が窓の外にあること)だけを機械的に検査
# する。
EXT_BANK_CALLABLE_RESIDENT_LABELS = (
    # 字句小ヘルパはRAM走査だけ。再入・バンク切替・窓内CALLを行わない。
    "PEEK_CHAR", "SKIP_SPACES", "FOLD_UPPER", "ADV_PTR",
    "MBF_ADD", "MBF_SUB", "MBF_NEG", "MBF_CMP", "MBF_MUL", "MBF_DIV",
    "MBF_INT_TO_SINGLE", "MBF_FIN", "MBF_FOUT",
    "FIN_ACC_TO_SINGLE_AWAY",
    # 2026-09-20追記(SQR、第4.16b節): mbf_double.asmの倍精度ルーチン。
    # bank0.asm EXT_BANK0_SQR_ENTRYがニュートン法(倍精度)で使う。
    "MBF_STOD", "MBF_DADD", "MBF_DDIV", "MBF_DTOS",
    # 2026-09-20追記(SIN/COS/TAN、第4.16a節): TRUNC_TO_SINGLE(0方向への
    # 切り捨て)。bank0.asm SC_RR_REDUCE/SC_SIN_COREが範囲縮約のfloorに使う
    # (呼び出し箇所はいずれも被演算子が非負であることが構造上保証されて
    # いるため、0方向切り捨て=floorとして使える)。
    "TRUNC_TO_SINGLE",
    # 2026-09-20追記(ATN/EXP/LOG、第4.16b節): MBF_CMP(既にリストにある)に
    # 加え、LOGのe_raw→単精度化にMBF_INT_TO_SINGLE(既にリストにある)を
    # 新規に使う。EXPのny→整数化はMBF_ROUND_TO_INT16(run.asm)を呼ぶと
    # その番地がちょうど窓(0x6000以上)へ入ってしまう(ATN/EXP/LOG追加で
    # N88.ROMの総バイト数が伸びたため)ことが分かったため、bank0.asm
    # 側でAEL_EXP_NY_TO_INT16として自己完結に実装し直した(常駐呼び出し
    # にしない、二重実装ではあるが窓外の空きが尽きているための判断)。
)

# バンク1のFILES/LOAD/PRINT USING/ON/WHILE/DIMが窓外中継で呼ぶmain側ルーチン。
# バンクROMを別に組み立てるため、実ビルドのラベル番地を渡す。
EXT_BANK1_MAIN_ADDR_LABELS = {
    "CAP_ADDR_LOAD_PROGRAM_TYPE": "mc_load_program_type",
    "CAP_TRACE_TRON_TEXT": "TRACE_TRON_TEXT",
    "CAP_TRACE_TROFF_TEXT": "TRACE_TROFF_TEXT",
    "CAP_TRACE_MATCH": "TRY_MATCH_KEYWORD_GENERIC",
    "CAP_TRACE_ERROR": "ERR_SET_A",
    "CAP_DELETE_TEXT": "DELETE_TEXT",
    "CAP_DELETE_PARSE_FIND": "DELETE_PARSE_FIND",
    "CAP_DELETE_REMOVE": "PROGRAM_DELETE_AT",
    "CAP_INPUT_POLL": "S9C_POLL",
    # FIELDのAS照合はmain窓を復元した先で既存文字列を読む。
    "CAP_ADDR_RF_AS_WORD": "sq_as_word",
    "CAP_ADDR_RF_LEX_IDENT_CONSUME": "LEX_IDENT_CONSUME",
    "CAP_ADDR_RF_PARSE_INT_ARG": "PARSE_INT_ARG",
    "CAP_ADDR_RF_SQ_ERROR": "SQ_ERROR",
    "CAP_ADDR_RF_VAR_WRITE_STRING": "VAR_WRITE_STRING",
    "CAP_ADDR_RF_rf_end": "rf_end",
    "CAP_ADDR_RF_sq_bad": "sq_bad",
    "CAP_ADDR_RF_sq_buffer": "sq_buffer",
    "CAP_ADDR_RF_sq_comma": "sq_comma",
    "CAP_ADDR_RF_sq_current": "sq_current",
    "CAP_ADDR_RF_sq_keyword": "sq_keyword",
    "CAP_ADDR_RF_sq_number": "sq_number",
    "CAP_ADDR_RF_sq_syntax": "sq_syntax",
    "CAP_ADDR_BINARY_ARG": "BINARY_ARG",
    "CAP_ADDR_BINARY_FILL": "BINARY_FILL",
    "CAP_ADDR_BINARY_TAKE": "BINARY_TAKE",
    "CAP_ADDR_ML_CALL_USER": "ML_CALL_USER",

    # c1: 窓を復元してmain入口へ戻る中継。
    "CAP_ADDR_ADV_PTR": "ADV_PTR",
    "CAP_ADDR_AT_END": "AT_END",
    "CAP_ADDR_DATA_PARSE_NUMBER_LITERAL": "DATA_PARSE_NUMBER_LITERAL",
    "CAP_ADDR_DATA_PARSE_RAW_TOKEN": "DATA_PARSE_RAW_TOKEN",
    "CAP_ADDR_DATA_SCAN": "DATA_SCAN",
    "CAP_ADDR_FOLD_UPPER": "FOLD_UPPER",
    "CAP_ADDR_NEWLINE": "NEWLINE",
    "CAP_ADDR_PEEK_CHAR": "PEEK_CHAR",
    "CAP_ADDR_PRINT_CHAR": "PRINT_CHAR",
    "CAP_ADDR_PRINT_UDEC": "PRINT_UDEC",
    "CAP_ADDR_SKIP_SPACES": "SKIP_SPACES",
    "CAP_ADDR_MAIN_CALL": "EXT_BANK_MAIN_CALL",

    "AP_SKIP_ADDR": "SKIP_SPACES",
    "AP_PEEK_ADDR": "PEEK_CHAR",
    "AP_ADV_ADDR": "ADV_PTR",
    "AP_EXPR_ADDR": "LOGIC_OR_EXPR",
    "AP_INT_ADDR": "VAL_TO_INT16_CUR",

    "CI_EXPR_ADDR": "LOGIC_OR_EXPR",
    "CI_ISNEG_ADDR": "VAL_IS_NEGATIVE",
    "CI_TOINT_ADDR": "CUR_TO_INT16",
    "CI_LOADA_ADDR": "VAL_LOAD_CUR_TO_OPA",
    "CI_MUL_ADDR": "MBF_MUL",
    "CI_DIV_ADDR": "MBF_DIV",
    "CI_I2S_ADDR": "MBF_INT_TO_SINGLE",
    "CI_ROUND_ADDR": "MBF_ROUND_TO_INT16",
    "CI_EXTCALL_ADDR": "EXT_BANK_CALL",
    "GP_ISSTR_ADDR": "FN_IS_STRING",
    "GP_STREXPR_ADDR": "STRING_EXPR",
    "GP_EXTCALL_ADDR": "EXT_BANK_CALL",
    "B1_DIM_BODY_ADDR": "ARRAY_DIM",
    "B1_DIM_SKIP_SPACES_ADDR": "SKIP_SPACES",
    "B1_DIM_LEX_IDENT_CONSUME_ADDR": "LEX_IDENT_CONSUME",
    "B1_DIM_PEEK_CHAR_ADDR": "PEEK_CHAR",
    "B1_DIM_ADV_PTR_ADDR": "ADV_PTR",
    "B1_DIM_LOGIC_OR_EXPR_ADDR": "LOGIC_OR_EXPR",
    "B1_DIM_VAL_TO_INT16_CUR_ADDR": "VAL_TO_INT16_CUR",
    "B1_DIM_ARRAY_FIND_ADDR": "ARRAY_FIND",
    "B1_DIM_ARRAY_ALLOC_ADDR": "ARRAY_ALLOC",
    "OW_MAIN_CALL_ADDR": "EXT_BANK_MAIN_CALL",
    "OW_SKIP_ADDR": "SKIP_SPACES",
    "OW_PEEK_ADDR": "PEEK_CHAR",
    "OW_ADV_ADDR": "ADV_PTR",
    "OW_EXPR_ADDR": "LOGIC_OR_EXPR",
    "OW_INT_ADDR": "CUR_TO_INT16",
    "OW_NONZERO_ADDR": "IF_TEST_NONZERO",
    "OW_ERROR_WORD_ADDR": "TRY_MATCH_ERROR",
    "OW_GOTO_WORD_ADDR": "TRY_MATCH_GOTO",
    "OW_GOSUB_WORD_ADDR": "TRY_MATCH_GOSUB",
    "OW_LINENUM_ADDR": "PARSE_LINENUM_CUR",
    "OW_FIND_LINE_ADDR": "RUN_FIND_LINE",
    "OW_ENTER_ADDR": "RUN_ENTER_RECORD",
    "OW_GOSUB_PUSH_ADDR": "RUN_GOSUB_PUSH",
    "OW_FOR_SLOT_ADDR": "FOR_SLOT_ADDR",
    "OW_FOR_ROOM_ADDR": "OW_FOR_ROOM",

    "PU_MAIN_CALL_ADDR": "EXT_BANK_MAIN_CALL",
    "PU_SKIP_ADDR": "SKIP_SPACES",
    "PU_PEEK_ADDR": "PEEK_CHAR",
    "PU_ADV_ADDR": "ADV_PTR",
    "PU_IDENT_ADDR": "LEX_IDENT_PEEK",
    "PU_STRING_ADDR": "STRING_EXPR",
    "PU_EXPR_ADDR": "LOGIC_OR_EXPR",
    "PU_LOAD_D_ADDR": "VAL_LOAD_CUR_TO_OPA_D",
    "PU_DFOUT_ADDR": "MBF_DFOUT",
    "PU_PRINT_ADDR": "PRINT_CHAR",
    "PU_NEWLINE_ADDR": "NEWLINE",
    "BANK1_MAIN_CALL_ADDR": "EXT_BANK_MAIN_CALL",
    "RN_CHAR_ADDR": "PRINT_CHAR",
    "RN_DETECT_ADDR": "N_DETECT",
    "RN_ERROR_ADDR": "ERR_SET_A",
    "RN_RESET_ADDR": "RUN_CLEAR_STATE",
    "RN_UDEC_ADDR": "PRINT_UDEC",
    "RN_NEWLINE_ADDR": "NEWLINE",
    "PA_EXTCALL_ADDR": "EXT_BANK_CALL",
    "BANK1_SKIP_SPACES_ADDR": "SKIP_SPACES",
    "BANK1_PEEK_CHAR_ADDR": "PEEK_CHAR",
    "BANK1_LEX_IDENT_PEEK_ADDR": "LEX_IDENT_PEEK",
    "BANK1_PARSE_INT_ARG_ADDR": "PARSE_INT_ARG",
    "BANK1_READ_CHR_ADDR": "MAIN_SUB_READ_CHR_RETRY",
    "BANK1_N_COMPLEX_ADDR": "N_COMPLEX_CALL",
    "BANK1_PRINT_CHAR_ADDR": "PRINT_CHAR",
    "BANK1_NEWLINE_ADDR": "NEWLINE",
    "BANK1_ADV_PTR_ADDR": "ADV_PTR",
    "BANK1_AT_END_ADDR": "AT_END",
    "BANK1_PROGRAM_CLEAR_ADDR": "PROGRAM_CLEAR",
    "BANK1_PARSE_LINENUM_ADDR": "PARSE_LINENUM",
    "BANK1_PROGRAM_STORE_LINE_ADDR": "PROGRAM_STORE_LINE",
    "BANK1_SELECT_ERROR_MSG_ADDR": "SELECT_ERROR_MSG",
    "BANK1_ERR_BELL_ADDR": "ERR_BELL",
    "BANK1_PRINT_STR_ADDR": "PRINT_STR",
    "BANK1_OK_TXT_ADDR": "OK_TXT",
}

EXT_BANK2_MAIN_ADDR_LABELS = {
    "CAP_ADDR_SAVE_PROGRAM_TYPE": "mc_save_program_type",
    "CAP_ADDR_RF_TRY_TRANSFER": "RF_TRY_TRANSFER",
    "CAP_ADDR_BINARY_ARG": "BINARY_ARG",
    "CAP_ADDR_BINARY_FILL": "BINARY_FILL",
    "CAP_ADDR_BINARY_TAKE": "BINARY_TAKE",
    "CAP_ADDR_ML_CALL_USER": "ML_CALL_USER",

    # c1: 窓を復元してmain入口へ戻る中継。
    "CAP_ADDR_ARRAY_SINGLE": "ARRAY_SINGLE",
    "CAP_ADDR_ARRAY_STRING_STORE": "ARRAY_STRING_STORE",
    "CAP_ADDR_ASSIGN_NUMERIC_FROM_CUR": "ASSIGN_NUMERIC_FROM_CUR",
    "CAP_ADDR_ASSIGN_STRING_FROM_TMP": "ASSIGN_STRING_FROM_TMP",
    "CAP_ADDR_MBF_DTOS": "MBF_DTOS",
    "CAP_ADDR_MBF_FOUT": "MBF_FOUT",
    "CAP_ADDR_VAL_LOAD_CUR_TO_OPA": "VAL_LOAD_CUR_TO_OPA",
    "CAP_ADDR_VAL_LOAD_CUR_TO_OPA_D": "VAL_LOAD_CUR_TO_OPA_D",
    "CAP_ADDR_VAL_SET_SINGLE_FROM_RES": "VAL_SET_SINGLE_FROM_RES",
    "CAP_ADDR_MAIN_CALL": "EXT_BANK_MAIN_CALL",

    "AR_PARSE_ADDR": "ARRAY_PARSE",
    "AR_SINGLE_ADDR": "ARRAY_SINGLE",
    "AR_DATA_ADDR": "DATA_READ_ONE",
    "AR_VWRITE_ADDR": "VAR_WRITE_NUMERIC",
    "AR_SWRITE_ADDR": "VAR_WRITE_STRING",
    "AR_SSTORE_ADDR": "ARRAY_STRING_STORE",

    "AR_SKIP_ADDR": "SKIP_SPACES",
    "AR_PEEK_ADDR": "PEEK_CHAR",
    "AR_ADV_ADDR": "ADV_PTR",
    "AR_IDENT_ADDR": "LEX_IDENT_CONSUME",
    "AR_EXPR_ADDR": "LOGIC_OR_EXPR",
    "AR_INT_ADDR": "VAL_TO_INT16_CUR",
    "AR_FIND_ADDR": "ARRAY_FIND",
    "AR_SIZE_ADDR": "ARRAY_SIZE",
    "AR_PAGEFREE_ADDR": "ARRAY_PAGE_FREE",

    "BANK2_MAIN_CALL_ADDR": "EXT_BANK_MAIN_CALL",
    "BANK2_SKIP_SPACES_ADDR": "SKIP_SPACES",
    "BANK2_PEEK_CHAR_ADDR": "PEEK_CHAR",
    "BANK2_ADV_PTR_ADDR": "ADV_PTR",
    "BANK2_AT_END_ADDR": "AT_END",
    "BANK2_READ_CHR_ADDR": "MAIN_SUB_READ_CHR_RETRY",
    "BANK2_SEND_ADDR": "MAIN_SUB_SEND",
    "BANK2_SEND_CONT_ADDR": "MAIN_SUB_SEND_REQUEST_CONT",
    "BANK2_SEND_PAIR_ADDR": "MAIN_SUB_SEND_PAIR",
    "BANK2_RECV_ADDR": "MAIN_SUB_RECV",
    "BANK2_LIST_RENDER_ADDR": "LIST_RENDER_ALL",
    "BANK2_CAPTURE_CHAR_ADDR": "SAVE_CAPTURE_CHAR",
    # グラフィック（src/ext_bank/gfx.asm、l4-graphics.md）
    "GX_EXPECT_ADDR": "EXPECT_CHAR",
    "GX_PARSE_INT_ADDR": "PARSE_INT_ARG",
    "GX_SET_INT_ADDR": "VAL_SET_INT",
    "GX_TEXT_CLS_ADDR": "CLS_SCREEN",
}

EXT_BANK3_MAIN_ADDR_LABELS = {
    "CAP_ADDR_RECORD_OUT": "RECORD_OUT",
    "CAP_ADDR_RF_FUNC": "RF_FUNC",
    "CAP_ADDR_RF_CUR_TO_INT16": "CUR_TO_INT16",
    "CAP_ADDR_RF_LOGIC_OR_EXPR": "LOGIC_OR_EXPR",
    "CAP_ADDR_RF_SQ_ERROR": "SQ_ERROR",
    "CAP_ADDR_RF_STR_COPY_BN": "STR_COPY_BN",
    "CAP_ADDR_RF_VAL_LOAD_CUR_TO_OPA": "VAL_LOAD_CUR_TO_OPA",
    "CAP_ADDR_RF_VAL_LOAD_CUR_TO_OPA_D": "VAL_LOAD_CUR_TO_OPA_D",
    "CAP_ADDR_RF_VAR_GET_OR_CREATE": "VAR_GET_OR_CREATE",
    "CAP_ADDR_RF_sq_syntax": "sq_syntax",
    # INKEY$は窓外のmainキー表を共有し、bank3に複製しない。
    "BASE_CODE_TAB": "BASE_CODE_TAB",
    "KANA_CODE_TAB": "KANA_CODE_TAB",
    "GRPH_CODE_TAB": "GRPH_CODE_TAB",
    "CTRL_CODE_TAB": "CTRL_CODE_TAB",
    "CAPS_CODE_TAB": "CAPS_CODE_TAB",
    "SHIFT_CODE_TAB": "SHIFT_CODE_TAB",
    "IK_DECODE_ADDR": "IK_DECODE_MAIN",
    "RESTORE_PARSE_ADDR": "PARSE_LINENUM_CUR",
    "RESTORE_FIND_ADDR": "RUN_FIND_LINE",
    "CAP_ADDR_ML_ADDRESS_FAST": "ML_ADDRESS_FAST",
    "CAP_ADDR_ML_LVALUE": "ML_LVALUE",
    "CAP_ADDR_ML_TABLE": "ML_TABLE",
    "CAP_ADDR_ML_CALL_USER": "ML_CALL_USER",
    "CAP_ADDR_ML_INVOKE": "ML_INVOKE",
    "CAP_ADDR_ML_VARPTR": "ML_VARPTR",
    "CAP_ADDR_VAR_READ_NUMERIC": "VAR_READ_NUMERIC",

    # c1: 窓を復元してmain入口へ戻る中継。
    "CAP_ADDR_DATA_LITERAL_HELPER": "CAP_DATA_LITERAL_HELPER",
    "CAP_ADDR_ADV_PTR": "ADV_PTR",
    "CAP_ADDR_ARRAY_ELEM_ADDR": "ARRAY_ELEM_ADDR",
    "CAP_ADDR_ARRAY_GET_OR_CREATE_DEFAULT": "ARRAY_GET_OR_CREATE_DEFAULT",
    "CAP_ADDR_ARRAY_PARSE": "ARRAY_PARSE",
    "CAP_ADDR_ASSIGN_CONVERT_CUR": "ASSIGN_CONVERT_CUR",
    "CAP_ADDR_AT_END": "AT_END",
    "CAP_ADDR_DATA_ADVANCE_RECORD": "DATA_ADVANCE_RECORD",
    "CAP_ADDR_EXPECT_CHAR": "EXPECT_CHAR",
    "CAP_ADDR_LEX_IDENT_CONSUME": "LEX_IDENT_CONSUME",
    "CAP_ADDR_LEX_NUMBER": "LEX_NUMBER",
    "CAP_ADDR_LIT_COPY_TO_FINBUF": "LIT_COPY_TO_FINBUF",
    "CAP_ADDR_LIT_TRY_INT16": "LIT_TRY_INT16",
    "CAP_ADDR_MBF_DFIN": "MBF_DFIN",
    "CAP_ADDR_MBF_FIN": "MBF_FIN",
    "CAP_ADDR_MID_COMPUTE": "MID_COMPUTE",
    "CAP_ADDR_PARSE_INT_ARG": "PARSE_INT_ARG",
    "CAP_ADDR_PEEK_CHAR": "PEEK_CHAR",
    "CAP_ADDR_RUN_SKIP_REST_OF_STATEMENT": "RUN_SKIP_REST_OF_STATEMENT",
    "CAP_ADDR_SKIP_SPACES": "SKIP_SPACES",
    "CAP_ADDR_STRING_EXPR": "STRING_EXPR",
    "CAP_ADDR_TRY_MATCH_DATA_KW": "TRY_MATCH_DATA_KW",
    "CAP_ADDR_VAL_NEG": "VAL_NEG",
    "CAP_ADDR_VAL_SET_DOUBLE_FROM_DRES": "VAL_SET_DOUBLE_FROM_DRES",
    "CAP_ADDR_VAL_SET_INT": "VAL_SET_INT",
    "CAP_ADDR_VAL_SET_SINGLE_FROM_RES": "VAL_SET_SINGLE_FROM_RES",
    "CAP_ADDR_MAIN_CALL": "EXT_BANK_MAIN_CALL",

    "T3_STMT_ADDR": "T3_STMT",
    "KY_CLEAR_ADDR": "KEY_CLEAR_ROW",
    "KY_BOOT_ADDR": "KEY_BOOT_DEFAULTS",
    "KY_ALLOC_ADDR": "HEAP_ALLOC_MAIN",
    "KY_MODE_ADDR": "FKEY_MODE_STMT",
    "KY_BANKCALL_ADDR": "EXT_BANK_CALL",
    "IN_TARGET_ADDR": "INPUT_TARGET",
    "IN_TOKEN_ADDR": "INPUT_TOKEN",
    "IN_NUMBER_ADDR": "INPUT_NUMBER",
    "IN_STORE_ADDR": "INPUT_STORE",
    "IN_READLINE_ADDR": "INPUT_READLINE",
    "IN_PRINT_ADDR": "PRINT_CHAR",
    "IN_NEWLINE_ADDR": "NEWLINE",
    "IN_PEEK_ADDR": "PEEK_CHAR",
    "IN_ADV_ADDR": "ADV_PTR",
    "IN_SKIP_ADDR": "SKIP_SPACES",
    "IN_END_ADDR": "AT_END",
    "AR_FRE_ADDR": "ARRAY_FRE",
    "AR_READ_STMT_ADDR": "ARRAY_READ_STMT",
    "S9_FN_IS_STRING_ADDR": "FN_IS_STRING",
    "S9E_OPS_ADDR": "CMP_OPS",
    "S9B_EXPR_ADDR": "LOGIC_OR_EXPR",
    "S9B_CLEAR_ADDR": "RUN_CLEAR_STATE",
    "S9_EXPECT_ADDR": "EXPECT_CHAR",
    "S9_PARSE_INT_ADDR": "PARSE_INT_ARG",
    "S9_STRING_EXPR_ADDR": "STRING_EXPR",
    "S9_IDENT_PEEK_ADDR": "LEX_IDENT_PEEK",
    "S9_NUM_ARG_ADDR": "FTNF_NUM_ARG",
    "S9_LOAD_OPA_ADDR": "VAL_LOAD_CUR_TO_OPA",
    "S9_MBF_SUB_ADDR": "MBF_SUB",
    "S9_SET_SINGLE_ADDR": "VAL_SET_SINGLE_FROM_RES",
    "S9_TO_INT_ADDR": "CUR_TO_INT16",
    "S9_SET_INT_ADDR": "VAL_SET_INT",
    "S9_VAR_GET_ADDR": "VAR_GET_OR_CREATE",
    "S9_COPY_ADDR": "STR_COPY_BN",
    "S9_MATCH_NEXT_ADDR": "TRY_MATCH_NEXT",
    "S9_ENTER_RECORD_ADDR": "RUN_ENTER_RECORD",
    "S9_ADV_RECORD_ADDR": "RUN_ADVANCE_RECORD",
    "S9_PARSE_LINE_ADDR": "PARSE_LINENUM_CUR",
    "S9_FIND_LINE_ADDR": "RUN_FIND_LINE",
    "B3_MAIN_CALL_ADDR": "EXT_BANK_MAIN_CALL",
    "LN_FIN_ADDR": "MBF_FIN",
    "LN_DFIN_ADDR": "MBF_DFIN",
    "LN_FOUT_ADDR": "MBF_FOUT",
    "LN_DFOUT_ADDR": "MBF_DFOUT",
    "LN_ERROR_MESSAGE_ADDR": "_l4brl_msg",
    "HEXCONST_DIRECT_RECORD_ADDR": "DIRECT_RECORD",
    "HEXCONST_INPUT_ERROR_ADDR": "_run_error",
    "HEXCONST_NEG_ADDR": "VAL_NEG",
    "B3_SKIP_SPACES_ADDR": "SKIP_SPACES",
    "B3_LEX_IDENT_CONSUME_ADDR": "LEX_IDENT_CONSUME",
    "B3_DATA_READ_ONE_ADDR": "DATA_READ_ONE",
    "B3_VAR_WRITE_NUMERIC_ADDR": "VAR_WRITE_NUMERIC",
    "B3_VAR_WRITE_STRING_ADDR": "VAR_WRITE_STRING",
    "B3_PEEK_CHAR_ADDR": "PEEK_CHAR",
    "B3_ADV_PTR_ADDR": "ADV_PTR",
    "B3_AT_END_ADDR": "AT_END",
}

# EXT_BANK0_SQR_ENTRY(bank0.asm)が参照する常駐ラベル→bank0.asm側EQU名
# の対応。make_ext_rom_banks.pyの--addrへ実測アドレスを渡すのに使う
# (MBF_ADD_ADDRと同じ手法の汎用版、build_ext_bank_roms参照)。
EXT_BANK0_SQR_ADDR_LABELS = {
    "MBF_STOD_ADDR": "MBF_STOD",
    "MBF_DADD_ADDR": "MBF_DADD",
    "MBF_DDIV_ADDR": "MBF_DDIV",
    "MBF_DTOS_ADDR": "MBF_DTOS",
}

# EXT_BANK0_SIN_ENTRY/COS_ENTRY/TAN_ENTRY(bank0.asm、第4.16a節)が参照する
# 常駐ラベル→bank0.asm側EQU名の対応。EXT_BANK0_SQR_ADDR_LABELSと同じ手法。
EXT_BANK0_SINCOS_ADDR_LABELS = {
    "SIN_ADD_ADDR": "MBF_ADD",
    "SIN_SUB_ADDR": "MBF_SUB",
    "SIN_MUL_ADDR": "MBF_MUL",
    "SIN_DIV_ADDR": "MBF_DIV",
    "SIN_NEG_ADDR": "MBF_NEG",
    "SIN_TRUNC_ADDR": "TRUNC_TO_SINGLE",
}

# EXT_BANK0_ATN_ENTRY/EXP_ENTRY/LOG_ENTRY(bank0.asm、第4.16b節)が参照する
# 常駐ラベル→bank0.asm側EQU名の対応。EXT_BANK0_SINCOS_ADDR_LABELSと同じ手法。
# 第4.19節のDEF FN/SWAP/ERASE本体が窓外中継で呼ぶmain番地。
EXT_BANK0_DEFFN_ADDR_LABELS = {
    "CAP_ADDR_RF_FIELD": "RF_FIELD",
    "CAP_ADDR_RF_LSET": "RF_LSET",
    "CAP_ADDR_RF_RSET": "RF_RSET",
    "CAP_ADDR_ML_DEF": "ML_DEF",
    "CAP_ADDR_ML_ADDRESS": "ML_ADDRESS",
    "CAP_ADDR_ML_TABLE": "ML_TABLE",
    "CAP_ADDR_STR_COPY_BN": "STR_COPY_BN",
    "CAP_ADDR_EXPECT_CHAR": "EXPECT_CHAR",

    # c1: 窓を復元してmain入口へ戻る中継。
    "CAP_ADDR_MBF_NEG": "MBF_NEG",
    "CAP_ADDR_VAL_LOAD_CUR_TO_OPA": "VAL_LOAD_CUR_TO_OPA",
    "CAP_ADDR_VAL_SET_SINGLE_FROM_RES": "VAL_SET_SINGLE_FROM_RES",
    "CAP_ADDR_MAIN_CALL": "EXT_BANK_MAIN_CALL",

    "FN_ARRAY_NORMALIZE_ADDR": "ARRAY_NORMALIZE",
    "FN_ARRAY_PARSE_ADDR": "ARRAY_PARSE",
    "FN_ARRAY_SIZE_ADDR": "ARRAY_SIZE",
    "FN_ARRAY_ERASE_ADDR": "ARRAY_ERASE",
    "FN_ARRAY_TRIM_ADDR": "ARRAY_TRIM",
    "FN_STR_READ_ADDR": "VAR_READ_STRING",
    "FN_ARRAY_READ_ADDR": "ARRAY_READ",
    "FN_MAIN_CALL_ADDR": "EXT_BANK_MAIN_CALL",
    "FN_SKIP_ADDR": "SKIP_SPACES",
    "FN_PEEK_ADDR": "PEEK_CHAR",
    "FN_ADV_ADDR": "ADV_PTR",
    "FN_IDENT_ADDR": "LEX_IDENT_CONSUME",
    "FN_IDENT_PEEK_ADDR": "LEX_IDENT_PEEK",
    "FN_FOLD_ADDR": "FOLD_UPPER",
    "FN_MATCH_ADDR": "TRY_MATCH_KEYWORD_GENERIC",
    "FN_EXPR_ADDR": "LOGIC_OR_EXPR",
    "FN_STRING_ADDR": "STRING_EXPR",
    "FN_INT_ADDR": "CUR_TO_INT16",
    "FN_SET_INT_ADDR": "VAL_SET_INT",
    "FN_PROMOTE_ADDR": "VAL_PROMOTE_CUR_TO_DOUBLE",
    "FN_VAR_FIND_ADDR": "VAR_FIND",
    "FN_VAR_ALLOC_ADDR": "VAR_ALLOC",
    "FN_VAR_GET_ADDR": "VAR_GET_OR_CREATE",
    "FN_VAR_WRITE_ADDR": "VAR_WRITE_NUMERIC",
    "FN_STR_WRITE_ADDR": "VAR_WRITE_STRING",
    "FN_ARRAY_FIND_ADDR": "ARRAY_FIND",
    "FN_ARRAY_GET_ADDR": "ARRAY_GET_OR_CREATE_DEFAULT",
    "FN_ARRAY_ELEM_ADDR": "ARRAY_ELEM_ADDR",
    "FN_HEAP_FIND_ADDR": "HEAP_FIND_MAIN",
    "FN_HEAP_ALLOC_ADDR": "HEAP_ALLOC_MAIN",
    "FN_BANK3_ADDR": "S9_BANK_CALL",
    "FN_TO_INT_ADDR": "VAL_TO_INT16_CUR",
    # 第4.20節 TAB(・SPC(・POS・CSNG・XOR・EQV・IMP
    "TS_VPUSH_ADDR": "VAL_PUSH",
    "TS_VPOP_ADDR": "VAL_POP",
    "TS_VDISCARD_ADDR": "VAL_POP_DISCARD",
    "TS_ORLEVEL_ADDR": "LOGIC_OR_LEVEL",
    "TS_PUTC_ADDR": "PRINT_CHAR",
    "TS_NEWLINE_ADDR": "NEWLINE",
    "TS_LOADOPA_ADDR": "VAL_LOAD_CUR_TO_OPA",
    "TS_LOADOPB_ADDR": "VAL_LOAD_RHS_TO_OPB",
    "TS_MBFCMP_ADDR": "MBF_CMP",
    "TS_LOADOPA_D_ADDR": "VAL_LOAD_CUR_TO_OPA_D",
    "TS_LOADOPB_D_ADDR": "VAL_LOAD_RHS_TO_OPB_D",
    "TS_DCMP_ADDR": "MBF_DCMP",
    "TS_ZONE_ADDR": "ZONE_PAD",
    # 第4.22節 WIDTH（3000バイト全体の消去）
    "WB_CLEAR_ADDR": "CLEAR_N_ROWS",
    "WB_MODE_ADDR": "SCREEN_MODE_APPLY",
    # 第4.21節 型宣言文・プログラム中のRUN
    "DT_LINENUM_ADDR": "PARSE_LINENUM_CUR",
    "DT_FIND_ADDR": "RUN_FIND_LINE",
    "DT_ENTER_ADDR": "RUN_ENTER_RECORD",
    "DT_RESET_ADDR": "RUN_RESET_STATE",
    "DT_TOINT_RHS_ADDR": "VAL_TO_INT16_RHS",
    "DT_SDIV_ADDR": "SDIV16",
    # グラフィック文のバンク0中継部（src/l4_basic/gfxhook.asm）。バンク0からバンク2を呼ぶ
    "GFX_BANKCALL_ADDR": "EXT_BANK_CALL",
}

EXT_BANK0_ATNEXPLOG_ADDR_LABELS = {
    "AEL_ADD_ADDR": "MBF_ADD",
    "AEL_SUB_ADDR": "MBF_SUB",
    "AEL_MUL_ADDR": "MBF_MUL",
    "AEL_DIV_ADDR": "MBF_DIV",
    "AEL_NEG_ADDR": "MBF_NEG",
    "AEL_CMP_ADDR": "MBF_CMP",
    "AEL_TRUNC_ADDR": "TRUNC_TO_SINGLE",
    "AEL_ITOS_ADDR": "MBF_INT_TO_SINGLE",
    "RND_FIN_AWAY_ADDR": "FIN_ACC_TO_SINGLE_AWAY",
}

# 故障注入(自己検査の陰性対照専用、2026-09-20): EXT_BANK_CALLが
# CALL EXT_BANK_JUMP_HLをまたいでC(旧0x32)・E(旧0x71)をスタックへ退避
# する修正(src/ext_bank/relay.asm「2026-09-20の修正」参照、
# docs/notes/l4-c8-transcendental-conformance-scene-results.mdで見つかった
# SQRのハングの原因)を外し、修正前(バンク側ルーチンがBC/DEを自由に
# 使うと窓の復元が壊れる)の状態を再現する。
# tools/l4_sqr_endtoend_selftest.sh 専用。
EXT_BANK_BCDE_SAVE_FAULT_OLD = (
    ";FAULT-INJECT-BCDE-SAVE-BEGIN(故障注入 --inject-ext-bank-bcde-fault が\n"
    "; この2行〈PUSH BC/PUSH DE〉を削る。build_main_rom.pyのテキスト置換用\n"
    "; マーカー、削除しても文法上壊れないようこの節だけで完結させてある)\n"
    "    PUSH BC                       ; C(旧0x32)をスタックへ退避\n"
    "                                   ; ——バンク側ルーチンがBC/DEを自由に\n"
    "                                   ; 使ってよいことにするため(上記\n"
    "                                   ; 「2026-09-20の修正」参照。Bの中身は\n"
    "                                   ; 以後使わないので気にしない)\n"
    "    PUSH DE                       ; E(旧0x71)をスタックへ退避(Dのバンク\n"
    "                                   ; 番号も以後不要)\n"
    ";FAULT-INJECT-BCDE-SAVE-END"
)
EXT_BANK_BCDE_SAVE_FAULT_NEW = (
    "; 故障注入(--inject-ext-bank-bcde-fault): PUSH BC/PUSH DEを削り、\n"
    "; 修正前(バンク側ルーチンがBC/DEを使うと窓復元が壊れる)を再現する。"
)
EXT_BANK_BCDE_RESTORE_FAULT_OLD = (
    ";FAULT-INJECT-BCDE-RESTORE-BEGIN(同上。この2行〈POP DE/POP BC〉を削る)\n"
    "    POP DE                        ; E = 旧0x71を復元(POPはA/Fを変えない)\n"
    "    POP BC                        ; C = 旧0x32を復元(同上)\n"
    ";FAULT-INJECT-BCDE-RESTORE-END"
)
EXT_BANK_BCDE_RESTORE_FAULT_NEW = (
    "; 故障注入(--inject-ext-bank-bcde-fault): POP DE/POP BCを削る(対)。"
)

# main<->sub単一セクタREADの陰性対照。各置換はバイト数を維持し、
# 該当するコード列だけを変える。所定のNOP列は故障箇所通過印の書込みへ置換する。
MAIN_SUB_WAIT_FAULT_OLD = (
    "_ms_send_wait_before_site:\n"
    "    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n"
    "    LD C,002h\n"
    "    CALL MAIN_SUB_WAIT_SET"
)
MAIN_SUB_WAIT_FAULT_NEW = (
    "_ms_send_wait_before_site:\n"
    "    LD A,001h\n"
    "    LD (MAIN_SUB_MARK_FAULT_WAIT),A\n"
    "    LD C,002h\n"
    "    CALL MAIN_SUB_WAIT_CLEAR"
)
MAIN_SUB_CONT_FAULT_OLD = (
    "_ms_cont_call_site:\n"
    "    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n"
    "    CALL MAIN_SUB_SEND_CONT"
)
MAIN_SUB_CONT_FAULT_NEW = (
    "_ms_cont_call_site:\n"
    "    PUSH AF\n"
    "    LD A,001h\n"
    "    LD (MAIN_SUB_MARK_FAULT_CONT),A\n"
    "    POP AF\n"
    "    CALL MAIN_SUB_SEND"
)
MAIN_SUB_PAIR_FAULT_OLD = (
    "_ms_pair_call_site:\n"
    "    NOP\n    NOP\n    NOP\n    NOP\n    NOP\n"
    "    CALL MAIN_SUB_RECV_PAIR"
)
MAIN_SUB_PAIR_FAULT_NEW = (
    "_ms_pair_call_site:\n"
    "    LD A,001h\n"
    "    LD (MAIN_SUB_MARK_FAULT_PAIR),A\n"
    "    CALL MAIN_SUB_RECV_PAIR_BROKEN"
)

# m6i-b（事前登録済みB1〜B5）のmain側介入。既定テキスト全体を
# 腕専用の状態機械へ一度だけ置換する。各腕は、起動前置きの有無だけを
# 変え、通常READ本体 MAIN_SUB_READ_KNOWN には触れない。
M6IB_BOOT_OLD = """MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    RET

MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

M6IB_COMMON_EQU = """M6IB_FRAME_COUNT          EQU MM_M6IB_FRAME_COUNT
M6IB_STAGE                EQU MM_M6IB_STAGE
M6IB_MARK_B               EQU MM_M6IB_MARK_B
M6IB_MARK_C               EQU MM_M6IB_MARK_C
"""

# 予備走（実I/Oログ）で、STEADY_WAIT進入直後を含む呼出し55回が
# B1〜B5の5腕とも通常READ先頭のframe 60に対応した。最初の2回だけ同一
# frame内、以後は1 frameにつき1回。旧値0x21ではB1/B2/B5がframe 38だった。
# 前置きの長さは腕ごとに違うが、この計数器は待機枝でしか増えないため
# 5腕で同じ値になる。B3・B4も流用ではなく実I/Oログで確かめた
# （read_issue_frame=60）。
M6IB_B1_FRAME_CALL_LIMIT = "037h"
M6IB_B2_FRAME_CALL_LIMIT = "037h"
M6IB_B3_FRAME_CALL_LIMIT = "037h"
M6IB_B4_FRAME_CALL_LIMIT = "037h"
M6IB_B5_FRAME_CALL_LIMIT = "037h"

M6IB_INIT = """MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (M6IB_FRAME_COUNT),A
    LD (M6IB_STAGE),A
    LD (M6IB_MARK_B),A
    LD (M6IB_MARK_C),A
    RET
"""

# FRAME_COUNTの閾値は実エミュレータのI/Oログで通常READ先頭がframe 60に
# なる値を腕ごとに固定する。STEADY_WAIT進入直後の呼出しも1回と数える。
M6IB_BOOT_B1 = M6IB_COMMON_EQU + M6IB_INIT + f"""
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,(M6IB_FRAME_COUNT)
    CP {M6IB_B1_FRAME_CALL_LIMIT}
    JR Z,_m6ib_b1_issue
    INC A
    LD (M6IB_FRAME_COUNT),A
    RET
_m6ib_b1_issue:
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

M6IB_BOOT_B2 = M6IB_COMMON_EQU + M6IB_INIT + f"""
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,(M6IB_STAGE)
    OR A
    JR NZ,_m6ib_b2_wait
    XOR A
    CALL MAIN_SUB_SEND
    RET C
    LD A,001h
    LD (M6IB_MARK_B),A
    LD (M6IB_STAGE),A
_m6ib_b2_wait:
    LD A,(M6IB_FRAME_COUNT)
    CP {M6IB_B2_FRAME_CALL_LIMIT}
    JR Z,_m6ib_b2_issue
    INC A
    LD (M6IB_FRAME_COUNT),A
    RET
_m6ib_b2_issue:
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

M6IB_BOOT_B3 = M6IB_COMMON_EQU + M6IB_INIT + f"""
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    ; 状態直交化介入中もsubへ実行権を渡す。データポートには触れない。
    IN A,(0FEh)
    LD A,(M6IB_FRAME_COUNT)
    CP {M6IB_B3_FRAME_CALL_LIMIT}
    JR Z,_m6ib_b3_issue
    INC A
    LD (M6IB_FRAME_COUNT),A
    RET
_m6ib_b3_issue:
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

M6IB_BOOT_B4 = M6IB_COMMON_EQU + M6IB_INIT + f"""
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,(M6IB_STAGE)
    OR A
    JR NZ,_m6ib_b4_wait
    XOR A
    CALL MAIN_SUB_SEND
    RET C
    LD A,001h
    LD (M6IB_MARK_B),A
    LD (M6IB_STAGE),A
_m6ib_b4_wait:
    LD A,(M6IB_FRAME_COUNT)
    CP {M6IB_B4_FRAME_CALL_LIMIT}
    JR Z,_m6ib_b4_issue
    INC A
    LD (M6IB_FRAME_COUNT),A
    RET
_m6ib_b4_issue:
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

M6IB_BOOT_B5 = M6IB_COMMON_EQU + M6IB_INIT + f"""
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,(M6IB_STAGE)
    OR A
    JR NZ,_m6ib_b5_wait
    XOR A
    CALL MAIN_SUB_SEND
    RET C
    LD A,001h
    LD (M6IB_MARK_B),A
    XOR A
    CALL MAIN_SUB_SEND
    RET C
    LD A,007h
    CALL MAIN_SUB_SEND_CONT
    RET C
    CALL MAIN_SUB_RECV
    RET C
    LD A,001h
    LD (M6IB_MARK_C),A
    LD (M6IB_STAGE),A
_m6ib_b5_wait:
    LD A,(M6IB_FRAME_COUNT)
    CP {M6IB_B5_FRAME_CALL_LIMIT}
    JR Z,_m6ib_b5_issue
    INC A
    LD (M6IB_FRAME_COUNT),A
    RET
_m6ib_b5_issue:
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

# m6i-h（固定フレーム待ちを持たない2腕）。0xE00Dはm6i-bの共通領域で
# 未使用の1バイトであり、H-Bが2回目のREADを呼んだ事実だけに割り当てる。
M6IH_COMMON_EQU = M6IB_COMMON_EQU + "M6IH_MARK_RETRY          EQU MM_M6IH_MARK_RETRY\n"

M6IH_BOOT_A = M6IH_COMMON_EQU + """MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (M6IB_MARK_B),A
    RET

MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    XOR A
    CALL MAIN_SUB_SEND
    RET C
    LD A,001h
    LD (M6IB_MARK_B),A
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

M6IH_BOOT_B = M6IH_COMMON_EQU + """MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (M6IH_MARK_RETRY),A
    RET

MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    LD A,(MAIN_SUB_MARK_SUCCESS)
    OR A
    RET NZ
    LD A,001h
    LD (M6IH_MARK_RETRY),A
    XOR A
    CALL MAIN_SUB_READ_KNOWN
    RET
"""

# m6i-i: 任意座標READの11行掃引。各READの直前に行番号を0xE038へ書く。
# 0xE038は既存の測定用RAM（M6IA_REPEAT_LEFT=0xE036、2バイト）の直後で、
# tools/check_m6ii_preregistration.py が全EQUとの非衝突を機械検査する。
M6II_ROW_MARKER_ADDRESS = memmap.addresses()["MM_M6II_ROW_MARKER"]
M6II_BOOT_SWEEP = """M6II_ROW_MARKER          EQU MM_M6II_ROW_MARKER
MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (M6II_ROW_MARKER),A
    RET

MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    LD HL,M6II_SWEEP_TABLE
    LD B,00Bh
_m6ii_sweep_loop:
    LD A,(HL)
    LD (M6II_ROW_MARKER),A
    INC HL
    LD A,(HL)
    INC HL
    LD D,(HL)
    INC HL
    LD E,(HL)
    INC HL
    CALL MAIN_SUB_READ_CHR_RETRY
    DJNZ _m6ii_sweep_loop
    RET

; 行番号, drive, 論理track(C*2+H), R。事前登録の順序を固定する。
M6II_SWEEP_TABLE:
    DB 01h,00h,00h,01h
    DB 02h,00h,01h,01h
    DB 03h,00h,02h,01h
    DB 04h,00h,00h,10h
    DB 05h,00h,4Fh,10h
    DB 06h,00h,28h,08h
    DB 07h,00h,0Bh,0Bh
    DB 08h,01h,00h,01h
    DB 09h,01h,01h,01h
    DB 0Ah,01h,4Fh,10h
    DB 0Bh,00h,00h,01h
"""

# m6i-k: 測定専用。既定ビルドには注入しない。
M6IK_ROWS = ((0, 0, 1), (0, 37, 13), (1, 37, 13),
             (1, 1, 1), (0, 1, 1), (1, 0, 1))
M6IK_ARMS = {
    "K-00": (None, 0), "K-01": (None, 1),
    "K-F0": (15, 0), "K-F1": (15, 1),
    "K-M1": (1, 1), "K-FR": (15, 1),
}
# 第223版: 既定のmainは0x17,0x0Fを1回送り(MAIN_SUB_SEND_LOGICAL_ONCE)P1=0x01で
# 要求するようになった。m6i-kの器具は「0x17の有無×P1」を腕ごとに自分で振る
# 測定装置なので、既定側の送信を器具ビルドでは外し、P1送出点だけを置換する。
M6IK_ONCE_OLD = "    CALL MAIN_SUB_SEND_LOGICAL_ONCE\n    JP C,_ms_read_timeout\n"
M6IK_P1_OLD = ("    LD A,001h                   ; P1=0x01（1.36a節）\n"
               "    CALL MAIN_SUB_SEND_REQUEST_CONT\n    JP C,_ms_read_timeout")
M6IK_R_OLD = "    LD A,(MAIN_SUB_CHR_SECTOR)\n    CALL MAIN_SUB_SEND_REQUEST_CONT"


def m6ik_boot(arm: str) -> str:
    pre, _p1 = M6IK_ARMS[arm]
    presend = ("" if pre is None else f"""    LD A,017h
    CALL MAIN_SUB_SEND
    RET C
    LD A,0{pre:02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    RET C
""")
    table = "\n".join(
        f"    DB 0{i:02X}h,0{drive:02X}h,0{track:02X}h,0{sector:02X}h"
        for i, (drive, track, sector) in enumerate(M6IK_ROWS, 1))
    return f"""M6IK_ROW_MARKER EQU MM_M6IK_ROW_MARKER
M6IK_PRE_MARKER EQU MM_M6IK_PRE_MARKER
M6IK_NEXT_ROW EQU MM_M6IK_NEXT_ROW
MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (M6IK_ROW_MARKER),A
    LD (M6IK_PRE_MARKER),A
    LD (M6IK_NEXT_ROW),A
    RET
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    JR NZ,_m6ik_next
    LD A,001h
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_SEND
    RET C
{presend}    LD A,001h
    LD (M6IK_PRE_MARKER),A
_m6ik_next:
    LD A,(M6IK_NEXT_ROW)
    CP 006h
    RET NC
    LD E,A
    LD D,000h
    LD HL,M6IK_TABLE
    ADD HL,DE
    ADD HL,DE
    ADD HL,DE
    ADD HL,DE
    LD A,(HL)
    LD (M6IK_ROW_MARKER),A
    INC HL
    LD A,(HL)
    INC HL
    LD D,(HL)
    INC HL
    LD E,(HL)
    CALL MAIN_SUB_READ_CHR_RETRY
    LD A,(M6IK_NEXT_ROW)
    INC A
    LD (M6IK_NEXT_ROW),A
    RET
M6IK_TABLE:
{table}
"""

# B10 測定専用。受信待ちの上限は MAIN_SUB_TIMEOUT_LIMIT=65535 回。
B10_ROWS = ((0,1,1),(0,1,0),(0,1,2),(0,1,3),(0,2,15),
            (0,1,16),(0,16,1),(0,16,2),(1,16,2),(0,1,17),(0,2,2))

def b10_boot(row: int) -> str:
    track, sector, p1 = B10_ROWS[row - 1]
    sector += row == 11
    return f"""MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (0DF52h),A
    LD (0DF53h),A
    LD HL,00000h
    LD (0DF50h),HL
    RET
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    INC A
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_SEND
    JP C,_b10_timeout
    LD A,017h
    CALL MAIN_SUB_SEND
    JP C,_b10_timeout
    LD A,00Fh
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b10_timeout
    LD A,002h
    CALL MAIN_SUB_SEND
    JP C,_b10_timeout
    LD A,0{p1:02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b10_timeout
    XOR A
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b10_timeout
    LD A,0{track:02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b10_timeout
    LD A,0{sector:02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b10_timeout
    LD A,006h
    CALL MAIN_SUB_SEND
    JP C,_b10_timeout
    CALL MAIN_SUB_RECV
    JP C,_b10_timeout
    CP 0C0h
    JP NZ,_b10_done
    LD A,012h
    CALL MAIN_SUB_SEND
    JP C,_b10_timeout
    LD HL,00000h
    LD IX,0DF00h
_b10_pair:
    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    JR C,_b10_recv_timeout
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    CALL _b10_save
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    JR C,_b10_recv_timeout
    IN A,(0FCh)
    CALL _b10_save
    LD A,00Ch
    OUT (0FFh),A
    LD A,H
    CP 0{p1 + 1:02X}h
    JR NZ,_b10_pair
    JR _b10_record
_b10_recv_timeout:
    LD A,001h
    LD (0DF52h),A
_b10_record:
    LD (0DF50h),HL
    JR _b10_done
_b10_timeout:
    LD HL,00000h
    LD (0DF50h),HL
    LD A,001h
    LD (0DF52h),A
_b10_done:
    LD A,001h
    LD (0DF53h),A
    RET
_b10_save:
    PUSH AF
    LD A,L
    CP 004h
    JR NC,_b10_no_stamp
    POP AF
    LD (IX+0),A
    INC IX
    INC HL
    RET
_b10_no_stamp:
    POP AF
    INC HL
    RET
"""

# B16 の各行は独立起動。件数は要求先頭以降の送信成功数。
B16_ROWS = ((), (0x0c,0,0,0,0), (0x0c,1,0,0,0),
            (0x0c,0,1,0,0), (0x0c,0,0,1,0), (0x0c,0,0,0,1),
            (0x0c,0x10,0,0,0x78), (0x0c,0,0x78,0x10,0),
            (0x0c,0x78,0,0,0x10), (0x0c,0x10,0,0x78,0),
            (0x0c,0,0x78,0,0x10), (0x0d,0,0,0,0),
            (0x0d,0,0x78,0x10,0), (0x0d,0x10,0,0,0x78),
            (0x0c,0,0x78,0x20,0))

def b16_boot(row: int) -> str:
    data = B16_ROWS[row-1]
    sends = ''
    for i, value in enumerate(data):
        routine = 'MAIN_SUB_SEND' if i == 0 else 'MAIN_SUB_SEND_REQUEST_CONT'
        sends += f"    LD A,0{value:02X}h\n    CALL {routine}\n    JP C,_b16_timeout\n    LD A,(0DF50h)\n    INC A\n    LD (0DF50h),A\n"
    if data:
        sends += """    LD B,040h
_b16_padding:
    LD A,055h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b16_timeout
    LD A,(0DF50h)
    INC A
    LD (0DF50h),A
    DJNZ _b16_padding
"""
    return """MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (0DF50h),A
    LD (0DF52h),A
    LD (0DF53h),A
    RET
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    INC A
    LD (MAIN_SUB_BOOT_DONE),A
    XOR A
    CALL MAIN_SUB_SEND
    JP C,_b16_timeout
    LD A,017h
    CALL MAIN_SUB_SEND
    JP C,_b16_timeout
    LD A,00Fh
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b16_timeout
""" + sends + """    JP _b16_done
_b16_timeout:
    LD A,001h
    LD (0DF52h),A
_b16_done:
    LD A,001h
    LD (0DF53h),A
    RET
"""

# B17: 送信本体は指定番地から組み立てた自作の3命令。
def b17_boot(row: int) -> str:
    address = {4: 0x6000, 5: 0x7900}.get(row, 0x7800)
    size = 256 if row == 5 else 16
    tables = []
    def send(values):
        name = f'_b17_data{len(tables)}'
        tables.append(name + ':\n    DB ' + ','.join(f'0{x:02X}h' for x in values) + '\n')
        return f"    LD HL,{name}\n    LD B,0{len(values):02X}h\n    CALL _b17_send\n    JP C,_b17_timeout\n"
    def load_and_run(addr, marker, length, run=True, offset=0):
        code = [0x3e, 0x5a, 0x32, marker & 255, marker >> 8, 0xc3, 0xc1, 0]
        if row == 6:
            # 第229版のA=0・BC=000D・SP=8000でも確実な陰性対照にする。
            # 旧+3入口はDJNZで未初期化RAMへ出て、一周後に正しい入口を
            # 実行し得た。+0は印を書き、+3はIN $FEのループに留まる。
            # I/Oのないループでは古いコアがmainへ切り替わらないので、
            # 読み捨てだけ行う。要求の長さは他の対照と同じ16バイト。
            code = [0x18, 0x05, 0x00, 0xdb, 0xfe, 0x18, 0xfc] + code
        text = send([0x0c,addr >> 8,addr & 255,length >> 8,length & 255] + code)
        text += f"    LD B,0{length-len(code):02X}h\n_b17_pad_{marker:04x}:\n    XOR A\n    CALL MAIN_SUB_SEND_REQUEST_CONT\n    JP C,_b17_timeout\n    CALL _b17_count\n    DJNZ _b17_pad_{marker:04x}\n"
        if run: text += send([0x0d,addr >> 8,(addr+offset) & 255])
        return text
    text = load_and_run(address, {4:0x6010,5:0x7a10}.get(row,0x7810), size, row != 1, 3 if row == 6 else 0)
    if row in (3, 7):
        read = b10_boot(1)
        read = read[read.index('    LD A,002h'):read.index('_b10_timeout:')]
        read = read.replace('_b10_', '_b17_read_').replace('    LD IX,0DF00h\n', '').replace('    CP 0C0h', '    LD HL,00000h\n    CP 0C0h')
        read = read.replace('    LD (0DF50h),HL\n', '')
        read += """_b17_read_timeout:
    LD A,001h
    LD (0DF52h),A
    LD HL,00000h
_b17_read_done:
    RET
"""
        helper = '_b17_read:\n' + read
        source = b10_boot(1)
        helper += source[source.index('_b10_save:'):].replace('_b10_', '_b17_read_')
        text += '    LD IX,0DF00h\n    CALL _b17_read\n    LD (0DF50h),HL\n'
        if row == 7:
            text += load_and_run(0x7800,0x7820,16)
            text += '    LD IX,0DF08h\n    CALL _b17_read\n    LD (0DF56h),HL\n'
    else: helper = ''
    prefix = b16_boot(1); prefix = prefix[:prefix.index('    JP _b16_done')].replace('_b16_', '_b17_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD HL,00000h\n    LD (0DF50h),HL\n    LD (0DF52h),HL\n    LD (0DF54h),HL\n    LD (0DF56h),HL')
    return prefix + text + """    JR _b17_done
_b17_send:
    LD A,(HL)
    PUSH HL
    CALL MAIN_SUB_SEND
    POP HL
    RET C
    PUSH HL
    CALL _b17_count
    POP HL
    INC HL
    DEC B
_b17_send_loop:
    LD A,(HL)
    PUSH HL
    CALL MAIN_SUB_SEND_REQUEST_CONT
    POP HL
    RET C
    PUSH HL
    CALL _b17_count
    POP HL
    INC HL
    DJNZ _b17_send_loop
    RET
_b17_count:
    LD HL,(0DF54h)
    INC HL
    LD (0DF54h),HL
    RET
_b17_timeout:
    LD A,001h
    LD (0DF52h),A
_b17_done:
    LD A,001h
    LD (0DF53h),A
    RET
""" + helper + "".join(tables)

# B35: 保存コードはスタックに触れず、F は測らない。
def b35_payload(change=False, address=0x7800):
    if change:
        return bytes([0x01,0x11,0x22,0x11,0x33,0x44,0x21,0x55,0x66,
                      0xdd,0x21,0x77,0x88,0xfd,0x21,0x99,0xaa,
                      0x31,0x00,0x7e,0x3e,0x55,0xed,0x47,0x3e,0x66,0xb7,0xc3,0xc1,0])
    dest = address + 0x30
    def word(offset):
        return [(dest + offset) & 255, (dest + offset) >> 8]
    code = bytes([0x32,*word(0),0xed,0x43,*word(1),0xed,0x53,*word(3),
                  0x22,*word(5),0xdd,0x22,*word(7),0xfd,0x22,*word(9),
                  0xed,0x73,*word(11),0xed,0x57,0x32,*word(13),
                  0x3e,0x5a,0x32,*word(14),0x3e,0xa5,0x32,*word(15),0xc3,0xc1,0])
    return code + bytes(0x40 - len(code))

def b35_boot(row: int) -> str:
    address = 0x6000 if row == 5 else 0x7800
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b35_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A')
    tables = []
    def send(values):
        name = f'_b35_data{len(tables)}'
        tables.append(name + ':\n    DB ' + ','.join(f'0{x:02X}h' for x in values) + '\n')
        return f'    LD HL,{name}\n    LD B,0{len(values):02X}h\n    CALL _b35_send\n    JP C,_b35_timeout\n'
    def execute(payload):
        if len(payload) == 0x40:
            label = f'_b35_pad{len(tables)}'
            return (send([12,address>>8,address&255,0,len(payload),*payload[:0x30]])
                    + f'    LD B,010h\n{label}:\n    XOR A\n    CALL MAIN_SUB_SEND_REQUEST_CONT\n    JP C,_b35_timeout\n    DJNZ {label}\n'
                    + send([13,address>>8,address&255]))
        return send([12,address>>8,address&255,0,len(payload),*payload]) + send([13,address>>8,address&255])
    def receive(addr, dest, length):
        t=send([0x15,addr>>8,addr&255,0,length])
        t+=f'    LD HL,0{dest:04X}h\n    LD B,0{length//2:02X}h\n    CALL _b35_receive\n    JP C,_b35_timeout\n'
        return t
    text='_b35_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n'
    helper=''
    if row in (3,4):
        text += send([2, 1 if row == 3 else 15, 0, 0, 1 if row == 3 else 2])
        text += '    LD A,006h\n    CALL MAIN_SUB_SEND\n    JP C,_b35_timeout\n    CALL MAIN_SUB_RECV\n    JP C,_b35_timeout\n'
        text += receive(0x5000,0xe100,16)
    if row==2: text+=execute(b35_payload(address=address))
    if row==6: text+=execute(b35_payload(True))
    text+=execute(b35_payload(address=address))+receive(address+0x30,0xe000,16)
    return prefix+text+'''    JP _b35_done
_b35_send:
    LD A,(HL)
    PUSH HL
    CALL MAIN_SUB_SEND
    POP HL
    RET C
    INC HL
    DEC B
_b35_send_loop:
    LD A,(HL)
    PUSH HL
    CALL MAIN_SUB_SEND_REQUEST_CONT
    POP HL
    RET C
    INC HL
    DJNZ _b35_send_loop
    RET
_b35_receive:
    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    RET C
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    LD (HL),A
    INC HL
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    RET C
    IN A,(0FCh)
    LD (HL),A
    INC HL
    LD A,00Ch
    OUT (0FFh),A
    DJNZ _b35_receive
    OR A
    RET
_b35_timeout:
    LD A,001h
    LD (0DE00h),A
_b35_done:
    LD A,001h
    LD (0DE01h),A
    RET
_b35_end:
'''+helper+''.join(tables)

# B43: HL を保存後、フラグを変えずに AF を取得する。
def b43_payload(change=False, address=0x7800):
    if change:
        return b35_payload(True, address)
    dest = address + 0x40
    def word(offset):
        return [(dest + offset) & 255, (dest + offset) >> 8]
    code = bytes([0x22,*word(5), 0xf5, 0xe1, 0x32,*word(0),
                  0x7d,0x32,*word(14), 0xed,0x43,*word(1),
                  0xed,0x53,*word(3), 0xdd,0x22,*word(7),
                  0xfd,0x22,*word(9), 0xed,0x73,*word(11),
                  0xed,0x57,0x32,*word(13), 0x3e,0x5a,0x32,*word(15),
                  0x3e,0xa5,0x32,*word(16), 0xc3,0xc1,0])
    assert len(code) <= 0x40
    return code + bytes(0x52 - len(code))

def b43_boot(row: int) -> str:
    address = 0x6000 if row == 5 else 0x7800
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b43_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A')
    tables = []
    def send(values):
        name = f'_b43_data{len(tables)}'
        tables.append(name + ':\n    DB ' + ','.join(f'0{x:02X}h' for x in values) + '\n')
        return f'    LD HL,{name}\n    LD B,0{len(values):02X}h\n    CALL _b43_send\n    JP C,_b43_timeout\n'
    def execute(payload):
        if len(payload) == 0x52:
            label = f'_b43_pad{len(tables)}'
            return (send([12,address>>8,address&255,0,len(payload),*payload[:0x40]])
                    + f'    LD B,012h\n{label}:\n    XOR A\n    CALL MAIN_SUB_SEND_REQUEST_CONT\n    JP C,_b43_timeout\n    DJNZ {label}\n'
                    + send([13,address>>8,address&255]))
        return send([12,address>>8,address&255,0,len(payload),*payload]) + send([13,address>>8,address&255])
    def receive(addr, dest, length):
        t=send([0x15,addr>>8,addr&255,0,length])
        t+=f'    LD HL,0{dest:04X}h\n    LD B,0{length//2:02X}h\n    CALL _b43_receive\n    JP C,_b43_timeout\n'
        return t
    text='_b43_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n'
    helper=''
    if row in (3,4):
        text += send([2, 1 if row == 3 else 15, 0, 0, 1 if row == 3 else 2])
        text += '    LD A,006h\n    CALL MAIN_SUB_SEND\n    JP C,_b43_timeout\n    CALL MAIN_SUB_RECV\n    JP C,_b43_timeout\n'
        text += receive(0x5000,0xe100,16)
    if row==2: text+=execute(b43_payload(address=address))
    if row==6: text+=execute(b43_payload(True))
    text+=execute(b43_payload(address=address))+receive(address+0x40,0xe000,18)
    return prefix+text+'''    JP _b43_done
_b43_send:
    LD A,(HL)
    PUSH HL
    CALL MAIN_SUB_SEND
    POP HL
    RET C
    INC HL
    DEC B
_b43_send_loop:
    LD A,(HL)
    PUSH HL
    CALL MAIN_SUB_SEND_REQUEST_CONT
    POP HL
    RET C
    INC HL
    DJNZ _b43_send_loop
    RET
_b43_receive:
    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    RET C
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    LD (HL),A
    INC HL
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    RET C
    IN A,(0FCh)
    LD (HL),A
    INC HL
    LD A,00Ch
    OUT (0FFh),A
    DJNZ _b43_receive
    OR A
    RET
_b43_timeout:
    LD A,001h
    LD (0DE00h),A
_b43_done:
    LD A,001h
    LD (0DE01h),A
    RET
_b43_end:
'''+helper+''.join(tables)

# B24: 受信値は main RAM に置き、測定時に比較する。
def b24_boot(row: int) -> str:
    length = {1:16, 2:1, 3:16, 4:256, 5:256, 6:512, 7:0, 8:16}[row]
    addr = {3:0x7808, 5:0x5000, 6:0x5000, 8:0x7801}.get(row, 0x7800)
    setup = [2, 2 if row == 6 else 1, 0, 0, 1] if row in (5, 6) else [12, 0x78, 0, 1 if row == 4 else 0, 0 if row == 4 else 64]
    def sends(values):
        return ''.join(f'    LD A,0{v:02X}h\n    CALL {"MAIN_SUB_SEND" if i == 0 else "MAIN_SUB_SEND_REQUEST_CONT"}\n    JP C,_b24_timeout\n' for i,v in enumerate(values))
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b24_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A')
    text = "_b24_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n    LD (0DE01h),A\n" + sends(setup)
    if row not in (5,6):
        size = 256 if row == 4 else 64
        text += f"    LD A,00Dh\n    LD (0DE02h),A\n    LD DE,0{size:04X}h\n_b24_write:\n    LD A,(0DE02h)\n    PUSH DE\n    CALL MAIN_SUB_SEND_REQUEST_CONT\n    POP DE\n    JP C,_b24_timeout\n    LD A,(0DE02h)\n    ADD A,007h\n    LD (0DE02h),A\n    DEC DE\n    LD A,D\n    OR E\n    JR NZ,_b24_write\n"
    else:
        text += '    LD A,006h\n    CALL MAIN_SUB_SEND\n    JP C,_b24_timeout\n    CALL MAIN_SUB_RECV\n    JP C,_b24_timeout\n'
    text += sends([0x15,addr>>8,addr&255,length>>8,length&255])
    text += f'''    LD A,0A5h
    LD (0DE03h),A
    LD HL,0E000h
    LD DE,0{length+8:04X}h
_b24_pair:
    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    PUSH DE
    CALL MAIN_SUB_WAIT_SET
    POP DE
    JR C,_b24_timeout
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    LD (HL),A
    INC HL
    DEC DE
    LD A,D
    OR E
    JR Z,_b24_done
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    PUSH DE
    CALL MAIN_SUB_WAIT_CLEAR
    POP DE
    JR C,_b24_timeout
    IN A,(0FCh)
    LD (HL),A
    INC HL
    DEC DE
    LD A,00Ch
    OUT (0FFh),A
    LD A,D
    OR E
    JR NZ,_b24_pair
    JR _b24_done
_b24_timeout:
    LD A,001h
    LD (0DE00h),A
_b24_done:
    LD A,001h
    LD (0DE01h),A
    RET
_b24_end:
'''
    return prefix + text

def b52_boot(row: int, b52c: bool = False) -> str:
    # B52 の書き込みと読み返し
    length = (8, 2, 16, 8, 9, 0, 8, 8)[row-1]
    address = 0x7820 if row == 4 else 0x7811 if row == 8 else 0x7810
    payload = bytes([0x3e,0x5a,0x32,0x3f,0x78,0xc3,0xc1,0]) if row == 7 else bytes((0xa0+i for i in range(length)))
    if b52c:
        length = (8, 16, 8, 256, 0)[row-1]
        address = 0x6000 if row == 3 else 0x7810
        payload = bytes((i * 3 + 0x41) & 255 for i in range(length))
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b52_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A')
    def send(values):
        return ''.join(f'    LD A,0{v:02X}h\n    CALL {"MAIN_SUB_SEND" if i == 0 else "MAIN_SUB_SEND_REQUEST_CONT"}\n    JP C,_b52_timeout\n' for i,v in enumerate(values))
    t = '_b52_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n    LD (0DE01h),A\n'
    if not b52c:
        t += send([12,0x78,0,0,0x40])
        t += '''    LD A,00Dh
    LD (0DE02h),A
    LD B,040h
_b52_prepare:
    LD A,(0DE02h)
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b52_timeout
    LD A,(0DE02h)
    ADD A,007h
    LD (0DE02h),A
    DJNZ _b52_prepare
'''
    if not b52c or row != 5:
        t += send([0x16,address>>8,address&255,length >> 8,length & 255])
    if length:
        padded = payload + (b'\0' if length % 2 else b'')
        t += f"    LD HL,_b52_payload\n    LD B,0{len(padded)//2:02X}h\n_b52_send_pair:\n"
        t += '''    LD A,00Fh
    OUT (0FFh),A
    LD C,002h
    CALL MAIN_SUB_WAIT_SET
    JP C,_b52_timeout
    LD A,00Eh
    OUT (0FFh),A
    LD A,(HL)
    INC HL
    OUT (0FDh),A
    LD A,009h
    OUT (0FFh),A
    LD C,004h
    CALL MAIN_SUB_WAIT_SET
    JP C,_b52_timeout
    LD A,(HL)
    INC HL
    OUT (0FDh),A
    LD A,008h
    OUT (0FFh),A
    LD C,004h
    CALL MAIN_SUB_WAIT_CLEAR
    JP C,_b52_timeout
    DJNZ _b52_send_pair
'''
    if row == 7:
        t += send([13,0x78,0x10])
    t += send([0x15,0x78,0,0,2] if b52c else [0x15,0x78,0,0,0x40])
    t += '''    LD A,0A5h
    LD (0DE03h),A
    LD HL,0E000h
    LD B,020h
_b52_receive:
    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    JP C,_b52_timeout
    LD A,00Ah
    OUT (0FFh),A
_b52_first_fc:
    IN A,(0FCh)
    LD (HL),A
    INC HL
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    JP C,_b52_timeout
    IN A,(0FCh)
    LD (HL),A
    INC HL
    LD A,00Ch
    OUT (0FFh),A
    DJNZ _b52_receive
    JP _b52_done
_b52_timeout:
    LD A,001h
    LD (0DE00h),A
_b52_done:
    LD A,001h
    LD (0DE01h),A
    RET
_b52_end:
'''
    if b52c and length:
        t = t.replace("    LD HL,_b52_payload\n", "    LD A,041h\n    LD (0DE02h),A\n")
        t = t.replace("    LD A,(HL)\n    INC HL\n    OUT (0FDh),A",
                      "    LD A,(0DE02h)\n    OUT (0FDh),A\n    ADD A,003h\n    LD (0DE02h),A")
    if b52c:
        t = t.replace("    LD B,020h\n_b52_receive:", "    LD B,001h\n_b52_receive:")
    if length and not b52c:
        t += "_b52_payload:\n    DB " + ",".join(f"0{x:02X}h" for x in padded) + "\n"
    return prefix+t

def b52d_boot(row: int) -> str:
    """B52 を履歴として保ち、送信手順と模様を差し替える。"""
    source_row = 1 if row == 8 else row
    text = b52_boot(source_row)
    text = text.replace("_b52_send_pair:\n    LD A,00Fh\n    OUT (0FFh),A\n", "_b52_send_pair:\n")
    if row != 7 and row != 6:
        length = (8, 2, 16, 8, 9, 0, 8, 8)[row - 1]
        pattern = [v for v in range(256) if v not in {(i * 7 + 13) & 255 for i in range(64)}][:length]
        old = bytes(range(0xa0, 0xa0 + length)) + (b'\0' if length % 2 else b'')
        new = bytes(pattern) + (b'\0' if length % 2 else b'')
        text = text.replace('DB ' + ','.join(f'0{x:02X}h' for x in old),
                            'DB ' + ','.join(f'0{x:02X}h' for x in new))
    return text

def b68_boot(row: int, request=None, mask=0x0f) -> str:
    """B68 の要求、任意の応答、時刻合わせの読み出し。"""
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b68_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A').replace('_b68_timeout', '_b68_fatal')
    if mask != 0x0f:
        prefix = prefix.replace('    LD A,00Fh\n    CALL MAIN_SUB_SEND_REQUEST_CONT', f'    LD A,0{mask:02X}h\n    CALL MAIN_SUB_SEND_REQUEST_CONT')
    rows = ([14,1,0,2,3,0x60,0], [14,2,0,2,3,0x60,0],
            [14,1,1,2,3,0x60,0], [14,1,0,5,3,0x60,0],
            [14,1,0,2,7,0x60,0], [14,1,0,2,3,0x70,0],
            [14,1,0,2,3,0x60,0x80], [])
    def send(values):
        return ''.join(f'    LD A,0{v:02X}h\n    CALL {"MAIN_SUB_SEND" if i == 0 else "MAIN_SUB_SEND_REQUEST_CONT"}\n    JP C,_b68_fatal\n' for i, v in enumerate(values))
    text = '_b68_begin:\n    XOR A\n    LD (0DE00h),A\n    LD (0DE01h),A\n'
    if row != 8:
        text += send(rows[row-1] if request is None else request)
        text += """    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    JR C,_b68_no_reply
    LD A,00Ah
    OUT (0FFh),A
_b68_reply_first:
    IN A,(0FCh)
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    JR C,_b68_no_reply
_b68_reply_second:
    IN A,(0FCh)
    LD A,00Ch
    OUT (0FFh),A
    JR _b68_after_reply
_b68_no_reply:
    LD A,001h
    LD (0DE00h),A
    LD A,00Ch
    OUT (0FFh),A
_b68_after_reply:
"""
    text += send([0x15,0x78,0,0,2])
    text += """    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    JP C,_b68_fatal
    LD A,00Ah
    OUT (0FFh),A
_b68_first_fc:
    IN A,(0FCh)
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    JP C,_b68_fatal
    IN A,(0FCh)
    LD A,00Ch
    OUT (0FFh),A
    JR _b68_done
_b68_fatal:
    LD A,001h
    LD (0DE01h),A
_b68_done:
    RET
"""
    return prefix + text

def b72_boot(row: int) -> str:
    """B68 の 0E と B24 の時間切れ付き受信を組み合わせる。"""
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b72_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A').replace('_b72_timeout', '_b72_fatal')
    def send(values):
        return ''.join(f'    LD A,0{v:02X}h\n    CALL {"MAIN_SUB_SEND" if i == 0 else "MAIN_SUB_SEND_REQUEST_CONT"}\n    JP C,_b72_fatal\n' for i, v in enumerate(values))
    t = '_b72_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n    LD (0DE01h),A\n'
    if row == 3:
        payload = [0x3e,0x5a,0x32,0x3f,0x78,0xc3,0xc1,0]
        t += send([12,0x78,0x10,0,len(payload)])
        t += '''    LD HL,_b72_payload
    LD B,008h
_b72_write:
    LD A,(HL)
    PUSH HL
    PUSH BC
    CALL MAIN_SUB_SEND_REQUEST_CONT
    POP BC
    POP HL
    JP C,_b72_fatal
    INC HL
    DJNZ _b72_write
'''
    if row != 4:
        t += send(([14,16,0,2,1,0x40,0] if row == 2 else [14,1,0,2,3,0x60,0]) if row <= 4 else
                  ([14,16,1,2,1,0x40,0] if row == 5 else [14,1,1,2,3,0x60,0]))
        t += """    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    JR C,_b72_no_reply
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    JR C,_b72_no_reply
    IN A,(0FCh)
_b72_no_reply:
    LD A,00Ch
    OUT (0FFh),A
"""
    if row == 3:
        t += send([13,0x78,0x10])
    addr, length = ((0x6000,2),(0x4000,128),(0x783e,2),(0x6000,2),(0x4000,128),(0x6000,2))[row-1]
    t += send([0x15,addr>>8,addr&255,length>>8,length&255])
    receive = b24_boot(1).split('    LD A,0A5h\n    LD (0DE03h),A',1)[1]
    receive = '    LD A,0A5h\n    LD (0DE03h),A' + receive
    receive = receive.replace('00018h','0%04Xh' % length).replace('_b24_', '_b72_')
    t += receive.replace('_b72_timeout', '_b72_fatal')
    if row == 3:
        t += "_b72_payload:\n    DB " + ",".join(f"0{v:02X}h" for v in payload) + "\n"
    return prefix + t

def b74_boot(row: int) -> str:
    """0x00C1 に戻った後の要求を測る。"""
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b74_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A').replace('_b74_timeout', '_b74_fatal')

    def send(values):
        return ''.join(f'    LD A,0{v:02X}h\n    CALL {"MAIN_SUB_SEND" if i == 0 else "MAIN_SUB_SEND_REQUEST_CONT"}\n    JP C,_b74_fatal\n' for i, v in enumerate(values))

    payload = [0xc3, 0xc1, 0x00]
    t = '_b74_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n    LD (0DE01h),A\n'
    t += send([0x0c, 0x78, 0x10, 0, len(payload)])
    t += """    LD HL,_b74_payload
    LD B,003h
_b74_write:
    LD A,(HL)
    PUSH HL
    PUSH BC
    CALL MAIN_SUB_SEND_REQUEST_CONT
    POP BC
    POP HL
    JP C,_b74_fatal
    INC HL
    DJNZ _b74_write
"""
    t += send([0x0d, 0x78, 0x10])
    requests = ([0x0e,1,0,2,3,0x60,0], [0x0e,0x10,0,2,1,0x40,0],
                [0x02,1,0,2,3], [])
    if row != 4:
        t += send(requests[row - 1])
        t += """    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_SET
    JR C,_b74_no_reply
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    CALL MAIN_SUB_WAIT_CLEAR
    JR C,_b74_no_reply
    IN A,(0FCh)
_b74_no_reply:
    LD A,00Ch
    OUT (0FFh),A
"""
    addr, length = ((0x6000,2), (0x4000,128), (0x5000,2), (0x7810,2))[row - 1]
    t += send([0x15, addr >> 8, addr & 255, length >> 8, length & 255])
    receive = b24_boot(1).split('    LD A,0A5h\n    LD (0DE03h),A', 1)[1]
    receive = '    LD A,0A5h\n    LD (0DE03h),A' + receive
    t += receive.replace('00018h', '0%04Xh' % length).replace('_b24_', '_b74_').replace('_b74_timeout', '_b74_fatal')
    t += '_b74_payload:\n    DB 0C3h,0C1h,000h\n'
    return prefix + t

def b70_boot(row: int, control: bool = False) -> str:
    requests = ([14,1,1,2,3,0x60,0], [14,2,1,5,3,0x60,0],
                [14,1,1,2,3,0x60,0], [14,1,1,2,3,0x60,0],
                [14,1,0,2,3,0x60,0])
    return b68_boot(8 if control else 1, requests[row-1], 1 if row == 3 else 15)


def b26_boot(row: int) -> str:
    """事前登録の各操作と段階別の受信を実行する。"""
    prefix = b16_boot(1).split('    JP _b16_done')[0].replace('_b16_', '_b26_')
    prefix = prefix.replace('    LD (0DF50h),A\n    LD (0DF52h),A\n    LD (0DF53h),A', '    LD (0DE00h),A\n    LD (0DE01h),A')
    text = "_b26_begin:\n    LD A,05Ah\n    LD (0DE04h),A\n    XOR A\n    LD (0DE00h),A\n    LD (0DE01h),A\n"
    def sends(values):
        return ''.join(f'    LD A,0{v:02X}h\n    CALL {"MAIN_SUB_SEND" if i == 0 else "MAIN_SUB_SEND_REQUEST_CONT"}\n    JP C,_b26_fatal\n' for i,v in enumerate(values))
    def receive(phase, address, length):
        return f"""    LD A,00{phase}h
    LD (0DE03h),A
    LD HL,0{address:04X}h
    LD DE,0{length+4:04X}h
    CALL _b26_receive
"""
    if row != 7:
        short = row == 4
        length = 256 if short else 3584 if row == 6 else 3840
        text += sends([2, 1 if short else 15, 0, 1 if row == 5 else 0, 1 if short else 2])
        text += sends([0x15, 0x50, 0, length >> 8, length & 255])
        text += receive(1, 0xe000, length)
    if row in (2, 3, 7):
        text += sends([0x0c, 0x78, 0, 0 if row == 7 else 2, 0x10 if row == 7 else 0xa8])
        if row != 7:
            text += """    LD A,0C3h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b26_fatal
    LD A,0C1h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b26_fatal
    XOR A
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b26_fatal
    LD DE,002A5h
_b26_write:
    XOR A
    PUSH DE
    CALL MAIN_SUB_SEND_REQUEST_CONT
    POP DE
    JP C,_b26_fatal
    DEC DE
    LD A,D
    OR E
    JR NZ,_b26_write
"""
        text += receive(2, 0xef10, 0)
    if row == 3:
        text += sends([0x0d, 0x78, 0])
        text += receive(3, 0xef20, 0)
    return prefix + text + """    JR _b26_done
_b26_receive:
_b26_pair:
    LD A,00Bh
    OUT (0FFh),A
    LD C,001h
    PUSH DE
    CALL MAIN_SUB_WAIT_SET
    POP DE
    JR C,_b26_recv_timeout
    LD A,00Ah
    OUT (0FFh),A
    IN A,(0FCh)
    LD (HL),A
    INC HL
    DEC DE
    LD A,D
    OR E
    RET Z
    LD A,00Dh
    OUT (0FFh),A
    LD C,001h
    PUSH DE
    CALL MAIN_SUB_WAIT_CLEAR
    POP DE
    JR C,_b26_recv_timeout
    IN A,(0FCh)
    LD (HL),A
    INC HL
    DEC DE
    LD A,00Ch
    OUT (0FFh),A
    LD A,D
    OR E
    JR NZ,_b26_pair
    RET
_b26_recv_timeout:
    LD A,(0DE03h)
    LD (0DE05h),A
    RET
_b26_timeout:
_b26_fatal:
    LD A,001h
    LD (0DE00h),A
_b26_done:
    LD A,001h
    LD (0DE01h),A
    RET
_b26_end:
"""

# B21: 自作コードをサブへ送り、応答を main 側の領域に記録する。
def b21_payload(row: int) -> list[int]:
    if row not in (6, 7):
        return [0xc3, 0xc1, 0x00]
    # READ DATA の9バイトを送り、実行・結果フェーズを読み捨てる。
    # 各待機は有限回とし、結果フェーズの7バイトで終了する。
    data = []
    labels = {}
    fix = []
    def emit(*v): data.extend(v)
    def label(n): labels[n] = len(data)
    def jr(op, n): emit(op, 0); fix.append((len(data)-1, n))
    emit(0x21, 0, 0, 0x06, 9)  # HL=command, B=9
    fix.append((1, 'cmd_abs'))
    label('send'); emit(0x11, 0xff, 0xff)
    label('swait'); emit(0xdb, 0xfa, 0xe6, 0xc0, 0xfe, 0x80); jr(0x28, 'sendbyte')
    emit(0x1b, 0x7a, 0xb3); jr(0x20, 'swait'); jr(0x18, 'done')
    label('sendbyte'); emit(0x7e, 0xd3, 0xfb, 0x23); jr(0x10, 'send')
    emit(0x06, 7, 0x21, 0, 0)
    label('next'); emit(0x11, 0xff, 0xff)
    label('rwait'); emit(0xdb, 0xfa, 0xcb, 0x7f); jr(0x28, 'retry')
    emit(0xcb, 0x77); jr(0x20, 'read')
    label('retry'); emit(0x1b, 0x7a, 0xb3); jr(0x20, 'rwait'); jr(0x18, 'done')
    label('read'); emit(0xcb, 0x6f, 0xdb, 0xfb); jr(0x20, 'data')
    jr(0x10, 'next'); jr(0x18, 'done')
    label('data'); emit(0x2c); jr(0x20, 'next'); emit(0xdb, 0xf8); jr(0x18, 'next')
    label('done'); emit(0xc3, 0xc1, 0)
    label('cmd'); emit(0x46, 0, 0, 0, 1 if row == 6 else 0x20, 1, 1 if row == 6 else 0x20, 0x1b, 0xff)
    for at, target in fix:
        if target == 'cmd_abs':
            addr = 0x7800 + labels['cmd']; data[at:at+2] = [addr & 255, addr >> 8]
        else:
            delta = labels[target] - (at + 1)
            if not -128 <= delta <= 127: raise ValueError('relative jump')
            data[at] = delta & 255
    return data

def b21_boot(row: int) -> str:
    base = b17_boot(3)
    start = base.index('    LD HL,_b17_data0\n')
    end = base.index('    JR _b17_done', start)
    read = '    LD IX,0DF00h\n    CALL _b17_read\n    LD (0DF50h),HL\n'
    request = '    LD A,006h\n    CALL MAIN_SUB_SEND\n    JP C,_b17_timeout\n    CALL MAIN_SUB_RECV\n    JP C,_b17_timeout\n'
    text = ''
    if row in (1, 2):
        p1 = 1 if row == 1 else 0
        for i, value in enumerate((2, p1, 0, 0, 1)):
            routine = 'MAIN_SUB_SEND' if i == 0 else 'MAIN_SUB_SEND_REQUEST_CONT'
            text += f'    LD A,0{value:02X}h\n    CALL {routine}\n    JP C,_b17_timeout\n'
    if row == 4: text += read + '    LD A,(0DF52h)\n    OR A\n    JP NZ,_b17_done\n'
    payload = b21_payload(row)
    if row >= 3:
        values = [12, 0x78, 0, 0, len(payload)] + payload
        table = ','.join(f'0{x:02X}h' for x in values)
        text += f'    LD HL,_b21_payload\n    LD B,0{len(values):02X}h\n    CALL _b17_send\n    JP C,_b17_timeout\n    LD HL,_b21_run\n    LD B,003h\n    CALL _b17_send\n    JP C,_b17_timeout\n'
    if row == 5: text += request
    text += request + '    LD (0DF58h),A\n    LD A,001h\n    LD (0DF59h),A\n'
    base = base[:start] + text + base[end:]
    base = base.replace('    LD (0DF56h),HL', '    LD (0DF56h),HL\n    LD (0DF58h),HL', 1)
    base = base[:base.index('_b17_data0:')]
    base = base.replace('    CALL _b17_count\n', '')
    a = base.index('_b17_count:')
    b = base.index('_b17_timeout:', a)
    base = base[:a] + base[b:]
    if row != 4: base = base[:base.index('_b17_read:')]
    else: base = base.replace('    CP 002h\n    JR NZ,_b17_read_pair', '    CP 001h\n    JR NZ,_b17_read_pair')
    if row >= 3: base += f'\n_b21_payload:\n    DB {table}\n_b21_run:\n    DB 00Dh,078h,000h\n'
    return base

# B19: LD A,I の P/V を、二つの書き込み番地で区別する。
def b19_payload(marker: int, enable: bool) -> list[int]:
    prefix = [0xfb, 0x00, 0x00] if enable else []
    disabled = 0x7800 + len(prefix) + 11
    code = prefix + [0xed, 0x57, 0xe2, disabled & 255, disabled >> 8,
                     0x32, marker & 255, marker >> 8, 0xc3, 0xc1, 0x00,
                     0x32, (marker + 1) & 255, marker >> 8, 0xc3, 0xc1, 0x00]
    return code + [0] * (20 - len(code))

def b19_boot(row: int) -> str:
    text = b17_boot(7)
    first_read = '    LD IX,0DF00h\n    CALL _b17_read\n    LD (0DF50h),HL\n'
    second_read = '    LD IX,0DF08h\n    CALL _b17_read\n    LD (0DF56h),HL\n'
    text = text.replace(second_read, '')
    if row != 3: text = text.replace(first_read, '')
    if row in (1, 4):
        start = text.index('    LD HL,_b17_data2\n')
        end = text.index('    JR _b17_done', start)
        text = text[:start] + text[end:]
    for i, marker in ((0, 0x7810), (2, 0x7820)):
        old = [12, 0x78, 0, 0, 16, 0x3e, 0x5a, 0x32, marker & 255, marker >> 8, 0xc3, 0xc1, 0]
        new = [12, 0x78, 0, 0, 20] + b19_payload(marker, i == 0 and row in (4, 5))
        db = lambda values: ','.join(f'0{x:02X}h' for x in values)
        text = text.replace(db(old), db(new))
        text = text.replace(f'    LD HL,_b17_data{i}\n    LD B,00Dh', f'    LD HL,_b17_data{i}\n    LD B,019h')
        start_label = f'    LD B,008h\n_b17_pad_{marker:04x}:\n'
        if start_label in text:
            start = text.index(start_label)
            end = text.index(f'    DJNZ _b17_pad_{marker:04x}\n', start) + len(f'    DJNZ _b17_pad_{marker:04x}\n')
            text = text[:start] + text[end:]
    return text

# B12 は B10 と同じ送受信手順を使い、各要求の記録領域を分ける。
B12_ROWS = ((0,1,1),(2,1,1),(2,1,2),(2,1,5),(2,2,4),
            (2,5,1),(2,5,2),(2,1,6),(2,1,0),(3,1,4),(2,2,1))

def b12_boot(row: int) -> str:
    requests = [(0,2,1), (2,1,2)] if row == 12 else [B12_ROWS[row-1]]
    out = ["""MAIN_SUB_READ_INIT:
    XOR A
    LD (MAIN_SUB_BOOT_DONE),A
    LD (0DFE3h),A
    LD (0DFE7h),A
    RET
MAIN_SUB_READ_BOOT_ONCE:
    LD A,(MAIN_SUB_BOOT_DONE)
    OR A
    RET NZ
    INC A
    LD (MAIN_SUB_BOOT_DONE),A
"""]
    for i in range(len(requests)):
        out.append(f"    CALL _b12_request{i}\n")
    out.append("    RET\n")
    for i, (track, sector, p1) in enumerate(requests):
        # B10 のコード生成を使い、行の定数と保存先だけを差し替える。
        source = b10_boot(1)
        source = source[source.index('    XOR A\n    CALL MAIN_SUB_SEND', source.index('MAIN_SUB_READ_BOOT_ONCE:')):]
        source = source.replace('_b10_', f'_b12_{i}_')
        old = """    LD A,002h
    CALL MAIN_SUB_SEND
    JP C,_b12_{i}_timeout
    LD A,001h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b12_{i}_timeout
    XOR A
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b12_{i}_timeout
    LD A,000h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b12_{i}_timeout
    LD A,001h
    CALL MAIN_SUB_SEND_REQUEST_CONT""".format(i=i)
        new = f"""    LD A,002h
    CALL MAIN_SUB_SEND
    JP C,_b12_{i}_timeout
    LD A,0{p1:02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b12_{i}_timeout
    XOR A
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b12_{i}_timeout
    LD A,0{track:02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT
    JP C,_b12_{i}_timeout
    LD A,0{sector + (row == 11):02X}h
    CALL MAIN_SUB_SEND_REQUEST_CONT"""
        if old not in source:
            raise ValueError("B12 の送信手順を生成できない")
        source = source.replace(old, new)
        source = source.replace('CP 004h', 'CP 005h').replace('CP 002h', f'CP 0{(p1+1)*4:02X}h')
        source = source.replace('0DF00h', f'0{0xDF00+i*0x90:04X}h')
        for j in range(4):
            source = source.replace(f'0{0xDF50+j:04X}h', f'0{0xDFE0+i*4+j:04X}h')
        # 件数などは要求前にも初期化する。
        if row == 12:
            source = source.replace(f'JP C,_b12_{i}_timeout', f'JR C,_b12_{i}_timeout')
            source = source.replace(f'JR C,_b12_{i}_timeout', f'JP C,_b12_{i}_timeout', 2)
            if i == 1:
                source = source[:source.index('_b12_1_save:')]
                source = source.replace('CALL _b12_1_save', 'CALL _b12_0_save')
        out.append(f"_b12_request{i}:\n    XOR A\n    LD (0{0xDFE2+i*4:04X}h),A\n    LD HL,00000h\n    LD (0{0xDFE0+i*4:04X}h),HL\n" + source)
    result = ''.join(out)
    if row == 12:
        result = result.replace('    LD (0DFE3h),A\n    LD (0DFE7h),A\n', '')
        result = result.replace('    LD HL,00000h\n    LD (0DFE0h),HL', '    LD H,A\n    LD L,A\n    LD (0DFE0h),HL')
        result = result.replace('    LD HL,00000h\n    LD (0DFE4h),HL', '    LD H,A\n    LD L,A\n    LD (0DFE4h),HL')
    return result

# m6i-i故障注入。いずれも一般READの原文へだけ適用し、置換点が一意で
# なければビルドを止める。既定および--enable-disk-read-chr単独は不変。
M6II_H_FAULT_OLD = "    LD A,D\n    LD (MAIN_SUB_CHR_LOGICAL_TRACK),A"
M6II_H_FAULT_NEW = "    LD A,D\n    AND 0FEh\n    LD (MAIN_SUB_CHR_LOGICAL_TRACK),A"
M6II_D_FAULT_OLD = "    AND 001h\n    LD (MAIN_SUB_DRIVE_SELECT),A"
M6II_D_FAULT_NEW = "    XOR A\n    LD (MAIN_SUB_DRIVE_SELECT),A"
M6II_R_FAULT_OLD = (
    "    LD A,(MAIN_SUB_CHR_SECTOR)\n"
    "    CALL MAIN_SUB_SEND_REQUEST_CONT"
)
M6II_R_FAULT_NEW = (
    "    LD A,(MAIN_SUB_CHR_SECTOR)\n"
    "    INC A\n"
    "    CALL MAIN_SUB_SEND_REQUEST_CONT"
)
M6II_RETRY_FAULT_OLD = """MAIN_SUB_READ_CHR_RETRY:
    PUSH AF
    PUSH DE
    CALL MAIN_SUB_READ_CHR
    LD A,(MAIN_SUB_MARK_SUCCESS)
    OR A
    JR NZ,_ms_chr_retry_first_success
    POP DE                       ; 入口D/Eを2回目へ戻す
    POP AF                       ; 入口Aとフラグを2回目へ戻す
    CALL MAIN_SUB_READ_CHR
    LD A,(MAIN_SUB_MARK_SUCCESS)
    OR A                         ; 成功時CY=0を明示
    RET NZ
    SCF
    RET
_ms_chr_retry_first_success:
    POP DE
    POP AF
    OR A                         ; 保存されていたCYに依存せず成功CY=0
    RET"""
M6II_RETRY_FAULT_NEW = """MAIN_SUB_READ_CHR_RETRY:
    PUSH DE
    CALL MAIN_SUB_READ_CHR
    LD A,(MAIN_SUB_MARK_SUCCESS)
    OR A
    JR NZ,_ms_chr_retry_first_success
    POP DE                       ; D/Eだけを2回目へ戻し、Aは保存しない
    CALL MAIN_SUB_READ_CHR
    LD A,(MAIN_SUB_MARK_SUCCESS)
    OR A                         ; 成功時CY=0を明示
    RET NZ
    SCF
    RET
_ms_chr_retry_first_success:
    POP DE
    OR A                         ; 保存されていたCYに依存せず成功CY=0
    RET"""


def build_combined_asm(work: pathlib.Path, extra_lines: int, inject_fault: bool,
                        inject_cursor_fault: bool = False,
                        inject_key_table_fault: bool = False,
                        inject_shift_fault: bool = False,
                        inject_default_attr_fault: bool = False,
                        inject_scroll_range_fault: bool = False,
                        inject_l4_sign_space_fault: bool = False,
                        inject_l4_zone_width_fault: bool = False,
                        inject_l4_token_fault: bool = False,
                        inject_l3_space_fault: bool = False,
                        inject_l4_missing_operand_fault: bool = False,
                        inject_editkey_home_clr_fault: bool = False,
                        inject_key_repeat_fault: bool = False,
                        enable_l4_selftest: bool = False,
                        enable_ext_bank_selftest: bool = False,
                        inject_ext_bank_window_fault: bool = False,
                        inject_ext_bank_bcde_fault: bool = False,
                        enable_vsync_regcheck: bool = False,
                        inject_vsync_no_save_fault: bool = False,
                        enable_main_sub_read: bool = False,
                        enable_disk_read_retry: bool = False,
                        enable_disk_read_chr: bool = False,
                        enable_main_sub_boot: bool = True,
                        inject_main_sub_wait_fault: bool = False,
                        inject_main_sub_cont_fault: bool = False,
                        inject_main_sub_pair_fault: bool = False,
                        inject_m6ib_b1: bool = False,
                        inject_m6ib_b2: bool = False,
                        inject_m6ib_b3: bool = False,
                        inject_m6ib_b4: bool = False,
                        inject_m6ib_b5: bool = False,
                        inject_m6ih_a: bool = False,
                        inject_m6ih_b: bool = False,
                        inject_m6ii_sweep: bool = False,
                        inject_m6ii_fault_h: bool = False,
                        inject_m6ii_fault_d: bool = False,
                        inject_m6ii_fault_r: bool = False,
                        inject_m6ii_fault_retry: bool = False,
                        inject_m6ik_arm: str | None = None,
                        inject_b10_row: int | None = None,
                        inject_b12_row: int | None = None,
                        inject_b16_row: int | None = None,
                        inject_b17_row: int | None = None,
                        inject_b19_row: int | None = None,
                        inject_b21_row: int | None = None,
                        inject_b35_row: int | None = None,
                        inject_b43_row: int | None = None,
                        inject_b24_row: int | None = None,
                        inject_b52_row: int | None = None,
                        inject_b52c_row: int | None = None,
                        inject_b52d_row: int | None = None,
                        inject_b68_row: int | None = None,
                        inject_b72_row: int | None = None,
                        inject_b74_row: int | None = None,
                        inject_b70_row: int | None = None,
                        inject_b70_control: int | None = None,
                        inject_b26_row: int | None = None,
                        enable_boot_sector: bool = False) -> str:
    """IPL(L1)のアセンブリ + 画面出力(L3)のアセンブリを1本に組む。"""
    rom, used, n_out = make_ipl_rom.build_n88(stop_after=None, font_sample=False)
    del rom, used, n_out  # ここでは使わない。組み立て時検査が通ったことだけが重要
    asm_obj = make_ipl_rom._LAST_ASM
    ipl_text = asm_emit.render_asm(
        asm_obj, "M7段階2: make_ipl_rom.build_n88() の発行命令(L1) + l3_main/(画面出力・キー入力)")

    if INSERT_MARK not in ipl_text:
        raise SystemExit(f"挿入点が見つからない: {INSERT_MARK!r}")
    if ipl_text.count(INSERT_MARK) != 1:
        raise SystemExit(f"挿入点が一意でない: {INSERT_MARK!r}")
    # M7段階3b: LEX_SELFTEST(表の全語の照合自己検査)は、ここで無条件に
    # 呼ぶとブート時のCPUサイクル数が増え、l3_main_selftest.shのL1適合
    # 検査4a/4b（frames=60の枠内で350件のI/O列を数える、サイクル数に敏感な
    # 検査）が壊れる（実測: 350件中343件しか出ない）。既定では呼ばず、
    # tools/l4_basic_selftest.sh がこのフラグを立てたビルドでだけ呼ぶ。
    bank_init_call = "    CALL EXT_BANK_INIT\n"
    # 拡張ROMバンク: 割り込み無しで行える範囲の自己検査(常駐部からの
    # 呼び出し・窓の中からの呼び出し)はSCREEN_MAINと同じ挿入点(まだ
    # IM2/I/EIの設定前)で呼べる。l4_selftest_callと同じ理由で既定offにする
    # (無条件で呼ぶとL1適合検査のOUT件数・サイクル数が変わる)。
    ext_bank_selftest_call = "    CALL EXT_BANK_SELFTEST\n" if enable_ext_bank_selftest else ""
    if enable_main_sub_boot and enable_disk_read_retry:
        main_sub_init_call = "    CALL DISK_READ_RETRY_INIT\n"
    elif enable_main_sub_boot and enable_main_sub_read:
        main_sub_init_call = "    CALL MAIN_SUB_READ_INIT\n"
    else:
        main_sub_init_call = ""
    # 段B: 専用域に移したDONEはINKEYの初期化と共用しない。
    vsync_regcheck_init = ("    XOR A\n    LD (MM_VSYNC_REGCHECK_DONE),A\n"
                          if enable_vsync_regcheck else "")
    # 拡張ROMバンク: EXT_BANK_BUSY(再入検出フラグ)の初期化は
    # selftestフラグの有無と無関係に必ず行う(src/ext_bank/relay.asmの
    # EXT_BANK_INITコメント参照。RAMがゼロ初期化される保証が無いため、
    # ここで明示的に0にしないと拡張ROMバンクを実際に使う将来の機能が
    # 「常に再入中」と誤検出されて一切動かなくなる)。
    ipl_text = ipl_text.replace(
        INSERT_MARK,
        "    CALL SCREEN_MAIN\n" + bank_init_call
        + ext_bank_selftest_call + main_sub_init_call
        + vsync_regcheck_init + INSERT_MARK)

    # STEADY_WAIT(IM2/I/EI設定済みの定常状態)へ入った直後に呼ぶ自己検査
    # 呼び出し列。複数のフラグが同時に立っても1回のtext置換で済むよう、
    # ここへ積み上げてからまとめて置換する。
    #
    # - 拡張ROMバンク: 割り込みを有効にしたまま多数回呼ぶ自己検査
    #   (EXT_BANK_LOOP_TEST)は、IM2/I/EI設定済みの定常状態に入ってから
    #   呼ぶ(src/ext_bank/relay.asmのコメント参照。EIより前に割り込みを
    #   有効化するとベクタ引きが外れて暴走しうるため)。
    # - VSYNCハンドラのレジスタ退避自己検査(VSYNC_REGCHECK)も同じ理由で
    #   ここから呼ぶ(src/l3_main/vsync_regcheck.asm参照。実際に1回
    #   VSYNCを受理させて確認する必要があるため、定常状態でなければ
    #   意味が無い)。
    steady_wait_calls = ""
    if enable_ext_bank_selftest:
        steady_wait_calls += "    CALL EXT_BANK_LOOP_TEST\n"
    if enable_vsync_regcheck:
        steady_wait_calls += "    CALL VSYNC_REGCHECK\n"
    if enable_main_sub_boot and enable_disk_read_retry:
        steady_wait_calls += "    CALL DISK_READ_RETRY_BOOT_ONCE\n"
    elif enable_main_sub_boot and enable_main_sub_read:
        steady_wait_calls += "    CALL MAIN_SUB_READ_BOOT_ONCE\n"
    if steady_wait_calls:
        if STEADY_WAIT_MARK not in ipl_text:
            raise SystemExit(f"STEADY_WAITの挿入点が見つからない: {STEADY_WAIT_MARK!r}")
        if ipl_text.count(STEADY_WAIT_MARK) != 1:
            raise SystemExit(f"STEADY_WAITの挿入点が一意でない: {STEADY_WAIT_MARK!r}")
        ipl_text = ipl_text.replace(
            STEADY_WAIT_MARK, "STEADY_WAIT:\n" + steady_wait_calls)

    if enable_l4_selftest:
        # N中継はEIするのでIM2/I設定後に一度だけ呼ぶ。
        # HALTループのラベルより前に置き、毎フレームの再実行を避ける。
        if ipl_text.count(BOOT_SECTOR_MARK) != 1:
            raise SystemExit("L4自己検査の挿入点が一意でない")
        ipl_text = ipl_text.replace(
            BOOT_SECTOR_MARK, "    CALL L4_SELFTEST_INIT\n" + BOOT_SECTOR_MARK)

    if enable_boot_sector:
        if not (enable_main_sub_read and enable_disk_read_retry):
            raise SystemExit("起動用セクタの受け渡しには既知READの再試行ルーチンが要る")
        if ipl_text.count(BOOT_SECTOR_MARK) != 1:
            raise SystemExit(f"起動用セクタの挿入点が一意でない: {BOOT_SECTOR_MARK!r}")
        ipl_text = ipl_text.replace(BOOT_SECTOR_MARK, BOOT_SECTOR_TEXT + BOOT_SECTOR_MARK)

    if inject_vsync_no_save_fault:
        for old, new, name in (
            (VSYNC_PUSH_OLD, VSYNC_PUSH_NEW, "PUSH"),
            (VSYNC_POP_OLD, VSYNC_POP_NEW, "POP"),
        ):
            if ipl_text.count(old) != 1:
                raise SystemExit(f"VSYNCハンドラの{name}退避の置換点が一意でない: {old!r}")
            ipl_text = ipl_text.replace(old, new)

    if CURSOR_OLD not in ipl_text:
        raise SystemExit(f"カーソル追従の置換点が見つからない: {CURSOR_OLD!r}")
    if ipl_text.count(CURSOR_OLD) != 1:
        raise SystemExit(f"カーソル追従の置換点が一意でない: {CURSOR_OLD!r}")
    ipl_text = ipl_text.replace(CURSOR_OLD, CURSOR_NEW)
    # VSYNCハンドラ（"VSYNC_HANDLER:" から "T_USART:" の手前まで）の中だけで0x31の値をRAM参照にする
    vs_a = ipl_text.index("VSYNC_HANDLER:\n")
    vs_b = ipl_text.index("T_USART:\n", vs_a)
    vs_body = ipl_text[vs_a:vs_b]
    if vs_body.count(P31_OLD) != 2:
        raise SystemExit("VSYNCハンドラのポート0x31の出力が2個見つからない（make_ipl_rom.py が変わった？）")
    ipl_text = ipl_text[:vs_a] + vs_body.replace(P31_OLD, P31_NEW) + ipl_text[vs_b:]

    # 起動時の出力も同じ写しを更新する。ポート31は読み戻せない。
    boot_p31 = "    LD A,0x00\n    OUT (0x31),A\n"
    if ipl_text.count(boot_p31) != 2:
        raise SystemExit("起動時ポート0x31の出力が2箇所見つからない")
    ipl_text = ipl_text.replace(
        boot_p31, "    LD A,0x00\n    LD (MM_SCR_P31),A\n    OUT (0x31),A\n")
    if ipl_text.count(P31_OLD) != 10:
        raise SystemExit("起動時ポート0x31の0x19出力が10箇所見つからない")
    ipl_text = ipl_text.replace(
        P31_OLD, "    LD A,0x19\n    LD (MM_SCR_P31),A\n    OUT (0x31),A\n")
    # 増加分をスタブ手前の埋め草から引き、スタブとIM 2表を固定する。
    reset_pad = "    db 0x00\n" * 17 + "RESET_STUB:\n"
    if ipl_text.count(reset_pad) != 1:
        raise SystemExit("リセットスタブ直前の配置用埋め草が不足")
    ipl_text = ipl_text.replace(reset_pad, "RESET_STUB:\n", 1)

    # B125: 生成IPLの全直接出力を共通化。NOPで既存配置を保つ。
    for port, vector in ((0x31, "MM_PORT31_WRITE"), (0x40, "MM_PORT40_WRITE")):
        ipl_text = ipl_text.replace(f"    OUT (0x{port:02X}),A\n", f"    RST {vector}\n    NOP\n")
    # リセット先頭7B・IM1/NMIを保ち、既存の埋め草だけを使う。
    low_start = ipl_text.index("    JP MAIN\n") + len("    JP MAIN\n")
    low_end = ipl_text.index("    EI\n    RETI\n", low_start)
    assert ipl_text[low_start:low_end] == "    db 0x00\n" * (0x38 - 7)
    ipl_text = (ipl_text[:low_start] +
                (REPO / "src/l3_main/port_shadow.asm").read_text() + ipl_text[low_end:])
    gap_start = ipl_text.index("    RETI\n") + len("    RETI\n")
    gap_end = ipl_text.index("    RETN\n", gap_start)
    assert ipl_text[gap_start:gap_end] == "    db 0x00\n" * (0x66 - 0x3B)
    ipl_text = (ipl_text[:gap_start] +
                (REPO / "src/l3_main/paint_map.asm").read_text() + ipl_text[gap_end:])

    stub_end = ipl_text.index("    JP MAIN\n", ipl_text.index("RESET_STUB:\n")) + len("    JP MAIN\n")
    vec_start = ipl_text.index("VEC_TABLE:\n", stub_end)
    assert ipl_text[stub_end:vec_start] == "    db 0x00\n" * (0x200 - 0x1A6)
    ipl_text = (ipl_text[:stub_end] +
                (REPO / "src/l3_main/port_record.asm").read_text() + ipl_text[vec_start:])

    screen_text = SCREEN_ASM.read_text(encoding="utf-8")
    def build_value(env_name, pattern, fallback, git_args, git_prefix=None):
        value = os.environ.get(env_name)
        if value is None:
            try:
                value = subprocess.check_output(
                    ["git", "-C", str(REPO), *git_args], stderr=subprocess.DEVNULL,
                    env={**os.environ, "TZ": "UTC0"}, text=True).strip()
                if git_prefix is not None:
                    value = value[:git_prefix]
            except (OSError, subprocess.CalledProcessError):
                value = fallback
        if not re.fullmatch(pattern, value):
            raise SystemExit(f"{env_name} の形式が不正です")
        return value

    build_date = build_value("PC88_BUILD_DATE", r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                             "0000-00-00", ["log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%d"])
    build_rev = build_value("PC88_BUILD_REV", r"(?:[0-9a-f]{7}|unknown)",
                            "unknown", ["rev-parse", "--verify", "HEAD"], git_prefix=7)

    for marker, value in (("@BUILD_DATE@", build_date), ("@BUILD_REV@", build_rev)):
        if screen_text.count(marker) != 1:
            raise SystemExit("バナーの置換点が一意に見つかりません")
        screen_text = screen_text.replace(marker, value)
    if inject_fault:
        if screen_text.count(FAULT_OLD) != 1:
            raise SystemExit("故障注入の対象行が一意に見つからない（screen.asm が変わった？）")
        screen_text = screen_text.replace(FAULT_OLD, FAULT_NEW)
    if inject_default_attr_fault:
        if screen_text.count(DEFAULT_ATTR_FAULT_OLD) != 1:
            raise SystemExit("既定属性の故障注入の対象行が一意に見つからない（screen.asm が変わった？）")
        screen_text = screen_text.replace(DEFAULT_ATTR_FAULT_OLD, DEFAULT_ATTR_FAULT_NEW)
    if inject_scroll_range_fault:
        if screen_text.count(SCROLL_RANGE_FAULT_OLD) != 1:
            raise SystemExit("スクロール範囲の故障注入の対象行が一意に見つからない（screen.asm が変わった？）")
        screen_text = screen_text.replace(SCROLL_RANGE_FAULT_OLD, SCROLL_RANGE_FAULT_NEW)

    keyboard_text = KEYBOARD_ASM.read_text(encoding="utf-8")
    if inject_cursor_fault:
        if keyboard_text.count(CURSOR_FAULT_OLD) != 1:
            raise SystemExit("カーソル故障注入の対象行が一意に見つからない（keyboard.asm が変わった？）")
        keyboard_text = keyboard_text.replace(CURSOR_FAULT_OLD, CURSOR_FAULT_NEW)
    if inject_l3_space_fault:
        if keyboard_text.count(KEYBOARD_SPACE_FAULT_OLD) != 1:
            raise SystemExit("SPACE故障注入の対象行が一意に見つからない（keyboard.asm が変わった？）")
        keyboard_text = keyboard_text.replace(KEYBOARD_SPACE_FAULT_OLD, KEYBOARD_SPACE_FAULT_NEW)
    if inject_editkey_home_clr_fault:
        if keyboard_text.count(EDITKEY_HOME_CLR_FAULT_OLD) != 1:
            raise SystemExit("HOME/CLR故障注入の対象行が一意に見つからない（keyboard.asm が変わった？）")
        keyboard_text = keyboard_text.replace(EDITKEY_HOME_CLR_FAULT_OLD, EDITKEY_HOME_CLR_FAULT_NEW)
    if inject_key_repeat_fault:
        if keyboard_text.count(KEY_REPEAT_DELAY_FAULT_OLD) != 1:
            raise SystemExit("キーリピート故障注入の対象行が一意に見つからない（keyboard.asm が変わった？）")
        keyboard_text = keyboard_text.replace(KEY_REPEAT_DELAY_FAULT_OLD, KEY_REPEAT_DELAY_FAULT_NEW)

    if enable_boot_sector:
        if screen_text.count(SCREEN_BANNER_MARK) != 1:
            raise SystemExit("SCREEN_BANNERの位置が一意に見つからない（screen.asm が変わった？）")
        screen_text = screen_text.replace(SCREEN_BANNER_MARK, "    RET\n" + SCREEN_BANNER_MARK)

    screen_path = work / "screen_gen.asm"
    screen_path.write_text(screen_text, encoding="utf-8")
    keyboard_path = work / "keyboard_gen.asm"
    keyboard_path.write_text(keyboard_text, encoding="utf-8")
    key_table_text = KEY_TABLE_ASM.read_text(encoding="utf-8")
    if inject_key_table_fault:
        if key_table_text.count(KEY_TABLE_FAULT_OLD) != 1:
            raise SystemExit("表の故障注入の対象行が一意に見つからない（key_table_gen.asm が変わった？）")
        key_table_text = key_table_text.replace(KEY_TABLE_FAULT_OLD, KEY_TABLE_FAULT_NEW)
    if inject_shift_fault:
        if key_table_text.count(KEY_TABLE_SHIFT_FAULT_OLD) != 1:
            raise SystemExit("SHIFT表の故障注入の対象行が一意に見つからない（key_table_gen.asm が変わった？）")
        key_table_text = key_table_text.replace(KEY_TABLE_SHIFT_FAULT_OLD, KEY_TABLE_SHIFT_FAULT_NEW)
    key_table_path = work / "key_table_gen.asm"
    key_table_path.write_text(key_table_text, encoding="utf-8")

    vsync_regcheck_path = work / "vsync_regcheck_gen.asm"
    if enable_vsync_regcheck:
        vsync_regcheck_path.write_text(VSYNC_REGCHECK_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    # M7段階3b: BASIC核(直接モードPRINT)。tokens.asm/print_dispatch.asm/
    # errors.asmは生成物(手で編集しない)、lexer.asm/interp.asmは新規実装。
    if inject_l4_token_fault and not enable_l4_selftest:
        raise SystemExit("--inject-l4-token-fault には --enable-l4-selftest が必要")
    # 表と汎用照合は自己検査専用。共通RAM別名(state.asm)は常時連結する。
    tokens_path = work / "l4_tokens_gen.asm"
    lexer_path = work / "l4_lexer_gen.asm"
    if enable_l4_selftest:
        tokens_text = L4_TOKENS_ASM.read_text(encoding="utf-8")
        if inject_l4_token_fault:
            if tokens_text.count(L4_TOKEN_FAULT_OLD) != 1:
                raise SystemExit("トークン表の故障注入の対象行が一意に見つからない（tokens.asmが変わった？）")
            tokens_text = tokens_text.replace(L4_TOKEN_FAULT_OLD, L4_TOKEN_FAULT_NEW)
        tokens_path.write_text(tokens_text, encoding="utf-8")
        lexer_path.write_text(L4_LEXER_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    print_dispatch_path = work / "l4_print_dispatch_gen.asm"
    print_dispatch_path.write_text(L4_PRINT_DISPATCH_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    errors_path = work / "l4_errors_gen.asm"
    errors_path.write_text(L4_ERRORS_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    mbf_path = work / "l4_mbf_gen.asm"
    mbf_path.write_text(L4_MBF_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    mbf_double_path = work / "l4_mbf_double_gen.asm"
    mbf_double_path.write_text(L4_MBF_DOUBLE_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    interp_text = L4_INTERP_ASM.read_text(encoding="utf-8")
    if inject_l4_sign_space_fault:
        if interp_text.count(L4_SIGN_SPACE_FAULT_OLD) != 1:
            raise SystemExit("符号前置空白の故障注入の対象行が一意に見つからない（interp.asmが変わった？）")
        interp_text = interp_text.replace(L4_SIGN_SPACE_FAULT_OLD, L4_SIGN_SPACE_FAULT_NEW)
    if inject_l4_zone_width_fault:
        if interp_text.count(L4_ZONE_WIDTH_FAULT_OLD) != 1:
            raise SystemExit("ゾーン幅の故障注入の対象行が一意に見つからない（interp.asmが変わった？）")
        interp_text = interp_text.replace(L4_ZONE_WIDTH_FAULT_OLD, L4_ZONE_WIDTH_FAULT_NEW)
    if inject_l4_missing_operand_fault:
        if interp_text.count(L4_MISSING_OPERAND_FAULT_OLD) != 1:
            raise SystemExit("Missing operand判定の対象行が一意に見つからない（interp.asmが変わった？）")
        interp_text = interp_text.replace(L4_MISSING_OPERAND_FAULT_OLD, L4_MISSING_OPERAND_FAULT_NEW)
    interp_path = work / "l4_interp_gen.asm"
    interp_path.write_text(interp_text, encoding="utf-8")

    program_path = work / "l4_program_gen.asm"
    program_path.write_text(L4_PROGRAM_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    run_path = work / "l4_run_gen.asm"
    run_text = L4_RUN_ASM.read_text(encoding="utf-8")
    run_text = run_text.replace("; INPUT_TOKEN_MAIN（build_main_rom.pyが展開）",
                                (REPO / "src/l4_basic/input_token_main.asm").read_text(encoding="utf-8"))
    run_text = run_text.replace("; ML_CALL_COMMON（build_main_rom.pyがmlcall.asmをここへ展開）",
                                (REPO / "src/l4_basic/mlcall.asm").read_text(encoding="utf-8") + "\n" + (REPO / "src/l4_basic/binary.asm").read_text(encoding="utf-8"))
    run_text = run_text.replace("; RF_COMMON（build_main_rom.pyがrandfile.asmをここへ展開）",
                                (REPO / "src/l4_basic/randfile.asm").read_text(encoding="utf-8"))
    run_text = run_text.replace("AEL_ROM_LAYOUT_PAD:\n", (REPO / "src/n_rom/init_main.asm").read_text(encoding="utf-8") + "\n" + (REPO / "src/n_rom/complex_main.asm").read_text(encoding="utf-8") + "\n" + (REPO / "src/l4_basic/keyboot.asm").read_text(encoding="utf-8") + "\nAEL_ROM_LAYOUT_PAD:\n")
    run_path.write_text(run_text, encoding="utf-8")

    files_path = work / "l4_files_gen.asm"
    files_path.write_text(L4_FILES_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    load_path = work / "l4_load_gen.asm"
    load_path.write_text(L4_LOAD_ASM.read_text(encoding="utf-8"), encoding="utf-8")
    save_path = work / "l4_save_gen.asm"
    save_path.write_text(L4_SAVE_ASM.read_text(encoding="utf-8"), encoding="utf-8")

    # 拡張ROMバンク: 中継ルーチン(EXT_BANK_CALL)は窓(0x6000-0x7FFF)の外に
    # 無ければならない(docs/spec/ext-rom-bank.md 第2節 制約1)。通常ビルドは
    # 他のどのモジュールより前(IPL直後・screen.asmより前)にINCLUDEし、
    # 十分な余白を持って0x6000未満に収める。
    #
    # --inject-ext-bank-window-fault(自己検査の陰性対照専用)のときだけ、
    # わざと窓の中(run.asmの埋め草 AEL_ROM_LAYOUT_PAD の直前、0x79D7の手前)に
    # INCLUDEする。中継ルーチンも窓の中に来て、
    # check_ext_bank_relay_below_window()のビルド時検査が失敗するはずである。
    # 以前は「最後(run.asmの後)」に置いていたが、そこはROM末尾の空きに
    # 中継ルーチンの大きさぶんの余裕を要求し、LISTの整形(l4-s5h)で末尾の
    # 空きが減ると「ROM に収まらない」という別の理由で落ちて検査が
    # 空振りした。埋め草の直前なら中継ルーチンが早い側から抜けたぶん
    # だけ埋め草が減り、他のモジュールの配置・ROM末尾の使用量は変わらない
    # (ext_bank_relay_pathの挿入位置だけが変わる)。
    ext_bank_relay_text = EXT_BANK_RELAY_ASM.read_text(encoding="utf-8")
    if inject_ext_bank_bcde_fault:
        if ext_bank_relay_text.count(EXT_BANK_BCDE_SAVE_FAULT_OLD) != 1:
            raise SystemExit("EXT_BANK_CALL BC/DE退避の故障注入対象(退避側)が一意に見つからない（relay.asmが変わった？）")
        if ext_bank_relay_text.count(EXT_BANK_BCDE_RESTORE_FAULT_OLD) != 1:
            raise SystemExit("EXT_BANK_CALL BC/DE退避の故障注入対象(復元側)が一意に見つからない（relay.asmが変わった？）")
        ext_bank_relay_text = ext_bank_relay_text.replace(
            EXT_BANK_BCDE_SAVE_FAULT_OLD, EXT_BANK_BCDE_SAVE_FAULT_NEW)
        ext_bank_relay_text = ext_bank_relay_text.replace(
            EXT_BANK_BCDE_RESTORE_FAULT_OLD, EXT_BANK_BCDE_RESTORE_FAULT_NEW)
    if enable_ext_bank_selftest:
        ext_bank_relay_text += EXT_BANK_SELFTEST_ASM.read_text(encoding="utf-8")
    ext_bank_relay_path = work / "ext_bank_relay_gen.asm"
    ext_bank_relay_path.write_text(ext_bank_relay_text, encoding="utf-8")
    ext_bank_relay_include = f'\nINCLUDE "{ext_bank_relay_path}"\n'

    # 「窓の中から呼んでも戻れる」自己検査用プローブ(src/ext_bank/
    # wincall_probe.asm)。窓の中の常駐コードとして振る舞わせたいので、
    # 自己検査有効時だけrun.asmの直後にINCLUDEする
    # (--inject-ext-bank-window-faultの影響を受けない)。
    ext_bank_wincall_probe_path = work / "ext_bank_wincall_probe_gen.asm"
    if enable_ext_bank_selftest:
        ext_bank_wincall_probe_path.write_text(
            EXT_BANK_WINCALL_PROBE_ASM.read_text(encoding="utf-8"), encoding="utf-8")
        # 自己検査専用プローブを窓内の埋め草に収める。本番の配置は変更しない。
        pad_mark = "AEL_ROM_LAYOUT_PAD:\n"
        if run_text.count(pad_mark) != 1:
            raise SystemExit("自己検査プローブの埋め草が一意でない")
        run_text = run_text.replace(pad_mark, f'INCLUDE "{ext_bank_wincall_probe_path}"\n' + pad_mark)
        run_path.write_text(run_text, encoding="utf-8")

    if inject_ext_bank_window_fault:
        pad_mark = "AEL_ROM_LAYOUT_PAD:\n"
        if run_text.count(pad_mark) != 1:
            raise SystemExit("埋め草 AEL_ROM_LAYOUT_PAD が run.asm に一意に見つからない")
        run_text = run_text.replace(
            pad_mark, ext_bank_relay_include + pad_mark)
        run_path.write_text(run_text, encoding="utf-8")

    if enable_l4_selftest:
        # 表と照合器はN側。呼出し口はポート処理後の整列用DSに置き、
        # DSが残りを埋めるため本番の配置とIM2表の位置は変わらない。
        marker = "    DS 0x200-$\nVEC_TABLE:\n"
        if ipl_text.count(marker) != 1:
            raise SystemExit("L4自己検査呼出し口の整列用埋め草が不足")
        includes = ('L4_SELFTEST_INIT:\n    CALL N_DETECT\n'
                    '    LD A,(MM_N_ROM_PRESENT)\n    CP 1\n    RET NZ\n'
                    f'    LD HL,0x{L4_SELFTEST_N_ADDR:04X}\n    JP N_ROM_CALL\n')
        ipl_text = ipl_text.replace(marker, includes + marker)

    combined = (
        f"; EXTRA_LINES: --extra-lines で指定された値（スクロール試験用の埋め草行数）\n"
        f"EXTRA_LINES EQU {extra_lines}\n"
        + ipl_text
    )
    if not inject_ext_bank_window_fault:
        combined += ext_bank_relay_include
    combined += (
        f'\nINCLUDE "{screen_path}"\n'
        + f'\nINCLUDE "{keyboard_path}"\n'
        + f'\nINCLUDE "{key_table_path}"\n'
        + (f'\nINCLUDE "{vsync_regcheck_path}"\n' if enable_vsync_regcheck else "")
        + f'\nINCLUDE "{REPO / "src/l4_basic/state.asm"}"\n'
        + f'\nINCLUDE "{print_dispatch_path}"\n'
        + f'\nINCLUDE "{errors_path}"\n'
        + f'\nINCLUDE "{mbf_path}"\n'
        + f'\nINCLUDE "{mbf_double_path}"\n'
        + f'\nINCLUDE "{interp_path}"\n'
        + f'\nINCLUDE "{program_path}"\n'
        + f'\nINCLUDE "{REPO / "src/l4_basic/seqfile.asm"}"\n'
        + f'\nINCLUDE "{run_path}"\n'
        + f'\nINCLUDE "{files_path}"\n'
        + f'\nINCLUDE "{load_path}"\n'
        + f'\nINCLUDE "{save_path}"\n'
    )
    if enable_ext_bank_selftest:
        calendar = (REPO / "src/l3_main/calendar_entries.asm").read_text(encoding="utf-8")
        combined += '\nENTRY_71D9:\n' + calendar.split("ENTRY_71D9:", 1)[1].split("ENTRY_35D9:", 1)[0]
    else:
        # プローブの旧17Bに時計書込み入口（15B）を置き、後続は動かさない。
        calendar = (REPO / "src/l3_main/calendar_entries.asm").read_text(encoding="utf-8")
        clock_write = calendar.split("ENTRY_71D9:", 1)[1].split("ENTRY_35D9:", 1)[0]
        combined += '\nENTRY_71D9:\n' + clock_write + '\nORG $ + 2\n'
    combined += f'\nINCLUDE "{REPO / "src/ext_bank/capacity_main.asm"}"\n'
    measure_driver_include = ""
    if enable_main_sub_read:
        main_sub_read_text = MAIN_SUB_READ_ASM.read_text(encoding="utf-8")
        for enabled, old, new, name in (
            (inject_main_sub_wait_fault, MAIN_SUB_WAIT_FAULT_OLD,
             MAIN_SUB_WAIT_FAULT_NEW, "待ちビット判定"),
            (inject_main_sub_cont_fault, MAIN_SUB_CONT_FAULT_OLD,
             MAIN_SUB_CONT_FAULT_NEW, "継続SEND"),
            (inject_main_sub_pair_fault, MAIN_SUB_PAIR_FAULT_OLD,
             MAIN_SUB_PAIR_FAULT_NEW, "2位置PAIR"),
        ):
            if enabled:
                if main_sub_read_text.count(old) != 1:
                    raise SystemExit(
                        f"main<->sub {name}故障注入の対象が一意に見つからない")
                main_sub_read_text = main_sub_read_text.replace(old, new)
        m6ib_variants = [
            (inject_m6ib_b1, M6IB_BOOT_B1, "B1"),
            (inject_m6ib_b2, M6IB_BOOT_B2, "B2"),
            (inject_m6ib_b3, M6IB_BOOT_B3, "B3"),
            (inject_m6ib_b4, M6IB_BOOT_B4, "B4"),
            (inject_m6ib_b5, M6IB_BOOT_B5, "B5"),
            (inject_m6ih_a, M6IH_BOOT_A, "H-A"),
            (inject_m6ih_b, M6IH_BOOT_B, "H-B"),
            (inject_m6ii_sweep, M6II_BOOT_SWEEP, "I-S"),
            (inject_m6ik_arm is not None, m6ik_boot(inject_m6ik_arm)
             if inject_m6ik_arm is not None else "", "m6i-k"),
        ]
        m6ib_variants.append((inject_b10_row is not None, b10_boot(inject_b10_row) if inject_b10_row is not None else "", "b10"))
        m6ib_variants.append((inject_b12_row is not None, b12_boot(inject_b12_row) if inject_b12_row is not None else "", "b12"))
        m6ib_variants.append((inject_b16_row is not None, b16_boot(inject_b16_row) if inject_b16_row is not None else "", "b16"))
        m6ib_variants.append((inject_b17_row is not None, b17_boot(inject_b17_row) if inject_b17_row is not None else "", "b17"))
        m6ib_variants.append((inject_b19_row is not None, b19_boot(inject_b19_row) if inject_b19_row is not None else "", "b19"))
        m6ib_variants.append((inject_b21_row is not None, b21_boot(inject_b21_row) if inject_b21_row is not None else "", "b21"))
        m6ib_variants.append((inject_b35_row is not None, b35_boot(inject_b35_row) if inject_b35_row is not None else "", "b35"))
        m6ib_variants.append((inject_b43_row is not None, b43_boot(inject_b43_row) if inject_b43_row is not None else "", "b43"))
        m6ib_variants.append((inject_b24_row is not None, b24_boot(inject_b24_row) if inject_b24_row is not None else "", "b24"))
        m6ib_variants.append((inject_b74_row is not None, b74_boot(inject_b74_row) if inject_b74_row is not None else "", "b74"))
        m6ib_variants.append((inject_b72_row is not None, b72_boot(inject_b72_row) if inject_b72_row is not None else "", "b72"))
        m6ib_variants.append((inject_b70_row is not None or inject_b70_control is not None, b70_boot(inject_b70_row or inject_b70_control, inject_b70_control is not None) if inject_b70_row or inject_b70_control else "", "b70"))
        m6ib_variants.append((inject_b68_row is not None, b68_boot(inject_b68_row) if inject_b68_row is not None else "", "b68"))
        m6ib_variants.append((inject_b52d_row is not None, b52d_boot(inject_b52d_row) if inject_b52d_row is not None else "", "b52d"))
        m6ib_variants.append((inject_b52c_row is not None, b52_boot(inject_b52c_row, True) if inject_b52c_row is not None else "", "b52c"))
        m6ib_variants.append((inject_b52_row is not None, b52_boot(inject_b52_row) if inject_b52_row is not None else "", "b52"))
        m6ib_variants.append((inject_b26_row is not None, b26_boot(inject_b26_row) if inject_b26_row is not None else "", "b26"))
        enabled_m6ib = [(text, arm) for enabled, text, arm in m6ib_variants if enabled]
        if len(enabled_m6ib) > 1:
            raise SystemExit("m6i-b/m6i-h/m6i-i main介入は1つだけ指定する")
        if enabled_m6ib:
            replacement, arm = enabled_m6ib[0]
            if main_sub_read_text.count(M6IB_BOOT_OLD) != 1:
                raise SystemExit(f"m6i-b {arm} main介入の対象が一意に見つからない")
            # 通信本体は対照腕と同じ末尾番地へ置く。共通バンクからの
            # 呼出先を保ち、測定専用の起動処理だけ予約前の空きへ分離する。
            link_path = work / "main_sub_link_gen.asm"
            link_path.write_text(main_sub_read_text.replace(M6IB_BOOT_OLD, ""), encoding="utf-8")
            combined += f'\nINCLUDE "{link_path}"\n'
            main_sub_read_text = ("MAIN_SUB_BOOT_START:\n" + replacement
                                  + "\nMAIN_SUB_BOOT_END:\n")
        main_sub_read_path = work / "main_sub_read_gen.asm"
        main_sub_read_path.write_text(main_sub_read_text, encoding="utf-8")
        if enabled_m6ib:
            measure_driver_include = f'\nINCLUDE "{main_sub_read_path}"\n'
        else:
            combined += f'\nINCLUDE "{main_sub_read_path}"\n'
    if enable_disk_read_retry:
        combined += f'\nINCLUDE "{DISK_READ_RETRY_ASM}"\n'
    if enable_disk_read_chr:
        main_sub_chr_text = MAIN_SUB_READ_CHR_ASM.read_text(encoding="utf-8")
        chr_fault_enabled = any((inject_m6ii_fault_h, inject_m6ii_fault_d,
                                 inject_m6ii_fault_r, inject_m6ii_fault_retry,
                                 inject_m6ik_arm is not None))
        for enabled, old, new, name in (
            (inject_m6ii_fault_h, M6II_H_FAULT_OLD, M6II_H_FAULT_NEW, "I-F-H"),
            (inject_m6ii_fault_d, M6II_D_FAULT_OLD, M6II_D_FAULT_NEW, "I-F-D"),
            (inject_m6ii_fault_r, M6II_R_FAULT_OLD, M6II_R_FAULT_NEW, "I-F-R"),
            (inject_m6ii_fault_retry, M6II_RETRY_FAULT_OLD,
             M6II_RETRY_FAULT_NEW, "I-F-RETRY"),
        ):
            if enabled:
                if main_sub_chr_text.count(old) != 1:
                    raise SystemExit(f"m6i-i {name}故障注入の対象が一意に見つからない")
                main_sub_chr_text = main_sub_chr_text.replace(old, new)
        if inject_m6ik_arm is not None:
            p1 = M6IK_ARMS[inject_m6ik_arm][1]
            replacement = (f"    LD A,0{p1:02X}h\n" +
                           "    CALL MAIN_SUB_SEND_REQUEST_CONT\n"
                           "    JP C,_ms_read_timeout")
            if (main_sub_chr_text.count(M6IK_P1_OLD) != 1
                    or main_sub_chr_text.count(M6IK_R_OLD) != 1
                    or main_sub_chr_text.count(M6IK_ONCE_OLD) != 1):
                raise SystemExit("m6i-k 注入位置が一意でない")
            main_sub_chr_text = main_sub_chr_text.replace(M6IK_ONCE_OLD, "")
            main_sub_chr_text = main_sub_chr_text.replace(M6IK_P1_OLD, replacement)
            main_sub_chr_text = main_sub_chr_text.replace(
                M6IK_R_OLD, "    LD A,(MAIN_SUB_CHR_SECTOR)\n    " +
                ("INC A" if inject_m6ik_arm == "K-FR" else "NOP") +
                "\n    CALL MAIN_SUB_SEND_REQUEST_CONT")
        if chr_fault_enabled:
            main_sub_chr_path = work / "main_sub_read_chr_gen.asm"
            main_sub_chr_path.write_text(main_sub_chr_text, encoding="utf-8")
            combined += f'\nINCLUDE "{main_sub_chr_path}"\n'
        else:
            combined += f'\nINCLUDE "{MAIN_SUB_READ_CHR_ASM}"\n'
    # 固定入口本体を先に置き、測定ドライバの長さによらず番地を保つ。
    if enable_main_sub_read and enable_disk_read_chr:
        entries = (REPO / "src/l3_main/rom_entries.asm").read_text(encoding="utf-8")
    else:
        # 通信を省略する既存の部品検査構成も配置検査の対象にする。
        entries = "ENTRY_3391:\n    JP (HL)\nENTRY_369A:\n    SCF\n    RET\n"
        for name, target in (("ENTRY_37C9", "MAIN_SUB_SEND"),
                             ("ENTRY_37D2", "MAIN_SUB_SEND_CONT"),
                             ("ENTRY_3847", "MAIN_SUB_RECV")):
            entries += f"{name} EQU {target if enable_main_sub_read else 'ENTRY_369A'}\n"
        entries += "ENTRY_37CC EQU ENTRY_37C9\n"
    keyboard_entries = (REPO / "src/l3_main/keyboard_entry.asm").read_text(encoding="utf-8")
    if enable_ext_bank_selftest or enable_vsync_regcheck or inject_m6ik_arm is not None:
        # これらの自己検査・通信測定専用ROMは3080を呼ばない。領域を確保し、
        # 固定入口の配置と他の入口は引き続き検査する。
        start = keyboard_entries.index("ENTRY_3080:\n")
        end = keyboard_entries.index("ENTRY_35CE:\n", start)
        keyboard_entries = keyboard_entries[:start] + "ENTRY_3080:\n    RET\n\n" + keyboard_entries[end:]
    entries += keyboard_entries
    calendar = (REPO / "src/l3_main/calendar_entries.asm").read_text(encoding="utf-8")
    entries += calendar.split("ENTRY_71D9:", 1)[0] + "ENTRY_35D9:" + calendar.split("ENTRY_35D9:", 1)[1]
    entries += (REPO / "src/l3_main/screen_mode.asm").read_text(encoding="utf-8")
    entries += (REPO / "src/l3_main/screen_entry.asm").read_text(encoding="utf-8")
    entries += measure_driver_include
    run_text = run_path.read_text(encoding="utf-8")
    run_path.write_text(run_text.replace("AEL_ROM_LAYOUT_PAD:\n",
                                        entries + "\nAEL_ROM_LAYOUT_PAD:\n"), encoding="utf-8")
    return memmap.asm_prelude() + combined



# QUASI88 memory.h の ROM_VERSION は N88.ROM[0x79D7] を読む。
# pc88main.c の音源ポート $44/$45 が有効になる最小値 '4' を選ぶ。
# 公式ROMの値は読んでいない。'4' では起動時の BASIC 既定も V2 になる。
# コード配置が予約番地に侵入した場合は印を置く前に検出する。
ROM_VERSION_RESERVED_ADDR = 0x79D7
ROM_VERSION_MARK = ord("4")
MAIN_SUB_LINK_MAX_SIZE = 1160
# mainのRUN_FIND_LINE等の複製は自己検査併用で0x5000台まで伸びる。
# N側では拡張窓よりN-ROMが優先するため、独立した0x6000台へ置ける。
L4_SELFTEST_N_ADDR = 0x6000
L4_SELFTEST_N_LIMIT = 0x7000


def build_n_rom(main_rom, main_asm, work, *, enable_l4_selftest=False):
    """必要なmain処理を複製し、N専用処理と任意のL4自己検査を配置する。"""
    def assembled(name, source):
        path = work / name
        path.write_text(source, encoding='utf-8')
        obj = z80text.Assembler()
        try:
            return obj.assemble(path), obj
        except z80text.AsmError as exc:
            raise SystemExit(f'{name}: {exc}')

    prefix = memmap.asm_prelude()
    source = (REPO / 'src/n_rom/relay.asm').read_text(encoding='utf-8')
    marker = '    ORG 0 ; ビルド時にMM_N_ROM_CALLへ置換する'
    probe_marker = '    ORG 0 ; ビルド時にMM_N_PROBEへ置換する'
    if source.count(marker) != 1 or source.count(probe_marker) != 1:
        raise SystemExit('N中継のORG置換位置が不正')
    source = source.replace('    OUT (0x31),A', '    RST MM_PORT31_WRITE\n    NOP')
    source = source.replace(marker, f"    ORG 0x{memmap.CONSTANTS['MM_N_ROM_CALL']:04X}")
    source = source.replace(probe_marker, f"    ORG 0x{memmap.CONSTANTS['MM_N_PROBE']:04X}")
    relay_code, relay_asm = assembled('n_relay_gen.asm', prefix + source)
    if relay_asm.labels['n_call_end'] > memmap.CONSTANTS['MM_N_ROM_CALL'] + 31:
        raise SystemExit('N呼び出し中継が31バイトを超過')
    if relay_asm.labels['n_probe_end'] > memmap.CONSTANTS['MM_N_PROBE'] + 15:
        raise SystemExit('N検出中継が15バイトを超過')
    relay = (relay_code[memmap.CONSTANTS['MM_N_ROM_CALL']:memmap.CONSTANTS['MM_N_ROM_CALL']+31] +
             relay_code[memmap.CONSTANTS['MM_N_PROBE']:memmap.CONSTANTS['MM_N_PROBE']+15].ljust(15, bytes([FILL])))
    complex_source = (REPO / 'src/n_rom/complex_relay.asm').read_text(encoding='utf-8')
    complex_source = complex_source.replace('    OUT (0x31),A', '    RST MM_PORT31_WRITE\n    NOP')
    complex_source = complex_source.replace(marker, f"    ORG 0x{memmap.CONSTANTS['MM_N_ROM_CALL']:04X}")
    complex_source = complex_source.replace(probe_marker, f"    ORG 0x{memmap.CONSTANTS['MM_N_PROBE']:04X}")
    complex_code, complex_asm = assembled('n_complex_relay_gen.asm', prefix + complex_source)
    if (complex_asm.labels['n_complex_call_end'] > memmap.CONSTANTS['MM_N_ROM_CALL'] + 31 or
            complex_asm.labels['n_complex_callback_end'] > memmap.CONSTANTS['MM_N_PROBE'] + 15):
        raise SystemExit('複合中継が専用域からはみ出した')
    relay += (complex_code[memmap.CONSTANTS['MM_N_ROM_CALL']:memmap.CONSTANTS['MM_N_ROM_CALL']+31] +
              complex_code[memmap.CONSTANTS['MM_N_PROBE']:memmap.CONSTANTS['MM_N_PROBE']+15].ljust(15, bytes([FILL])))
    if len(relay) != 92:
        raise SystemExit('N中継格納データの長さが不正')
    nsource = prefix
    for name in ('CAP_TRACE_ERROR', 'CAP_DELETE_PARSE_FIND', 'CAP_DELETE_REMOVE',
                 'CAP_ADDR_ADV_PTR', 'CAP_ADDR_PEEK_CHAR', 'CAP_ADDR_SKIP_SPACES'):
        nsource += f"{name} EQU 0x{main_asm.labels[EXT_BANK1_MAIN_ADDR_LABELS[name]]:04X}\n"
    for name in ('SKIP_SPACES', 'PEEK_CHAR', 'ADV_PTR', 'PARSE_LINENUM_CUR', 'PROGRAM_FIND_END', 'ERR_SET_A', 'RUN_FIND_LINE'):
        nsource += f'{name} EQU 0x{main_asm.labels[name]:04X}\n'
    flow_source = (REPO / 'src/n_rom/flow.asm').read_text(encoding='utf-8')
    for name in re.findall(r'(?m)^slow_cb_(\w+):', flow_source):
        nsource += f'SLOW_MAIN_{name} EQU 0x{main_asm.labels[name]:04X}\n'
    for name in ('RUN_TMP16', 'ERROR_FLAG', 'RUN_CTRL', 'RUN_GOSUB_SP',
                 'LINE_END', 'CUR_PTR', 'RUN_CUR_RECORD', 'RUN_CUR_LINENO',
                 'IDENT_BUF', 'RUN_FOR_VARNAME', 'CUR_TYPE', 'CUR_DATA',
                 'RUN_FOR_LIMIT_TYPE', 'RUN_FOR_LIMIT_DATA',
                 'RUN_FOR_STEP_TYPE', 'RUN_FOR_STEP_DATA', 'RUN_SCAN_DEPTH',
                 'RUN_KW_TEXT', 'RUN_KW_LEN', 'FKEY_OFF_WORD'):
        nsource += f'{name} EQU 0x{main_asm.symtab[name]:04X}\n'
    nsource += (REPO / 'src/n_rom/auto.asm').read_text(encoding='utf-8')
    nsource += (REPO / 'src/n_rom/for_fast.asm').read_text(encoding='utf-8')
    file_source = (REPO / 'src/n_rom/file_statements.asm').read_text(encoding='utf-8')
    for name in re.findall(r'(?m)^ncb_(\w+):', file_source):
        address = main_asm.labels.get(name)
        if address is None or not 0 <= address < N88_SIZE:
            raise SystemExit(f'N側ファイル文のmain呼出先が不正: {name}')
        nsource += f"MAIN_{name} EQU 0x{address:04X}\n"
    # 文字列定数はmain側で読む。その他は共有RAMへの別名。
    for name in ('sq_for_word', 'sq_as_word', 'sq_modes', 'ERROR_KIND', 'RUN_ASSIGN_KIND',
                 'RUN_STR_TMP_LEN', 'RUN_STR_TMP_BUF'):
        nsource += f"{name} EQU 0x{main_asm.symtab[name]:04X}\n"
    nsource += file_source
    merge_source = (REPO / 'src/n_rom/mergechain.asm').read_text(encoding='utf-8')
    for name in ('mc_merge_word', 'mc_all_word', 'mc_delete_word', 'DIRECT_RECORD'):
        nsource += f"MC_MAIN_{name} EQU 0x{main_asm.labels[name]:04X}\n"
    for name in re.findall(r'(?m)^mc_cb_(\w+):', merge_source):
        address = main_asm.labels.get(name)
        # READを省く測定構成では呼出先が存在しない。拡張バンクの
        # 同じ構成における既定値に合わせる（この経路は使用しない）。
        if address is None and name == 'MAIN_SUB_READ_CHR_RETRY':
            address = 0x1787
        if address is None or not 0 <= address < N88_SIZE:
            raise SystemExit(f'N側MERGEのmain呼出先が不正: {name}')
        nsource += f"MC_MAIN_{name} EQU 0x{address:04X}\n"
    nsource += (REPO / 'src/n_rom/renum.asm').read_text(encoding='utf-8')
    nsource += merge_source
    nsource += flow_source
    for name in ("MAIN_SUB_SEND", "MAIN_SUB_SEND_CONT", "MAIN_SUB_RECV", "MAIN_SUB_SEND_LOGICAL_ONCE"):
        nsource += f"FS_{name} EQU 0x{main_asm.labels.get(name, main_asm.labels['ENTRY_369A']):04X}\n"
    nsource += (REPO / "src/n_rom/files_sense.asm").read_text(encoding="utf-8") + "\n"
    if enable_l4_selftest:
        # 共通RAM別名のうち、N側ですでに定義したものは重複させない。
        state = (REPO / 'src/l4_basic/state.asm').read_text(encoding='utf-8')
        declared = set(re.findall(r'(?m)^(\w+)\s+EQU\b', nsource))
        nsource += '\n'.join(line for line in state.splitlines()
                             if not line.split() or line.split()[0] not in declared) + '\n'
        nsource += f'    ORG 0x{L4_SELFTEST_N_ADDR:04X}\n    JP LEX_SELFTEST\n'
        nsource += f'INCLUDE "{work / "l4_lexer_gen.asm"}"\n'
        nsource += f'INCLUDE "{work / "l4_tokens_gen.asm"}"\n'
        nsource += 'L4_SELFTEST_N_END:\n'
    input_source = (REPO / 'src/n_rom/input_editor.asm').read_text(encoding='utf-8')
    for name in re.findall(r'(?m)^ni_cb_(\w+):', input_source):
        nsource += f'NI_MAIN_{name} EQU 0x{main_asm.labels[name]:04X}\n'
    nsource += input_source
    nsource += (REPO / 'src/n_rom/delete.asm').read_text(encoding='utf-8')
    edit_source = (REPO / 'src/n_rom/edit.asm').read_text(encoding='utf-8')
    for name in re.findall(r'(?m)^edit_cb_(\w+):', edit_source):
        nsource += f"EDIT_MAIN_{name} EQU 0x{main_asm.labels[name]:04X}\n"
    nsource += edit_source
    ncode, n_asm = assembled('n_rom_gen.asm', nsource)
    if enable_l4_selftest and n_asm.labels['L4_SELFTEST_N_END'] > L4_SELFTEST_N_LIMIT:
        raise SystemExit('N側L4自己検査が予約領域を超過')
    # 同一番地に必要なルーチンだけを複製する。N表示中のVSYNCフックは
    # N_ACTIVEにより再入側へ必ず分岐し、バンクを呼ぶ通常側には入らない。
    spans = [(0x0008, 0x0038), (0x0038, 0x003B), (0x0066, 0x0068),
             (main_asm.labels['VEC_TABLE'], main_asm.labels['VEC_TABLE'] + 6)]
    for first, last in (
        ('KEYSCAN', 'SAFE_VEC'), ('SAFE_VEC', 'SCREEN_INIT'),
        ('VSYNC_HANDLER', 'T_USART'), ('SET_CURSOR', 'CURSOR_UPDATE'),
        ('L3_VSYNC_HOOK', '_hook_enter'),
        ('PROGRAM_LOCATE', 'PROGRAM_INSERT_AT'), ('PEEK_CHAR', 'PEEK_CHAR2'),
        ('ADV_PTR', 'AT_END'), ('SKIP_SPACES', 'FOLD_UPPER'),
        ('CP_HL_DE', 'VAL_SET_INT'), ('RUN_FIND_LINE', 'FOR_SLOT_ADDR'),
        ('ERR_SET_A', 'TRY_MATCH_GO_TO'), ('DELETE_PARSE_FIND', 'N_DELETE_STMT')):
        spans.append((main_asm.labels[first], main_asm.labels[last]))
    image = bytearray(N88_SIZE)
    used = set()
    for start, end in spans:
        if not 0 <= start < end <= N88_SIZE or used.intersection(range(start, end)):
            raise SystemExit('N側複製ルーチンの範囲が不正')
        image[start:end] = main_rom[start:end]
        used.update(range(start, end))
    for addr, chunk, _, _ in n_asm.listing:
        regions = [(0x2000, 0x5000), (0x7000, 0x7980)]
        if enable_l4_selftest:
            regions.append((L4_SELFTEST_N_ADDR, L4_SELFTEST_N_LIMIT))
        if not any(start <= addr < addr + len(chunk) <= end for start, end in regions):
            raise SystemExit('N側コード/表が予約領域からはみ出した')
        if used.intersection(range(addr, addr+len(chunk))):
            raise SystemExit(f'N側コードと複製ルーチンが重複: 0x{addr:04X}')
        image[addr:addr+len(chunk)] = chunk
        used.update(range(addr, addr+len(chunk)))
    n_owned = {a for start, chunk, _, _ in n_asm.listing for a in range(start, start + len(chunk))}
    # N側で実行する静的分岐先を検査する。唯一の例外はVSYNCフックの
    # 通常側で、N_ACTIVEが非ゼロの間は必ず手前で再入側へ分岐する。
    for obj, is_main in ((main_asm, True), (n_asm, False)):
        for addr, chunk, _, raw in obj.listing:
            if not chunk or addr not in used:
                continue
            if is_main and addr in n_owned:
                continue
            match = re.match(r'\s*(?:CALL|JP|JR)\s+(?:[A-Z]+\s*,\s*)?([A-Za-z_]\w*)\s*(?:;.*)?$', raw, re.I)
            if not match:
                continue
            target = match[1]
            if is_main and target == '_hook_enter':
                continue
            address = obj.symtab.get(target)
            if address is not None and address < 0x8000 and address not in used:
                raise SystemExit(f'N側の呼出先が未複製: {target}')
    return relay, bytes(image), len(used)


PINNED_ENTRIES = {
    0x3080: "ENTRY_3080",
    0x3391: "ENTRY_3391",
    0x35CE: "ENTRY_35CE",
    0x35D9: "ENTRY_35D9",
    0x369A: "ENTRY_369A", 0x37C9: "ENTRY_37C9",
    0x37CC: "ENTRY_37CC",
    0x37D2: "ENTRY_37D2", 0x3847: "ENTRY_3847",
    0x4047: "ENTRY_4047",
    0x6F6B: "ENTRY_6F6B",
    0x7071: "ENTRY_7071",
    0x71D9: "ENTRY_71D9",
}


def write_public_entries(outdir, asm):
    """観測表・固定入口・割込み先とフック呼出元を同じビルドから集める。"""
    spec = (REPO / 'docs/spec/main-rom-entry.md').read_text(encoding='utf-8')
    table = spec.split('## 1. 入口一覧（観測）', 1)[1].split('\n###', 1)[0]
    rows = re.findall(r'^\|\s*([0-9A-F]{4})\s*\|([^\n]*)$', table, re.M)
    if not rows:
        raise SystemExit('公開入口の仕様表を読めない')
    entries = {int(addr, 16): '仕様1節の観測表' for addr, _ in rows}
    for addr, label in PINNED_ENTRIES.items():
        entries.setdefault(addr, f'{label}（仕様未記載）')
    for path in (REPO / 'src/l3_main').glob('*.asm'):
        for label in re.findall(r'(?m)^(ENTRY_[0-9A-F]{4}):', path.read_text(encoding='utf-8')):
            address = int(label[6:], 16)
            if label not in PINNED_ENTRIES.values() and label in asm.labels:
                if asm.labels[label] != address:
                    raise SystemExit(f'{label} の固定番地が不一致')
                entries.setdefault(address, f'{label}（仕様未記載）')
    for addr in range(0, 0x40, 8):
        entries.setdefault(addr, 'RSTベクタ（仕様未記載）')
    entries.setdefault(0x66, 'NMIベクタ（仕様未記載）')
    for label in ('SAFE_VEC', 'VSYNC_HANDLER'):
        entries.setdefault(asm.labels[label], f'IM2割込み先 {label}（仕様未記載）')
    for addr, chunk, _, raw in asm.listing:
        if re.search(r'\bCALL\s+MM_GAME_WA_ED36\b', raw, re.I):
            entries.setdefault(addr, 'ED36フック呼出元（仕様1.6節）')
    if not any('ED36' in reason for reason in entries.values()):
        raise SystemExit('ED36フック呼出元が見つからない')
    try:
        revision = subprocess.check_output(['git', '-C', str(REPO), 'rev-parse', '--short', 'HEAD'],
                                           text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = 'unknown'
    relay_sources = [[memmap.CONSTANTS[name], memmap.CONSTANTS[name] + size]
                     for name, size in (('MM_N_ROM_CALL', 31), ('MM_N_PROBE', 15))]
    (outdir / 'N88.entries.json').write_text(json.dumps({
        'version': 1, 'source': f'PC88Behavior {revision}', 'main': sorted(entries),
        'relay_sources': relay_sources
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    text = '中継元: MM_N_ROM_CALL（31バイト）と MM_N_PROBE（15バイト）は互換ROMのRAM中継スタブ。\n\n'
    text += '| 番地 | 根拠・注記 |\n|---|---|\n'
    for addr, reason in sorted(entries.items()):
        if addr in (0x3DED, 0x11DF, 0x39CE):
            reason += '（固定入口未実装、仕様1.5節）'
        text += f'| {addr:04X} | {reason} |\n'
    (outdir / 'N88.entries.md').write_text(text, encoding='utf-8')


def check_pinned_entries(rom, asm):
    """JPの番地・本体・3バイトの排他的所有をlistingと照合する。"""
    for address, body in PINNED_ENTRIES.items():
        target = asm.symtab[body]
        expected = bytes((0xC3, target & 255, target >> 8))
        owners = [(pc, chunk, raw) for pc, chunk, _, raw in asm.listing
                  if pc < address + 3 and address < pc + len(chunk)]
        if (rom[address:address + 3] != expected or len(owners) != 1
                or owners[0][:2] != (address, expected)
                or z80text.parse_line(0, owners[0][2]).mnem != "JP"):
            raise SystemExit(f"固定入口0x{address:04X}の配置/飛び先/重複が不正")


def assemble_pinned(src_path):
    """INCLUDEを展開し、命令境界へJR/DS/JPを挿入して再アセンブル。

    各入口を昇順で確定する。近接入口は一括配置し、6F6B手前の
    非実行領域に35D9本体を収める。候補は近い境界からJRの届く範囲で後退し、
    既存JR/DJNZが範囲外になれば別の境界を試す。後続入口が置けない場合も
    前の候補へ戻る。JRで配置できなければ更に手前からJPで飛び越す。
    表の行は候補にしないのでDB/DW/DSを分断しない。
    """
    original = src_path.read_text(encoding="utf-8")
    loader = z80text.Assembler()
    lines = [sl.raw for sl in loader.load(src_path)]
    # 展開元の記録を残す（従来の構成自己検査もこのファイルを参照する）。
    origins = ["; " + line for line in original.splitlines() if "INCLUDE" in line]

    def compile_lines(rows):
        obj = z80text.Assembler()
        obj.lines = [z80text.parse_line(i + 1, row) for i, row in enumerate(rows)]
        obj.pass1(obj.lines)
        obj.resolve_equs()
        obj.pass2(obj.lines)
        return obj

    entries = sorted(PINNED_ENTRIES.items())
    initial = compile_lines(lines)
    size = max((pc + len(chunk) for pc, chunk, _, _ in initial.listing), default=0)
    if size > N88_SIZE:
        raise z80text.AsmError(f"ROM に収まらない: {size} > {N88_SIZE}")
    attempts = 0

    def place(rows, obj, index):
        if index == len(entries):
            return rows, obj
        address, body = entries[index]
        group = [(address, body)]
        while index + len(group) < len(entries) and entries[index + len(group)][0] - group[-1][0] <= 16:
            group.append(entries[index + len(group)])
        lower = entries[index - 1][0] + 3 if index else 0
        candidates = [(pc, no) for pc, chunk, no, raw in obj.listing
                      if lower <= pc <= address - 2
                      and z80text.parse_line(no, raw).kind == "instr"]
        choices = [(pc, no, "JR") for pc, no in reversed(candidates)
                   if pc >= address - 126]
        choices += [(pc, no, "JP") for pc, no in reversed(candidates)
                    if pc < address - 126]
        choices += [(pc, no, "JP") for pc, no in reversed(candidates)
                    if address - 126 <= pc <= address - 3]
        if address == 0x6F6B:
            start = obj.labels["ENTRY_35D9"]
            end = next(pc + len(chunk) for pc, chunk, _, raw in obj.listing
                       if pc >= start and raw.strip().upper() == "RET")
            choices = [(pc, no, jump) for pc, no, jump in choices
                       if pc + (2 if jump == "JR" else 3) + end - start <= address]
        nonlocal attempts
        for pc, no, jump in choices:
            attempts += 1
            if attempts > 4096:
                raise z80text.AsmError("固定入口を命令境界へ配置できない（探索上限）")
            after = f"PINNED_{address:04X}_AFTER"
            block = [f"    {jump} {after}"]
            if address == 0x6F6B:
                calendar = (REPO / "src/l3_main/calendar_entries.asm").read_text(encoding="utf-8")
                moved = ("ENTRY_35D9:" + calendar.split("ENTRY_35D9:", 1)[1]).splitlines()
                block += moved
            block.append(f"    DS 0x{address:04X}-$")
            for addr, target in group:
                if addr != address:
                    block.append(f"    DS 0x{addr:04X}-$")
                block.append(f"PINNED_{addr:04X}: JP {target}")
            block.append(f"{after}:")
            trial = rows[:no - 1] + block + rows[no - 1:]
            if address == 0x6F6B:
                old = max(i for i, row in enumerate(trial) if row == "ENTRY_35D9:")
                if trial[old:old + len(moved)] != moved:
                    raise z80text.AsmError("35D9本体の移設位置が不正")
                del trial[old:old + len(moved)]
            try:
                assembled = compile_lines(trial)
            except z80text.AsmError:
                continue
            result = place(trial, assembled, index + len(group))
            if result is not None:
                return result
        return None

    result = place(lines, initial, 0)
    if result is None:
        raise z80text.AsmError("固定入口を命令境界へ配置できない")
    rows, obj = result
    src_path.write_text("\n".join(origins + rows) + "\n", encoding="utf-8")
    # 出力ソースの行番号とも一致させ、自己検査で再アセンブル可能にする。
    obj = z80text.Assembler()
    code = obj.assemble(src_path)
    check_pinned_entries(code, obj)
    return code, obj


def assemble(text: str, work: pathlib.Path) -> "tuple[bytes, z80text.Assembler]":
    src_path = work / "n88_main_gen.asm"
    src_path.write_text(text, encoding="utf-8")
    asm = z80text.Assembler()
    try:
        code, asm = assemble_pinned(src_path)
    except z80text.AsmError as e:
        raise SystemExit(f"z80text アセンブルエラー: {e}")
    if len(code) > N88_SIZE:
        raise SystemExit(f"ROM に収まらない: {len(code)} > {N88_SIZE}")
    rom = bytearray([FILL] * N88_SIZE)
    rom[:len(code)] = code
    if "L4_SELFTEST_INIT" in asm.labels:
        if asm.labels["L4_SELFTEST_INIT"] + 15 > asm.labels["VEC_TABLE"]:
            raise SystemExit("L4自己検査呼出し口がIM2表の整列用領域からはみ出した")
    # 明示的な予約用DSだけを許可する。0x00の命令・表も見逃さない。
    for addr, chunk, _line, raw in asm.listing:
        if addr <= ROM_VERSION_RESERVED_ADDR < addr + len(chunk):
            if not (addr == asm.labels.get("AEL_ROM_LAYOUT_PAD")
                    and raw.strip().upper().startswith("DS ")):
                raise SystemExit("ROM_VERSION予約番地へコード/表が侵入した")
    if rom[ROM_VERSION_RESERVED_ADDR] != FILL:
        raise SystemExit(
            f"ROM_VERSION予約番地0x{ROM_VERSION_RESERVED_ADDR:04X}が埋め草"
            f"(0x{FILL:02X})のままではない(0x{rom[ROM_VERSION_RESERVED_ADDR]:02X})。"
            "コード/表がここへ届き、QUASI88の機種判定(memory.h ROM_VERSION)が"
            "偶然変わってしまう。この番地の手前でレイアウトを分けること。"
        )
    rom[ROM_VERSION_RESERVED_ADDR] = ROM_VERSION_MARK
    link_start = asm.labels.get("MAIN_SUB_LINK_START")
    link_end = asm.labels.get("MAIN_SUB_LINK_END")
    if (link_start is None) != (link_end is None):
        raise SystemExit("main<->sub常駐部の境界ラベルが片方しかない")
    if link_start is not None:
        link_size = link_end - link_start
        if link_size > MAIN_SUB_LINK_MAX_SIZE:
            raise SystemExit(
                f"main<->sub常駐部が末尾空き1160Bを超えた: "
                f"{link_size} > {MAIN_SUB_LINK_MAX_SIZE}")
    check_ext_bank_relay_below_window(asm)
    check_ext_bank_callable_labels_below_window(asm)
    check_dmul_ldir_layout(asm)
    # INKEY$がバンクを選んだまま読む6表は、全96Bが窓の外に必要。
    for name in ("BASE", "KANA", "GRPH", "CTRL", "CAPS", "SHIFT"):
        label = f"{name}_CODE_TAB"
        if not 0 <= asm.labels[label] <= EXT_BANK_WINDOW_START - 96:
            raise SystemExit(f"拡張ROMバンク: 共有キー表{label}が窓の外に収まらない")
    return bytes(rom), asm


def check_dmul_ldir_layout(asm: "z80text.Assembler"):
    """MBF_DMUL のコアと DFOUT が LDIR で消去・複写する RAM の並びを検査する（容量整理 c3）。
    DPR13..DPR0・DMC13..DMC7 は連続21B、DMC6 が直後。DB_M6..M0・DMC6..DMC0 は
    ともに M6 が最小番地の連続7B。DA_EXP,DA_M6..DA_M0 は連続8B（DFOUT_ORIGVAL と同順）。"""
    s = asm.symtab
    ok = True
    # DPR13..DPR0, DMC13..DMC7 が連続
    names = ["DPR%d" % (13 - k) for k in range(14)] + ["DMC%d" % (13 - k) for k in range(7)]
    for i in range(len(names) - 1):
        ok = ok and s[names[i + 1]] == s[names[i]] + 1
    ok = ok and s["DMC6"] == s["DMC7"] + 1
    for i in range(7):
        ok = ok and s["DMC%d" % i] == s["DMC6"] + (6 - i)
        ok = ok and s["DB_M%d" % i] == s["DB_M6"] + (6 - i)
        ok = ok and s["DA_M%d" % i] == s["DA_EXP"] + 1 + (6 - i)
    # DBL_DIV の前処理: DQ7..DQ0・DR7..DR0 が連続し、DA_M6..M0・DB_M6..M0 は最小番地がM6
    for i in range(7):
        ok = ok and s["DQ%d" % i] == s["DQ7"] + (7 - i)
        ok = ok and s["DR%d" % i] == s["DR7"] + (7 - i)
        ok = ok and s["DDV%d" % i] == s["DDV7"] + (7 - i)
    ok = ok and s["DR7"] == s["DQ7"] + 8 and s["DR6"] == s["DR7"] + 1
    ok = ok and s["DQ0"] == s["DQ7"] + 7 and s["DDV6"] == s["DDV7"] + 1
    if not ok:
        raise SystemExit("MBF_DMUL/DFOUT の LDIR が前提とする DPR/DMC/DB_M/DA の並びが崩れている")


def check_ext_bank_relay_below_window(asm: "z80text.Assembler"):
    """拡張ROMバンク: 中継ルーチン・割り込み処理が窓(0x6000-0x7FFF)の外に
    あることをビルド時に機械的に検査する(docs/spec/ext-rom-bank.md
    第2節 制約1・2)。ROM_VERSION予約番地の検査と同じ「落ちたら書き出さ
    ない」流儀。--inject-ext-bank-window-fault の陰性対照はここで落ちる
    ことを確かめる。
    """
    problems = []
    for name in EXT_BANK_INTERRUPT_SAFE_LABELS:
        addr = asm.labels.get(name)
        if addr is None:
            problems.append(f"{name}: ラベルが見つからない(ビルド構成が変わった？)")
            continue
        if addr >= EXT_BANK_WINDOW_START:
            problems.append(
                f"{name} が窓の中(0x{addr:04X} >= 0x{EXT_BANK_WINDOW_START:04X})にある")
    if problems:
        raise SystemExit(
            "拡張ROMバンク: 中継ルーチン/割り込み処理の配置検査に失敗"
            "(docs/spec/ext-rom-bank.md 第2節 制約1・2):\n  " + "\n  ".join(problems)
        )


def check_ext_bank_callable_labels_below_window(asm: "z80text.Assembler"):
    """拡張ROMバンク: バンク側ルーチンから1回CALLして戻ってよい常駐部
    ルーチン(EXT_BANK_CALLABLE_RESIDENT_LABELS)が窓(0x6000-0x7FFF)の外に
    あることをビルド時に機械的に検査する(docs/spec/ext-rom-bank.md 第2節
    制約3(a)、docs/notes/ext2-relay-to-resident-results.mdで測定済みの
    条件のうち機械的に検査できる部分)。check_ext_bank_relay_below_window()
    と同じ「落ちたら書き出さない」流儀。
    """
    problems = []
    for name in EXT_BANK_CALLABLE_RESIDENT_LABELS:
        addr = asm.labels.get(name)
        if addr is None:
            problems.append(f"{name}: ラベルが見つからない(mbf_single.asmが変わった？)")
            continue
        if addr >= EXT_BANK_WINDOW_START:
            problems.append(
                f"{name} が窓の中(0x{addr:04X} >= 0x{EXT_BANK_WINDOW_START:04X})にある。"
                "バンク側から呼んでよい常駐ルーチンの前提(制約3(a))が崩れている。")
    if problems:
        raise SystemExit(
            "拡張ROMバンク: バンクから呼んでよい常駐ルーチンの配置検査に失敗"
            "(docs/spec/ext-rom-bank.md 第2節 制約3(a)):\n  " + "\n  ".join(problems)
        )


def build_disk_rom(outdir: pathlib.Path, m6ib_arm: str | None = None,
                   inject_m6ie_single_read: bool = False,
                   inject_m6ie_nops_only: bool = False,
                   dry_run_sub_entry_delay: int | None = None):
    cmd = [sys.executable, str(REPO / "src" / "l3_service" / "make_subrom.py"), str(outdir)]
    if m6ib_arm is not None:
        cmd.append(f"--inject-m6ib-{m6ib_arm.lower()}")
    if inject_m6ie_single_read:
        cmd.append("--inject-m6ie-single-read")
    if inject_m6ie_nops_only:
        cmd.append("--inject-m6ie-nops-only")
    if dry_run_sub_entry_delay is not None:
        cmd.extend(("--dry-run-sub-entry-delay", str(dry_run_sub_entry_delay)))
    subprocess.run(
        cmd,
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def build_font_rom(outdir: pathlib.Path, unscii_hex: pathlib.Path, misaki_bdf: pathlib.Path):
    subprocess.run(
        [sys.executable, str(REPO / "src" / "l2_font" / "make_font_rom.py"), str(outdir),
         "--unscii-hex", str(unscii_hex), "--misaki-bdf", str(misaki_bdf)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def build_ext_bank_roms(outdir: pathlib.Path, inject_no_org_fault: bool = False,
                         mbf_add_addr: int = None, addr_overrides: dict = None):
    """拡張ROMバンク N88_0.ROM〜N88_3.ROM(docs/spec/ext-rom-bank.md)。

    mbf_add_addr: 常駐部(N88.ROM)側のMBF_ADDの実アドレス。バンクは独立に
    アセンブルされる(make_ext_rom_banks.py)ため、bank0.asmの
    EXT_BANK0_MBF_TEST_ENTRY(「バンク0の試験ルーチンが常駐の単精度演算を
    呼んで正しい結果を返す」自己検査、docs/spec/ext-rom-bank.md 第2節
    制約3)が参照する絶対番地を、この実測値でテキスト置換する
    (--mbf-add-addr)。渡さない場合はbank0.asm既定値のまま(ズレていれば
    自己検査が不一致を検出する)。

    addr_overrides: 同じ手法の汎用版({EQU名: 実アドレス}、--addr NAME=0x..
    を複数渡す)。EXT_BANK0_SQR_ENTRYが参照するMBF_STOD_ADDR等に使う。
    """
    cmd = [sys.executable, str(REPO / "src" / "ext_bank" / "make_ext_rom_banks.py"), str(outdir)]
    if inject_no_org_fault:
        cmd.append("--inject-no-org-fault")
    if mbf_add_addr is not None:
        cmd += ["--mbf-add-addr", f"0x{mbf_add_addr:04X}"]
    if addr_overrides:
        for name, addr in addr_overrides.items():
            cmd += ["--addr", f"{name}=0x{addr:04X}"]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir", type=pathlib.Path)
    ap.add_argument("--extra-lines", type=int, default=0,
                     help="バナーとOkの間に挟む埋め草行の数（スクロール試験用）")
    ap.add_argument("--inject-address-fault", action="store_true",
                     help="故障注入: 番地の式を1バイトずらす（自己検査の陰性対照専用）")
    ap.add_argument("--inject-cursor-fault", action="store_true",
                     help="故障注入: カーソル追従(SET_CURSOR)のROW出力を1ずらす（自己検査の陰性対照専用）")
    ap.add_argument("--inject-key-table-fault", action="store_true",
                     help="故障注入: キーコード表(Q)の1エントリを変える（自己検査の陰性対照専用）")
    ap.add_argument("--inject-shift-fault", action="store_true",
                     help="故障注入: SHIFT表(Q)の1エントリを変える（自己検査の陰性対照専用）")
    ap.add_argument("--inject-default-attr-fault", action="store_true",
                     help="故障注入: 既定の属性域(DEFAULT_ATTR)の1バイトを変える（自己検査の陰性対照専用）")
    ap.add_argument("--inject-scroll-range-fault", action="store_true",
                     help="故障注入: スクロール範囲をファンクションキー行予約前(ROWS基準)へ戻す（自己検査の陰性対照専用）")
    ap.add_argument("--inject-l4-sign-space-fault", action="store_true",
                     help="故障注入: PRINTの数値前置空白(正/0)を消す（自己検査の陰性対照専用）")
    ap.add_argument("--inject-l4-zone-width-fault", action="store_true",
                     help="故障注入: PRINTのゾーン幅を14から10へ変える（自己検査の陰性対照専用）")
    ap.add_argument("--inject-l4-token-fault", action="store_true",
                     help="故障注入: L4_TOKEN_TABLE(ABS)の語長を壊す（--enable-l4-selftest必須）")
    ap.add_argument("--inject-l3-space-fault", action="store_true",
                     help="故障注入: SPACE(09H:6)のエコー前進を無効化し、段階3bまでの"
                          "「書かない」変種へ戻す（自己検査の陰性対照専用）")
    ap.add_argument("--inject-l4-missing-operand-fault", action="store_true",
                     help="故障注入: Missing operand(22)の判定を外し、常にSyntax error(2)の"
                          "ままにする（自己検査の陰性対照専用）")
    ap.add_argument("--inject-editkey-home-clr-fault", action="store_true",
                     help="故障注入: 第16節HOME/CLR(08H:0)のSHIFT分岐を反転する"
                          "（自己検査の陰性対照専用）")
    ap.add_argument("--inject-key-repeat-fault", action="store_true",
                     help="故障注入: 第4.2版第8節キーリピートの遅延を255フレームへ"
                          "引き伸ばし実質無効化する（自己検査の陰性対照専用）")
    ap.add_argument("--enable-l4-selftest", action="store_true",
                     help="予約語表と汎用照合を組み込み、ブート時にLEX_SELFTESTを呼ぶ（L1タイミング検査を"
                          "壊すため既定offにしてある。tools/l4_basic_selftest.sh専用）")
    ap.add_argument("--enable-ext-bank-selftest", action="store_true",
                     help="ブート時にEXT_BANK_SELFTEST/EXT_BANK_LOOP_TESTを呼ぶ"
                          "（L1タイミング検査を壊すため既定offにしてある。"
                          "拡張ROMバンクの自己検査専用）")
    ap.add_argument("--inject-ext-bank-window-fault", action="store_true",
                     help="故障注入: 中継ルーチン(EXT_BANK_CALL)を窓(0x6000-0x7FFF)の中へ"
                          "INCLUDE順序ごと移し、ビルド時検査"
                          "(check_ext_bank_relay_below_window)が落ちることを確かめる"
                          "（自己検査の陰性対照専用）")
    ap.add_argument("--inject-ext-bank-bcde-fault", action="store_true",
                     help="故障注入: EXT_BANK_CALLがCALL EXT_BANK_JUMP_HLをまたいで"
                          "C(旧0x32)・E(旧0x71)をスタックへ退避する修正(2026-09-20、"
                          "l4-c8で見つかったSQRハングの修正)を外し、バンク側ルーチンが"
                          "BC/DEを使うと窓復元が壊れる修正前の状態を再現する"
                          "（自己検査の陰性対照専用。tools/l4_sqr_endtoend_selftest.sh）")
    ap.add_argument("--enable-vsync-regcheck", action="store_true",
                     help="ブート時にVSYNC_REGCHECKを呼ぶ（L1タイミング検査を壊すため既定offに"
                          "してある。VSYNCハンドラのレジスタ退避の自己検査専用）")
    ap.add_argument("--inject-vsync-no-save-fault", action="store_true",
                     help="故障注入: VSYNC_HANDLERのレジスタ退避(PUSH/POP)をNOPへ置き換え、"
                          "修正前の状態を再現する（自己検査の陰性対照専用）")
    ap.add_argument("--inject-ext-bank-no-org-fault", action="store_true",
                     help="故障注入: src/ext_bank/bank0.asmのORG 0x6000/0x6010を0始まりへ"
                          "書き換えて拡張ROMバンクを組み立てる"
                          "（自己検査の陰性対照専用。絶対番地参照がズレる）")
    ap.add_argument("--inject-ext-bank-mbf-addr-fault", action="store_true",
                     help="故障注入: bank0.asmへ渡すMBF_ADDの絶対番地を1バイトずらし、"
                          "EXT_BANK0_MBF_TEST_ENTRYが誤った番地をCALLするようにする"
                          "（自己検査の陰性対照専用）")
    ap.add_argument("--enable-main-sub-read", action="store_true",
                    help="検査用ビルドにmain<->sub通信と既知1セクタREAD入口を入れ、"
                         "定常状態でドライブAを1回読む（ルーチン自体は配布ビルドにも入る）")
    ap.add_argument("--enable-disk-read-retry", action="store_true",
                    help="検査用ビルドで既知1セクタREADを待ち・空送信なし、"
                         "失敗時1回だけ再試行する")
    ap.add_argument("--enable-disk-read-chr", action="store_true",
                    help="検査用ビルドで任意のドライブ・論理トラック・Rを読む入口と"
                         "再試行口を連結する")
    ap.add_argument("--disable-main-sub-read", action="store_true",
                    help="main<->sub READの3ルーチンをすべて配布ビルドから外す")
    ap.add_argument("--disable-disk-read-retry", action="store_true",
                    help="既知座標READの再試行ルーチンだけを配布ビルドから外す")
    ap.add_argument("--disable-disk-read-chr", action="store_true",
                    help="任意座標READとその再試行ルーチンだけを配布ビルドから外す")
    ap.add_argument("--disable-boot-sector", action="store_true",
                    help="起動用セクタの受け渡し（docs/spec/l3-boot-sector.md）を配布ビルドから外す")
    ap.add_argument("--inject-main-sub-wait-fault", action="store_true",
                    help="故障注入: SEND前のbit1待ちを反対(bit1=0)にする。"
                         "main-sub READを暗黙に有効化する")
    ap.add_argument("--inject-main-sub-cont-fault", action="store_true",
                    help="故障注入: 5位置すべてでOUT $FF,0Fを出す。"
                         "main-sub READを暗黙に有効化する")
    ap.add_argument("--inject-main-sub-pair-fault", action="store_true",
                    help="故障注入: 2位置PAIRを単発RECV 2回へ置換する。"
                         "main-sub READを暗黙に有効化する")
    ap.add_argument("--inject-m6ib-b1", action="store_true",
                    help="m6i-b B1: frame 60まで通信せず、subをリセット入口で停止する")
    ap.add_argument("--inject-m6ib-b2", action="store_true",
                    help="m6i-b B2: 起動専用RECV後、最初のFDC初期化I/O直前で停止する")
    ap.add_argument("--inject-m6ib-b3", action="store_true",
                    help="m6i-b B3: 起動専用RECVを保留してFDC初期化7 batch後に停止する")
    ap.add_argument("--inject-m6ib-b4", action="store_true",
                    help="m6i-b B4: 起動順b→a完了後、ラウンド#0前で停止する")
    ap.add_argument("--inject-m6ib-b5", action="store_true",
                    help="m6i-b B5: 起動順b→a→c完了後に停止する")
    ap.add_argument("--inject-m6ih-a", action="store_true",
                    help="m6i-h H-A: 起動専用SEND直後、固定待ちなしでREADする")
    ap.add_argument("--inject-m6ih-b", action="store_true",
                    help="m6i-h H-B: 固定待ちなしでREADし、失敗時だけ1回再試行する")
    ap.add_argument("--inject-m6ii-sweep", action="store_true",
                    help="m6i-i I-S: 任意座標READの登録済11行を起動時に掃引する")
    ap.add_argument("--inject-m6ii-fault-h", action="store_true",
                    help="m6i-i I-F-H: 論理トラックbit0を落とす")
    ap.add_argument("--inject-m6ii-fault-d", action="store_true",
                    help="m6i-i I-F-D: ドライブ選択を0に固定する")
    ap.add_argument("--inject-m6ii-fault-r", action="store_true",
                    help="m6i-i I-F-R: 送信するRに1を足す")
    ap.add_argument("--inject-m6ii-fault-retry", action="store_true",
                    help="m6i-i I-F-RETRY: 再試行口の入力A退避・復元を外す")
    ap.add_argument("--inject-m6ik-arm", choices=M6IK_ARMS,
                    help="m6i-k 測定専用の腕")
    ap.add_argument("--inject-b10-row", type=int, choices=range(1, 12))
    ap.add_argument("--inject-b17-row", type=int, choices=range(1, 8))
    ap.add_argument("--inject-b35-row", type=int, choices=range(1, 7))
    ap.add_argument("--inject-b43-row", type=int, choices=range(1, 7))
    ap.add_argument("--inject-b24-row", type=int, choices=range(1, 9))
    ap.add_argument("--inject-b74-row", type=int, choices=range(1, 5))
    ap.add_argument("--inject-b72-row", type=int, choices=range(1, 7))
    ap.add_argument("--inject-b70-row", type=int, choices=range(1, 6))
    ap.add_argument("--inject-b70-control", type=int, choices=range(1, 6))
    ap.add_argument("--inject-b68-row", type=int, choices=range(1, 9))
    ap.add_argument("--inject-b52d-row", type=int, choices=range(1, 9))
    ap.add_argument("--inject-b52c-row", type=int, choices=range(1, 6))
    ap.add_argument("--inject-b52-row", type=int, choices=range(1, 9))
    ap.add_argument("--inject-b26-row", type=int, choices=range(1, 8))
    ap.add_argument("--inject-b21-row", type=int, choices=range(1, 8))
    ap.add_argument("--inject-b19-row", type=int, choices=range(1, 6))
    ap.add_argument("--inject-b16-row", type=int, choices=range(1, 16))
    ap.add_argument("--inject-b12-row", type=int, choices=range(1, 13))
    ap.add_argument("--inject-m6ie-single-read", action="store_true",
                    help="m6i-e E2: B5と同じmainでsubへIN $FEとNOP 4個を挿入する")
    ap.add_argument("--inject-m6ie-nops-only", action="store_true",
                    help="m6i-e E3: B5と同じmainでsubへNOP 6個を挿入する")
    ap.add_argument("--main-only", action="store_true",
                    help="main/N/拡張ROMのみ生成（sub生成器・外部フォントを読まない）")
    ap.add_argument("--work-dir", type=pathlib.Path, default=None,
                     help="中間.asmファイルの置き場（既定は一時ディレクトリ、後始末しない）")
    ap.add_argument("--unscii-hex", type=pathlib.Path,
                     default=REPO.parent / "vendor" / "unscii" / "unscii-8.hex")
    ap.add_argument("--misaki-bdf", type=pathlib.Path,
                     default=REPO.parent / "vendor" / "misaki" / "misaki_gothic.bdf")
    ap.add_argument("--keep-work", action="store_true",
                     help="--work-dir を指定しない場合でも中間ファイルを残す")
    ap.add_argument("--labels-out", type=pathlib.Path,
                     help="このビルドのN88.ROMのラベル番地とSHA-256をJSONで書き出す"
                          "（自己検査が実際に走らせるROMと同じ配置から番地を求めるため）")
    ap.add_argument("--dry-run-sub-entry-delay", type=int, choices=range(1, 256))
    args = ap.parse_args()

    m6ib_flags = (args.inject_m6ib_b1, args.inject_m6ib_b2,
                   args.inject_m6ib_b3, args.inject_m6ib_b4,
                   args.inject_m6ib_b5)
    m6ih_flags = (args.inject_m6ih_a, args.inject_m6ih_b)
    m6ii_fault_flags = (args.inject_m6ii_fault_h, args.inject_m6ii_fault_d,
                         args.inject_m6ii_fault_r, args.inject_m6ii_fault_retry)
    insertion_flags = (*m6ib_flags, *m6ih_flags, args.inject_m6ie_single_read,
                       args.inject_m6ie_nops_only, args.inject_m6ii_sweep,
                       args.inject_m6ik_arm is not None, args.inject_b10_row is not None, args.inject_b12_row is not None, args.inject_b16_row is not None, args.inject_b17_row is not None, args.inject_b19_row is not None, args.inject_b21_row is not None, args.inject_b35_row is not None or args.inject_b43_row is not None, args.inject_b24_row is not None, args.inject_b26_row is not None, args.inject_b52_row is not None, args.inject_b52c_row is not None, args.inject_b52d_row is not None, args.inject_b68_row is not None, args.inject_b72_row is not None, args.inject_b74_row is not None, args.inject_b70_row is not None, args.inject_b70_control is not None)
    if sum(bool(value) for value in insertion_flags) > 1:
        ap.error("m6i-b/m6i-e/m6i-h/m6i-iの挿入フラグは併用不可")
    if sum(bool(value) for value in m6ii_fault_flags) > 1:
        ap.error("m6i-iの故障注入は1種類だけ指定する")
    if any(m6ii_fault_flags) and not args.inject_m6ii_sweep:
        ap.error("m6i-iの故障注入は--inject-m6ii-sweepと併用する")
    m6ib_arm = next((arm for enabled, arm in zip(m6ib_flags,
                      ("B1", "B2", "B3", "B4", "B5"))
                      if enabled), None)
    main_sub_fault_enabled = (
        args.inject_main_sub_wait_fault or args.inject_main_sub_cont_fault
        or args.inject_main_sub_pair_fault or m6ib_arm is not None
        or any(m6ih_flags)
        or args.inject_m6ii_sweep or args.inject_m6ik_arm is not None
        or args.inject_b10_row is not None or args.inject_b12_row is not None or args.inject_b16_row is not None or args.inject_b17_row is not None or args.inject_b19_row is not None or args.inject_b21_row is not None or args.inject_b35_row is not None or args.inject_b43_row is not None or args.inject_b24_row is not None or args.inject_b26_row is not None or args.inject_b52_row is not None or args.inject_b52c_row is not None or args.inject_b52d_row is not None or args.inject_b68_row is not None or args.inject_b72_row is not None or args.inject_b74_row is not None or args.inject_b70_row is not None or args.inject_b70_control is not None
        or args.inject_m6ie_single_read or args.inject_m6ie_nops_only)
    if args.disable_main_sub_read and any((args.enable_main_sub_read,
                                           args.enable_disk_read_retry,
                                           args.enable_disk_read_chr,
                                           main_sub_fault_enabled)):
        ap.error("--disable-main-sub-readはmain-sub READの検査用有効化と併用不可")
    if args.disable_disk_read_retry and args.enable_disk_read_retry:
        ap.error("--disable-disk-read-retryと--enable-disk-read-retryは併用不可")
    if args.disable_disk_read_chr and (args.enable_disk_read_chr or args.inject_m6ii_sweep
                                      or args.inject_m6ik_arm is not None):
        ap.error("--disable-disk-read-chrは一般READの検査用有効化と併用不可")
    if args.enable_disk_read_retry and any((*m6ib_flags, *m6ih_flags)):
        ap.error("--enable-disk-read-retryはm6i-b/m6i-hの挿入フラグと併用不可")
    # 無指定の配布ビルドには3ルーチンを常駐させる。ただし --enable-* と
    # m6i故障注入は、既存の測定成果物を再生成するための「起動時にREADする」
    # 専用構成なので、従来どおり指定されたルーチンだけを連結する。
    main_sub_measure_build = any((args.enable_main_sub_read,
                                  args.enable_disk_read_retry,
                                  args.enable_disk_read_chr,
                                  main_sub_fault_enabled))
    if main_sub_measure_build:
        enable_disk_read_retry = args.enable_disk_read_retry
        enable_disk_read_chr = (args.enable_disk_read_chr or args.inject_m6ii_sweep
                                or args.inject_m6ik_arm is not None)
        enable_main_sub_read = True
    else:
        enable_main_sub_read = not args.disable_main_sub_read
        enable_disk_read_retry = (enable_main_sub_read
                                  and not args.disable_disk_read_retry)
        enable_disk_read_chr = (enable_main_sub_read
                                and not args.disable_disk_read_chr)

    # 起動用セクタの受け渡しは配布ビルド（起動時READの測定専用構成ではないもの）にだけ組む。
    enable_boot_sector = (not main_sub_measure_build and enable_disk_read_retry
                          and not args.disable_boot_sector)

    if args.extra_lines < 0 or args.extra_lines > 255:
        raise SystemExit("--extra-lines は 0-255")

    import tempfile
    work = args.work_dir
    cleanup = False
    if work is None:
        work = pathlib.Path(tempfile.mkdtemp(prefix="pc88_l3main_"))
        cleanup = not args.keep_work
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)

    try:
        combined = build_combined_asm(work, args.extra_lines, args.inject_address_fault,
                                       args.inject_cursor_fault, args.inject_key_table_fault,
                                       args.inject_shift_fault, args.inject_default_attr_fault,
                                       args.inject_scroll_range_fault,
                                       args.inject_l4_sign_space_fault,
                                       args.inject_l4_zone_width_fault,
                                       args.inject_l4_token_fault,
                                       inject_l3_space_fault=args.inject_l3_space_fault,
                                       inject_l4_missing_operand_fault=args.inject_l4_missing_operand_fault,
                                       inject_editkey_home_clr_fault=args.inject_editkey_home_clr_fault,
                                       inject_key_repeat_fault=args.inject_key_repeat_fault,
                                       enable_l4_selftest=args.enable_l4_selftest,
                                       enable_ext_bank_selftest=args.enable_ext_bank_selftest,
                                       inject_ext_bank_window_fault=args.inject_ext_bank_window_fault,
                                       inject_ext_bank_bcde_fault=args.inject_ext_bank_bcde_fault,
                                       enable_vsync_regcheck=args.enable_vsync_regcheck,
                                       inject_vsync_no_save_fault=args.inject_vsync_no_save_fault,
                                       enable_main_sub_read=enable_main_sub_read,
                                       enable_disk_read_retry=enable_disk_read_retry,
                                       enable_disk_read_chr=enable_disk_read_chr,
                                       enable_main_sub_boot=main_sub_measure_build,
                                       inject_main_sub_wait_fault=args.inject_main_sub_wait_fault,
                                       inject_main_sub_cont_fault=args.inject_main_sub_cont_fault,
                                       inject_main_sub_pair_fault=args.inject_main_sub_pair_fault,
                                       inject_m6ib_b1=args.inject_m6ib_b1,
                                       inject_m6ib_b2=args.inject_m6ib_b2,
                                       inject_m6ib_b3=args.inject_m6ib_b3,
                                       inject_m6ib_b4=args.inject_m6ib_b4,
                                       inject_m6ib_b5=(args.inject_m6ib_b5
                                                        or args.inject_m6ie_single_read
                                                        or args.inject_m6ie_nops_only),
                                       inject_m6ih_a=args.inject_m6ih_a,
                                       inject_m6ih_b=args.inject_m6ih_b,
                                       inject_m6ii_sweep=args.inject_m6ii_sweep,
                                       inject_m6ii_fault_h=args.inject_m6ii_fault_h,
                                       inject_m6ii_fault_d=args.inject_m6ii_fault_d,
                                       inject_m6ii_fault_r=args.inject_m6ii_fault_r,
                                       inject_m6ii_fault_retry=args.inject_m6ii_fault_retry,
                                       inject_m6ik_arm=args.inject_m6ik_arm,
                                       inject_b10_row=args.inject_b10_row,
                                       inject_b12_row=args.inject_b12_row,
                                       inject_b16_row=args.inject_b16_row,
                                       inject_b17_row=args.inject_b17_row,
                                       inject_b19_row=args.inject_b19_row,
                                       inject_b21_row=args.inject_b21_row,
                                       inject_b35_row=args.inject_b35_row,
                                       inject_b43_row=args.inject_b43_row,
                                       inject_b24_row=args.inject_b24_row,
                                       inject_b52_row=args.inject_b52_row,
                                       inject_b52c_row=args.inject_b52c_row,
                                       inject_b52d_row=args.inject_b52d_row,
                                       inject_b68_row=args.inject_b68_row,
                                       inject_b72_row=args.inject_b72_row,
                                       inject_b74_row=args.inject_b74_row,
                                       inject_b70_row=args.inject_b70_row,
                                       inject_b70_control=args.inject_b70_control,
                                       inject_b26_row=args.inject_b26_row,
                                       enable_boot_sector=enable_boot_sector)
        rom, asm = assemble(combined, work)

        relay, nrom, n_used = build_n_rom(rom, asm, work, enable_l4_selftest=args.enable_l4_selftest)
        # ビルドごとに測定コードの長さが異なる。明示された埋め草と
        # 未使用末尾と固定入口の非実行の埋め草から選び、コードを上書きしない。
        occupied = bytearray(N88_SIZE)
        for addr, chunk, _line, raw in asm.listing:
            if addr == asm.labels['AEL_ROM_LAYOUT_PAD'] and raw.strip().upper().startswith('DS '):
                continue
            if (addr + len(chunk) in PINNED_ENTRIES
                    and re.match(r'\s*DS\s+0x[0-9A-F]+-\$\s*$', raw, re.I)):
                continue  # 固定入口を跨ぐジャンプで実行されない埋め草
            occupied[addr:addr + len(chunk)] = b'\1' * len(chunk)
        occupied[ROM_VERSION_RESERVED_ADDR] = 1
        relay_start = min(memmap.CONSTANTS['MM_N_RELAY_SOURCE'], ROM_VERSION_RESERVED_ADDR - len(relay))
        if any(occupied[relay_start:relay_start + len(relay)]):
            relay_start = next((start for start in range(N88_SIZE - len(relay), -1, -1)
                                if not any(occupied[start:start + len(relay)])), None)
            if relay_start is None:
                raise SystemExit('N中継を格納できる連続領域がない')
        if relay_start != memmap.CONSTANTS['MM_N_RELAY_SOURCE']:
            old = f"MM_N_RELAY_SOURCE EQU 0x{memmap.CONSTANTS['MM_N_RELAY_SOURCE']:04X}\n"
            if combined.count(old) != 1:
                raise SystemExit('N中継の格納番地が一意に見つからない')
            combined = combined.replace(old, f'MM_N_RELAY_SOURCE EQU 0x{relay_start:04X}\n')
            rom, asm = assemble(combined, work)
            relay, nrom, n_used = build_n_rom(rom, asm, work, enable_l4_selftest=args.enable_l4_selftest)
        rom_data = bytearray(rom)
        rom_data[relay_start:relay_start + len(relay)] = relay
        rom = bytes(rom_data)

        args.outdir.mkdir(parents=True, exist_ok=True)
        (args.outdir / "N88.ROM").write_bytes(rom)
        write_public_entries(args.outdir, asm)
        # main/sub測定構成でもL4自己検査を明示した場合はN側が必要。
        # 自己検査なしの測定ROM集合は従来どおりに保つ。
        include_n_rom = not main_sub_measure_build or args.enable_l4_selftest
        if include_n_rom:
            (args.outdir / "N88N.ROM").write_bytes(nrom)
        if args.labels_out:
            import hashlib
            import json
            args.labels_out.write_text(json.dumps({
                "n88_sha256": hashlib.sha256(rom).hexdigest(),
                "labels": dict(asm.labels)}, ensure_ascii=False), encoding="utf-8")
        if not args.main_only:
            build_disk_rom(args.outdir, m6ib_arm=m6ib_arm,
                           inject_m6ie_single_read=args.inject_m6ie_single_read,
                           inject_m6ie_nops_only=args.inject_m6ie_nops_only,
                           dry_run_sub_entry_delay=args.dry_run_sub_entry_delay)
            build_font_rom(args.outdir, args.unscii_hex, args.misaki_bdf)
        mbf_add_addr = asm.labels.get("MBF_ADD")
        if args.inject_ext_bank_mbf_addr_fault and mbf_add_addr is not None:
            # 故障注入(自己検査の陰性対照専用): わざとMBF_SUBの番地を渡し、
            # bank0.asmのEXT_BANK0_MBF_TEST_ENTRYが「1.0+2.0のつもりで
            # 実際にはMBF_SUB(1.0-2.0=-1.0)」を呼ぶことになる(密結合が
            # ズレた場合の検出力の確認。1バイトずらす程度では、たまたま
            # ズレた番地の先も有効な同等コード列に再収束して結果が変わらない
            # ことがあると実測で分かったため、別ルーチンへ丸ごと誤って
            # 結びつく場合で検出力を確かめる)。
            mbf_sub_addr = asm.labels.get("MBF_SUB")
            if mbf_sub_addr is not None:
                mbf_add_addr = mbf_sub_addr
        addr_overrides = {}
        for eqname, label in EXT_BANK0_SQR_ADDR_LABELS.items():
            addr = asm.labels.get(label)
            if addr is not None:
                addr_overrides[eqname] = addr
        for eqname, label in EXT_BANK0_SINCOS_ADDR_LABELS.items():
            addr = asm.labels.get(label)
            if addr is not None:
                addr_overrides[eqname] = addr
        for eqname, label in (EXT_BANK0_ATNEXPLOG_ADDR_LABELS |
                              EXT_BANK0_DEFFN_ADDR_LABELS).items():
            addr = asm.labels.get(label)
            if addr is not None:
                addr_overrides[eqname] = addr
        for eqname, label in EXT_BANK1_MAIN_ADDR_LABELS.items():
            addr = asm.labels.get(label)
            # READ無効構成など、呼び先を意図的に組まない構成がある。番地の
            # ずれは make_ext_rom_banks の不一致検査で止める。
            if addr is not None:
                addr_overrides[eqname] = addr
        for eqname, label in EXT_BANK2_MAIN_ADDR_LABELS.items():
            addr = asm.labels.get(label)
            if addr is not None:
                addr_overrides[eqname] = addr
        for eqname, label in EXT_BANK3_MAIN_ADDR_LABELS.items():
            addr = asm.labels.get(label)
            if addr is not None:
                addr_overrides[eqname] = addr
        build_ext_bank_roms(args.outdir, inject_no_org_fault=args.inject_ext_bank_no_org_fault,
                             mbf_add_addr=mbf_add_addr, addr_overrides=addr_overrides)

        used = len(combined.splitlines())
        n_description = f" / N88N.ROM {N88_SIZE} bytes" if include_n_rom else ""
        print(f"生成した: {args.outdir} (N88.ROM {N88_SIZE} bytes{n_description} / "
              f"{'' if args.main_only else 'DISK.ROM / FONT.ROM / '}"
              f"N88_0.ROM〜N88_3.ROM 各0x2000 bytes)")
        if include_n_rom:
            print(f"  N88N.ROM 使用={n_used} bytes 空き={N88_SIZE - n_used} bytes")
        print(f"  組み合わせ.asm行数={used} extra_lines={args.extra_lines} "
              f"inject_address_fault={args.inject_address_fault} "
              f"inject_cursor_fault={args.inject_cursor_fault}")
    finally:
        if cleanup:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
