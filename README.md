# silkcc — ANSI C90 構文コンパイラ for SILK OS(バイブコーディング)

SILK Arc1 向けの既存ターゲットを維持しつつ、POSIX風の端末・ファイルAPIとCのポインタ/メモリモデルを扱う新しい `silk-ext1` ターゲットを追加したコンパイラです。

> **重要:** `silk-ext1` はコンパイラ側のABI実装と参照VMです。既存の SILK OS 26.4.5 に新命令が自動追加されるわけではありません。実機で実行するには、`SILK_EXT1_OS_SPEC.md` の命令とプロセス機能をSILK OS本体へ実装する必要があります。

## ビルド・実行

従来 Arc1:

```sh
python silkcc.py examples/fizzbuzz.c -o fizzbuzz.silk
python tools/silk_vm.py fizzbuzz.silk
```

拡張 ABI:

```sh
python silkcc.py examples/kilo.c --target silk-ext1 -I include -o kilo.silk --map
python -m unittest discover -s tests -v
```

- `--target arc1`: 既存SILK OS向け。既定RAM 10,240セル。
- `--target silk-ext1`: 拡張OS向け。RAM既定1,048,600セル。静的領域は1..1,048,599（65,535を除く）へ自動割り当て。
- `--ram N`: RAMマッピング上限。`silk-ext1` の既定は1,048,600（65,535は `errno`、1,048,600は静的終端マーカー）。
- `--map`: RAM割り当てを標準エラーへ出力。
- `-I DIR`: `#include "..."` の検索先。
- `--dispatch binary|linear`: 動的配列書き込みの展開方法。

## 拡張ABIで追加した内容

- `char*` は文字列オブジェクトではなくRAMアドレス。`char[N]` は連続したバイトセル配列。
- `main(int argc, char **argv)` と `ARGC` / `ARGV`。引数領域とヒープ開始位置はコンパイラが出すRAM終端マーカーから決定。
- 動的ポインタ書き込みは既存の `RAMIK p"v"`（`RAM[RAM[p]] = RAM[v]`）。`RAMSET` は使いません。
- 再帰・再入可能な関数呼び出しでは、関数ごとの保存セル表を作り、`HALLOC` / `HFREE` とRAM操作で自動変数を退避・復元します。呼び出し元バッファ、グローバル、ヒープ、`static` ローカルは復元対象外です。
- `static` ローカル変数のプログラム寿命と一度だけの初期化。
- `malloc` → `HALLOC`、`calloc` → `HCALLOC`、`free` → `HFREE`、`realloc` → コンパイラ内蔵ルーチン。確保ブロック先頭1セルにサイズを記録するため `RAMKANRI`/`RAMSET`/`HREALLOC` は使いません。
- `OURAI` / `INPUT` は `RAM[RAM[引数1]]` への間接書き込み。コンパイラは書き込み先アドレスを値に持つ定数セルを自動生成して引数1に渡す。
- `getchar()` は3引数 `TGETC destPtrCell unusedCell lineCell` へ対応。入力文字を指定RAMセルへ1文字だけ書き込む。
- `fgetc/getc/fputc/putc/fgets/fputs` は `SYSFREAD/SYSFWRITE` へ展開し、`fgets` は改行を保持してNUL終端する。
- `scanf/fscanf()` は入力1行を最大255バイト読み、`CSSCANF` へ渡す。行末まで読み進めるため、変換で使わない行の残りは読み捨てる。
- `memcpy/memmove/memset/memcmp` と `strlen/strcmp/strstr/strchr`。
- `strcpy/strncpy/strcat/strncat/strncmp` は `RAMOK` / `RAMIK` を使う文字列走査ループへ展開。
- `strnlen` は上限付きRAM文字列走査、`atoi/atol` は符号・先頭空白対応の10進数走査へ展開（範囲外変換はターゲット幅を完全再現しません）。
- `atoi/atol` は符号・先頭空白を含む10進数走査へ展開（範囲外変換はターゲット幅を完全再現しません）。
- ファイルディスクリプタ、`open/read/write/lseek/ftruncate/close`、`FILE*`、`fopen/fclose/fgetc/fputc/fgets/fputs/fread/fwrite/getline`。
- `printf/scanf/fprintf/fscanf/snprintf/vsnprintf/sscanf` 用の書式命令と可変長引数テーブル。
- `<ctype.h>` 関数、`time`、`errno`、`strerror`、`perror`。
- Raw端末、`termios`、`ioctl(TIOCGWINSZ)`、キー入力。
- `signal()` と `atexit()` の関数ラベル登録・コールバック復帰ABI。

