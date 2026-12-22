import os
import re

FILES = ['']          # ファイルID -> ファイル名(0 は入力ファイル本体)
_SHIFT = 20           # 行番号 = (ファイルID << 20) | 行


def reset_files():
    del FILES[1:]


def fmt_line(line):
    fid, ln = line >> _SHIFT, line & ((1 << _SHIFT) - 1)
    return f'line {ln}' if fid == 0 else f'{FILES[fid]} line {ln}'


class CompileError(Exception):
    def __init__(self, msg, line=0):
        self.msg, self.line = msg, line
        super().__init__(f"{fmt_line(line)}: {msg}" if line else msg)


TOKEN_RE = re.compile(r'''
    (?P<ws>[ \t\r\n]+)
  | (?P<lc>//[^\n]*)
  | (?P<bc>/\*.*?\*/)
  | (?P<num>
        (?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[eE][+-]?[0-9]+[fFlL]?
      | (?:[0-9]+\.[0-9]*|\.[0-9]+)[fFlL]?
      | 0[xX][0-9A-Fa-f]+(?:[uU](?:ll|LL|l|L)?|(?:ll|LL|l|L)[uU]?)?
      | 0[bB][01]+(?:[uU](?:ll|LL|l|L)?|(?:ll|LL|l|L)[uU]?)?
      | 0[0-7]*(?:[uU](?:ll|LL|l|L)?|(?:ll|LL|l|L)[uU]?)?
      | [1-9][0-9]*(?:[uU](?:ll|LL|l|L)?|(?:ll|LL|l|L)[uU]?)?
    )
  | (?P<id>[A-Za-z_][A-Za-z_0-9]*)
  | (?P<str>\"(?:\\.|[^\"\\\n])*\")
  | (?P<chr>'(?:\\.|[^'\\\n])+')
  | (?P<op><<=|>>=|\.\.\.|->|\+\+|--|\+=|-=|\*=|/=|%=|&=|\|=|\^=|<<|>>|==|!=|<=|>=|&&|\|\||\#\#|[-+*/%<>=!&(){}\[\];,.:?~^|\#])
''', re.X | re.S)

# C90 のエスケープ列。文字列中の改行はコード生成時に実行時構築される。
_SIMPLE_ESC = {
    'a': '\\a', 'b': '\\b', 'f': '\\f', 'n': '/n', 'r': '\\r',
    't': '\t', 'v': '\\v', '\\': '\\', "'": "'", '\"': '\"', '?': '?',
}
_CHAR_ESC = {
    'a': 7, 'b': 8, 'f': 12, 'n': 10, 'r': 13, 't': 9, 'v': 11,
    '\\': 92, "'": 39, '\"': 34, '?': 63,
}


def unescape(body, line, character=False):
    """C の文字/文字列エスケープを解釈する。文字定数はSILK互換の文字列値。"""
    out, i = [], 0
    while i < len(body):
        c = body[i]
        if c != '\\':
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= len(body):
            raise CompileError('末尾に不完全なエスケープがあります', line)
        e = body[i]
        if e in _CHAR_ESC:
            value = _CHAR_ESC[e]
            out.append(chr(value) if character else _SIMPLE_ESC[e])
            i += 1
        elif e == 'e':
            # \e は ESC(27)。ANSIエスケープシーケンス用の GNU 拡張
            out.append(chr(27))
            i += 1
        elif e == '#' and not character:
            # Snowleo Kernel の文字表示は \#RRGGBB| を描画せず、以降の文字をその色にする。
            # 文字列リテラル中の "\#008080|" を、そのまま バックスラッシュ + # として扱う
            out.append('\\#')
            i += 1
        elif e in '01234567':
            j = i
            while j < min(i + 3, len(body)) and body[j] in '01234567':
                j += 1
            value = int(body[i:j], 8) & 0xFF
            out.append(chr(value) if character else ('/n' if value == 10 else ('' if value == 0 else chr(value))))
            i = j
        elif e == 'x':
            j = i + 1
            while j < len(body) and body[j] in '0123456789abcdefABCDEF':
                j += 1
            if j == i + 1:
                raise CompileError('\\\\x の後に16進数字が必要です', line)
            value = int(body[i + 1:j], 16) & 0xFF
            out.append(chr(value) if character else ('/n' if value == 10 else ('' if value == 0 else chr(value))))
            i = j
        else:
            raise CompileError(f'未対応のエスケープ \\\\{e}', line)
    return ''.join(out)


