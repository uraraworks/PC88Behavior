#!/usr/bin/env bash
# 自作ROMとRAM上の自作コードのみを実行する。
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
CORE="${Q88_BOOT_READ_CORE:-$(ls "$REPO"/../vendor/quasi88-libretro/quasi88_libretro.* 2>/dev/null | head -1)}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/boot-read.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
make -s -C "$REPO/tools/harness/frontend"
python3 "$REPO/tools/harness/make_boundary_rom.py" "$WORK/rom" >/dev/null
python3 - "$WORK/rom/N88.ROM" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1]); rom = bytearray(p.read_bytes())
# ROM が自作コードを C000 へコピーし、範囲外で A900 を読む。
code = bytes.fromhex('3E A5 32 00 A8 3A 00 A8 3A 00 A8 3A 00 A9 18 FE')
boot = bytes.fromhex('31 00 B0 21 00 03 11 00 C0 01') + bytes([len(code),0]) + bytes.fromhex('ED B0 3A 00 A9 C3 00 C0')
rom[0x100:0x100+len(boot)] = boot
rom[0x300:0x300+len(code)] = code
p.write_bytes(rom)
PY
run() {
  local tag="$1"; shift
  "$REPO/tools/harness/frontend/q88measure" --core "$CORE" --rom-dir "$WORK/rom" --frames 30 --out "$WORK/$tag.trace" "$@" >"$WORK/$tag.out" 2>"$WORK/$tag.err"
}
run off
run on --boot-code-ram-read-log "$WORK/on.log" --boot-code-pc-range C000-C00A
run default --boot-code-ram-read-log "$WORK/default.log"
Q88H_BOOT_READ_FAULT=1 run fault --boot-code-ram-read-log "$WORK/fault.log" --boot-code-pc-range C000-C00A
cmp "$WORK/off.trace" "$WORK/on.trace"
cmp "$WORK/off.trace" "$WORK/default.trace"
test ! -e "$WORK/off.log"
python3 - "$WORK" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
def read(name):
    s = (p/name).read_text()
    lines = s.splitlines()
    assert all(re.fullmatch(r'[0-9A-F]{4} [1-9][0-9]* [1-9][0-9]*', line) for line in lines), lines
    rows = [line.split() for line in lines]
    assert [r[0] for r in rows] == sorted({r[0] for r in rows})
    assert 'A5' not in s
    return {a:(int(n),int(seq)) for a,n,seq in rows}
expected = {'A800': (2, 1)}
assert read('on.log') == expected
assert read('default.log')['A800'] == (2,1)
assert read('default.log')['A900'] == (1,3)
assert read('fault.log') != expected
print('boot code RAM read 自己検査 PASS')
PY
