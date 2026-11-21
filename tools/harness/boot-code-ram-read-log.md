# 起動コードの main RAM 読み出し記録

パッチ0031適用コアで `q88measure ... --boot-code-ram-read-log FILE` を指定する。
対象命令のPCは既定で `C000-FFFF`、`--boot-code-pc-range C000-DFFF` で変更できる（両端を含む）。命令取得・即値取得と main RAM 以外を除く。記録は番地昇順の `ADDR COUNT FIRST_SEQ` で、通番は対象の読みから1起点。値は記録しない。64ビットのカウンタが飽和した場合はコメント行で示す。指定しなければ無効。

自作ROMによる検査は `tools/boot_code_ram_read_log_selftest.sh`。事前にパッチ0031適用済みのハーネスが必要。
