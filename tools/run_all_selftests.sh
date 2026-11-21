#!/usr/bin/env bash
# tools/run_all_selftests.sh — selftest群を LC_ALL=C と LC_ALL=ja_JP.UTF-8 の
# 両方で実行し、(a) 両ロケールで結果が一致するか、(b) 結果が「宣言した
# 期待rc」と一致するか、を別々に判定する。
#
# 背景: UTF-8ロケールのbashは識別子をマルチバイト単位で解釈するため、
# シェルスクリプト中の「$var（」のような書き方は、Cロケールでは正しく
# 動いてもUTF-8ロケールでは変数名を吸い込んで壊れる(docs/notes/参照)。
#
# 過去の欠陥（2026-08-11 修正）: 以前のこのスクリプトは「両ロケールで
# rc が一致するか」しか見ておらず、「一致した rc が成功(0)かどうか」を
# 見ていなかった。そのため tools/check_cleanroom.sh が両ロケールで
# rc=1（NG）のまま "OK(両方rc=1)" と表示し、ラッパ全体も rc=0 で完走した。
# 結果、check_cleanroom.sh が NG のまま commit 85374ba が push された
# (docs/notes/locale-utf8-var-expansion-2026-08-11.md に詳細)。
#
# 今回の設計: スクリプトごとに「期待する終了コード」を宣言する。
#   - 通常のスクリプトは期待rc=0（失敗したら即NG）。
#   - tools/verify_l3.sh は長らく既知の未達成（L3不適合）で期待rc=1 と
#     宣言していたが、2026-08-18（m7ar）に rc=0 へ変えた。唯一のNGだった
#     「ディスク無しのネガティブコントロール（5.2条件4）」は、実は
#     **この自己検証層では判定できない**条件だったことが2×2の実測で
#     分かったため（数えていたのは試験用mainドライバの性質で、同じ
#     ドライバでは公式サブROMも20万件規模を出す）。判定は
#     tools/conform_l3.sh の「適合条件4のネガティブコントロール」へ
#     移した（公式main + 自作サブROM、陽性対照つき）。**条件を消したの
#     ではなく、判定できる層へ移した**。根拠は
#     docs/notes/m7ar-negative-control-attribution.md。
#
# 失敗の条件（どちらか一方でも該当したら該当スクリプトはNG、ラッパはrc=1）:
#   1. C ロケールと UTF-8 ロケールで rc が異なる（ロケール不一致）
#   2. rc が「宣言した期待rc」と異なる（想定と違う結果）
#
# わざと壊して検出力を確認するための自己検査は
# tools/run_all_selftests_selftest.sh を参照（このラッパ自体の selftest）。
#
# m6f-c 事前登録
# (docs/notes/m6f-c-blank-disk-acceptance-preregistration.md 第6節 G1)。
# tools/harness/disk2_selftest.sh と tools/harness/insert_disk2_selftest.sh は
# 禁止した生成器 make_n88_blank_disk を参照している（ファイル名のgrepで
# 確認、中身は開いていない）ため、実行禁止のもとでは回せない。環境変数
# PC88_SELFTEST_EXCLUDE（空白区切りのスクリプトパス。SCRIPTS_EXPECTED の
# 登録名と同じ表記）で除外できるようにする。除外したスクリプトは実行せず
# rcにも影響させない。登録に無い名前を除外指定したら、打ち間違いで黙って
# 通らないよう、その名前をNGとして表に出しoverall=1にする。
#
# 入力キャッシュとロケール実行の絞り込み（2026-10-07、全体約5時間の短縮）
# --------------------------------------------------------------------
# 「推測で飛ばす」は禁止（過去に RAM 配置の変更で退行5本を見逃した）。許すのは
# 「入力がバイト単位で前回合格時と同じ」だけ。tools/runall_cache.py が各
# スクリプトの入力の指紋を作り、前回その指紋で合格していれば実行を飛ばして
# 表に CACHED(合格時の日時・コミット)と出す。指紋の中身・src 依存の決め方・
# 安全側への倒れ方は tools/runall_cache.py の冒頭を参照。
#   - 前回 NG・SKIP・未実行・指紋不一致なら必ず実行する。
#   - src/ などリポジトリ側の入力は、スクリプトごとに「前回の実行で実際に読んだ
#     ファイル」を python フック(tools/runall_hook)で記録して指紋にする。記録が
#     信用できない(フックが外れる書き方・シェルが直接読む等)ときは src/ 全体
#     (＋閉包に名前が出る dir)に倒す。git に依存するものはリポジトリ全体。
#   - ロケール: スクリプト本文とそれが呼ぶ .sh の本文が、前回の2ロケール合格時から
#     変わっていなければ UTF-8 の1回だけ実行する。UTF-8 を残す理由は
#     docs/notes/locale-utf8-var-expansion-2026-08-11.md（事故は UTF-8 側でだけ
#     出た。C では動く）。代わりに「$変数の直後に非ASCII文字」の型を
#     tools/**/*.sh から毎回静的に検出し、見つかれば NG。
#
# 使い方: tools/run_all_selftests.sh [オプション]
#   --no-cache      キャッシュを見ずに全部実行する（両ロケール）。合格は記録する
#   --cache-off     キャッシュを一切使わない（見ない・書かない）。従来の動作
#   --clear-cache   キャッシュを捨ててから実行する
#   --part K/N      登録表を N 本おきに分けた K 番目だけ実行する（idx%N+1==K。重い検査が並ぶ所を
#                   1つの組に固めないため。2時間制限のある環境で
#                   分割して実行し、キャッシュを積み上げるため）
# 環境変数: PC88_RUNALL_CACHE_DIR（既定 <repo>/../tmp/runall-cache）、
#          PC88_RUNALL_NO_CACHE=1（--no-cache と同じ）
#        PC88_SELFTEST_EXCLUDE="tools/harness/disk2_selftest.sh tools/harness/insert_disk2_selftest.sh" tools/run_all_selftests.sh

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

