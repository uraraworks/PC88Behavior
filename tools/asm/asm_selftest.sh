#!/usr/bin/env bash
# tools/asm/asm_selftest.sh — M7段階0（後半）の自己検査。
#
# docs/notes/l4-design.md 段階0:
#   既存2生成器（make_ipl_rom.py / make_subrom.py）が --emit-asm で
#   書き出した .asm を tools/asm/z80text.py で組み直し、生成器自身が
#   出したROMバイトと一致することを確かめる。既存2生成器がオラクル
#   （正解役）になる。
#
# 検査項目:
#   1. 生成器の既定出力（sha256）が、この検査を追加する前の値から
#      変わっていないこと（--emit-asm系オプションはバイト出力に無関係）。
#   2. 各生成器が出す全ROMについて、.asm経由の再組み立てがバイト一致。
#      make_ipl_rom.py は N88.ROM と DISK.ROM の2つ、make_subrom.py は
#      DISK.ROM 1つ。
#   3. 陽性対照（故障注入）: 書き出した.asmを1か所だけ機械的に壊すと
#      不一致（またはアセンブル自体の失敗）を検出できること。
#
# 使い方: tools/asm/asm_selftest.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO"

# main専用: sub生成器・git履歴を読まず、IPLの再組立てと命令単体を検査する。
if [[ "${1:-}" == --main-only ]]; then
    python3 tools/asm/asm_main_only_selftest.py || exit 1
    exec python3 tools/asm/z80text_selftest.py
fi

fail=0
ok()  { printf '  \033[32mOK\033[0m   %s\n' "$1"; }
ng()  { printf '  \033[31mNG\033[0m   %s\n' "$1"; fail=$((fail+1)); }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

Z80TEXT="tools/asm/z80text.py"

# ---- 既定出力の sha256（このアセンブラ機能を追加する前に実測して固定した値）----
# EXPECT_N88_SHAは、VSYNCハンドラのレジスタ非退避の潜在不具合を修正した
# 際(sub_vsync_handlerの冒頭・末尾にPUSH/POPを追加、docs/spec/
# ext-rom-bank.md開発時に発覚)に更新した。この検査自体が確かめたい
# 不変条件(「.asm経由の再組み立てがバイト一致」)はこの下の別の検査
# （sha256とは独立）が引き続き見ており、そちらは修正の前後とも通る。
# 2026-10-04 RAM 配置の段B（docs/notes/memory-map-redesign-plan.md）で、CPU スタックを
# 0xF000 から 0xF3C8 へ移したため再度更新した。旧値との差は N88.ROM の 3〜4 バイト目
# （LD SP の即値 00 F0 → C8 F3）の2バイトだけであることを cmp -l で確かめた。
# 途中リセット時のGVRAM消去を追加した現行IPLの出力。
EXPECT_N88_SHA="5d3b2a1dba8394ad7b1d966eb6acf1745c634715a6fb95143f6a317096b1be6e"
EXPECT_IPL_DISK_SHA="9c7e2a5d8c69b54d7bcc404c8e863e90f0ea2013f4273c9318c1343e5e9f6c5b"
# 2026-11-01 CI修復: 古いコミットの再ビルドではなく、現在の生成器を固定値で検査する。
# shallow checkout・ソース配布でも履歴なしで同じ検出力を持たせる。
# 旧値 d8b2e64bc27465f955fd308719228f21b06aa07fd780081a88124a52e6d76070
# は1.36a以前の出力。現行は1.36a〜c（LOAD/RUN/0x15を含む）と、
# 第232版の0x16連続書きと容量圧縮を含む。履歴の凍結値は別の検査で維持する。
# 第233版: 0x0Eの指定番地読みを反映（履歴の凍結値は変更しない）。
# sub-rom-entry第1版の固定配置版。以前の凍結値は下で旧生成器と照合する。
FROZEN_SUBROM_COMMIT=97430aa
FROZEN_SUBROM_DISK_SHA="6723a104a4f47e0aa6398f528ef3b124c11c99ad83e69c050ad984525bcb93ba"
# sub-rom-entry第5版: 0263/07D6/048F、共通化と固定入口間の空白利用を反映。
# 第6版（216c2bf）: FDC結果取得と4バイト受信の公開入口を反映。
# 第7版以降の本番変更: 92b6dae (ATN打切り)、e4271cd (圧縮)、
# 3f3e8bf (公開入口追加)、aacd8c4 (入口SP初期化)、ea24c9a (作業域移動)。
EXPECT_SUBROM_DISK_SHA="2b981bf19e337d3ee9f6e9e7cb451ce721e398651512542f6b98c80635cee448"

