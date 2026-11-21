; screen.asm — M7段階2a: テキストVRAMへの1文字出力・改行・スクロール・
; 自作バナー・Ok表示。
;
; 根拠は docs/spec/l3-main.md だけである。measurements/ も公式ROMも
; 参照していない。
;
;   TEXT_BASE / STRIDE / COLS       … l3-main.md 第1〜2節（行=120バイト、
;                                       addr = 0xF3C8 + row0*120 + col0）
;   ATTR_BYTES                      … l3-main.md 第1節・第3節（40バイト
;                                       ＝2バイト1組×20組）
;   スクロールが「VRAMの書き写し」であること … l3-main.md 第5節
;
; M7段階2c追記: 既定の属性域のバイト値（第14節）とスクロール範囲の
; ファンクションキー行予約（第15節）を反映した。起動直後は白黒（第11節）
; なので、既定の属性値は白黒の並び(80,00)×20組を使う。カラーモードの
; 既定値(80,E8)×20組は、この段階ではCOLOR/CONSOLEを実装していない
; （白黒のみ）ため使わない。
;
; 仕様書に無いため、この版で明示的に選んだ既定（推測で埋めず、選択として
; 記録する。報告の「仕様書に無いこと」参照）:
;   - 最下行（ファンクションキー表示の行として予約する行、row0=19）に
;     何を出すかは第13節が「本測定の対象外」としているため、この実装は
;     空白＋既定属性のまま何も出さない選択をした（公式の文字は再現しない）。
;     初期化時に一度だけ埋め、以後スクロール・PRINTの対象にはしない。
;   - 属性域40バイトの各組の値バイトの各ビット意味は第3節・第16節-1で
;     未確定のため、既定並びの再現以上のことはしない
;     （COLOR等で個別のビットを操作する機能はまだ実装していない）。
;
; バナー文言は自作の名前・バージョンのみ（禁止事項6・
; docs/notes/banner-attribution-2026-08-16.md）。公式の製品名・
; 著作権表示は含まない。
;
; M7段階2b追記: カーソルの追従・キー入力・行入力は keyboard.asm にある。
; build_main_rom.py が、L1のVSYNCハンドラが毎フレーム出す固定カーソル位置
; (22,1)のOUTを keyboard.asm の L3_VSYNC_HOOK 呼び出しに置き換える
; （make_ipl_rom.py 自体は無変更）。

TEXT_BASE   EQU MM_TEXT_BASE   ; l3-main.md 第2節
STRIDE      EQU 120      ; l3-main.md 第1節（80桁+40属性）
COLS        EQU 80       ; 起動時の桁数。行の文字域のバイト数（桁数40でも80バイト。l4-program.md 5.6.1）
ATTR_BYTES  EQU 40
ROWS        EQU 20       ; docs/spec/l1-ipl.md 第0節（起動時の実際の表示行数）
; 第15節（fkey_row_reserved）: ファンクションキー表示ありの既定では、
; スクロール・PRINTの対象範囲は表示行数-1。最下行(row0=ROWS-1=19)は
; ファンクションキー表示の行として予約し、スクロール対象から外す。
; WIDTH（l4-program.md 4.22・5.6）で桁数・行数が変わる。現在値は下のRAM変数。
USABLE_ROWS EQU ROWS-1
SCR_COLS    EQU MM_SCR_COLS     ; 現在の桁数（40か80）
SCR_MAXROW  EQU MM_SCR_MAXROW   ; 窓（スクロール範囲）の下端の行（行0始まり。窓なしでファンクションキー表示ありなら行数-2。起動時18、25行で23。CONSOLE で変わる）
SCR_WTOP    EQU MM_SCR_WTOP     ; 窓の上端の行（実効。起動時0）。窓の下端は SCR_MAXROW。窓の計算・SCROLL・CLS_SCREEN の本体はバンク0（widthbeep.asm）
SCR_WN      EQU MM_SCR_WN       ; CONSOLE で指定された行数（省略時に前の値を残すための保持。起動時25）
SCR_P31     EQU MM_SCR_P31      ; 垂直同期のたびにポート0x31へ出す値（20行0x19・25行0x39。l4-program.md 5.6.5）
SCR_MODE    EQU MM_SCR_MODE     ; bit0=カラーモード（console ,,,1。l4-program.md 5.4.5・5.4.6）、bit1=ファンクションキー表示なし（console ,,0）、bit5=INPUT待ちで見た垂直帰線の位相（RUN_CURSOR_INPUT）
SCR_ZT      EQU MM_SCR_ZT       ; bit0-4=コンマ欄の改行閾値T÷2（80桁28・40桁7。l4-program.md 4.22.4）、bit5-7=現在の COLOR 値（5.4。0〜7）