# 公式ROM・公式ディスクが要る適合テスト層は、私物が無い環境では
# 「未実行」であることを表に出す(黙って飛ばさない)。
#
# 各行は "script:期待rc"。期待rc=0 が「成功が正常」、それ以外は
# 「その終了コードが正常」という明示的な宣言。
SCRIPTS_EXPECTED=(
  "tools/sub_rom_entry_selftest.sh:0"
  "tools/sub_recv_timing_selftest.sh:0"
  "tools/main_rom_entry_selftest.sh:0"
  "tools/main_rom_entries_selftest.sh:0"
  "tools/b77_interrupts_selftest.sh:0"
  "tools/b27_window_selftest.sh:0"
  "tools/b25_two_bytes_selftest.sh:0"
  "tools/b6_io_sequence_selftest.sh:0"
  "tools/b8_io_values_selftest.sh:0"
  "tools/b63_port_last_selftest.sh:0"
  "tools/b45_sub_out_stream_selftest.sh:0"
  "tools/b47_pio_handoff_selftest.sh:0"
  "tools/b48_fc_position_selftest.sh:0"
  "tools/b49_handshake_order_selftest.sh:0"
  "tools/b50_paired_request_selftest.sh:0"
  "tools/b67_requests_selftest.sh:0"
  "tools/b22_differing_replies_selftest.sh:0"
  "tools/b32_differing_block_selftest.sh:0"
  "tools/b33_rom_origin_selftest.sh:0"
  "tools/b9_sector_coordinates_selftest.sh:0"
  "tools/check_cleanroom.sh:0"
  "tools/cmp_io_selftest.sh:0"
  "tools/cmp_fdc_sectors_selftest.sh:0"
  "tools/redact_iolog_selftest.sh:0"
  "tools/analyzer_redaction_selftest.sh:0"
  "tools/analyze_sub_fe_selftest.sh:0"
  "tools/analyze_sub_interrupt_shape_selftest.sh:0"
  "tools/analyze_boot_exchange_selftest.sh:0"
  "tools/analyze_boot_start_order_selftest.sh:0"
  "tools/analyze_common_clock_three_questions_selftest.sh:0"
  "tools/analyze_run_boundary_selftest.sh:0"
  "tools/run_cutter_positive_selftest.sh:0"
  "tools/analyze_run_cutter_attribution_selftest.sh:0"
  "tools/boundary_match_rule_search_selftest.sh:0"
  "tools/run_length6_protocol_axis_selftest.sh:0"
  "tools/analyze_record_boundaries_selftest.sh:0"
  "tools/analyze_request_kinds_selftest.sh:0"
  "tools/analyze_k00_variants_selftest.sh:0"
  "tools/check_k00_rule_equivalence_selftest.sh:0"
  "tools/check_k00_completion_metrics_selftest.sh:0"
  "tools/analyze_post_read_response_selftest.sh:0"
  "tools/refmeasure_selftest.sh:0"
  "tools/subrom_fetch_window_selftest.sh:0"
  "tools/observed_request_decision_selftest.sh:0"
  "tools/analyze_write_path_selftest.sh:0"
  "tools/compare_l3_entry_fdc_selftest.sh:0"
  "tools/analyze_error_exchange_shape_selftest.sh:0"
  "tools/analyze_no_disk_branch_order_selftest.sh:0"
  "tools/analyze_no_disk_signals_selftest.sh:0"
  "tools/check_shell_declaration_dependencies_selftest.sh:0"
  "tools/measure_no_disk_signals_selftest.sh:0"
  "tools/search_error_response_candidate_selftest.sh:0"
  "tools/error_response_bit6_attribution_selftest.sh:0"
  "tools/no_disk_response_attribution_selftest.sh:0"
  "tools/response_ready_sweep_selftest.sh:0"
  "tools/response_ready_rom_selftest.sh:0"
  "tools/early_response_rom_selftest.sh:0"
  "tools/sub_interrupt_intervention_selftest.sh:0"
  "tools/main_interrupt_intervention_selftest.sh:0"
  "tools/sub_cpu_mode_selftest.sh:0"
  "tools/analyze_no_disk_timing_selftest.sh:0"
  "tools/verify_error_response_bit6_attribution.sh:0"
  "tools/compare_drive_request_runs_selftest.sh:0"
  "tools/verify_drive_byte2_attribution.sh:0"
  "tools/diag_post_bulk_selftest.sh:0"
  "tools/analyze_second_channel_structure_selftest.sh:0"
  "tools/search_second_channel_rules_selftest.sh:0"
  "tools/check_5635_origin_structure_selftest.sh:0"
  "tools/check_l3_screen_output_selftest.sh:0"
  "tools/screen_signature_selftest.sh:0"
  "tools/screen_signature_live_selftest.sh:0"
  "tools/check_l3_entry_screen_selftest.sh:0"
  "tools/l3_entry_expected_fault_selftest.sh:0"
  "tools/conform_l3.sh:0"
  # tools/conform_l4.sh(l4-c1b 打鍵エコー適合の場面固定)は conform_l3.sh と
  # 違い、公式環境(PC88_REF_ROM_DIR)が無くても自作main ROM側の照合が
  # tests/conformance/expected_l4_echo.tsv と照合して完走しrc=0を返す設計
  # なので、SKIP判定の特別扱いは不要(conform_l3.shのSKIP注記のような分岐は
  # 無く、常に期待rc=0)。
  "tools/conform_l4.sh:0"
  "tools/diag_l3_mixed.sh:0"
  "tools/verify_l1.sh:0"
  "tools/verify_l2.sh:0"
  "tools/verify_l3.sh:0"
  "tools/harness/clock_selftest.sh:0"
  "tools/harness/disk2_selftest.sh:0"
  "tools/harness/insert_disk2_selftest.sh:0"
  "tools/harness/swap_disk1_selftest.sh:0"
  # --main-in-force（パッチ0017、B3 の介入の腕・l3-boot-sector J6 の介入）の疎通。
  # 自作の合成ROMだけで完結し、公式ROM・私物は不要。SKIPは無く常にrc=0を期待する。
  "tools/harness/main_in_force_selftest.sh:0"
  "tools/harness/fontsrc_selftest.sh:0"
  "tools/harness/intlog_selftest.sh:0"
  "tools/harness/frame_hash_selftest.sh:0"
  "tools/harness/iolog_capacity_selftest.sh:0"
  "tools/harness/iolog_selftest.sh:0"
  "tools/harness/vram_dump_selftest.sh:0"
  "tools/harness/mem_write_log_selftest.sh:0"
  "tools/harness/boundary_selftest.sh:0"
  "tools/harness/boundary_timeline_selftest.sh:0"
  "tools/harness/main_rom_ram_read_selftest.sh:0"
  "tools/boot_code_ram_read_log_selftest.sh:0"
  "tools/harness/sub_boundary_selftest.sh:0"
  "tools/harness/sub_read_selftest.sh:0"
  "tools/b37_sub_rom_reads_selftest.sh:0"
  "tools/b38_sub_snapshot_selftest.sh:0"
  "tools/b39_sub_reg_selftest.sh:0"
  "tools/b46_sub_event_selftest.sh:0"
  "tools/b62_main_event_selftest.sh:0"
  "tools/b51_sub_rom_access_selftest.sh:0"
  "tools/b40_cross_table_selftest.sh:0"
  "tools/b41_cross_origin_selftest.sh:0"
  "tools/b42_sub_entry_delay_selftest.sh:0"
  "tools/harness/b2_boot_probe_selftest.sh:0"
  "tools/harness/key_matrix_selftest.sh:0"
  "tools/harness/type_untypable_selftest.sh:0"
  "tools/harness/type_bracesymbol_selftest.sh:0"
  "tools/harness/romram_selftest.sh:0"
  "tools/harness/selftest.sh:0"
  "tools/harness/trap_selftest.sh:0"
  "tools/run_all_selftests_selftest.sh:0"
  "tools/count_fdc_abort_marks_selftest.sh:0"
  "tools/make_l3_testdisk_selftest.sh:0"
  "tools/asm/z80text_selftest.sh:0"
  "tools/asm/asm_selftest.sh:0"
  # M7段階2b（2026-09-15）でカーソルをプロンプトの実位置に追従させた直後、
  # 一時的にこの行の期待rcを0→1にしていた（検査4のL1適合が、定常状態の
  # CRTCカーソル位置(OUT 0x50)が実際の入力位置になり公式測定の固定値
  # (22,1)と食い違ってNGになったため）。しかしこれでは
  # l3_main_selftest.shの他の検査(1-3,5-10)が今後壊れても「期待どおりの
  # 失敗」として素通りしてしまい、自己検査として機能しなくなる欠陥が
  # あった。
  #
  # そこで検査4自体をtools/cmp_io.pyの--ignore-value-atで分割し
  # （4a初期化350件=完全一致のまま、4b定常状態=カーソル位置パラメータ
  # (周期内4・5番目)だけをvalue比較から外し、ポート・件数・周期は
  # 従来どおり適合条件のまま比較する。docs/spec/l1-ipl.md 第3節の
  # 「毎フレーム、カーソルを(22,1)に置き直している」＝画面の中身で
  # 決まる値なので、別の画面を出す自作ROMで一致しないのは当然、
  # それ以外はすべて公式測定と一致させる、という判断。
  # tools/l3_main_selftest.sh 検査4のコメント参照）、期待rcを0に戻した。
  "tools/l3_main_selftest.sh:0"
  "tools/l3_sub_req09_selftest.sh:0"
  "tools/main_sub_link_selftest.sh:0"
  "tools/analyze_m6ia_main_sub_selftest.sh:0"
  "tools/analyze_m6ib_first_request_selftest.sh:0"
  "tools/judge_m6ib_first_request_selftest.sh:0"
  "tools/check_m6ib_rom_gate_selftest.sh:0"
  "tools/check_m6ic_rom_gate_selftest.sh:0"
  "tools/check_m6ib_preregistration_selftest.sh:0"
  "tools/check_m6ic_preregistration_selftest.sh:0"
  "tools/analyze_m6ic_selftest.sh:0"
  "tools/judge_m6ic_selftest.sh:0"
  "tools/check_m6id_preregistration_selftest.sh:0"
  "tools/analyze_m6id_selftest.sh:0"
  "tools/judge_m6id_selftest.sh:0"
  "tools/check_m6ie_rom_gate_selftest.sh:0"
  "tools/check_m6ie_preregistration_selftest.sh:0"
  "tools/analyze_m6ie_selftest.sh:0"
  "tools/judge_m6ie_selftest.sh:0"
  "tools/check_m6ig_rom_gate_selftest.sh:0"
  "tools/check_m6ig_preregistration_selftest.sh:0"
  "tools/analyze_m6ig_selftest.sh:0"
  "tools/judge_m6ig_selftest.sh:0"
  "tools/check_m6ih_rom_gate_selftest.sh:0"
  "tools/disk_read_retry_selftest.sh:0"
  # READ再試行ルーチンをスタブと自作ROMへ組み込み、q88measureの実Z80コアで
  # ドライブA/Bの引継ぎ・呼出回数・戻りCYを検査する。公式ROM・私物不要。
  "tools/disk_read_retry_z80_selftest.sh:0"
  # m6i-i一般READの生成像・独立D88読取器・既存SHA、および実Z80上の
  # 要求5位置と再試行時A/D/E保存を検査する。公式ROM・私物不要。
  "tools/disk_read_chr_selftest.sh:0"
  "tools/disk_read_chr_z80_selftest.sh:0"
  # m6i-i測定前器具。掃引/故障注入、凍結、3値解析、全判定を合成入力で固定する。
  "tools/m6ii_build_selftest.sh:0"
  "tools/check_m6ii_preregistration_selftest.sh:0"
  "tools/analyze_m6ii_selftest.sh:0"
  "tools/judge_m6ii_selftest.sh:0"
  "tools/b10_selftest.sh:0"
  "tools/b12_selftest.sh:0"
  "tools/b16_selftest.sh:0"
  "tools/b17_selftest.sh:0"
  "tools/b21_selftest.sh:0"
  "tools/b24_selftest.sh:0"
  "tools/b52_selftest.sh:0"
  "tools/b52b_selftest.sh:0"
  "tools/b52d_selftest.sh:0"
  "tools/b52c_selftest.sh:0"
  "tools/b68_selftest.sh:0"
  "tools/b72_selftest.sh:0"
  "tools/b74_selftest.sh:0"
  "tools/b70_selftest.sh:0"
  "tools/b53_selftest.sh:0"
  "tools/b58_keys_selftest.sh:0"
  "tools/b35_selftest.sh:0"
  "tools/b43_selftest.sh:0"
  "tools/b36_sub_port_values_selftest.sh:0"
  "tools/b26_selftest.sh:0"
  "tools/b19_selftest.sh:0"
  "tools/b20_sub_interrupts_selftest.sh:0"
  "tools/b13_sub_fdc_selftest.sh:0"
  "tools/b14_request_headers_selftest.sh:0"
  "tools/b23_first_request_selftest.sh:0"
  "tools/m6ik_build_selftest.sh:0"
  "tools/measure_m6ik_selftest.sh:0"
  "tools/check_m6ik_preregistration_selftest.sh:0"
  "tools/analyze_m6ik_selftest.sh:0"
  "tools/judge_m6ik_selftest.sh:0"
  "tools/judge_m6ik_add1_selftest.sh:0"
  # m6i-j: 自作媒体、共通clock転送、凍結値、偽フロントエンドの陰性対照。
  "tools/m6ij_selftest.sh:0"
  # m6f-a（公式ディスクのSAVE差分）測定前器具。すべて合成D88/架空差分で
  # 完結し、公式ROM・公式ディスクやprivate/には触れない。
  "tools/d88_diff_selftest.sh:0"
  "tools/check_m6fa_preregistration_selftest.sh:0"
  "tools/derive_m6fa_selftest.sh:0"
  "tools/judge_m6fa_selftest.sh:0"
  # m6f-b（ディレクトリエントリ欄と大小文字）の測定前器具。公式形式を
  # 仮定しない架空の差分JSONだけで凍結・導出・判定を検査する。
  "tools/check_m6fb_preregistration_selftest.sh:0"
  "tools/derive_m6fb_selftest.sh:0"
  "tools/judge_m6fb_selftest.sh:0"
  "tools/check_m6ih_preregistration_selftest.sh:0"
  "tools/analyze_m6ih_selftest.sh:0"
  "tools/judge_m6ih_selftest.sh:0"
  # 第16節(スクリーンエディタ・編集キー)・第17節(RETURNによる行の読み直し)
  # の自己検査。公式ROM不要（自作ROMだけで動かす）。
  "tools/l3_screen_editor_selftest.sh:0"
  # M7段階3準備（2026-09-15）。マニュアルテキスト(refs/manual.txt、私物)が
  # 無い環境ではSKIPで即rc=0になる（tools/l4_extract_keywords_selftest.sh
  # 内のSKIPメッセージ参照）。
  "tools/l4_extract_keywords_selftest.sh:0"
  # M7段階3a（2026-09-15）。src/l4_basic/keywords.tsv（リポジトリに同梱、
  # 私物依存なし）だけを入力にするのでSKIPは無く、常にrc=0を期待する。
  "tools/l4_token_table_selftest.sh:0"
  # M7段階3b（2026-09-15）。BASICの核(直接モードPRINT)。公式ROM不要、
  # 自作main ROMだけで完結するのでSKIPは無く、常にrc=0を期待する。
  "tools/l4_basic_selftest.sh:0"
  # M7段階4 事前登録（2026-09-15）。GW-BASIC(MIT公開ソース)数値部の予測器
  # tools/l4_mbf_oracle.py。ROM・私物なしで完結するのでSKIPは無く、
  # 常にrc=0を期待する。
  "tools/l4_mbf_oracle_selftest.sh:0"
  # M7段階4 事前登録v2（2026-09-15）。命令単位で四則演算を再現した予測器
  # tools/l4_mbf_oracle_v2.py。ROM・私物なしで完結するのでSKIPは無く、
  # 常にrc=0を期待する。
  "tools/l4_mbf_oracle_v2_selftest.sh:0"
  # M7段階4a-1（2026-09-15）。単精度MBF四則演算・符号反転・比較・整数変換
  # (src/l4_basic/mbf_single.asm)を実際にZ80として実行し、予測器v2と
  # バイト単位で突き合わせる。自作の空ROMをq88measureで走らせるだけで
  # 公式ROM・私物は不要なのでSKIPは無く、常にrc=0を期待する。
  "tools/l4_mbf_z80_selftest.sh:0"
  # M7段階5 事前登録準備（2026-09-15）。l4-s5a(LISTの出力行)用の分類器
  # tools/l4_list_classify.py。合成VRAM写しだけで完結するので公式ROM・
  # 私物は不要、SKIPは無く常にrc=0を期待する。
  "tools/l4_list_classify_selftest.sh:0"
  # M7段階5a（2026-09-15）。プログラムモード(行の入力・保存・LIST・NEW、
  # src/l4_basic/program.asm)。docs/spec/l4-program.md 第1版の観測例を
  # そのまま期待値にした自作ROM単体の検査。公式ROM・私物は不要なので
  # SKIPは無く、常にrc=0を期待する。
  "tools/l4_program_selftest.sh:0"
  # l4-s5h（2026-10-01）。小文字で打った語の LIST 表示（END が小文字のまま残る症状）。
  # 公式で測った署名（tests/conformance/expected_l4_listkw.tsv）と自作ROMを突き合わせ、
  # 修正前のソースから組んだROMが落ちることも確かめる。公式ROM・私物は不要で、
  # SKIPは無く常にrc=0を期待する。
  "tools/l4_listkw_selftest.sh:0"
  "tools/l4_listnum_selftest.sh:0"
  "tools/l4_s5j_selftest.sh:0"
  "tools/l4_rnd_selftest.sh:0"
  # l4-s9a。合成整数PRINT採取と自作ROMの定数対照だけ。
  "tools/l4_strfunc_selftest.sh:0"
  "tools/l4_inkey_selftest.sh:0"
  # r5（d4f425a）。自作ROMだけでINKEY$の短打1文字・長押し複数文字（各2走）。
  "tools/l4_inkey_repeat_selftest.sh:0"
  # l4-s9b。先行POKE・値漏出防止の合成検査と自作ROM定数対照。
  "tools/l4_peekpoke_selftest.sh:0"
  "tools/l4_memlimit_selftest.sh:0"
  # l4-s9e。文字列比較の合成採取と自作ROMの数値定数対照。
  "tools/l4_strcmp_selftest.sh:0"
  # INKEY$の文境界負荷・位相・短押下の頑健性。自作ROMだけで検査する。
  "tools/l4_inkey_robust_selftest.sh:0"
  "tools/l4_hexconst_selftest.sh:0"
  # M7段階5終盤（2026-09-16）。l4-c5(代表プログラム集の適合場面)用の
  # 打鍵計画・記録器 tools/l4_program_typeplan.py・
  # tools/l4_program_conform_record.py。合成VRAM写しだけで完結するので
  # 公式ROM・私物は不要、SKIPは無く常にrc=0を期待する。
  "tools/l4_program_conform_selftest.sh:0"
  # M7段階5c-1（2026-09-16）。N88.ROM 0x79D7(QUASI88の機種判定番地、
  # vendor/quasi88-libretro/src/memory.h ROM_VERSION)が機種判定の印のまま
  # 固定されていることの検査。ビルドだけで完結するので公式ROM・私物は
  # 不要、SKIPは無く常にrc=0を期待する。
  "tools/check_rom_version_reserved.sh:0"
  # 拡張ROMバンク(4th ROM)の土台(docs/spec/ext-rom-bank.md)。ビルドと
  # q88measureのmem-write-logだけで完結するので公式ROM・私物は不要、
  # SKIPは無く常にrc=0を期待する。
  "tools/ext_bank_selftest.sh:0"
  "tools/memmap_selftest.sh:0"
  "tools/l4_memdyn_selftest.sh:0"
  "tools/l4_pusing_selftest.sh:0"
  "tools/l4_wrap_selftest.sh:0"
  "tools/l4_editinv_selftest.sh:0"
  "tools/l4_onwhile_selftest.sh:0"
  "tools/l4_deffn_selftest.sh:0"
  "tools/l4_tabspc_selftest.sh:0"
  "tools/l4_deftype_selftest.sh:0"
  "tools/l4_widthbeep_selftest.sh:0"
  "tools/l4_widthvram_selftest.sh:0"
  "tools/l4_colorattr_selftest.sh:0"
  "tools/l4_clearcolor_selftest.sh:0"
  "tools/l4_crtcpix_selftest.sh:0"
  "tools/l4_console_selftest.sh:0"
  "tools/l4_gfx_selftest.sh:0"
  "tools/l4_line_selftest.sh:0"
  "tools/l4_circle_selftest.sh:0"
  "tools/l4_paint_selftest.sh:0"
  # q1b: 本走は全件2.9〜8.7時間かつsrc/全体に依存するため登録しない。
  # run_l4_conform_self.sh は run_all と並べて別に回し、ここでは短時間自己検査だけ。
  "tools/run_l4_conform_self_selftest.sh:0"
  "tools/l4_getput_selftest.sh:0"
  # l4-s9y: 合成陰性対照と自作HEADだけ。公式ROM・公式保存観測を開かない。
  "tools/l4_dim_selftest.sh:0"
  # l4-s9z: 本文非出力の合成対照と自作ROM全腕2走。
  "tools/l4_input_selftest.sh:0"
  # l4-t1: 合成陰性対照と自作ROM16腕×2走。公式ROMは実行しない。
  "tools/l4_directgoto_selftest.sh:0"
  # l4-t2 KEY。合成自己検査と現行srcの自作ROMのみ。
  "tools/l4_key_selftest.sh:0"
  # l4-t3: ポートI/Oと予約語、合成対照・自作ROMの独立2走。
  "tools/l4_portio_selftest.sh:0"
  # l4-t4: 機械語連携、合成対照と自作ROMのみ。
  "tools/l4_mlcall_selftest.sh:0"
  "tools/l4_t56_conform_selftest.sh:0"
  "tools/l4_nrom_selftest.sh:0"
  "tools/l4_bsave_selftest.sh:0"
  "tools/l4_seqfile_selftest.sh:0"
  "tools/l4_write_protect_selftest.sh:0"
  "tools/l4_randfile_selftest.sh:0"
  # 2026-09-20追記: 拡張ROMバンク0のSQR本体(EXT_BANK0_SQR_ENTRY、
  # docs/spec/l4-program.md 第4.16b節実装メモ)を実際にZ80として実行し、
  # 予測器tools/l4_mbf_oracle_v10_m9.pyとバイト単位で突き合わせる。
  # 公式ROM・私物は不要、SKIPは無く常にrc=0を期待する。
  "tools/l4_sqr_bank_selftest.sh:0"
  # 2026-09-20追記: SQRのBASIC呼び出し経路(interp.asm FTNF_DO_SQR→
  # EXT_BANK_CALL→bank0 EXT_BANK0_SQR_ENTRY)のend-to-end検査
  # (tools/l4_sqr_bank_selftest.shはバンクルーチン単体の照合であり
  # この経路のハング〈l4-c8で発見、docs/notes/l4-c8-transcendental-
  # conformance-scene-results.md〉を検出できなかった)。陰性対照
  # (--inject-ext-bank-bcde-fault)つき。公式ROM・私物は不要、SKIPは
  # 無く常にrc=0を期待する。
  "tools/l4_sqr_endtoend_selftest.sh:0"
  # 2026-09-20追記: 拡張ROMバンク0のSIN/COS/TAN本体(EXT_BANK0_SIN_ENTRY/
  # COS_ENTRY/TAN_ENTRY、docs/spec/l4-program.md 第4.16a節、`l4-s6b`〜
  # `l4-s6g`で確定した候補M9)を実際にZ80として実行し、予測器
  # tools/l4_mbf_oracle_v10_m9.pyとバイト単位で突き合わせる。公式ROM・
  # 私物は不要、SKIPは無く常にrc=0を期待する。
  "tools/l4_sincos_bank_selftest.sh:0"
  # 2026-09-20追記: SIN/COS/TANのBASIC呼び出し経路(interp.asm
  # FTNF_DO_SIN/COS/TAN→EXT_BANK_CALL→bank0 EXT_BANK0_*_ENTRY)の
  # end-to-end検査(l4_sqr_endtoend_selftest.shと同じ設計、単体照合だけ
  # では検出できないハングの再発防止)。陰性対照(--inject-ext-bank-
  # bcde-fault)つき。公式ROM・私物は不要、SKIPは無く常にrc=0を期待する。
  "tools/l4_sincos_endtoend_selftest.sh:0"
  # 2026-09-20追記: 拡張ROMバンク0のATN/EXP/LOG本体(EXT_BANK0_ATN_ENTRY/
  # EXP_ENTRY/LOG_ENTRY、docs/spec/l4-program.md 第4.16b節、`l4-s6h`で
  # 確定したround-half-away丸め)を実際にZ80として実行し、予測器
  # tools/l4_mbf_oracle_v10_m9.pyとバイト単位で突き合わせる。公式ROM・
  # 私物は不要、SKIPは無く常にrc=0を期待する。
  "tools/l4_atnexplog_bank_selftest.sh:0"
  # 2026-09-20追記: ATN/EXP/LOGのBASIC呼び出し経路(interp.asm
  # FTNF_DO_ATN/EXP/LOG→EXT_BANK_CALL→bank0 EXT_BANK0_*_ENTRY)の
  # end-to-end検査(l4_sincos_endtoend_selftest.shと同じ設計、単体照合
  # だけでは検出できないハングの再発防止。log(0)〈Illegal function
  # call、interp.asm側でEXT_BANK_CALLへ行く前に弾く経路〉の腕も含む)。
  # 陰性対照(--inject-ext-bank-bcde-fault)つき。公式ROM・私物は不要、
  # SKIPは無く常にrc=0を期待する。
  "tools/l4_atnexplog_endtoend_selftest.sh:0"
  # VSYNCハンドラのレジスタ非退避の潜在不具合の再現・修正検査
  # (ext_bank開発時に発覚。docs/spec/ext-rom-bank.md参照)。ビルドと
  # q88measureのmem-write-logだけで完結するので公式ROM・私物は不要、
  # SKIPは無く常にrc=0を期待する。
  "tools/vsync_regcheck_selftest.sh:0"
  # m6f-c（空の公式形式ディスクの生成器・目印判定器）。合成D88・合成レポートだけで
  # 完結し、公式ROM・公式ディスク・private/には触れない。SKIPは無く常にrc=0を期待する。
  "tools/make_m6fc_blank_disk_selftest.sh:0"
  # 空のデータディスク生成（l3-disk-format.md 第4節）。合成D88のみ、私物不要。
  "tools/build_blank_data_disk_selftest.sh:0"
  # m6f-e 器具B。第3版だけから9種の自作媒体と15腕manifestを作り、独立検査器の
  # 全検査項目を項目別の陰性対照で確認する。公式ROM・公式ディスク・私物は不要。
  "tools/make_m6fe_disk_selftest.sh:0"
  # m6f-e 器具C。54候補予測・E腕ERR予測・導出・判定、G4/G5/G9〜G13、
  # 漏えい監査を合成署名だけで検査する。公式ROM・公式ディスク・私物は不要。
  "tools/m6fe_predict_derive_selftest.sh:0"
  # m6f-e 器具D。偽フロントエンドだけで15腕×2走を通し、G0〜G8の
  # 起動前停止とG14のCLS基準陰性対照を確認する。公式ROM・私物は不要。
  "tools/measure_m6fe_driver_selftest.sh:0"
  # m6f-e追補2。境界5媒体、T1/T2/T3の162候補、本体L96再現判定、
  # 偽フロントエンド10走とG0〜G14を、公式ROM・公式ディスクなしで検査する。
  "tools/make_m6fe_add2_disk_selftest.sh:0"
  "tools/m6fe_add2_predict_derive_selftest.sh:0"
  "tools/measure_m6fe_add2_driver_selftest.sh:0"
  # m6f-e追補3。PRINT 3腕、FILES 4媒体、T2/T3/Wの162候補、L90再現、
  # 入力制限の分離、偽フロントエンド14走とG0〜G14を合成入力で検査する。
  "tools/make_m6fe_add3_disk_selftest.sh:0"
  "tools/m6fe_add3_predict_derive_selftest.sh:0"
  "tools/measure_m6fe_add3_driver_selftest.sh:0"
  # m6f-g。0xA0/0x01の191候補、G-M動的照合、100/158単位、5腕×2走を
  # 合成D88・合成署名・偽フロントエンドだけで検査する。各検査は陰性対照つき。
  "tools/make_m6fg_disk_selftest.sh:0"
  "tools/m6fg_predict_derive_selftest.sh:0"
  "tools/measure_m6fg_driver_selftest.sh:0"
  # m6f-e追補4。小文字PRINT予測、追補3 Q-Bの引数受け、採否、
  # 偽フロントエンド6走とG0〜G14を合成入力で検査する。
  "tools/m6fe_add4_predict_derive_selftest.sh:0"
  "tools/measure_m6fe_add4_driver_selftest.sh:0"
  # FILES適合試験器具。観測JSONからの2走一致抽出、期待値1行破損、
  # 偽フロントエンドの全腕OK/選択NG、本文漏えい監査を合成入力で検査する。
  "tools/files_conform_selftest.sh:0"
  # 自作ROM＋自作媒体だけで、凍結済みの行署名24腕に照合する。
  "tools/conform_files.sh:0"
  # FILESのバンク1本体を実Z80で検査。1/10単位・終端・16桁セルと、
  # 終端判定を壊した陰性対照を含む。公式ROM・公式媒体は不要。
  "tools/l4_files_z80_selftest.sh:0"
  # LOAD適合器と本体の実Z80検査。期待値破損・偽フロントエンド・
  # 0x1A破損の陰性対照を含む。既存の除外名照合方式は共通。
  "tools/load_conform_selftest.sh:0"
  "tools/l4_load_z80_selftest.sh:0"
  "tools/l4_binary_type_selftest.sh:0"
  "tools/conform_load.sh:0"
  # SAVE ,A 適合器。合成D88・偽フロントエンドで6腕と選択NGを検査する。
  # 公式読戻し・公式subの腕はここでは実行しない。
  "tools/save_conform_selftest.sh:0"
  # SAVE ,A の実Z80境界・FAT・事前エラー判定と陰性対照。
  "tools/l4_save_z80_selftest.sh:0"
  # KILL/NAMEは合成媒体の実Z80と偽結果JSONだけ。公式測定は登録しない。
  "tools/l4_killname_z80_selftest.sh:0"
  "tools/killname_conform_selftest.sh:0"
  "tools/save_write_protocol_selftest.sh:0"
  # hybrid の J-1/J-D1 が書き込み先Dの誤りを検出できるかの故障注入（D常に0/常に1）。
  # 公式環境が無ければ SKIP で rc=0。
  "tools/save_drive_fault_selftest.sh:0"
  # 自作ROMと自作媒体のみでJ-1〜J-6の凍結期待値に照合する。
  "tools/conform_save.sh:0"
  "tools/m6fd_relocate_selftest.sh:0"
  # m6f-d（2026-09-25）: エントリの読み取り・導出器（合成、G9・現実に近い形）・判定器・
  # 凍結表の照合・測定ドライバの通し検査（偽フロントエンド）。公式ROM・私物は不要。
  "tools/m6fd_entry_selftest.sh:0"
  "tools/derive_m6fd_selftest.sh:0"
  "tools/derive_m6fd_realistic_selftest.sh:0"
  "tools/judge_m6fd_selftest.sh:0"
  "tools/check_m6fd_preregistration_selftest.sh:0"
  "tools/measure_m6fd_driver_selftest.sh:0"
  # m6f-f（保存の方法ごとの種別バイト、2026-09-27）: 凍結表の照合・測定
  # ドライバ。合成D88・偽フロントエンドだけで完結し、公式ROM・vendor/は
  # 一切触れない。
  "tools/measure_m6ff_driver_selftest.sh:0"
  # m6f-h。18候補・鎖の順・読取上限と漏えい・凍結破壊時の起動0回・
  # G6種別違いを合成D88と偽フロントエンドで検査する。陰性対照つき。
  "tools/measure_m6fh_driver_selftest.sh:0"
  # m6f-i。自作D88のG15項目別破壊、全候補・ERRの一意性、6腕×2走、
  # 凍結破壊・大文字媒体と小文字打鍵のG3停止（起動0回）、画面本文の
  # 漏えい防止を合成入力だけで検査する。
  "tools/m6fi_selftest.sh:0"
  # m6f-j。合成媒体と偽フロントエンドで全候補、G8/G9、凍結破壊・
  # 名前大小不一致の起動前停止を陰性対照つきで検査する。
  "tools/m6fj_selftest.sh:0"
  # m6f-k。全候補の合成後像、G8/G9/G10/G11、凍結破壊起動0、10腕×2走。
  "tools/m6fk_selftest.sh:0"
  # m6i-j 追補3。合成ログのH1〜H3、鎖の移動、凍結破壊による起動0と偽フロントエンド。
  "tools/m6ij_add3_selftest.sh:0"
  # m6i-j 追補5。最初の WRITE の手前(P,S)と応答位置の解析の G4（手前・D・件数の注入）、出力監査、凍結破壊で起動0、偽フロントエンド。
  "tools/m6ij_add5_selftest.sh:0"
  # m6f-i 追補2。4腕の署名候補、qieのG15、凍結破壊で起動0、漏えいを合成入力で検査。
  "tools/m6fi_add2_selftest.sh:0"
  # m6f-d 追補1(2026-09-25、docs/notes/m6f-d-addendum1-terminal-and-reserve.md):
  # entry_fieldsの名前キー化・包み直し・D3'/D7'/D8の導出器・凍結表照合・
  # 追補1測定ドライバの通し検査（偽フロントエンド）。公式ROM・私物は不要。
  "tools/m6fd_rewrap_add1_selftest.sh:0"
  "tools/check_m6fd_add1_preregistration_selftest.sh:0"
  "tools/derive_m6fd_add1_selftest.sh:0"
  "tools/measure_m6fd_add1_driver_selftest.sh:0"
  "tools/check_m6fc_markers_selftest.sh:0"
  # m6f-c 続き（凍結表照合・導出器・判定器）。合成TSV/JSON/D88だけで完結し、
  # 公式ROM・公式ディスク・private/には触れない。SKIPは無く常にrc=0を期待する。
  "tools/check_m6fc_preregistration_selftest.sh:0"
  "tools/derive_m6fc_selftest.sh:0"
  "tools/judge_m6fc_selftest.sh:0"
  # m6f-c 追補1（起動用セクタの一様値の掃引）。合成TSV/JSONだけで完結し、
  # 公式ROM・公式ディスク・private/には触れない。SKIPは無く常にrc=0を期待する。
  "tools/check_m6fc_boot_preregistration_selftest.sh:0"
  "tools/derive_m6fc_boot_selftest.sh:0"
  # m6f-c 測定ドライバ(tools/measure_m6fc.sh)自体の自己検査。偽フロントエンド
  # (一時python)と空の一時ROMディレクトリだけで完結し、公式ROM・公式ディスク・
  # 本物のq88measure・vendor/・private/には一切触れない。SKIPは無く常にrc=0を期待する。
  "tools/measure_m6fc_driver_selftest.sh:0"
  # m6f-c 追補2（ドライブ2で測る）。FDCコマンドを装置番号で仕分ける共通部品の
  # 単体検査。合成データだけで完結し、公式ROM・公式ディスク・private/には
  # 触れない。SKIPは無く常にrc=0を期待する。
  "tools/m6fc_fdc_by_drive_selftest.sh:0"
  # m6f-c 追補3（「書き込み禁止」を決めているセクタの掃引）。導出器・凍結表
  # 照合器・測定ドライバの自己検査。合成TSV/JSON/D88と偽フロントエンドだけで
  # 完結し、公式ROM・公式ディスク・private/には触れない。SKIPは無く常にrc=0を
  # 期待する。
  "tools/derive_m6fc_protect_selftest.sh:0"
  "tools/check_m6fc_protect_preregistration_selftest.sh:0"
  "tools/measure_m6fc_protect_driver_selftest.sh:0"
  # ゲームディスクの識別子ヘルパ(stage_game.sh / register_game.sh)。合成ダミーのみ、SKIP無し。
  "tools/stage_game_selftest.sh:0"
)