sha256_of() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        sha256sum "$1" | awk '{print $1}'
    fi
}

# 凍結時と現在の比較を分け、両方の固定値を検査する。
FROZEN_SUB="$WORK/frozen-sub"
mkdir -p "$FROZEN_SUB"
if git -C "$REPO" show "$FROZEN_SUBROM_COMMIT:src/l3_service/make_subrom.py" > "$FROZEN_SUB/make_subrom.py" \
    && python3 "$FROZEN_SUB/make_subrom.py" "$FROZEN_SUB/out" > "$WORK/frozen-sub.log" 2>&1 \
    && [ "$(sha256_of "$FROZEN_SUB/out/DISK.ROM")" = "$FROZEN_SUBROM_DISK_SHA" ]; then
    ok "凍結時のsub生成器と凍結SHA-256が一致"
else
    ng "凍結時のsub生成器または凍結SHA-256が不一致"
fi

# --------------------------------------------------------------------------
# 1. make_ipl_rom.py: N88.ROM / DISK.ROM
# --------------------------------------------------------------------------
IPL_OUT="$WORK/ipl_out"
IPL_ASM="$WORK/ipl_asm"
mkdir -p "$IPL_OUT"
if ! python3 src/l1_ipl/make_ipl_rom.py "$IPL_OUT" --emit-asm-dir "$IPL_ASM" \
        > "$WORK/ipl_build.log" 2>&1; then
    ng "make_ipl_rom.py の実行に失敗した"
    tail -20 "$WORK/ipl_build.log"
else
    ok "make_ipl_rom.py 実行成功（N88.ROM / DISK.ROM / --emit-asm-dir）"
fi

# N88.asm の内訳（命令文/data/raw）。生成器が STATS 行を標準出力に出す
# （tools/asm/asm_emit.py の count_kinds()。M7段階0後半）。
ipl_stats_line="$(grep '^STATS N88 ' "$WORK/ipl_build.log" || true)"
echo "  内訳   $ipl_stats_line"
ipl_raw="$(printf '%s' "$ipl_stats_line" | sed -n 's/.*raw=\([0-9]*\).*/\1/p')"
if [ "$ipl_raw" = "0" ]; then
    ok "N88.asm: コード中の生db 0件"
else
    ng "N88.asm: コード中に生db が $ipl_raw 件残っている（命令メソッド化されていない直書き）"
fi

n88_sha="$(sha256_of "$IPL_OUT/N88.ROM")"
if [ "$n88_sha" = "$EXPECT_N88_SHA" ]; then
    ok "N88.ROM の sha256 が変更前と一致"
else
    ng "N88.ROM の sha256 が変わった: $n88_sha (期待 $EXPECT_N88_SHA)"
fi

ipl_disk_sha="$(sha256_of "$IPL_OUT/DISK.ROM")"
if [ "$ipl_disk_sha" = "$EXPECT_IPL_DISK_SHA" ]; then
    ok "make_ipl_rom.py の DISK.ROM の sha256 が変更前と一致"
else
    ng "make_ipl_rom.py の DISK.ROM の sha256 が変わった: $ipl_disk_sha (期待 $EXPECT_IPL_DISK_SHA)"