新命令の引数形式、RAMマップ、構造体配置、errno、ファイル・端末・コールバックの動作要件は **[SILK_EXT1_OS_SPEC.md](SILK_EXT1_OS_SPEC.md)** を参照してください。

## Kiloコンパイル確認

付属の `examples/kilo.c` は、次のコマンドで全体をコンパイルできることを確認しています。生成済みの `examples/kilo.silk` も同梱しています。

```sh
python silkcc.py examples/kilo.c --target silk-ext1 -I include -o kilo.silk --map
```

更新版では23,861行、静的RAM終端5,567でコンパイルできることを確認しました。生成された `.silk` には `RAMI 1048600"5540"` が入り、OSの `HALLOC` / `ARGV` はこの値の次から動的領域を使います。生成された `.silk` に `/n` が含まれないことも検査しています。

**ただし、これはSILK OS実機でのKiloの起動・編集・保存を確認した結果ではありません。** 端末ドライバ、シグナル、ファイルシステム、ヒープ、プロセスRAMなどをOS側へ導入する前は実行できません。`tools/silk_vm.py` は命令動作の単体確認用参照VMであり、実機OSの代替ではありません。参照VMは `atexit` の動作確認をしますが、実端末からの非同期シグナル配送は再現しません。回帰テストは64件です（現状、`silk-ext1` の参照VMに関する3件が未解決。`silk-os` の既存テストと今回追加したグローバル起動テストは通過）。

## アセンブリ内の `/n` 禁止

生成の最終段階で `/n` が含まれていないか検査し、見つかった場合は `.silk` の出力を拒否します。C文字列内の `\n` は、起動時の `CAT` により `/` と `n` の2要素から実行時に構築します。`asm()` による直接混入も拒否します。

## C90について

このプロジェクトはANSI C90の構文を広く扱いますが、ISO C90の完全準拠処理系ではありません。型指定子の組み合わせ検査と、旧形式の関数定義（識別子リストと後続の仮引数宣言）に対応しています。Kiloとの互換性のため `long long` はC90外の拡張として受理します。`long`/`int`/`short` のビット幅、浮動小数点精度、構造体のアラインメント、未定義動作、標準ライブラリ全関数、ホストABIまで完全一致するわけではありません。特に `sizeof` はターゲットRAMセル単位です。拡張ABIのポインタ/文字配列はSILKセルのモデルに従います。

Linux向けELF実行ファイルをSILK OSで直接起動する機能はありません。Linux用Cソースの移植を目指す場合は、`silk-ext1` ABIへコンパイルし、そのABIの端末・ファイル・プロセス命令を持つランタイムを用意する必要があります。一般的なC/POSIXソースの全機能がすでに実装済みという意味ではなく、未対応APIは順次追加します。

`typedef void name;` と `typedef void (*callback)(...);` 形式を解析できます。関数ポインタ typedef は1セルのポインタ型として保持しますが、関数ポインタ経由の呼び出しは未対応です。


## 実機SILK OS向けの実験ターゲット (`silk-os`)

`python silkcc.py kilo.c --target silk-os -I include -o kilo.silk` で、SILK OS 26.x の命令と `基礎` に追加した `CPUTC` を使うアセンブリを出力します。未対応命令は `PLUS zero zero` に置き換え、`kilo.silk.log` に命令名と件数を記録します。生成アセンブリに `/n` が残る場合はコンパイルエラーになります。

