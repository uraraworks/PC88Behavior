#!/usr/bin/env python3
"""
make_subrom.py — L3 サービスルーチン（自作サブROM / DISK.ROM 相当）を組み立てる

根拠は `docs/spec/l3-subrom.md` と `docs/spec/sub-rom-entry.md`（第10版）である。公式 ROM も
公式ディスクの内容も一度も参照していない。

  なぜ Python でバイト列を組むのか: `src/l1_ipl/make_ipl_rom.py`（M4）と
  同じ理由。外部依存ゼロで第三者が `python3 make_subrom.py <出力先>` だけで
  同じ ROM を再生成できる。

## このファイルが実装するもの（仕様書 6節・1.10〜1.13節・1.15〜1.17節）

- 起動順序（1.16節・6節11項）。`OUT $F7,0x08` → `OUT $FF,0x91` →
  単発`IN $FE`読み2回 → RECVプリミティブ1回（**応答のSENDは行わない**）
  → `OUT $F8,0x05` → `OUT $F8,0xFF` → FDC初期化、という4条件で
  1バイトも違わず一致した手順をそのまま再現する。$FF=0x91・単発
  $FE読みの意味論は未確定（3節）だが、値そのものは確定しているため
  観測どおり再現する（推測ではなく観測の再現）。
- SEND/RECV の1バイト送受信ハンドシェイク（$FC/$FD/$FE/$FF 経由）。
  main 側の手順（1.10節）に **サブ側から見て正しく応答する**こと
  （6節5項。main のコードは自作できないので、mainが期待する外部
  インタフェースとしてここは固定である）。
- 交換#3/#4の応答対応（1.11・1.23節・6節6項）。交換#3の固定8バイト
  要求では実データ応答を開始せず、内部状態から作る1バイト応答を返す。
  続く交換#4の2バイト要求で、先にFDCから得て保持した実データ256バイトを
  `RESP_ACTIVE`経路へ接続する。交換#3の1バイトは意味未特定であり、
  ブラックボックス介入から再構成した観測応答を返す。意味が判明した場合に
  ルール生成へ差し替えるTODOを残す。
- μPD765 相当の FDC（`$FA`=ステータス、`$FB`=データ）を使ったセクタ
  読み出し。**コマンド体系は公開仕様（μPD765/8272データシート）に
  従って自分で書く**。公式ROMと同じFDCコマンド列を出す必要はない
  （仕様書 0節）。
- IM 1によるFDC割り込み受理（仕様書1.41節）。`0x0038`のハンドラは
  AFを保存して`IN $FA`を1回行い、主線へ復帰する。FDC_IN/FDC_OUTの
  有限ポーリングを残し、転送可能になった`$FB`アクセス直前だけEIする。
  HALTは使わず、既存のタイムアウト・中断経路を維持する。

## このファイルが実装しないもの

- 起動時の高速バルクモード（5635件のバースト転送、1.6節・1.10節）。
  仕様書 3節「未確定として残すこと」に明記されているとおり、
  「サブが要求を受けてから最初に応答するまでの遅延・手順」の測定は
  未着手であり、バルクモードの起動条件・トリガーの具体的な手順は
  仕様書に記載が無い。**推測で埋めない**という規律（CLAUDE.md）に
  従い、ここでは実装しない。`tools/verify_l3.sh` の報告を参照。
- 書き込み側（267バイト連続SENDバースト）と、そのsub側対応物と
  見られる「ストリーミングRECVループ」（1.17節）。仕様書 6節7項・
  12項により本マイルストーンのスコープ外。
- **値に基づくディスパッチ（1.17節・6節12項）。** 通常のRECV+SEND
  応答ペアとストリーミングRECVループを切り替える条件は、RECV
  プリミティブで受け取るデータの値（伏せ字済みで読めない）に依存する
  可能性が高いという以上のことが確定できていない。**推測で分岐条件を
  作らない**という規律に従い、本実装は確定済みの構造（起動時RECV1回、
  定常状態のRECV直後の即時SEND応答）のみを実装し、値による分岐は
  一切行わない。

## アイドル判別（第8版で追加、第10版でビット判定へ置き換え。
##                `docs/notes/m6l-idle-dispatch.md`・`docs/notes/
##                m6m-fe-bit-analysis.md`・仕様書1.19節・3節）

`docs/notes/m6k-mixed-divergence.md`第1部で報告された混成ROM実走の
デッドロックは、旧版のディスパッチャ（`REQ_LOOP`が毎回、何も確認せず
いきなり`OUT $FF,0x0B`（RECVプリミティブ手順1）を書いていたこと）が
直接原因だった。mainが逆に「subが送る番」を期待している局面で、
subが先に「RECVする（＝mainが送る番だと決め打つ）」と宣言してしまい、
互いに相手の`$FE`遷移を待ち続けて止まっていた。

**確定している範囲だけで直す。** `IDLE_DISPATCH`は`$FF`へ何も書かずに
`IN $FE`を読み、以下のどちらかのビット条件が成立するまでポーリングする:

- `bit3=1`（`FE_BIT_IDLE_RECV`）: 仕様書1.17節・1.19節・
  `docs/notes/m6k-mixed-divergence.md`第5部の「アイドル待ち」
  （`pc=00CC`）が4条件・観測全252件で例外なく到達し、その直後に必ず
  RECVへ進んでいた**確定済みの条件**。第8版までは到達値`0x08`との
  完全一致(`CP`)で判定していたが、これは観測されたentry値
  （`0x00`/`0x01`のみ、いずれもbit3=0）が偶然狭かったために結果的に
  正しく動いていたに過ぎない。entry値にbit3以外の未観測ビットが
  変化した値（例:`0x09`,`0x0C`）が現れると完全一致判定は誤って
  「まだアイドル」と判定し続ける——これが実際に混成ROM実走で
  報告されたデッドロック（main`IN $FE pc=37DC`1,041,413回・
  sub`IN $FE pc=00CC`1,048,477回のスピン）の見立てであり、第10版で
  `bit3=1`のビット判定（`AND`命令）へ置き換えて解消する。
- `bit1=1`（`FE_BIT_IDLE_SEND`）: 仕様書1.15節「sub視点のSENDプリミティブ
  手順1」が待つビットと同じ。**これは確定した判別条件ではない。**
  実測コーパス（`measurements/m6c-sub-*`・`m6g-d0-boot-run{1,2}`）には
  「アイドル待ちから直接SENDへ進む」事例が1件も無く（1.17節）、
  この値がアイドル時のバレ読みで実際にこの意味で現れるかどうかは
  未検証である。**仕様書の確定範囲（1.15節のSEND手順1のビット）から
  導いた暫定構造であり、値の裏付けは無い。** 第10版で、SEND手順6の
  定常サイトにおいて`bit1=1`→SEND開始・`bit3=1`→RECV開始という同じ
  対応が実際に両方観測される事例を確認した（1.19節）ため、この慣行
  自体が同一サブROM内の別サイトで存在することは確定したが、
  pc=00CC本体でこの分岐が実際に使われているかどうかは依然として
  未確認である。判定方式だけを完全一致からビット判定に揃えたが、
  確定度の格上げではない。

`bit1=1`に達したら`SEND_BYTE`を1回呼んで`IDLE_DISPATCH`へ戻る。

**第20版で訂正・再変更**: 第9版は「でっちあげた値を送らない」ため
`FDC_SENSE_DRIVE_STATUS`を実発行してST3を送る構造に差し替えたが、
混成ROM実走診断（22:16版）で**この場面（単発1バイト応答）では公式
subがFDCを一切叩かず、その場で1バイト送っていること**が構造として
確定した（分岐点103、基準側は`IN $FE`×2の直後に`OUT $FD`が来る
だけで`$FA`/`$FB`に触れない。混成側だけがFDCポーリングへ迂回して
分岐していた）。したがって第9版のFDC問い合わせ構造は**構造自体が
誤り**であり、値ではなく手順が公式と食い違っていた。

構造は測定で確定したので直すが、**送るべき値そのものは依然として
未確定のまま**である（1.18節・3節、ラウンド#0を含む単発応答の
中身は伏せ字済みで読めない）。

**第21版で再訂正**: 第20版は値に意味を持たせない`0x00`固定を暫定的に
置いたが、この状態で実走診断（main側の構造一致件数）を取り直すと
第9版（FDC問い合わせ構造、258件）より後退した（102件、m6t参照）。
「構造さえ合わせれば値は何でもよい」という想定はここでは成り立たず、
この1バイトの値がmain側の分岐に影響することが分かった。第21版は
`LAST_FDC_RESULT`というRAM上の1バイトに`FDC_IN`が実際に読み取った
最新の結果バイトを保持し、この場面ではFDCへ新規アクセスせずそれを
送る構造で両立を試みたが、main側一致件数は102件のままで第9版の
水準（実測は137件、5adf82e）を再現できなかった。

**第22版で再々訂正**: 仕様書5.1節・1.14節・1.15節の適合条件は
「mainが受け取るデータ列」であり、sub内部のI/O列が公式と一致する
ことそのものは適合条件ではない。第9版の`FDC_SENSE_DRIVE_STATUS`
実発行構造（main側137件一致）を優先し、こちらへ戻した。これは
第20版・6c0563dの測定結果（この場面でFDCイベント0件が99.6%）と
**食い違う**選択だが、ST3の値そのものは推測ではなくFDCが実際に
持つドライブ状態から得られる値であり、mainが受け取るバイト列を
公式と一致させるためにはその値が必要である。公式subがFDCを叩かずに
どこからこの値を得ているかはROM内部のワークエリア構造に踏み込む
領域でありクリーンルーム規律上測定では届かない（3節に未確定として
記録）。結果としてsub側I/O列は分岐点103で再び公式と食い違うが、
それは適合条件の対象外として許容する。`LAST_FDC_RESULT`のRAM機構は
使われなくなったため第22版で削除した。
`bit3=1`に達したら8バイトヘッダのRECV受信（`REQ_HEADER_RECV`）へ進む。
どちらのビットも立っていない中間値のあいだはポーリングを続ける
（`WAIT_FE_*`と同じ、ビット条件が成立するまで単純に回すスタイル）。

## プリミティブ1回ごとにディスパッチャへ戻る（第9版で修正）

**第8版の実装には別のバグがあった。** `IDLE_DISPATCH`は導入したものの、
`REQ_HEADER_RECV`（8バイトヘッダ受信）と応答送信（256バイト）を
それぞれ「一塊」として実装し、塊の**途中**では`IDLE_DISPATCH`に戻らず
`RECV_BYTE`/`SEND_BYTE`を機械的に8回・256回連続で呼んでいた。

ユーザーが2026-08-12に報告した公式環境での混成ROM実走で、これが
デッドロックを起こすことが分かった。sub側のイベント列（畳み込み後）は、
起動時RECV1回のあとIDLE_DISPATCHが1回だけ働いて8バイトヘッダ受信に
入り、1バイト目のRECVは成立した（`IN $FC`でデータを受け取り
`OUT $FF 0x0C`でRECVプリミティブの手順7まで完了）。ところが**その直後、
`IDLE_DISPATCH`に戻らず**、`_hdr_loop`のDJNZがそのまま2バイト目の
RECV開始（`OUT $FF 0x0B`）に落ち、そのまま`$FE`待ちで永久停止した。
同じ時刻、公式mainは`OUT $FF`（1.10節main側RECVプリミティブの開始
＝「subが送る番」）を出して`IN $FE`でスピンし、タイムアウトしていた。
つまり**mainは8バイト連続で送るとは限らず、1バイトだけ送って
RECVへ切り替えることがある**——sub側が「一度RECVに入ったら8バイト
連続で来る」と決め打ちしていたこと自体が誤りだった。

**確定している範囲だけで直す。** `REQ_HEADER_RECV`・応答送信を
「塊」として実装するのをやめ、RAM上のポインタ（`HDR_PTR`・
`RESP_PTR`・`RESP_ACTIVE`）で進行状態を持たせ、**`RECV_BYTE`/
`SEND_BYTE`を1回呼ぶたびに必ず`IDLE_DISPATCH`へ戻る**構造にした。
8バイト集まったら（あるいは256バイト送り終えたら）その場で
次の処理（シーク・読み出し・応答準備、または応答フェーズの終了）を
行うが、**次に何をするか（RECVを続けるかSENDに切り替わるか）は
毎回`IDLE_DISPATCH`が`$FE`を読んで決める**。アイドル判別条件
そのもの（`bit1=1`＝SEND分岐が未確定であること）は変えていない
（第10版で判定方式をビット判定に揃えたのみ、上の「アイドル判別」節
参照）。

## $FA/$FB のポート番号について

サブが FDC とどう通信するかは内部実装なので本来自由（仕様書0節）だが、
**このハーネス（vendor/quasi88-libretro）の FDC デバイスは $FA/$FB に
固定配置されている**（サブ CPU から見えるアドレス空間の物理配置。
GPL の第三者エミュレータ実装 `src/pc88sub.c`・`src/fdc.c` を確認した。
`docs/spec/l3-subrom.md` 2.1節が pio.c を読んだのと同じ扱いで、
公式ROMとは無関係・読むことは規律上の禁止対象外）。ポート番号は
選べないが、**そこに何のバイト列を送るか（コマンド体系）は
公開仕様に従って自分で決めている**。

## $FE/$FF の意味論について（第6版で全面改訂）

**旧版（第5版まで）の実装は誤りだった。** 以前はここで「ポートCは
たすき掛け配線で、sub 側が `OUT $FE` に直接マスク値を書き込む」という
理論を採用していたが、これは自作サブROM＋自作試験用mainドライバ
（`tools/make_l3_test_main.py`）同士を組ませて動かした結果を根拠にして
おり、**双方が自作である以上「仕様書どおりの相手」を検証したことには
ならなかった**（誤解を共有したまま両者が「動く」ように調整し合って
いた）。公式サブROMを公式環境で実走させた測定（`docs/spec/l3-subrom.md`
1.15節・6節10項）により、**公式subは`$FE`に一度も書き込まない**ことが
確定した。したがって本版では `OUT $FE` を一切行わない。

sub がすることは `OUT $FF` にフェーズコード（1.12節の8値の部分集合）を
書くことだけであり、相手（main）の`$FF`書き込みが`$FE`側にどう映るかは
PIOハードウェアの仕事であって sub 側コードが関与しない。sub は
`IN $FE` で相手の状態を読み、仕様書 1.15節の遷移表に記載された
**到達値**（矢印の右側・`⇄`の右側の値）に達するまで待つ。

## $FE 待ちのビット判定（第10版で全面改訂。仕様書1.19節・3節・6節15項）

**第9版までの実装は「到達値との完全一致（`CP`命令）」でループを
抜けていたが、これは実際に観測された範囲の値でしか正しく動かない。**
混成ROM実走で main が `IN $FE pc=37DC`（1.13節「SEND前」）で
1,041,413回、sub が `IN $FE pc=00CC`（1.17節「アイドル待ち」）で
1,048,477回スピンしてデッドロックした。仕様書1.19節
（`docs/notes/m6m-fe-bit-analysis.md`）は、既存ログの再解析
（追加測定なし）により、これらの待ちが**単一ビットのテストで説明できる**
ことを確定した——「意味を持つビットの隣で別のビットが動いている」ため、
完全一致判定は観測されなかった値の組み合わせを取りこぼす。

具体的な待ちとビット（1.19節の表をそのまま転記。`AND`命令でビットを
取り出し、`Z`フラグでループを続けるか判定する）:

| sub の待ち | 仕様書の遷移 | 効いているビット | 例外 |
|---|---|---|---|
| RECVプリミティブ・手順2（相手のデータ準備待ち） | `20→21` / `28→21` | `bit0=1` | 0件(4条件) |
| RECVプリミティブ・手順6（相手の受理解除待ち） | `41→40` | `bit0=0` | 0件(4条件) |
| SENDプリミティブ・手順1（相手の受信準備待ち） | `00→02` | `bit1=1` | 0件(4条件) |
| SENDプリミティブ・手順4（相手の受理確認待ち） | `12⇄14` | `bit2=1`（`bit1=0`も同格） | 0件(4条件) |

SENDプリミティブ手順6（「`IN $FE` でステータス相当を読む（スピン）」）は
第9版までは「仕様書が境界的な待ちと明記しており確定した目標値が無い」
として単発読み捨て（ブロックしない）にしていた。仕様書1.19節が
定常状態の同型サイトを再解析した結果、**待ちの終了条件自体は
`bit2=0`で単一ビット説明できる**ことが確定した（従来「単一の固定値
読みではない」としていた記述の訂正——待ちの終了条件と、終了後の
分岐先を決める値の2つの異なる情報が1バイトに同居していたための
混同だった）。本版ではここも`bit2=0`へのビット待ちに変更する。
終了後に何を返すか（結果値のbit1/bit3による後続分岐）はここでは
使わない——呼び出し元（`IDLE_DISPATCH`）が改めて`$FE`を読んで
決めるため、待ちを終えた時点の値そのものは捨ててよい。

アイドル判別（`IDLE_DISPATCH`）のビット判定への置き換えは、上の
「アイドル判別」節（第8版で追加、第10版で更新）を参照。

## run境界（連続受信の途中か終わりか）の判別（第11版で追加。
##          `docs/notes/m6n-run-boundary.md`・仕様書1.20節・3節・6節16項）

コミット`c73fb00`後の混成ROM実走で、mainの構造的一致プレフィックスが
137件のまま前進しなかった。原因は、mainが複数バイト連続SEND（run、
例えば8バイトヘッダの2バイト目以降）では`OUT $FF 0F`を省略して
直接「相手の受信準備待ち」（`bit1=1`）に入るのに対し、旧`RECV_DISPATCH`
はRECVを1回終えるたびに無条件で`IDLE_DISPATCH`へ戻っていたことに
あった。`IDLE_DISPATCH`はそこで改めて`$FE`を読みに行くだけで**何も
書かない**ため、mainが待っている`bit1=1`（＝subが`OUT $FF,0x0B`を
書くこと）がいつまでも来ず、mainは`bit1`を待ち、subは（何も書かずに）
mainの新しい合図を待つ、という相互デッドロックになっていた。

仕様書1.20節（`docs/notes/m6n-run-boundary.md`）で、sub の
`OUT $FF=0x0C`（RECV完遂）直後の後継サイトを再解析したところ、
4条件すべて・全サンプルで例外なく、各サイトが「必ずRECVへ進む」か
「必ずSENDへ進む」かに一意に決まることが確定した。**ただし、公式sub
の実行コードがどちらへ分岐するかの選択根拠（多くの場合`$FE`/`$FF`を
一切経由しない直接再武装）は、値を見ない本手法の観測範囲外で確認
できなかった。**

**確定できなかった選択根拠を推測で埋める代わりに、確定済みの範囲
（1.19節の2つのビット）だけを新しい局面へ機械的に適用した暫定構造を
採る。** `RECV_DISPATCH`は、8バイト未満で継続する場合、
`IDLE_DISPATCH`へ戻る前に**直ちに再武装**（`OUT $FF,0x0B`。
mainが`bit1=1`を待ってスピンしている場合があるため、武装を後回しに
すると上記の相互デッドロックを再現してしまう）したうえで、
`$FE`のポーリングで`bit1`（`FE_BIT_SEND_RECV_READY`。相手がRECV役に
転じた＝応答を求めている合図）と`bit0`（`FE_BIT_RECV_DATA_READY`。
相手が続けてデータを書いた＝runが続いている合図）の両方を同時に
見張り、先に立った方へ分岐する。`bit0`が先ならRECVプリミティブの
残り手順（`RECV_BYTE_ARMED`、手順2〜7）を続ける。`bit1`が先なら
`IDLE_DISPATCH`（既存のSEND経路）に委ねる。**使っているビットは
いずれも別の文脈（1.19節）で確定済みのものであり、新しい推測を
追加していない。** ただし「RECV完遂直後に毎回この2ビットを同時
ポーリングする」という構造自体は公式subの観測された振る舞い
（直接再武装のケースは`$FE`/`$FF`を経由せず無条件に分岐する）とは
異なる**自作subの暫定的な設計選択**であり、確定した判別条件では
ない（仕様書1.20節・3節・6節16項）。

## run境界駆動への書き換え（第13版。`docs/notes/m6k-mixed-divergence.md`
##                        第10部・仕様書1.18節・1.20節・3節・6節17項）

コミット`c9f5a0f`（FDCタイムアウト分岐修正）後、混成ROMを公式環境で
実走したところ、mainの構造的一致プレフィックスは179→180件に前進し
（FDCが完走するようになった）、その先で新たな分岐点が見つかった。
**サブROMがラウンド境界を無視して受信バイトを通算8バイト貯め、
それを1.11節の固定8バイトヘッダと取り違えていた。** 1.18節が確定した
起動シーケンスの構造（可変長ラウンドのSEND→RECV往復、ラウンドごとに
応答が返る）によれば、起動シーケンス最初の3ラウンドは2バイト・
1バイト・5バイトという短い独立した要求であり、それぞれ単独で応答が
返るはずだった。ところが第11版までの`RECV_DISPATCH`は、runの継続/
終了の判別（16項のbit0/bit1同時ポーリング）こそrun境界で行っていた
ものの、**応答形式の決定（8バイト到達で即座にシーク・読み出し・
応答フェーズへ進むかどうか）は依然として通算バイト数（`HDR_PTR`が
`REQ_HDR+8`に達したか）だけで判定していた**。そのため、3ラウンドの
通算2+1+5=8バイトが「8バイトヘッダが1つ揃った」と誤認され、
sub側は256バイト応答フェーズを開始してしまう一方、mainは（本来の
短いラウンドどおり）1バイトの応答しか受け取らずに次のラウンドへ
進もうとする——**両者が同時に「送る側」になって固着する**
（main側`pc=37DC`で262,144回、sub側`pc=01B3`で262,145回のスピンで
停止することを確認した。詳細は`docs/notes/m6k-mixed-divergence.md`
第10部）。

**確定している範囲だけで直す。** runの終端（`RECV_DISPATCH`が
継続ポーリング中に`bit1=1`を観測すること、16項で既に確定済みの
判別条件）そのものを、応答をいつ・どの形式で返すかの駆動条件に
格上げする。固定バイト数（8バイト）での打ち切りを廃し、bit0が
立ち続ける限りrunは何バイトでも継続を許す。runが終わった時点で
初めて、そのrunを一つの要求として確定する。この判断に使うビット
（`bit0`＝RECVプリミティブ手順2、`bit1`＝SENDプリミティブ手順1）は
16項から変えていない。

**第29版で応答形式の対応を訂正した。** 第13版の「`RUN_LEN==8`なら
256バイト応答」という規則は撤回する。交換#3の固定8バイト要求では
FDCデータを`SECTOR_BUF`へ準備しても`RESP_ACTIVE`を立てず、内部状態
1バイト応答を保留する。続く交換#4の2バイト要求が完了したとき初めて、
準備済み`SECTOR_BUF`を`RESP_ACTIVE`へ接続する。交換#3の内部状態応答は
意味未特定であり、第30版のブラックボックス介入で挙動から再構成した観測値を
返す。意味が判明した場合はルール生成へ差し替える。

**run開始時の状態初期化（第13版で追加）。** `RECV_DISPATCH`への
進入時（＝`IDLE_DISPATCH`が`bit3=1`を観測し新しいrunが始まる時点）に
`HDR_PTR`をREQ_HDRへ、`RUN_LEN`を0へ、そして**`RESP_ACTIVE`も0へ**
明示的にリセットする。旧構造は`RESP_ACTIVE`を応答フェーズ終了時にしか
クリアしておらず、応答送信の途中でmainが送り手へ戻った場合（run長が
8でない短いラウンドが応答の合間に割り込む場合）、残留した
`RESP_ACTIVE=1`が次のrunの`SEND_DISPATCH`判定を汚す余地があった。

**受信バッファの拡張（第13版で追加）。** `REQ_HDR`の受信バッファを
8バイトから`REQ_HDR_CAPACITY`（16バイト）へ拡張した。1.18節は最大
12バイトのラウンドを確認しており、8バイト固定のままでは長いrunの
受信中にバッファをはみ出す。`RUN_LEN`が`REQ_HDR_CAPACITY`に達したら
以降は格納だけ止め（`HDR_PTR`は進めない）、カウンタ自体は`0xFF`まで
飽和させながら受信は止めない——runの継続/終了判別（bit0/bit1）を
乱さないようにするため。

**`HDR_STORE_AND_CHECK`のセマンティクス変更。** 第11版までは
「格納してZ=1なら8バイト到達」という意味を持っていたが、応答形式の
判断を通算バイト数から切り離した結果、この呼び出し元での即時判定は
不要になった。第13版では「格納して`RUN_LEN`を進めるだけ」の
サブルーチンに縮小した（上限到達時の格納スキップ・カウンタ飽和は
このサブルーチン内で完結する）。

**回帰テスト（`--fixed-byte-cutoff-test`）。** `tools/verify_l3.sh`
の規約どおり、有効時は本版で修正した旧構造（通算8バイトで打ち切る）
をそのまま復元するフラグを用意した。`tools/make_l3_test_main.py
--fixed-byte-cutoff-test`（2バイト・1バイト・5バイトの独立した
3ラウンド、値の並びは合わせると1.11節のヘッダと同じ形になる）を
使い、新実装ではPASS・このフラグを立てた版ではFAILすることを実際に
確認した。

## FDC結果/コマンドフェーズの終了判定とタイムアウト時の中止（第12版で修正）

コミット`ce3bd5b`（SENSE INTERRUPT STATUSの結果バイト数修正＋FDCステータス
待ちタイムアウト追加）を公式環境の混成ROMで実走したところ、mainの構造的
一致プレフィックスは179件のまま前進せず、sub側は「`IN $FA`を65,535回
ポーリング→タイムアウトして`OUT $F9`を記録→**タイムアウトしたのにそのまま
`IN $FB`を読む**」という3つ組を15回繰り返して測定イベント上限を食い潰して
いた。

**原因は`FDC_IN`/`FDC_OUT`の構造そのものにあった。** 旧実装はタイムアウト
時の分岐と正常時の分岐が同じ着地点（同じラベル）に合流しており、
タイムアウトを記録した**直後に無条件で`IN $FB`（またはOUT）を実行して
いた**。μPD765/8272データシートの規定では、結果フェーズのバイトを読める
のは`RQM=1`かつ`DIO=1`（bit6、FDC→CPU方向）のときだけであり、最後の結果
バイトを読み終えると`RQM=1`のまま`DIO`はCPU→FDC方向（0）に戻り、FDCは次の
コマンドバイトを待つ状態（コマンドフェーズ）に入る。旧実装は`RQM`と`DIO`の
両方を待ち条件には使っていたが、**待ちを諦めた後の分岐（タイムアウト
処理）では読み書きをせずに中止する、という設計になっていなかった**。

本版では次の3点を直す（すべてμPD765/8272データシートの規定のみを根拠とし、
`vendor/quasi88-libretro/src/fdc.c`は参照していない。経緯は
`docs/notes/fdc-datasheet-only-going-forward.md`）:

1. **タイムアウト時は読み書きしない。** `FDC_IN`/`FDC_OUT`のタイムアウト
   分岐と正常分岐を完全に分離し、タイムアウト側は`$FB`に一切触れずに戻る。
2. **結果/データフェーズが待たずに終わっていた場合も同様に中止する。**
   `FDC_IN`側で`RQM=1`かつ`DIO=0`を観測した場合（＝待つ前に既に
   コマンドフェーズへ戻っている＝呼び出し側が期待したバイトはもう無い）、
   `FDC_OUT`側で`RQM=1`かつ`DIO=1`を観測した場合（＝コマンドを受け付ける
   状態ではなく結果データが溜まっている＝呼び出し側との食い違い）は、
   タイムアウトを待たずに即座に中止する。
3. **同一コマンド内でタイムアウト／中止が繰り返し発生しないようにする。**
   RAM上に1バイトの中断フラグ（`FDC_ABORT`）を置き、FDCコマンド1つ分の
   呼び出し列（`FDC_SPECIFY`・`FDC_SENSE_INT`・`FDC_RECALIBRATE`・
   `FDC_SENSE_DRIVE_STATUS`・`FDC_SEEK`・`FDC_READ_SECTOR`の各入口）で
   クリアする。一度中断すると、そのコマンドの残りの`FDC_IN`/`FDC_OUT`
   呼び出しはポートに一切触れずに即座に戻る（ポーリングも記録も発生
   しない）ため、1コマンドあたり実際にタイムアウトのポーリングが起こる
   のは最大1回だけになる。タイムアウト回数自体も0xFFFFから
   `FDC_WAIT_TIMEOUT`（下のdocstring参照）へ大幅に縮小した。

いずれも仕様書に根拠のある値ではなく、この実装だけの判断であることを
コード中のコメントに明記した。$F9への記録（診断用マーカー）は残すが、
公式subには存在しないイベントなので適合テストに出すROMでは無効化できる
オプション（`--disable-fdc-timeout-mark`）を追加した（既定は有効のまま）。
"""

import argparse
import os
import pathlib
import sys

# M7段階0: .asm書き出し(--emit-asm)用の共通ヘルパ。tools/asm/ はこのリポジトリ
# 内のツールでpython3だけで完結する（外部依存を増やさない）。ただし本
# ファイル自身の方針（冒頭docstring）は「外部依存ゼロで、第三者が
# `python3 make_subrom.py <出力先>` だけで同じROMを再生成できる」ことなので、
# tools/asm/ を伴わずにこのファイル単体をコピーして実行してもROM生成その
# ものは動かなければならない。見つかれば使い、無ければ --emit-asm 未使用時
# は内蔵の境界記録で動作し、書出し指定時だけ分かりやすいエラーで終了する。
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

    # 単独コピーでも固定配置用の命令境界を記録する。書出し機能だけは無効。
    def note_raw_db(self, bs):
        if bs and not self._note_suppress:
            self._emit_asm.append(("raw", self.pc, len(bs), list(bs)))

    def note_data(self, bs):
        start = self.pc
        self._note_suppress += 1
        self.db(*bs)
        self._note_suppress -= 1
        if bs:
            self._emit_asm.append(("data", start, len(bs), list(bs)))

    def install_note_templates(cls, templates):
        for name, template in templates.items():
            original = getattr(cls, name)
            def wrapper(self, *args, _original=original, _template=template, **kwargs):
                start = self.pc
                self._note_suppress += 1
                try:
                    result = _original(self, *args, **kwargs)
                finally:
                    self._note_suppress -= 1
                if not self._note_suppress:
                    self._emit_asm.append(("instr", start, self.pc-start,
                                           _template(*args, **kwargs)))
                return result
            setattr(cls, name, wrapper)

    def render_asm(asm_obj, header_comment=""):
        raise RuntimeError(
            "--emit-asm には tools/asm/asm_emit.py が必要です"
            "（このファイル単体のコピーには含まれていません）")

    def count_kinds(asm_obj):
        raise RuntimeError(
            "--emit-asm には tools/asm/asm_emit.py が必要です"
            "（このファイル単体のコピーには含まれていません）")

# M7段階0（後半）陽性対照専用: 設定すると生成器本体の一部の呼び出しが
# 命令メソッド経由ではなく db() を直接呼ぶようになる（バイト列は変えない）。
# asm_selftest.sh が「コード中の生db 0件」検査自体の検出力を確かめるために使う。
_INJECT_RAW_DB = os.environ.get("PC88_ASM_INJECT_RAW_DB") == "1"

# build_subrom() が作った Asm インスタンスを main() から参照するための側路
# （--emit-asm 用。既存の呼び出し元の関数シグネチャ・戻り値は変えない）。
_LAST_ASM = None

# --------------------------------------------------------------------------
# ポート（仕様書 1.4節・1.7〜1.9節・1.12〜1.13節、および上記docstring）
# --------------------------------------------------------------------------

P_FDC_STAT = 0xFA   # IN: FDC メインステータス。bit7=RQM（仕様書1.7節）
P_FDC_DATA = 0xFB   # IN/OUT: FDC データ/コマンド
P_F8       = 0xF8   # 公開I/O実装: OUTはモータ制御、INはFDCへのTC。
                     # 第68版m7bzでWRITEデータ直後の方向を再照合し、
                     # 第15版以来の「OUTがTC」という意味付けを訂正した。
P_PIO_A    = 0xFC   # sub からは OUT で main の $FD 書き込みが IN で読める（SEND受信）
P_PIO_B    = 0xFD   # sub の OUT がここに出ると main の IN $FC に見える（RECV送信）
P_PIO_C    = 0xFE   # ハンドシェイク状態。sub は IN のみ（仕様書6節10項: subはOUTしない）
P_STROBE   = 0xF7   # 起動時ハンドシェイクで書く（仕様書1.5節・1.16節。用途は未確定）

# ---- FDCステータス待ちタイムアウトの診断用マーカー（仕様書に根拠は無い。
#      下の FDC_WAIT_TIMEOUT の docstring 参照）----
# $F9 は vendor/quasi88-libretro/src/pc88sub.c の sub_io_out() switch に
# case が無い「未デコードポート」（同ファイル実測: f4/f7/f8/fb/fc/fd/fe/ff
# のみ処理され、それ以外は verbose_io ログを出すだけで no-op として黙って
# 捨てられる）。副作用が無いことを確認した上で、タイムアウト発生を
# iolog に残すためだけに使う。
P_FDC_TIMEOUT_MARK = 0xF9
FDC_TIMEOUT_MARK_VALUE = 0xA5   # 事実上何でもよい。ポートへの到達自体が信号

# ---- FDC_ABORTが立った箇所を区別する診断用マーカー（docs/notes/
#      m7kt-abort-scene-attribution-preregistration.md の器具）。同じ
#      P_FDC_TIMEOUT_MARK（$F9）を使う——新しいポートは増やさない。
#      値そのものに意味は無く、ポートへの到達自体が信号（IN側/OUT側で
#      別の値にして、どちらで立ったかを区別するためだけに使う）----
FDC_ABORT_MARK_IN_VALUE = 0x5A   # 事実上何でもよい。ポートへの到達自体が信号
FDC_ABORT_MARK_OUT_VALUE = 0x5B  # 同上。IN側と区別するためだけに違う値にする

# ---- 起動順序で使う固定値（仕様書1.16節。4条件で1バイトも違わず一致） ----
BOOT_F7_VALUE = 0x08
BOOT_FF_VALUE = 0x91   # 1.12節の8種のフェーズコード語彙のいずれにも属さない
BOOT_F8_VALUE_1 = 0x05
BOOT_F8_VALUE_2 = 0xFF

# ---- FDC終端三つ組み（仕様書1.21節、第69版）。OUT $F8,0x07（モータ制御）
#      -> OUT $F7,0x08 -> IN $F8（TC。読み値は捨て、分岐に使わない）。 ----
F8_CONTROL_VALUE = 0x07

RQM  = 0x80   # $FA bit7
DIO  = 0x40   # $FA bit6（1='FDCからホストへ'方向）

# ---- $FF フェーズコード語彙（仕様書1.12節。SEND系/RECV系で共通） ----
PH_SEND_START_SET = 0x0F   # （sub SENDでは使わない。main SENDの語彙）
PH_SEND_START_CLR = 0x0E   # （同上）
PH_SEND_DATA_SET  = 0x09
PH_SEND_DATA_CLR  = 0x08
PH_RECV_START_SET = 0x0B
PH_RECV_START_CLR = 0x0A
PH_RECV_ACK_SET   = 0x0D
PH_RECV_ACK_CLR   = 0x0C

# ---- sub視点の $FE 待ちビットマスク（第10版。仕様書1.19節・
#      docstring「$FE 待ちのビット判定」参照。完全一致(CP)からビット
#      判定(AND)へ置き換えた。マスクは「テストするビット」、
#      *_WANT_SET は「そのビットが1になったら抜けるか(True)/
#      0になったら抜けるか(False)」）----
FE_BIT_RECV_DATA_READY = 0x01   # bit0=1: RECVプリミティブ手順2(20→21 / 28→21)。0例外
FE_RECV_DATA_READY_WANT_SET = True
FE_BIT_RECV_ACK_DONE   = 0x01   # bit0=0: RECVプリミティブ手順6(41→40)。0例外
FE_RECV_ACK_DONE_WANT_SET = False
FE_BIT_SEND_RECV_READY = 0x02   # bit1=1: SENDプリミティブ手順1(00→02)。0例外
FE_SEND_RECV_READY_WANT_SET = True
FE_BIT_SEND_ACK_DONE   = 0x04   # bit2=1: SENDプリミティブ手順4(12⇄14。bit1=0も同格だがbit2採用)。0例外
FE_SEND_ACK_DONE_WANT_SET = True
FE_BIT_SEND_STATUS_CLEAR = 0x04  # bit2=0: SENDプリミティブ手順6(「境界的な待ち」)。定常サイトで0例外
FE_SEND_STATUS_CLEAR_WANT_SET = False

# ---- アイドル判別（上のdocstring「アイドル判別のビット化」節を参照。
#      第8版で追加、第10版でビット判定へ置き換え） ----
FE_BIT_IDLE_RECV = 0x08   # 確定: bit3=1。1.17節「アイドル待ち(pc=00CC)」の到達条件(4条件252件で例外なし)
FE_BIT_IDLE_SEND = FE_BIT_SEND_RECV_READY  # 未確定: bit1=1。SENDプリミティブ手順1と同じビットからの類推(pc=00CC自体では裏付け無し)

# --------------------------------------------------------------------------
# ごく小さな Z80 アセンブラ（src/l1_ipl/make_ipl_rom.py の Asm を踏襲）
# --------------------------------------------------------------------------