RC="$REPO/tools/runall_cache.py"
HOOK_DIR="$REPO/tools/runall_hook"

LOOKUP=1; STORE=1; BOTH_ALWAYS=0; CLEAR=0; PART_K=0; PART_N=0
[ "${PC88_RUNALL_NO_CACHE:-0}" = "1" ] && { LOOKUP=0; BOTH_ALWAYS=1; }
while [ $# -gt 0 ]; do
  case "$1" in
    --no-cache) LOOKUP=0; BOTH_ALWAYS=1 ;;
    --cache-off) LOOKUP=0; STORE=0; BOTH_ALWAYS=1 ;;
    --clear-cache) CLEAR=1 ;;
    --part)
      shift
      PART_K="${1%%/*}"; PART_N="${1##*/}"
      case "$PART_K$PART_N" in *[!0-9]*|"") echo "エラー: --part K/N の形式で指定する" >&2; exit 2 ;; esac
      if [ "$PART_K" -lt 1 ] || [ "$PART_K" -gt "$PART_N" ]; then
        echo "エラー: --part K/N は 1<=K<=N" >&2; exit 2
      fi ;;
    -h|--help) sed -n '/^# 使い方/,/^#        PC88_SELFTEST_EXCLUDE/p' "$0"; exit 0 ;;
    *) echo "エラー: 不明なオプション: $1" >&2; exit 2 ;;
  esac
  shift
