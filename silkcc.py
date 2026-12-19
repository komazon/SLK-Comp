#!/usr/bin/env python3
"""silkcc - ANSI C90 構文拡張 -> SILK Arc1 コンパイラ

使い方:
    python silkcc.py input.c -o output.silk [--map] [--ram N]
"""
import argparse
import os
import sys

COMPILER_HOME = os.path.dirname(os.path.abspath(__file__))
ENV_HOME = os.environ.get('SILK_C_COMP_HOME', '').strip() or COMPILER_HOME
DEFAULT_INCLUDE = os.path.join(ENV_HOME, 'include')

from silkc import compile_c, CompileError
from silkc.codegen import RAM_MAX, RAM_EXT_MAX


def main():
    ap = argparse.ArgumentParser(description='ANSI C90 syntax -> SILK Arc1 compiler')
    ap.add_argument('--version', action='version', version='silkcc 0.2.0 (SILK OS / ANSI C90)')
    ap.add_argument('input')
    ap.add_argument('-o', '--output', help='出力ファイル(省略時は標準出力)')
    ap.add_argument('--map', action='store_true', help='RAMマップを stderr に出す')
    ap.add_argument('--target', choices=['arc1', 'silk-ext1', 'silk-os', 'snowleo'], default='snowleo',
                    help='出力先OS ABI (arc1=従来 / silk-ext1=拡張RAM・端末・ファイル・heap API / snowleo=Snowleo_Kernel.sb3 の数値コード命令)')
    ap.add_argument('--ram', type=int, default=None, metavar='N',
                    help='静的RAM容量 (arc1既定10240 / silk-ext1既定1048600（65535はerrno、最終セルはマップヘッダ） / snowleo既定1024（末尾2セルはerrno・マップヘッダ）)')
    ap.add_argument('-I', dest='include', action='append', default=[], metavar='DIR',
                    help='#include "x" の追加検索ディレクトリ(複数可)')
    ap.add_argument('--dispatch', choices=['binary', 'linear'], default='binary',
                        help='動的添字の配列書き込みの展開方式(既定: binary=速い / linear=行数が少ない)')
    a = ap.parse_args()
    include_dirs = [DEFAULT_INCLUDE] + a.include
    try:
        with open(a.input, encoding='utf-8') as f:
            text, gen = compile_c(f.read(), a.dispatch, a.ram, include_dirs,
                                 os.path.dirname(os.path.abspath(a.input)), target=a.target)
    except CompileError as e:
        print(f'error: {e}', file=sys.stderr)
        return 1

    # コンパイラ側で最終アセンブリに「/n」が残らないことを検証しています。

    if a.output:
        with open(a.output, 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
    else:
        sys.stdout.write(text)

    if a.target in ('silk-os', 'snowleo'):
        log_path = a.output + '.log' if a.output else None
        if log_path:
            with open(log_path, 'w', encoding='utf-8', newline='\n') as f:
                f.write('\n'.join(f'[{a.target}] ' + x for x in gen.notes) + ('\n' if gen.notes else ''))
        for note in gen.notes:
            print(f'[{a.target}] ' + note, file=sys.stderr)
    n = text.count('\n')
    print(f'ok: {n} 行 / RAM使用 {gen.nperm}/{gen.ram_size} (target={a.target})', file=sys.stderr)

    if a.map:
        print(gen.memory_map(), file=sys.stderr)

    return 0


if __name__ == '__main__':
    sys.exit(main())