; ---- RAM変数（0000-7FFFはROM＝L1のROM/RAMモード設定のため書けない。
;      8000-FFFF側の、VRAM(F3C8-)ともスタック(F000から下方)とも
;      重ならない番地を選ぶ）----
VAR_ROW     EQU MM_VAR_ROW   ; 現在の行 (0-19)
VAR_COL     EQU MM_VAR_COL   ; 現在の桁 (0-79)
VAR_ROWBASE EQU MM_VAR_ROWBASE   ; 現在行のVRAM先頭番地（2バイト）

; ---------------------------------------------------------------------
; SCREEN_MAIN — 画面初期化 → 自作バナー → (試験用の埋め草) → Ok
; ---------------------------------------------------------------------
SCREEN_MAIN:
    ; B122: BASIC/ディスク共通のリセット初期化。通常の画面消去では書かない。
    LD A,0C9h
    LD (MM_GAME_WA_ED36),A
    CALL SQ_INIT
    ; l1-ipl.md 付録A: 起動時の最後の30h出力を写す。OUTは増やさない。
    LD A,0x23
    LD (MM_SCR_P30),A
    XOR A
    LD (SAVE_CAPTURE_ACTIVE),A
    LD (SAVE_DONE_FLAG),A
    LD (VAR_ROW),A
    LD (VAR_COL),A
    LD (SCR_MODE),A             ; 起動直後は白黒モード（l4-program.md 5.4.5）
    LD HL,TEXT_BASE
    LD (VAR_ROWBASE),HL
    LD HL,((ROWS-2)<<8)|COLS    ; 起動時の桁数80・最終使用行18（WIDTHの状態）
    LD (SCR_COLS),HL
    LD HL,25<<8                 ; 窓は全画面（開始行0・行数25。l4-program.md 5.4.6）
    LD (SCR_WTOP),HL
    LD A,28                     ; コンマ欄閾値56÷2・COLOR値0。31hの写しは起動時の出力で設定済み。
    LD (SCR_ZT),A
    CALL CLEAR_SCREEN
    CALL KEY_INIT           ; keyboard.asm — KEY_OLDを初期化（M7段階2b）
    CALL PROGRAM_INIT       ; l4_basic/program.asm — プログラム領域を
                             ; 空にする（M7段階5a、未初期化のまま読まない）

; 起動用セクタの受け渡し（l3-boot-sector.md）を組むビルドでは、build_main_rom.py が
; この直前に RET を差し込み、バナーとOkを受け渡しの後（BOOT_SECTOR_BASIC）で出す。
SCREEN_BANNER:
    LD HL,BANNER_TXT
    CALL PRINT_STR
    CALL NEWLINE
    LD HL,BANNER_TXT2
    CALL PRINT_STR
    CALL NEWLINE
    LD HL,BANNER_TXT3
    CALL PRINT_STR
    CALL NEWLINE
    LD HL,(MM_FREE_TOP)
    LD DE,(MM_HEAP_END)
    OR A
    SBC HL,DE
    CALL PRINT_UDEC
    LD HL,BANNER_FREE
    CALL PRINT_STR
    CALL NEWLINE

    LD A,EXTRA_LINES
    OR A
    JR Z,_sm_no_extra
    LD B,EXTRA_LINES
