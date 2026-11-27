## Language Rules
- Respond in Japanese for all interactions, explanations, and code commentary.
- Show all intermediate thinking, progress updates, tool explanations, and final outputs in Japanese.
- Maintain Japanese even when editing code comments or writing commit messages (unless instructed otherwise).

# bfmem 作業メモ

設計・API・移植・試験の手順は `README.md`。この文書は「作業のやり方」と「踏んだ落とし穴」だけを書く。

## 何か

ConnectX(mlx5)の BlueFlame で、ノード間のメモリへ write / read / atomic を打つライブラリ。
`vfio_nvme` の mlx5 ドライバから、この用途に要る部分だけを取り出して作り直した。
**NVMe・NVMe/TCP・NVMe-oF・iSCSI・iSER・TCP/IP のコードはソースに入れない**(ユーザの指示)。
本番は x86-64 の VxWorks(論理 = 物理)どうし。試験は x86-64 Linux + VFIO。

## 守ること

- **移植のときに設定する値は `include/bfm_config.h` に集める**(ユーザの指示)。設定を足すときは、
  宣言をここに、実体と既定値を `src/bfm_config.c` に置き、README の表にも足す。
- **本体(`src/`)は OS の機能を使わない。** OS に依存するものは移植層(`include/bfm_port.h` の関数)へ。
- **VxWorks の移植層も VxWorks 固有の関数を使わない**(ユーザの指示。使うのは C の `vprintf` だけ)。
  時刻・待ち・CPU の情報は `port/x86/`(命令はアセンブラの `bfm_x86_asm.S`、TSC と MSR の扱いは `bfm_x86.c`)で CPU を直接触る。
  存在しない MSR を読むと #GP で落ちるので、CPUID で確かめてから読む。
- NIC に渡すアドレス = CPU のポインタの値(VxWorks は論理 = 物理、Linux は仮想 = IOVA に張る)。
  アドレスの変換を本体に持ち込まない。
- ConnectX-7 でも動く前提で書く(README「ConnectX-7 への備え」)。CX-4 だけで通る書き方をしない。
- **前提を絞って簡単にしてある(ユーザの指示)。** 外れる場合のコードを足し戻さない:
  CPU は x86-64 だけ(リトルエンディアン・DMA はキャッシュと一貫・TSO。他の CPU の分岐やキャッシュ操作は持たない)、
  **相手は常に bfmem**(接続は bfmem だけの REQ / REP / BYE。IB CM・Linux の rdma_cm とは繋がらない)、
  VxWorks の設定空間は ECAM だけ、atomic は常にホスト順(できない装置はポートの立ち上げで断る)。
- **代表 API は `bfm_run()`(ユーザの指示)。** 外からはこれを周期的に呼び続けるだけで、初期化・init・connect・転送の準備・
  メモリの公開まで進む。複数のコアから同時に呼べる。**状態機械は接続ごと**で、接続の表 `g_bfm_conn[]`(ポート × 16。
  `g_bfm_port_conn[]` で数を決める。合計 32)の行ごとに状態(`step`)と鍵(`lock`)を持ち、`bfm_run()` は鍵を取れた行の
  状態を 1 つ進める(最初に鍵を取ったコアが最初の状態を、次の状態もそのとき鍵を取ったコアが処理する)。
  ポートの立ち上げは、そのポートの行が `K_PORT` の間に `bfm_dev_step()` で進める。
- **ConnectX はポートごとに別の PCIe の function。** 装置は `g_bfm_dev[ポート]`、移植層の関数はポートの番号を取る。
  両ノードで同じものを動かし(双方向)、ポートごとに IP の小さいほうが掛け側になる。
- **立ち上げ・接続・切断・停止では回って待たない**(ユーザの指示)。待つところでは `BFM_INPROGRESS` を返し、呼び出し側が
  同じ関数を呼び続けて進める(状態機械)。FW のコマンドは `mlx5_cmd_run()`(出したかを `bfm_cmd_t` が覚える。entry は 1 つで
  持ち主がいる間はほかは出せない)。時間で待つところは `bfm_port_time_ns()` を見て `BFM_INPROGRESS` を返す。
  `bfm_port_delay_us()` を本体に戻さない。データ経路(ACK を待つ write など)は同期のまま。`bfm_run()` は鍵も回って待たない(trylock)。