class Asm:
    def __init__(self, org=0x0000):
        self.code = bytearray()
        self.org = org
        self.labels = {}
        self.fixups = []
        # m7an: 命令1個ぶんの発行(db()の1呼び出し)ごとに(開始位置,バイト数)
        # を記録する。すべての命令メソッドは自分の全バイトを1回のdb()
        # 呼び出しで出す実装になっているため、これは「命令の境界」と一致する
        # （オペコードとオペランドをまたいで別々のdb()に分けているのは
        # `_abs`/`_rel`を使う分岐系だけで、そちらはfixups側で1バイト単位
        # まで正確に追える。両方をfind_fetch_window_straddlesで併用する）。
        self.instr_spans = []
        # M7段階0・--emit-asm用（既定は空リストのまま集めるだけで、
        # 書き出さなければ既存のバイト生成には一切影響しない）。
        self._emit_asm = []
        self._note_suppress = 0

    @property
    def pc(self):
        return self.org + len(self.code)

    def label(self, name):
        if name in self.labels:
            raise ValueError(f"ラベル重複: {name}")
        self.labels[name] = self.pc

    def db(self, *bs):
        if bs:
            self.instr_spans.append((len(self.code), len(bs)))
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

    def dw_imm(self, nn):
        self.db(nn & 0xFF, (nn >> 8) & 0xFF)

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
            else:
                delta = addr - (self.org + pos + 1)
                if not -128 <= delta <= 127:
                    raise ValueError(f"相対ジャンプが届かない: {name} ({delta})")
                self.code[pos] = delta & 0xFF

    # ---- 命令 ----
    def ex_sp_hl(self): self.db(0xE3)
    def ld_e_hl(self): self.db(0x5E)
    def ld_l_hl(self): self.db(0x6E)
    def bit0_d(self): self.db(0xCB, 0x42)
    def bit6_e(self): self.db(0xCB, 0x73)
    def res6_e(self): self.db(0xCB, 0xB3)
    def res7_e(self): self.db(0xCB, 0xBB)
    def set7_e(self): self.db(0xCB, 0xFB)
    def rrca(self): self.db(0x0F)
    def bit7_e(self): self.db(0xCB, 0x7B)
    def res7_l(self): self.db(0xCB, 0xBD)
    def di(self):        self.db(0xF3)
    def ei(self):         self.db(0xFB)
    def im0(self):        self.db(0xED, 0x46)
    def im1(self):        self.db(0xED, 0x56)
    def rst(self, n):    self.db(0xC7 + n)
    def reti(self):       self.db(0xED, 0x4D)
    def ret(self):        self.db(0xC9)
    def ld_bc_imm(self, n): self.db(0x01, n & 0xFF, (n >> 8) & 0xFF)
    def ldir(self):       self.db(0xED, 0xB0)
    def inc_e(self):      self.db(0x1C)
    def dec_bc(self):     self.db(0x0B)
    def or_c(self):       self.db(0xB1)
    def ex_de_hl(self):   self.db(0xEB)
    def nop(self):        self.db(0x00)
    def inc_hl(self):     self.db(0x23)
    def dec_b(self):      self.db(0x05)
    def inc_c(self):      self.db(0x0C)
    def ld_a_hl(self):    self.db(0x7E)
    def ld_hl_a(self):    self.db(0x77)
    def ld_a_b(self):     self.db(0x78)
    def ld_a_c(self):     self.db(0x79)
    def ld_b_a(self):     self.db(0x47)
    def ld_c_a(self):     self.db(0x4F)
    def ld_c_n(self, n):  self.db(0x0E, n)
    def ld_d_c(self):     self.db(0x51)
    def ld_d_b(self):     self.db(0x50)
    def ld_e_b(self):     self.db(0x58)
    def cp_b(self):       self.db(0xB8)   # CP B（第68版: 1.37節の待受値照合）
    # ---- 第52版・m7ap: 要求グループ決定関数のテーブル駆動化で使う命令 ----
    def ld_a_de(self):    self.db(0x1A)   # LD A,(DE)
    def cp_hl(self):      self.db(0xBE)   # CP (HL)
    def cp_c(self):       self.db(0xB9)   # CP C
    def ld_l_a(self):     self.db(0x6F)   # LD L,A（第54版・m7av: 256境界整列バッファの添字）
    def inc_l(self):      self.db(0x2C)   # INC L（同上。256境界で自然に巻き戻る）
    # ---- 第55版・m7aw: 交換#14 READ準備のテーブル駆動化で使う命令 ----
    def ld_de_a(self):    self.db(0x12)   # LD (DE),A
    def inc_de2(self):    self.db(0x13)   # INC DE（inc_deと同義。既存名の重複を避ける）
    def xor_b(self):      self.db(0xA8)   # XOR B
    def xor_a(self):      self.db(0xAF)   # XOR A（A=0。フェッチ窓予算の節約）
    def add_a_h(self):    self.db(0x84)   # ADD A,H（任意番地の読み終端）
    def ld_h_l(self):     self.db(0x65)   # LD H,L（受信番地のバイト順交換）
    def add_a_b(self):    self.db(0x80)   # ADD A,B
    def add_a_n(self, n): self.db(0xC6, n)  # ADD A,n（第223版: 読み終わり位置の上位バイト）
    def ld_a_h(self):     self.db(0x7C)   # LD A,H（第223版）
    def cp_d(self):       self.db(0xBA)   # CP D（第223版）
    def cp_h(self):       self.db(0xBC)   # CP H（第223版）
    def srl_b(self):      self.db(0xCB, 0x38)   # SRL B（第223版）
    def rlca(self):       self.db(0x07)   # RLCA
    def rra(self):        self.db(0x1F)   # RRA（第56版・m7ax: 論理トラック>>1）
    def ld_b_n(self, n):  self.db(0x06, n)  # LD B,n（ld_bと同義の明示名）
    def inc_de(self):     self.db(0x13)   # INC DE
    def push_af(self):    self.db(0xF5)
    def pop_af(self):     self.db(0xF1)
    def push_bc(self):    self.db(0xC5)
    def pop_bc(self):     self.db(0xC1)
    def push_hl(self):    self.db(0xE5)
    def pop_hl(self):     self.db(0xE1)
    def push_de(self):    self.db(0xD5)
    def pop_de(self):     self.db(0xD1)
    def dec_de(self):     self.db(0x1B)   # DEC DE（フラグは変化しない。ゼロ判定は別途 LD A,D / OR E で行う）
    def ld_a_d(self):     self.db(0x7A)
    def ld_l_n(self, n): self.db(0x2E, n)
    def ld_h_n(self, n):  self.db(0x26, n)   # LD H,n（256境界整列バッファの上位。LD HL,nnより1バイト短い）
    def ld_d_a(self):     self.db(0x57)   # LD D,A（論理トラックの退避。FDC_BEGIN/OUTはDEを保存する）
    def ld_a_e(self):     self.db(0x7B)   # LD A,E（第18版で追加。FDCルーチンのドライブ番号引数化に使う）
    def ld_de_a(self):    self.db(0x12)   # LD (DE),A
    def ld_e_a(self):     self.db(0x5F)   # LD E,A
    def or_e(self):        self.db(0xB3)
    def cp_e(self):        self.db(0xBB)   # CP E
    def or_a(self):        self.db(0xB7)   # OR A（キャリーを0にするためだけに使う）
    def sbc_hl_de(self):    self.db(0xED, 0x52)   # SBC HL,DE（ED 42はSBC HL,BC。取り違え注意）
    # ---- M7段階0後半: 素の db() 直書きだった命令をメソッド化 ----
    def res0_hl(self):     self.db(0xCB, 0x86)   # RES 0,(HL)
    def set0_hl(self):     self.db(0xCB, 0xC6)   # SET 0,(HL)
    def inc_hl_mem(self):  self.db(0x34)         # INC (HL)
    def ld_a_l(self):      self.db(0x7D)         # LD A,L
    def ld_h_a(self):      self.db(0x67)         # LD H,A
    def dec_l(self):       self.db(0x2D)         # DEC L
    def scf(self):         self.db(0x37)         # SCF
    def ret_z(self):       self.db(0xC8)         # RET Z
    def ret_c(self): self.db(0xD8)
    def ret_nz(self):      self.db(0xC0)         # RET NZ
    def ld_d_n(self, n):   self.db(0x16, n)      # LD D,n
    def add_hl_de(self):   self.db(0x19)         # ADD HL,DE
    def dec_c(self):       self.db(0x0D)         # DEC C
    def xor_n(self, n):    self.db(0xEE, n)      # XOR n

    def ld_a(self, n):    self.db(0x3E, n)
    def ld_b(self, n):    self.db(0x06, n)
    def ld_c(self, n):    self.db(0x0E, n)
    def ld_e(self, n):    self.db(0x1E, n)   # LD E,n（第18版で追加。FDCルーチンのドライブ番号引数化に使う）
    def and_a(self, n):   self.db(0xE6, n)
    def sbc_a_a(self):    self.db(0x9F)
    def ld_h_c(self): self.db(0x61)
    def ld_hl_b(self): self.db(0x70)
    def ld_hl_d(self): self.db(0x72)
    def ld_hl_e(self): self.db(0x73)
    def ld_hl_c(self): self.db(0x71)
    def or_b(self): self.db(0xB0)
    def and_reg_a(self): self.db(0xA7)
    def or_hl(self): self.db(0xB6)
    def and_hl(self):     self.db(0xA6)   # AND (HL)（第223版: 論理トラック変換フラグの判定）
    def or_n(self, n):    self.db(0xF6, n)
    def cp_n(self, n):    self.db(0xFE, n)
    def ld_sp(self, nn):  self.db(0x31, nn & 0xFF, (nn >> 8) & 0xFF)
    def ld_de_imm(self, nn): self.db(0x11, nn & 0xFF, (nn >> 8) & 0xFF)
    def ld_hl_imm(self, nn): self.db(0x21, nn & 0xFF, (nn >> 8) & 0xFF)
    def ld_hl_mem(self, addr): self.db(0x2A, addr & 0xFF, (addr >> 8) & 0xFF)  # LD HL,(nn)
    def ld_mem_hl(self, addr): self.db(0x22, addr & 0xFF, (addr >> 8) & 0xFF)  # LD (nn),HL
    def ld_a_mem(self, addr):  self.db(0x3A, addr & 0xFF, (addr >> 8) & 0xFF)  # LD A,(nn)
    def ld_mem_a(self, addr):  self.db(0x32, addr & 0xFF, (addr >> 8) & 0xFF)  # LD (nn),A
    def ld_hl(self, name):   self.db(0x21); self._abs(name)
    def call(self, name):    self.db(0xCD); self._abs(name)
    def call_z(self, name):  self.db(0xCC); self._abs(name)
    def jp(self, name):      self.db(0xC3); self._abs(name)
    def jp_hl(self):         self.db(0xE9)   # JP (HL)
    def jp_nz(self, name):   self.db(0xC2); self._abs(name)   # JP NZ,nn（第13版で追加。相対ジャンプが届かない遠方分岐用）
    def jp_c(self, name):    self.db(0xDA); self._abs(name)
    def jp_z(self, name):    self.db(0xCA); self._abs(name)   # JP Z,nn
    def jr(self, name):      self.db(0x18); self._rel(name)
    def jr_nz(self, name):   self.db(0x20); self._rel(name)
    def jr_z(self, name):    self.db(0x28); self._rel(name)
    def jr_nc(self, name):   self.db(0x30); self._rel(name)   # JR NC,e（第13版で追加。run長カウンタの上限判定に使う）
    def jr_c(self, name):    self.db(0x38); self._rel(name)
    def inc_a(self):         self.db(0x3C)   # INC A（第13版で追加）
    def dec_a(self):         self.db(0x3D)   # DEC A（第44版、高速バルクの256件ブロック数）
    def djnz(self, name):    self.db(0x10); self._rel(name)

    def in_port(self, port):
        """IN A,(port)"""
        self.db(0xDB, port)

    def out_a(self, port):
        """OUT (port),A（A の値をそのまま出す。記録はしない——l3は
        OUT列比較の対象ではなく、末端(main の IN $FD)だけが適合条件
        （仕様書5.1節））。"""
        self.db(0xD3, port)

    def out_imm(self, port, value):
        self.ld_a(value)
        self.out_a(port)


# --------------------------------------------------------------------------
# M7段階0・--emit-asm: 命令メソッド名 → z80text.py が読めるテキストへの
# 変換テーブル。tools/asm/asm_emit.py 参照（make_ipl_rom.py と同じ方式）。
# ここに無いメソッド、および db() を直接呼んでいる箇所は素の db 疑似命令
# として書き出される（out_imm など、既にテンプレート化した2命令の組み
# 合わせで済むものはここに入れていない——二重に記録されるのを避けるため）。
# --------------------------------------------------------------------------
_ASM_TEMPLATES = {
    "ex_sp_hl": lambda: "EX (SP),HL",
    "ld_e_hl": lambda: "LD E,(HL)",
    "ld_l_hl": lambda: "LD L,(HL)",
    "bit0_d": lambda: "BIT 0,D",
    "bit6_e": lambda: "BIT 6,E",
    "res6_e": lambda: "RES 6,E",
    "res7_e": lambda: "RES 7,E",
    "set7_e": lambda: "SET 7,E",
    "rrca": lambda: "RRCA",
    "ld_de_a": lambda: "LD (DE),A",
    "bit7_e": lambda: "BIT 7,E",
    "res7_l": lambda: "RES 7,L",
    "di": lambda: "DI",
    "ei": lambda: "EI",
    "im0": lambda: "IM 0",
    "im1": lambda: "IM 1",
    "rst": lambda n: f"RST {n}",
    "reti": lambda: "RETI",
    "ret": lambda: "RET",
    "ld_bc_imm": lambda n: f"LD BC,{n}",
    "ldir": lambda: "LDIR",
    "inc_e": lambda: "INC E",
    "dec_bc": lambda: "DEC BC",
    "or_c": lambda: "OR C",
    "ex_de_hl": lambda: "EX DE,HL",
    "ret_c": lambda: "RET C",
    "ret_nz": lambda: "RET NZ",
    "nop": lambda: "NOP",
    "inc_hl": lambda: "INC HL",
    "dec_b": lambda: "DEC B",
    "inc_c": lambda: "INC C",
    "ld_a_hl": lambda: "LD A,(HL)",
    "ld_hl_a": lambda: "LD (HL),A",
    "ld_a_b": lambda: "LD A,B",
    "ld_a_c": lambda: "LD A,C",
    "ld_b_a": lambda: "LD B,A",
    "ld_c_a": lambda: "LD C,A",
    "ld_c_n": lambda n: f"LD C,{hex8(n)}",
    "ld_d_c": lambda: "LD D,C",
    "ld_d_b": lambda: "LD D,B",
    "ld_e_b": lambda: "LD E,B",
    "cp_b": lambda: "CP B",
    "ld_a_de": lambda: "LD A,(DE)",
    "cp_hl": lambda: "CP (HL)",
    "cp_c": lambda: "CP C",
    "ld_l_a": lambda: "LD L,A",
    "inc_l": lambda: "INC L",
    "ld_de_a": lambda: "LD (DE),A",
    "inc_de2": lambda: "INC DE",
    "xor_b": lambda: "XOR B",
    "xor_a": lambda: "XOR A",
    "add_a_b": lambda: "ADD A,B",
    "add_a_h": lambda: "ADD A,H",
    "ld_h_l": lambda: "LD H,L",
    "rlca": lambda: "RLCA",
    "rra": lambda: "RRA",
    "ld_b_n": lambda n: f"LD B,{hex8(n)}",
    "inc_de": lambda: "INC DE",
    "push_af": lambda: "PUSH AF",
    "pop_af": lambda: "POP AF",
    "push_bc": lambda: "PUSH BC",
    "pop_bc": lambda: "POP BC",
    "push_hl": lambda: "PUSH HL",
    "pop_hl": lambda: "POP HL",
    "push_de": lambda: "PUSH DE",
    "pop_de": lambda: "POP DE",
    "dec_de": lambda: "DEC DE",
    "ld_a_d": lambda: "LD A,D",
    "ld_a_h": lambda: "LD A,H",
    "cp_d": lambda: "CP D",
    "cp_h": lambda: "CP H",
    "srl_b": lambda: "SRL B",
    "add_a_n": lambda n: f"ADD A,{hex8(n)}",
    "ld_d_a": lambda: "LD D,A",
    "ld_l_n": lambda n: f"LD L,{hex8(n)}",
    "ld_h_n": lambda n: f"LD H,{hex8(n)}",
    "ld_a_e": lambda: "LD A,E",
    "ld_e_a": lambda: "LD E,A",
    "or_e": lambda: "OR E",
    "cp_e": lambda: "CP E",
    "or_a": lambda: "OR A",
    "sbc_hl_de": lambda: "SBC HL,DE",
    "ld_a": lambda n: f"LD A,{hex8(n)}",
    "ld_b": lambda n: f"LD B,{hex8(n)}",
    "ld_c": lambda n: f"LD C,{hex8(n)}",
    "ld_e": lambda n: f"LD E,{hex8(n)}",
    "and_a": lambda n: f"AND {hex8(n)}",
    "ld_h_c": lambda: "LD H,C",
    "ld_hl_b": lambda: "LD (HL),B",
    "ld_hl_d": lambda: "LD (HL),D",
    "ld_hl_e": lambda: "LD (HL),E",
    "ld_hl_c": lambda: "LD (HL),C",
    "or_b": lambda: "OR B",
    "and_reg_a": lambda: "AND A",
    "or_hl": lambda: "OR (HL)",
    "and_hl": lambda: "AND (HL)",
    "sbc_a_a": lambda: "SBC A,A",
    "or_n": lambda n: f"OR {hex8(n)}",
    "cp_n": lambda n: f"CP {hex8(n)}",
    "ld_sp": lambda nn: f"LD SP,{hex16(nn)}",
    "ld_de_imm": lambda nn: f"LD DE,{hex16(nn)}",
    "ld_hl_imm": lambda nn: f"LD HL,{hex16(nn)}",
    "ld_hl_mem": lambda addr: f"LD HL,({hex16(addr)})",
    "ld_mem_hl": lambda addr: f"LD ({hex16(addr)}),HL",
    "ld_a_mem": lambda addr: f"LD A,({hex16(addr)})",
    "ld_mem_a": lambda addr: f"LD ({hex16(addr)}),A",
    "ld_hl": lambda name: f"LD HL,{name}",
    "call_z": lambda name: f"CALL Z,{name}",
    "call": lambda name: f"CALL {name}",
    "jp": lambda name: f"JP {name}",
    "jp_hl": lambda: "JP (HL)",
    "jp_nz": lambda name: f"JP NZ,{name}",
    "jp_c": lambda name: f"JP C,{name}",
    "jp_z": lambda name: f"JP Z,{name}",
    "jr": lambda name: f"JR {name}",
    "jr_nz": lambda name: f"JR NZ,{name}",
    "jr_z": lambda name: f"JR Z,{name}",
    "jr_nc": lambda name: f"JR NC,{name}",
    "jr_c": lambda name: f"JR C,{name}",
    "inc_a": lambda: "INC A",
    "dec_a": lambda: "DEC A",
    "djnz": lambda name: f"DJNZ {name}",
    "in_port": lambda port: f"IN A,({hex8(port)})",
    "out_a": lambda port: f"OUT ({hex8(port)}),A",
    "res0_hl": lambda: "RES 0,(HL)",
    "set0_hl": lambda: "SET 0,(HL)",
    "inc_hl_mem": lambda: "INC (HL)",
    "ld_a_l": lambda: "LD A,L",
    "ld_h_a": lambda: "LD H,A",
    "dec_l": lambda: "DEC L",
    "scf": lambda: "SCF",
    "ret_z": lambda: "RET Z",
    "ld_d_n": lambda n: f"LD D,{hex8(n)}",
    "add_hl_de": lambda: "ADD HL,DE",
    "dec_c": lambda: "DEC C",
    "xor_n": lambda n: f"XOR {hex8(n)}",
}
install_note_templates(Asm, _ASM_TEMPLATES)


# --------------------------------------------------------------------------
# RAM 配置（サブ側は 0x4000-0x7FFF のみ書き込み可。vendor sub_mem_write）
# --------------------------------------------------------------------------

# 第50版: STACK は元0x6000だったが、BULK_DATA(0x4400)+第3READ(16セクタ=
# 0x1000バイト、0x5200開始)の書き込み範囲0x5200-0x6200の内側に位置しており、
# 第3READのデータフェーズでスタック（戻り番地を含む）を上書きしていた
# （書き込み可能範囲は上のコメントどおり0x4000-0x7FFFのみで、BULK_DATAは
# 末尾0x7400まで使うため、空きは0x7400-0x7FFFしか無い）。docs/notes/
# m7ak-exchange14-read3-stack-overlap.md参照。書き込み専用領域の外
# （0x7400-0x7FFF）の上端へ逃がす。
# 第246版・B126: 状態/ヘッダは7F80〜7FBF、スタックは7FC0〜7FFF（64B）。
STACK      = 0x7FFE
# 第223版・1.36b節: 読み要求 0x02 の P1 は読むセクタの数で、データは
# 256×P1 バイト続けて main へ渡る（P1 は最大16、16セクタ/トラック）。
# 範囲外の P1（0 や 17 以上）は 17 セクタぶん読もうとして必ず失敗させる
# （下の _general_read_request 参照）ので、バッファは 17 セクタ要る。
# 1.36cに従い0x5000から置く。最大17セクタは0x60FFまで。
# 単発READ（交換#3/#6/#11/#14の初回）は
# いずれも高速バルクの READ より前に読み、送り終えている。バルクの READ が
# ここを上書きするのは、その後である。
SECTOR_BUF = 0x5000    # セクタ読み出しバッファ（256境界に整列。最大17セクタ）
SECTOR_BUF_MAX_SECTORS = 17
# ---- 第13版でREQ_HDRの領域を8バイトから拡張（下のREQ_HDR_CAPACITY参照）。
#      1.36c: 実行コード用領域と読み・起動バルクの外へ置く。
#      固定入口追加時: 状態ページの空きへ集め、STATE_ACCESSを共用する。 ----
REQ_HDR    = 0x7FB0    # 要求ヘッダの受信バッファ（先頭REQ_HDR_CAPACITYバイトまで格納）
REQ_HDR_CAPACITY = 16  # 第13版で8→16へ拡張。1.18節の最大12バイトのラウンドに余裕を持たせる

# ---- ディスパッチャの進行状態（第9版で追加。上のdocstring「プリミティブ
#      1回ごとにディスパッチャへ戻る」参照）----
HDR_PTR     = 0x7F80   # 状態ページの基点。旧受信ポインタは故障注入版の初期化だけに残す
RESP_PTR    = 0x7F82   # 2バイト: 応答送信中の読み出し位置(SECTOR_BUF..SECTOR_BUF+256)
RESP_ACTIVE = 0x7F84   # 1バイト: 0=応答フェーズでない、非0=応答送信中
# ---- 第12版で追加。FDC_IN/FDC_OUTが「タイムアウトした／待たずに相手が
#      フェーズを終えていた」ことを検出したら1を立てる。同一FDCコマンド
#      呼び出し列の残りのFDC_IN/FDC_OUTはこれを見て即座に戻り、ポートに
#      触れない（上のモジュールdocstring「FDC結果/コマンドフェーズの
#      終了判定とタイムアウト時の中止」節参照）。仕様書に根拠の無い、
#      この実装だけの判断。 ----
FDC_ABORT   = 0x7F85   # 1バイト: 0=正常、非0=このFDCコマンドは中断済み
# ---- 第13版で追加。RECV完遂ごとにインクリメントする「run内で受け取った
#      バイト数」のカウンタ。REQ_HDR_CAPACITY到達後は格納だけ止めるが
#      カウンタ自体は0xFFで飽和するまで増え続ける（上のモジュールdocstring
#      「run境界駆動への書き換え」節参照）。 ----
RUN_LEN     = 0x7F86   # 1バイト: 現在のrunで受け取ったバイト数（run開始時に0へ初期化）
# ---- 第29版で追加。交換#3ではSECTOR_BUFを直接RESP_ACTIVEへ接続せず、
#      内部状態1バイトの応答を先に返す。続く交換#4の2バイト要求が完了した
#      時点でSECTOR_BUFの256バイト応答を開始する。 ----
SECTOR_READY = 0x7F87  # 1バイト: 交換#4へ渡す256バイトがSECTOR_BUFに準備済み
EXCHANGE3_RESPONSE_PENDING = 0x7F88  # 1バイト: 交換#3の内部状態応答が未送信
ROUND0_RESPONSE_PENDING = 0x7F89  # 1バイト: 起動系列最初の観測応答が未送信
EXCHANGE3_REQUEST_ACTIVE = 0x7F8A  # 1バイト: 第32版の2/5/1分節要求を受信中
BOOT_SINGLE_RESPONSE_COUNT = 0x7F8B  # 1バイト: 起動時交換順序（値に依存しない）
BOOT_READ_PAIR_STAGE = 0x7F8C  # 1バイト: 0=交換#3/#4中, 1=交換#6待ち, 2=交換#7待ち, 3=交換#11待ち, 4=交換#12待ち, 5=完了
REQ_H = 0x7F8D       # 第42版: READ DATAのH。交換#11以外は0
REQ_UNIT_HEAD = 0x7F8E  # 第42版: drive=0 | (REQ_H bit0 << 2)
BULK_BLOCKS = 0x7F8F    # 第44版: 高速バルクの残り256件ブロック数
BULK_DEST = 0x7F90      # 2バイト: 交換#14複数セクタREADの格納先
BULK_SECTORS = 0x7F92   # 1バイト: 同READのデータ部セクタ数
BULK_EOT = 0x7F93       # 1バイト: 同READのEOT
BULK_C = 0x7F94         # 1バイト: 同READのC/SEEK対象
BULK_H = 0x7F95         # 1バイト: 同READのH
BULK_R = 0x7F96         # 1バイト: 同READの開始R
BULK_UNIT_HEAD = 0x7F97 # 1バイト: 同READのunit/head
BULK_DATA = 0x4400      # 第2〜第5 READを連続保持（末尾0x7400）
# 第246版・B126追補: 0x11は読みデータ領域の先頭256Bを共有する。
# 1要求ずつ完了し、WRITEへ移った時点で未消費READは放棄する（1.35a/1.36c）。
WRITE_BUF_RANGES = ((SECTOR_BUF, SECTOR_BUF + 256),)
WRITE_BUF = WRITE_BUF_RANGES[0][0]
WRITE_BUF_END = WRITE_BUF_RANGES[-1][1]
assert sum(hi - lo for lo, hi in WRITE_BUF_RANGES) == 256
assert SECTOR_BUF & 0xFF == 0 and SECTOR_BUF >= BULK_DATA
# 旧WRITE_IDX/PREV/TMP/PREV2の7F98〜7F9A・7FA2は未使用。
# ---- 第55版・m7aw: 交換#14のREAD準備をテーブル駆動にしたときの作業領域。
# ROM上の6バイトエントリ(c_pos, r_pos, sectors, dest_lo, dest_hi, h_xor)を
# ここへ複写してから使う。 ----
BR_CPOS = 0x7F9C
BR_RPOS = 0x7F9D
BR_SECT = 0x7F9E
BR_DEST = 0x7F9F        # 2バイト
BR_HXOR = 0x7FA1
# ---- 第69版・m7bw: window(a)のrun先頭と飽和位置。
# REQ_HDR/RUN_LENとは独立させる。第70版・m7byではm7bxの20標本で等価だった
# 5規則のうちREAD完走履歴を選ぶ。K00列Bは既存の交換#3状態機械が
# READ完走後・累積8件目として一意に到達するため、追加RAMなしで結線する。 ----
WINDOW_RUN_POS = 0x7FA3
WINDOW_RUN_HEAD = 0x7FA4
LAST_ST0 = 0x7FA5        # 1バイト: 直前の結果フェーズの1件目(ST0)。m7lm
WRITE_LAST_S = 0x7FA7   # 直前の単発受信。WRITE要求の前置Sを検証する
# 第223版・1.36b節: 直前READで読む（＝mainへ渡す）データの終わりの上位バイト。
# SECTOR_BUFは256境界に整列しているので、送信位置の上位バイトがこれに
# 達したところで 256×セクタ数 を送り終えている。FDC_READ_SECTORS が書く。
READ_END_HI = 0x7FA8
# 第223版・1.36b節「main が 256×P1 を超えて受け取ろうとしても、それ以上は
# 渡らない」: 一般READのデータ応答（1.37節の 0x12 で開始）を始めたら非0に
# する。非0の間は、データを送り終えたあとの main の受信要求に何も送らない。
# 1.36cの復帰入口では、次のREAD後の0x06を待つ間の早すぎる応答も抑止する。
# 次に main から受信したとき（RESET_HDR_RUN）0に戻す。
DATA_RESPONSE_CLOSED = 0x7FA9
ENTRY_REQUEST_ACTIVE = 0x7FAA  # 00EDの1要求実行中だけ非0。MAIN_LOOPで初期化
# 第223版・1.36a節: 0x17,m で受けた m をそのまま保持する（0=未受信）。
# 読み要求の論理トラック変換は、ドライブ1（m bit0）／ドライブ2（m & 0x0E）で決める。
LOGICAL_TRACK_FLAGS = 0x7FA6
# 1.36c: 常駐作業域はコード用領域・読みバッファ・起動バルクと分離する。
# 状態とヘッダは7F80〜7FBF。固定入口7F0B〜7F13とスタックを避ける。
STACK_BOTTOM = 0x7FC0
STACK_REQUIRED = 32  # 02D5→READ→FDC_WAIT→状態アクセス28B + 割込み4B
assert HDR_PTR == 0x7F80 and REQ_HDR + REQ_HDR_CAPACITY <= STACK_BOTTOM
assert STACK_BOTTOM <= STACK - STACK_REQUIRED and STACK <= 0x7FFF
assert WRITE_BUF == SECTOR_BUF and WRITE_BUF_END == SECTOR_BUF + 256
# 第55版・m7aw: 交換#14のREAD準備表。**ここが唯一の定義**である。
# 呼び出し側と表本体の両方がこれを見る（第55版の最初の実装では両方に
# タプルを書いてしまい、呼び出し側の値は使われない死んだ複製になっていた
# ——故障注入がその死んだ側に当たって「壊したのにROMが1バイトも変わらない」
# という形で顕在化した。単一定義にして再発を止める）。
# 1エントリ: (c_pos, r_pos, sectors, dest, h_xor)
BULK_READ_TABLE = (
    (2, 3, 14, BULK_DATA, 1),
    (2, 1, 16, BULK_DATA + 14 * 256, 0),
    (1, 1, 16, BULK_DATA + 30 * 256, 1),
    (1, 1, 2, BULK_DATA + 46 * 256, 0),
)
# WRITE_C(0x431B) は第54版で「直前SEEKの目的シリンダ」を保持していたが、
# 第56版・m7axで C を制御レコード（データ部の直前2バイト目の論理トラック）から
# 導くようにしたため不要になり削除した。番地は第67版・m7bjで
# POST_BULK_ACTIVEとして再利用する。
POST_BULK_ACTIVE = 0x7F9B  # 第67版・1.36節: BULK_SEND完了後にのみ非0にする。
# 1.36節の先頭バイト表引き（0x02→run長5）は「バルク直後」の受信runで
# 実測したものであり、起動時の交換#6/#7/#11/#12/#14（stage==5到達前、
# または交換#14自身の12バイト要求。BOOT_READ_PAIR_STAGEだけではbulk前後を
# 区別できない——交換#14の12バイト要求自体もstage==5の間に来る）と
# 先頭バイトが衝突すると、bulk起動前の起動シーケンスを誤って打ち切って
# しまう（公式main実走でbulk自体が0件になる形で発覚。診断は
# docs/notes/m7bk-post-bulk-cutoff-scope.md）。BULK_SENDが実際に完了した
# 後にだけ1を立て、1.36節の打ち切りをこのフラグでも限定する。
# 第68版・1.37節で実測したバルク後最初のREADでは0x06→0x12の順を
# 厳密に待つため、1（最初のREAD前）→0x06（0x06待ち）→0x12（0x12待ち）
# →0xFF（交換完了）の段階値として再利用する。一般READ完了時には毎回
# 0x06へ再アームする（後続READにも同じ交換を適用する実装上の選択であり、
# 1.37節の実測範囲を越える）。1.36節側は非0だけを検査するので、後続
# 段階でもバルク後ゲートは維持される。
BULK_POSITION1_OBSERVED_RESPONSE = int(
    os.environ.get("PC88_BULK_POSITION1_CANDIDATE", "136"), 0) & 0xFF
# 第61版・m7bc: バルクのプリアンブル3件目の**$FD側**（main IN $FC）の値。
# 1件目・2件目の$FD側は実測で0x00だったが、3件目は近傍のどのバイトとも
# 一致しなかった。BULK_POSITION1と同じ**ブラックボックス介入（候補総当たり）**
# で決めた。**256候補の総当たりで114だけが当たり**——他の255候補は
# `main IN $FC` の一致プレフィックスが781で止まるのに対し、114だけが
# 自作が出す全イベント(6414件)まで一致した。値の意味は未確定。
# -1 を渡すと「従来どおり$FC側と同じ値を書く」（介入用）。
# 第62版・m7bd: 一時的な診断。未デコードポート$F9へ、単発応答の判定に
# 入った時点のRUN_LENを出す。既定は無効（公式subには存在しないイベントなので
# 適合テストに出すROMには入れない。docs/PLAN.md「診断上の注意」）。
DEBUG_RUNLEN_MARK = os.environ.get("PC88_DEBUG_RUNLEN_MARK", "0") not in ("0", "", "no")
BULK_POSITION3_FD_CANDIDATE = int(
    os.environ.get("PC88_BULK_POSITION3_FD_CANDIDATE", "114"), 0)
# 第53版・m7aq: 既定を1→4へ上げた。m7ap でフェッチ窓(0x0800)の超過を
# 解消した結果、READ#3〜#5が初めて実行できるようになり、混成ROM実走で
# main `IN $FD` の先頭一致が 1282(LIMIT=1) → 3330(2) → 5378(3) →
# **5635/5635 全件一致(4)** まで伸びた。tools/conform_l3.sh の[混成]が
# tests/conformance/expected.tsv を変更せずに件数・SHA-256とも合格する
# （＝適合条件1を満たす）。m7ak が既定を上げない理由に挙げた「測定が
# 無限ループ的に長引く」問題は、READ#4/#5が完走するようになったことで
# 解消している（LIMIT=4の実走はLIMIT=1より短い）。
BULK_READ_INTERVENTION_LIMIT = int(
    os.environ.get("PC88_BULK_READ_INTERVENTION_LIMIT", "4"), 0)
EXCHANGE3_OBSERVED_RESPONSE = 0xC0
ROUND0_OBSERVED_RESPONSE = 0x3F
# 後続単発応答は、m7hで確定した要求グループ→応答グループの決定関数。
# 要求グループのサイト種別はsubから観測できないが、観測9グループの要求内容は
# 相互にすべて異なるため、外部プロトコルとして見える要求内容の完全一致で実装する。
OBSERVED_SINGLE_RESPONSE_BY_REQUEST = (
    ((0x00, 0x07), 0x3F),  # 要求グループ1 → 応答グループ1
    ((0x06,), 0x80),  # 要求グループ2 → 応答グループ2
    ((0x0B, 0x07, 0x5F, 0x00, 0x01), 0x77),  # 要求グループ3 → 応答グループ3
    ((0x17, 0x0F, 0x02, 0x01, 0x00, 0x00, 0x01, 0x06), 0xC0),  # 要求グループ4 → 応答グループ4
    ((0x02, 0x01, 0x00, 0x00, 0x02, 0x06), 0xC0),  # 要求グループ5 → 応答グループ4
    ((0x0B, 0x07, 0xEF, 0x00, 0x01), 0xEF),  # 要求グループ6 → 応答グループ5
    ((0x0B, 0x07, 0xEE, 0x00, 0x01), 0x00),  # 要求グループ7 → 応答グループ6
    ((0x17, 0x0F, 0x02, 0x01, 0x00, 0x03, 0x03, 0x06), 0xC0),  # 要求グループ8 → 応答グループ4
    ((0x02, 0x01, 0x00, 0x25, 0x0D, 0x06), 0xC0),  # 要求グループ9 → 応答グループ4
)
# 第52版・m7ap: 上の9エントリのうち、応答を SEND_BOOT_SINGLE_TRACKED
# (起動時交換順序カウンタ BOOT_SINGLE_RESPONSE_COUNT を進める版)で送る
# エントリの添字。残りは SEND_BYTE で送る。第51版の即値比較チェーンと
# 同じ振り分けであり、テーブル駆動化にあたって抽出しただけで変更は無い。
OBSERVED_SINGLE_TRACKED_ENTRIES = frozenset((1, 2))
# 第57版・m7ay: 書き込み（1.35節）1レコードに対する応答は1バイトで、
# 57/57すべて同一の値だった。その値は**上の要求グループ2の応答と同一**で
# あり、新しい値を持ち込むわけではない（意味は未確定のまま）。
WRITE_ACK_RESPONSE = OBSERVED_SINGLE_RESPONSE_BY_REQUEST[1][1]
# ---- 第63版・m7bf: 要求レコードの「種別」フィールド。
# m7beで、読み出し要求も書き込み要求も同じ6バイトレコード
# `[?, 種別, ?, ?, 論理トラック(C*2+H), R]` を使い、**2バイト目だけが
# 読み/書き/起動時の単発応答を分けている**ことを確定した。
# 起動時の6バイトグループは種別=1で、下の2つとは衝突しない。
REQUEST_KIND_INDEX = 1
REQUEST_KIND_READ = 0x02   # 起動後の読み出し要求（実測11/11）
REQUEST_KIND_WRITE = 0x11  # 書き込み要求（実測8/8）。第69版はこの種別かつ
                           # window位置5をWRITE専用2バイト受信へのゲートに使う