fi

# N88.ROM: コード領域だけ.asmから再組み立てして比較する（末尾はFILLパディング）。
if python3 "$Z80TEXT" "$IPL_ASM/N88.asm" -o "$WORK/n88_reasm.bin" \
        > "$WORK/n88_reasm.log" 2>&1; then
    if python3 - "$IPL_OUT/N88.ROM" "$WORK/n88_reasm.bin" <<'PYEOF'
import sys
rom = open(sys.argv[1], "rb").read()
reasm = open(sys.argv[2], "rb").read()
ok = rom[:len(reasm)] == reasm and set(rom[len(reasm):]) <= {0}
sys.exit(0 if ok else 1)
PYEOF
    then
        ok "N88.ROM: .asm経由の再組み立てがバイト一致"
    else
        ng "N88.ROM: .asm経由の再組み立てがバイト不一致"
    fi
else
    ng "N88.asm の再アセンブルに失敗"
    tail -20 "$WORK/n88_reasm.log"
fi

# DISK.ROM（make_ipl_rom.py側）: build_disk()はAsmを使わないので全体一致で比較。
if python3 "$Z80TEXT" "$IPL_ASM/DISK.asm" -o "$WORK/ipl_disk_reasm.bin" \
        > "$WORK/ipl_disk_reasm.log" 2>&1; then
    if cmp -s "$IPL_OUT/DISK.ROM" "$WORK/ipl_disk_reasm.bin"; then
        ok "make_ipl_rom.py の DISK.ROM: .asm経由の再組み立てがバイト一致"
    else
        ng "make_ipl_rom.py の DISK.ROM: .asm経由の再組み立てがバイト不一致"
    fi
else
    ng "DISK.asm（ipl）の再アセンブルに失敗"
    tail -20 "$WORK/ipl_disk_reasm.log"
fi

# --------------------------------------------------------------------------
# 2. make_subrom.py: DISK.ROM
# --------------------------------------------------------------------------
SUB_OUT="$WORK/sub_out"
mkdir -p "$SUB_OUT"
SUB_ASM="$WORK/sub.asm"
if ! python3 src/l3_service/make_subrom.py "$SUB_OUT" --emit-asm "$SUB_ASM" \
        > "$WORK/sub_build.log" 2>&1; then
    ng "make_subrom.py の実行に失敗した"
    tail -20 "$WORK/sub_build.log"
else
    ok "make_subrom.py 実行成功（DISK.ROM / --emit-asm）"
fi

# sub.asm の内訳（命令文/data/raw）。
sub_stats_line="$(grep '^STATS DISK ' "$WORK/sub_build.log" || true)"
echo "  内訳   $sub_stats_line"
sub_raw="$(printf '%s' "$sub_stats_line" | sed -n 's/.*raw=\([0-9]*\).*/\1/p')"
if [ "$sub_raw" = "0" ]; then
    ok "sub.asm: コード中の生db 0件"
else
    ng "sub.asm: コード中に生db が $sub_raw 件残っている（命令メソッド化されていない直書き）"
fi

sub_sha="$(sha256_of "$SUB_OUT/DISK.ROM")"
if [ "$sub_sha" = "$EXPECT_SUBROM_DISK_SHA" ]; then
    ok "make_subrom.py の DISK.ROM の sha256 が変更前と一致"
else
    ng "make_subrom.py の DISK.ROM の sha256 が変わった: $sub_sha (期待 $EXPECT_SUBROM_DISK_SHA)"
fi

if python3 "$Z80TEXT" "$SUB_ASM" -o "$WORK/sub_reasm.bin" \
        > "$WORK/sub_reasm.log" 2>&1; then
    if python3 - "$SUB_OUT/DISK.ROM" "$WORK/sub_reasm.bin" <<'PYEOF'