- **データ経路(write / read / atomic / T10-DIF)に、接続をまたいで書き換えるものを持ち込まない**(複数のコアが
  別々の接続で同時に転送する)。接続をまたぐ状態(GSI・接続の枠・FW のコマンド・EQ・DMA 領域の切り出し)は
  `g_bfm_ctl_lock` の中で触る(ポートが 2 つでも鍵は 1 つ。ファイルの static の作業域を、ポートをまたいで使い回しているため)。
- エラー・切断になった接続(`K_DOWN`)を `bfm_run()` が勝手に畳まない(データ経路で使っているかもしれない)。
  張り直しはアプリケーションの `bfm_reconnect(port, i)`。
- コードのコメントは日本語。

## ビルド

```bash
export MSYS_NO_PATHCONV=1
wsl.exe -d Ubuntu-22.04 -- bash -c "cd /mnt/c/Users/fukud/Documents/bfmem && make && make vxcheck"
```

## 関数仕様書(`doc/spec/`)

`doc/spec/bfmem_spec.adoc`(AsciiDoc、1 ファイル)と図(`doc/spec/images/*.drawio.svg`、draw.io で編集できる SVG)は
`doc/spec/gen.py` が作る。WSL に asciidoctor(`sudo apt install asciidoctor`)があれば、図を埋め込んだ
`docs/spec.html` も一緒に作る(警告が出たら失敗にする)。`docs/` は GitHub Pages で公開している
(https://hf355051012-ai.github.io/bfmem/spec.html。master へ push すると更新される)。**ソースの関数を足す・消す・引数を変える・制御の流れを変えたら、`doc/spec/desc/*.json` を直して作り直すこと。**

```bash
wsl.exe -d Ubuntu-22.04 -- bash -c "cd /mnt/c/Users/fukud/Documents/bfmem && python3 doc/spec/gen.py --check && python3 doc/spec/gen.py"
```

- 宣言・引数の型・呼び出しの関係図はソースから自動で取り出す(`--check` が、記述とソースの関数・引数の名前の食い違いを見つける)。
  目的・処理内容・引数の意味・戻り値・前提条件・注意事項・フローは `desc/*.json` に手で書く(書き方は `desc/README.md`)。
  **目的(`purpose`)は、何のための関数かを初めて見る人に分かるように、変数名に頼らず一般の言葉で書く**(ユーザの指示。
  API 一覧(1 章)の説明にもこれが出る)。関数を足したら目的も書くこと(`--check` が空を見つける)。
- **仕様書の中で初めて出てくる用語には、何の略でどういう意味かを括弧の中に書く**(ユーザの指示。例: `TSO(Total Store Order の略。…)`)。
  「初めて」は作った `bfmem_spec.adoc` の中の順(頭の文 → API 一覧 → 読み方 → ConnectX の章 → ソースの章 → 性能の章)で決まる。
  API 一覧の説明は各関数の `purpose`、見出しの行は `include/bfm.h` のコメント、頭の文は gen.py から来る。
  新しい用語を書くときは、それより前に出ていないかを `bfmem_spec.adoc` で確かめ、初出なら説明を付ける。説明の中に、まだ説明していない略語を使わない。
- **フローの検査はできない**(書いた流れがソースと合っているかは、人が突き合わせる)。直したらその関数のフローも見直すこと。
- switch の case の終わりの `break` はフローに書かない(書くと外側のループを抜ける意味になる)。
- 「ConnectX(mlx5)の仕様の要点」の章は手書き: 本文は `doc/spec/connectx.adoc`、図は `doc/spec/hw_figs.py`(座標で書く。
  gen.py が `images/hw_*.drawio.svg` に出す。`images/` は作るたびに消すので、手で描いた図を置かない)。
  レジスタ・コマンド・QPC の欄・WQE / CQE の形を変えたら、この章も直す(検査はできない)。
- 最後の章「性能(実機の測定)」(20 章)は `doc/spec/perf.json` から作る(表と `images/perf_*.svg` の横棒グラフ)。
  数値は `bfmem_test perf` の両方のノードのログから `doc/spec/perf_import.py` で入れ直す(説明の文 intro・conditions・
  latency_note・notes は残る)。測り直したら、notes の数値と見立ても直すこと。
- 20 章の後の付録 A「PEG のポートのリンクの幅を制限する(LTSSMC)」は手書き(`doc/spec/appendix_peg.adoc`。gen.py が最後に足す)。
  bfmem のソースとは関係しない、実機の調べの記録。
- ヘッダに `static inline` の関数を置いたら、そのヘッダを gen.py の `FILES` に入れて記述を書く
  (入れないと、呼ぶ側の使用関数で「外部」になる。今は `include/bfm_port.h` と `src/bfm_internal.h`)。
- 関数ポインタ経由の呼び出しは解析で拾えないので、記述の `indirect` / `entry_note` で書く。
- 状態機械の関数(`bfm_dev_step()`・`mlx5_hca_init_step()`・`bfm_cm_conn_step()` など)には、記述の `states` で状態遷移図を付ける
  (書き方は `desc/README.md`)。状態の enum や遷移を変えたら直すこと(検査は行き先の名前だけ)。
- アセンブラの関数は `.globl` から拾い、宣言と説明は `port/x86/bfm_x86.h` の宣言と直前のコメントから取る
  (`port/x86/bfm_x86.c` の章の表)。関数ポインタの変数(引数でないもの)は gen.py の `FUNC_PTR_VARS` に足す。

## 実機の試験

手順・結果は `TEST_PLAN.md` の最後の「bfmem どうしの試験」(OptiPlex と Precision の両方の ConnectX-4 Lx を
vfio-pci にして bfmem_test どうし)。OptiPlex の 2 つの PF は同じ IOMMU グループなので、**両方**を vfio-pci にする。
Precision は 1 ポートなら PF0(`0000:b3:00.0`)だけでよい。**2 本目のケーブルも繋がっている**(OptiPlex `01:00.0` ↔
Precision `b3:00.1`、ポート 1 は 192.168.102.11 / .21)ので、2 ポートで試すときは Precision の PF1(グループ 3)も vfio-pci にする
(その前に VM・VF が PF1 を使っていないことを確かめる)。終わったら mlx5_core に戻す。
両方で同じ `run` を同時に動かす(`setsid nohup … < /dev/null &` で後ろに置き、ログを待つ)。片方向の速さは受ける側に `-q`。
ホストへの入り方は `kvcache_cmp/CLAUDE.md` と同じ(`ganesha_pnfs/tools/r.sh`)。

## このプロジェクトで踏んだ落とし穴

次の 4 つ(近隣表・CA GUID・librdmacm・受け側の機械)は、IB CM で Linux の相手(`bfm_peer`)と繋いでいたころのもの。
今の bfmem どうしの手順では起きないが、Linux の RoCE の相手を作るときの参考に残す。

- **Linux の相手には、bfmem の MAC を近隣表に固定で書く**(`ip neigh replace … nud permanent`)。bfmem が掛け側でも要る。
  Linux の ib_cm は REP を送るときに近隣表で MAC を引き、bfmem は ARP に答えないので STALE のまま REP が出ない。
- **CA GUID を MAC だけから作ると、立ち上げ直した後に REJ reason 10(stale connection)で断られ続けた。**
  FW は QPN を同じ順に配り直すので、(GUID, QPN) が前の試みの残りと重なる。`bfm_init()` ごとに乱数を混ぜている。
- **ConnectX-4 Lx には署名オフロード(能力の `sho`)が無い。** T10-DIF の `BFM_DIF_HW`(UMR・BSF・PSV)は ConnectX-4(100G、FW 12)で試した。
  作りは Linux の mlx5_ib の署名 MR(`wr.c` の `set_sig_umr_wr()` など)に合わせてある。
- **署名つき MKey を手元にする RDMA の長さは、ワイヤ側のバイト数**(ワイヤに PI があれば k × 520)。HW はこの長さから包みの数を
  決める。Linux の `rdma_rw_ctx_signature_init()` に倣って「データ + 両側に PI があれば PI」にしていたら、write INSERT
  (メモリ側 512 → ワイヤ側 520)で各面の最後の包みが出ず、相手のその 488 バイトが古いまま残った(エラーにはならない)。
  後の read CHECK が、その面の最後のブロック(SIG_ERR の位置 64999 = 125 ブロック目の終わり)の guard の誤りになって見つかった。
- **4 バイトの atomic(拡張 atomic)の元の値は、CQE でも中継バッファでもビッグエンディアン**(8 バイトの中継バッファは
  ホスト順なのに)。相手のメモリはどちらもホスト順。`-S` で試さないと気付かない。
- **CQE に入って返る atomic の元の値はビッグエンディアン**(HCA のホスト順の設定は、メモリへ書かせる値にしか効かない)。
  最初はホスト順として読んで `[4]` が NG になった。`-S`(scatter to CQE なし)と比べて切り分けた。
- **librdmacm: `rdma_destroy_id()` はその id のイベントを全部 ack してから。** `bfm_peer` が切断のイベントの中で
  destroy して止まり、次の接続要求が `rdma resource show cm_id` に CONNECT のまま溜まった(bfmem から見ると
  REP が来ない / REJ 10)。相手のプロセスが生きているかだけでなく、cm_id の状態も見ること。
- **遅延を比べるときは、受け側の機械をそろえる。** 「Linux どうし」と「Linux → bfmem」で受け側の機械が違い
  (Precision と OptiPlex)、機械の差を bfmem の遅さと読みかけた。比べるのは同じ機械の上で交互に流した値。
- **相手からの read / atomic は受け側の CPU の C-state で約 300ns 変わる**(write は変わらない)。受け側が待ちで
  眠ると、NIC のメモリ読み出しが待たされる。測るときは `g_bfm_cpu_awake` の状態(`-C`)を書き添える。
- **試験で server を立ち上げ直すときは、前の bfmem_test が消えるまで待つ。** 止めるのに約 2 秒かかり、その間に次を
  立ち上げると VFIO のグループが空いておらず「ポート層の初期化に失敗」する(相手は REP を待って「接続できない」になる)。
  `pkill` の後に `while pgrep -x bfmem_test; do sleep 0.2; done` を入れる。
- **r.sh で相手に常駐させるプロセスは `setsid nohup … < /dev/null &` でも ssh が返らないことがある。**
  呼び出しを `timeout` で包み、残ったプロセスは `pgrep -ax` で確かめる。`timeout` で切った ssh の先のプロセスは
  生き残る(段階 4 の前に止めたつもりの `bfm_peer -c` が残り、後から接続してきた)。

- **FW のページ要求に答えている間(`MANAGE_PAGES` を 1 つずつ出す)に来た次の要求を受け流すと、FW は出し直さない。**
  待たない形にした最初の版で、Precision の FW に渡すページが 7,841 → 5,680 に減った。答えている間に来た要求は
  最後のものを覚えておき、答え終えてから答える(`mlx5_eq_poll()`)。直すと前と同じ 7,841(その後 FW は 2,161 の返却を申し出る)。

- **ConnectX-4(Lx でないもの、FW 12)は、QP1 に来た包みの中身が 256 バイト(MAD の大きさ)でないと、何も数えずに捨てる。**
  CX-4 Lx(FW 14)は捨てないので、64 バイトのメッセージのまま動いていた。vport の `rx_ib_uc` は数えるのに、QP1 の CQE も
  Q カウンタも Q_Key の違反も 0 で、QP の設定(Linux と同じ値にした)・GID・P_Key・流れの表をいくら直しても変わらなかった。
  切り分けは、受け側を Linux にして `ib_mad_recv_done()` を bpftrace で数え、中身を 256 バイトにしたら受けたこと。
  MAD の見出しは要らない。今は `GSI_WIRE_BYTES`(256)に 0 で詰めて送り、受信の枠は 512。
  包みは RoCE を止めた相手(devlink の `enable_roce` を false)なら netdev に上がるので、tcpdump で捕らえて ICRC まで確かめられる。
  なお Linux の mlx5_core のコマンドの並びと中身は、bpftrace の `kprobe:cmd_exec` で捕らえられる(`buf()` は 64 バイトずつ)。
- **NVIDIA が配る FW の .bin はフラッシュ全体の像で、そのまま MCC / MCDA で渡すと FW が受けない**(ConnectX-4 Lx で
  .bin 16MB、部品の上限 7MB)。渡すのは mstflint の `FwExtract4MBImage(img, true)` と同じ部分(ITOC の相対番地の部分の
  終わりまで。先頭 16 バイトの印と device_data の ITOC の欄は 0xFF)。ボードごとの情報(MAC・GUID・VPD)を渡さないためでもある。
  FW の更新を試すときは、まず確かめるだけ(`-A` なし)で。取り消した直後は mlx5_core の立ち上げに約 46 秒かかった。
- **書いた FW を動かすにはカードのリセットが要る。** `bfm_fw_reset()`(MFRL の level 3 → 全部のポートを止める →
  上流のポートでリンクを切って繋ぎ直す → 設定空間を戻す)で、ホストを再起動せずに切り替わる(`TEST_PLAN.md`)。
  14.29.1016 は MCAM に MFRL を載せていないので、Linux の `devlink … fw_activate` は断られる(MFRL そのものは使える)。
- **リセットで設定空間が初期値に戻る**(BAR が 0、Max Payload Size が 128)。Linux の VFIO は BAR・MPS・ベンダ ID を
  仮想化していて、VFIO を通して読み書きしても装置の本当の値は見えず・戻らない。リセットの前後は sysfs の config
  (`bfm_port_pci_hw_*`)で読み書きする。**試すときはカードの 2 つの PF を両方 vfio-pci にする**(片方を mlx5_core に
  残すと、それもリセットされる)。
  **Precision の ConnectX は 2026-11-14 から FW 14.32.1912**(OptiPlex は 14.32.1900)。
- **ConnectX-4(100G)の MT2007K11205 は Gen3 x16 で使えない**(上の 8 レーンの受信が弱い)。x16 のスロットでは Precision は
  再起動を繰り返し、OptiPlex ではカードが見えない。x8 のスロットか、OptiPlex の PEG を 0x224(LTSSMC)で x8 に制限して使う
  (仕様書の付録 A。揮発性なので起動のたびに要る)。2026-11-28 からこのカードは OptiPlex、もう 1 枚(MT1850K00581)は
  Precision の SLOT4(`0000:17:00.x`、Gen3 x16)。上に書いた `b3:00.x` は前の配置のアドレス。

## vfio_nvme から引き継ぐ落とし穴

- **BAR0 は sysfs の `resource0` から張る。** VFIO の fd から張ると PAT が BAR 全体を UC で持ち、
  WC が黙って UC- に格下げされる(BlueFlame が効かないだけで何も壊れないので気付きにくい)。
  WC のページは「その mmap の前 / そのページ / 後」に張り直してから差し込む。
- **同じカードの 2 ポートの間では RoCE がワイヤに出ない**(宛先の GID か MAC が自装置のもの)。別の機械と試す。
- **RST2INIT で rre / rwe / rae を入れると ConnectX-4 の FW は BAD_PARAM。** 権限は RTR2RTS で入れる。
  log_rra_max は INIT2RTR で入れる(RTR2RTS では保持されない)。
- **scatter to CQE(cs_req)の QP に通知なしの read を出すと LOCAL_QP_OP で QP が落ちる。** read / atomic は全部通知を求める。
- **FW のページ要求は、1 回の読み取りの最後の要求にだけ答える**(全部に答えると与えすぎる)。
- **TEARDOWN_HCA の後に FW へコマンドを出さない**(MANAGE_PAGES・DISABLE_HCA が返らないことがある)。
- 番号 0 は有効な番号(CQ など)。作ったかどうかは旗で持つ。
- Linux の rdma_cm の相手は、受けた REQ の宛先 IP を経路で確かめる。相手に bfmem 側の IP への経路が要る。
  掛け側にするときは、bfmem が ARP に答えないので相手の近隣表に MAC を書く。