**注意:** このターゲットは実験的な移植先です。`putchar` は `基礎` の `CPUTC` でASCII可視文字と改行を出力します。`scanf` は空白と `%d` / `%u` の入力に限ります。ファイルI/O、書式指定の多く、シグナル等は未対応または限定的で、未対応命令はログに記録されます。Kiloや一般的なLinux向けプログラムの実行互換性は完成していません。

`silk-os` では `include/silk_os.h` に追加の端末APIを定義しています。`PENDOT(rgb,x,y)` は中央原点の座標へ1ピクセルを描画し、`TVSIZE()` は横幅480、`TVHEIGHT()` は高さ360を返します。カラー値は数値 `0xRRGGBB`、または直接指定した `"#RRGGBB"` 文字列リテラルを使えます。`readfile(path)` は `LFILE` によるファイル全体のテキスト読み込みに使えます。POSIX `fopen/getline` やファイル記述子の読み書き、ANSI C標準ライブラリ全体は未対応です。

`include/silk_gui.h` はこの描画・入力APIを使う小さなGUI補助ヘッダーです。5x7文字描画、塗りつぶし矩形、ウィンドウ、ボタン、キーボード行入力を提供します。`examples/win31_demo.c` は画面描画後に名前とメニュー番号を入力する例です。1ドットずつ描画するため広い領域の再描画は遅く、マウス操作、複数ウィンドウ管理、ANSI Cの完全実装を提供するものではありません。

```sh
python silkcc.py examples/win31_demo.c --target silk-os -I include -o win31_demo.silk
```

コマンド移植の最初の段階として、[examples/silk_shell.c](examples/silk_shell.c) にC製コマンドループを追加しました。`help`、`echo`、`clear`、`about`、`pwd`、`ls`、`cd`、`mkdir`、`touch`、`rm`、`cat`、`cp`、`run`、`exit`、`shutdown` を扱い、ファイル操作は既存のSILK命令を呼び出します。`run program.silk` は `PROG` で指定したプログラムを起動します。`PROG`は実行状態を初期化するため、起動元シェルのRAM状態へ戻る用途には使えません。コンパイルは次の通りです。

```sh
python silkcc.py examples/silk_shell.c --target silk-os -o silk_shell.silk
```

`examples/neologin.c` はC版ログイン、`examples/kuminote.c` はC製の行エディタです。エディタは行単位の追加・置換・削除、全置換、保存を扱います。NeoLoginのアカウントは `/etc/users.db` に `username|password|role/n` の形式で置く前提で、複数レコードは同じ形式で続けます。ログイン成功時に `/etc/session.db` へ `username|role/n` を保存し、Cシェルはセッションが空ならログインへ戻します。`/n` はSILK OS上の改行区切りです。

```sh
python silkcc.py examples/neologin.c --target silk-os -o neologin.silk
python silkcc.py examples/silk_shell.c --target silk-os -o silk_shell.silk
python silkcc.py examples/kuminote.c --target silk-os -o kuminote.silk
```

これらのCプログラムはまだSB3の起動処理へ接続していません。アカウントファイルの作成・既存アカウント移行と、起動時に `neologin.silk` を呼ぶ設定は別途必要です。`import`はSB3に残し、`.tod`実行は廃止対象です。KumiNoteは現状、画面全体を使うnano風キー操作ではなく、SILK OSの行入力を使うエディタです。ファイル権限のC側チェックも未実装です。

## Makefileからのコンパイル

`silkcc make`でコンパイルできます。起動用CMDが`NAME=VALUE`形式の設定を読み、GNU makeを介さずに現在の作業フォルダーにある`.c`ファイルを1つコンパイルします。既定は`kilo.c`を`silk-os`向けに`kilo.silk`へ出力します。`CMakeLists.txt`はCMake設定ファイルなので`SOURCE`には指定できません。

```sh
silkcc make
silkcc make SOURCE=examples/fizzbuzz.c TARGET=arc1 OUTPUT=fizzbuzz.silk
silkcc make SOURCE=kilo.c TARGET=silk-ext1 OUTPUT=kilo-ext1.silk
```

