"""組み込み関数 -> SILK 命令の対応表。
name: (命令, 引数個数, 結果を取る返り値番号 or None, 結果の型)
引数はすべて「RAMアドレス」として渡される(= SILK の標準ルール)。
"""
INTRINSICS = {
    # 画面
    'print': ('PRINT', 1, None, 'void'),
    'puts': ('PRINT', 1, None, 'void'),     # print の別名 (PRINT は元々1行出力)
    'clear': ('CLEAR', 0, None, 'void'),
    # 制御
    'wait': ('WAIT', 1, None, 'void'),
    'exit': ('EXIT', 0, None, 'void'),
    'error': ('ERROR', 0, None, 'void'),
    'prog': ('PROG', 1, None, 'void'),
    # 文字列
    'cat': ('CAT', 2, 2, 'str'),
    'strlen': ('LEN', 1, 2, 'int'),
    'substr': ('SUBSTR', 2, 2, 'str'),      # 1起点(SILK仕様のまま)
    'nsplit': ('NSPLIT', 2, 2, 'str'),      # nsplit(n, str)
    'rand': ('RAND', 2, 2, 'int'),
    # ファイル/ディレクトリ
    'mkdir': ('MKDIR', 2, None, 'void'),
    'mkf': ('MKF', 2, None, 'void'),
    'cd': ('CD', 1, None, 'void'),
    'rm': ('RM', 1, None, 'void'),
    'wfile': ('WFILE', 2, None, 'void'),
    'append': ('APPEND', 2, None, 'void'),
    'lines': ('LFILE', 1, 2, 'int'),        # 行数
    'readfile': ('LFILE', 1, 3, 'str'),     # 中身(data/ndata/n 形式)
    'lscount': ('LS', 1, 2, 'int'),
    'ls': ('LS', 1, 3, 'str'),
    'pwd': ('PWD', 0, 2, 'str'),
    # 時刻
    'hour': ('H', 0, 2, 'int'), 'minute': ('M', 0, 2, 'int'), 'second': ('S', 0, 2, 'int'),
    'month': ('MO', 0, 2, 'int'), 'day': ('D', 0, 2, 'int'), 'year': ('Y', 0, 2, 'int'),
    # プログラム引数 (HIKI)
    'arg': ('HIKI', 1, 2, 'str'),
}
# 特別扱い: input(var[, endkey, line]) / asm("生の命令行") / printf(fmt, ...) / abs min max strcmp


# silk-ext1: requires the additional SILK OS opcodes documented in
# SILK_EXT1_OS_SPEC.md. Arguments are RAM-cell addresses, as in Arc1.
EXT_INTRINSICS = {
    # process ABI
    'silk_get_argc': ('ARGC', 0, 2, 'val'),
    'silk_get_argv': ('ARGV', 0, 2, ('ptr', ('ptr', 'val', ()), ())),
    # terminal
    'getchar': ('TGETC', 3, None, 'void'),
    'putchar': ('TPUTC', 1, 2, 'val'),
    'kbhit': ('TKEYHIT', 0, 2, 'val'),
    'silk_terminal_raw': ('TTYMODE', 1, 2, 'val'),
    'silk_terminal_size': ('TGETSZ', 2, 2, 'val'),
    'silk_terminal_resized': ('TRESIZED', 0, 2, 'val'),
    # file descriptors / POSIX-like byte I/O
    'read': ('SYSREAD', 3, 2, 'val'),
    'write': ('SYSWRITE', 3, 2, 'val'),
    'open': ('SYSOPEN', (2, 3), 2, 'val'),
    'close': ('SYSCLOSE', 1, 2, 'val'),
    'lseek': ('SYSSEEK', 3, 2, 'val'),
    'ftruncate': ('SYSFTRUNC', 2, 2, 'val'),
    'fseek': ('SYSFSEEK', 3, 2, 'val'),
    'ftell': ('SYSFTELL', 1, 2, 'val'),
    'isatty': ('SYSISTTY', 1, 2, 'val'),
    'fopen': ('SYSFOPEN', 2, 2, ('ptr', 'val', ())),
    'fclose': ('SYSCLOSE', 1, 2, 'val'),
    'fread': ('SYSFREAD', 4, 2, 'val'),
    'fwrite': ('SYSFWRITE', 4, 2, 'val'),
    'getline': ('SYSGETLINE', 3, 2, 'val'),
    # dynamic heap. Allocation starts after the compiler static-map marker and argv.
    # The OS allocator must not use errno cell 65535 or map-header cell 1048600.
    # malloc/calloc/realloc/free are expanded by the compiler (HALLOC/HCALLOC/HFREE with a
    # 1-cell size header + shared runtime routines); see codegen.call_heap.
    # NUL-terminated C byte strings / memory
    'strlen': ('CSTRLEN', 1, 2, 'val'),
    'strcmp': ('CSTRCMP', 2, 2, 'val'),
    'strstr': ('CSTRSTR', 2, 2, ('ptr', 'val', ())),
    'strchr': ('CSTRCHR', 2, 2, ('ptr', 'val', ())),
    'memcpy': ('MEMCPY', 3, 2, ('ptr', 'val', ())),
    'memmove': ('MEMMOVE', 3, 2, ('ptr', 'val', ())),
    'memset': ('MEMSET', 3, 2, ('ptr', 'val', ())),
    'memcmp': ('MEMCMP', 3, 2, 'val'),
    # POSIX terminal, clock and error reporting.
    'tcgetattr': ('TTYGET', 2, 2, 'val'),
    'tcsetattr': ('TTYSET', 3, 2, 'val'),
    'ioctl': ('TTYIOCTL', 3, 2, 'val'),
    'strerror': ('CSTRERR', 1, 2, ('ptr', 'val', ())),
    'perror': ('CPERROR', 1, None, 'void'),
}
