#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python3 tools/main_rom_entries_selftest.py