import sys
rom = open(sys.argv[1], "rb").read()
reasm = open(sys.argv[2], "rb").read()
ok = rom[:len(reasm)] == reasm and set(rom[len(reasm):]) <= {0}
sys.exit(0 if ok else 1)
PYEOF
    then
        ok "make_subrom.py の DISK.ROM: .asm経由の再組み立てがバイト一致"
    else
        ng "make_subrom.py の DISK.ROM: .asm経由の再組み立てがバイト不一致"
    fi
else
    ng "sub.asm の再アセンブルに失敗"
    tail -20 "$WORK/sub_reasm.log"
fi

# --------------------------------------------------------------------------
# 3. 陽性対照（故障注入）: .asmを1か所だけ機械的に壊すと検出できるか
# --------------------------------------------------------------------------

# 3a. ある LD のオペランドを変える（N88.asm の LD SP 即値を正典の上端+1へ変える）。
BROKEN1="$WORK/n88_broken_ld.asm"
python3 - "$REPO/src" "$IPL_ASM/N88.asm" "$BROKEN1" <<'PYMAP'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import memmap
stack = memmap.addresses()['MM_STACK_TOP']
source = Path(sys.argv[2]).read_text()
old = f'LD SP,0x{stack:04X}'
assert source.count(old) == 1
Path(sys.argv[3]).write_text(source.replace(old, f'LD SP,0x{stack+1:04X}'))
PYMAP
if ! cmp -s "$IPL_ASM/N88.asm" "$BROKEN1"; then
    if python3 "$Z80TEXT" "$BROKEN1" -o "$WORK/broken1.bin" \
            > "$WORK/broken1.log" 2>&1; then
        broken_len=$(wc -c < "$WORK/broken1.bin")
        if cmp -s <(head -c "$broken_len" "$IPL_OUT/N88.ROM") "$WORK/broken1.bin"; then
            ng "陽性対照(LDオペランド破壊)を検出できなかった"
        else
            ok "陽性対照(LDオペランド破壊)を検出できた（バイト不一致）"
        fi
    else
        ok "陽性対照(LDオペランド破壊)を検出できた（アセンブル自体が失敗）"
    fi
else
    ng "陽性対照(LDオペランド破壊)の仕込みに失敗（対象行が無い）"
fi

# 3b. ある JR を JP に変える（N88.asm の "JR HALT_LOOP" を想定。
#     無ければ最初に見つかった JR 行を書き換える）。
BROKEN2="$WORK/n88_broken_jr.asm"
python3 - "$IPL_ASM/N88.asm" "$BROKEN2" <<'PYEOF'
import re
import sys
src, dst = sys.argv[1], sys.argv[2]
lines = open(src, encoding="utf-8").read().splitlines()
done = False
for i, line in enumerate(lines):
    m = re.match(r"^(\s*)JR\s+(\S+)\s*$", line)
    if m and not done:
        lines[i] = f"{m.group(1)}JP {m.group(2)}"
        done = True
        break
open(dst, "w", encoding="utf-8").write("\n".join(lines) + "\n")
sys.exit(0 if done else 1)
PYEOF
if [ $? -eq 0 ]; then
    if python3 "$Z80TEXT" "$BROKEN2" -o "$WORK/broken2.bin" \
            > "$WORK/broken2.log" 2>&1; then
        orig_len=$(wc -c < "$IPL_OUT/N88.ROM")
        broken_len=$(wc -c < "$WORK/broken2.bin")
        if [ "$broken_len" != "$orig_len" ] || ! cmp -s "$IPL_OUT/N88.ROM" "$WORK/broken2.bin"; then
            ok "陽性対照(JR→JP破壊)を検出できた（バイト不一致/長さ変化）"
        else
            ng "陽性対照(JR→JP破壊)を検出できなかった"
        fi
    else
        ok "陽性対照(JR→JP破壊)を検出できた（アセンブル自体が失敗）"
    fi
else
    ng "陽性対照(JR→JP破壊)の仕込みに失敗（JR行が見つからない）"
