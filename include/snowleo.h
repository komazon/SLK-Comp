/* snowleo.h — (非推奨) Snowleo Kernel 向け文字色マクロ
 *
 * 専用ヘッダは不要です。標準Cの <stdio.h> だけで、ANSI エスケープ("\033[31m" など)を
 * 書けば \#RRGGBB| に自動変換されます。このヘッダは互換性のために残しています。
 *
 *
 * Snowleo Kernel の文字表示は、文字列中の \#RRGGBB| を描画せず、
 * それ以降の文字を RRGGBB の色で表示します。
 *   printf("%s", ...) ではなく、書式文字列そのものに入れてください。
 *   printf(SL_RED "error" SL_WHITE " ok\n");
 *   printf("\#008080|teal\n");          ← 直接書いても同じ
 */
#ifndef SNOWLEO_H
#define SNOWLEO_H

#define SL_BLACK   "\#000000|"
#define SL_RED     "\#ff0000|"
#define SL_GREEN   "\#00ff48|"
#define SL_BLUE    "\#0400ff|"
#define SL_YELLOW  "\#ffff00|"
#define SL_CYAN    "\#00ffff|"
#define SL_MAGENTA "\#ff00ff|"
#define SL_WHITE   "\#ffffff|"
#define SL_TEAL    "\#008080|"

#endif
