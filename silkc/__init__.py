"""silkc - ANSI C90 syntax extensions -> SILK Arc1 compiler"""
from .lexer import CompileError
from .parser import parse
from .codegen import Codegen, RAM_MAX, RAM_EXT_MAX, RAM_SNOWLEO


def compile_c(source: str, dispatch: str = 'binary', ram_size=None,
              include_dirs=(), base_dir=None, target='arc1'):
    """C source -> (SILK Arc1 program text, Codegen)

    ram_size: RAM容量。arc1既定10240、silk-ext1既定1048600（最終セルはマップヘッダ）。
    target: 'arc1' (legacy) / 'silk-ext1' (extended runtime ABI)。
    include_dirs / base_dir: #include "x" の検索先(base_dir は入力ファイルのあるディレクトリ)
    """
    if ram_size is None:
        ram_size = (RAM_SNOWLEO if target == 'snowleo' else
                    RAM_EXT_MAX if target in ('silk-ext1', 'silk-os') else RAM_MAX)
    gen = Codegen(parse(source, include_dirs, base_dir, native_char=(target in ('silk-ext1', 'silk-os', 'snowleo'))),
                  dispatch, ram_size, target=target)
    return gen.compile(), gen