fi

# --------------------------------------------------------------------------
# 4. 陽性対照（生db検出）: PC88_ASM_INJECT_RAW_DB=1 で生成器の一部の
#    呼び出しを命令メソッド経由から db() 直呼びへ切り替える
#    （バイト列は変えない）。「コード中の生db 0件」検査自体が
#    検出できることを確かめる。
# --------------------------------------------------------------------------
IPL_INJECT_OUT="$WORK/ipl_inject_out"
IPL_INJECT_ASM="$WORK/ipl_inject_asm"
mkdir -p "$IPL_INJECT_OUT"
if PC88_ASM_INJECT_RAW_DB=1 python3 src/l1_ipl/make_ipl_rom.py "$IPL_INJECT_OUT" \
        --emit-asm-dir "$IPL_INJECT_ASM" > "$WORK/ipl_inject.log" 2>&1; then
    inject_ipl_raw="$(sed -n 's/.*raw=\([0-9]*\).*/\1/p' "$WORK/ipl_inject.log")"
    if [ -n "$inject_ipl_raw" ] && [ "$inject_ipl_raw" -gt 0 ]; then
        ok "陽性対照(N88: PC88_ASM_INJECT_RAW_DB=1)を検出できた（raw=${inject_ipl_raw})"
    else
        ng "陽性対照(N88: PC88_ASM_INJECT_RAW_DB=1)を検出できなかった（raw=${inject_ipl_raw})"
    fi
    if cmp -s "$IPL_OUT/N88.ROM" "$IPL_INJECT_OUT/N88.ROM"; then
        ok "陽性対照(N88)はROMバイトを変えていない"
    else
        ng "陽性対照(N88)がROMバイトまで変えてしまった（注入方法が不適切）"
    fi
else
    ng "陽性対照(N88)用のmake_ipl_rom.py実行に失敗した"
    tail -20 "$WORK/ipl_inject.log"
fi

SUB_INJECT_OUT="$WORK/sub_inject_out"
SUB_INJECT_ASM="$WORK/sub_inject.asm"
mkdir -p "$SUB_INJECT_OUT"
# 陽性対照だけ旧run継続を注入して空きを作り、raw検出自体は維持する。
if PC88_BULK_READ_INTERVENTION_LIMIT=3 PC88_ASM_INJECT_RAW_DB=1 python3 src/l3_service/make_subrom.py "$SUB_INJECT_OUT" \
        --probe-site general_read_request --probe-mode clear --break-run-continuation \
        --emit-asm "$SUB_INJECT_ASM" > "$WORK/sub_inject.log" 2>&1; then
    inject_sub_raw="$(sed -n 's/.*raw=\([0-9]*\).*/\1/p' "$WORK/sub_inject.log")"
    if [ -n "$inject_sub_raw" ] && [ "$inject_sub_raw" -gt 0 ]; then
        ok "陽性対照(sub: PC88_ASM_INJECT_RAW_DB=1 + probe)を検出できた（raw=${inject_sub_raw})"
    else
        ng "陽性対照(sub: PC88_ASM_INJECT_RAW_DB=1 + probe)を検出できなかった（raw=${inject_sub_raw})"
    fi
else
    ng "陽性対照(sub)用のmake_subrom.py実行に失敗した"
    tail -20 "$WORK/sub_inject.log"
fi