_sm_extra_loop:
    PUSH BC
    LD HL,FILLER_TXT
    CALL PRINT_STR
    CALL NEWLINE
    POP BC
    DJNZ _sm_extra_loop
_sm_no_extra:

    LD HL,OK_TXT
    CALL PRINT_STR
    CALL NEWLINE
    RET

; ---------------------------------------------------------------------
; CLEAR_SCREEN — 起動時の全20行を空白＋既定の属性で埋める
; ---------------------------------------------------------------------
CLEAR_SCREEN:
    LD B,ROWS
    LD HL,TEXT_BASE
    JP CLEAR_N_ROWS

; ---------------------------------------------------------------------
; CLEAR_N_ROWS — HL=先頭VRAM番地、B=消す行数。空白＋既定の属性で埋める
;   (CLEAR_SCREENの本体を切り出した共通部、M7段階5c-2a追記)。
;   WIDTH（l4-program.md 5.6.4）の3000バイト全体の消去（B=25）もここを使う。
; ---------------------------------------------------------------------
CLEAR_N_ROWS:
_cn_loop:
    PUSH BC
    CALL CLEAR_ROW
    POP BC
    DJNZ _cn_loop
    RET

; ---------------------------------------------------------------------
; CLEAR_ROW — HL=行の先頭。文字域80バイトを空白、属性域を既定の20組
;   (位置0x80,値0x00。l3-main.md 第14節・l4-program.md 5.6.2)にして、
;   HLは次の行の先頭（120バイト先）になる。破壊: AF,BC,HL。
;   既定の属性は40バイトの表でなく同じ値の繰り返しとして書く（mainの空き節約）。
; ---------------------------------------------------------------------
CLEAR_ROW:
    LD B,COLS
    LD A,020h
_cr_txt:
    LD (HL),A
    INC HL
    DJNZ _cr_txt
    LD A,(SCR_MODE)             ; 既定の属性値: 白黒 0x00、カラー 0xE8（l3-main.md 第14節）
    AND 1
    JR Z,_cr_mono
    LD A,0E8h
_cr_mono:
    LD C,A
    LD B,ATTR_BYTES/2
_cr_attr:
    LD (HL),080h
    INC HL
    LD (HL),C
    INC HL
    DJNZ _cr_attr
    RET

; ---------------------------------------------------------------------
; CLS_SCREEN — M7段階5c-2a: `CLS`文の本体(docs/spec/l4-program.md
;   第5.1節)。ファンクションキー表示行（最下行、予約行）を除く
;   窓の行（SCR_WTOP〜SCR_MAXROW。窓なしなら0〜SCR_MAXROW）だけを空白＋既定の属性で埋め、
;   カーソルを (窓の上端, 桁0) へ戻す(第5.1節F1「消した後に残るのはOk相当の行と
;   ファンクションキー表示の行だけ」、5.4.6 (2)「cls 後のカーソルは (窓の上端, 桁0)」)。
;   本体はバンク0 wb_cls（mainの空きを作るため）。
; ---------------------------------------------------------------------
; (build_main_rom.pyの故障注入FAULT_OLD/NEWは、SCREEN_MAINの
;  "LD HL,TEXT_BASE"直後に"LD (VAR_ROWBASE),HL"が続く2行を対象に一意に
;  検索するため、この並びを他に作らない。)
CLS_SCREEN:
    LD HL,07A48h                ; バンク0 wb_cls（widthbeep.asm）: 窓の行（開始行〜窓の下端）を消し、カーソルを (窓の上端, 0) へ
    XOR A
    JP EXT_BANK_CALL

; LOCATE（第5.2節）の本体と COLOR（第5.4節）の本体は拡張ROMバンク0
; （src/l4_basic/widthbeep.asm の wb_locate・wb_color）へ移した。
; 呼び出しは run.asm の LOCATE_STMT・COLOR_STMT。