done
# ヘルパが無ければ（古い配置・偽のリポジトリ）従来どおり全部実行する
HAVE_RC=1
if [ ! -f "$RC" ]; then HAVE_RC=0; LOOKUP=0; STORE=0; BOTH_ALWAYS=1; fi
if [ "$CLEAR" = "1" ] && [ "$HAVE_RC" = "1" ]; then python3 "$RC" clear >/dev/null; fi

RUNTMP="$(mktemp -d "${TMPDIR:-/tmp}/rst.XXXXXX")"
trap 'rm -rf "$RUNTMP"' EXIT
T_START=$(date +%s)

overall=0
excluded_count=0
n_cached=0; n_both=0; n_utf8=0; n_notpart=0
EXCLUDE_NAMES="${PC88_SELFTEST_EXCLUDE:-}"

is_excluded() {
  local target="$1" e
  for e in $EXCLUDE_NAMES; do
    [ "$e" = "$target" ] && return 0
  done
  return 1
}

is_registered() {
  local target="$1" entry s
  for entry in "${SCRIPTS_EXPECTED[@]}"; do
    s="${entry%%:*}"
    [ "$s" = "$target" ] && return 0
  done
  return 1
}

# 1回の実行。$1=ロケール $2=出力先 $3=読んだ入力の記録先。rc を標準出力へ。
run_locale() {
  (
    if [ "$HAVE_RC" = "1" ] && [ -d "$HOOK_DIR" ]; then
      export PYTHONPATH="$HOOK_DIR${PYTHONPATH:+:$PYTHONPATH}"
      export PC88_RUNALL_LOG="$3" PC88_RUNALL_ROOT="$REPO"
    fi
    LC_ALL="$1" bash "$s" >"$2" 2>&1
    echo $?
  )
}