# --------------------------------------------------------------------------
# 5. 単独実行（tools/asm/ を伴わない）: 生成器ファイル自身の方針
#    （冒頭docstring）は「外部依存ゼロで、第三者が
#    `python3 make_ipl_rom.py/make_subrom.py <出力先>` だけで同じROMを
#    再生成できる」こと。生成器ファイル（IPLはRAM正典memmap.pyも）を一時ディレクトリへコピー
#    （tools/asm が無い状態）して実行し、
#      ①既定実行が rc=0 で通る
#      ②出力ROMのsha256が上のEXPECT_*と一致（バイト不変）
#      ③単独コピーで --emit-asm(-dir) を付けると rc≠0
#    を確かめる。さらに陽性対照として、asm_emit の import を
#    無条件（try/except無し）に機械的に戻したコピーが①で落ちる
#    （＝この検査自体に検出力がある）ことを確かめる。
#    ここで見つかった実例: ccc44e2/1d376af でtools/asm/asm_emit.pyを
#    無条件importしていたため、生成器を単独コピーして実行すると
#    ImportErrorで落ちていた（early_response_rom_selftest.shのNGで発覚）。
# --------------------------------------------------------------------------

# asm_emit の import を try/except から無条件importへ機械的に戻す
# （M7段階0の元の不具合を再現する陽性対照専用。tools/asm/asm_emit.py
# 自体は書き換えない——生成器ファイルのコピーだけを書き換える）。
revert_to_unconditional_import() {
    python3 - "$1" <<'PYEOF'
import sys
path = sys.argv[1]
lines = open(path, encoding="utf-8").read().splitlines(keepends=True)
try_idx = next(i for i, l in enumerate(lines) if l.strip() == "try:")
import_lines = []
i = try_idx + 1
while True:
    l = lines[i]
    import_lines.append(l[4:] if l.startswith("    ") else l)
    if "_ASM_EMIT_AVAILABLE = True" in l:
        i += 1
        break
    i += 1
except_idx = next(j for j in range(i, len(lines))
                   if lines[j].strip().startswith("except ImportError"))
j = except_idx + 1
while j < len(lines):
    l = lines[j]
    if l.strip() == "" or l.startswith(" ") or l.startswith("\t"):
        j += 1
        continue
    break
new_lines = lines[:try_idx] + import_lines[:-1] + lines[j:]
open(path, "w", encoding="utf-8").write("".join(new_lines))
PYEOF
}

STANDALONE_IPL="$WORK/standalone_ipl"
STANDALONE_SUB="$WORK/standalone_sub"
mkdir -p "$STANDALONE_IPL" "$STANDALONE_SUB"
cp src/l1_ipl/make_ipl_rom.py "$STANDALONE_IPL/make_ipl_rom.py"
cp src/memmap.py "$STANDALONE_IPL/memmap.py"
cp src/l3_service/make_subrom.py "$STANDALONE_SUB/make_subrom.py"

# 5a. 単独コピー・既定実行（tools/asmは同梱していない）
if ( cd "$STANDALONE_IPL" && python3 make_ipl_rom.py out ) \
        > "$WORK/standalone_ipl.log" 2>&1; then
    ok "make_ipl_rom.py 単独コピーの既定実行が rc=0"
else
    ng "make_ipl_rom.py 単独コピーの既定実行が失敗した"
    tail -20 "$WORK/standalone_ipl.log"
fi
standalone_n88_sha="$(sha256_of "$STANDALONE_IPL/out/N88.ROM" 2>/dev/null || true)"
if [ "$standalone_n88_sha" = "$EXPECT_N88_SHA" ]; then
    ok "単独コピーのN88.ROMのsha256が変更前と一致"
else
    ng "単独コピーのN88.ROMのsha256が不一致: $standalone_n88_sha (期待 $EXPECT_N88_SHA)"
fi
standalone_ipl_disk_sha="$(sha256_of "$STANDALONE_IPL/out/DISK.ROM" 2>/dev/null || true)"
if [ "$standalone_ipl_disk_sha" = "$EXPECT_IPL_DISK_SHA" ]; then
    ok "単独コピー(make_ipl_rom.py)のDISK.ROMのsha256が変更前と一致"
else
    ng "単独コピー(make_ipl_rom.py)のDISK.ROMのsha256が不一致: $standalone_ipl_disk_sha (期待 $EXPECT_IPL_DISK_SHA)"
fi