; ---------------------------------------------------------------------
; CELL_PTR — A=桁(0始まり)。HL=現在行のその桁の文字のVRAM番地
;   (80桁は ROWBASE+桁、40桁は ROWBASE+2×桁。l4-program.md 5.6.1)。
;   破壊: AF,DE,HL。BCは保つ。
; ---------------------------------------------------------------------
CELL_PTR:
    LD HL,(VAR_ROWBASE)
    LD E,A
    LD D,0
    ADD HL,DE
    LD A,(SCR_COLS)
    CP COLS
    RET Z
    ADD HL,DE
    RET

; ---------------------------------------------------------------------
; PRINT_STR — HL=0終端文字列の先頭。1文字ずつ PRINT_CHAR へ渡す
; ---------------------------------------------------------------------
PRINT_STR:
_ps_loop:
    LD A,(HL)
    OR A
    RET Z
    PUSH HL
    CALL PRINT_CHAR
    POP HL
    INC HL
    JR _ps_loop

; ---------------------------------------------------------------------
; PRINT_CHAR — A=文字コード。現在のカーソル位置に書き、桁を進める。
; 桁が COLS を超えたら NEWLINE を呼ぶ（自動折り返し）。
; ---------------------------------------------------------------------
PRINT_CHAR:
    PUSH AF
    LD A,(MM_SQ_OUTPUT)
    OR A
    JR Z,_sq_pc_screen
    POP AF
    JP SQ_CHAR
_sq_pc_screen:
    POP AF
    PUSH AF
    LD A,(SAVE_CAPTURE_ACTIVE)
    OR A
    JR Z,_pc_no_capture
    POP AF
    JP SAVE_CAPTURE_CHAR
_pc_no_capture:
    POP AF
    CP 7                        ; 第4.22節: BEL(CHR$(7))は表示せず BEEP と同じ音だけ鳴らす
    JR Z,_pc_bell
    PUSH AF
    LD A,(VAR_COL)
    CALL CELL_PTR
    POP AF
    LD (HL),A
    LD A,(SCR_MODE)             ; カラーモードは既定の値が 0xE8 で、色0も組を書くので常に呼ぶ（5.4.5）
    AND 1
    JR NZ,_pc_attr
    LD A,(SCR_ZT)               ; l4-program.md 5.4・5.6.2: 印字したセルの色を属性域の組へ反映する。
    AND 0E0h                    ; 白黒の色0で行に組が無い（組0の位置が0x80）ときは何も書かないので呼ばない
    JR NZ,_pc_attr
    LD HL,(VAR_ROWBASE)
    LD DE,COLS
    ADD HL,DE
    BIT 7,(HL)
    JR NZ,_pc_adv
_pc_attr:
    PUSH BC
    LD HL,07A54h                ; バンク0 wb_attr（widthbeep.asm）
    XOR A
    CALL EXT_BANK_CALL
    POP BC
_pc_adv:
    LD A,(VAR_COL)
    INC A
    LD (VAR_COL),A
    LD E,A
    LD A,(SCR_COLS)
    CP E                        ; 桁が現在の桁数に達したら自動折り返し
    RET NZ
    JP NEWLINE
_pc_bell:
    PUSH BC                     ; 呼び出し元(文字列の出力ループ)がBCを使う
    CALL BEEP_BELL
    POP BC
    RET

; ---------------------------------------------------------------------
; NEWLINE — 桁=0、行を1つ進める。最終「使用可能」行を超えたら SCROLL する
; （l3-main.md 第5節：VRAMの書き写し）。最下行(row0=ROWS-1)は第15節
; （fkey_row_reserved）によりファンクションキー表示用に予約し、
; カーソル・スクロールの対象から外す（対象はrow0=0〜USABLE_ROWS-1）。
; ---------------------------------------------------------------------
NEWLINE:
    LD A,(MM_SQ_OUTPUT)
    OR A
    JP NZ,SQ_NEWLINE
    LD A,(SAVE_CAPTURE_ACTIVE)
    OR A
    JP NZ,SAVE_CAPTURE_NEWLINE
    XOR A
    LD (VAR_COL),A
    LD A,(SCR_MAXROW)
    INC A                       ; 使用行数
    LD E,A
    LD A,(VAR_ROW)
    INC A
    CP E
    JR C,_nl_no_scroll
    JP SCROLL                   ; 窓の下端以降（窓の下の行を含む）からは窓がスクロールし、カーソルは動かない（l4-program.md 5.4.6 (2)）