printf '%-45s %6s %6s %8s %-9s %s\n' "script" "C" "UTF-8" "期待rc" "実行" "判定"
printf '%-45s %6s %6s %8s %-9s %s\n' "------" "-" "-----" "------" "----" "----"

# 静的検査: tools/**/*.sh の「$変数の直後に非ASCII文字」(UTF-8ロケールで変数名を
# 吸い込む型)。毎回走らせる。見つかれば NG。
if [ "$HAVE_RC" = "1" ]; then
  lint_out="$(python3 "$RC" lint 2>&1)"; lint_rc=$?
  if [ "$lint_rc" = "0" ]; then
    printf '%-45s %6s %6s %8s %-9s %s\n' "(静的)locale-lint" "-" "-" "0" "静的" "OK($(printf '%s' "$lint_out" | tail -1))"
  else
    printf '%-45s %6s %6s %8s %-9s %s\n' "(静的)locale-lint" "-" "-" "0" "静的" "NG(\$変数の直後に非ASCII文字)"
    printf '%s\n' "$lint_out"
    overall=1
  fi
fi

total_registered=${#SCRIPTS_EXPECTED[@]}
idx=-1
for entry in "${SCRIPTS_EXPECTED[@]}"; do
  idx=$((idx+1))
  s="${entry%%:*}"
  expected="${entry##*:}"

  if [ "$PART_N" -gt 0 ] && [ $(( idx % PART_N + 1 )) -ne "$PART_K" ]; then
    n_notpart=$((n_notpart+1))
    continue
  fi

  if is_excluded "$s"; then
    printf '%-45s %6s %6s %8s %-9s %s\n' "$s" "-" "-" "$expected" "-" "除外(PC88_SELFTEST_EXCLUDE)"
    excluded_count=$((excluded_count+1))
    continue
  fi

  if [ ! -x "$s" ] && [ ! -f "$s" ]; then
    printf '%-45s %6s %6s %8s %-9s %s\n' "$s" "-" "-" "$expected" "-" "NG(見つからない)"
    overall=1
    continue
  fi

  # 実行方針: cached / both(両ロケール) / utf8(UTF-8のみ)
  mode=both; plan_ok=0
  plan_file="$RUNTMP/plan.json"; rm -f "$plan_file"
  if [ "$HAVE_RC" = "1" ]; then
    plan_args=()
    [ "$LOOKUP" = "0" ] && plan_args+=(--no-lookup)
    [ "$BOTH_ALWAYS" = "1" ] && plan_args+=(--force-both)
    if plan_line="$(python3 "$RC" plan "$s" --plan-file "$plan_file" ${plan_args[@]+"${plan_args[@]}"} 2>"$RUNTMP/plan.err")"; then
      plan_ok=1
      mode="${plan_line%%$'\t'*}"
    else
      plan_ok=0; mode=both
      echo "  (キャッシュ判定に失敗したため全実行: $(tail -1 "$RUNTMP/plan.err"))"
    fi
  fi

  if [ "$mode" = "cached" ]; then
    IFS=$'\t' read -r _m c_when c_commit c_dep <<<"$plan_line"
    printf '%-45s %6s %6s %8s %-9s %s\n' "$s" "-" "-" "$expected" "CACHED" "OK(CACHED $c_when $c_commit)"
    n_cached=$((n_cached+1))
    continue
  fi

  rm -f "$RUNTMP/log.c" "$RUNTMP/log.u" "$RUNTMP/out.c" "$RUNTMP/out.u"
  skip_c=0; skip_u=0
  if [ "$mode" = "both" ]; then
    rc_c="$(run_locale C "$RUNTMP/out.c" "$RUNTMP/log.c")"
    n_both=$((n_both+1)); exec_label="2ロケール"
  else
    rc_c="-"; : >"$RUNTMP/out.c"
    n_utf8=$((n_utf8+1)); exec_label="UTF-8のみ"
  fi
  rc_u="$(run_locale ja_JP.UTF-8 "$RUNTMP/out.u" "$RUNTMP/log.u")"

  skip_msg=""
  case "$s" in
    */conform_l3.sh|*/verify_drive_byte2_attribution.sh)
      skip_msg="SKIP: 公式ROM・公式ディスクの環境変数が未設定" ;;
    */verify_error_response_bit6_attribution.sh)
      skip_msg="SKIP: PC88_ERROR_RESPONSE_OPT_IN未設定" ;;
  esac
  if [ -n "$skip_msg" ]; then
    [ "$mode" = "both" ] && grep -q "$skip_msg" "$RUNTMP/out.c" && skip_c=1
    grep -q "$skip_msg" "$RUNTMP/out.u" && skip_u=1
  fi

  pass=0
  if [ "$mode" = "both" ] && [ "$skip_c" != "$skip_u" ]; then
    verdict="NG(本体SKIP状態がロケール間で不一致)"
    overall=1
  elif [ "$skip_u" = "1" ]; then
    verdict="SKIP(公式環境なし。本体未実行、自己検査のみrc=0)"
  elif [ "$mode" = "both" ] && [ "$rc_c" != "$rc_u" ]; then
    verdict="NG(ロケール不一致 C=$rc_c UTF-8=$rc_u)"
    overall=1
  elif [ "$mode" = "both" ] && [ "$rc_c" != "$expected" ]; then
    verdict="NG(期待rc=${expected} だが実際rc=${rc_c}。宣言を見直すか実装を直す)"
    overall=1
  elif [ "$rc_u" != "$expected" ]; then
    verdict="NG(期待rc=${expected} だが実際rc=${rc_u}。宣言を見直すか実装を直す)"
    overall=1
  elif [ "$expected" = "0" ]; then
    verdict="OK"; pass=1
  else
    verdict="OK(想定内の失敗。rc=$expected を正常として宣言済み)"; pass=1
  fi

  printf '%-45s %6s %6s %8s %-9s %s\n' "$s" "$rc_c" "$rc_u" "$expected" "$exec_label" "$verdict"
  if [ "$rc_u" != "$expected" ] || { [ "$mode" = "both" ] && [ "$rc_c" != "$expected" ]; } || [ "$skip_c" != "$skip_u" ]; then
    if [ "$mode" = "both" ]; then
      echo "  --- Cロケール出力（末尾20行） ---"
      tail -20 "$RUNTMP/out.c"
    fi
    echo "  --- UTF-8ロケール出力（末尾20行） ---"
    tail -20 "$RUNTMP/out.u"
  fi

  # 結果の記録（合格だけがキャッシュに残る。NG/SKIPは前回の記録も捨てる）
  if [ "$HAVE_RC" = "1" ] && [ "$plan_ok" = "1" ]; then
    if [ "$pass" = "1" ]; then rec_status=pass; elif [ "$skip_u" = "1" ]; then rec_status=skip; else rec_status=ng; fi
    rec_args=()
    [ "$STORE" = "0" ] && rec_args+=(--no-store)
    rec_msg="$(python3 "$RC" record --plan-file "$plan_file" --status "$rec_status" --mode "$mode" \
        ${rec_args[@]+"${rec_args[@]}"} --logs "$RUNTMP/log.c" "$RUNTMP/log.u" 2>&1)"
    case "$rec_msg" in not-stored\(*) echo "  (キャッシュに残さない: ${rec_msg#not-stored})" ;; esac
  fi
  rm -f "$RUNTMP/out.c" "$RUNTMP/out.u" "$RUNTMP/log.c" "$RUNTMP/log.u"
done

for e in $EXCLUDE_NAMES; do
  if ! is_registered "$e"; then
    printf '%-45s %6s %6s %8s %-9s %s\n' "$e" "-" "-" "-" "-" "NG(除外指定が登録に無い)"
    overall=1
  fi
done

if [ "$overall" != "0" ]; then
  echo
  echo "NG: 上記のいずれかがロケール不一致または期待rcとの不一致。詳細は表を参照。"
fi

if [ "$excluded_count" -gt 0 ]; then
  echo
  echo "除外あり: ${excluded_count}件"
fi

echo
echo "実行内訳: CACHED ${n_cached}本 / 2ロケール ${n_both}本 / UTF-8のみ ${n_utf8}本" \
     "$( [ "$n_notpart" -gt 0 ] && echo "/ --part対象外 ${n_notpart}本" ) / 所要 $(( $(date +%s) - T_START ))秒"

exit "$overall"