`PYTHON`、`SOURCE`、`TARGET`、`OUTPUT`、`INCLUDE_DIRS`を上書きできます。Makefileはコード生成のみを行い、テストや生成物の削除は実行しません。

## Snowleo Kernel 向けターゲット (`snowleo`)

`Snowleo_Kernel_1.sb3` の `基礎` ブロックに合わせた数値コード命令を出力します(sb3は改変しません)。`--target` 省略時の既定です。

```sh
python silkcc.py prog.c --target snowleo -o prog.silk            # 既定RAM 1024
python silkcc.py prog.c --target snowleo --ram 4096 -o prog.silk # 大きいプログラム
python tools/snowleo_vm.py prog.silk                             # sb3 挙動再現VMで確認
python -m unittest tests.test_snowleo -v
```

命令対応・sb3 の仕様差の吸収・補完方法・制限は [SILK_SNOWLEO_ISA.md](SILK_SNOWLEO_ISA.md) を参照してください。

### 文字色 (標準Cの ANSI エスケープ)

専用ヘッダは不要です。`<stdio.h>` の `printf` / `puts` / `fprintf` に、標準的な ANSI エスケープを書くと、
コンパイラが Snowleo Kernel の文字色コード `\#RRGGBB|` に変換します。

```c
#include <stdio.h>
printf("\033[31mエラー\033[0m 通常\n");        /* \x1b や \e でも可 */
printf("\033[38;2;0;128;128mteal\033[39m\n");  /* 24bit 色 */
```

- 文字色: `30-37` `90-97` `38;5;n`(256色) `38;2;r;g;b`、`39`(既定色=白) → `\#RRGGBB|`
- 背景色: `40-47` `100-107` `48;5;n` `48;2;r;g;b`、`49`(既定=黒) → `\#RRGGBB¥` (終端は U+00A5 の `¥`)
- 反転 `7` / 解除 `27`: 文字色と背景色を入れ替えた2つのコードにします(文字列内で状態を追跡。文字列の先頭は既定色と仮定)。
- `0`(リセット): `\#ffffff|\#000000¥`。
- 画面消去 `\033[2J` は `CLEAR` 命令(`clear()` も同じ)、カーソル位置 `\033[行;列H`(`f` も可、省略時は 1;1)は `51 行 列` 命令になります。
  `51` は行と列を RAM の値ではなく**即値**で受け取るため、`printf("\033[%d;%dH", r, c)` のように実行時に決まる位置は変換できません(文字列リテラルに書いた位置のみ)。
- 取り除くもの: 太字・下線など、カーネルが表現できない指定と、上記以外のカーソル移動。
- 実行時に組み立てた文字列(`%s` の中身、`putchar(27)` など)の ESC は変換しません。
- カーネルの文字色コードを直接書く場合は `"\#008080|text"` です(`\#` は バックスラッシュ+`#` として扱います)。
- `include/snowleo.h` の `SL_RED` などは互換のために残していますが、非推奨です。

### 関数呼び出し・再帰・文字列出力 (snowleo)

- 関数の引数・戻り値・再帰が動作します(退避ブロックを後入れ先出しの連結リストで管理)。再帰の深さはヒープ(RAM)の残りで決まります。
- `printf("%s", p)` / `puts(p)` / `print("literal")` は文字列の中身を出力します(文字コード→文字の変換は `SUBSTR` で行い、32~126 以外は出力しません)。

### 新しい Snowleo_Kernel*.sb3 が届いたとき

```sh
python tools/check_kernel.py Snowleo_Kernel_xxxx.sb3          # 前提の確認と、前回の版との比較
python tools/check_kernel.py Snowleo_Kernel_xxxx.sb3 --save   # 確認後、この版を新しい基準にする
```

`基礎` ブロックの命令ごとの定義を比べ、追加・削除・変更された命令コード、`JMP`/`JT` のラベル検索、
`DEKAI` の返り値、`RAM[1]` のキー入力スクリプトなど、コンパイラが前提にしている点を確認します。
終了コードは 0=変更なし、1=命令の変更あり、2=コンパイラの前提が崩れている、です。