def normalize_number(text, line=0):
    """C90 数値定数を10進表記へ正規化する。"""
    raw = text
    # Hexadecimal integer digits include ``e`` (for example 0xae), which is
    # not a decimal exponent marker. C90 has no hexadecimal floating syntax.
    is_hex_integer = raw.lower().startswith(('0x', '0b'))
    is_float = not is_hex_integer and ('.' in raw or 'e' in raw.lower())
    if is_float:
        raw = re.sub(r'[fFlL]$', '', raw)
        try:
            value = format(float(raw), '.15g')
            return value if ('.' in value or 'e' in value.lower()) else value + '.0'
        except ValueError:
            raise CompileError(f'浮動小数点定数が不正です: {text}', line)
    raw = re.sub(r'[uUlL]+$', '', raw)
    try:
        if raw.lower().startswith('0x'):
            return str(int(raw, 16))
        if raw.lower().startswith('0b'):
            return str(int(raw, 2))
        if len(raw) > 1 and raw.startswith('0'):
            return str(int(raw, 8))
        return str(int(raw, 10))
    except ValueError:
        raise CompileError(f'整数定数が不正です: {text}', line)


# 文字列/文字リテラルを維持したままCコメントを除去する。
COMMENT_RE = re.compile(r'''("(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')|//[^\n]*|/\*.*?\*/''', re.S)

def strip_gnu_attributes(src):
    """Remove GNU __attribute__((...)) annotations outside literals."""
    literal_re = re.compile(r'''(\"(?:\\\\.|[^\"\\\\])*\"|'(?:\\\\.|[^'\\\\])*')''', re.S)

    def remove_from_code(code):
        out, pos = [], 0
        start_re = re.compile(r'\b__attribute__\s*\(')
        while True:
            match = start_re.search(code, pos)
            if not match:
                out.append(code[pos:])
                break
            out.append(code[pos:match.start()])
            depth, i = 1, match.end()
            while i < len(code) and depth:
                if code[i] == '(':
                    depth += 1
                elif code[i] == ')':
                    depth -= 1
                i += 1
            if depth:
                # Leave malformed text intact so the lexer reports it.
                out.append(code[match.start():])
                break
            removed = code[match.start():i]
            out.append(''.join('\n' if c == '\n' else ' ' for c in removed))
            pos = i
        return ''.join(out)

    parts = literal_re.split(src)
    for i in range(0, len(parts), 2):
        parts[i] = remove_from_code(parts[i])
    return ''.join(parts)


def strip_comments(src):
    def rep(m):
        return m.group(1) if m.group(1) else '\n' * m.group().count('\n')
    src = COMMENT_RE.sub(rep, src)
    return strip_gnu_attributes(src)


def lex(text, line):
    """1行ぶんの字句解析(マクロ展開なし)。eof は付けない。"""
    toks, pos = [], 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise CompileError(f'未対応の文字 {text[pos]!r}', line)
        kind, t = m.lastgroup, m.group()
        pos = m.end()
        if kind in ('ws', 'lc', 'bc'):
            continue
        if kind == 'str':
            toks.append(('str', unescape(t[1:-1], line, False), line))
        elif kind == 'chr':
            value = unescape(t[1:-1], line, True)
            if not value:
                raise CompileError('空の文字定数は使えません', line)
            # 複数文字定数は処理系定義。SILKでは文字列値として扱う。
            toks.append(('chr', value, line))
        elif kind == 'num':
            toks.append(('num', normalize_number(t, line), line))
        else:
            toks.append((kind, t, line))
    return toks


