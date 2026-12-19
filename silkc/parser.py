from .lexer import CompileError, tokenize
from .tydefs import StructDef, Field, esize, is_struct

BASE_WORDS = {'int', 'float', 'double', 'long', 'short', 'char', 'string', 'void',
              'bool', 'unsigned', 'signed'}
QUALS = {'const', 'static', 'volatile', 'register', 'extern', 'auto'}
TYPE_WORDS = BASE_WORDS | QUALS
KEYWORDS = (TYPE_WORDS - {'string'}) | {'if', 'else', 'while', 'do', 'for', 'break', 'continue', 'return',
                         'struct', 'union', 'enum', 'typedef', 'switch', 'case', 'default',
                         'goto', 'sizeof'}
LVALUES = ('var', 'index', 'member', 'deref')


class Func:
    def __init__(self, name, ret, params, body, line, variadic=False):
        self.name, self.ret, self.params, self.body, self.line = name, ret, params, body, line
        self.variadic = bool(variadic)


class Program:
    def __init__(self):
        self.funcs = {}
        self.globals = []   # decl ノードのリスト
        self.enums = {}


class Parser:
    def __init__(self, toks, native_char=False):
        self.toks, self.i = toks, 0
        self.native_char = bool(native_char)
        self.structs, self.typedefs, self.enums = {}, {}, {}
        # System-header typedefs are intentionally provided as opaque scalar
        # aliases.  Angle-bracket headers are not parsed because their host
        # declarations cannot be executed by the SILK runtime, but common
        # C/POSIX type names must still be accepted in user declarations.
        self.typedefs.update({
            name: 'val' for name in (
                'size_t', 'ssize_t', 'ptrdiff_t', 'time_t', 'clock_t',
                'off_t', 'fpos_t', 'mode_t', 'pid_t', 'uid_t', 'gid_t',
                'dev_t', 'ino_t', 'nlink_t', 'blksize_t', 'blkcnt_t',
                'suseconds_t', 'useconds_t', 'wchar_t', 'sig_atomic_t',
                'int8_t', 'uint8_t', 'int16_t', 'uint16_t',
                'int32_t', 'uint32_t', 'int64_t', 'uint64_t',
                'intptr_t', 'uintptr_t', 'va_list', 'FILE'
            )
        })
        # The compiler intentionally skips host <termios.h>/<sys/ioctl.h>.
        # Provide just enough opaque field layout to parse common POSIX source;
        # these layouts are NOT the host ABI and do not implement terminal I/O.
        termios = StructDef('termios')
        for field_name in ('c_iflag', 'c_oflag', 'c_cflag', 'c_lflag'):
            termios.add(Field(field_name, 'val', []), 0)
        termios.add(Field('c_cc', 'val', [32]), 0)
        termios.complete = True
        self.structs[('struct', 'termios')] = termios
        winsize = StructDef('winsize')
        for field_name in ('ws_row', 'ws_col', 'ws_xpixel', 'ws_ypixel'):
            winsize.add(Field(field_name, 'val', []), 0)
        winsize.complete = True
        self.structs[('struct', 'winsize')] = winsize
        # Opaque POSIX time structs used by projects whose system headers are
        # skipped by the preprocessor. These layouts only preserve field names
        # for parsing; they do not claim a host ABI or provide gettimeofday.
        timeval = StructDef('timeval')
        timeval.add(Field('tv_sec', 'val', []), 0)
        timeval.add(Field('tv_usec', 'val', []), 0)
        timeval.complete = True
        self.structs[('struct', 'timeval')] = timeval
        timezone = StructDef('timezone')
        timezone.add(Field('tz_minuteswest', 'val', []), 0)
        timezone.add(Field('tz_dsttime', 'val', []), 0)
        timezone.complete = True
        self.structs[('struct', 'timezone')] = timezone
        self.anon = 0
        self.last_ptr, self.last_char, self.last_base = 0, False, 'val'
        self.last_qualifiers = set()
        self.last_variadic = False

    # ---- token helpers
    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        if t[0] != 'eof':
            self.i += 1
        return t

    def is_op(self, v, k=0):
        t = self.peek(k)
        return t[0] == 'op' and t[1] == v

    def accept(self, v):
        if self.is_op(v):
            self.next()
            return True
        return False

    def expect(self, v):
        if not self.accept(v):
            t = self.peek()
            raise CompileError(f"'{v}' が必要ですが {t[1] or 'EOF'!r} があります", t[2])

    def ident(self):
        t = self.next()
        if t[0] != 'id' or t[1] in KEYWORDS:
            raise CompileError(f'識別子が必要です: {t[1]!r}', t[2])
        return t[1]

    def is_type(self):
        t = self.peek()
        if t[0] == 'id' and t[1] == 'string':
            nxt = self.peek(1)
            # `string` is an extension type name, but unlike C keywords it is
            # also a legal object identifier (for example `string++`).
            return (nxt[0] == 'id' and nxt[1] not in KEYWORDS) or self.is_op('*', 1)
        return t[0] == 'id' and (t[1] in TYPE_WORDS or t[1] in ('struct', 'union', 'enum')
                                 or t[1] in self.typedefs)

    def parse_type(self):
        """型指定子を読む。スカラは 'val'/'str'/'bool'/'void'、構造体は ('struct', StructDef)。
        ポインタ数は self.last_ptr、素の char かどうかは self.last_char に残す。"""
        words, base = [], None
        explicit_base = False
        while self.peek()[0] == 'id':
            w, line = self.peek()[1], self.peek()[2]
            # `string` is a SILK extension type spelling, not a C90 keyword.
            # Accept it as a type at the start of a declaration while still
            # allowing ordinary identifiers such as `char *string`.
            if w == 'string' and (words or base is not None):
                break
            plain = base is None and not any(x in BASE_WORDS for x in words)
            if w in TYPE_WORDS:
                words.append(self.next()[1])
            elif w == 'struct' and plain:
                self.next()
                base = self.struct_spec(line, False)
                explicit_base = True
            elif w == 'union' and plain:
                self.next()
                base = self.struct_spec(line, True)
                explicit_base = True
            elif w == 'enum' and plain:
                self.next()
                self.enum_spec(line)
                base = 'val'
                explicit_base = True
            elif w in self.typedefs and plain:
                self.next()
                base = self.typedefs[w]
                explicit_base = True
            else:
                break
        if base is None and not words:
            raise CompileError('型名が必要です', self.peek()[2])
        builtin = [w for w in words if w in BASE_WORDS]
        repeated = next((w for w in words if words.count(w) > 1
                         and not (w == 'long' and words.count(w) == 2)), None)
        if repeated is not None:
            raise CompileError(f'型指定子 {repeated} が重複しています', line)
        storage = set(words) & {'static', 'extern', 'register', 'auto'}
        if len(storage) > 1:
            raise CompileError('記憶域クラス指定子は同時に1つだけ指定できます', line)
        if explicit_base and builtin:
            raise CompileError('構造体/列挙型/typedef名と組み込み型指定子は併用できません', line)
        if not explicit_base and builtin:
            cats = set(builtin)
            signs = cats & {'signed', 'unsigned'}
            if len(signs) > 1:
                raise CompileError('signed と unsigned は同時に指定できません', line)
            integer_words = {'int', 'signed', 'unsigned', 'short', 'long'}
            if 'char' in cats:
                valid = cats <= {'char', 'signed', 'unsigned'}
            elif 'void' in cats or 'bool' in cats or 'string' in cats:
                only = next(x for x in ('void', 'bool', 'string') if x in cats)
                valid = cats == {only}
            elif 'float' in cats:
                valid = cats == {'float'}
            elif 'double' in cats:
                valid = (cats == {'double'} or
                         (cats == {'double', 'long'} and words.count('long') == 1))
            else:
                valid = (cats <= integer_words
                         and words.count('long') <= 2
                         and ('short' not in cats or 'long' not in cats))
            if not valid:
                raise CompileError(f'ANSI Cの型指定子の組み合わせではありません: {" ".join(builtin)}', line)
        elif not explicit_base and not builtin:
            raise CompileError('型指定子がありません', line)
        ptr = 0
        while True:
            if self.accept('*'):
                ptr += 1
            elif self.peek()[0] == 'id' and self.peek()[1] in QUALS:
                self.next()
            else:
                break
        # The legacy string-cell ABI applies only to plain `char`. Signed and
        # unsigned char are integer element types and must retain real arrays.
        ischar = ('char' in words and base is None
                  and not ({'signed', 'unsigned'} & set(words)))
        if base is None:
            if 'void' in words:
                base = 'void'
            elif 'string' in words:
                base = 'str'
            elif 'char' in words:
                base = 'val'
            elif 'bool' in words:
                base = 'bool'
            elif 'float' in words or 'double' in words:
                base = 'float'
            else:
                base = 'val'
        self.last_ptr, self.last_char, self.last_base = ptr, ischar, base
        self.last_qualifiers = set(words) & {'const', 'volatile', 'static', 'extern', 'register', 'auto'}
        if isinstance(base, tuple) and base and base[0] == 'arraytype':
            if ptr:
                raise CompileError('配列 typedef へのポインタ宣言は未対応です', self.peek()[2])
            return base
        return self.apply_ptr(base, ptr, ischar)

    def apply_ptr(self, base, n, ischar):
        """基本型に n 個の * を付けた型。拡張ABIでは char* もRAM上の実ポインタ。"""
        if base == 'void':
            if n == 0:
                return 'void'
            base = 'val'
        elif ischar:
            if n == 0:
                return 'val'            # char は整数値として保持
            if not self.native_char:
                base = 'str'           # 旧ABI: char* は文字列値
                n -= 1
        for _ in range(n):
            base = ('ptr', base, ())
        return base

    def struct_spec(self, line, is_union=False):
        tag = None
        if self.peek()[0] == 'id' and self.peek()[1] not in KEYWORDS:
            tag = self.next()[1]
        if not self.is_op('{'):
            if tag is None:
                raise CompileError('struct のタグ名が必要です', line)
            key = ('union' if is_union else 'struct', tag)
            sd = self.structs.setdefault(key, StructDef(tag, is_union))
            return ('struct', sd)
        if tag is None:
            self.anon += 1
            tag = f'<anon{self.anon}>'
        key = ('union' if is_union else 'struct', tag)
        sd = self.structs.setdefault(key, StructDef(tag, is_union))
        if sd.complete:
            raise CompileError(f"{'union' if is_union else 'struct'} {tag} が二重定義です", line)
        self.next()
        while not self.is_op('}'):
            fline = self.peek()[2]
            if self.peek()[0] == 'eof':
                raise CompileError("'}' が閉じていません", line)
            fty = self.parse_type()
            if self.accept(';'):                # 名前のない入れ子定義(無名構造体メンバ)は未対応
                raise CompileError('メンバ名が必要です', fline)
            ptr, ischar, base = self.last_ptr, self.last_char, self.last_base
            if self.is_op('(') and self.is_op('*', 1):
                d = self.function_pointer_declarator(fty, fline)
                sd.add(Field(d[2], d[1], d[3] or [], d[6]), fline)
                self.expect(';')
                continue
            if fty == 'void':
                raise CompileError('void メンバは作れません', fline)
            while True:
                name = self.ident()
                dims = self.dims()
                if -1 in dims:
                    raise CompileError('メンバ配列のサイズは省略できません', fline)
                dims = self.char_dims(dims, ischar, ptr)
                fty = self.apply_ptr(base, ptr, ischar)
                if is_struct(fty) and not fty[1].complete:
                    raise CompileError(f'不完全型 {"union" if fty[1].is_union else "struct"} {fty[1].tag} のメンバは作れません', fline)
                sd.add(Field(name, fty, dims, 'const' in self.last_qualifiers), fline)
                if self.accept(','):
                    ptr = 0
                    while self.accept('*'):
                        ptr += 1
                    continue
                self.expect(';')
                break
        self.next()
        if not sd.fields:
            raise CompileError('空の構造体/共用体は未対応です', line)
        sd.complete = True
        return ('struct', sd)

    def enum_spec(self, line):
        if self.peek()[0] == 'id' and self.peek()[1] not in KEYWORDS:
            self.next()
        if not self.accept('{'):
            return
        val = 0
        while not self.is_op('}'):
            name = self.ident()
            if self.accept('='):
                val = self.const_int(self.assign())
            self.enums[name] = val
            val += 1
            if not self.accept(','):
                break
        self.expect('}')

    def typedef_decl(self):
        line = self.next()[2]
        ty = self.parse_type()
        ptr, ischar, base = self.last_ptr, self.last_char, self.last_base
        # C90 function-pointer typedef: retain the callback as an opaque
        # one-cell pointer type. The parameter list is parsed for valid syntax;
        # indirect function calls remain a separate code-generation feature.
        if self.accept('('):
            if not self.accept('*'):
                raise CompileError('関数ポインタ typedef は (*name)(...) の形にしてください', line)
            name = self.ident()
            self.expect(')')
            self.expect('(')
            fparams = self.params()
            self.typedefs[name] = ('ptr', ('fn', ty, tuple(p[0] for p in fparams)), ())
            if self.accept(','):
                raise CompileError('関数ポインタ typedef の複数宣言は未対応です', line)
            self.expect(';')
            return
        while True:
            name = self.ident()
            tdims = self.dims()
            if tdims and (any(d <= 0 for d in tdims) or ptr):
                raise CompileError('ポインタを含む配列 typedef は未対応です', line)
            if tdims:
                self.typedefs[name] = ('arraytype', self.apply_ptr(base, ptr, ischar), tuple(self.char_dims(tdims, ischar, ptr)))
            else:
                self.typedefs[name] = self.apply_ptr(base, ptr, ischar)
            if self.accept(','):
                ptr = 0
                while self.accept('*'):
                    ptr += 1
                continue
            self.expect(';')
            return

    # ---- 定数式 / 次元
    def const_int(self, n):
        k = n[0]
        if k == 'var' and n[1] in self.enums:
            return self.enums[n[1]]
        if k == 'num' and '.' not in n[1]:
            return int(n[1])
        if k == 'chr':
            if len(n[1]) == 1:
                return ord(n[1])
            value = 0
            for ch in n[1]:
                value = (value << 8) | ord(ch)
            return value
        if k == 'neg':
            return -self.const_int(n[1])
        if k == 'not':
            return int(not self.const_int(n[1]))
        if k == 'bitnot':
            return ~self.const_int(n[1])
        if k == 'conditional':
            return self.const_int(n[2] if self.const_int(n[1]) else n[3])
        if k == 'bin':
            a, b, op = self.const_int(n[2]), self.const_int(n[3]), n[1]
            if op in '/%' and b == 0:
                raise CompileError('定数式で 0 除算です', n[-1])
            ops = {
                '+': lambda: a + b, '-': lambda: a - b, '*': lambda: a * b,
                '/': lambda: int(a / b), '%': lambda: a - int(a / b) * b,
                '<<': lambda: a << b, '>>': lambda: a >> b,
                '&': lambda: a & b, '|': lambda: a | b, '^': lambda: a ^ b,
                '&&': lambda: int(bool(a) and bool(b)), '||': lambda: int(bool(a) or bool(b)),
                '==': lambda: int(a == b), '!=': lambda: int(a != b),
                '<': lambda: int(a < b), '>': lambda: int(a > b),
                '<=': lambda: int(a <= b), '>=': lambda: int(a >= b),
            }
            if op in ops:
                return ops[op]()
        raise CompileError('配列サイズは整数定数にしてください', n[-1])

    def dims(self):
        ds = []
        while self.accept('['):
            if self.is_op(']'):
                ds.append(-1)
            else:
                ds.append(self.const_int(self.expr()))
            self.expect(']')
        return ds

    def char_dims(self, dims, ischar, ptr):
        """旧ABIではchar配列を文字列セル化。拡張ABIでは通常のRAM配列。"""
        if self.native_char:
            return dims
        return dims[:-1] if (ischar and not ptr and dims) else dims

    # ---- top level
    def program(self):
        prog = Program()
        while self.peek()[0] != 'eof':
            line = self.peek()[2]
            # Accept an empty external declaration (`;;` after a definition),
            # a harmless extension used by some C projects.
            if self.accept(';'):
                continue
            if self.peek()[1] == 'typedef' and self.peek()[0] == 'id':
                self.typedef_decl()
                continue
            # C90 permits an omitted return type on an external function
            # definition; it defaults to int. Do not extend this to objects.
            implicit_int_function = (self.peek()[0] == 'id' and not self.is_type()
                                      and self.is_op('(', 1))
            if implicit_int_function:
                ty = 'val'
                self.last_ptr, self.last_char, self.last_base = 0, False, 'val'
                self.last_qualifiers = set()
            else:
                ty = self.parse_type()
            if self.accept(';'):                  # struct/enum の定義だけの宣言
                continue
            # C90 external function-pointer declarations such as
            # `extern void (*colfunc)(void);`. They describe an external
            # object, not a function definition; keep accepting the header
            # declaration while indirect calls remain unsupported.
            if self.is_op('(') and self.is_op('*', 1):
                d = self.function_pointer_declarator(ty, line)
                self.expect(';')
                if not d[8]:
                    prog.globals.append(d)
                continue
            name = self.ident()
            if self.accept('('):
                if is_struct(ty):
                    raise CompileError('構造体を返す関数は未対応です', line)
                old_style = self._old_style_parameter_list()
                if old_style:
                    params = self.old_style_params()
                else:
                    params = self.params()
                variadic = self.last_variadic
                if self.accept(';'):          # プロトタイプ宣言は読み飛ばす(定義だけあれば足りる)
                    continue
                if name in prog.funcs:
                    raise CompileError(f'関数 {name} が二重定義です', line)
                if old_style:
                    params = self.old_style_param_declarations(params)
                elif any(not pname for _, pname in params):
                    raise CompileError('関数定義では各仮引数に名前が必要です', line)
                body = self.block()
                prog.funcs[name] = Func(name, ty, params, body, line, variadic=variadic)
            else:
                if ty == 'void':
                    raise CompileError('void 変数は作れません', line)
                prog.globals.extend(self.declarators(ty, name, line))
        prog.enums = dict(self.enums)
        return prog

    def _old_style_parameter_list(self):
        """Distinguish a C90 identifier-list declarator from a prototype."""
        if self.is_op(')') or self.is_type():
            return False
        return self.peek()[0] == 'id'

    def old_style_params(self):
        names = []
        self.last_variadic = False
        while True:
            names.append(self.ident())
            if self.accept(','):
                continue
            self.expect(')')
            break
        if len(set(names)) != len(names):
            raise CompileError('旧形式の仮引数名が重複しています', self.peek()[2])
        return [('val', name) for name in names]

    def old_style_param_declarations(self, params):
        """Read the declaration list between a K&R identifier list and its body."""
        declared = {}
        param_names = {name for _, name in params}
        while not self.is_op('{'):
            line = self.peek()[2]
            if self.peek()[0] == 'eof' or not self.is_type():
                raise CompileError('旧形式関数の仮引数宣言か本体が必要です', line)
            ty = self.parse_type()
            if ty == 'void':
                raise CompileError('旧形式関数の仮引数を void 型にはできません', line)
            decls = self.declarators(ty, self.ident(), line)
            for d in decls:
                _, pty, name, dims, init, dline, _, _ = d
                if name not in param_names:
                    raise CompileError(f'{name} は関数の仮引数ではありません', dline)
                if name in declared:
                    raise CompileError(f'仮引数 {name} が二重宣言されています', dline)
                if init is not None:
                    raise CompileError('仮引数宣言に初期化子は指定できません', dline)
                if dims:
                    pty = ('ptr', pty, tuple(dims[1:]))
                declared[name] = pty
        return [(declared.get(name, 'val'), name) for _, name in params]

    def params(self):
        ps = []
        self.last_variadic = False
        if self.accept(')'):
            return ps
        if self.peek()[1] == 'void' and self.is_op(')', 1):
            self.next(); self.next()
            return ps
        while True:
            # C90 variadic function declarations/definitions end with `, ...`.
            # The extra arguments are not representable by SILK's static call
            # convention, so accept the declaration shape while retaining only
            # the explicitly named parameters.
            if self.peek()[0] == 'op' and self.peek()[1] == '...':
                self.next()
                self.last_variadic = True
                self.expect(')')
                return ps
            line = self.peek()[2]
            pty = self.parse_type()
            if pty == 'void':
                raise CompileError('void 引数は使えません', line)
            ptr, ischar = self.last_ptr, self.last_char
            if self.accept('('):
                if not self.accept('*'):
                    raise CompileError('関数ポインタ仮引数は (*name)(...) の形にしてください', line)
                pname = '' if self.is_op(')') else self.ident()
                self.expect(')')
                self.expect('(')
                fparams = self.params()
                pty = ('ptr', ('fn', pty, tuple(p[0] for p in fparams)), ())
            else:
                pname = '' if (self.is_op(',') or self.is_op(')')) else self.ident()   # 名前省略可(プロトタイプ)
            if self.is_op('['):                 # 配列引数は先頭要素へのポインタになる
                ds = self.char_dims(self.dims(), ischar, ptr)
                if ds:
                    if any(d <= 0 for d in ds[1:]):
                        raise CompileError('配列引数の2次元目以降はサイズが必要です', line)
                    pty = ('ptr', pty, tuple(ds[1:]))
            ps.append((pty, pname))
            if self.accept(','):
                continue
            self.expect(')')
            return ps

    def initializer(self, line):
        if not self.is_op('{'):
            return self.assign()
        self.next()
        items = []
        while not self.is_op('}'):
            items.append(self.initializer(line))
            if not self.accept(','):
                break
        self.expect('}')
        return ('initlist', items, line)

    def declarators(self, ty, name, line):
        ptr, ischar, base = self.last_ptr, self.last_char, self.last_base
        qualifiers = set(self.last_qualifiers)
        res = []
        while True:
            if isinstance(base, tuple) and base and base[0] == 'arraytype':
                if ptr:
                    raise CompileError('配列 typedef へのポインタ宣言は未対応です', line)
                ty, inherited_dims = base[1], list(base[2])
            else:
                ty, inherited_dims = self.apply_ptr(base, ptr, ischar), []
            dims = self.dims() + inherited_dims
            init = self.initializer(line) if self.accept('=') else None
            # 拡張ABI: char配列は1バイト相当を1 RAMセルに格納する。
            if self.native_char and ischar and not ptr and dims and init is not None and init[0] == 'str':
                data = list(init[1].encode('utf-8')) + [0]
                if dims[0] == -1:
                    dims[0] = len(data)
                if len(data) > dims[0]:
                    raise CompileError('char配列の初期化文字列が配列サイズを超えています', line)
                init = ('initlist', [('num', str(x), line) for x in data], line)
            # 旧ABI: char a[] = "text" は文字列セルとして扱う。
            elif ischar and not ptr and dims == [-1] and init is not None and init[0] == 'str':
                dims[0] = len(init[1]) + 1
            elif not self.native_char and ischar and not ptr and dims and init is not None and init[0] == 'initlist':
                chars, valid = [], True
                for item in init[1]:
                    if item[0] == 'chr' and len(item[1]) == 1:
                        if item[1] != '\0':
                            chars.append(item[1])
                    elif item[0] == 'num' and item[1] == '0':
                        pass
                    else:
                        valid = False
                        break
                # SILK stores char[N] as a string cell.  In particular the
                # standard C initializer {0} means an empty string here.
                if valid:
                    init = ('str', ''.join(chars), line)
                else:
                    # Numeric char tables (for example keyboard translation
                    # maps) are byte arrays, not strings. Preserve their
                    # outer extent in the legacy ABI too.
                    ischar = False
            dims = self.char_dims(dims, ischar, ptr)
            if dims and dims[0] == -1:
                if init is None or init[0] != 'initlist':
                    # An incomplete array is a valid declaration when it has
                    # external linkage; its size is supplied by a definition.
                    if 'extern' in qualifiers and init is None:
                        res.append(('decl', ty, name, dims, init, line,
                                    'const' in qualifiers, 'static' in qualifiers,
                                    True))
                        if self.accept(','):
                            ptr = 0
                            while self.accept('*'):
                                ptr += 1
                            name = self.ident()
                            continue
                        self.expect(';')
                        return res
                    raise CompileError('サイズ省略の配列には初期化リストが必要です', line)
                inner = 1
                for d in dims[1:]:
                    inner *= d
                inner *= esize(ty)
                if all(it[0] != 'initlist' for it in init[1]) and (len(dims) > 1 or is_struct(ty)):
                    dims[0] = -(-len(init[1]) // inner) if inner else len(init[1])
                else:
                    dims[0] = len(init[1])
            if -1 in dims or any(d <= 0 for d in dims):
                raise CompileError('配列サイズが不正です', line)
            if is_struct(ty) and not ty[1].complete:
                raise CompileError(f'不完全型 struct {ty[1].tag} の変数は作れません', line)
            if not dims and not is_struct(ty) and init is not None and init[0] == 'initlist':
                raise CompileError('初期化リストは配列/構造体にのみ使えます', line)
            res.append(('decl', ty, name, dims or None, init, line,
                        'const' in qualifiers and ptr == 0, 'static' in qualifiers,
                        'extern' in qualifiers))
            if self.accept(','):
                ptr = 0
                while self.accept('*'):
                    ptr += 1
                name = self.ident()
                continue
            self.expect(';')
            return res

    def function_pointer_declarator(self, ret_ty, line):
        """Parse the common C90 `(*name[extent])(parameters)` declarator."""
        qualifiers = set(self.last_qualifiers)
        self.expect('(')
        if not self.accept('*'):
            raise CompileError('関数ポインタ宣言は (*name)(...) の形にしてください', line)
        name = self.ident()
        dims = self.dims()
        self.expect(')')
        self.expect('(')
        fparams = self.params()
        init = self.initializer(line) if self.accept('=') else None
        if dims and dims[0] == -1:
            if init is None or init[0] != 'initlist':
                raise CompileError('サイズ省略の関数ポインタ配列には初期化リストが必要です', line)
            dims[0] = len(init[1])
        if any(d <= 0 for d in dims):
            raise CompileError('関数ポインタ配列のサイズが不正です', line)
        if not dims and init is not None and init[0] == 'initlist':
            raise CompileError('関数ポインタのスカラ初期化に初期化リストは使えません', line)
        fnty = ('ptr', ('fn', ret_ty, tuple(p[0] for p in fparams)), ())
        return ('decl', fnty, name, dims or None, init, line,
                'const' in qualifiers, 'static' in qualifiers,
                'extern' in qualifiers)

    # ---- statements
    def block(self):
        line = self.peek()[2]
        self.expect('{')
        stmts = []
        while not self.is_op('}'):
            if self.peek()[0] == 'eof':
                raise CompileError("'}' が閉じていません", line)
            stmts.append(self.statement())
        self.next()
        return ('block', stmts, line)

    def statement(self):
        t = self.peek()
        line = t[2]
        if self.is_op('{'):
            return self.block()
        if t[0] == 'id':
            w = t[1]
            if w == 'typedef':
                self.typedef_decl()
                return ('empty', line)
            if w == 'case':
                self.next()
                e = self.conditional()
                v = self.const_int(e)
                self.expect(':')
                return ('case', v, self.statement(), line)
            if w == 'default':
                self.next(); self.expect(':')
                return ('default', self.statement(), line)
            if w == 'goto':
                self.next(); name = self.ident(); self.expect(';')
                return ('goto', name, line)
            if self.is_op(':', 1):
                name = self.ident(); self.expect(':')
                return ('label', name, self.statement(), line)
            if self.is_type():
                ty = self.parse_type()
                if self.accept(';'):
                    return ('empty', line)
                # A block-scope function prototype is a declaration, not an
                # object (C90 permits these, including `void f(...);`).
                if (self.peek()[0] == 'id' and self.is_op('(', 1)
                        and not self.is_op('*')):
                    self.next()
                    self.expect('(')
                    self.params()
                    self.expect(';')
                    return ('empty', line)
                if ty == 'void':
                    raise CompileError('void 変数は作れません', line)
                if self.is_op('(') and self.is_op('*', 1):
                    return ('decls', [self.function_pointer_declarator(ty, line)], line)
                return ('decls', self.declarators(ty, self.ident(), line), line)
            if w == 'if':
                self.next(); self.expect('(')
                c = self.expr(); self.expect(')')
                th = self.statement()
                el = None
                if self.peek()[1] == 'else' and self.peek()[0] == 'id':
                    self.next()
                    el = self.statement()
                return ('if', c, th, el, line)
            if w == 'switch':
                self.next(); self.expect('(')
                value = self.expr(); self.expect(')')
                return ('switch', value, self.statement(), line)
            if w == 'while':
                self.next(); self.expect('(')
                c = self.expr(); self.expect(')')
                return ('while', c, self.statement(), line)
            if w == 'do':
                self.next()
                body = self.statement()
                if self.peek()[1] != 'while':
                    raise CompileError("do の後に while が必要です", line)
                self.next(); self.expect('(')
                c = self.expr(); self.expect(')'); self.expect(';')
                return ('dowhile', body, c, line)
            if w == 'for':
                self.next(); self.expect('(')
                if self.accept(';'):
                    init = None
                elif self.is_type():
                    init = self.statement()
                else:
                    init = ('expr', self.expr(), line); self.expect(';')
                cond = None if self.is_op(';') else self.expr()
                self.expect(';')
                step = None if self.is_op(')') else self.expr()
                self.expect(')')
                return ('for', init, cond, step, self.statement(), line)
            if w in ('break', 'continue'):
                self.next(); self.expect(';')
                return (w, line)
            if w == 'return':
                self.next()
                e = None if self.is_op(';') else self.expr()
                self.expect(';')
                return ('return', e, line)
        if self.accept(';'):
            return ('empty', line)
        e = self.expr()
        self.expect(';')
        return ('expr', e, line)

    # ---- expressions (ANSI C precedence / associativity)
    def expr(self):
        left = self.assign()
        while self.accept(','):
            right = self.assign()
            left = ('comma', left, right, left[-1])
        return left

    def assign(self):
        left = self.conditional()
        t = self.peek()
        assignments = ('=', '+=', '-=', '*=', '/=', '%=', '<<=', '>>=', '&=', '^=', '|=')
        if t[0] == 'op' and t[1] in assignments:
            if left[0] not in LVALUES:
                raise CompileError('代入先が左辺値ではありません', t[2])
            self.next()
            rhs = self.assign()
            if t[1] != '=':
                rhs = ('bin', t[1][:-1], left, rhs, t[2])
            return ('assign', left, rhs, t[2])
        return left

    def conditional(self):
        cond = self.binary(0)
        if self.accept('?'):
            yes = self.expr()
            self.expect(':')
            no = self.conditional()
            return ('conditional', cond, yes, no, cond[-1])
        return cond

    LEVELS = [
        ('||',), ('&&',), ('|',), ('^',), ('&',), ('==', '!='),
        ('<', '>', '<=', '>='), ('<<', '>>'), ('+', '-'), ('*', '/', '%')
    ]

    def binary(self, lvl):
        if lvl == len(self.LEVELS):
            return self.unary()
        left = self.binary(lvl + 1)
        while self.peek()[0] == 'op' and self.peek()[1] in self.LEVELS[lvl]:
            t = self.next()
            left = ('bin', t[1], left, self.binary(lvl + 1), t[2])
        return left

    def _looks_like_cast(self):
        if not self.is_op('('):
            return False
        t = self.peek(1)
        return t[0] == 'id' and (t[1] in TYPE_WORDS or t[1] in ('struct', 'union', 'enum')
                                 or t[1] in self.typedefs)

    def _sizeof_type(self, line):
        self.expect('(')
        ty = self.parse_type()
        dims = self.dims()
        self.expect(')')
        return ('sizeof_type', ty, tuple(dims), line)

    def unary(self):
        t = self.peek()
        if t[0] == 'id' and t[1] == 'sizeof':
            self.next()
            if self._looks_like_cast():
                node = self._sizeof_type(t[2])
                return node
            return ('sizeof_expr', self.unary(), t[2])
        if self._looks_like_cast():
            line = self.peek()[2]
            self.expect('(')
            ty = self.parse_type()
            dims = self.dims()
            self.expect(')')
            return ('cast', ty, tuple(dims), self.unary(), line)
        if t[0] == 'op':
            if t[1] == '-':
                self.next()
                e = self.unary()
                if e[0] == 'num':
                    return ('num', e[1][1:] if e[1].startswith('-') else '-' + e[1], t[2])
                return ('neg', e, t[2])
            if t[1] == '+':
                self.next()
                return self.unary()
            if t[1] == '!':
                self.next()
                return ('not', self.unary(), t[2])
            if t[1] == '~':
                self.next()
                return ('bitnot', self.unary(), t[2])
            if t[1] == '*':
                self.next()
                return ('deref', self.unary(), t[2])
            if t[1] == '&':
                self.next()
                return ('addr', self.unary(), t[2])
            if t[1] in ('++', '--'):
                self.next()
                e = self.unary()
                if e[0] not in LVALUES:
                    raise CompileError('++/-- の対象が左辺値ではありません', t[2])
                return ('incdec', e, 1 if t[1] == '++' else -1, False, t[2])
        e = self.postfix(self.primary())
        t = self.peek()
        if t[0] == 'op' and t[1] in ('++', '--'):
            if e[0] not in LVALUES:
                raise CompileError('++/-- の対象が左辺値ではありません', t[2])
            self.next()
            return ('incdec', e, 1 if t[1] == '++' else -1, True, t[2])
        return e

    def postfix(self, e):
        while True:
            t = self.peek()
            if self.is_op('['):
                self.next()
                idx = self.expr()
                self.expect(']')
                e = ('index', e, idx, t[2])
            elif self.is_op('.'):
                self.next()
                e = ('member', e, self.ident(), t[2])
            elif self.is_op('->'):
                self.next()
                e = ('member', ('deref', e, t[2]), self.ident(), t[2])
            elif self.is_op('('):
                self.next()
                args = []
                if not self.accept(')'):
                    while True:
                        args.append(self.assign())
                        if self.accept(','):
                            continue
                        self.expect(')')
                        break
                e = ('callptr', e, args, t[2])
            else:
                return e

    def primary(self):
        t = self.next()
        k, v, line = t
        if k == 'num':
            return ('num', v, line)
        if k == 'str':
            while self.peek()[0] == 'str':
                v += self.next()[1]
            return ('str', v, line)
        if k == 'chr':
            return ('chr', v, line)
        if k == 'op' and v == '(':
            e = self.expr()
            self.expect(')')
            return e
        if k == 'id':
            if v in ('true', 'false'):
                return ('bool', v.upper(), line)
            if v in KEYWORDS:
                raise CompileError(f'式の中でキーワード {v} は使えません', line)
            if self.accept('('):
                args = []
                if not self.accept(')'):
                    while True:
                        args.append(self.assign())
                        if self.accept(','):
                            continue
                        self.expect(')')
                        break
                return ('call', v, args, line)
            return ('var', v, line)
        raise CompileError(f'式が必要です: {v!r}', line)


def parse(source, include_dirs=(), base_dir=None, native_char=False):
    return Parser(tokenize(source, include_dirs, base_dir), native_char=native_char).program()