# TODO(仕様第30版): 挙動から再構成した観測値。意味未特定。
# 意味が判明した場合は、この定数を意味に基づくルール生成へ差し替える。
# ---- 第21版で追加したLAST_FDC_RESULT（FDC_INの最新結果バイトを保持し
#      SEND_DISPATCH_IDLE/IDLE_SEND_BRANCHへ渡すRAM）は、第22版で
#      両ラベルをFDC_SENSE_DRIVE_STATUS実発行構造へ戻したことで
#      使われなくなったため削除した（上のモジュールdocstring
#      「第22版で再々訂正」節参照）。 ----

ROM_SIZE = 0x2000      # DISK.ROM ファイル自体の上限（make_test_rom.py等が書き出す
                       # コンテナのサイズ。vendor memory.c: load_rom(...,0x2000,...)
                       # は「ファイルとして読める最大量」の話であり、下のフェッチ窓
                       # とは別概念）
# ---- 第51版・m7an: サブCPUが実際にフェッチできる窓は0x0800（2KB）で、
# 0x2000ではない。根拠はharness自身のソース（公式ROMではなく、この
# リポジトリのtools/patches/0001-cleanroom-harness.patchで見える自作の
# 計測ハーネスコード。クリーンルーム規律上ここは読んでよい）:
# `load_system_file(SUB_ROM, sub_romram, 0x00800)` がDISK.ROMを常に
# 0x0800バイトだけ読み込み、それ以上はファイルに書いてあっても
# ロードされない（読み込みバイト数がrom_sizeと一致しないと失敗扱いに
# なる実装のため、0x0800を超えるファイルの超過分は単に無視される）。
# 実測でも起動ログに`Loaded .../DISK.ROM (0x00000800)`と出る。
# コード全体を0x0800未満に収める設計は取っていない（既存のLIMIT=1/2の
# 到達済みコードも既に0x0800を超えている）。超えた領域は「ロードされない
# 不定値」になるため、そこへ実際に分岐・呼び出しする命令（の一部でも）を
# 置いてはならない。下のSUB_ROM_FETCH_WINDOWは、絶対番地命令
# （`call`/`jp`/`jp_z`/`jp_nz`）・相対分岐命令のオペランドバイトが
# この境界を跨がないことを検査するための定数（m7an）。
SUB_ROM_FETCH_WINDOW = 0x0800