def read_source(path):
    with open(path, 'rb') as f:
        raw = f.read()
    for enc in ('utf-8-sig', 'cp932'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode('utf-8', 'replace')


class Preprocessor:
    """#include "x" / #define(オブジェクト形式・関数形式) / #undef /
    #if #ifdef #ifndef #elif #else #endif / #pragma once に対応。
    <...> のインクルードは無視(標準関数は組み込み)。"""

    def __init__(self, include_dirs=(), base_dir=None):
        self.macros = {
            'NULL': ('obj', [('num', '0', 0)]),
            'EOF': ('obj', [('num', '-1', 0)]),
            'EXIT_SUCCESS': ('obj', [('num', '0', 0)]),
            'EXIT_FAILURE': ('obj', [('num', '1', 0)]),
            'CHAR_BIT': ('obj', [('num', '8', 0)]),
            'INT_MAX': ('obj', [('num', '2147483647', 0)]),
            'INT_MIN': ('obj', [('num', '-2147483648', 0)]),
            'UINT_MAX': ('obj', [('num', '4294967295', 0)]),
            'UINT32_MAX': ('obj', [('num', '4294967295', 0)]),
            'UINT32_MIN': ('obj', [('num', '0', 0)]),
            'SIZE_MAX': ('obj', [('num', '4294967295', 0)]),
            'LONG_MAX': ('obj', [('num', '2147483647', 0)]),
            'LONG_MIN': ('obj', [('num', '-2147483648', 0)]),
            'ULONG_MAX': ('obj', [('num', '4294967295', 0)]),
            'RAND_MAX': ('obj', [('num', '2147483647', 0)]),
            # silk-ext1 process / POSIX compatibility constants. Angle-bracket
            # system headers are not expanded by this compiler, so provide the
            # stable ABI constants here.
            'STDIN_FILENO': ('obj', [('num', '0', 0)]),
            'STDOUT_FILENO': ('obj', [('num', '1', 0)]),
            'STDERR_FILENO': ('obj', [('num', '2', 0)]),
            'stdin': ('obj', [('num', '0', 0)]),
            'stdout': ('obj', [('num', '1', 0)]),
            'stderr': ('obj', [('num', '2', 0)]),
            'O_RDONLY': ('obj', [('num', '0', 0)]),
            'O_WRONLY': ('obj', [('num', '1', 0)]),
            'O_RDWR': ('obj', [('num', '2', 0)]),
            'O_CREAT': ('obj', [('num', '64', 0)]),
            'O_EXCL': ('obj', [('num', '128', 0)]),
            'O_TRUNC': ('obj', [('num', '512', 0)]),
            'O_APPEND': ('obj', [('num', '1024', 0)]),
            'SEEK_SET': ('obj', [('num', '0', 0)]),
            'SEEK_CUR': ('obj', [('num', '1', 0)]),
            'SEEK_END': ('obj', [('num', '2', 0)]),
            'ENOENT': ('obj', [('num', '2', 0)]),
            'EINTR': ('obj', [('num', '4', 0)]),
            'EIO': ('obj', [('num', '5', 0)]),
            'ENOMEM': ('obj', [('num', '12', 0)]),
            'EINVAL': ('obj', [('num', '22', 0)]),
            'ENOTTY': ('obj', [('num', '25', 0)]),
            'TIOCGWINSZ': ('obj', [('num', '21523', 0)]),
            'VMIN': ('obj', [('num', '6', 0)]),
            'VTIME': ('obj', [('num', '5', 0)]),
            'BRKINT': ('obj', [('num', '2', 0)]),
            'ICRNL': ('obj', [('num', '256', 0)]),
            'INPCK': ('obj', [('num', '16', 0)]),
            'ISTRIP': ('obj', [('num', '32', 0)]),
            'IXON': ('obj', [('num', '1024', 0)]),
            'OPOST': ('obj', [('num', '1', 0)]),
            'CS8': ('obj', [('num', '48', 0)]),
            'ECHO': ('obj', [('num', '8', 0)]),
            'ICANON': ('obj', [('num', '2', 0)]),
            'IEXTEN': ('obj', [('num', '32768', 0)]),
            'ISIG': ('obj', [('num', '1', 0)]),
            'TCSAFLUSH': ('obj', [('num', '2', 0)]),
            'SIGWINCH': ('obj', [('num', '28', 0)]),
            'SIGINT': ('obj', [('num', '2', 0)]),
            'SIGTERM': ('obj', [('num', '15', 0)]),
        }   # 名前 -> ('obj', toks) | ('fn', params, toks)
        self.include_dirs = list(include_dirs)
        self.base_dir = base_dir or os.getcwd()
        self.out, self.pending = [], []
        self.once = set()

    # ---- ファイル / 行
    def run_file(self, src, fid, dirname, depth=0):
        if depth > 16:
            raise CompileError('#include が深すぎます(循環?)')
        lines = strip_comments(src).split('\n')
        i, stack = 0, []

        def active():
            return stack[-1][2] if stack else True

        while i < len(lines):
            line = (fid << _SHIFT) | (i + 1)
            text = lines[i]
            i += 1
            while text.rstrip().endswith('\\') and i < len(lines):   # 行継続
                text = text.rstrip()[:-1] + ' ' + lines[i]
                i += 1
            s = text.strip()
            if not s.startswith('#'):
                if active():
                    self.pending.extend(lex(text, line))
                continue
            self.flush()
            m = re.match(r'#\s*(\w+)\s*(.*)$', s)
            if not m:
                continue
            d, rest = m.group(1), m.group(2)
            if d in ('if', 'ifdef', 'ifndef'):
                parent = active()
                if not parent:
                    c = False
                elif d == 'if':
                    c = self.eval_if(rest, line)
                else:
                    c = (rest.split()[0] in self.macros) == (d == 'ifdef') if rest.split() else False
                stack.append([parent, c, parent and c])
            elif d == 'elif':
                if not stack:
                    raise CompileError('対応する #if がない #elif です', line)
                top = stack[-1]
                c = (not top[1]) and top[0] and self.eval_if(rest, line)
                top[1] = top[1] or c
                top[2] = top[0] and c
            elif d == 'else':
                if not stack:
                    raise CompileError('対応する #if がない #else です', line)
                top = stack[-1]
                top[2] = top[0] and not top[1]
                top[1] = True
            elif d == 'endif':
                if not stack:
                    raise CompileError('対応する #if がない #endif です', line)
                stack.pop()
            elif not active():
                continue
            elif d == 'define':
                self.define(rest, line)
            elif d == 'undef':
                self.macros.pop(rest.strip(), None)
            elif d == 'include':
                self.include(rest, line, dirname, depth)
            elif d == 'error':
                raise CompileError(f'#error {rest}', line)
            elif d == 'pragma' and rest.strip() == 'once':
                self.once.add(self.cur_path(fid))
        if stack:
            raise CompileError('#endif が足りません', (fid << _SHIFT) | len(lines))
        self.flush()

    def cur_path(self, fid):
        return FILES[fid] if fid else '<main>'

    def flush(self):
        if self.pending:
            self.out.extend(self.expand(self.pending))
            self.pending = []

    # ---- ディレクティブ
    def define(self, rest, line):
        m = re.match(r'(\w+)(\(([^)]*)\))?(?:\s+(.*))?$', rest.strip())
        if not m:
            raise CompileError('#define の書式が不正です', line)
        name, body = m.group(1), lex(m.group(4) or '', line)
        if m.group(2) is None:
            self.macros[name] = ('obj', body)
        else:
            params = [p.strip() for p in m.group(3).split(',')] if m.group(3).strip() else []
            self.macros[name] = ('fn', params, body)

    def include(self, rest, line, dirname, depth):
        m = re.match(r'"([^"]+)"|<([^>]+)>', rest.strip())
        if not m:
            raise CompileError('#include の書式が不正です', line)
        name = m.group(1) or m.group(2)
        dirs = ([dirname] if m.group(1) else []) + self.include_dirs
        for d in dirs:
            p = os.path.normpath(os.path.join(d, name))
            if os.path.isfile(p):
                break
        else:
            if m.group(2):
                return                      # <stdio.h> など: 無視
            raise CompileError(f'インクルードファイルが見つかりません: {name}', line)
        if p in self.once:
            return
        FILES.append(p)
        self.run_file(read_source(p), len(FILES) - 1, os.path.dirname(p), depth + 1)

    def eval_if(self, expr, line):
        e = re.sub(r'defined\s*\(\s*(\w+)\s*\)|defined\s+(\w+)',
                   lambda m: '1' if (m.group(1) or m.group(2)) in self.macros else '0', expr)
        parts = []
        for k, v, _ in self.expand(lex(e, line)):
            if k == 'num' and '.' not in v:
                parts.append(v.lstrip('0') or '0')
            elif k == 'id':
                parts.append('0')
            elif k == 'op' and v in ('&&', '||', '!', '/', '+', '-', '*', '%', '<', '>',
                                     '<=', '>=', '==', '!=', '(', ')', '~', '&', '|', '^', '<<', '>>'):
                parts.append({'&&': ' and ', '||': ' or ', '!': ' not ', '/': '//'}.get(v, v))
            else:
                raise CompileError('#if の式が不正です', line)
        try:
            return bool(eval(' '.join(parts) or '0', {'__builtins__': {}}, {}))
        except Exception:
            raise CompileError('#if の式が不正です', line)

    # ---- マクロ展開
    def expand(self, toks, active=frozenset()):
        out, i = [], 0
        while i < len(toks):
            t = toks[i]
            # Standard predefined macros are evaluated at the expansion site.
            # In particular, these commonly occur inside function-like macro
            # replacement lists (for example Doom's Z_ChangeTag).
            if t[0] == 'id' and t[1] in ('__FILE__', '__LINE__'):
                fid = t[2] >> _SHIFT
                if t[1] == '__LINE__':
                    out.append(('num', str(t[2] & ((1 << _SHIFT) - 1)), t[2]))
                else:
                    filename = FILES[fid] if fid else self.base_dir
                    out.append(('str', filename.replace('\\', '/'), t[2]))
                i += 1
                continue
            m = self.macros.get(t[1]) if t[0] == 'id' and t[1] not in active else None
            if m is None:
                out.append(t)
                i += 1
            elif m[0] == 'obj':
                body = [(k, v, t[2]) for k, v, _ in m[1]]
                out.extend(self.expand(body, active | {t[1]}))
                i += 1
            elif i + 1 < len(toks) and toks[i + 1][0] == 'op' and toks[i + 1][1] == '(':
                args, i = self.collect_args(toks, i + 1, t)
                params = m[1]
                if len(params) == 0 and args == [[]]:
                    args = []
                if len(args) != len(params):
                    raise CompileError(f'マクロ {t[1]} の引数は {len(params)} 個です', t[2])
                raw = args
                expanded = [self.expand(a, active) for a in args]
                repl = m[2]
                sub, j = [], 0
                while j < len(repl):
                    bt = repl[j]
                    # Stringification: # parameter. Whitespace is represented by
                    # the token separators and normalized to one space.
                    if bt[0] == 'op' and bt[1] == '#' and j + 1 < len(repl):
                        nxt = repl[j + 1]
                        if nxt[0] == 'id' and nxt[1] in params:
                            ai = params.index(nxt[1])
                            spelling = ' '.join(tok[1] for tok in raw[ai])
                            spelling = spelling.replace('\\', '\\\\').replace('"', '\\"')
                            sub.append(('str', spelling, t[2]))
                            j += 2
                            continue
                    if bt[0] == 'id' and bt[1] in params:
                        ai = params.index(bt[1])
                        paste_left = j > 0 and repl[j - 1][0] == 'op' and repl[j - 1][1] == '##'
                        paste_right = j + 1 < len(repl) and repl[j + 1][0] == 'op' and repl[j + 1][1] == '##'
                        sub.extend(raw[ai] if (paste_left or paste_right) else expanded[ai])
                    elif bt[0] == 'op' and bt[1] == '##':
                        if not sub or j + 1 >= len(repl):
                            raise CompileError('## の左右にトークンが必要です', t[2])
                        # The right operand is appended on the next iteration;
                        # joining is performed after substitution.
                        sub.append(('##', '##', t[2]))
                    else:
                        sub.append(bt)
                    j += 1
                # Resolve token-pasting markers after parameter substitution.
                pasted, j = [], 0
                while j < len(sub):
                    tok = sub[j]
                    if tok[0] == '##':
                        if not pasted or j + 1 >= len(sub):
                            raise CompileError('## の左右にトークンが必要です', t[2])
                        rhs = sub[j + 1]
                        joined = pasted.pop()[1] + rhs[1]
                        joined_tokens = lex(joined, t[2])
                        if len(joined_tokens) != 1:
                            raise CompileError(f'## の結果が1つのトークンになりません: {joined}', t[2])
                        pasted.append(joined_tokens[0])
                        j += 2
                    else:
                        pasted.append(tok)
                        j += 1
                sub = [(k, v, t[2]) for k, v, _ in pasted]
                out.extend(self.expand(sub, active | {t[1]}))
            else:
                out.append(t)           # 関数形式マクロ名だけで呼び出しではない
                i += 1
        return out

    def collect_args(self, toks, i, name_tok):
        """toks[i] は '('。(引数トークン列のリスト, ')' の次の位置) を返す。"""
        depth, args, cur = 0, [], []
        while i < len(toks):
            k, v, _ = t = toks[i]
            i += 1
            if k == 'op' and v == '(':
                depth += 1
                if depth > 1:
                    cur.append(t)
            elif k == 'op' and v == ')':
                depth -= 1
                if depth == 0:
                    args.append(cur)
                    return args, i
                cur.append(t)
            elif k == 'op' and v == ',' and depth == 1:
                args.append(cur)
                cur = []
            else:
                cur.append(t)
        raise CompileError(f'マクロ {name_tok[1]} の呼び出しが閉じていません', name_tok[2])


def tokenize(src, include_dirs=(), base_dir=None):
    reset_files()
    pp = Preprocessor(include_dirs, base_dir)
    pp.run_file(src, 0, pp.base_dir)
    last = pp.out[-1][2] if pp.out else 1
    return pp.out + [('eof', '', last)]