_nl_no_scroll:
    LD (VAR_ROW),A
    LD HL,(VAR_ROWBASE)
    LD DE,STRIDE
    ADD HL,DE
    LD (VAR_ROWBASE),HL
    RET

; ---------------------------------------------------------------------
; SCROLL — VRAMを1行ぶん書き写す（l3-main.md 第5節）。
; 窓（SCR_WTOP〜SCR_MAXROW。窓なしでファンクションキー表示ありなら 0〜行数-2）の行だけを
; 1行上へ書き写し（120*(下端-上端)バイトの連続コピー）、窓の下端の行を空白＋既定属性で
; 埋め直す。窓の外の行（ファンクションキー表示の予約行を含む）は触らない
; （l4-program.md 5.4.6 (2)・第15節）。コピーはバンク0 wb_scroll が行い、
; 消すべき行（窓の下端の行）の先頭番地をHLで返す。
; ---------------------------------------------------------------------
SCROLL:
    LD HL,07A44h                ; バンク0 wb_scroll（widthbeep.asm）
    XOR A
    CALL EXT_BANK_CALL
    JP CLEAR_ROW

; ---------------------------------------------------------------------
; データ
; ---------------------------------------------------------------------
KEY_CLEAR_ROW:
    PUSH HL
    LD B,80
ky_clear:
    LD (HL),32
    INC HL
    DJNZ ky_clear
    LD A,(MM_SCR_MODE)
    AND 1
    JR Z,ky_attr_default
    LD A,0E8h
ky_attr_default:
    LD C,A
    LD B,20
ky_clear_attr:
    LD (HL),080h
    INC HL
    LD (HL),C
    INC HL
    DJNZ ky_clear_attr
    POP DE
    LD A,(MM_SCR_MODE)
    BIT 1,A
    RET NZ
    BIT 0,A
    RET NZ                     ; カラーの反転は未確定
    PUSH DE
    LD HL,80
    ADD HL,DE
    EX DE,HL
    LD A,(MM_SCR_COLS)
    CP 80
    LD A,5
    JR Z,ky_attr_start
    LD A,3
ky_attr_start:
    LD B,5
ky_attr_loop:
    LD (DE),A
    INC DE
    LD C,A
    XOR A
    LD (DE),A
    INC DE
    LD A,C
    ADD A,12
    LD (DE),A
    INC DE
    LD A,4
    LD (DE),A
    INC DE
    LD A,C
    ADD A,14
    DJNZ ky_attr_loop
    POP DE
    RET

BANNER_TXT:
    DB "PC88Behavior Compatible ROM  @BUILD_DATE@ (@BUILD_REV@)",0
BANNER_TXT2:
    DB "Copyright (C) 2026 URARA-works",0
BANNER_TXT3:
    DB "Welcome back to the 80s!",0
BANNER_FREE:
    DB " bytes available",0
FILLER_TXT:
    DB "----FILLER----",0
OK_TXT:
    DB "Ok",0

; 既定の属性域（40バイト＝2バイト1組×20組、(位置0x80,値0x00)×20組。l3-main.md 第14節
; nonzero_pattern）は CLEAR_ROW が同じ値の繰り返しとして書く（旧DEFAULT_ATTR表は廃止）。
; 起動直後は白黒（第11節）。カラーの既定(0x80,0xE8)×20組は SCR_MODE のbit0が立っているとき CLEAR_ROW が書く。