def build_subrom(break_write_ack=False,
                  break_write_coords=False,
                  break_write_data_window=False,
                  break_response=False, break_dispatch_return=False,
                  break_run_continuation=False,
                  inject_spurious_sense_int=False,
                  break_sense_int_result_count=False,
                  break_fdc_timeout_reads_anyway=False,
                  disable_fdc_timeout_mark=False,
                  emit_fdc_abort_mark=False,
                  break_fixed_byte_cutoff=False,
                  restore_request_kind_length6=False,
                  force_post_bulk_active=False,
                  break_drive_selector=False,
                  break_exchange6_drive_bit_clear=False,
                  break_exchange6_drive_bit_set=False,
                  break_exchange6_cylinder=False,
                  break_error_response_bit6=False,
                  intervene_no_disk_wait=False,
                  fast_no_disk_response_ready=False,
                  compact_test_build=False,
                  early_response_after=None,
                  error_response_candidate=None,
                  probe_site=None,
                  probe_mode=None,
                  inject_m6ib_b1=False,
                  inject_m6ib_b2=False,
                  inject_m6ib_b3=False,
                  inject_m6ib_b4=False,
                  inject_m6ib_b5=False,
                  inject_m6ie_single_read=False,
                  inject_m6ie_nops_only=False,
                  align_padding_bytes=0, dry_run_sub_entry_delay=None):
    """break_response: 検証器（tools/verify_l3.sh）をわざと壊すためのフラグ。
    応答256バイトの先頭1バイトを1ビットだけ反転させる。verify_l3.sh の
    「わざと壊して検出できるか確認する」手順で使う。ここで壊す1ビットは
    ROM由来ではなく、自作の応答データに対する自己テスト用の変更。

    break_dispatch_return: 第9版で修正したバグ（RECV_BYTE/SEND_BYTEを
    1回終えてもIDLE_DISPATCHへ戻らず、8バイトヘッダ・256バイト応答を
    「一塊」として決め打ちしていた旧構造）を意図的に再現するフラグ。
    tools/verify_l3.sh の回帰テストが検出力を持つことを確認するためだけ
    に使う。既定（False）では新構造（プリミティブ1回ごとに
    IDLE_DISPATCHへ戻る）を使う。

    break_run_continuation: 第11版で修正したバグ（RECVを1回終えるたびに
    無条件でIDLE_DISPATCHへ戻り、そこで何も書かずに$FEを読みに行くだけ
    だったため、mainの継続SENDバイト(0F省略)がbit1=1を待ってスピンする
    局面で相互デッドロックしていた旧構造）を意図的に再現するフラグ。
    tools/verify_l3.sh の`--run-continuation-test`回帰テストが検出力を
    持つことを確認するためだけに使う。既定（False）では新構造（直ちに
    再武装してbit0/bit1をポーリングする、上のモジュールdocstring
    「run境界の判別」節参照）を使う。

    inject_spurious_sense_int: 起動時FDC初期化（batch1・batch2）が
    それぞれ自分のSENSE INTERRUPT STATUSで保留中の割り込みを使い切った
    直後（＝FDC側に保留中の割り込みが1件も無いことが保証できる時点）で
    SENSE INTERRUPT STATUS を1回よけいに呼ぶ。μPD765
    データシートの規定により、この状況では結果フェーズがST0(Invalid
    Command)の1バイトだけで終わり、通常の2バイト目（PCN）は来ない。
    tools/verify_l3.sh がこの状況を意図的に作り出し、FDC_SENSE_INTの
    結果バイト数の扱いを検証するためのフラグ。

    break_sense_int_result_count: FDC_SENSE_INTを「ST0のInterrupt Code
    フィールドを見ずに常に2バイト読む」旧実装（本版で修正した挙動）に
    戻す。inject_spurious_sense_intと組み合わせ、この場合に無いはずの
    2バイト目を待つ状態を作って検出力を確認するためだけに使う。

    break_fdc_timeout_reads_anyway: 第12版で修正したバグ（FDC_IN/FDC_OUT
    がタイムアウトした後、あるいは待たずに相手が既にフェーズを終えて
    いたことを検出した後も、そのまま$FBを読み書きしていた旧構造）を
    意図的に再現するフラグ。tools/verify_l3.shの回帰テストが検出力を
    持つことを確認するためだけに使う。既定（False）では新構造
    （タイムアウト／中止時は一切ポートに触れない）を使う。

    disable_fdc_timeout_mark: $F9（FDC_TIMEOUT_MARK）への書き込みを
    無効化する。このポートは公式subには存在しない診断専用のイベントで
    あり、適合テストに提出するROMでは立てるべきではない。既定（False）
    では有効（$F9への記録を残す）のまま。

    emit_fdc_abort_mark: FDC_ABORTが立つ直前（_fdc_in_abort/
    _fdc_out_abort）に、$F9（P_FDC_TIMEOUT_MARK）へ診断用の1バイトを
    書く（IN側/OUT側で別の値）。これは自作コードへの計装であり、
    docs/notes/m7kt-abort-scene-attribution-preregistration.md の
    器具である。公式ROM・公式ディスクには触れない。既定（False）では
    無効（$F9への追加の書き込みは発生しない）。

    break_fixed_byte_cutoff: 第13版で修正したバグ（run境界〔bit1の
    観測〕ではなく、通算8バイト受け取ったことだけでrunを打ち切っていた
    旧構造）を意図的に再現するフラグ。m6k-mixed-divergence.md第10部が
    診断した「複数ラウンドに分かれた受信（例:2+1+5=8バイト）を1つの
    8バイトヘッダに取り違える」バグをそのまま再現する。
    tools/verify_l3.sh の`--fixed-byte-cutoff-test`回帰テストが検出力を
    持つことを確認するためだけに使う。既定（False）では新構造（run終了
    〔bit1観測〕まで受信を続け、run長で応答形式を判断する、上の
    モジュールdocstring「run境界駆動への書き換え」節参照）を使う。

    restore_request_kind_length6: 第64版(m7bg)が使っていた「受信runが
    6バイトなら一般読み出し要求」という判別を復元する（第65版・m7bjで
    1.36節の先頭バイト表引き――0x02かつrun長5――へ置き換えた分の陽性
    対照）。tools/verify_l3.sh の回帰テストが検出力を持つことを確認する
    ためだけに使う。既定（False）では新構造（先頭バイトの表引き）を使う。

    force_post_bulk_active: POST_BULK_ACTIVE（第66版で追加。1.36節の
    打ち切りをバルク完走後に限定するゲート、上のPOST_BULK_ACTIVE定義の
    コメント参照）の起動時初期値を1にする。tools/make_l3_test_main.py の
    試験用mainドライバは起動時バルクモード自体を再現しない（仕様書3節、
    意図的に未着手）ため、実機のようにBULK_SENDを経由してPOST_BULK_ACTIVE
    が立つことがない。tools/verify_l3.sh が1.36節の形式（先頭バイト0x02・
    長さ5）を単独で検証するシナリオ（--post-bulk-read-test）のためだけに
    使うテスト専用フラグ。既定（False）では実機と同じくBULK_SEND完走まで
    0のままにする。

    break_drive_selector: 第78版・1.46節で確定した要求byte2 bit0の
    ドライブ指定伝播を壊し、SEEK/SENSE DRIVE STATUS/READ DATAを
    drive0固定へ戻す。tools/verify_l3.shと
    tools/verify_drive_byte2_attribution.shの検出力確認専用。

    break_exchange6_drive_bit_clear / break_exchange6_drive_bit_set /
    break_exchange6_cylinder: m7fy（docs/notes/
    m7fy-exchange6-drive-bit-preregistration.md、事前登録）用の故障注入
    3種。`_exchange6_prepare_sector`はREQ_HDR+2をシリンダ転記元として
    使いREQ_HDR+4へ転記するが、この同じREQ_HDR+2のbit0を、FDC_SEEKと
    FDC_SENSE_DRIVE_STATUSがドライブ指定伝播（1.46節）として別途読む。
    1つのバイトがシリンダ値とドライブ指定の2つの意味で使われている
    箇所を切り分けるための注入で、いずれも転記2組が終わった直後・
    `_exchange3_prepare_sector`へのjrの直前へ、REQ_HDR+4（転記済みの
    C、目的シリンダ）には触れずREQ_HDR+2だけを対象に置く。
    break_exchange6_drive_bit_clearはREQ_HDR+2のbit0を0へ倒す
    （`RES 0,(HL)`、オペコード0xCB 0x86）。break_exchange6_drive_bit_set
    は同位置でbit0を1へ倒す（`SET 0,(HL)`、オペコード0xCB 0xC6）。
    いずれもZ80の定義済み命令だが、本リポジトリのAsmクラスにはこの
    2命令のニーモニックが実装されていないためdb()で直接発行する。
    break_exchange6_cylinder は陽性対照で、転記済みのREQ_HDR+4（C）の
    ほうを`INC (HL)`（0x34）で1増やし、末端に必ず差が出ることを確認する
    ために使う。3つとも既定（False）では1バイトも影響しない。

    break_error_response_bit6: unreadable_diskの帰属回帰専用。探索で末端挙動を
    分けたbit6を、既定の0から1へ倒す。第227版の既定値0x81を0xC1に変える。

    intervene_no_disk_wait: no_diskのmainタイムアウト仮説を実走するためだけの
    介入。一般読み出し要求へ入ったら応答を返さず、B-unitへ伝播済みの
    SENSE DRIVE STATUSを反復する。媒体有無の検出条件だとは主張せず、
    未指定時には命令を1バイトも追加しない。

    probe_site / probe_mode: docs/notes/
    m7gc-remaining-callers-probe-preregistration.md（事前登録）用の故障注入。
    m7fy/m7fzが交換#6（#6-ii）で確立した探針（REQ_HDR+2 bit0の
    clear/set故障注入＋陽性対照）を、FDC_SEEKへ目的シリンダを渡す残り
    6つの呼び出し元へ広げる。probe_siteが選んだ1箇所にだけ、probe_mode
    に応じた命令列を注入する。両方の指定が無ければ何も生成しない
    （既定ビルドはバイト単位で不変）。6箇所:
    general_read_request（_general_read_request）、bulk_read_do
    （_bulk_read_do）、recv_dispatch_hdr_done（_recv_dispatch_hdr_done）、
    recv_dispatch_write_sector（_recv_dispatch_write_sector、WRITE経路）、
    exchange11_fallthrough（_exchange11_prepare_sectorから
    _exchange3_prepare_sectorへのフォールスルー）、
    exchange14_prepare_first_read（_exchange14_prepare_first_read）。
    clear/setはいずれもREQ_HDR+2のbit0を対象にする（clear: RES 0,(HL)
    オペコード0xCB 0x86、set: SET 0,(HL) オペコード0xCB 0xC6）。cylは
    陽性対照で、原則INC A（オペコード0x3C）だが、exchange11_fallthrough
    だけはINC (HL)（オペコード0x34、対象REQ_HDR+4）に置き換える。
    exchange11_fallthroughの直後で制御が渡る_exchange3_prepare_sectorが
    入口でREQ_HDR+4からAをフレッシュに読み直すため、この位置でAを
    INC AしてもFDC_SEEKへ渡る目的シリンダには反映されない
    （事前登録「#6-iiiの訂正」節）。RES 0,(HL)・SET 0,(HL)・INC A・
    INC (HL)はいずれもZ80の定義済み命令であり、本リポジトリのAsmクラス
    に未実装のためdb()で直接発行する。"""

    # fast_no_disk_response_ready: no_diskの軸直前1バイト応答は、
    # EXCHANGE3_RESPONSE_PENDINGではなく、要求表の0x06エントリから
    # SEND_BOOT_SINGLE_TRACKEDを経てSEND_BYTEへ入る。起動時の最初の
    # 3応答は交換順序状態の構築に必要なので変えず、4件目以降の
    # tracked応答だけ、IDLE_DISPATCHが確認済みのbit1をSEND_BYTEで
    # 再確認しない使い捨て介入。既定Falseの実行経路は不変。

    # early_response_after: no_disk +0要求の受信進行帰属用。先頭0x02の
    # 一般READ要求をNバイト受信後に
    # READ DATAを発行せず、既存の一般READ用1バイト応答経路へ入る。
    # Nはbyte2を受信済みの3〜12とする。5に仕様上の特権は与えない。
    # この表はsubの内部処理開始位置だけを変え、mainが既に選んだ送信run長を
    # Nへ短縮するものではない。実行到達は専用マーカーCALLをトラップして
    # 別途確認する。未指定時はHEADと同じROMを生成する。
    a = Asm(0x0000)
    global _LAST_ASM
    _LAST_ASM = a   # M7段階0・--emit-asm用（main()から参照する側路）

    def _emit_m6ib_release_gate(label):
        """mainの通常SEND開始(bit3)まで、登録位置から先へ進めない。

        gate自身が読むのはPIO状態だけで、FDCには触れない。cpu_timing=0では
        IN $FEがmainへ実行権を返すため、mainのframe 60待ちを妨げない。
        """
        a.label(label)
        a.in_port(P_PIO_C)
        a.and_a(FE_BIT_IDLE_RECV)
        a.jr_z(label)

    # m7gc（docs/notes/m7gc-remaining-callers-probe-preregistration.md）:
    # probe_site/probe_modeが選んだ1箇所にだけ探針を出す共通ヘルパ。
    # 6箇所へ同じ3分岐をベタ書きしないための共有クロージャ。probe_site/
    # probe_modeのいずれかがNoneのままなら何も生成しない。
    def _emit_probe(site):
        if probe_site != site or probe_mode is None:
            return
        if probe_mode == "clear":
            # RES 0,(HL): Z80の定義済み命令（オペコード0xCB 0x86）。
            a.ld_hl_imm(REQ_HDR + 2)
            if _INJECT_RAW_DB:
                # M7段階0後半・陽性対照専用: res0_hl()（命令メソッド）を
                # 経由せず db() を直接呼ぶ。バイト列は同一だが、.asm書き出し
                # 上は"raw"（生db）として記録される（asm_selftest.shの
                # 「コード中の生db 0件」検査の検出力確認用）。
                a.db(0xCB, 0x86)
            else:
                a.res0_hl()
        elif probe_mode == "set":
            # SET 0,(HL): Z80の定義済み命令（オペコード0xCB 0xC6）。
            a.ld_hl_imm(REQ_HDR + 2)
            a.set0_hl()
        elif probe_mode == "cyl":
            if site == "exchange11_fallthrough":
                # exchange11_fallthroughだけは直後の
                # _exchange3_prepare_sectorがREQ_HDR+4からAを読み直すため
                # INC Aでは末端に届かない。INC (HL)（0x34）でREQ_HDR+4
                # 自体を動かす（m7gc「#6-iiiの訂正」節）。
                a.ld_hl_imm(REQ_HDR + 4)
                a.inc_hl_mem()
            else:
                a.inc_a()

    # ====================================================================
    # リセットベクタ
    # ====================================================================
    a.di()
    a.ld_sp(STACK)
    # ポートC（$FF/$FE）に関する明示的なモード設定は行わない。
    # 旧版はここで `OUT $FF,0x99` という初期化を行っていたが、その値は
    # 仕様書のどこにも根拠が無い（1.12節が確定しているsubのOUT $FF値は
    # 08-0Eの7種のみで0x99は含まれない）。旧版の値は自作サブROM＋自作
    # 試験用mainドライバ同士を動かして辻褄合わせした結果であり、今回の
    # 見直しの対象そのものである。**仕様に無いので入れない。**
    a.jp("M6IB_B1_RESET_GATE" if inject_m6ib_b1 else "BOOT_HANDSHAKE")

    a.label("ENTRY_CALCULATE")
    a.xor_a()                         # 確定範囲 A=0, F=44
    a.ret()

    # 固定RSTの余白5Bへ置き、6か所の同一F8出力を共有する。
    a.label("F8_CONTROL")
    a.out_imm(P_F8, F8_CONTROL_VALUE)
    a.ret()

    # 7F80..7FBF の読書きを共有。RST直後は下位番地、bit7は書込み。
    # bit6のみは下位5ビットをOUT FF、bit6・7両方なら読取り＋OR A。
    # 通常の読書きはAF（読取り時のA以外）・BC・DE・HLを保存し、戻り番地を1進める。
    a.label("STATE_ACCESS")
    a.ex_sp_hl()
    a.push_de()
    a.push_af()
    a.ld_e_hl()
    a.inc_hl()
    a.ld_d_n(HDR_PTR >> 8)            # DEで状態ページへ直接アクセス
    # 上位2ビットを回転で順に取り出し、2バイトのBIT命令を減らす。
    a.ld_a_e()
    a.rlca()
    a.jr_c("_state_high")
    a.rlca()
    a.jr_nc("_state_memory")
    a.res6_e()
    a.pop_af()
    a.ld_a_e()
    a.out_a(0xFF)
    a.jr("_state_return")
    a.label("_state_high")
    a.rlca()
    a.jr_c("_state_read_flags")
    a.label("_state_write")
    a.pop_af()
    a.ld_de_a()
    a.jr("_state_return")
    a.label("_state_read_flags")
    a.res6_e()
    a.pop_af()
    a.ld_a_de()
    a.or_a()
    a.jr("_state_return")
    a.label("_state_memory")
    a.set7_e()                        # 状態領域はページ後半
    a.pop_af()
    a.ld_a_de()
    a.label("_state_access_done")
    a.label("_state_return")
    a.pop_de()
    a.ex_sp_hl()
    a.ret()

    # ====================================================================
    # ハンドシェイク・プリミティブ（仕様書 1.15節。sub視点で確定した手順）
    #
    # sub は $FF にフェーズコードを書くだけで、$FE には一度も書き込まない
    # （仕様書6節10項）。$FE は相手(main)の$FF書き込みがハードウェア越しに
    # 見える読み取り専用の窓であり、sub 側コードはその値がどう作られるかに
    # 関与しない——ここが旧版（たすき掛け理論・OUT $FE直接書き込み）から
    # の最大の変更点。
    # ====================================================================

    # 内部FDC開始はRST 08h、入力は28h。書込みは公開入口20hを共用する。
    # 固定番地のJPはpin_entries()で置き、本体の位置は自由にする。
    # ---- ホストから FDC へ1バイト送る（コマンド/パラメータ共通）。
    #      第12版で全面書き直し。考え方はFDC_INと対称:
    #        - 既に中断済みなら$FBに触れず戻る
    #        - RQM=1かつDIO=1（μPD765/8272データシートの規定で、コマンド
    #          バイトを受け付ける状態ではなく、読まれるべき結果データが
    #          残っている状態）を観測したら、書き込まずに即座に中断する
    #        - タイムアウトしたら書き込まずに中断する（旧実装は送ろうと
    #          していた値をタイムアウト後もそのままOUTしていた） ----
    a.label("FDC_OUT")               # 引数: A = 送る値
    a.push_af()
    a.ld_a(RQM)
    a.call("FDC_WAIT")
    a.jr_z("_fdc_out_ready")
    a.label("_fdc_out_aborted")
    a.pop_af()
    a.ret()
    a.label("_fdc_out_ready")
    a.pop_af()
    a.ei()
    a.nop()
    a.out_a(P_FDC_DATA)
    a.di()
    a.ret()

    # ---- FDC がホストへデータを渡す準備ができるまで待って IN する。
    #      第12版で全面書き直し（上のモジュールdocstring「FDC結果/
    #      コマンドフェーズの終了判定とタイムアウト時の中止」節参照）。
    #      **中止条件（いずれもタイムアウトを待たず、$FBに一切触れずに
    #      戻る）**:
    #        - 既にこのFDCコマンド呼び出し列内で中断済み（FDC_ABORT≠0）
    #        - μPD765/8272データシートの規定により、RQM=1かつDIO=0を
    #          観測した場合。これは「相手が待たずに結果/データフェーズを
    #          終えてコマンドフェーズへ戻った」ことを意味し、呼び出し側が
    #          期待していたバイトはもう無い（例: SENSE INTERRUPT STATUSを
    #          割り込み保留無しで呼んだ直後の2バイト目のように、期待した
    #          結果バイト数より少ないバイトしか無い場合）
    #        - FDC_WAIT_TIMEOUT回ポーリングしてもRQM=1にならない
    #      （旧実装はタイムアウト分岐と正常分岐が同じ着地点に合流して
    #      おり、タイムアウト後も無条件で$FBを読んでいた——これが
    #      ce3bd5b実走で観測された「タイムアウト直後にIN $FBを読む」
    #      挙動の原因） ----
    a.label("FDC_IN")
    a.ld_a(RQM | DIO)
    a.call("FDC_WAIT")
    a.ret_nz()
    a.label("_fdc_in_ready")
    # IRQが既に立っている場合だけ、EI遅延スロットのNOP直後に受理する。
    # ハンドラは再EIしないため、復帰後のIN $FBまで再入しない。IRQが無い
    # 場合も直後のDIで閉じるので、FDC処理外へ許可状態を持ち越さない。
    a.ei()
    a.nop()
    a.in_port(P_FDC_DATA)
    a.di()
    # 第21版で追加したLAST_FDC_RESULTへの保持は、第22版でSEND_DISPATCH_IDLE
    # 側がFDC_SENSE_DRIVE_STATUS実発行構造へ戻り不要になったため削除した。
    a.ret()

    a.label("WAIT_FE_RECV_DATA_READY")
    a.label("WAIT_FE_RECV_DATA_READY_LOOP")
    a.in_port(P_PIO_C)
    a.and_a(FE_BIT_RECV_DATA_READY)
    a.jr_z("WAIT_FE_RECV_DATA_READY_LOOP")
    a.ret()

    # ---- IM 1 割り込みハンドラ（ベクタ0x0038）。
    # 仕様書1.40節から確定するのは、受理直後の次のI/Oがsub IN $FAである
    # ことまでで、公式subの割り込みモード・内部処理・レジスタ退避法は
    # 未確定である。本実装は実装の自由度としてIM 1を選び、受理直後に
    # MSRを1回確認して復帰する。AFを保存するため、中断されたFDC_IN/
    # FDC_OUTの送受信値を壊さない。EIはデータポートアクセス直前の主線側
    # だけで行い、ハンドラからは再許可しないので、割り込み要求が残って
    # いても再入を繰り返さない。データ転送そのものと有限タイムアウトは
    # 従来の主線側に残し、HALTは使わない。
    #
    # 0038の固定JPから入り、最初のI/OでMSRを読む。
    a.label("IRQ_HANDLER")
    a.push_af()
    a.in_port(P_FDC_STAT)                  # 受理直後の次のI/OをIN $FAにする
    a.pop_af()
    a.reti()

    # ---- IN $FE をポーリングし、指定のビットが確定条件を満たすまで待つ
    #      （第10版。仕様書1.19節。完全一致(CP)からビット判定(AND)へ
    #      置き換えた。want_set=Trueならビットが1になるまで、Falseなら
    #      0になるまでループする） ----
    for name, mask, want_set in (
        ("WAIT_FE_RECV_ACK_DONE",     FE_BIT_RECV_ACK_DONE,     FE_RECV_ACK_DONE_WANT_SET),
        ("WAIT_FE_SEND_RECV_READY",   FE_BIT_SEND_RECV_READY,   FE_SEND_RECV_READY_WANT_SET),
        ("WAIT_FE_SEND_ACK_DONE",     FE_BIT_SEND_ACK_DONE,     FE_SEND_ACK_DONE_WANT_SET),
        ("WAIT_FE_SEND_STATUS_CLEAR", FE_BIT_SEND_STATUS_CLEAR, FE_SEND_STATUS_CLEAR_WANT_SET),
    ):
        a.label(name)
        a.label(name + "_LOOP")
        a.in_port(P_PIO_C)
        a.and_a(mask)
        if want_set:
            a.jr_z(name + "_LOOP")    # ビットがまだ0ならループ続行
        else:
            a.jr_nz(name + "_LOOP")   # ビットがまだ1ならループ続行
        a.ret()

    # ---- RECV_BYTE: main の SEND を受け取る。結果は A ----
    # 仕様書1.15節「sub視点のRECVプリミティブ」の手順1〜7をそのまま。
    # 第11版で RECV_BYTE_ARMED を切り出した（run境界判別、上のdocstring
    # 「run境界の判別」節参照）。手順1(OUT $FF,0x0B)だけを呼び出し側が
    # 先に済ませている場合はRECV_BYTE_ARMEDへ直接入る。
    a.label("RECV_BYTE")
    a.out_imm(0xFF, PH_RECV_START_SET)      # 手順1: OUT $FF,0x0B
    a.label("RECV_BYTE_ARMED")              # 手順1を済ませた状態から始める入口
    a.call("RECV_FIRST_ARMED")              # 手順2〜6。Aに受信値を返す
    a.push_af()                              # 手順7の即値ロードから受信値を保護
    a.out_imm(0xFF, PH_RECV_ACK_CLR)         # 手順7: 各バイトのDAV解除直後にDACを下げる
    a.pop_af()
    a.ret()

    # ---- RECV_FIRST_ARMED: RECVの手順2〜6だけを行う。
    # 第69版・m7bzで公式mainのWRITEは位置6以降を2件一組で送ると確定した。
    # 1件目のあと手順7を出さず、2件目を直接読むWRITE専用経路と、通常の
    # RECV_BYTEで手順2〜6を共有するための入口。 ----
    a.label("RECV_FIRST_ARMED")
    a.call("WAIT_FE_RECV_DATA_READY")       # 手順2: 相手のデータ準備待ち(bit0=1)
    a.out_imm(0xFF, PH_RECV_START_CLR)      # 手順3: OUT $FF,0x0A
    a.in_port(P_PIO_A)                      # 手順4: IN $FC（main OUT $FDと対応）
    a.push_af()
    a.out_imm(0xFF, PH_RECV_ACK_SET)        # 手順5: OUT $FF,0x0D
    a.call("WAIT_FE_RECV_ACK_DONE")         # 手順6: 相手の受理解除待ち(bit0=0)
    a.pop_af()
    a.ret()

    # ---- SEND_BYTE: main の RECV に応答して1バイト送る。引数は A ----
    # 仕様書1.15節「sub視点のSENDプリミティブ」の手順1〜6をそのまま。
    # 0x0F/0x0E相当の書き込みは4条件で一度も観測されなかった（1.15節）ので
    # ここでは書かない。
    a.label("SEND_BYTE")
    a.push_af()
    a.call("WAIT_FE_SEND_RECV_READY")       # 手順1: 相手の受信準備待ち(bit1=1)
    a.pop_af()
    # 測定介入用入口。IDLE_DISPATCHが同じbit1を確認済みの経路だけが使う。
    # このラベル自体はバイトを生成しない。介入版の追加命令はROM末尾の
    # FAST_NO_DISK_RESPONSE_READY_EPILOGUEにだけ置き、既定版はHEADと同じ命令列を保つ。
    a.label("SEND_BYTE_READY")
    a.out_a(P_PIO_B)                        # 手順2: OUT $FD（main IN $FCと対応）
    a.xor_a()
    a.ld_mem_a(WINDOW_RUN_POS)               # OUT $FDはwindow(a)のrun終端
    a.out_imm(0xFF, PH_SEND_DATA_SET)       # 手順3: OUT $FF,0x09
    a.call("WAIT_FE_SEND_ACK_DONE")         # 手順4: 相手の受理確認待ち(bit2=1)
    a.label("SEND_DATA_END")             # 第231版: 2件送信と同じ解除・待ちの末尾
    a.out_imm(0xFF, PH_SEND_DATA_CLR)       # 手順5: OUT $FF,0x08
    a.jp("WAIT_FE_SEND_STATUS_CLEAR")       # 末尾呼び出し: 元の呼び出し元へ直接戻る
    # ↑ 第9版までは「境界的な待ち」として単発読み捨てだった。仕様書1.19節
    # （定常サイトの再解析）により、待ちの終了条件自体はbit2=0で単一ビット
    # 説明できることが確定した——1.15節の「単一の固定値読みではない」と
    # いう記述はこの点を訂正する。終了後に何を返すか（結果値のbit1/bit3
    # による後続分岐）はここでは使わない。呼び出し元(IDLE_DISPATCH)が
    # 改めて$FEを読んで次の動作を決めるため、読み捨ててよい。

    a.label("FDC_TIMEOUT_MARK")
    if not disable_fdc_timeout_mark:
        # 第69版容量圧縮: 呼び出し元は直後にAを上書きする（正常系へ強制
        # 継続する故障注入も$FB入力または保存済みAFで上書き）。
        a.out_imm(P_FDC_TIMEOUT_MARK, FDC_TIMEOUT_MARK_VALUE)
    a.ret()
    # 1.36c: 番地・長さは上位が先。RECV_BYTEはHL/BC/DEを保存する。
    a.label("RECV_WORD_BE")
    a.rst(0x10)
    a.ld_h_a()
    a.rst(0x10)
    a.ld_l_a()
    a.ret()
    # ---- FDC終端三つ組み（仕様書1.21節、第69版）。呼び出し元がFDCコマンド
    #      バッチ（例: 1セクタ分のデータフェーズ＋結果フェーズ）を
    #      読み終えた後に呼ぶ。公開I/O実装上、OUT $F8はモータ制御、
    #      FDCへのTCは末尾のIN $F8（P_F8の定義コメント参照）。
    #      個々のFDCコマンド呼び出し1回ごとに呼ぶものではない
    #      （どの単位がバッチかは未確定。仕様書3節・6節21項）。 ----
    a.label("FDC_READ_SECTOR")
    a.ld_a_mem(REQ_HDR + 6)
    a.ld_e_a()                          # EOT = R（このセクタで終わり）
    a.ld_d_n((SECTOR_BUF >> 8) + 1)     # 1セクタ
    a.ld_hl_imm(SECTOR_BUF)
    a.call("FDC_READ_SECTORS")
    a.label("_read_done")               # 第238版: バルクも同じTC本体へ直接合流
    a.label("FDC_TC")
    # 第69版容量圧縮: 現在の2呼出元はいずれも末尾JPで入り、戻り先はAを
    # 上書きするか参照しない。AF保存を除いてもI/O列と分岐は同じ。
    a.call("F8_CONTROL")    # OUT $F8,0x07（モータ制御）
    a.call("F7_PULSE")   # OUT $F7,0x08
    a.in_port(P_F8)                      # IN $F8（TC。読み値は捨てる）
    a.ret()

    a.label("FDC_OUT_THEN_N1")
    # m7lp: A(=直前のパラメータ)を送り、続けてN=1を送る列。WRITE・単発READ・バルクREADの
    # 3箇所に一字一句同一で置かれていたものを集約した。FDC_OUTはAFを
    # 保存して戻るので、戻った時点のA=1・フラグは元の列と同じ。
    a.rst(0x20)
    a.ld_a(0x01)
    # FDC_OUTの公開RST入口へ末尾分岐し、同じ戻り先へ返す。

    a.jp("FDC_OUT")

    # 測定用ゲート・早期応答版は、判定ルーチンを前へ置いて固定入口の
    # 空白を減らす。判定の命令列と通常ビルドの配置は変えない。
    measurement_gate = any((inject_m6ib_b1, inject_m6ib_b2, inject_m6ib_b3,
                            inject_m6ib_b4, inject_m6ib_b5))
    if (measurement_gate or early_response_after) and not break_fixed_byte_cutoff:
        a.label("_exchange14_bulk_check")
        a.ld_a_mem(BOOT_READ_PAIR_STAGE)
        a.cp_n(0x05)
        a.ret_nz()
        a.ld_a_mem(RUN_LEN)
        a.cp_n(12)
        a.ret()

    a.label("REQUEST_INITIALIZE")
    a.call("FDC_INIT")
    a.jp("SUB_REQUEST_RETURN")

    # sub-rom-entry 1.11b: RAMだけを実メモリ送信へ分ける。
    # ROM側はl3-subrom 1.24の観測表と3節の既存ST3 fallbackを維持する。
    a.label("REQUEST_SEND_MEMORY")
    a.ld_hl_imm(REQ_HDR + 1)
    a.ld_a_hl()
    a.ld_d_a()
    a.and_a(0xC0)
    a.cp_n(0x40)
    a.jp_nz("_recv_dispatch_run_done")
    a.inc_hl(); a.ld_e_hl()            # DE=開始番地（上位先行）
    a.inc_hl(); a.ld_a_hl()
    a.inc_hl(); a.ld_l_hl(); a.ld_h_a() # HL=長さ（上位先行）
    a.add_hl_de()
    a.ex_de_hl()                       # HL=開始、DE=開始+長さ
    a.jp("_general_range_check")       # 長さ0も既存の終端比較で送信なしにする

    # 1.11a: 独立した03は要求09と同じ1バイトSENDループを使う。
    # l3-subrom 1.31〜1.33の起動時交換、1.37の12はRESP_ACTIVEの2件経路を維持。
    a.label("REQUEST_SEND_SECTOR")
    a.xor_a()
    a.ld_mem_a(SECTOR_READY)
    a.ld_hl_imm(SECTOR_BUF)
    a.ld_a_mem(READ_END_HI)
    a.ld_d_a()
    a.ld_e(0)

    # 1.36c: 半開区間を1バイトずつ返す。比較は送信後なので開始=終わり
    # でも65536回送る。INC HLの16ビット巡回をそのまま使う。
    a.label("_general_range_send")
    a.ld_a_hl()
    a.rst(0x18)               # 第237版: 1バイトにつきOUT $FDは1回
    a.inc_hl()
    a.label("_general_range_check")
    a.or_a()                           # SBCの借りを消し、HLと終端を比較する
    a.sbc_hl_de()
    a.add_hl_de()                      # 比較前の番地を復元（Zは維持）
    a.jr_nz("_general_range_send")
    # 第238版容量圧縮: 要求待ちへそのまま合流する。

    # 1.36cの公開復帰入口。LOAD/RUN後は受信へ直接戻る。
    # 先行READの受信準備bitがmain側に残っていても、次の0x02の
    # 確定長ヘッダを途中で閉じない。読み本体の既存命令列には触れない。
    a.label("SUB_REQUEST_RETURN")
    a.ld_a_mem(ENTRY_REQUEST_ACTIVE)
    a.or_a()
    a.ret_nz()                         # 00EDは呼出し側のSPを維持する
    # 第229版: 読み込まれたコードのSPに依存せず、CALLより先に戻す。
    # 00C1は内部00ED用RET判定を通さず、必ずSPを再設定する。
    # ENTRY_REQUEST_ACTIVEが非0のままの復帰後の次要求は未解決。
    a.label("SUB_REQUEST_PUBLIC_RETURN")
    a.ld_sp(STACK)
    a.im1()                           # 1.36c: 許可状態を変えず自作のモードに戻す
    a.out_imm(0xFF, PH_RECV_START_CLR)  # 第237版: 送出後の要求待ちでRFDを下げる
    # 旧6バイト判別を復元する故障版は、復帰後もその旧経路へ通す。
    # 新しい確定長5の入口で故障を迂回しない。
    # 測定介入は起動通信だけを対象とし、LOAD/RUN後の専用受信経路を使わない。
    # 介入版のみ通常の要求待ちへ戻し、追加命令の窓内容量を確保する。
    # 検査専用の故障注入・POST_BULK強制版も介入版と同じ復帰経路で容量を確保する。
    # 第241版: 応答破壊・WRITE応答抑止の故障版も対象。本番の命令列は変えない。
    # no_disk反復と入口遅延の介入版も起動側の検査専用なので同じ短縮を使う。
    # 第243版: B1〜B4とE2/E3も起動側専用。追加ATN処理による派生版の
    # 1バイト超過は、派生版だけ既存の短縮復帰へ通して解消する。
    compact_measurement = (fast_no_disk_response_ready or early_response_after is not None
                           or measurement_gate or inject_m6ie_single_read
                           or inject_m6ie_nops_only or compact_test_build
                           or intervene_no_disk_wait or dry_run_sub_entry_delay is not None
                           or force_post_bulk_active or break_response or break_write_ack)
    if compact_measurement:
        a.jp("IDLE_DISPATCH")
    elif not (break_dispatch_return or break_fixed_byte_cutoff
              or restore_request_kind_length6):
        a.call("RESET_HDR_RUN")           # HL=REQ_HDR、RUN_LEN=0
        # LOAD/RUNはSEND_BYTEを通らないため、次の要求に備えて受信窓も畳む。
        a.ld_mem_a(WINDOW_RUN_POS)
        # 第227版: 公開入口へ戻ったあとは起動用応答や先行READの応答を残さない。
        a.ld_mem_a(ROUND0_RESPONSE_PENDING)
        a.ld_mem_a(EXCHANGE3_RESPONSE_PENDING)
        a.inc_a()
        a.ld_mem_a(POST_BULK_ACTIVE)       # 先行READの0x06/0x12待ちも終了
        a.label("_request_wait_atn")
        a.in_port(P_PIO_C)
        a.and_a(FE_BIT_IDLE_RECV)
        a.jr_z("_request_wait_atn")       # ATNを確認してから受信準備を上げる
        a.rst(0x10)
        a.ld_b_a()
        a.cp_n(0x02)
        a.jp_nz("_recv_dispatch_store_received")
        # 残留bit1による早送りは共通の読み入口で閉じる。
        # 種別はここで消費済み。読み本体が使うREQ_HDR+1..+4を受け取る。
        a.ld_b(4)
        a.label("_return_read_header")
        a.inc_hl()
        a.rst(0x10)
        a.ld_hl_a()
        a.djnz("_return_read_header")
        a.jp("_general_read_request")

    # 起動時の単発応答を数え、SEND_BYTEへ末尾分岐する。
    a.label("SEND_BOOT_SINGLE_TRACKED")
    if fast_no_disk_response_ready:
        a.ld_b_a()                          # Aを保存し、CPのcarryを終端へ渡す
    else:
        a.push_af()
    a.ld_a_mem(BOOT_SINGLE_RESPONSE_COUNT)
    a.inc_a()
    a.ld_mem_a(BOOT_SINGLE_RESPONSE_COUNT)
    a.cp_n(3)
    a.jr_nz("_boot_single_track_done")
    # 起動用の3応答は最初のバルクより前だけ数える。以後のSAVEの0x06が
    # 同じ単発応答表に載ってカウンタが一周して3に戻っても、交換#3を
    # 再点火させない（3件目の分岐の中だけで判定し、通常経路の命令数は変えない）。
    # 検査専用のforce_post_bulk_activeは起動時にこの状態を強制するので判定を省く。
    if not force_post_bulk_active:
        a.ld_a_mem(POST_BULK_ACTIVE)
        a.or_a()
        a.jr_nz("_boot_single_track_done")
    a.call("RESET_HDR_RUN")   # m7lj: HDR_PTR←REQ_HDR・RUN_LEN←0（共有列）
    a.inc_a()
    a.ld_mem_a(EXCHANGE3_REQUEST_ACTIVE)
    if fast_no_disk_response_ready:
        # count==3も起動経路なので通常SENDへ振る。count 1/2は
        # 直前CP 3のcarry=1、4以上だけcarry=0のままここへ来ない。
        a.scf()
    a.label("_boot_single_track_done")
    if fast_no_disk_response_ready:
        a.ld_a_b()
        a.jp_c("SEND_BYTE")                # 起動時3応答は既定経路のまま
        a.jp("SEND_BYTE_READY")             # 4件目以降だけ重複IN $FEを省く
    else:
        a.pop_af()
        a.jp("SEND_BYTE")                 # 末尾呼び出し: calleeから元の呼び出し元へ直接戻る

    # ====================================================================
    # 起動順序（仕様書 1.16節。4条件で1バイトも違わず一致した手順を
    # そのまま再現する）。
    #
    #   OUT $F7,0x08 → OUT $FF,0x91 → IN $FE(単発)×2 →
    #   RECVプリミティブ1回(応答のSENDは行わない) →
    #   OUT $F8,0x05 → OUT $F8,0xFF → FDC初期化
    #
    # 手順3〜4の単発IN $FEの意味論・手順5で受け取るバイトの用途は
    # 未確定（仕様書3節）。値そのものは確定しているので、mainが外部
    # インタフェースとして要求している可能性を考え、観測どおり再現する
    # （推測ではなく観測の再現。仕様書6節11項）。
    #
    # 6節12項（判別条件は未確定）に従い、手順5で受け取ったバイトの値を
    # 見て分岐すること（推測によるディスパッチ）はしない——結果は捨てる。
    # ====================================================================
    # 固定入口0x0038/0x00C1を動かさず、B1介入本体をその後ろに置く。
    if inject_m6ib_b1:
        _emit_m6ib_release_gate("M6IB_B1_RESET_GATE")
        # 解除後は直後の起動入口へ落ちる。固定入口・ゲートのI/Oは不変。

    a.label("BOOT_HANDSHAKE")
    a.out_imm(P_STROBE, BOOT_F7_VALUE)     # 手順1: OUT $F7,0x08
    a.out_imm(0xFF, BOOT_FF_VALUE)         # 手順2: OUT $FF,0x91
    a.in_port(P_PIO_C)                     # 手順3: IN $FE（単発、読み捨て）
    a.in_port(P_PIO_C)                     # 手順4: IN $FE（単発、読み捨て）
    if not inject_m6ib_b3:
        a.rst(0x10)                # 手順5: RECVプリミティブ1回（応答なし）
    a.out_imm(P_F8, BOOT_F8_VALUE_1)       # 手順6: OUT $F8,0x05
    a.out_imm(P_F8, BOOT_F8_VALUE_2)       # 手順7: OUT $F8,0xFF
    # 割り込みモードはI/Oログから未確定なので、ベクタを1箇所だけ確保すれば
    # 済むIM 1を実装の自由度として選ぶ。EIはスタック設定と起動時PIO交換を
    # 終え、FDC初期化へ入る直前にモードだけ設定する。EIはFDC_IN/FDC_OUTの
    # データポートアクセス直前に限る。主線の有限ポーリングを継続し、
    # 割り込みが来ない環境で停止するHALT待ちは導入しない。
    if inject_m6ib_b2:
        _emit_m6ib_release_gate("M6IB_B2_BEFORE_FDC_GATE")
    a.im1()
    a.call("FDC_INIT")
    if inject_m6ib_b3:
        # 状態直交化専用介入。公式起動でa→b順が許されるとは主張しない。
        # 初期化7 batchを終えた後、通常SEND開始まで停止し、解除後に
        # 起動専用として保留していたRECVを1回だけ行う。
        _emit_m6ib_release_gate("M6IB_B3_AFTER_INIT_GATE")
        a.rst(0x10)
    if inject_m6ib_b4:
        # 通常順b→aは完了済み。MAIN_LOOPへ入ってラウンド#0を始める直前。
        _emit_m6ib_release_gate("M6IB_B4_BEFORE_ROUND0_GATE")
    a.jp("MAIN_LOOP")

    # 起動と要求00が共有するFDC初期化（sub-rom-entry 1.11a）。
    a.label("FDC_INIT")
    a.ld_a(0x03); a.rst(0x08)
    a.ld_a(0xDF); a.rst(0x20)
    a.ld_a(0x02); a.rst(0x20)
    # ---- 仕様書1.22節（第16版〜第19版）で確定した起動時FDC初期化の
    #      batch1〜7を再現する。ドライブ割り当て（1.22節・
    #      `docs/notes/m6r-specify-vs-seek.md`）: batch1/2/3=ドライブ0、
    #      batch4/5/6=ドライブ1、batch7=ドライブ2。第18版で
    #      `FDC_RECALIBRATE`/`FDC_SEEK`をドライブ番号引数化(E)した
    #      ことで、旧版がドライブ0決め打ちのため見送っていたbatch3以降
    #      を実装できるようになった。
    #      batch1: SPECIFY+RECALIBRATE+SENSE INTERRUPT STATUS
    #      （write=6バイト・read=2バイト）。FDC_RECALIBRATEは内部で
    #      FDC_SENSE_INTまで呼ぶ既存ルーチン。直後の単発`OUT $F8,0x07`は
    #      1.22節で確認した「三つ組みの1バイト目のみ、$F7/IN $F8を
    #      伴わない簡略形」をそのまま再現する（1.21節のFDC_TC
    #      サブルーチンは使わない——あちらは`OUT $F7`/`IN $F8`まで
    #      含む完全な三つ組み用）。
    a.ld_e(0x00)
    a.label("_boot_init_drive")
    a.call("FDC_RECALIBRATE")
    a.call("F8_CONTROL")
    a.ld_a_e()
    a.ld_mem_a(REQ_HDR + 2)
    a.xor_a()
    a.call("FDC_SEEK")
    if inject_spurious_sense_int:
        a.ld_a_e()
        a.or_a()
        a.call_z("FDC_SENSE_INT")
    a.call("FDC_RECALIBRATE")
    a.inc_e()
    a.ld_a_e()
    a.dec_a()                         # E=1なら次のドライブ、E=2なら最終batch
    a.jr_z("_boot_init_drive")
    a.jp("FDC_RECALIBRATE")           # ドライブ2、最後のbatchから戻る

    # ---- HDR_STORE_AND_CHECK: 受け取ったバイト(A)をREQ_HDRへ格納し、
    #      RUN_LEN（runで受け取った通算バイト数）を進める。
    #      第11版では「Z=1ならREQ_HDR+8に到達」という8バイト固定の
    #      セマンティクスを持っていたが、第13版でrun境界駆動に書き換えた
    #      ため不要になった——runがいつ終わるかはRUN_LENの値ではなく
    #      bit1の観測で決める（呼び出し側、RECV_DISPATCH参照）。ここは
    #      「格納して数える」だけのサブルーチンに縮小した。
    #      REQ_HDR_CAPACITY（16バイト）に達したら以降は格納しない
    #      （HDR_PTRは進めない）が、RUN_LENのカウント自体は0xFFで
    #      飽和するまで続ける——run長がバッファ容量を超えても受信は
    #      止めず、呼び出し側が完成したrunを分類できるようにする
    #      （上のモジュールdocstring「run境界駆動への書き換え」節参照）。
    #      第11版から変わらず、run境界判別ループから複数箇所で呼ぶため
    #      切り出している（二重実装しない）。 ----
    a.label("HDR_STORE_AND_CHECK")
    # 第241版: 通常受信はヘッダと受信窓だけを更新する。
    # 0x11本体は別経路へ直接格納し、ゲーム領域や起動バルクには書かない。
    # 両呼出元は次の受信/要求処理でBCを設定し直す。退避は不要。
    a.ld_c_a()
    a.ld_hl_mem(WINDOW_RUN_POS)       # L=位置、H=先頭（連続2バイト）
    a.ld_a_l()
    a.or_a()
    a.jr_nz("_hdr_window_head_done")
    a.ld_h_c()                        # 位置0でだけ先頭を記録
    a.label("_hdr_window_head_done")
    a.inc_l()
    a.jr_nz("_hdr_window_pos_done")
    a.dec_l()                         # 0xFFで飽和
    a.label("_hdr_window_pos_done")
    a.ld_mem_hl(WINDOW_RUN_POS)
    # HLは従来もヘッダ格納で破壊。全呼出元は戻りHLを使わない。
    a.ld_a_mem(RUN_LEN)
    a.cp_n(REQ_HDR_CAPACITY)
    a.jr_nc("_hdr_store_skip")        # RUN_LEN >= CAPACITY: もう格納しない
    # RUN_LENから格納先を作る。次回位置のRAM保存を重複して持たない。
    a.add_a_n(REQ_HDR & 255)
    a.ld_l_a()
    a.ld_h_n(REQ_HDR >> 8)
    a.ld_hl_c()
    a.label("_hdr_store_skip")
    a.ld_a_mem(RUN_LEN)
    a.inc_a()
    a.ret_z()                          # RAM上は0xFFで飽和。呼出元は戻りA/Fを使わない
    a.ld_mem_a(RUN_LEN)
    a.label("_hdr_run_len_done")
    a.ret()

    # ====================================================================
    # FDC（μPD765 相当。$FA=ステータス、$FB=データ。公開仕様に基づく実装）
    # ====================================================================

    # ---- FDCステータス待ちのタイムアウト回数。μPD765データシートには
    #      根拠が無い、この実装だけの判断（下のFDC_IN/FDC_OUTのdocstring
    #      参照）。0xFFFF回のポーリングでも実機を模す時間ではなく、単に
    #      「有限回で必ず抜ける」ことだけを保証する値として選んでいた
    #      （前版）。第12版で0x0400へ大幅に縮小した。理由: 中断フラグ
    #      （FDC_ABORT）の導入により、1つのFDCコマンド呼び出し列の中で
    #      実際にポーリングしてタイムアウトし得るのは最大1回だけになった
    #      （一度中断すると残りのFDC_IN/FDC_OUTは即座に戻り、ポートに
    #      触れない）。したがって上限を小さくしても「タイムアウトが繰り
    #      返し発生して測定イベント上限を食い潰す」問題は再発しない一方、
    #      正常な待ち時間（実測上、数百回程度のポーリングで揃うことが
    #      多い）を誤って打ち切らない余裕は残すため、0xFFFFより十分小さく
    #      かつ0を大きく上回る値として選んだ。実機のタイミングを表す値
    #      ではない。 ----
    FDC_WAIT_TIMEOUT = 0x0400

    # ---- タイムアウト発生を記録するだけの補助ルーチン。
    #      仕様書のどこにも根拠が無い、実装上の判断（このファイルだけの
    #      追加。P_FDC_TIMEOUT_MARK のdocstring参照）。DE/HL/BCには
    #      触れない。Aは診断値で上書きされるが、全呼出元で直後に
    #      上書きまたは保存済みAFを復元する。
    #      disable_fdc_timeout_mark=True の場合は $F9 への書き込みを
    #      行わない（$F9は公式subに存在しない診断専用ポートであり、
    #      適合テストへ提出するROMではこのイベント自体を出さない選択肢
    #      を用意する）。 ----

    a.label("ENTRY_F7")
    a.xor_a()                         # 既知のA/F入力組で戻りが同じ（具体Fは未確定）
    a.call("F7_PULSE")  # 自作の既存制御値。互換値は未確定
    a.ld_mem_a(0x7F0B)
    a.ret()

    # sub-rom-entry 第5版: 要求番号を受信済みとして通常ディスパッチへ入る。
    # 完了箇所だけがRETし、引数受信・応答の途中のIDLEは従来どおり継続する。
    a.label("ENTRY_REQUEST")
    a.ld_b_a()
    a.call("RESET_HDR_RUN")
    a.inc_a()
    a.ld_mem_a(ENTRY_REQUEST_ACTIVE)
    a.ld_a_b()
    a.call("REQUEST_DISPATCH_A")
    # 第6版: 00EDは09→08→0Bまで済ませてRETする。
    # 通常の要求待ちはATNを確認してからRECV_BYTEが0Bを出す。
    a.out_imm(0xFF, PH_RECV_START_SET)
    a.jp("ENTRY_REQUEST_RETURN")

    a.label("ENTRY_REQUEST_RETURN")
    a.xor_a()
    a.ld_mem_a(ENTRY_REQUEST_ACTIVE)
    a.ret()

    # 第5版: Cは装置バイトそのもの。内部のREQ_HDRによるマスクを通さない。
    # FDC_BEGIN/OUT/IN/SENSE_INTはBC・DE・HLを保存する。
    a.label("ENTRY_SEEK")
    a.ld_a_c()
    a.cp_n(4)
    a.jr_nc("_entry_seek_sense")
    a.ld_a_d()
    # D>=3FならADDの桁上りを8へ変換する。旧分岐と同じ07/0F、1B短縮。
    a.add_a_n(0xC1)
    a.sbc_a_a()
    a.and_a(8)
    a.or_n(F8_CONTROL_VALUE)
    a.label("_entry_seek_motor")
    a.out_a(P_F8)
    a.ld_a_d()
    a.cp_n(0x7F)
    a.jr_nc("_entry_seek_sense")
    a.ld_a(0x0F); a.rst(0x08)
    a.ld_a_c(); a.rst(0x20)
    # FDC出力はDを保存するので、送る直前にシリンダを作ればAF退避は不要。
    a.ld_a_d()
    a.or_a()
    a.rra()
    a.rst(0x20)
    a.call("FDC_SENSE_INT")
    a.label("_entry_seek_sense")
    a.ld_a(4); a.rst(0x08)
    a.ld_a_c(); a.rst(0x20)
    a.rst(0x28)
    a.xor_a()                       # A=00、Z=1、P/V=1
    a.ret()

    # ---- FDCコマンド1つ分の呼び出し列の先頭で FDC_ABORT をクリアする
    #      補助ルーチン（第12版で追加）。FDC_SPECIFY/FDC_SENSE_INT/
    #      FDC_RECALIBRATE/FDC_SENSE_DRIVE_STATUS/FDC_SEEK/
    #      FDC_WRITE_SECTOR/FDC_READ_SECTOR/FDC_READ_BULKの各入口で呼ぶ。
    #      呼ばないと、過去に別のFDC
    #      コマンドで一度中断したフラグが残ったまま次のコマンドも
    #      即座に中断扱いになってしまう。第71版では全8呼出元が直後に
    #      FDC_OUTへコマンド先頭バイトを渡していたことを監査し、Aを
    #      その先頭バイトとして受け取って、クリア後にFDC_OUTへ末尾
    #      呼び出しする形へ畳んだ。他レジスタには触れない。 ----
    a.label("FDC_BEGIN")
    a.push_af()
    a.xor_a()
    a.ld_mem_a(FDC_ABORT)
    a.ld_mem_a(WINDOW_RUN_POS)         # 続くOUT $FBはwindow(a)のrun終端
    a.pop_af()
    a.jp("FDC_OUT")                  # 固定RST入口へ末尾分岐

    # 結果フェーズ7件の共通読み捨て。FDC_INはBを保存する。
    a.label("FDC_IN_7")
    # 軸C1'・m7fh: 「結果7件を読む直前にTC入力(IN $F8)が1件ある」という
    # 規則（WRITE経路が元々持っていたもの）を、WRITE・単発READ・バルクREAD
    # 3箇所の呼び出し元へ個別に書く代わりに、共通入口のここへ1箇所だけ書く。
    # 規則そのものは変えていない（位置の集約）。WRITE側にあった同趣旨の
    # 単独TC入力はここへ移したので削除した（直後のコメント参照。重複を避ける
    # ため）。正味のバイト増減は0（追加+2・削除-2）。根拠はdocs/notes/m7fh。
    a.in_port(P_F8)
    # m7lm: 結果1件目(ST0)だけをLAST_ST0に残す（再試行の判定と、9件のあとの応答の
    # 判定に使う）。残り6件は従来どおり読み捨てる。FDC_ABORTが立っているときは
    # FDC_INが読まずに戻るので、ここに残る値に意味は無い（判定側でFDC_ABORTを見る）。
    a.rst(0x28)
    a.ld_b_a()
    # m7lq: 結果3件目(ST2)のCONTROL MARK(bit6)が立っていれば、ICが正常でも
    # LAST_ST0へ0x40をORして失敗として扱う（再試行と9件のあとの応答は、どちらも
    # LAST_ST0のbit7-6だけを見るので、この1箇所で両方に効く）。根拠は1.58節
    # （m7lo: 公式は削除マークでも9件読み直し、ほかの失敗と同じ応答を返す）と、
    # 公開データシートのST2 bit6の意味だけである。公式がCMを見て判断している
    # とは言わない——測った失敗と成功に同時に合う最小の形として選んだ。
    a.rst(0x28)
    a.rst(0x28)
    a.and_a(0x40)
    a.or_b()
    a.ld_mem_a(LAST_ST0)
    a.label("_fdc_in_7_no_cm")
    a.label("_fdc_in_7_loop")
    for _ in range(4):                # 4回のRSTはカウンタ付きループより1バイト短い
        a.rst(0x28)
    a.ret()

    # IN/OUTの有限待ちを共有する。A=期待するRQM/DIO、Z=転送可。
    # BC/DEをここで保存し、IN/OUT側の重複したDE退避を省く。
    # ポートアクセス・中止条件は同じ。
    a.label("FDC_WAIT")
    a.push_de()
    a.push_bc()
    a.ld_b_a()
    a.ld_a_mem(FDC_ABORT)
    a.or_a()
    a.jr_nz("_fdc_wait_return")
    a.ld_de_imm(FDC_WAIT_TIMEOUT)
    a.label("_fdc_wait_loop")
    a.in_port(P_FDC_STAT)
    a.and_a(RQM | DIO)
    a.cp_b()
    a.jr_z("_fdc_wait_return")
    if not break_fdc_timeout_reads_anyway:
        a.and_a(RQM)
        a.jr_nz("_fdc_wait_abort")
    a.dec_de()
    a.ld_a_d()
    a.or_e()
    a.jr_nz("_fdc_wait_loop")
    a.call("FDC_TIMEOUT_MARK")
    if break_fdc_timeout_reads_anyway:
        a.xor_a()                     # 故障注入だけは転送へ継続
        a.jr("_fdc_wait_return")
    a.label("_fdc_wait_abort")
    if emit_fdc_abort_mark:
        a.ld_a_b()
        a.and_a(DIO)
        a.ld_a(FDC_ABORT_MARK_OUT_VALUE)
        a.jr_z("_fdc_wait_mark")
        a.ld_a(FDC_ABORT_MARK_IN_VALUE)
        a.label("_fdc_wait_mark")
        a.out_a(P_FDC_TIMEOUT_MARK)
    # 到達時Aは00/80、タイムアウト印A5、または中断印5A/5B。
    a.inc_a()                        # どの経路でも非0・NZを作る
    a.ld_mem_a(FDC_ABORT)
    a.label("_fdc_wait_return")
    a.pop_bc()
    a.pop_de()
    a.ret()

    # ---- SENSE INTERRUPT STATUS。
    # μPD765/8272データシート: この結果フェーズのバイト数は固定2バイト
    # ではない。ST0（r0）のInterrupt Codeフィールド（bit7-6）が
    # 「Invalid Command」（10）の場合——このコマンドが発行された時点で
    # 保留中の（SEEK/RECALIBRATE完了による）割り込みが1件も無かった
    # 場合に該当する——結果フェーズはST0の1バイトのみで終わり、2バイト目
    # （PCN）は存在しない。呼ぶたびに機械的に2バイト読んでいた旧実装は、
    # この場合に来ないはずの2バイト目を待ち続けて無限スピンする
    # （FDC_IN側のタイムアウトはこれを止血するが、根本はここで直す）。
    # r0のIC field(bit7-6)を確認し、Invalid Command(10xxxxxx)でなければ
    # （＝正常に割り込みを拾えた場合）だけ2バイト目を読む。 ----
    a.label("FDC_SENSE_INT")
    a.ld_a(0x08); a.rst(0x08)
    a.rst(0x28)     # r0 = ST0
    if break_sense_int_result_count:
        # 検出力確認用（tools/verify_l3.sh --break-sense-int-count）:
        # 本版で修正する前の挙動（ST0の中身を見ずに無条件で2バイト目を
        # 読む）をそのまま再現する。
        a.jp("FDC_IN")       # r1（本来存在しない場合がある）
    else:
        a.and_a(0xC0)         # ST0 bit7-6 = Interrupt Code field
        a.cp_n(0x80)          # 10 = Invalid Command（保留中の割り込み無し）
        # 第69版容量圧縮: 旧JR→CALL→RETと戻り先・A・スタック最終状態は同一。
        a.ret_z()              # r1(PCN)は存在しない。読まない
        a.jr("_sense_result_in")  # ST3と同じ末尾分岐を共有

    # ---- RECALIBRATE（指定ドライブをトラック0へ）。
    #      引数: E = ドライブ番号(0-3)。第18版でドライブ番号引数化した
    #      （仕様書1.22節・`docs/notes/m6r-specify-vs-seek.md`が
    #      batch1/2/3をドライブ0、batch4/5/6をドライブ1、batch7を
    #      ドライブ2と確定させたが、旧実装はドライブ0決め打ちで
    #      batch3以降を再現できなかった）。
    #      μPD765/8272データシート（公開仕様）: RECALIBRATEコマンド
    #      フェーズ第2バイトの下位2ビット(US1,US0)がドライブ選択、
    #      bit2(HD)がヘッド選択。本実装はヘッド0のみを扱うため、
    #      第2バイトはE(ドライブ番号)をそのまま使う。
    #      Eはこのファイルの他のFDCサブルーチン(FDC_BEGIN/FDC_OUT/
    #      FDC_IN/FDC_SENSE_INT)がいずれもDEを保存して戻るため、
    #      呼び出しをまたいでも壊れない。 ----
    a.label("FDC_RECALIBRATE")
    a.ld_a(0x07); a.rst(0x08)   # クリア後にコマンド送出
    a.ld_a_e()
    a.label("_fdc_seek_last_parameter")
    a.rst(0x20)                     # RECALIBRATEのunit / SEEKのシリンダ
    # 第70版・m7by容量圧縮: 末尾call+retはcalleeへのJPと同じ戻り先になる。
    a.jr("FDC_SENSE_INT")

    # ---- SENSE DRIVE STATUS（第9版で追加。仕様書6節14項）。
    # μPD765/8272 系データシートに定義されたコマンド0x04。他のコマンドと
    # 違い割り込み待ち・実行フェーズ（データ転送）を持たず、コマンド
    # フェーズ2バイト（コマンド＋unit/head）を送った直後に結果フェーズ
    # 1バイト（ST3）を返す、もっとも単純な「コマンド→結果」の往復。
    # 呼ぶたびに毎回ホスト側の状態（RECALIBRATE/SEEK/READ実行中かどうか）
    # に関わらず一意に定義された結果が返るため、他のFDCシーケンスの
    # 副作用を気にせず独立に呼べる。結果（ST3）はAレジスタに残す。
    a.label("FDC_SENSE_DRIVE_STATUS")
    a.ld_a(0x04); a.rst(0x08)   # クリア後にコマンド送出
    if break_drive_selector:
        a.xor_a()
    else:
        # 第78版・1.46節: 要求byte2 bit0を公開unitへ伝播する。
        a.ld_a_mem(REQ_HDR + 2)
        a.and_a(0x01)
    a.rst(0x20)                    # unit=byte2 bit0, head=0
    a.label("_sense_result_in")
    a.jp("FDC_IN")                      # 結果フェーズ: ST3（末尾呼び出し、Aに残る）

    # ---- SEEK（引数: E=ドライブ番号(0-3), A=目的シリンダ）。
    #      第18版でドライブ番号引数化（FDC_RECALIBRATEと同じ根拠・
    #      同じビット割り当て。上のFDC_RECALIBRATEのコメント参照）。----
    a.label("FDC_SEEK")
    a.push_af()
    if not break_drive_selector:
        # 第78版・1.46節: FILES経路が共有するFDC入口で、
        # 要求byte2 bit0をSEEKのEと後続SENSE/READのunitへ伝播する。
        a.ld_a_mem(REQ_HDR + 2)
        a.and_a(0x01)
        a.ld_e_a()
        a.ld_a_mem(REQ_UNIT_HEAD)
        a.or_e()
        a.ld_mem_a(REQ_UNIT_HEAD)
    a.ld_a(0x0F); a.rst(0x08)   # クリア後にコマンド送出
    a.ld_a_e(); a.rst(0x20)       # unit=E(ドライブ番号), head=0
    a.pop_af()
    a.jr("_fdc_seek_last_parameter")  # 最後のパラメータとSENSE INTを共有

    # ---- m7fv容量圧縮（候補C1）: SEEK→SENSE DRIVE STATUS→単発F7の4命令
    #      （ld_e(0x00); call FDC_SEEK; call FDC_SENSE_DRIVE_STATUS;
    #      out_imm(P_STROBE, BOOT_F7_VALUE)）が、WRITE直前・交換#3準備・
    #      交換#14準備の3箇所に一字一句同一のまま重複していた
    #      （事前登録docs/notes/m7fu-capacity-compression-preregistration.md）。
    #      命令列は1バイトも変えず、3箇所を1箇所へ移してcallに置き換える
    #      純粋なコード移動。到達は下の呼び出し元だけで、フォールスルーは
    #      無い。振る舞いは不変（各呼び出し元でA・フラグへの依存が無いことを
    #      m7fvで確認済み）。 ----
    a.label("_seek_sense_f7_shared")
    # 通常のFDC_SEEKは要求からEを設定するため、重複するE=0は要らない。
    if break_drive_selector:
        a.ld_e(0x00)
    a.call("FDC_SEEK")
    a.call("FDC_SENSE_DRIVE_STATUS")
    a.label("F7_PULSE")
    a.out_imm(P_STROBE, BOOT_F7_VALUE)
    a.ret()
    # 交換#3・交換#14はさらに後続の3命令
    # （call FDC_READ_SECTOR; ld_a(0x01); ld_mem_a(SECTOR_READY)）まで
    # 一致していたため、これも合わせて共有する。
    a.label("_seek_sense_f7_read_shared")
    a.call("_seek_sense_f7_shared")
    # 容量圧縮（SAVE ,A 追加分の相殺）: READ完了→SECTOR_READY=1の3命令は
    # 一般READ・交換#3の各所でも同一だったので、ここから入れるようにした。
    a.label("_read_sector_ready")
    a.call("FDC_READ_SECTOR")
    a.label("_sector_ready_set")       # 第223版: 複数セクタの一般READもここから入る
    a.ld_a(0x01)
    a.ld_mem_a(SECTOR_READY)
    a.ret()
    # 単発応答の保留（EXCHANGE3_RESPONSE_PENDING=1）してアイドルへ戻る共有末尾。
    # 呼び出し元の同一3命令を1箇所へ移しただけで、フォールスルーは無い。
    if break_fixed_byte_cutoff:
        a.label("_response_pending_idle")
        a.ld_a(0x01)
        a.ld_mem_a(EXCHANGE3_RESPONSE_PENDING)
        a.jp("IDLE_DISPATCH")

    # 第241版: 1.35aの0x11,01,D,T,RをREQ_HDRに残し、
    # 本体256バイトだけを作業域の2区間へ順番に保持してFDCへ渡す。
    a.label("FDC_WRITE_SECTOR")
    # 1.35a節の要求5バイトは 11,01,D,T,R。旧独自値00は書かせない。
    a.ld_hl_mem(REQ_HDR + 1)           # L=件数、H=ドライブ指定
    a.dec_l()
    a.ret_nz()
    # WRITEの直前のS（1.35a節）は、初回が `0x14, D` のD、以降が0x06。
    # Sが0x06でもDでもなければ拒む。
    # E = 要求のD（bit0）。下のunit/head合成でもそのまま使う（FDC_BEGIN/OUTはDEを保存）。
    a.ld_a_h()
    a.and_a(0x01)
    a.ld_e_a()
    a.ld_a_mem(WRITE_LAST_S)
    a.cp_n(0x06)
    a.jr_z("_write_s_ok")
    a.cp_e()
    a.ret_nz()
    a.label("_write_s_ok")
    a.ld_a(0x45); a.rst(0x08)   # クリア後にWRITE DATA + MF=1を送出
    if break_drive_selector:
        a.ld_a_mem(REQ_HDR + 3)         # unit/head = drive0 | (H<<2)。Hは論理トラックのbit0
        a.ld_d_a()                      # 論理トラックをDへ退避（下のC・Hで読み直さない）
        a.and_a(0x01)
        a.rlca()
        a.rlca()
        a.rst(0x20)
    else:
        # 第141版・m7go/m7gq: 公式はSAVE"2:.."条件でWRITE DATA自身のunit/head
        # をB側で発行するが、旧実装は「drive0 | (H<<2)」のみでA側に留まって
        # いた(m7go・U2成立)。FDC_SEEK入口(1.46節)と同じ情報源REQ_HDR+2
        # bit0を同じ形で読み、H<<2とOR合成する(m7gq事前登録・案1)。
        a.ld_a_mem(REQ_HDR + 3)         # unit/head = (REQ_HDR+2 bit0) | (H<<2)。Hは論理トラックのbit0
        a.ld_d_a()                      # 論理トラックをDへ退避（下のC・Hで読み直さない）
        a.and_a(0x01)
        a.rlca()
        a.rlca()
        a.or_e()
        a.rst(0x20)
    # 第56版・m7ax: C と H は**データ部の直前2バイト目**（論理トラック）から
    # 導く。実測で C == track>>1、H == track&1 が63/63で一致した。
    # 第54版は C を直前SEEKの目的シリンダから、H を REQ_H から取っていたが、
    # どちらも「たまたま一致していた」経路であり、制御レコードが持っている
    # 値をそのまま使うほうが測定に忠実（かつSEEKのラッチが不要になる）。
    if break_write_coords:
        # 検出力確認用の故障注入: 論理トラックをそのままCとして使い、Hを0にする
        a.ld_a_mem(REQ_HDR + 3); a.rst(0x20)
        a.xor_a(); a.rst(0x20)
    else:
        a.ld_a_d()
        # unit/head合成後はcarry=0。FDC_OUTもAFを保存する。
        a.rra()                                                 # C = track >> 1
        a.rst(0x20)
        a.ld_a_d()
        a.and_a(0x01)                                           # H = track & 1
        a.rst(0x20)
    a.ld_a_mem(REQ_HDR + 4); a.call("FDC_OUT_THEN_N1")   # R = データ部の直前1バイト（続くN=1の送出も共有列）
    # m7lp: N = 1 (256バイト/セクタ) の送出は FDC_OUT_THEN_N1 の中で行う
    # 第68版・m7bz追加測定: 公式WRITE 8/8でEOTは媒体形状（16セクタ）、
    # GPLは公開uPD765形式のN=1短GAP分類。READ側のEOT/GPL流用は6/8一致
    # にしかならなかったため、WRITE専用値に分ける。
    a.ld_a(0x10); a.call("FDC_OUT_EOT_GPL_DTL")   # EOT = 1トラックのセクタ数（GPL・DTLは共有列）

    # データフェーズ: SECTOR_BUFの先頭から受信順に256バイト。
    a.ld_hl_imm(WRITE_BUF)
    if break_write_data_window:
        # tools/verify_l3.sh の書き込み検証が検出力を持つことを確認する
        # ためだけの故障注入。データ部の開始位置を1バイトずらす
        # （1.35節が確定した「末尾ちょうど256バイト」から外す）。
        a.inc_l()
    a.ld_b(0x00)
    a.label("_write_loop")
    a.ld_a_hl()
    a.rst(0x20)
    a.inc_hl()
    a.djnz("_write_loop")

    # 第68版訂正: FDCへのTCはIN F8。公式8/8でデータ256件直後・
    # 結果7件前に1件ある。これによりEOTが媒体末尾でも1セクタで完了する。
    # 軸C1'・m7fh: このTC入力(IN $F8)は、ここに単独で置く代わりに
    # FDC_IN_7の先頭へ移した（発行I/O列は不変。重複を避けるためここでは
    # 発行しない）。
    a.jp("FDC_IN_7")                 # RETを共有する末尾呼び出し
    # 第68版・m7bz: 公式8/8では結果直後にTCを出さずmainからの受信が先行。
    # TC/F7は次のWRITE直前に置く。結果を読んだらFDC_IN_7から戻る。

    # ---- 第69版・m7bw: window(a)通常要求9種の確定長判定。
    # EXCHANGE3_REQUEST_ACTIVE中はREQ_HDR/RUN_LENの既存2/5/1累積を優先する。
    # 第70版のK00列Bは交換#3専用状態で結線する。
    # 第69版はWRITE種別だけ位置5を専用受信経路へ結線する。
    # 1.11a: 独立した00/03は1件で完了。交換#3の途中の00は上記状態で除外する。
    # それ以外の表の0は未観測種として完了扱いにしない。
    a.label("WINDOW_RUN_COMPLETE")
    a.ld_a_mem(WINDOW_RUN_HEAD)
    a.ld_e_a()
    a.ld_d_n(0)
    a.ld_hl("_window_run_lengths")
    a.add_hl_de()
    a.ld_a_hl()
    a.cp_n(1)                         # 未観測種(0)はCy=1・NZで返す
    a.ret_c()
    a.label("_window_run_known")
    # HLは確定長の表を指す。呼出し側はBを参照しないので直接比較する。
    a.ld_a_mem(WINDOW_RUN_POS)
    a.cp_hl()
    a.ret()
    a.label("_window_run_lengths")
    for _head in range(0x18):
        a.data({0x00: 1, 0x03: 1, 0x02: (0 if restore_request_kind_length6 else
                             (early_response_after or 5)),
              0x06: 1, 0x07: 1, 0x0B: 5,
              0x0D: 4, 0x0E: 7, REQUEST_KIND_WRITE: 5,
              0x12: 1, 0x14: 2, 0x17: 2}.get(_head, 0))

    # 1.36c: ヘッダと本体を直接受信するため、16バイトの要求バッファの
    # 上限・run長の飽和に依存しない。
    a.label("_general_load_run")
    # 1.36c: 読みのあとにもLOAD/RUNを受け付ける。先行要求の
    # 遅延データ接続を、この入口だけで解除する。
    a.xor_a()
    a.ld_mem_a(SECTOR_READY)
    a.call("RECV_WORD_BE")             # HL=実行/書き込み先
    a.ld_a_b()
    # 0x09/0x15/0x16も同じ上位先行の番地受信を使う。RUNだけ番地へ移る。
    # 完了後は公開入口で直接受信するため、応答抑止フラグは不要。
    a.cp_n(0x0D)
    a.jr_nz("_general_load")
    # 第229版: 実行先へのレジスタ状態。HLは受信した番地を維持し、
    # IX・IY・Iには触れない。通常のFDC経路はDI済み。EIして公開入口へ
    # 戻った場合の許可状態は、従来どおり次のLOAD/RUNでも維持する。
    a.im0()                            # 1.36c: 実行先ではモード0
    if dry_run_sub_entry_delay is not None:
        a.ld_b_n(dry_run_sub_entry_delay)
        a.label("_sub_entry_delay")
        a.djnz("_sub_entry_delay")
    # 第230版: POP AFでフラグを設定し、その後はフラグを変更しない。
    a.ld_sp(0x8000)
    a.ld_bc_imm(0x00C1)
    a.push_bc()
    a.pop_af()
    a.ld_c_n(0x0D)
    a.ld_d_b()
    a.ld_e_b()
    a.jp_hl()
    a.label("_general_load")
    a.ex_de_hl()                       # DE=番地を保ったまま長さを受信
    a.call("RECV_WORD_BE")
    a.ex_de_hl()                       # HL=番地、DE=長さ
    a.ld_a_b()
    a.cp_n(0x09)
    a.jr_z("_general_range_send")      # 最終0x0Cの後に0x0Bを出さず送出へ
    a.inc_de()                        # 長さ0も転送せず公開入口へ戻す
    a.label("_general_load_check")
    a.dec_de()
    a.ld_a_d()
    a.or_e()
    a.jp_z("SUB_REQUEST_RETURN")
    a.ld_a_b()
    a.rra()                            # 0x09は分岐済み。受信は偶数、0x15は奇数
    a.jr_nc("_general_load_byte")
    # 既存の送信は2件一組。残り0/1なら何も送らず、Lを超えない。
    a.dec_de()
    a.ld_a_d()
    a.or_e()
    a.jp_z("SUB_REQUEST_RETURN")
    # 第238版: 2件目の受理解除後、次のRFDかATNまで待つ。
    # 単発の確認だけだと、確認直後にmainがATNを上げた場合にRFD待ちへ固着する。
    a.label("_request15_next_pair")
    a.in_port(P_PIO_C)
    a.and_a(FE_BIT_SEND_RECV_READY | FE_BIT_IDLE_RECV)
    a.jr_z("_request15_next_pair")
    a.and_a(FE_BIT_IDLE_RECV)
    a.jp_nz("SUB_REQUEST_RETURN")
    a.call("SEND_BUFFER_PAIR")         # 読み応答と同じ送信手順、HLは2進む
    a.jr("_general_load_check")
    a.label("_general_load_byte")
    a.rst(0x10)
    a.ld_hl_a()
    a.inc_hl()
    a.ld_a_b()
    a.cp_n(0x16)
    a.jr_nz("_general_load_check")
    # 第231版: 奇数Lの詰め物なしは未測定。RECV_BYTEで最後の組の解除まで待つ。
    a.dec_de()
    a.ld_a_d()
    a.or_e()
    a.jp_z("SUB_REQUEST_RETURN")
    # 仕様とINの位置が1つ違うが、mainは次のOUT $FF,0x0Bまで値を保持する。
    a.label("_general_load_pair_second")
    a.in_port(P_PIO_A)
    a.ld_hl_a()
    a.inc_hl()                         # 次の本体バイトへ進む
    a.jr("_general_load_check")

    a.label("_general_transfer_end")

    # 第228版: 読み応答の既存2件送信を共用。第238版はATNの確認を追加する。
    # BC/DEを保存し、HLに次の送信位置を返す。
    a.label("SEND_BUFFER_PAIR")
    a.call("WAIT_FE_SEND_RECV_READY")
    a.ld_a_hl()
    a.out_a(P_PIO_B)
    a.inc_hl()
    a.out_imm(0xFF, PH_SEND_DATA_SET)
    a.label("_send_pair_first_ack")
    # 第243版・B121: 0x12も0x15と同じく1件目の直後にATNを受ける。
    # ATN時は2件目を書かず、既存のDAV解除・DAC解除待ちを通って呼出元へ戻る。
    a.in_port(P_PIO_C)
    a.and_a(FE_BIT_IDLE_RECV)
    a.jp_nz("SEND_DATA_END")
    # 旧OR B / CP 1D / JP Zの非分岐21Tを維持（JP NZ 10 + LD 7 + NOP 4）。
    # 次のメモリ値を読むだけの7T。A/Fは直後のIN/ANDが上書きし、BC/DE/HLは保存。
    a.ld_a_hl()
    a.nop()
    a.label("_send_pair_ack_check")
    a.in_port(P_PIO_C)
    a.and_a(FE_BIT_SEND_ACK_DONE)
    a.jr_z("_send_pair_first_ack")
    a.ld_a_hl()
    a.out_a(P_PIO_B)
    a.inc_hl()
    a.ld_mem_hl(RESP_PTR)
    a.jp("SEND_DATA_END")

    # ---- 第65版・m7bj: 一般読み出し要求のハンドラ（1.36節）。
    # 先頭バイト0x02・run長5であることは呼び出し側（表引き、下記
    # _general_read_check_done手前）で確定済み。1.36節が27/27・例外0で
    # 確定した座標フィールド位置は末尾相対で「論理トラック=位置-1、
    # R=位置0(末尾)」——run長5の実アドレスでは論理トラック=REQ_HDR+3、
    # R=REQ_HDR+4になる。旧実装（第63版・m7bf〜第64版・m7bg）は
    # run長を6と誤認していたため、同じ「末尾から2バイト」という位置公式の
    # まま REQ_HDR+4/+5 を読んでおり、座標が1バイトずれていた（1.36節
    # 「壊れていたのはレコード長のほう」）。
    #
    # 一方、FDC_SEEK/FDC_READ_SECTORは共有ルーチンで、C/Rの格納先を
    # 固定アドレス REQ_HDR+4（C）・REQ_HDR+6（R）に決め打ちしている
    # （旧8バイト形式`02 01 00 <b3> <b4> 06 12 60`の位置そのまま。
    # FDC_READ_SECTORのコメント「C = 直前SEEK対象(byte4)」参照）。
    # そのため計算したCの書き込み先(REQ_HDR+4)と、読み込んだ生のR
    # (REQ_HDR+4)の位置が重なる。**Rを先に読み出してREQ_HDR+6へ退避
    # してから、REQ_HDR+4をCで上書きする。**
    # 公式も READ の直前に SEEK→SENSE_INT→SENSE_DRV を出している（m7be）。
    # 応答の1バイトは実測で EXCHANGE3_OBSERVED_RESPONSE と同一値だった。
    # **フォールスルーが来ない位置**（直上はFDC_READ_SECTORのret）に置く。
    a.label("_general_read_request")
    if intervene_no_disk_wait:
        # 使い捨て介入: 「公式main自身が待ちを打ち切る」仮説だけを検証する。
        # 媒体検出信号が未確定なので、フラグ時の一般READを無条件に閉じ込める。
        # FILES 2では既存のbyte2 bit0伝播によりB-unit/head0を問い合わせる。
        a.call("FDC_SENSE_DRIVE_STATUS")
        a.jr("_general_read_request")
    a.call("_general_read_buffer")
    a.jp("REQUEST_DONE")

    # sub-rom-entry 第6版: 06A6の受信順で0x02と同じ読みを行う。
    # B=P1（セクタ数）、C=D（ドライブ）、D=T（論理トラック）、E=R。
    a.label("ENTRY_READ")
    a.ld_hl_imm(REQ_HDR + 1)
    for index, put in enumerate((a.ld_hl_b, a.ld_hl_c, a.ld_hl_d, a.ld_hl_e)):
        if index:
            a.inc_hl()
        put()
    a.label("_general_read_buffer")
    # 048Fも0x02も、読み終えたらデータを保持して06/12を待つ。
    # 待ち状態を先に設定し、本体のRETを共用する。送出は12だけが開く。
    a.ld_a(0x06)
    a.ld_mem_a(POST_BULK_ACTIVE)
    a.ld_mem_a(DATA_RESPONSE_CLOSED)
    a.ld_hl_imm(SECTOR_BUF)

    a.label("_general_read_at")
    a.call("F8_CONTROL")
    a.push_hl()                         # decode/SEEKがHLを使う間、読み先を保持
    a.call("_read_request_decode")     # 第223版: 1.36a節の論理トラック解釈（A=C）
    # 第233版の既存処理圧縮(1/3): FDC_SEEKはEを要求から設定する。
    if break_drive_selector:
        a.ld_e(0x00)
    # m7gc事前登録（general_read_request）: FDC_SEEK直前・A=C(目的シリンダ)
    # のまま。cylはこのAを直接動かす陽性対照。
    _emit_probe("general_read_request")
    a.call("FDC_SEEK")                # A = C のまま
    # 仕様書1.63節（第211版、第212版で手順2を訂正）: SEEK（SENSE INTERRUPT
    # STATUS込み）は1回だけ発行し、以降はSENSE DRIVE STATUSのST3 bit3
    # （媒体の有無。m7lv測定）が1になるまでSENSE DRIVE STATUSだけを
    # 繰り返す。SEEK・SENSE INTERRUPT STATUSは繰り返さない。bit3=0の間は
    # 再アームしない（6バイト目を受け取らない）。
    a.label("_general_read_wait_media")
    a.call("FDC_SENSE_DRIVE_STATUS")  # ST3はAに残る
    a.and_a(0x08)                     # bit3 = 媒体あり
    a.jr_z("_general_read_wait_media")
    a.out_a(P_STROBE)                # bit3=1を確かめたA=08。READの前にF7
    # 第223版・1.36b節: P1 は読むセクタの数。READ DATA は EOT=16 で1回発行し、
    # R から P1 セクタ（256×P1 バイト）読んだところで TC を出して止める。
    # R + P1 - 1 > 16 ならトラックの終わりを越えて FDC が異常終了（End of
    # Cylinder）し、既存の再試行（最大9回）を経て失敗の応答になる。
    # P1 = 0 と P1 >= 17 は 17 セクタとして扱う（R >= 1 なので必ずトラックの
    # 終わりを越え、同じ形で失敗する。1.36b節の「P1 = 0 も同じ形で失敗する」。
    # P1 >= 17 を 17 に丸めるのはバッファの大きさのための自作側の判断）。
    # EOT=16 は 1.36b節で測った 16 セクタ/トラックの媒体の値で、他の EOT は
    # 未測定（WRITE の EOT と同じく媒体形状の 16 を固定で使う）。
    a.pop_hl()                         # 0x02は5000、0x0Eは受信したAH,AL
    a.ld_e(0x10)                       # EOT = 16（兼 P1-1 の上限）
    a.ld_a_mem(REQ_HDR + 1)            # P1
    a.dec_a()                          # P1-1（P1=0 は 0xFF になる）
    a.cp_e()
    a.jr_c("_general_read_count_ok")   # 1 <= P1 <= 16
    a.ld_a_e()                         # 範囲外は 17 セクタ
    a.label("_general_read_count_ok")
    a.inc_a()
    a.add_a_h()                        # 下位は不変、上位にセクタ数を加える
    a.ld_d_a()                         # 読み終わりの上位 = H + セクタ数
    a.call("FDC_READ_SECTORS")
    a.jp("_sector_ready_set")          # 共有末尾から呼出元へ戻る


    # 第223版・1.36a節: 読み要求 [0x02, P1, D, T, R] の座標をFDC共有位置へ置く。
    # 論理トラック変換が有効なドライブ（0x17,mで有効化）は C=T>>1・H=T&1、
    # 無効なら C=T・H=0。REQ_HDR+4←C、REQ_HDR+6←R、REQ_H・REQ_UNIT_HEAD←H。
    # 戻り: A=C。
    # 自作側の判断（1.36a節で未測定）: ドライブ2（D bit0=1）は m & 0x0E が
    # 非0なら有効とする。ドライブ1は m bit0。
    # P1 はここでは使わない（座標の解釈に効かない。1.36a節）。第223版・1.36b節の
    # 「P1 = 読むセクタの数」は呼び出し元の _general_read_request が扱う。
    a.label("_read_request_decode")
    a.ld_a_mem(REQ_HDR + 4)
    a.ld_mem_a(REQ_HDR + 6)           # Rを退避（REQ_HDR+4をCで上書きする前）
    a.ld_a_mem(REQ_HDR + 2)
    a.rra()                           # CY = D bit0（ドライブ2か）
    a.sbc_a_a()                       # CY=0: 0x00, CY=1: 0xFF
    a.and_a(0x0D)
    a.inc_a()                         # ドライブ1: 0x01、ドライブ2: 0x0E
    a.ld_hl_imm(LOGICAL_TRACK_FLAGS)
    a.and_hl()                        # Z=1: 変換無効
    a.ld_a_mem(REQ_HDR + 3)           # T（ldはフラグを変えない）
    a.ld_b_a()
    a.jr_z("_read_decode_plain")
    # 第223版: 容量のため、H・unit/headの格納を2つの場合で共有した（値は同じ）。
    a.label("_read_decode_logical")
    a.and_a(0x01)                     # H = T & 1
    a.srl_b()                         # C = T >> 1
    a.jr("_read_decode_store")
    a.label("_read_decode_plain")
    a.xor_a()                         # H = 0、C = T
    a.label("_read_decode_store")
    a.ld_mem_a(REQ_H)
    a.rlca()
    a.rlca()
    a.ld_mem_a(REQ_UNIT_HEAD)         # unit/head = drive0 | (H<<2)
    a.ld_a_b()
    a.ld_mem_a(REQ_HDR + 4)
    a.ret()

    # 0x11の5バイトヘッダが確定した入口。本体だけを256バイト受信する。
    # REQ_HDRのD/T/Rを保持するため、本体をHDR_STORE_AND_CHECKへ渡さない。
    a.label("_recv_dispatch_write_stream")
    # 第69版・m7bz: 公式mainのWRITE runはK00で、位置1〜5だけが通常RECV、
    # 残る256件は128組の2件受信だった（8 run、全2088位置で例外0）。
    # WINDOW_RUN_COMPLETEのK00確定長を5にしたため、長さ1のK00はここへ
    # 到達せず、WRITEだけが位置5から入る。各組は、1件目を通常RECVの
    # 手順2〜6で取り、完了0Cを出す前に2件目を直接読む。
    a.ld_hl_imm(WRITE_BUF)
    a.ld_b(0x80)                         # 128組 = 256バイト
    a.label("_write_recv_pair")
    a.out_imm(0xFF, PH_RECV_START_SET)
    a.call("RECV_FIRST_ARMED")
    a.ld_hl_a()
    a.label("_write_store_first_advance")
    a.inc_hl()                         # 2命令の直置きはCALLより小さい
    a.in_port(P_PIO_A)
    a.ld_hl_a()
    a.inc_hl()                         # 対の2件目（受理解除後のラッチ）
    a.out_imm(0xFF, PH_RECV_ACK_CLR)     # 2件をまとめて完了
    a.djnz("_write_recv_pair")
    # 128組完了時は直下のWRITE処理へフォールスルーする。

    a.label("_recv_dispatch_write_sector")
    # 第68版・m7bz訂正: 長さ261 run末尾からWRITE発行までにモータ制御
    # OUT F8 1件・F7出力1件・TC入力0件（各8/8）。TC入力はデータ直後に
    # FDC_WRITE_SECTORが行うため、READ用FDC_TCをここでは流用しない。
    a.call("F8_CONTROL")
    # 公式8/8のWRITE直前FDC列はSEEK→SENSE INTERRUPT→SENSE DRIVE。
    # FDC_SEEKがSENSE INTERRUPTまで含むため、制御レコードの論理トラック
    # からCを再導出してSEEKし、ドライブ状態を1回読んでからF7を出す。
    a.ld_a_mem(REQ_HDR + 3)
    a.or_a()
    a.rra()
    # m7gc事前登録（recv_dispatch_write_sector）: 共有ルーチン呼び出し直前。
    # 共有ルーチンはAを読み直さずFDC_SEEKへ渡すため、cylはこの位置で
    # 直接末端に届く。
    _emit_probe("recv_dispatch_write_sector")
    a.call("_seek_sense_f7_shared")
    a.call("FDC_WRITE_SECTOR")
    if break_write_ack:
        # 故障注入: 結果後の受信ディスパッチへ戻さず、応答を抑止する。
        a.jp("_recv_dispatch_write_sector")
    # 第68版: 結果直後はmainの1バイト受信が先行（8/8）。その要求は既存の
    # 単発応答表を通り、第57版で確定したWRITE応答と同じ値を返す。
    # ここから明示SENDすると公式mainと送信同士で衝突するため行わない。
    # #7/#8境界では直前READの未消費データが残るが、mainはWRITEへ移った
    # ため無効化する。POST専用交換も完了済みへ畳み、要求グループ2が
    # 読み出し後経路へ横取りされないようにする（公式8/8の応答分類）。
    a.ld_a(0xFF)
    a.ld_mem_a(POST_BULK_ACTIVE)
    a.xor_a()
    a.ld_mem_a(SECTOR_READY)
    a.jp("IDLE_DISPATCH")

    # ---- 第55版・m7aw: 交換#14のREAD準備（共通ルーチン）。
    #      引数: HL = 6バイトエントリ(c_pos, r_pos, sectors, dest_lo,
    #      dest_hi, h_xor)の先頭。中身は上の呼び出し側の表と同じ。 ----
    a.label("_bulk_read_do")
    a.ld_de_imm(BR_CPOS)                 # エントリをRAMへ複写する
    # 起動時バルク用の6バイト転記。BCは直後に再設定される。
    a.ld_bc_imm(6)
    a.ldir()
    a.call("F8_CONTROL")
    a.ld_hl_mem(BR_CPOS)             # 第231版容量圧縮: 隣接バイトを読んだHは直後に置換
    a.ld_h_n(REQ_HDR >> 8)
    a.ld_a_hl()
    a.ld_c_a()                        # SEEKとREADで使うCをレジスタで保持
    if break_drive_selector:
        a.ld_e(0x00)
    # m7gc事前登録（bulk_read_do）: FDC_SEEK直前。
    _emit_probe("bulk_read_do")
    # 第238版容量圧縮: 同じ3呼出しを既存の共有列へ（6バイト削減）。
    a.call("_seek_sense_f7_shared")
    # バルクの引数は一度RAMへ保存して読み直さず、C/D/Bで引き渡す。
    # FDC_BEGIN/OUTはBC/DEを保存。I/Oの順序・引数・セクタ数は同じ。
    a.label("FDC_READ_BULK")
    a.ld_a(0x46); a.rst(0x08)
    a.ld_a_mem(REQ_HDR + 1)
    a.ld_b_a()
    a.ld_a_mem(BR_HXOR)
    a.xor_b()
    a.ld_d_a()
    a.and_a(1)
    a.rlca(); a.rlca(); a.rst(0x20)  # unit/head
    a.ld_a_c(); a.rst(0x20)         # C
    a.ld_a_d(); a.rst(0x20)         # H
    a.ld_hl_mem(BR_RPOS)
    a.ld_h_n(REQ_HDR >> 8)
    a.ld_a_hl()
    a.ld_b_a()
    a.call("FDC_OUT_THEN_N1")       # R, N
    a.ld_a_mem(BR_SECT)
    a.ld_c_a()
    a.dec_a()
    a.add_a_b()
    a.call("FDC_OUT_EOT_GPL_DTL")    # EOT=R+件数-1
    a.ld_hl_mem(BR_DEST)
    a.label("_bulk_read_sector")
    a.call("FDC_READ_256")
    a.dec_c()
    a.jr_nz("_bulk_read_sector")
    a.call("FDC_IN_7")
    a.jr("_read_done")                  # 同じTC末尾を共有。読みのI/O順は不変


    # 表本体（データであって実行されない。直上は終端処理への分岐）
    for _i, (_c, _r, _sec, _dst, _hx) in enumerate(
            BULK_READ_TABLE[:BULK_READ_INTERVENTION_LIMIT]):
        a.label(f"_bulk_read_entry_{_i}")
        a.data((REQ_HDR & 255) + _c, (REQ_HDR & 255) + _r,
               _sec, _dst & 0xFF, (_dst >> 8) & 0xFF, _hx)

    # コマンド: READ DATA。MF(bit6)=1 必須——このハーネスの FDC は
    # sec_buf.density(セクタのID部の密度)と command.MF の一致を見る
    # （vendor src/fdc.c sector_density_mismatch()）。
    # DISK_DENSITY_DOUBLE=0x00（tools/make_l3_testdisk.py の density=0x00
    # 相当）に対しては MF=1（倍密度コマンド）が要る。実測して確かめた
    # （最初 MF=0 で送っていたら Missing Address Mark で毎回失敗した）。
    #
    # 第188版・m7kr: 読めない対象に対する再試行（仕様書1.58節）。
    # 第196版・m7le/m7lf で採用した。m7ks でこの実装は適合を壊したが、原因は再試行ではなく
    # 生成器の窓の関門の穴と余白9バイトだった（m7kw・m7ky・m7lb で確定）。関門を直し（m7lc）、
    # 余白を作った（m7ld）あとで、m7kr の合格条件7項目をそのまま使って再挑戦し、すべて真だった。
    # 1.58節は「読めない媒体」で1つの送信単位の内側に
    # `SEEK → SENSE INTERRUPT STATUS → SENSE DRIVE STATUS → READ DATA ×9`
    # が現れ、「読める媒体」ではREAD DATAが1件であることを記述している
    # （骨格）。ここではその2点に**同時に**合う最小の形として、
    # 「READ DATAを発行し、失敗したら（1回ごとにFDC_BEGINでやり直して）
    # 再試行し、最大9件で打ち切る。成功したらそこで止める」を実装する。
    # SEEK・SENSE INTERRUPT STATUS・SENSE DRIVE STATUSは呼び出し元
    # （このルーチンの外）で単位あたり1回のまま——ここで繰り返すのは
    # READ DATAだけである。
    #
    # **「9」は規則が書けたわけではない。** 1.58節が「9が依存しない
    # もの」として列挙した10軸（トラックあたりセクタ数・シリンダ数・
    # ヘッド数・セクタ番号の起点・失敗の原因・要求の入口・実行量・
    # FDCの結果ステータス・sub側ポーリング回数・打鍵時刻。同節の表）の
    # どれを振っても9は動かなかった、というところまでしか分かっていない。
    # 「9はこう決まる」という規則そのものは未確定であり、この9は
    # **観測された構造に形だけ合わせた値**である。
    #
    # **「失敗したら再試行する」という因果も測っていない。** 1.58節が
    # 測ったのは「9件の結果はすべて同じ」（m7ki）と「9件は同じ対象への
    # 要求」（m7jk）までで、公式が実際に1件ずつ結果を見て次を出すか
    # どうかは確認していない。ここでの「再試行」は、同じ対象へ9件が
    # 並ぶという観測から**推測して**当てはめた形である。
    #
    # 規則が測定から書けたとき、または1.58節の「9が依存しないもの」に
    # 9を動かす軸が見つかったときは、この実装とコメントを更新する
    # （更新の条件はdocs/notes/m7kr-implement-retry-decision.md）。
    # それまでこの実装は「観測に合わせただけ」であり、仕様として
    # 確定していない。
    #
    # 第223版・1.36b節、第233版・1.36c節: 共通の読み経路。入口は2つ。
    #   FDC_READ_SECTOR  … 1セクタ。EOT = R、読み終わり = SECTOR_BUF+256（従来どおり）
    #   FDC_READ_SECTORS … HL = 読み先、E = EOT、D = 読み終わりの上位
    #                      （HL の上位 + 読むセクタの数）
    # 256バイトごとに上位をDと比べるため、下位が0でない読み先も扱える。
    # 開始HLはスタック、D・EはFDC_BEGIN/OUT/INの保存規約で再試行をまたぐ。
    # 結果フェーズへ進むFDC_IN_7の先頭がTC。
    # 第244版: 各試行の前後でHLを保存/復元し、開始時のPOP/PUSHを省く。
    # 成功RET Zも合わせ3B短縮。再試行の格納先・回数は不変。
    a.label("FDC_READ_SECTORS")
    a.ld_a_d()
    a.ld_mem_a(READ_END_HI)             # 応答の送り終わり（_send_dispatch_buffer）
    a.ld_c(9)                           # 最大9回（未確定。上記コメント参照）
    a.label("_read_retry")
    a.push_hl()                         # 各試行の前で保存し、結果直後に復元
    a.ld_a(0x46); a.rst(0x08)   # クリア後にREAD DATAを送出
    a.ld_a_mem(REQ_UNIT_HEAD); a.rst(0x20)  # unit/head（第42版）
    a.ld_a_mem(REQ_HDR + 4); a.rst(0x20)   # C = 直前SEEK対象(byte4)
    a.ld_a_mem(REQ_H); a.rst(0x20)  # H（交換#11以外は0）
    a.ld_a_mem(REQ_HDR + 6); a.call("FDC_OUT_THEN_N1")   # R = 要求末尾位置(byte6)（続くN=1の送出も共有列）
    # m7lp: N = 1 (256バイト/セクタ) の送出は FDC_OUT_THEN_N1 の中で行う
    a.ld_a_e(); a.call("FDC_OUT_EOT_GPL_DTL")   # EOT = E（第223版。GPL・DTLは共有列）
    # 第118版・m7fc: WRITE経路で確立済みの公開μPD765形式N=1短GAP分類を、
    # READ経路にも同じ生成規則として適用する。条件Oとの一致は事後の裏づけ。

    # データ転送: 256×セクタ数バイト（256件ごとにHLの上位とDを比較）。
    # FDC_IN は A を破壊するが、書き込み先(HL)・D・再試行カウンタ(C)は
    # 呼び出しの前後で保持される（FDC_IN は DE を退避し、BC/HL に触れない）。
    # FDCが途中で結果フェーズへ進むとFDC_INがFDC_ABORTを立て、以降は
    # ポートに触れずに戻る。Bで256件を数え、Dに達したセクタ末尾で終わる。
    a.label("_read_loop")
    a.call("FDC_READ_256")              # 第233版容量圧縮: バルクと256件の入力を共有
    a.ld_a_h()
    a.cp_d()
    a.jr_nz("_read_loop")

    a.call("FDC_IN_7")
    a.pop_hl()                         # 成功・失敗とも元の読み先へ
    # 第69版で意味づけを訂正: 公式subは256+7=263バイト(データ+結果)を
    # 読み終えた後にOUT $F8,0x07（モータ制御）->OUT $F7,0x08->
    # IN $F8（TC）の三つ組みを発行する。
    #
    # 第188版・m7kr: 成功／失敗の判定はFDC_ABORTを流用する。m7cmの通り
    # （下のSEND_DISPATCH_ONE_BYTEのコメント参照）、データフェーズ256件を
    # 読み切れずに結果フェーズへ直行した場合にFDC_BEGINがクリアした
    # FDC_ABORTが再び立つ。これが0（＝データフェーズを最後まで読み切れた
    # ＝成功）ならそこで打ち切り、非0（＝失敗）ならCを1減らして9件に
    # 達するまで（Cが0になるまで）READ DATAだけを再発行する。
    # m7lm: 失敗の判定に、結果1件目ST0のIC（上位2ビット。公開μPD765データシートの
    # 意味で00=正常終了）を加える。FDC_ABORTだけでは、データを最後まで渡してから
    # 結果でエラーを返す失敗（データのCRCエラー。m7lh）を見逃していた。
    # 「ICが00でなければ読み直す」は、測った3種類の失敗と成功に同時に合う最小の形で
    # あって、公式の規則を測って書いたものではない（仕様書1.58節）。
    a.ld_a_mem(LAST_ST0)
    a.and_a(0xC0)                       # IC=00（正常終了）以外は失敗
    a.jr_nz("_read_fail")
    a.ld_a_mem(FDC_ABORT)
    a.or_a()
    a.ret_z()                         # HL復元済み。成功なら直ちに戻る（1B短縮）
    a.label("_read_fail")
    a.dec_c()                           # 再試行カウンタ
    a.jr_nz("_read_retry")              # 9件に達するまで再試行
    a.label("_read_sector_done")
    a.ret()                           # 0x02/048F/0x0Eは結果の直後に戻る

    # 交換#14専用の複数セクタREAD。公開FDCパラメータは上のBULK_*から取り、
    # データ部だけをBR_DESTの指定先から連続格納する。
    a.label("FDC_OUT_EOT_GPL_DTL")
    # m7ld: EOT(=A)・GPL・DTLの送出列。WRITE・単発READ・バルクREADの3箇所に
    # 一字一句同一で置かれていたものを集約した。命令列は変えていない。
    a.rst(0x20)                   # EOT
    a.ld_a(0x0E); a.rst(0x20)     # GPL = N=1短GAP
    a.ld_a(0xFF); a.jp("FDC_OUT")       # DTL（末尾呼び出し）
    a.label("RESET_HDR_RUN")
    # m7lj: HLをREQ_HDRへ戻し、RUN_LENを0にする列。
    # 固定入口追加時: 格納先はRUN_LENから導くため、HDR_PTRへの重複保存は不要。
    # SEND_BOOT_SINGLE_TRACKED・RECV_DISPATCH・_bulk_tail_itemの3箇所に
    # 一字一句同一で置かれていたものを集約した。命令列は変えていない。
    # 戻った時点のA=0・HL=REQ_HDR・フラグ(xor aの結果)は元の列と同じ。
    a.ld_hl_imm(REQ_HDR)
    a.xor_a()
    a.ld_mem_a(RUN_LEN)
    a.ld_mem_a(DATA_RESPONSE_CLOSED)   # 第223版: mainから受信したら送信の打ち切りを解く
    a.ret()
    a.label("ACTIVATE_SECTOR_RESPONSE")
    # m7lp: HL(=応答の先頭。呼び出し元でSECTOR_BUFを入れる)を応答ポインタにし、RESP_ACTIVEを
    # 立て、SECTOR_READYを下ろす列。SEND_DISPATCHと_post_read_activate_responseに一字一句同一で
    # 置かれていたものを集約した。ld hl,SECTOR_BUF は含めない——_post_read_activate_responseでは
    # その直後に故障注入（break_response）の分岐が入るため。命令列は変えていない。
    # 戻った時点のA=0・HL・フラグ(xor a)は元の列と同じ。
    a.ld_mem_hl(RESP_PTR)
    a.ld_a(0x01)
    a.ld_mem_a(RESP_ACTIVE)
    a.xor_a()
    a.ld_mem_a(SECTOR_READY)
    a.ret()
    # 第233版の既存処理圧縮(2/3): 起動バルクと256件の入力列を共有。
    # FDC_INはBC/HLを保存する。I/Oの順序・回数は変えない。
    a.label("FDC_READ_256")
    a.ld_b(0)
    a.label("_bulk_read_byte")
    a.rst(0x28)
    a.ld_hl_a()
    a.inc_hl()
    a.djnz("_bulk_read_byte")
    a.ret()

    if not break_dispatch_return:
        a.label("_observed_request_table")
        for _i, (_hdr, _resp) in enumerate(OBSERVED_SINGLE_RESPONSE_BY_REQUEST):
            _tracked = 0x80 if _i in OBSERVED_SINGLE_TRACKED_ENTRIES else 0
            a.data(len(_hdr) | _tracked, *_hdr, _resp)
        a.data(0x00)   # 表の終端

    if break_dispatch_return:
        # ====================================================================
        # 第9版で修正したバグをわざと再現する版（tools/verify_l3.sh の
        # 回帰テストが検出力を持つことを確認するためだけに使う。上の
        # build_subrom() docstring・第9版のモジュールdocstring参照）。
        # RECV_BYTE/SEND_BYTEを1回終えてもIDLE_DISPATCHへ戻らず、
        # 8バイトヘッダ・256バイト応答を「一塊」として決め打ちしていた
        # 旧構造をそのまま復元する。
        # ====================================================================
        a.label("MAIN_LOOP")
        a.ld_e(0x00); a.call("FDC_RECALIBRATE")   # ドライブ0（第18版でドライブ番号引数化。意味は変えない）
        a.label("REQ_LOOP")

        a.label("IDLE_DISPATCH")
        a.in_port(P_PIO_C)
        a.ld_b_a()                       # 元の値をBに退避(AND破壊対策)
        a.and_a(FE_BIT_IDLE_RECV)        # bit3=1なら確定済みのRECV分岐(第10版)
        a.jr_nz("REQ_HEADER_RECV")
        a.ld_a_b()
        a.and_a(FE_BIT_IDLE_SEND)        # bit1=1なら未確定のSEND分岐(判定方式のみビット化)
        a.jr_nz("IDLE_SEND_BRANCH")
        a.jr("IDLE_DISPATCH")

        a.label("IDLE_SEND_BRANCH")
        # 第22版で下のSEND_DISPATCH_IDLEと揃えて再訂正: 第21版の
        # LAST_FDC_RESULT保持方式をやめ、5adf82e相当のFDC_SENSE_DRIVE_STATUS
        # 実発行に戻す（下のSEND_DISPATCH_IDLEのdocstring参照。この分岐は
        # --break-dispatch-return の回帰専用でありディスパッチ復帰の有無
        # だけを検出対象にしているため、送る値自体はどちらでもよいが
        # 本番構造と揃える）。
        a.call("FDC_SENSE_DRIVE_STATUS")
        a.rst(0x18)
        a.jr("IDLE_DISPATCH")

        a.label("REQ_HEADER_RECV")
        a.ld_hl_imm(REQ_HDR)
        a.ld_b(8)
        a.label("_hdr_loop")
        a.rst(0x10)
        a.ld_hl_a()
        a.inc_hl()
        a.djnz("_hdr_loop")

        a.ld_a_mem(REQ_HDR + 4)
        a.ld_e(0x00)          # ドライブ0（第18版でドライブ番号引数化。意味は変えない）
        a.call("FDC_SEEK")

        a.call("FDC_READ_SECTOR")
        if break_response:
            a.ld_hl_imm(SECTOR_BUF)
            a.ld_a_hl()
            a.xor_n(0x01)
            a.ld_hl_a()
        a.ld_hl_imm(SECTOR_BUF)
        a.ld_b(0x00)
        a.label("_resp_loop")
        a.ld_a_hl()
        a.rst(0x18)
        a.inc_hl()
        a.djnz("_resp_loop")

        a.ld_a_mem(ENTRY_REQUEST_ACTIVE)
        a.or_a()
        a.ret_nz()
        a.jr("REQ_LOOP")

        # 旧構造は要求を一括受信するため、受信済み先頭バイトを格納し
        # 残り7バイトを既存ループで受け取る。
        a.label("REQUEST_DISPATCH_A")
        a.ld_hl_imm(REQ_HDR)
        a.ld_hl_a()
        a.inc_hl()
        a.ld_b(7)
        a.jp("_hdr_loop")

        # 旧構造の通常経路は使わないが、公開要求入口からの復帰先は必要。
        a.label("REQUEST_DONE")
        a.ld_a_mem(ENTRY_REQUEST_ACTIVE)
        a.or_a()
        a.ret_nz()
        a.jp("IDLE_DISPATCH")

        return pin_entries(emit_result_entries(a))

    # ====================================================================
    # メインループ（仕様書 1.11・1.23節: 交換#3/#4の状態機械）
    #
    #   02 01 00 <b3> <b4> 06 12 60
    #
    # byte0/1/2/5/6/7 は全件で固定（1.11節）。本実装はこれらを検査しない。
    # 第29版では固定8バイト要求を256バイト応答へ直接結び付けず、交換#3の
    # 1バイト内部状態応答を挟んだ後、交換#4の2バイト要求で実データ応答を
    # 開始する。
    #
    # 第9版で修正: 8バイトヘッダ受信・256バイト応答送信を「一塊」として
    # 扱わない。RAM上の進行状態（HDR_PTR/RESP_PTR/RESP_ACTIVE）を使い、
    # RECV_BYTE/SEND_BYTEを1回呼ぶたびに必ずIDLE_DISPATCHへ戻る
    # （上のモジュールdocstring「プリミティブ1回ごとにディスパッチャへ
    # 戻る」参照）。
    # ====================================================================
    a.label("MAIN_LOOP")
    # HDR_PTRは最初の受信時のRESET_HDR_RUNで設定される。
    # 初期化を省く故障注入版だけは、従来どおり起動時に設定する。
    a.xor_a()
    # 起動時だけ状態領域をゼロにする。同じページへ移したヘッダは除外し、
    # BOOT_HANDSHAKEが残したドライブ指定などを従来どおり保持する。
    a.ld_hl_imm(HDR_PTR)
    a.ld_b(REQ_HDR - HDR_PTR)
    a.label("_main_state_zero")
    a.ld_hl_a()
    a.inc_l()
    a.djnz("_main_state_zero")
    if break_fixed_byte_cutoff:
        a.ld_hl_imm(REQ_HDR)
        a.ld_mem_hl(HDR_PTR)
    a.inc_a()
    if force_post_bulk_active:
        a.ld_mem_a(POST_BULK_ACTIVE)
    a.ld_mem_a(ROUND0_RESPONSE_PENDING)
    # 第21版で追加したLAST_FDC_RESULTの起動時初期化は、第22版でこの
    # RAM機構自体を削除したため不要になった。
    # ---- ここにあった`a.ld_e(0x00); a.call("FDC_RECALIBRATE")`(ドライブ0)は
    #      第20版で削除した。由来: 最初の実装(2491385)時点ではBOOT_HANDSHAKE
    #      に起動時FDC初期化が無く、ここがFDC初期化の唯一の箇所だった。
    #      その後1.22節（第16〜19版、batch1〜7）でBOOT_HANDSHAKE側に
    #      起動時FDC初期化区間[event 15,112)を実装したが、この古い呼び出しは
    #      消し忘れて残っていた。1.22節はこの区間がbatch1〜7（RECALIBRATE
    #      ドライブ0×2＋ドライブ1×2＋ドライブ2×1・SEEKドライブ0/1×1ずつ）で
    #      尽きること、区間終了直後は1.17節のアイドル待ち（$FE/$FF
    #      ハンドシェイク）へ遷移することを確定させており、MAIN_LOOP入口での
    #      追加RECALIBRATEは仕様上不要。混成ROM実走診断（19:23版）でも、
    #      基準側は分岐点93(IN $FB, batch7のSENSE INT完了)の直後の分岐点94で
    #      IN $FEへ進むのに対し、この行が残っていた混成subは分岐点94で
    #      IN $FA（FDC_RECALIBRATEのMSRポーリング開始）を出し、以降
    #      OUT $FB×3（RECALIBRATEコマンド2バイト+SENSE INTERRUPT STATUS
    #      コマンド1バイト）を続けて基準から外れていた。基準に合わせて削除。

    # ---- アイドル判別（上のdocstring「アイドル判別」節を参照） ----
    # $FF へ何も書かずに $FE を読み、どちらの側かが確定するまで待つ。
    # bit3=1 は確定済みの条件（1.17・1.19節「アイドル待ち」）、bit1=1 は
    # 1.15節SEND手順1と同じビットからの類推であり未確定（docstring参照）。
    # 第10版で完全一致(CP)からビット判定(AND)へ置き換えた。
    # どのプリミティブ(RECV_DISPATCH/SEND_DISPATCH)を1回終えても、
    # 必ずここへ戻ってくる——次に何をするかは毎回ここが決める。
    a.label("IDLE_DISPATCH")
    a.in_port(P_PIO_C)
    a.ld_b_a()                       # 元の値をBに退避(AND破壊対策)
    # 第243版・B121: 応答中もATNを優先し、RECV_DISPATCHの既存初期化で
    # RESP_ACTIVEを解除して次要求へ進む。遅れて立つATNも毎回の待ちで拾う。
    a.label("_idle_atn_check")
    a.and_a(FE_BIT_IDLE_RECV)
    a.jp_nz("RECV_DISPATCH")
    # 応答中か否かで同じSEND可否判定へ進むので、重複状態読取りを省く。
    a.label("_idle_response_active")
    a.label("_idle_response_active_flags")
    a.label("_idle_dispatch_generic")
    a.label("_idle_dispatch_send_check")
    a.ld_a_b()
    a.and_a(FE_BIT_IDLE_SEND)        # bit1=1なら未確定のSEND分岐(判定方式のみビット化)
    a.jp_nz("SEND_DISPATCH")
    a.jr("IDLE_DISPATCH")

    # ---- RECV_DISPATCH: 1つのrun（mainがsubへ送り手であり続ける区間）を
    #      最初から最後まで処理し、必ずIDLE_DISPATCHへ戻る。
    #
    #      第13版でrun境界駆動に書き換えた（m6k-mixed-divergence.md第10部
    #      の診断、上のモジュールdocstring「run境界駆動への書き換え」節
    #      参照）。**runの終端は「通算8バイト受け取ったこと」ではなく
    #      「bit1=1（相手がSEND待ちに転じたこと）を先に観測したこと」で
    #      決める。** bit0が先に立ち続ける限り、8バイトを超えても
    #      受信を続ける（1.18節: ラウンドは1〜12バイトと幅がある）。
    #      第29版では交換状態も見る:
    #        - 交換#3の固定8バイト要求: FDC実データをSECTOR_BUFへ準備するが
    #          RESP_ACTIVEには接続せず、内部状態1バイト応答を保留する
    #        - 続く交換#4の2バイト要求: 準備済みSECTOR_BUFをRESP_ACTIVEへ
    #          接続し、256バイト応答を開始する
    #      これにより「交換#3で実データ先頭を返す」旧構造を除去する。 ----
    a.label("RECV_DISPATCH")
    # run開始: 進行状態を初期化する。RESP_ACTIVEもここで明示的にクリア
    # する——応答送信の途中でmainが送り手へ戻った場合の残留状態を断ち、
    # 次のrunを汚さないようにするため(break_fixed_byte_cutoff時はこの
    # 初期化自体を省き、m6k第10部が診断した「ラウンド境界を無視して
    # 通算で貯め込む」旧構造を忠実に再現する——HDR_PTR/RUN_LENは
    # MAIN_LOOP起動時の1回と、8バイト到達後の巻き戻ししか行わない)。
    if not break_fixed_byte_cutoff:
        # 第32版1.25節: 交換#3の要求は2/5/1境界をまたいで同じ8件を
        # 蓄積する。アイドル復帰によるRECV_DISPATCH再入では状態を消さない。
        a.ld_a_mem(EXCHANGE3_REQUEST_ACTIVE)
        a.or_a()
        a.jr_nz("_recv_dispatch_state_ready")
        a.call("RESET_HDR_RUN")   # m7lj: HDR_PTR←REQ_HDR・RUN_LEN←0（共有列）
        a.ld_mem_a(RESP_ACTIVE)
        # 第243版: ATN中断もこの初期化を共有し、00EDなら次要求を読まず戻る。
        a.ld_a_mem(ENTRY_REQUEST_ACTIVE)
        a.or_a()
        a.ret_nz()
        a.label("_recv_dispatch_state_ready")
    a.rst(0x10)               # A = 受け取ったバイト
    a.label("REQUEST_DISPATCH_A")
    if not break_fixed_byte_cutoff:
        # 第68版・1.37節: POST_BULK_ACTIVEには、この交換中だけ「次に待つ値」
        # 0x06/0x12を置く。受信値と段階値が一致した場合だけ専用遷移へ入り、
        # 起動時交換中（0）・バルク完走直後（1）・交換完了後（0x11）、および
        # 不一致値は従来の受信処理へ流す。これが0x06/0x12の衝突を防ぐゲート。
        a.ld_b_a()
        a.ld_a_mem(POST_BULK_ACTIVE)
        a.cp_b()
        a.jr_z("_recv_dispatch_post_read_match")
        # 第227版: 0x12でデータを渡す前は、0x06の再照会にも同じ状態を返す。
        a.cp_n(0x12)
        a.jr_nz("_recv_dispatch_store_received")
        a.ld_a_b()
        a.label("_recv_dispatch_post_read_match")
        a.cp_n(0x06)
        a.jp_z("_post_read_received_06")
        a.cp_n(0x12)
        a.jp_z("_post_read_received_12")
        a.label("_recv_dispatch_store_received")
        # 0x0Dは起動時の交換#14にも現れる。未完了のその段階だけは
        # 従来の4バイト要求を優先し、それ以外は一般のLOAD/RUNへ渡す。
        a.ld_a_b()
        a.cp_n(0x09)
        a.jr_z("_recv_dispatch_load")
        a.cp_n(0x15)
        a.jr_z("_recv_dispatch_load")
        a.cp_n(0x16)
        a.jr_z("_recv_dispatch_load")
        a.cp_n(0x0C)
        a.label("_recv_dispatch_load")   # 第231版容量圧縮: Zのまま共通の遠方分岐へ
        a.jp_z("_general_load_run")
        a.cp_n(0x0D)
        a.jr_nz("_recv_dispatch_ordinary")
        a.ld_a_mem(POST_BULK_ACTIVE)
        a.or_a()
        a.jp_nz("_general_load_run")
        a.ld_a_mem(BOOT_READ_PAIR_STAGE)
        a.cp_n(5)
        a.jp_nz("_general_load_run")
        a.label("_recv_dispatch_ordinary")
        a.ld_a_b()
    a.call("HDR_STORE_AND_CHECK")     # REQ_HDRへ格納しRUN_LENを進める
    if not break_fixed_byte_cutoff:
        # 第32版1.25節の分節境界。値ではなく、起動時交換順序で立てた
        # EXCHANGE3_REQUEST_ACTIVEと観測件数だけを使う。
        # 第223版: run継続ループ側の同じ判定もここへ合流する（容量のため）。
        a.label("_recv_dispatch_exchange3_check")
        a.ld_a_mem(EXCHANGE3_REQUEST_ACTIVE)
        a.or_a()
        a.jr_z("_recv_dispatch_after_first_progress")
        a.ld_a_mem(RUN_LEN)
        a.cp_n(2)
        a.jr_z("IDLE_DISPATCH")
        a.cp_n(7)
        a.jp_z("_exchange3_prepare_sector")
        a.cp_n(8)
        a.jp_z("_exchange3_request_done")
        if break_run_continuation:
            a.jp("IDLE_DISPATCH")
        else:
            a.jr("_recv_dispatch_continue")
        a.label("_recv_dispatch_after_first_progress")
        # 第44版1.34節・m7z第一実装診断: 交換#14は12件目の通常RECV完遂
        # 直後に入口へ進み、run終了bit1を待たない。
        a.call("_exchange14_bulk_check")
        a.jp_z("BULK_SEND")
        a.call("WINDOW_RUN_COMPLETE")
        a.jr_z("_recv_dispatch_window_done")

    if break_fixed_byte_cutoff:
        # tools/verify_l3.sh の`--fixed-byte-cutoff-test`回帰テストが
        # 検出力を持つことを確認するためだけに使う（上のbuild_subrom()
        # docstring参照）。第13版で修正した旧構造（bit1を見ずHDR_PTRが
        # REQ_HDR+8に達したことだけで打ち切る）をそのまま復元する。
        # 複数ラウンドに分かれた受信(例: 2+1+5=8バイト)が1つの8バイト
        # ヘッダに取り違えられるバグ(m6k-mixed-divergence.md第10部)を
        # 再現する。
        a.ld_hl_mem(HDR_PTR)
        a.ld_de_imm(REQ_HDR + 8)
        a.or_a()
        a.sbc_hl_de()
        a.jr_z("_recv_dispatch_hdr_done")

    if break_run_continuation:
        # 第11版で修正したバグをわざと再現する版（tools/verify_l3.sh の
        # `--run-continuation-test`回帰テストが検出力を持つことを確認
        # するためだけに使う。上のbuild_subrom() docstring参照）。
        # 無条件でIDLE_DISPATCHへ戻り、そこで何も書かずに$FEを読みに
        # 行くだけの旧構造をそのまま復元する。
        # （RECV_DISPATCHが大きくなりIDLE_DISPATCHから遠いため、
        # 相対ジャンプ(JR)ではなく絶対ジャンプ(JP)を使う）
        a.jp("IDLE_DISPATCH")
    else:
        # ---- run継続ループ：bit0/bit1同時ポーリング。仕様書1.20節・
        #      6節16項、上のモジュールdocstring「run境界の判別」節
        #      参照。使うビットは第11版から変えていない。 ----
        a.label("_recv_dispatch_continue")
        a.out_imm(0xFF, PH_RECV_START_SET)    # RECVプリミティブ手順1を先出しで実行
        a.label("_recv_dispatch_poll")
        a.in_port(P_PIO_C)
        a.ld_b_a()                            # 元の値をBに退避(AND破壊対策)
        a.and_a(FE_BIT_SEND_RECV_READY)       # bit1: 相手がSEND待ちに転じた(run終了)合図
        if break_fixed_byte_cutoff:
            a.jp_nz("IDLE_DISPATCH")          # 旧構造の再現: run長を見ず即座に委ねる（遠方分岐のためJP）
        else:
            a.jr_nz("_recv_dispatch_run_done")    # 新構造: run終了。RUN_LENで応答形式を判断
        a.ld_a_b()
        a.and_a(FE_BIT_RECV_DATA_READY)       # bit0: 相手が続けてデータを書いた(runが続いている)合図
        a.jr_z("_recv_dispatch_poll")
        a.call("RECV_BYTE_ARMED")             # 武装済みの状態から手順2〜7を続ける
        # run継続中の新しい0x09も、残り4バイトを専用経路で受ける。
        # 最後の0x0C直後に送出し、余分な0x0Bを出さない。
        a.ld_b_a()
        a.ld_a_mem(WINDOW_RUN_POS)
        a.or_a()
        a.ld_a_b()
        a.jr_nz("_recv_continue_store")
        a.cp_n(0x09)
        a.jp_z("_general_load_run")
        a.label("_recv_continue_store")
        a.call("HDR_STORE_AND_CHECK")
        if break_fixed_byte_cutoff:
            a.ld_hl_mem(HDR_PTR)
            a.ld_de_imm(REQ_HDR + 8)
            a.or_a()
            a.sbc_hl_de()
            a.jr_nz("_recv_dispatch_continue")    # まだ8バイト未満: ポーリングを繰り返す
            # Z: 8バイト到達。そのまま_recv_dispatch_hdr_doneへ落ちる
        else:
            # 第227版容量圧縮: 合流先の交換#3判定と交換#14の12件判定を共有。
            # 段階5では交換#3は完了済みなので、ここでの重複判定は不要。
            a.label("_recv_dispatch_after_cont_bulk_check")
            a.jr("_recv_dispatch_exchange3_check")

    if not break_fixed_byte_cutoff:
        # ---- 第69版・m7bw: m7buで終端列が一意だった9種を結線。
        a.label("_recv_dispatch_window_done")
        a.ld_a_mem(WINDOW_RUN_HEAD)
        a.or_a()
        a.jp_z("REQUEST_INITIALIZE")
        a.cp_n(3)
        a.jp_z("REQUEST_SEND_SECTOR")
        a.cp_n(REQUEST_KIND_WRITE)
        a.jp_z("_recv_dispatch_write_stream")
        a.cp_n(0x0D)
        a.jp_z("_exchange14_prepare_remaining_reads")
        a.cp_n(0x0E)
        a.jp_z("_exchange14_prepare_first_read")
        a.cp_n(0x17)
        a.jr_z("_logical_track_flags_set")
        # 長さ2のrun `0x14, D` は最初のWRITEの前置き（1.36節・m7bz）。READ直後は
        # SECTOR_READYが残っており、下の汎用経路は長さ2を交換#4のデータ要求と
        # 取り違えて256バイトを送るため、応答せずアイドルへ戻す。
        a.cp_n(0x14)
        a.jr_z("_write_prefix_response")  # 近距離分岐で容量を節約
        a.cp_n(0x0B)
        a.jp_z("REQUEST_SEND_MEMORY")
        a.cp_n(0x02)
        a.jr_nz("_recv_dispatch_run_done")
        if early_response_after is not None:
            # 専用RETをこの判定経路の直前へ置く。通常のフォールスルーは
            # JRで飛び越し、下の条件CALLだけが実行する。ROM末尾へ置くと
            # 0x0800フェッチ窓の外へ押し出されるため、ここで窓内到達を保証する。
            a.jr("_early_response_intervention_check")
            a.label("EARLY_RESPONSE_INTERVENTION_REACHED")
            a.ret()
            a.label("_early_response_intervention_check")
            # 使い捨て介入: no_disk校正済み+0の先頭0x02要求を対象にする。
            # 分岐先は一般READが使う観測済み1バイト
            # 応答の共通入口で、新しい応答形式や値は作らない。
            # トラップ対象はRETだけの専用マーカー。retモードで
            # 実命令と同じRETを返すため、観測自体は介入動作を変えない。
            # 1回関門により、対象が+0の1件だけであることも確認する。
            a.call("EARLY_RESPONSE_INTERVENTION_REACHED")
            a.jp("_exchange3_normal_response")
        else:
            a.ld_a_mem(POST_BULK_ACTIVE)
            a.or_a()
            a.jr_nz("_dispatch_general_read")
        a.ld_a_mem(BOOT_READ_PAIR_STAGE)
        a.dec_a()                      # Zだけを見るCP 1相当（m7bw容量圧縮）
        if not break_drive_selector:
            # ドライブ伝播コード分だけ相対分岐範囲を越えるため絶対分岐。
            a.jr_z("_exchange6_prepare_sector")
        else:
            a.jr_z("_exchange6_prepare_sector")
        # 第223版: 交換#11（段階3）の読み要求は、0x17,mと分かれた長さ5の0x02要求。
        a.cp_n(0x02)
        a.jr_z("_exchange11_prepare_sector")
        a.label("_dispatch_general_read")
        a.jp("_general_read_request")

        # ---- run終了(bit1観測)。要求長だけでなく交換状態で形式を判断する ----
        a.label("_recv_dispatch_run_done")
        # WRITEは第69版でK00位置5から専用2件受信へ接続したため、従来の
        # 「汎用RECVでrun終端まで受け、RUN_LEN飽和ならWRITE」という経路は
        # 到達しない。公式mainはその汎用位相では12件で閉じるため削除した。
        a.ld_a_mem(EXCHANGE3_REQUEST_ACTIVE)
        a.or_a()
        a.jr_nz("_response_pending_idle_end")
        # 1.11b容量圧縮: 直前の各受信後に同じ判定を済ませている。
        # poll/run終了・window完了のどちらもRUN_LEN/段階値を変えないため、
        # ここでBULK_SENDへ分岐できる経路はない（交換#3中は上で戻る）。
        a.ld_a_mem(SECTOR_READY)
        a.or_a()
        a.jr_nz("_recv_dispatch_maybe_exchange4")  # 同上

        # 交換#3: 固定8バイト要求。ここではFDC実データ応答を開始しない。
        a.ld_a_mem(RUN_LEN)
        a.cp_n(8)
        a.jr_nz("_response_pending_idle_end")
        # run長==8: _recv_dispatch_hdr_doneへ落ち、データ準備だけを行う。

    # 固定8バイト要求の完了: 次の要求受信に備えてポインタを巻き戻す。
    # break_fixed_byte_cutoffの検出力用旧構造もここへ入る。
    a.label("_recv_dispatch_hdr_done")

    # FDCから256バイトを読み出して保持する。ただし交換#3では
    # RESP_ACTIVEを立てない。応答は下のEXCHANGE3_RESPONSE_PENDING経路で
    # 内部状態1バイトだけを返す。
    a.ld_a_mem(REQ_HDR + 4)
    if break_drive_selector:
        a.ld_e(0x00)
    # m7gc事前登録（recv_dispatch_hdr_done）: FDC_SEEK直前。到達自体が
    # 不確かな箇所（m7fx「到達するかも不明」）なので、cylが差を出すかで
    # まず到達を判定する。
    _emit_probe("recv_dispatch_hdr_done")
    a.call("FDC_SEEK")

    a.call("_read_sector_ready")
    if not break_fixed_byte_cutoff:
        a.jr("_sector_prepare_response_pending")
    else:
        a.jp("_response_pending_idle")

    if not break_fixed_byte_cutoff:
        # 第32版1.25節: 2+5件を受信した時点でFDC実データを準備する。
        # 最後の1件はFDC完了後に別のRECVとして受けるため、要求ポインタと
        # RUN_LENは保持し、ここでは単発応答をまだ有効にしない。
        a.label("_exchange3_prepare_sector")
        # 第33版1.26節: 5件目の受理解除OUT $FFと、FDC READ系最初の
        # IN $FAの間に置く単発モータ制御。結果後の三つ組みとは異なり、
        # OUT $F7 / IN $F8を伴わせない。
        a.call("F8_CONTROL")
        a.ld_a_mem(REQ_HDR + 4)
        # 第34版1.27節: SEEK完遂後、READ DATA前にドライブ状態を1回
        # 問い合わせる。結果1バイトは外部応答へ使わず読み捨てる。
        # 第35版1.28節: 状態結果の入力直後、READ DATA前に発行する
        # 単発制御。ここではIN $F8を伴わせない。
        a.call("_seek_sense_f7_read_shared")
        # 交換#6/#11もREAD完了後に既存の観測済み単発応答を1件返し、
        # 保持した256件はそれぞれ交換#7/#12まで遅延する。
        a.ld_a_mem(BOOT_READ_PAIR_STAGE)
        a.cp_n(0x02)
        a.jr_z("_sector_prepare_response_pending")
        a.cp_n(0x04)
        a.jr_nz("_post_read_idle")
        a.label("_sector_prepare_response_pending")
        # 第231版容量圧縮: 通常経路の唯一の呼出元へ末尾を寄せ、待ちへのJPも共有。
        a.ld_a(0x01)
        a.ld_mem_a(EXCHANGE3_RESPONSE_PENDING)
        a.label("_response_pending_idle_end")
        a.jr("_post_read_idle")

        # 第39版1.32節: 交換#6のREAD座標を観測位置から転記し、構造が
        # 完全一致した交換#3のFDC準備経路を共有する。FDC_READ_SECTORの
        # 既存入力位置へ正規化してから共通ラベルへ入る。
        a.label("_exchange6_prepare_sector")
        a.ld_a(0x02)
        # 第223版: 容量のため、注入・探針の無い版では交換#11と同じ列へ合流する
        # （段階値の格納→_read_request_decode→_exchange3_prepare_sector。
        # 命令列は交換#11側と同一で、違いは段階値だけ）。
        _share_exchange6_11 = not (break_exchange6_drive_bit_clear
                                   or break_exchange6_drive_bit_set
                                   or break_exchange6_cylinder
                                   or probe_site == "exchange11_fallthrough")
        if _share_exchange6_11:
            a.jr("_exchange6_11_prepare_sector")
        else:
            a.ld_mem_a(BOOT_READ_PAIR_STAGE)
            # 第223版: 容量のため座標の置き直しを_read_request_decodeに共有した。
            # 要求は [0x02, P1, D, T, R]（1.36節・1.36a節）で、起動時は0x17を
            # 受ける前なので C=T・H=0（旧実装の転記と同じ値）。
            a.call("_read_request_decode")
            # m7fy（docs/notes/m7fy-exchange6-drive-bit-preregistration.md）:
            # 転記2組が終わった直後・jrの直前。REQ_HDR+2は転記元として使い
            # 終わっており、REQ_HDR+4（C、目的シリンダ）へは既に転記済みの
            # ため、ここで注入してもREQ_HDR+4には影響しない。REQ_HDR+2の
            # bit0はFDC_SEEK/FDC_SENSE_DRIVE_STATUSがドライブ指定伝播として
            # 別途読むため、ドライブ指定だけを独立に動かせる。
            if break_exchange6_drive_bit_clear:
                # RES 0,(HL): Z80の定義済み命令（オペコード0xCB 0x86）。
                a.ld_hl_imm(REQ_HDR + 2)
                a.res0_hl()
            if break_exchange6_drive_bit_set:
                # SET 0,(HL): Z80の定義済み命令（オペコード0xCB 0xC6）。
                a.ld_hl_imm(REQ_HDR + 2)
                a.set0_hl()
            if break_exchange6_cylinder:
                # 陽性対照: 転記済みのREQ_HDR+4（C、目的シリンダ）を
                # INC (HL)で1増やし、末端に必ず差が出ることを
                # 確認するための注入。
                a.ld_hl_imm(REQ_HDR + 4)
                a.inc_hl_mem()
            a.jr("_exchange3_prepare_sector")

        # 第42版1.33節: 交換#11は要求位置3をSEEK/C/H、位置5をR/EOTへ
        # 転記し、unit/headをHから公開FDC符号化で作る。
        # 既存FDC_READ_SECTORが読む位置4/6へC/Rを正規化して、
        # 交換#3/#6と同じ569件の準備経路を共有する。
        a.label("_exchange11_prepare_sector")
        a.ld_a(0x04)
        a.label("_exchange6_11_prepare_sector")
        a.ld_mem_a(BOOT_READ_PAIR_STAGE)
        a.call("_read_request_decode")
        # m7gc事前登録（exchange11_fallthrough）: _exchange3_prepare_sectorへの
        # jr直前。直後の入口がREQ_HDR+4からAを読み直すため、cylはAではなく
        # REQ_HDR+4自体を動かす（_emit_probe内で分岐）。
        _emit_probe("exchange11_fallthrough")
        a.jr("_exchange3_prepare_sector")

        # 第223版・1.36a節: `0x17, m`（2バイト）。応答は返さない（sub OUT $FDなし）。
        # mをそのまま保持し、直後の0x02要求（長さ5）を独立したrunとして受ける。
        a.label("_logical_track_flags_set")
        a.ld_a_mem(REQ_HDR + 1)
        a.ld_mem_a(LOGICAL_TRACK_FLAGS)
        a.jr("_window_run_reset")  # 第231版容量圧縮: 近くの共通末尾へ
        # 長さ2のrun `0x14, D`（第223版1.35a節）: SはDと同じ値。応答1バイトを返す。
        # 応答値は1.35a節から決まらない。conform_l3 の混成腕（LOAD・シーケンシャル
        # ファイル出力入力・KILL・NAME・BSAVE・ランダムアクセスPUT/GET・削除済みLOAD
        # の各混成）が決めた: 公式一式は、この run の受信後・応答の前に SENSE DRIVE
        # STATUS を1回発行し（FDCコマンド種別列）、mainへ返す1バイトは0x06への応答
        # （0x80）ではなく別の値だった。その値はμPD765のST3の形（公開データシート）
        # として読めるので、ST3をそのまま返す。ST3と断定はしていない（公式の値と
        # 全腕で一致することだけが根拠）。ドライブ2（D=1）で同様かは未確認。
        # SENSE DRIVE STATUS は要求 byte2 bit0 をunitに使うので、ここでDを写す。
        a.label("_write_prefix_response")
        a.ld_a_mem(REQ_HDR + 1)
        a.ld_mem_a(WRITE_LAST_S)
        a.ld_mem_a(REQ_HDR + 2)
        # 第233版容量圧縮: ROM末尾の同じSENSE・送信列へ合流する。
        a.jp("_sense_and_send_response")

        a.label("_window_run_reset")
        a.xor_a()
        a.ld_mem_a(WINDOW_RUN_POS)
        a.jr("_post_read_idle")

        # 第233版・1.36c: BASICの交換#14も同じ7バイトの0x0E要求。
        # 判別入口は保持し、固定番地への単発読みを0x02の経路へ共有する。
        # decodeがREQ_HDR+6をRで上書きする前にAH,ALを取り出す。
        a.label("_exchange14_prepare_first_read")
        a.ld_mem_a(DATA_RESPONSE_CLOSED)   # 判別時のA=0x0E。応答なし
        # 隣接するAH,ALを一度に読み、レジスタで交換。
        a.ld_hl_mem(REQ_HDR + 5)
        a.ld_a_h()
        a.ld_h_l()
        a.ld_l_a()
        _emit_probe("exchange14_prepare_first_read")
        a.call("_general_read_at")
        # バルク後の0x0Eは独立した要求。起動時の交換#14だけ継続する。
        a.ld_a_mem(POST_BULK_ACTIVE)
        a.or_a()
        a.jr_nz("_window_run_reset")
        if break_run_continuation:
            a.jp("IDLE_DISPATCH")
        else:
            a.jp("_recv_dispatch_continue")

    if not break_fixed_byte_cutoff:
        # 交換#4: 交換#3で実データが準備済みの場合だけ、続く2バイト要求を
        # 256バイト応答開始のトリガーとして扱う。
        a.label("_recv_dispatch_maybe_exchange4")
        a.ld_a_mem(RUN_LEN)
        a.cp_n(2)
        a.jr_nz("_post_read_idle")

        a.label("_post_read_activate_response")
        a.ld_hl_imm(SECTOR_BUF)
        if break_response:
            # 検出力確認用: 応答へ接続する瞬間に先頭1バイトを1ビット反転する。
            # 1.36/1.37節を含む一般応答経路へ確実に効き、注入点を一重化する。
            a.ld_a_hl()
            a.xor_n(0x01)
            a.ld_hl_a()
        a.call("ACTIVATE_SECTOR_RESPONSE")   # m7lp: RESP_PTR←HL・RESP_ACTIVE←1・SECTOR_READY←0（共有列）
        a.label("_post_read_idle")
        a.jp("IDLE_DISPATCH")

        # FDC完了後の最後の1件を受信した。交換#3の単発応答だけを保留し、
        # 交換#4が来るまでSECTOR_READYは維持する。
        a.label("_exchange3_request_done")
        a.xor_a()
        a.ld_mem_a(EXCHANGE3_REQUEST_ACTIVE)
        a.jr("_sector_prepare_response_pending")

        # 第6版: 00ED経由でも状態1バイトだけを返す。データの自動送出を
        # 閉じたまま単発応答へ直接入り、12までSECTOR_READYを維持する。
        a.label("_post_read_received_06")
        # この0x06は汎用応答表を通らない。次のWRITEの前置Sとして保持する。
        a.ld_mem_a(WRITE_LAST_S)
        a.rlca()                        # 受付済み06→12。後段でフラグを再設定する
        a.ld_mem_a(POST_BULK_ACTIVE)
        a.ld_mem_a(DATA_RESPONSE_CLOSED)
        a.jp("_exchange3_status_response")

        # 次の0x12を受信して初めて保持済みSECTOR_BUFを256件応答へ接続する。
        a.label("_post_read_received_12")
        a.dec_a()                       # 12→11: 非0かつ06/12以外の完了状態
        a.ld_mem_a(POST_BULK_ACTIVE)
        a.ld_mem_a(DATA_RESPONSE_CLOSED)   # 第223版: 送り終えたら以後は渡さない
        a.jr("_post_read_activate_response")

    # ---- 第44版1.14節・1.34節: 高速バルク入口と5635件の定常周期。
    # データポート値は仕様化せず、FDC_READ_SECTORが読み取ったSECTOR_BUFを
    # 加工せず流す。22*256+3=5635件。現段階では交換#14の5回READ座標の
    # 生成式が未確定なので、既存FDCバッファを周期的に読むところまでとする。
    a.label("_exchange14_prepare_remaining_reads")
    # 第49版: 既定では介入で確定した第2 READだけを実行する。後続タプルは
    # 第3〜第5 READの非表示介入用候補で、既定値1では実装へ入らない。
    # ---- 第55版・m7aw: 第49版までは4回ぶんの準備コードを展開していた
    # （READごとに約69バイト、LIMIT=4で計275バイト）。参照する要求位置と
    # セクタ数・格納先・Hの反転有無しか違わないので、**ROM上の6バイト表 +
    # 共通の準備ルーチン**へ書き換えた。判定の順序・参照位置・生成する
    # FDCパラメータはいずれも第49版と同一で、**フェッチ窓(0x0800)の予算を
    # 作るためだけの書き換え**である（m7ap で決定関数に対してやったのと
    # 同じ手口。今回は適合テスト[混成]の5635件が検出力を持つ）。
    #
    # 表の1エントリ: c_pos, r_pos, sectors, dest_lo, dest_hi, h_xor
    _bulk_entries = len(BULK_READ_TABLE[:BULK_READ_INTERVENTION_LIMIT])
    if _bulk_entries:
        a.ld_hl("_bulk_read_entry_0")
        a.ld_b(_bulk_entries)
        a.label("_bulk_read_entries")
        a.push_bc()
        a.push_hl()
        a.call("_bulk_read_do")
        a.pop_hl()
        a.ld_de_imm(6)
        a.add_hl_de()
        a.pop_bc()
        a.djnz("_bulk_read_entries")
    # ---- 第51版・m7an: サブROMフェッチ窓(0x0800)整列パディング。
    # m7am/m7anの詰め物対照で、LIMIT>=3のREAD#4/#5追加後にmain `IN $FD`が
    # 5635件到達から0件へ退行する原因は、READ#4/#5の命令内容ではなく
    # 「READループ増分が後続コードのアドレスを動かし、ある`jp`命令の
    # 3バイト目（絶対番地の上位バイト）が`SUB_ROM_FETCH_WINDOW`(0x0800)を
    # 跨いでしまう」ことだと判明した（docs/notes/m7an-*.md）。跨いだ側の
    # バイトは実機のDISK.ROM窓サイズに合わせたharnessのロード処理
    # （tools/patches/0001-cleanroom-harness.patch、`load_system_file(SUB_ROM,
    # sub_romram, 0x00800)`）によって一切読み込まれず、`jp`の飛び先が
    # 不定値になる。この整列パディングは、`build()`が境界跨ぎを検出した
    # ときだけ、跨ぎが解消するまで少しずつ増やしながらここへ到達不能な
    # NOP列（`jr`で確実に飛び越す）を挿入し、後続コードのアドレスを
    # ずらして跨ぎを解消する。align_padding_bytes=0（既定）ではコード
    # 生成に一切影響しない。
    if align_padding_bytes > 0:
        a.jr("_align_padding_skip")
        for _ in range(align_padding_bytes):
            a.nop()
        a.label("_align_padding_skip")
    if break_run_continuation:
        a.jp("IDLE_DISPATCH")
    else:
        a.jp("_recv_dispatch_continue")

    a.label("BULK_SEND")
    a.out_imm(0xFF, 0x81)
    a.out_imm(0xFF, 0x08)
    a.out_imm(0xFF, 0x0A)
    a.out_imm(0xFF, 0x0C)
    a.out_imm(0xFF, 0x0E)
    # 第48版: 意味未特定の位置1。既定値はブラックボックス介入で確定した
    # 観測応答。環境変数は全候補介入時だけ使い、公式ROMは読まない。
    # 第243版容量圧縮: 単一呼出元のバルク送出をインライン化（計8バイト）。
    # 共通BEGIN/ENDとPIO列・データ・状態更新は維持する。
    a.ld_a(BULK_POSITION1_OBSERVED_RESPONSE)
    a.call("BULK_SEND_CONST")
    a.ld_a(5632 // 256)
    a.call("BULK_SEND_CONST")
    a.ld_hl_imm(BULK_DATA + 4 * 256)
    a.label("BULK_SEND_POSITION3")
    a.call("BULK_SEND_BEGIN")
    a.ld_a_hl()
    a.out_a(P_PIO_A)
    if BULK_POSITION3_FD_CANDIDATE >= 0:
        a.ld_a(BULK_POSITION3_FD_CANDIDATE & 0xFF)
    a.out_a(P_PIO_B)
    a.inc_hl()
    a.call("BULK_SEND_END")
    # 起動時バルク5631組。送信・待機はBCを保存する。
    a.ld_bc_imm(5631)
    a.label("_bulk_block_item")
    a.label("BULK_SEND_ONE")
    a.call("BULK_SEND_BEGIN")
    # ---- 第61版・m7bc: 2本のチャンネルへ送るバイトの組み方を訂正した。
    # 第60版までは「偶数バイトを $FD、奇数バイトを $FC」に振り分けていたが、
    # 実測では**公式は $FC に送ったバイトの「次」のバイトを $FD に送る**。
    # 公式の$FD列と自作の$FD列を照合すると 公式[i] == 自作[i+1] が
    # 2998/3000(99.9%)で成立した——つまり自作は$FD側だけ1バイト手前を
    # 送っていた。$FC側（適合条件1の対象、5635件）はこの訂正で変わらない。
    a.inc_hl()
    a.ld_a_hl()                          # D[2i+1] → $FC（main IN $FD）
    a.out_a(P_PIO_A)
    a.inc_hl()
    a.ld_a_hl()                          # D[2i+2] → $FD（main IN $FC）
    a.out_a(P_PIO_B)
    a.call("BULK_SEND_END")
    a.dec_bc()
    a.ld_a_b()
    a.or_c()
    a.jr_nz("_bulk_block_item")
    a.label("BULK_SEND_FINAL_DUPLICATE")
    a.call("BULK_SEND_BEGIN")
    a.ld_a_hl()
    a.out_a(P_PIO_A)
    a.out_a(P_PIO_B)
    a.out_imm(0xFF, PH_SEND_DATA_CLR)
    # ---- 第59版・m7ba: バルク終端の合図。公式は最後のバイトを送ったあと
    # `OUT $FF,0x08` に続けて **`OUT $FF,0x91`** を出す（4条件——独立3実行と
    # 別条件のd3_rw——で1バイトも違わず一致）。この0x91は起動手順2
    # （1.16節）と同じ値で、意味は未確定のまま。
    # **これが無いとmainは次へ進まず、両者が$FEを互いにポーリングし合って
    # 固着する**（混成実測で100万件超のポーリングを観測）。
    a.out_imm(0xFF, BOOT_FF_VALUE)
    a.call("_bulk_wait_ack_done")
    # ---- 第62版・m7bd: バルクを送り終えたら**受信の進行状態を畳む**。
    # 実測では、バルク直後にmainが送ってくる6バイト要求（既知の要求
    # グループ9と同じ並び）に対し、公式subはそのグループの応答を返す。
    # 自作subはfallback（SENSE DRIVE STATUSのST3）を返していた——交換#14の
    # 受信で進んだRUN_LEN/HDR_PTRとEXCHANGE3_REQUEST_ACTIVEが残ったままで、
    # RECV_DISPATCHの初期化条件（EXCHANGE3_REQUEST_ACTIVE==0）に掛からず、
    # 新しいrunのRUN_LENが6にならなかったため。
    a.call("RESET_HDR_RUN")   # m7lj: HDR_PTR←REQ_HDR・RUN_LEN←0（共有列）
    # 第70版・m7by: 高速バルクを起動した長さ1のK00列Bの完了遷移。
    # OUT $FC/$FDを使うBULK_SENDはSEND_BYTEと違ってwindow位置を畳まないため、
    # ここで明示的に0へ戻す。これが無いとK00位置1が次のrunへ残り、確定長を
    # 1件遅く判定して空振り再アームを1件出す。WRITEはBULK_SENDへ入らない。
    a.ld_mem_a(WINDOW_RUN_POS)
    a.ld_mem_a(EXCHANGE3_REQUEST_ACTIVE)
    a.ld_mem_a(RESP_ACTIVE)
    # SECTOR_READY と EXCHANGE3_RESPONSE_PENDING も畳む。前者が残っていると
    # SEND_DISPATCH が「256バイト応答の開始」と判断し、6バイト要求への
    # 応答の代わりにSECTOR_BUFを流し始める（$F9診断で実測。決定関数には
    # 一度も入らず、SECTOR_BUFの先頭2バイトが送られていた）。
    a.ld_mem_a(SECTOR_READY)
    a.ld_mem_a(EXCHANGE3_RESPONSE_PENDING)
    # 第67版・1.36節: bulkが実際にここまで完走した時点で初めて立てる。
    # これより前（交換#3/#6/#7/#11/#12/#14自身の受信中）はPOST_BULK_ACTIVE=0
    # のままなので、1.36節の先頭バイト0x02打ち切りはここより後にしか効かない。
    a.inc_a()                         # RESET_HDR_RUN以降A=0のまま
    a.ld_mem_a(POST_BULK_ACTIVE)
    a.jp("IDLE_DISPATCH")

    a.label("BULK_SEND_BEGIN")
    a.call("WAIT_FE_RECV_ACK_DONE")     # bit0=0
    a.out_imm(0xFF, PH_SEND_DATA_SET)    # 09
    a.jp("WAIT_FE_RECV_DATA_READY")     # bit0=1、末尾呼び出し

    # ---- 第71版容量圧縮: 上の5入口で同一だった開始・終了I/O列を共有する。
    # POSITION1/2はさらに、Aで渡す定数以外が同一なので本体も共有する。 ----
    a.label("BULK_SEND_CONST")
    a.push_af()
    a.call("BULK_SEND_BEGIN")
    a.pop_af()
    a.out_a(P_PIO_A)
    # 第61版・m7bc: POSITION1/2の$FD側は実測で0x00。
    a.xor_a()
    a.out_a(P_PIO_B)
    # 第231版容量圧縮: 同じ末尾へフォールスルー。

    a.label("BULK_SEND_END")
    a.out_imm(0xFF, PH_SEND_DATA_CLR)
    a.label("_bulk_wait_ack_done")
    a.jp("WAIT_FE_RECV_ACK_DONE")     # 末尾呼び出し（第70版容量圧縮）

    # ---- SEND_DISPATCH: SENDを1回だけ行い、必ずIDLE_DISPATCHへ戻る。
    #      優先順位は交換#4の256バイト応答、交換#3の内部状態1バイト応答、
    #      その他の従来単発応答。交換#3をRESP_ACTIVEへ入れないことが
    #      第29版の修正点である。
    a.label("SEND_DISPATCH")
    if DEBUG_RUNLEN_MARK:
        a.ld_a_mem(RESP_ACTIVE)
        a.out_a(0xF9)
    a.ld_a_mem(RESP_ACTIVE)
    a.or_a()
    a.jr_nz("_send_dispatch_buffer")
    # 第223版・1.36b節: 一般READのデータ（256×P1）を送り終えたあとは、
    # mainが続けて受け取ろうとしても何も送らない（次の受信まで）。
    a.ld_a_mem(DATA_RESPONSE_CLOSED)
    a.or_a()
    a.jp_nz("IDLE_DISPATCH")          # 送信完了後の待機は要求完了箇所へ通さない

    # 第37版1.30節: 交換#3の単発応答を送り終え、READデータが保持済みの
    # 状態で次のSEND要求へ来た時点が交換#4応答開始である。RECV側のrun長は
    # PIOの境界再入で保持されない場合があるため、送信直前にも確定済みの
    # 状態組を検査してSECTOR_BUFを接続する。
    a.ld_a_mem(SECTOR_READY)
    a.or_a()
    a.jr_z("SEND_DISPATCH_ONE_BYTE")
    a.ld_a_mem(EXCHANGE3_RESPONSE_PENDING)
    a.or_a()
    a.jr_nz("SEND_DISPATCH_ONE_BYTE")
    a.ld_hl_imm(SECTOR_BUF)
    a.call("ACTIVATE_SECTOR_RESPONSE")   # m7lp: RESP_PTR←HL・RESP_ACTIVE←1・SECTOR_READY←0（共有列）

    a.label("_send_dispatch_buffer")
    # 第38版1.31節: 多バイト応答はSENDフェーズ1回につき連続2位置。
    # 位置1は受信準備確認後、位置2は受理確認後・解除前に出力する。
    a.ld_hl_mem(RESP_PTR)
    a.call("SEND_BUFFER_PAIR")
    # 第223版・1.36b節: 直前READで読んだ 256×セクタ数 バイトを送り終えたか。
    # SECTOR_BUF は256境界に整列し、送信位置は2ずつ進むので、上位バイトが
    # READ_END_HI に達した時点（下位は0）でちょうど送り終えている。
    a.ld_a_mem(READ_END_HI)
    a.cp_h()
    a.jp_nz("IDLE_DISPATCH")          # 応答の途中は00EDでも継続

    # 256バイト送り終えた: 応答フェーズを終了する
    a.xor_a()
    a.ld_mem_a(WINDOW_RUN_POS)        # OUT $FD応答列後のwindow(a)境界
    a.ld_mem_a(RESP_ACTIVE)
    # 第41版1.33節: 0→1で交換#6待ち、2→3で交換#11待ち、
    # 4→5で三組目完了となる。
    a.ld_a_mem(BOOT_READ_PAIR_STAGE)
    # 第238版容量圧縮: 0/2/4の比較を「5未満かつ偶数」へ（3バイト削減）。
    # 更新時は回転を戻す。更新しない腕のA/Fは直後の完了処理で上書きされる。
    a.cp_n(5)
    a.jr_nc("_boot_read_pair_stage_done")
    a.rrca()
    a.jr_c("_boot_read_pair_stage_done")
    a.rlca()
    a.label("_advance_boot_read_pair_stage")
    a.inc_a()
    a.ld_mem_a(BOOT_READ_PAIR_STAGE)
    a.label("_boot_read_pair_stage_done")
    a.jr("_single_response_sent")

    a.label("SEND_DISPATCH_ONE_BYTE")
    a.ld_a_mem(EXCHANGE3_RESPONSE_PENDING)
    a.or_a()
    a.jr_z("SEND_DISPATCH_IDLE")

    # 交換#3: 意味未特定の内部状態応答を1バイトだけ送る。
    # TODO(仕様第30版): 挙動から再構成した観測値。意味未特定。
    # 意味が判明した場合は、意味に基づくルール生成へ差し替える。
    a.xor_a()
    a.ld_mem_a(EXCHANGE3_RESPONSE_PENDING)
    # m7cm: READ DATAがデータ256件へ進まず結果フェーズへ直行すると、
    # FDC_READ_SECTORの固定長受信は結果7件をSECTOR_BUF先頭へ格納した後、
    # コマンドフェーズ復帰をFDC_INが検出してFDC_ABORTを立てる。この
    # **自作sub自身が発行したコマンドの結果**だけを対象に、公開μPD765
    # のST0 IC(bit7-6)=01（異常終了）かつST1 bit0=MISSING ADDRESS MARKを
    # 判定する。FDC_ABORTが無ければSECTOR_BUF先頭は通常データなので
    # ステータスとは解釈しない。
    # m7lm: エラーの応答を返すかどうかを、失敗の原因（ST1のどのビットか）に依らず
    # 「直前のREAD DATAの結果のICが00（正常終了）でないか」で決める。m7cmの版は
    # ST1=MISSING ADDRESS MARK（トラック不在）だけに絞っていたため、セクタ不在では
    # 通常の応答を返し、mainがセクタのデータを取りに行って単位の数が公式とずれていた
    # （m7lk）。公式はトラック不在とセクタ不在で応答を変えない（m7lk・仕様書1.58節第201版）。
    # ST0の出所: FDC_ABORTが立っていればデータフェーズへ進まず結果がSECTOR_BUF先頭に
    # 入っている（m7cm）。立っていなければ結果フェーズはFDC_IN_7が読み、1件目を
    # LAST_ST0に残している（データのCRCエラーはこちら。m7lh）。
    a.label("_exchange3_status_response")
    a.ld_a_mem(FDC_ABORT)
    a.or_a()
    a.ld_a_mem(SECTOR_BUF)          # FDC_ABORT≠0: 結果フェーズr0 = ST0（ld はフラグを変えない）
    a.jr_nz("_exchange3_st0_ready")
    a.ld_a_mem(LAST_ST0)            # FDC_ABORT=0: FDC_IN_7が残したST0
    a.label("_exchange3_st0_ready")
    a.and_a(0xC0)                   # Interrupt Code。00=正常終了
    a.jr_z("_exchange3_normal_response")
    # 1.36c第227版: 読み失敗への0x06応答は0x81。
    # 候補指定とbit6故障注入は従来の検出力確認用に残す。
    error_response = (error_response_candidate if error_response_candidate is not None
                      else (0xC1 if break_error_response_bit6 else 0x81))
    a.ld_a(error_response)
    a.jr("_exchange3_send_response")
    a.label("_exchange3_normal_response")
    a.ld_a(EXCHANGE3_OBSERVED_RESPONSE)
    a.label("_exchange3_send_response")
    a.rst(0x18)
    a.label("_single_response_sent")
    a.label("REQUEST_DONE")
    a.ld_a_mem(ENTRY_REQUEST_ACTIVE)
    a.or_a()
    a.ret_nz()
    a.jp("IDLE_DISPATCH")

    a.label("SEND_DISPATCH_IDLE")
    # 起動系列の最初の単発応答は、BOOT_HANDSHAKEが要求先頭を消費するため
    # REQ_HDRだけでは識別できない。MAIN_LOOP開始後の最初の単発送信へ一度だけ適用する。
    a.ld_a_mem(ROUND0_RESPONSE_PENDING)
    a.or_a()
    a.jr_z("_observed_single_by_request")
    a.xor_a()
    a.ld_mem_a(ROUND0_RESPONSE_PENDING)
    a.ld_a(ROUND0_OBSERVED_RESPONSE)
    # 同じ「追跡送信して要求完了」列を共有する。介入のある版だけは
    # 呼出し後のゲート/待ちを残す。PIO手順・受信ループは変わらない。
    if not (inject_m6ib_b5 or inject_m6ie_single_read or inject_m6ie_nops_only):
        a.jp("_osbr_send_tracked")
    else:
        a.call("SEND_BOOT_SINGLE_TRACKED")
        if inject_m6ib_b5:
            _emit_m6ib_release_gate("M6IB_B5_AFTER_ROUND0_GATE")
        elif inject_m6ie_single_read:
            a.label("M6IE_ROUND0_INTERVENTION")
            a.in_port(P_PIO_C)
            for _ in range(4):
                a.nop()
        elif inject_m6ie_nops_only:
            a.label("M6IE_ROUND0_INTERVENTION")
            for _ in range(6):
                a.nop()
        a.jr("_single_response_sent")    # 共通の戻り先を使い、フェッチ窓の余白を確保

    # m7hの要求グループ→応答グループ決定関数。意味未特定の観測応答であり、
    # 意味が判明した場合は要求の意味に基づくルール生成へ差し替える。
    #
    # ---- 第52版・m7ap: 9段の即値比較チェーン(558バイト)を、ROM内の決定
    # テーブル + その解釈器へ書き換えた。判定の順序・比較する番地・比較値・
    # 応答値・送信ルーチンの選択はいずれも第51版と同一であり、**動作を
    # 変えずにサブROMフェッチ窓(0x0800)の予算を作るためだけの書き換え**
    # である(docs/notes/m7ap-*.md)。
    #
    # 表の1エントリ: run_len兼比較バイト数n（bit7は追跡送信フラグ）, 
    # 期待値[n], 応答値。bit7=0ならSEND_BYTE、1なら
    # SEND_BOOT_SINGLE_TRACKEDを使う。
    # run_lenは第51版の9エントリすべてで比較バイト数と一致していたので
    # len(hdr)から出す(抽出して確認済み。値そのものは下の定数にある)。
    # 表の終端は run_len = 0(run_lenは1以上しか取らないので終端に使える)。
    # どのエントリにも一致しなければ第51版と同じフォールバック
    # (_observed_request_next_9)へ落ちる。
    a.label("_observed_single_by_request")
    # WRITEの前に1バイト送ってから応答を受ける境界では、この値がSになる。
    a.ld_a_mem(REQ_HDR)
    a.ld_mem_a(WRITE_LAST_S)
    # ---- 第65版・m7bj: 起動後の一般読み出し要求。1.36節が確定した
    # 「受信runの先頭バイトがrun長を一意に決める（表引き）」を根拠に
    # 判別する。表の10種のうち、直後に必ずREADが続くことが27/27・
    # 例外0で確定し、かつ座標フィールド位置（末尾相対: 論理トラック=
    # 位置-1、R=位置0）も確定しているのは先頭バイト0x02(run長5)だけ。
    # 他の種別（0x17/0x0Eも100%READを伴うが座標位置が0x02と異なるか
    # 未確定、0x0Dは論理トラックのみ確定でRの所在が未確定、0x0B/0x14/
    # 0x00/0x06/0x07/0x12はREAD/WRITEいずれも伴わない）は1.36節が
    # 明示的に未確定として残しており、推測で実装しない——表に無い
    # 先頭バイトと同じく、この表引きでは何もせず既存のフォールバック
    # （_general_read_check_done から先、_observed_request_table→
    # SENSE DRIVE STATUS）へ落とす。
    #
    # 第63版(m7bf)・第64版(m7bg)は「受信6バイトであること」で判別して
    # いたが、公式にレコード長6は1件も存在せず(1.36節)、バルク直後の
    # 要求は長さ5(先頭バイト0x02)だった。自作が6バイト目まで待った
    # せいで座標フィールドが1つずれていた——壊れていたのはレコード長の
    # ほうだった。
    #
    # restore_request_kind_length6: tools/verify_l3.sh の陽性対照専用。
    # 旧(第64版・m7bg)の「RUN_LEN==6」判別を復元する。1.36節の回帰
    # テスト（先頭バイト0x02・run長5のレコード）は、run長が6ではなく
    # 5なのでこのフラグ下では一致せず、読み出しが一度も発生しない
    # （REQ_HDR+3/+4の座標も使われない）——新テストがこのフラグで
    # 実際に落ちることを確認する。
    if restore_request_kind_length6:
        a.ld_a_mem(RUN_LEN)
        a.cp_n(6)
        a.jp_z("_general_read_request")
    # else: 受信側（RECV_DISPATCH継続ループ）の打ち切りが
    # POST_BULK_ACTIVE!=0・先頭バイト0x02・RUN_LEN==5で
    # _general_read_requestへ直接分岐するため、ここへは到達しない
    # （フェッチ窓0x0800の予算のため、到達しない分岐は置かない）。
    a.label("_general_read_check_done")
    if DEBUG_RUNLEN_MARK:
        # 先頭バイト0x02・RUN_LEN==5(1.36節の実装済みエントリ)のときは
        # 種別バイトを、それ以外はRUN_LENを出す
        a.ld_a_mem(REQ_HDR)
        a.cp_n(0x02)
        a.jr_nz("_dbg_mark_runlen")
        a.ld_a_mem(RUN_LEN)
        a.cp_n(5)
        a.jr_nz("_dbg_mark_runlen")
        a.ld_a_mem(REQ_HDR + REQUEST_KIND_INDEX)
        a.or_n(0x80)                  # 種別であることが分かるよう最上位ビットを立てる
        a.label("_dbg_mark_runlen")
        a.out_a(0xF9)
    a.ld_hl("_observed_request_table")
    a.label("_osbr_entry")
    a.ld_a_hl()                      # A = 表のrun_len(0なら終端)
    a.or_a()
    a.jr_z("_observed_request_next_9")
    # 9エントリすべてでrun_len==比較バイト数なので同じ長さを二重に
    # 持たない。Cをrun長比較、Bを照合ループ回数へ同時に写す。
    a.ld_c_a()                        # C = 長さ + bit7追跡フラグ
    a.and_a(0x7F)
    a.ld_b_a()
    a.inc_hl()                       # HL -> 期待値[0]
    a.ld_a_mem(RUN_LEN)
    a.cp_b()
    a.jr_nz("_osbr_skip")
    a.ld_de_imm(REQ_HDR)
    a.label("_osbr_cmp_loop")
    a.ld_a_de()
    a.cp_hl()
    a.jr_nz("_osbr_skip")            # 不一致時のBは「未照合の残り件数」
    a.inc_hl()
    a.inc_de()
    a.djnz("_osbr_cmp_loop")
    # 全バイト一致: Cのbit7で送信種別を判定し、HLは応答値を指す。
    a.ld_a_c()
    a.rlca()                          # bit7の追跡フラグをcarryへ
    a.ld_a_hl()                      # LD A,(HL)はフラグを変えない
    a.jr_c("_osbr_send_tracked")
    a.jr("_exchange3_send_response")   # 第228版: 近距離分岐で容量を節約
    a.label("_osbr_send_tracked")
    a.call("SEND_BOOT_SINGLE_TRACKED")
    a.label("_osbr_sent")
    a.jr("_single_response_sent")    # 送信種別・I/O手順はそのまま
    a.label("_osbr_skip")            # HL -> 未照合の期待値、B = 残り件数
    a.inc_hl()
    a.djnz("_osbr_skip")
    a.inc_hl()                       # 応答値を飛ばす
    a.jr("_osbr_entry")
    # 決定テーブル本体。データであって実行されない(上のjp/jr/callだけが
    # 制御を持ち、ここへ落ちてくる経路は無い)。

    # 受信継続中とrun終了時の交換#14判定を共有する。
    if not break_fixed_byte_cutoff and not (measurement_gate or early_response_after):
        a.label("_exchange14_bulk_check")
        a.ld_a_mem(BOOT_READ_PAIR_STAGE)
        a.cp_n(0x05)
        a.ret_nz()
        a.ld_a_mem(RUN_LEN)
        a.cp_n(12)
        a.ret()

    a.label("_observed_request_next_9")
    # 第22版で再訂正: 第20版→第21版の変遷は以下の通り。
    #   第9版: FDC_SENSE_DRIVE_STATUSを実発行してST3を送る（5adf82e）。
    #   第20版: 混成ROM実走診断（22:16版、分岐点103）で「公式subは
    #     この場面でFDCを一切叩かず、その場で1バイト送るだけ」という
    #     I/O列の構造が確定したため、FDCを叩かない構造に変更。
    #     しかし送る値を無意味な0x00固定に戻した結果、main側の構造
    #     一致件数が第9版(137件)より後退した(102件、m6t参照)。
    #   第21版: LAST_FDC_RESULT（過去にFDC_INが実際に読み取った結果
    #     バイトを保持するRAM）を新設し、それを送ることでFDCを叩かず
    #     かつ実測値を送る、という両立を試みた。しかしmain側一致件数は
    #     102件のままで、第9版の137件を再現できなかった。
    #
    # 第22版: 適合条件は「mainが受け取るデータ列」であり(仕様書5.1節・
    # 1.14節・1.15節)、sub内部のI/O列が公式と一致することそのものは
    # 適合条件ではない。第9版のFDC_SENSE_DRIVE_STATUS実発行構造
    # （137件一致）を優先し、こちらへ戻す。
    #
    # これは第20版・6c0563dの測定結果と**食い違う**選択である:
    # 直前の測定(6c0563d)は「SENSE DRIVE STATUS構造は1バイト応答の
    # 直前には現れない」「1バイト応答の直前は4条件99.6%でFDCイベント
    # 0件」を確定させており、公式subがこの場面でFDCを叩いていないこと
    # を強く示している。にもかかわらずFDC_SENSE_DRIVE_STATUSを実発行
    # するのは、ST3の値そのものは推測ではなくFDCが実際に持つドライブ
    # 状態から得られる値であり、mainが受け取るバイト列を公式と一致
    # させる（適合条件）ためにはその値が必要だからである。公式subが
    # FDCを叩かずにどこからこの値を得ているか（内部ワークエリアに
    # 保持しているのか等）は、ROM内部のワークエリア構造に踏み込む
    # 領域でありクリーンルーム規律上測定では届かない（docs/spec/
    # l3-subrom.md 3節に未確定として記録）。
    #
    # 結果として、sub側のI/O列は分岐点103で公式と再び食い違う
    # （このSEND_DISPATCH_IDLEでFDCへOUT $FB×2/IN $FBが発生する）。
    # それは承知の上で許容する——適合条件はmain側のデータ列であり、
    # sub側のI/O列一致はそもそも目標に含まれていない。
    # 第233版の既存処理圧縮(3/3): 同じSENSE・送信列へ合流する。
    a.label("_sense_and_send_response")
    a.call("FDC_SENSE_DRIVE_STATUS")
    a.jp("_exchange3_send_response")

    return pin_entries(emit_result_entries(a))


def emit_result_entries(a):
    """sub-rom-entry 第10版。0263/06A6は従来どおりIFF/IMを変更しない。"""
    # B123: 02D5..02DAの6Bに退避と本体へのJPを直置きする。
    # 07D6のF8/SEEK/SENSE、要求02の座標変換とREADを共有する。
    # HLは全calleeが保存する。読み数をCへ退避してからBをシリンダに使う。
    # 第10版: FDC装置バイト。AF以外に触れず、C/Dの不要ビットを除く。
    a.label("ENTRY_UNIT_HEAD")
    a.ld_a_c(); a.and_a(3); a.bit0_d(); a.ret_z(); a.or_n(4); a.ret()

    a.label("ENTRY_READ_MULTI")
    a.push_de(); a.push_bc(); a.ld_a_e()
    a.jp("_entry_read_multi_body")
    a.label("_entry_read_multi_body")
    a.ld_mem_a(REQ_HDR + 6)
    a.call("ENTRY_SEEK"); a.call("F7_PULSE")
    a.ld_a_b(); a.add_a_h(); a.ld_c_a()
    a.ld_a_d(); a.ld_b_a()
    a.call("_read_decode_logical")
    a.ld_d_c(); a.ld_e(16)
    a.call("FDC_READ_SECTORS")
    a.xor_a(); a.and_reg_a()         # A=00、F=54
    a.jp("_fdc_wait_return")          # 共通のPOP BC / POP DE / RET（HLは読み本体が保存）

    # SEND_BUFFER_PAIRはDEを保存するため、公開入口だけ語数を1減らす。
    # 077Bへ7Bを直置きし、JP中継の3Bを省く。完送時のANDでF=54。
    a.label("ENTRY_SEND_PAIR")
    a.call("SEND_BUFFER_PAIR")
    a.dec_de(); a.ld_a(2); a.ret()

    a.label("ENTRY_FDC_RESULT")
    a.push_bc()
    a.push_hl()
    a.ld_hl_imm(0x7F0D)
    a.ld_b(7)
    a.label("_entry_result_byte")
    # 仕様の準備済み結果相を、MSR→データの順に7回読む。
    # 内部FDC_INはEI/DIを行うため、この公開入口からは使わない。
    a.in_port(P_FDC_STAT)
    a.in_port(P_FDC_DATA)
    a.ld_hl_a()
    a.inc_hl()
    a.djnz("_entry_result_byte")
    a.ld_l_n(0x0D)
    a.ld_a_hl()
    a.and_a(0xC0)                   # 正常ヘッド1のHDビットをエラーに含めない
    a.inc_hl()
    a.or_hl()
    a.inc_hl()
    a.or_hl()                       # A=(ST0 AND C0) OR ST1 OR ST2、P/V=パリティ
    a.pop_hl()
    a.pop_bc()
    a.and_reg_a()                   # パリティを維持。正常: Z=1・H=1・Cy=0
    a.ret_z()
    a.label("_entry_result_error")
    a.scf()                         # ORのP/Vを維持し、異常のCyだけ立てる
    a.ret()

    a.label("ENTRY_RECV_FOUR")
    for put in (a.ld_b_a, a.ld_c_a, a.ld_d_a, a.ld_e_a):
        a.rst(0x10)                  # 各バイトの0x0Cまで完了する既存RECV
        put()
    # 第238版容量圧縮: 1 AND 1はF=10（Hのみ）。LD A,Eで4バイト目を戻す。
    # RECV_BYTEもHLを保存するので、HL経由のAF設定と退避は不要（3バイト削減）。
    a.ld_a(1)
    a.and_reg_a()
    a.ld_a_e()
    a.ret()
    return a


# 公開入口と内部RST（sub-rom-entry 第10版）。
PINNED_ENTRIES = {
    0x0008: "FDC_BEGIN", 0x0010: "RECV_BYTE", 0x0018: "SEND_BYTE",
    0x0020: "FDC_OUT", 0x0028: "FDC_IN", 0x002A: "SUB_REQUEST_PUBLIC_RETURN", 0x0030: "STATE_ACCESS",
    0x0038: "IRQ_HANDLER", 0x0045: "ENTRY_FDC_RESULT", 0x00C1: "SUB_REQUEST_PUBLIC_RETURN",
    0x00ED: "ENTRY_REQUEST", 0x0263: "ENTRY_FDC_RESULT", 0x029A: "INLINE_FDC_READ", 0x02A4: None, 0x02A7: "FDC_OUT",
    0x02D5: "ENTRY_READ_MULTI", 0x077B: "ENTRY_SEND_PAIR",
    0x02B4: "ENTRY_CALCULATE", 0x035B: "ENTRY_F7",
    0x040E: "ENTRY_UNIT_HEAD", 0x048F: "ENTRY_READ", 0x06A6: "ENTRY_RECV_FOUR", 0x07D6: "ENTRY_SEEK",
}


# sub-rom-entry第2版: 入口07D6へのリトルエンディアンの番地。
PINNED_DATA = {0x02DB: bytes((0xD6, 0x07))}


def pin_entries(a, extra_hole_candidates=False, small_first=False):
    """線形発行した命令を固定入口・固定データの周囲へ配置する。

    命令/インライン引数/表を分断しない。入口の2バイト前までに命令境界が
    無くなるときは手前でJRし、詰め物と入口を飛び越える。相対分岐が
    届かなくなった場合だけJPへ広げ、配置が安定するまで再計算する。
    """
    # 状態ページとヘッダの読書き、フェーズ即値出力をSTATE_ACCESSへ集約する。
    # 固定入口・新規本体・入口回避の詰め物は、この削減分から別途消費する。
    records = []
    fix = {pos: (name, kind) for pos, name, kind in a.fixups}
    # 時間/ゲート検査の命令列を保ち、全メモリ送出中のスタックも増やさない。
    protected = set()
    # 1.11b: SEND・ヘッダ初期化に加え、RECVのフェーズ出力も共有化する。
    # RECV/0x16はI/O値・順序を維持し、共有入口ぶん内部時間が増える。
    # 02D5直置き部分は6B固定。JPをJRにすると隣の02DBデータと隙間が衝突する。
    protected_ranges = [("ENTRY_READ_MULTI", "_entry_read_multi_body")]
    for start, end in protected_ranges:
        if start in a.labels:
            lo = a.labels[start]
            hi = a.labels[end] if end else lo + 12
            protected.update(range(lo, hi))
    # 第243版: ATNなしの時間を合わせたJPをJRへ短縮しない。
    for start, end in (("_idle_atn_check", "_idle_response_active"),
                       ("_send_pair_first_ack", "_send_pair_ack_check")):
        if start in a.labels:
            protected.update(range(a.labels[start], a.labels[end]))
    saved = 0
    for kind, pc, size, text in a._emit_asm:
        raw = bytes(a.code[pc:pc + size])
        target = fix.get(pc + 1)
        if (kind == "instr" and pc not in protected and size == 3
                and raw[0] in (0x3A, 0x32) and raw[2] == HDR_PTR >> 8 and 0x80 <= raw[1] < 0xC0):
            operand = (raw[1] - 0x80) | (0x80 if raw[0] == 0x32 else 0)
            raw = bytes((0xF7, operand))
            text = f"RST 48\n    DB {operand}"
            saved += 1
        if kind == "instr" and raw[:1] == b"\xc3" and target and target[0] in ("FDC_OUT", "FDC_IN"):
            vector = 32 if target[0] == "FDC_OUT" else 40
            raw = bytes((0xc7 + vector, 0xc9))
            text = f"RST {vector}\n    RET"
            target = None
            saved += 1
        rec = [pc, size, kind, text, raw, target]
        # 隣接したdataは一つの表として保護する。表の内部ラベルも移す。
        if kind == "data" and records and records[-1][2] == "data":
            prev = records[-1]
            prev[1] += size
            prev[4] += raw
            prev[3] = list(prev[4])
        else:
            records.append(rec)
    # フェーズ即値の出力も同じ共有入口へ。OUTの回数・順序・値は保つ。
    merged = []
    for rec in records:
        if (merged and rec[4] == bytes((0xD3, 0xFF))
                and merged[-1][4][:1] == b"\x3e" and len(merged[-1][4]) == 2
                and merged[-1][4][1] < 0x20
                and rec[0] not in a.labels.values()
                and rec[0] not in protected):
            prev = merged[-1]
            operand = 0x40 | prev[4][1]
            prev[1] += rec[1]
            prev[4] = bytes((0xF7, operand))
            prev[3] = f"RST 48\n    DB {operand}"
            saved += 2
        else:
            merged.append(rec)
    # 状態読取り＋OR Aを共通化。フラグを保存する通常読取りとは区別する。
    # 受信・時間検査区間と途中入口は畳まない。
    folded = []
    for rec in merged:
        if (folded and rec[4] == b"\xb7" and rec[0] not in protected
                and rec[0] not in a.labels.values()
                and folded[-1][4][:1] == b"\xf7"
                and len(folded[-1][4]) == 2 and folded[-1][4][1] < 0x40):
            prev = folded[-1]
            operand = prev[4][1] | 0xC0
            prev[1] += rec[1]
            prev[4] = bytes((0xF7, operand))
            prev[3] = f"RST 48\n    DB {operand}"
            saved += 1
        else:
            folded.append(rec)
    records = folded
    # 待ち・定常受信には入口回避JRも挟まない。区間を一塊として配置する。
    atomic_sizes = {pc: 7 for name, pc in a.labels.items() if name.startswith("WAIT_FE_")}
    for start, end in (("STATE_ACCESS", "FDC_OUT"),
                       ("RECV_BYTE", "RECV_FIRST_ARMED"),
                       ("RECV_FIRST_ARMED", "SEND_BYTE"),
                       ("SEND_BOOT_SINGLE_TRACKED", "BOOT_HANDSHAKE"),
                       ("_general_load_check", "_general_transfer_end")):
        lo, hi = a.labels[start], a.labels[end]
        atomic_sizes[lo] = sum(len(r[4]) for r in records if lo <= r[0] < hi)
    if "_exchange14_bulk_check" in a.labels:
        lo = a.labels["_exchange14_bulk_check"]
        atomic_sizes[lo] = sum(len(r[4]) for r in records if lo <= r[0] < lo + 12)
    # RSTの後ろの5バイトへ、他からのフォールスルーが無い小ルーチンを収める。
    # IRQはRETI込み6B。003E..0044へ7Bの待ちを置き、0045を空ける。
    packed = {}
    for name, slot, end in (("F8_CONTROL", 0x23, "STATE_ACCESS"),
                            ("ENTRY_REQUEST_RETURN", 0x33, "ENTRY_SEEK"),
                            ("WAIT_FE_SEND_ACK_DONE", 0x3E, "WAIT_FE_SEND_STATUS_CLEAR"),
                            ("FDC_TIMEOUT_MARK", 0x0B, "RECV_WORD_BE"),
                            ("RECV_WORD_BE", 0x13, "FDC_READ_SECTOR"),
                            ("FDC_OUT_THEN_N1", 0x1B, "_exchange14_bulk_check"
                             if "_exchange14_bulk_check" in a.labels and
                             a.labels["_exchange14_bulk_check"] < a.labels["SUB_REQUEST_RETURN"]
                             else "REQUEST_INITIALIZE")):
        lo, hi = a.labels[name], a.labels[end]
        group = [r for r in records if lo <= r[0] < hi]
        if sum(len(r[4]) for r in group) <= (7 if slot == 0x3E else 5):
            packed[slot] = group
            records = [r for r in records if not lo <= r[0] < hi]
    # 近距離の絶対分岐を相対化し、配置後に届かないものだけ再昇格する。
    # 0x16定常受信と介入検査の命令列には手を加えない。
    protected.update(range(a.labels["_general_load_check"],
                           a.labels["_general_transfer_end"]))
    for rec in records:
        pc, size, kind, text, raw, target = rec
        if (pc not in protected and target and target[1] == "abs"
                and raw[0] in (0xC3, 0xC2, 0xCA, 0xDA)):
            rec[4] = bytes(({0xC3: 0x18, 0xC2: 0x20, 0xCA: 0x28, 0xDA: 0x38}[raw[0]], 0))
            rec[5] = (target[0], "rel")
            rec[3] = text.replace("JP ", "JR ", 1)
    # フォールスルーしない独立ルーチンを、固定入口手前の空白へ配置する。
    # 受信の命令列は動かさず、命令や内部ラベルの再配置規則も通常と同じ。
    movable = []
    # 第238版: 独立した送信・256バイト読取りも固定入口前の空白へ収める。
    # 1.11a: FDC初期化も独立片として配置する。
    # 第244版: 表・複数READ本体・FDC待ち・バルク開始の独立片を空白へ置く。
    for start, end in (("FDC_INIT", "HDR_STORE_AND_CHECK"),
                       ("_general_read_request", "ENTRY_READ"),
                       ("_window_run_lengths", "_general_load_run"),
                       ("_entry_read_multi_body", "ENTRY_SEND_PAIR"),
                       ("FDC_WAIT", "FDC_SENSE_INT"),
                       ("BULK_SEND_BEGIN", "BULK_SEND_CONST"),
                       ("FDC_READ_256", "_observed_request_table"
                       if "_observed_request_table" in a.labels else "MAIN_LOOP"),
                       ("SEND_BUFFER_PAIR", "ENTRY_READ"),
                       ("FDC_BEGIN", "FDC_IN_7"),
                       ("_seek_sense_f7_shared", "_seek_sense_f7_read_shared"),
                       ("ACTIVATE_SECTOR_RESPONSE", "FDC_READ_256"),
                       ("_seek_sense_f7_read_shared", "FDC_WRITE_SECTOR"),
                       ("ENTRY_FDC_RESULT", "ENTRY_RECV_FOUR"),
                       ("ENTRY_RECV_FOUR", None),
                       ("ENTRY_SEEK", "FDC_BEGIN"),
                       ("ENTRY_F7", "ENTRY_REQUEST"),
                       ("ENTRY_REQUEST", "ENTRY_REQUEST_RETURN"),
                       ("IRQ_HANDLER", "WAIT_FE_RECV_ACK_DONE"),
                       ("FDC_IN_7", "FDC_WAIT"),
                       ("FDC_READ_SECTOR", "FDC_OUT_THEN_N1"),
                       ("WAIT_FE_RECV_DATA_READY", "IRQ_HANDLER"),
                       ("WAIT_FE_RECV_ACK_DONE", "WAIT_FE_SEND_RECV_READY"),
                       ("WAIT_FE_SEND_RECV_READY", "WAIT_FE_SEND_ACK_DONE"),
                       ("WAIT_FE_SEND_ACK_DONE", "WAIT_FE_SEND_STATUS_CLEAR"),
                       ("WAIT_FE_SEND_STATUS_CLEAR", "RECV_BYTE")):
        # 故障注入の旧ディスパッチ構造にはバルク送信自体がない。
        if start == "BULK_SEND_BEGIN" and start not in a.labels:
            continue
        lo, hi = a.labels[start], a.labels[end] if end else len(a.code)
        group = [r for r in records if lo <= r[0] < hi]
        if group:
            movable.append(group)
        records = [r for r in records if not lo <= r[0] < hi]
    if "_exchange14_bulk_check" in a.labels:
        lo = a.labels["_exchange14_bulk_check"]
        movable.append([r for r in records if lo <= r[0] < lo + 12])
        records = [r for r in records if not lo <= r[0] < lo + 12]
    if extra_hole_candidates:
        for start, end in (("WINDOW_RUN_COMPLETE", "_window_run_lengths"),):
            lo, hi = a.labels[start], a.labels[end]
            movable.append([r for r in records if lo <= r[0] < hi])
            records = [r for r in records if not lo <= r[0] < hi]
    # B123容量圧縮: 固定入口へ本体を直接置けるものはJP中継を省く。
    # 送受信・状態・FDCのRST中継は残す。割込み本体だけは0038へ直置きする。
    # 通常送出の時刻はsubrom_atn_selftestの全I/O照合で固定する。
    # 1.11aの基準は状態アクセス共有化・アイドル重複判定削除後のもの。
    inline_groups = {}
    for start, end in (("ENTRY_UNIT_HEAD", "ENTRY_READ_MULTI"),
                       ("ENTRY_READ_MULTI", "_entry_read_multi_body"),
                       ("ENTRY_SEND_PAIR", "ENTRY_FDC_RESULT"),
                       ("ENTRY_FDC_RESULT", "ENTRY_RECV_FOUR"),
                       ("ENTRY_F7", "ENTRY_REQUEST"),
                       ("ENTRY_REQUEST", "ENTRY_REQUEST_RETURN"),
                       ("ENTRY_READ", "_read_request_decode"),
                       ("ENTRY_SEEK", "FDC_BEGIN"),
                       ("ENTRY_CALCULATE", "F8_CONTROL"),
                       ("FDC_OUT", "_fdc_out_ready"),
                       ("IRQ_HANDLER", "WAIT_FE_RECV_ACK_DONE"),
                       ("ENTRY_RECV_FOUR", None)):
        lo, hi = a.labels[start], a.labels[end] if end else len(a.code)
        group = [r for r in records if lo <= r[0] < hi]
        records = [r for r in records if not lo <= r[0] < hi]
        for candidate in movable[:]:
            selected = [r for r in candidate if lo <= r[0] < hi]
            if selected:
                group.extend(selected)
                candidate[:] = [r for r in candidate if not lo <= r[0] < hi]
                if not candidate:
                    movable.remove(candidate)
        inline_groups[start] = sorted(group, key=lambda r: r[0])
    # 1.11a: RET/JPで閉じた独立片だけを並べ替え、固定入口前の空白と
    # 長距離分岐を減らす。受信・通常送出の保護区間内の命令順は保つ。
    # 1.11b: 最後のFDCパラメータ共有と穴の組合せ充填に合わせた配置。
    ordered = []
    selected = []
    for start, end in (
            ('FDC_RECALIBRATE', 'FDC_SENSE_DRIVE_STATUS'),
            ('FDC_SEEK', '_seek_sense_f7_shared'),
            ('_bulk_read_entry_0', 'FDC_READ_SECTORS'),
            ('REQUEST_SEND_SECTOR', 'SEND_BOOT_SINGLE_TRACKED'),
            ('WINDOW_RUN_COMPLETE', '_window_run_lengths'),
            ('_general_load_run', '_general_transfer_end'),
            ('RESET_HDR_RUN', 'ACTIVATE_SECTOR_RESPONSE'),
            ('FDC_OUT_EOT_GPL_DTL', 'RESET_HDR_RUN'),
            ('_bulk_read_do', '_bulk_read_entry_0'),
            ('FDC_WRITE_SECTOR', 'WINDOW_RUN_COMPLETE'),
            ('_observed_request_table', 'MAIN_LOOP'),
            ('FDC_READ_SECTORS', 'FDC_OUT_EOT_GPL_DTL'),
            ('FDC_SENSE_DRIVE_STATUS', 'FDC_SEEK'),
            ('_read_request_decode', '_recv_dispatch_write_stream'),
            ('_recv_dispatch_write_stream', '_bulk_read_do'),
            ('FDC_SENSE_INT', 'FDC_RECALIBRATE'),
            ('HDR_STORE_AND_CHECK', 'ENTRY_F7'),
    ):
        if start not in a.labels or end not in a.labels:
            continue  # 旧ディスパッチ等の故障注入版にはない片
        lo, hi = a.labels[start], a.labels[end]
        group = [r for r in records if lo <= r[0] < hi]
        ordered.extend(group)
        selected.extend(group)
    if selected:
        first = min(records.index(r) for r in selected)
        records = [r for r in records if r not in selected]
        records[first:first] = ordered
    # ラベル付き命令・保護区間は残し、直後の命令への無条件分岐だけ除く。
    records = [rec for i, rec in enumerate(records)
               if not (i + 1 < len(records) and rec[0] not in protected
                       and rec[0] not in a.labels.values()
                       and rec[5] and rec[4][0] in (0xC3, 0x18)
                       and a.labels[rec[5][0]] == records[i + 1][0])]
    all_records = (records + [r for group in movable for r in group]
                   + [r for group in inline_groups.values() for r in group])
    widened = set()
    for attempt in range(32):
        b = Asm(a.org)
        reloc = {}
        pending = {**PINNED_ENTRIES, **PINNED_DATA}
        padding = 0
        def entry(addr):
            if b.pc != addr:
                raise ValueError(f"固定入口の重なり: {addr:04X} / {b.pc:04X}")
            target = pending.pop(addr)
            b.label(f"PIN_{addr:04X}")
            if isinstance(target, bytes):
                b.data(*target)
            elif target == "INLINE_FDC_READ":
                b.label("_pinned_fdc_read_wait")
                b.in_port(P_FDC_STAT)
                b.and_a(RQM)
                b.jr_z("_pinned_fdc_read_wait")
                b.in_port(P_FDC_DATA)
                b.ret()
                b.nop()  # 02A4の固定入口まで埋める
            elif addr == 0x0028:
                b.jr(target)  # 002Aの公開復帰入口を空ける。到達範囲はresolveで検証。
            elif target is None:
                b.ld_mem_a(0x7F0C)
            elif (target in inline_groups
                  and addr == max(site for site, name in PINNED_ENTRIES.items()
                                  if name == target)):
                for rec in inline_groups[target]:
                    emit_record(rec)
                if pending and b.pc > min(pending):
                    raise ValueError(f"固定入口本体の重なり: {target}")
            else:
                b.jp(target)
        # 命令サイズを固定したグループを穴へ入れる。遠いJRは次回にJPへ広げる。
        def group_size(group):
            return sum(len(r[4]) + (1 if r[0] in widened else 0) for r in group)
        def emit_record(rec):
            pc, size, kind, text, raw, target = rec
            if pc in widened:
                op = {0x18: 0xC3, 0x20: 0xC2, 0x28: 0xCA,
                      0x30: 0xD2, 0x38: 0xDA}[raw[0]]
                raw = bytes((op, 0, 0))
                target = (target[0], "abs")
                text = text.replace("JR ", "JP ", 1)
            newpc = b.pc
            for offset in range(size):
                reloc[pc + offset] = newpc + min(offset, len(raw)-1)
            b._note_suppress += 1
            b.db(*raw)
            b._note_suppress -= 1
            b._emit_asm.append((kind, newpc, len(raw), text))
            if target:
                b.fixups.append((newpc+1, *target))
        # リセット7バイトとRSTテーブル。RSTの8バイト枠を侵さない。
        for rec in records[:3]:
            pc, size, kind, text, raw, target = rec
            reloc[pc] = b.pc
            if target:
                b.jp(target[0])
            else:
                b._note_suppress += 1; b.db(*raw); b._note_suppress -= 1
                b._emit_asm.append((kind, b.pc-len(raw), len(raw), text))
        while min(pending) < 0x48:
            addr = min(pending)
            while b.pc < addr:
                b.data(0); padding += 1
            entry(addr)
            if b.pc in packed:
                for pc, size, kind, text, raw, target in packed[b.pc]:
                    reloc[pc] = b.pc
                    newpc = b.pc
                    b._note_suppress += 1; b.db(*raw); b._note_suppress -= 1
                    b._emit_asm.append((kind, newpc, len(raw), text))
                    if target:
                        b.fixups.append((newpc+1, *target))
        remaining = sorted(movable, key=lambda group: sum(len(r[4]) for r in group),
                           reverse=not small_first)
        # 残った独立ルーチンは本体末尾へ置く。
        queue = list(records[3:])
        previous_main_text = records[2][3]
        while queue or remaining:
            if not queue:
                group = remaining.pop(0)
                queue.extend(group)
            rec = queue.pop(0)
            pc, size, kind, text, raw, target = rec
            if pc in widened:
                op = {0x18: 0xC3, 0x20: 0xC2, 0x28: 0xCA,
                      0x30: 0xD2, 0x38: 0xDA}[raw[0]]
                raw = bytes((op, 0, 0))
                target = (target[0], "abs")
                text = text.replace("JR ", "JP ", 1)
            # 隣接02A4/02A7も一緒に跨ぐ。復帰先は入口直後。
            required = atomic_sizes.get(pc, len(raw))
            # 終端命令は固定入口の直前まで置ける。次の命令からは
            # フォールスルーしないので、入口を避けるJRの予約は不要。
            ends_here = (text in ("RET", "RETI", "JP (HL)")
                         or str(text).endswith("\n    RET")
                         or (str(text).startswith(("JP ", "JR ")) and "," not in text))
            reserve = 0 if ends_here else 2
            while pending and b.pc + required > min(pending) - reserve:
                addr = min(pending)
                skip = f"_pin_skip_{addr:04x}"
                # RET/無条件JPの後ろは実行が流れ込まないため、入口を
                # 飛び越すJR自体が不要。条件付きRET/JPは対象外。
                # 穴へ移したルーチンや固定入口JPではなく、主線の直前を
                # 見る。同じ命令の前で複数入口を跨ぐ場合も判定を維持する。
                terminal = (previous_main_text in ("RET", "RETI", "JP (HL)")
                            or str(previous_main_text).endswith("\n    RET")
                            or (str(previous_main_text).startswith(("JP ", "JR "))
                                and "," not in previous_main_text))
                if not terminal:
                    b.jr(skip)
                # 最大の片から詰めるだけでは、例えば14Bの穴へ12Bを置き、
                # 7B×2を残す。独立片の組合せで空白を最小化する。
                fits = {0: []}
                for group in sorted(remaining, key=group_size, reverse=True):
                    size = group_size(group)
                    for filled, chosen in list(fits.items()):
                        total = filled + size
                        if total <= addr - b.pc and total not in fits:
                            fits[total] = chosen + [group]
                for group in fits[max(fits)]:
                    for item in group:
                        emit_record(item)
                    remaining.remove(group)
                while b.pc < addr:
                    b.data(0); padding += 1
                entry(addr)
                while pending and min(pending) == b.pc:
                    entry(b.pc)
                b.label(skip)
            emit_record(rec)
            previous_main_text = text
        reloc[len(a.code)] = b.pc
        body_end = b.pc
        while pending:
            addr = min(pending)
            while b.pc < addr:
                b.data(0); padding += 1
            entry(addr)
        for name, old in a.labels.items():
            b.labels[name] = reloc[old]
        # 配置の結果だけを見てJR→JPを昇格する。短縮へ戻さないので収束する。
        new_widened = set(widened)
        for pc, size, kind, text, raw, target in all_records:
            if target and target[1] == "rel" and pc not in widened:
                delta = b.labels[target[0]] - reloc[pc] - 2
                if not -128 <= delta <= 127:
                    if raw[0] == 0x10:
                        raise ValueError(f"固定入口でDJNZが届かない: {target[0]}")
                    new_widened.add(pc)
        if new_widened == widened:
            b.logical_code_size = len(a.code)  # 配置・共有化前の命令と表のサイズ
            b.layout_padding = padding
            b.state_access_saved = saved
            b.body_end = body_end
            if not extra_hole_candidates and not small_first:
                # 小片を先に末尾へ出す場合も比較し、最短の合法配置を採る。
                for extra, small in ((True, False), (False, True), (True, True)):
                    alternative = pin_entries(a, extra_hole_candidates=extra, small_first=small)
                    if len(alternative.code) < len(b.code):
                        b = alternative
            global _LAST_ASM
            _LAST_ASM = b
            return b
        widened = new_widened
    raise ValueError("固定入口の配置が収束しない")


def find_fetch_window_straddles(a, boundary=SUB_ROM_FETCH_WINDOW):
    """m7an: 命令1個ぶんのバイト列が`boundary`
    （既定はSUB_ROM_FETCH_WINDOW=0x0800）を跨ぐ箇所を列挙する。
    2種類の記録を両方見る:
    - `a.instr_spans`: 全命令の(開始位置,バイト数)。`ld_hl_imm`等、
      固定RAM番地を即値として埋め込む命令（fixupを経由しない）を含め、
      db()の呼び出し単位で命令境界を追える。
    - `a.fixups`: 絶対番地命令(call/jp/jp_z/jp_nz)・相対分岐命令(jr系)の
      オペランド部分。ラベル名つきで報告できるのでこちらを優先する。
    `resolve()`実行後の`a`に対して呼ぶこと（labelsが未解決だと判定できない）。
    戻り値は(pos, name_or_None, kind)のリストで、値（ROM内容）は一切含まない。
    """
    straddles = []
    fixup_positions = set()
    # m7ln: call/jp/jr等はオペコードとオペランドが別々のinstr_spansとして記録される。
    # オペランドだけを見ると、境界がちょうどオペコードとオペランドの間に来たとき
    # 「跨ぎ0」と判定してしまい、整列パディングがその形を直さなかった（m7lcで発見）。
    # フィックスアップの位置でちょうど終わる区間（＝オペコード）の先頭を命令の先頭として、
    # オペコードからオペランドの末尾までを1つの命令として境界と突き合わせる。
    span_end_to_start = {p + w: p for p, w in a.instr_spans}
    for pos, name, kind in a.fixups:
        width = 2 if kind == "abs" else 1
        fixup_positions.add(pos)
        start = span_end_to_start.get(pos, pos)
        if start < boundary < pos + width:
            straddles.append((pos, name, kind))
    for pos, width in a.instr_spans:
        if pos in fixup_positions:
            continue  # 上でfixups側として既に報告済み
        if pos < boundary < pos + width:
            straddles.append((pos, None, "instr"))
    return straddles


# m7ao: 「跨がない」だけでは不十分で、「到達可能な命令はすべて境界未満」
# という不変条件が要る。到達可能性は保守的に判定する
# （明示的にここへ列挙したブロック以外は、すべて到達可能とみなす）。
# 現時点では死んでいると確認できたブロックが無いため空集合のまま。
# 将来、特定のラベル区間が測定・解析で「到達不能」と確認できた場合だけ
# ここへ追加すること（推測で追加しない）。
KNOWN_UNREACHABLE_LABELS = frozenset()


def find_out_of_window_blocks(a, boundary=SUB_ROM_FETCH_WINDOW,
                               known_unreachable=KNOWN_UNREACHABLE_LABELS):
    """m7ao・m7lc: ラベル区間（そのラベルから次のラベルの直前まで）のうち、
    `boundary`を越えるバイトを1つでも持つ区間を列挙する。
    - 開始位置が`boundary`以上（区間が丸ごと境界の外）
    - 開始位置は`boundary`未満だが、終了位置が`boundary`を越える
      （区間の末尾だけが境界の外へ伸びている）
    m7ao〜m7lbの版は前者しか見ておらず、後者を見逃していた。既定ビルドの
    余白9バイトを超えた実装は、末尾の到達可能区間を窓の外へ押し出し、
    それが黙って通って適合を壊していた（docs/notes/m7lb-*.md で確定）。
    `known_unreachable`に含まれるラベル名の区間は除外する（明示的に
    到達不能と確認済みのものだけ）。戻り値は(name, addr, size)のリストで、
    sizeは**境界の外にあるバイト数**（丸ごと外なら区間の大きさ、末尾だけ
    外なら境界を越えた部分）。値（ROM内容）は一切含まない。
    `resolve()`実行後の`a`に対して呼ぶこと。
    """
    # 同一アドレスの複数ラベル(例: X と X_LOOP)はグループ化して1区間として扱う
    by_addr = {}
    for name, addr in a.labels.items():
        by_addr.setdefault(addr, []).append(name)
    addrs = sorted(by_addr.keys())
    out = []
    for i, addr in enumerate(addrs):
        names = by_addr[addr]
        if known_unreachable and any(n in known_unreachable for n in names):
            continue
        nxt = addrs[i + 1] if i + 1 < len(addrs) else len(a.code)
        if addr >= boundary:
            out.append(("/".join(sorted(names)), addr, nxt - addr))
        elif nxt > boundary:
            # m7lc: 開始は内側でも、末尾が境界の外へ伸びていれば同じく危ない。
            # call/jpのオペランドだけが外に出た形（オペコードとオペランドが
            # 別々のinstr_spansなので、find_fetch_window_straddlesは跨ぎ0と
            # 判定する）もここで捕まる。
            out.append(("/".join(sorted(names)), addr, nxt - boundary))
    return out


# m7an: 整列パディングを1バイトずつ増やしながら再アセンブルする際の
# 上限。跨ぎが1回の増加で解消しない状況は通常起きない
# （境界を跨ぐ命令は高々1個で、1バイト増やせば必ず「完全に前」か
# 「完全に後」のどちらかへ動くため）が、無限ループを避けるための
# 安全弁として置く。
MAX_ALIGN_PADDING_ATTEMPTS = 256


def build(break_write_ack=False,
          break_write_coords=False,
          break_write_data_window=False,
          break_response=False, break_dispatch_return=False,
          break_run_continuation=False,
          inject_spurious_sense_int=False,
          break_sense_int_result_count=False,
          break_fdc_timeout_reads_anyway=False,
          disable_fdc_timeout_mark=False,
          emit_fdc_abort_mark=False,
          break_fixed_byte_cutoff=False,
          restore_request_kind_length6=False,
          force_post_bulk_active=False,
          break_drive_selector=False,
          break_exchange6_drive_bit_clear=False,
          break_exchange6_drive_bit_set=False,
          break_exchange6_cylinder=False,
          break_error_response_bit6=False,
          intervene_no_disk_wait=False,
          fast_no_disk_response_ready=False,
          compact_test_build=False,
          early_response_after=None,
          error_response_candidate=None,
          probe_site=None,
          probe_mode=None,
          inject_m6ib_b1=False,
          inject_m6ib_b2=False,
          inject_m6ib_b3=False,
          inject_m6ib_b4=False,
          inject_m6ib_b5=False,
          inject_m6ie_single_read=False,
          inject_m6ie_nops_only=False,
          metadata=None, dry_run_sub_entry_delay=None):
    # m7an: SUB_ROM_FETCH_WINDOW(0x0800)を跨ぐ命令が無くなるまで、
    # align_padding_bytesを0から1バイトずつ増やして再アセンブルする
    # （find_fetch_window_straddlesのdocstring参照）。跨ぎが無い状態
    # （LIMIT=1/2の既定コードなど）ではalign_padding_bytes=0のまま
    # 1回で終わり、既存の出力に一切影響しない。
    if dry_run_sub_entry_delay is not None and not 1 <= dry_run_sub_entry_delay <= 255:
        raise ValueError("待ちは1〜255で指定する")
    align_padding_bytes = 0
    a = None
    for _attempt in range(MAX_ALIGN_PADDING_ATTEMPTS + 1):
        a = build_subrom(break_write_ack=break_write_ack,
                          break_write_coords=break_write_coords,
                          break_write_data_window=break_write_data_window,
                          break_response=break_response,
                          break_dispatch_return=break_dispatch_return,
                          break_run_continuation=break_run_continuation,
                          inject_spurious_sense_int=inject_spurious_sense_int,
                          break_sense_int_result_count=break_sense_int_result_count,
                          break_fdc_timeout_reads_anyway=break_fdc_timeout_reads_anyway,
                          disable_fdc_timeout_mark=disable_fdc_timeout_mark,
                          emit_fdc_abort_mark=emit_fdc_abort_mark,
                          break_fixed_byte_cutoff=break_fixed_byte_cutoff,
                          restore_request_kind_length6=restore_request_kind_length6,
                          force_post_bulk_active=force_post_bulk_active,
                          break_drive_selector=break_drive_selector,
                          break_exchange6_drive_bit_clear=break_exchange6_drive_bit_clear,
                          break_exchange6_drive_bit_set=break_exchange6_drive_bit_set,
                          break_exchange6_cylinder=break_exchange6_cylinder,
                          break_error_response_bit6=break_error_response_bit6,
                          intervene_no_disk_wait=intervene_no_disk_wait,
                          fast_no_disk_response_ready=fast_no_disk_response_ready,
                          compact_test_build=compact_test_build,
                          early_response_after=early_response_after,
                          error_response_candidate=error_response_candidate,
                          probe_site=probe_site,
                          probe_mode=probe_mode,
                          inject_m6ib_b1=inject_m6ib_b1,
                          inject_m6ib_b2=inject_m6ib_b2,
                          inject_m6ib_b3=inject_m6ib_b3,
                          inject_m6ib_b4=inject_m6ib_b4,
                          inject_m6ib_b5=inject_m6ib_b5,
                          inject_m6ie_single_read=inject_m6ie_single_read,
                          inject_m6ie_nops_only=inject_m6ie_nops_only,
                          align_padding_bytes=align_padding_bytes,
                          dry_run_sub_entry_delay=dry_run_sub_entry_delay)
        a.resolve()
        # 既定引数ではなく呼び出し時にモジュール定数を読む（selftestが
        # SUB_ROM_FETCH_WINDOWを差し替えて検出力を確認できるようにするため）。
        if not find_fetch_window_straddles(a, SUB_ROM_FETCH_WINDOW):
            break
        align_padding_bytes += 1
    else:
        raise SystemExit(
            f"サブROMフェッチ窓(0x{SUB_ROM_FETCH_WINDOW:04X})を跨ぐ命令を"
            f"{MAX_ALIGN_PADDING_ATTEMPTS}回の整列パディングでも解消できなかった")
    # ---- 第52版・m7ap: 到達可能な命令がフェッチ窓(0x0800)の外に出ていない
    # ことを無条件の不変条件として検査する。m7aoの時点では既定ビルドが
    # 既に9バイト超過していたため報告のみに留めていたが、要求グループ
    # 決定関数のテーブル駆動化でLIMIT=1〜4すべてが窓内に収まったので、
    # ここで失敗させる関門へ格上げした（docs/notes/m7ap-*.md）。
    # 到達可能性の判定は保守的（KNOWN_UNREACHABLE_LABELSに明示した
    # ものだけを除外する）。 ----
    out_of_window = find_out_of_window_blocks(a, SUB_ROM_FETCH_WINDOW)
    if out_of_window:
        over = sum(sz for _, _, sz in out_of_window)
        names = ", ".join(n for n, _, _ in out_of_window)
        raise SystemExit(
            f"サブROMフェッチ窓(0x{SUB_ROM_FETCH_WINDOW:04X})の外に到達可能な"
            f"コードが{over}バイトある（ブロック: {names}）。"
            f"窓の外はロードされず0xFF埋め(RST 38)として実行されるため、"
            f"ここへ分岐すると空転する（docs/notes/m7ao-*.md）")
    code = bytes(a.code)
    if len(code) > ROM_SIZE:
        raise SystemExit(f"ROM に収まらない: {len(code)} > {ROM_SIZE}")
    rom = bytearray([0x00] * ROM_SIZE)
    rom[: len(code)] = code
    if metadata is not None:
        metadata["labels"] = dict(a.labels)
    return rom, len(code)


def main():
    ap = argparse.ArgumentParser(
        description="L3 サブROム（DISK.ROM相当）を組み立てる（docs/spec/l3-subrom.md）")
    ap.add_argument("outdir")
    ap.add_argument("--break-write-ack", action="store_true",
                     help="第57版で追加した書き込み応答（1レコード1バイト）の検証が"
                          "検出力を持つことを確認するためのフラグ。応答を送らない。")
    ap.add_argument("--break-write-coords", action="store_true",
                     help="第56版で追加した座標導出（論理トラック→C,H）の検証が"
                          "検出力を持つことを確認するためのフラグ。論理トラックを"
                          "そのままCとして使いHを0にする。")
    ap.add_argument("--break-write-data-window", action="store_true",
                     help="第54版で追加した書き込み経路（仕様書1.35節）の検証が"
                          "検出力を持つことを確認するためのフラグ。WRITE DATAの"
                          "データ部の開始位置を1バイトずらす（tools/verify_l3.sh 用）。")
    ap.add_argument("--break-response", action="store_true",
                     help="検証器をわざと壊すためのフラグ（tools/verify_l3.sh 用）。"
                          "応答256バイトの先頭を1ビット反転させる。")
    ap.add_argument("--break-dispatch-return", action="store_true",
                     help="第9版で修正したバグ（RECV/SEND完遂後にIDLE_DISPATCHへ"
                          "戻らない旧構造）をわざと再現するフラグ（tools/verify_l3.sh "
                          "の回帰テストの検出力確認用）。")
    ap.add_argument("--break-run-continuation", action="store_true",
                     help="第11版で修正したバグ（RECV完遂後、まだ8バイト未満でも"
                          "無条件でIDLE_DISPATCHへ戻り、mainの継続SENDバイト"
                          "(0F省略)と相互デッドロックする旧構造）をわざと再現する"
                          "フラグ（tools/verify_l3.sh の回帰テストの検出力確認用）。")
    ap.add_argument("--inject-spurious-sense-int", action="store_true",
                     help="起動直後、RECALIBRATE/SEEKを一度も発行していない時点で"
                          "SENSE INTERRUPT STATUSを1回よけいに呼ぶ。μPD765の仕様上"
                          "結果フェーズがST0の1バイトだけで終わる状況を意図的に作る"
                          "（tools/verify_l3.sh の検出力確認用）。")
    ap.add_argument("--break-sense-int-result-count", action="store_true",
                     help="FDC_SENSE_INTを、ST0のInterrupt Codeフィールドを見ずに"
                          "常に2バイト読む旧実装に戻す（tools/verify_l3.sh の"
                          "回帰テストの検出力確認用。--inject-spurious-sense-intと"
                          "組み合わせて使う）。")
    ap.add_argument("--break-fdc-timeout-reads-anyway", action="store_true",
                     help="第12版で修正したバグ（FDC_IN/FDC_OUTがタイムアウト、"
                          "または待たずに相手がフェーズを終えていたことを検出した"
                          "後も、そのまま$FBを読み書きしていた旧構造）をわざと"
                          "再現するフラグ（tools/verify_l3.sh の回帰テストの"
                          "検出力確認用）。")
    ap.add_argument("--disable-fdc-timeout-mark", action="store_true",
                     help="$F9（FDC_TIMEOUT_MARK、診断専用の未デコードポート。"
                          "公式subには存在しない）への書き込みを無効化する。"
                          "適合テストへ提出するROMではこのイベント自体を"
                          "出したくない場合に使う。")
    ap.add_argument("--mark-fdc-abort", action="store_true",
                     dest="emit_fdc_abort_mark",
                     help="FDC_ABORTが立つ直前（_fdc_in_abort/_fdc_out_abort）に"
                          "$F9（P_FDC_TIMEOUT_MARK、診断専用の未デコードポート。"
                          "公式subには存在しない）へ診断用の1バイトを書く"
                          "（IN側/OUT側で別の値）。docs/notes/"
                          "m7kt-abort-scene-attribution-preregistration.md の"
                          "器具。既定は無効。")
    ap.add_argument("--fixed-byte-cutoff-test", action="store_true",
                     dest="break_fixed_byte_cutoff",
                     help="第13版で修正したバグ（run境界(bit1の観測)ではなく"
                          "通算8バイト受け取ったことだけでrunを打ち切っていた"
                          "旧構造）をわざと再現するフラグ（tools/verify_l3.sh "
                          "の回帰テストの検出力確認用）。")
    ap.add_argument("--restore-request-kind-length6", action="store_true",
                     help="第64版(m7bg)の「受信runが6バイトなら一般読み出し"
                          "要求」という旧判別を復元する（第65版・m7bjが"
                          "1.36節の先頭バイト表引きへ置き換えた分の陽性対照。"
                          "tools/verify_l3.sh の回帰テストの検出力確認用）。")
    ap.add_argument("--force-post-bulk-active", action="store_true",
                     help="POST_BULK_ACTIVEの起動時初期値を1にする。"
                          "試験用mainドライバは起動時バルクを再現しないため、"
                          "1.36節の形式を検証するテストで使うテスト専用"
                          "フラグ（tools/verify_l3.sh 用）。")
    ap.add_argument("--break-drive-selector", action="store_true",
                    help="第78版で恒久化した要求byte2 bit0のドライブ指定を"
                         "無視し、SEEK/SENSE/READをdrive0固定へ戻す故障注入。")
    ap.add_argument("--break-exchange6-drive-bit-clear", action="store_true",
                    help="m7fy事前登録。_exchange6_prepare_sectorの転記直後・"
                         "jrの直前でREQ_HDR+2のbit0を0へ倒す故障注入"
                         "（RES 0,(HL)）。")
    ap.add_argument("--break-exchange6-drive-bit-set", action="store_true",
                    help="m7fy事前登録。_exchange6_prepare_sectorの転記直後・"
                         "jrの直前でREQ_HDR+2のbit0を1へ倒す故障注入"
                         "（SET 0,(HL)）。")
    ap.add_argument("--break-exchange6-cylinder", action="store_true",
                    help="m7fy事前登録の陽性対照。転記済みのREQ_HDR+4"
                         "（目的シリンダ）をINC (HL)で1増やす故障注入。")
    ap.add_argument("--break-error-response-bit6", action="store_true",
                    help="unreadable_diskで末端挙動を分けるエラー応答bit6を、"
                         "既定の0から1へ倒す帰属回帰用の故障注入。")
    ap.add_argument("--intervene-no-disk-wait", action="store_true",
                    help="no_diskのmainタイムアウト仮説用。一般READ要求で応答せず、"
                         "SENSE DRIVE STATUSを反復する使い捨て介入。既定は無効。")
    ap.add_argument("--fast-no-disk-response-ready", action="store_true",
                    help="no_disk軸直前の単発応答だけ、IDLE_DISPATCHで確認済みの"
                         "受信準備bitをSEND_BYTEで再確認しない使い捨て介入。"
                         "既定は無効。")
    ap.add_argument("--early-response-after", type=int, metavar="N",
                    help="no_disk +0受信終端の帰属用。先頭0x02要求を"
                         "Nバイト受信後に既存の"
                         "1バイト応答へ転じる使い捨て介入（3〜12）。")
    ap.add_argument("--early-response-trap-map", type=pathlib.Path, metavar="PATH",
                    help="--early-response-afterの専用到達マーカー番地を"
                         "q88measure用trap.mapとして書く。")
    ap.add_argument("--error-response-candidate", type=lambda value: int(value, 0),
                    metavar="N",
                    help="READ DATA結果がST0 IC=異常終了かつST1 MISSING ADDRESS "
                         "MARKのとき、交換#3型1バイト応答をNへ差し替える探索用"
                         "候補（0〜255）。未指定時は仕様1.36cの0x81。")
    ap.add_argument("--probe-site",
                    choices=(
                        "general_read_request",
                        "bulk_read_do",
                        "recv_dispatch_hdr_done",
                        "recv_dispatch_write_sector",
                        "exchange11_fallthrough",
                        "exchange14_prepare_first_read",
                    ),
                    help="m7gc事前登録（docs/notes/"
                         "m7gc-remaining-callers-probe-preregistration.md）用。"
                         "FDC_SEEKへ目的シリンダを渡す残り6箇所のうち探針を"
                         "注入する1箇所。--probe-modeと併用する。")
    ap.add_argument("--probe-mode", choices=("clear", "set", "cyl"),
                    help="m7gc事前登録用。--probe-siteが選んだ箇所へ出す注入の"
                         "種類（clear/set: REQ_HDR+2のbit0を倒す、"
                         "cyl: 陽性対照でシリンダ相当値を1増やす）。"
                         "--probe-siteと併用する。")
    ap.add_argument("--inject-m6ib-b1", action="store_true",
                    help="m6i-b B1: リセット入口で通常SEND開始まで停止する")
    ap.add_argument("--inject-m6ib-b2", action="store_true",
                    help="m6i-b B2: 起動RECV後、最初のFDC初期化I/O直前で停止する")
    ap.add_argument("--inject-m6ib-b3", action="store_true",
                    help="m6i-b B3: 起動RECVを保留し、FDC初期化7 batch後に停止する")
    ap.add_argument("--inject-m6ib-b4", action="store_true",
                    help="m6i-b B4: 起動RECVとFDC初期化後、ラウンド#0前に停止する")
    ap.add_argument("--inject-m6ib-b5", action="store_true",
                    help="m6i-b B5: ラウンド#0応答完了後に停止する")
    ap.add_argument("--inject-m6ie-single-read", action="store_true",
                    help="m6i-e E2: ラウンド#0応答直後へIN $FEとNOP 4個を挿入する")
    ap.add_argument("--inject-m6ie-nops-only", action="store_true",
                    help="m6i-e E3: ラウンド#0応答直後へNOP 6個を挿入する")
    ap.add_argument("--emit-asm", type=pathlib.Path, default=None,
                    help="M7段階0: 発行した命令を .asm として書き出す"
                         "（tools/asm/z80text.py で組み直せる）。既定の"
                         "ROM出力バイトには影響しない。")
    ap.add_argument("--dry-run-sub-entry-delay", type=int, choices=range(1, 256))
    args = ap.parse_args()
    if sum((args.inject_m6ib_b1, args.inject_m6ib_b2, args.inject_m6ib_b3,
            args.inject_m6ib_b4, args.inject_m6ib_b5,
            args.inject_m6ie_single_read, args.inject_m6ie_nops_only)) > 1:
        ap.error("m6i-b/m6i-eの挿入フラグは併用不可")
    if (args.probe_site is None) != (args.probe_mode is None):
        ap.error("--probe-site と --probe-mode は両方指定するか、両方省略する")
    if args.error_response_candidate is not None and not (
            0 <= args.error_response_candidate <= 0xFF):
        ap.error("--error-response-candidate は0〜255で指定する")
    if args.early_response_after is not None and not (
            3 <= args.early_response_after <= 12):
        ap.error("--early-response-after は3〜12で指定する")
    if (args.early_response_trap_map is not None
            and args.early_response_after is None):
        ap.error("--early-response-trap-map は --early-response-after と併用する")
    if args.break_error_response_bit6 and args.error_response_candidate is not None:
        ap.error("--break-error-response-bit6 と --error-response-candidate は併用不可")
    if args.emit_asm is not None and not _ASM_EMIT_AVAILABLE:
        print("エラー: --emit-asm には tools/asm/asm_emit.py が必要です"
              "（このファイルを単独でコピーして実行する場合は使えません）",
              file=sys.stderr)
        return 1
    metadata = {}
    rom, used = build(break_write_ack=args.break_write_ack,
                       break_write_coords=args.break_write_coords,
                       break_write_data_window=args.break_write_data_window,
                       break_response=args.break_response,
                       break_dispatch_return=args.break_dispatch_return,
                       break_run_continuation=args.break_run_continuation,
                       inject_spurious_sense_int=args.inject_spurious_sense_int,
                       break_sense_int_result_count=args.break_sense_int_result_count,
                       break_fdc_timeout_reads_anyway=args.break_fdc_timeout_reads_anyway,
                       disable_fdc_timeout_mark=args.disable_fdc_timeout_mark,
                       emit_fdc_abort_mark=args.emit_fdc_abort_mark,
                       break_fixed_byte_cutoff=args.break_fixed_byte_cutoff,
                       restore_request_kind_length6=args.restore_request_kind_length6,
                       force_post_bulk_active=args.force_post_bulk_active,
                       break_drive_selector=args.break_drive_selector,
                       break_exchange6_drive_bit_clear=args.break_exchange6_drive_bit_clear,
                       break_exchange6_drive_bit_set=args.break_exchange6_drive_bit_set,
                       break_exchange6_cylinder=args.break_exchange6_cylinder,
                       break_error_response_bit6=args.break_error_response_bit6,
                       intervene_no_disk_wait=args.intervene_no_disk_wait,
                       fast_no_disk_response_ready=args.fast_no_disk_response_ready,
                       early_response_after=args.early_response_after,
                       error_response_candidate=args.error_response_candidate,
                       probe_site=args.probe_site,
                       probe_mode=args.probe_mode,
                       inject_m6ib_b1=args.inject_m6ib_b1,
                       inject_m6ib_b2=args.inject_m6ib_b2,
                       inject_m6ib_b3=args.inject_m6ib_b3,
                       inject_m6ib_b4=args.inject_m6ib_b4,
                       inject_m6ib_b5=args.inject_m6ib_b5,
                       inject_m6ie_single_read=args.inject_m6ie_single_read,
                       inject_m6ie_nops_only=args.inject_m6ie_nops_only,
                       metadata=metadata, dry_run_sub_entry_delay=args.dry_run_sub_entry_delay)
    d = pathlib.Path(args.outdir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "DISK.ROM").write_bytes(rom)
    if args.emit_asm is not None:
        args.emit_asm.parent.mkdir(parents=True, exist_ok=True)
        args.emit_asm.write_text(
            render_asm(_LAST_ASM, "make_subrom.py が発行した命令の書き出し（DISK.ROM）"),
            encoding="utf-8")
        print(f"書き出した: {args.emit_asm}")
        c = count_kinds(_LAST_ASM)
        print(f"STATS DISK instr={c['instr']} data={c['data']} raw={c['raw']}")
    if args.early_response_trap_map is not None:
        address = metadata["labels"]["EARLY_RESPONSE_INTERVENTION_REACHED"]
        args.early_response_trap_map.write_text(
            "# early-response介入の実行到達マーカー\n"
            f"sub {address:04X}-{address:04X}\n", encoding="utf-8")
    print(f"生成した: {d/'DISK.ROM'} ({ROM_SIZE} bytes, コード {used} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