if ( cd "$STANDALONE_SUB" && python3 make_subrom.py out ) \
        > "$WORK/standalone_sub.log" 2>&1; then
    ok "make_subrom.py 単独コピーの既定実行が rc=0"
else
    ng "make_subrom.py 単独コピーの既定実行が失敗した"
    tail -20 "$WORK/standalone_sub.log"
fi
# 現在の単独コピーにも同じ凍結値を要求し、依存の有無によるバイト差を検出する。
standalone_sub_sha="$(sha256_of "$STANDALONE_SUB/out/DISK.ROM" 2>/dev/null || true)"
if [ "$standalone_sub_sha" = "$EXPECT_SUBROM_DISK_SHA" ]; then
    ok "単独コピー(make_subrom.py)のDISK.ROMのsha256が変更前と一致"
else
    ng "単独コピー(make_subrom.py)のDISK.ROMのsha256が不一致: $standalone_sub_sha (期待 $EXPECT_SUBROM_DISK_SHA)"
fi

# 5b. 単独コピーで --emit-asm(-dir) を付けると rc≠0（分かりやすいエラーで終了）
if ( cd "$STANDALONE_IPL" && python3 make_ipl_rom.py out2 --emit-asm-dir asmout ) \
        > "$WORK/standalone_ipl_emit.log" 2>&1; then
    ng "make_ipl_rom.py 単独コピー+--emit-asm-dir が rc=0 になってしまった（本来rc≠0）"
else
    ok "make_ipl_rom.py 単独コピー+--emit-asm-dir が rc≠0（想定どおり）"
fi
if ( cd "$STANDALONE_SUB" && python3 make_subrom.py out2 --emit-asm x.asm ) \
        > "$WORK/standalone_sub_emit.log" 2>&1; then
    ng "make_subrom.py 単独コピー+--emit-asm が rc=0 になってしまった（本来rc≠0）"
else
    ok "make_subrom.py 単独コピー+--emit-asm が rc≠0（想定どおり）"
fi

# 5c. 陽性対照: asm_emit importを無条件に戻したコピーは、単独実行(tools/asm無し)
# だとImportErrorで落ちる（＝5aの検査自体に検出力がある）ことを確かめる。
STANDALONE_IPL_BROKEN="$WORK/standalone_ipl_broken"
STANDALONE_SUB_BROKEN="$WORK/standalone_sub_broken"
mkdir -p "$STANDALONE_IPL_BROKEN" "$STANDALONE_SUB_BROKEN"
cp src/l1_ipl/make_ipl_rom.py "$STANDALONE_IPL_BROKEN/make_ipl_rom.py"
cp src/memmap.py "$STANDALONE_IPL_BROKEN/memmap.py"
cp src/l3_service/make_subrom.py "$STANDALONE_SUB_BROKEN/make_subrom.py"
revert_to_unconditional_import "$STANDALONE_IPL_BROKEN/make_ipl_rom.py"
revert_to_unconditional_import "$STANDALONE_SUB_BROKEN/make_subrom.py"

if ( cd "$STANDALONE_IPL_BROKEN" && python3 make_ipl_rom.py out ) \
        > "$WORK/standalone_ipl_broken.log" 2>&1; then
    ng "陽性対照(N88: 無条件import復元)を検出できなかった（単独実行が通ってしまった）"
else
    ok "陽性対照(N88: 無条件import復元)を検出できた（単独実行がImportErrorで失敗）"
fi
if ( cd "$STANDALONE_SUB_BROKEN" && python3 make_subrom.py out ) \
        > "$WORK/standalone_sub_broken.log" 2>&1; then
    ng "陽性対照(sub: 無条件import復元)を検出できなかった（単独実行が通ってしまった）"
else
    ok "陽性対照(sub: 無条件import復元)を検出できた（単独実行がImportErrorで失敗）"
fi

echo
if [ "$fail" -eq 0 ]; then
    echo "全項目 OK"
else
    echo "NG: $fail 件"
fi
exit "$fail"
