"""Snowleo Kernel (Snowleo_Kernel.sb3) バックエンド。

sb3 側の `基礎` ブロックは命令を「名前」ではなく数値コード(1~44)で受け取る。コード46は命令列終了用の制御値。
sb3 は改変しないので、コンパイラが次を行う:

1. 名前付き命令 -> 数値コードへの変換 (KERNEL_OPCODES)
2. sb3 に無い命令を、sb3 にある命令の組み合わせへ展開 (lower)
     HALLOC/HCALLOC/HFREE : RAM上の first-fit ソフトウェアヒープ
     TGETC                 : INPUT (終了キー any)
     TVSIZE : 定数返し
     PENDOT : 命令50(即値のみ)。引数が定数のときだけ対応
     TGETC/TKEYHIT : カーネルが RAM[1] に書き込むキー入力を使用
     RAMKANRI : SB3に同等機能がないためコンパイルエラー
     CPUTC                 : 行バッファ(CAT) + PRINT
3. sb3 の挙動が仕様書と違う命令を、同じ結果になるよう補正
     IF  : sb3 は引数を即値比較する -> JT で RAM 値比較に展開
     D/Y : sb3 は値を返り1に置く     -> OURAI + RAMO で返り2へ移す
     LAB : JMP/JT/JF とも "45名前" の行を探す -> ラベルは 45名前 の1行
"""
import re

from .lexer import CompileError

# sb3 `基礎` ブロックの分岐表 (equals(%1, N)) と一致させること
KERNEL_OPCODES = {
    'RAMIK': 1, 'RAMOK': 2, 'PRINT': 3, 'CLEAR': 4, 'RAMI': 5, 'RAMO': 6,
    'OURAI': 7, 'INPUT': 8, 'JMP': 9, 'IF': 10, 'MKDIR': 11, 'LS': 12,
    'MKF': 13, 'CD': 14, 'LFILE': 15, 'RM': 16, 'WFILE': 17, 'PLUS': 18,
    'MYEPT': 19, 'MTP': 20, 'DIV': 21, 'LAB': 22, 'DEKAI': 23, 'ERROR': 24,
    'EXIT': 25, 'WAIT': 26, 'MOD': 27, 'SUBSTR': 28, 'CAT': 29, 'LEN': 30,
    'APPEND': 31, 'PWD': 32, 'RAND': 33, 'H': 34, 'M': 35, 'S': 36,
    'MO': 37, 'D': 38, 'Y': 39, 'JT': 40, 'JF': 41, 'PROG': 42,
    'NSPLIT': 43, 'HIKI': 44,
    'PENDOT_RAW': 50,   # 色(#RRGGBB)・X・Y を即値で受け取りペンで1点描く
    'CURSOR_RAW': 51,   # 行・その行の何文字目か を即値で受け取り、描画位置を移動する
}

SNOWLEO_RAM_DEFAULT = 1024   # sb3 の ram容量 変数の値

# 32..126 の印字可能ASCII。 " (34) は RAMI の区切り文字なので ' で代用する。
PRINTABLE = ' !\'#$%&\'()*+,-./0123456789:;<=>?@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`abcdefghijklmnopqrstuvwxyz{|}~'


_ANSI_CSI = re.compile(r'\x1b\[([0-9;?]*)([ -/]*)([@-~])')
_ANSI_BASE = ['000000', 'cd0000', '00cd00', 'cdcd00', '0000ee', 'cd00cd', '00cdcd', 'e5e5e5']
_ANSI_BRIGHT = ['7f7f7f', 'ff0000', '00ff00', 'ffff00', '5c5cff', 'ff00ff', '00ffff', 'ffffff']
DEFAULT_TEXT_COLOR = 'ffffff'    # カーネルの CLICOLOR の初期値
DEFAULT_BACK_COLOR = '000000'    # 背景なし(黒)として扱う
CLEAR_MARK = '\ue000'            # 画面消去(ESC[2J)の目印。呼び出し側が CLEAR 命令にする
CURSOR_OPEN, CURSOR_CLOSE = '\ue001', '\ue002'   # カーソル位置(ESC[r;cH)の目印: OPEN 行,列 CLOSE
MARK_RE = re.compile('(' + CLEAR_MARK + '|' + CURSOR_OPEN + r'\d+,\d+' + CURSOR_CLOSE + ')')
BACK_END = '\u00a5'              # 文字背景色 \#RRGGBB¥ の終端(U+00A5)。文字色は \#RRGGBB|


def fg_code(color):
    return '\\#' + color + '|'


def bg_code(color):
    return '\\#' + color + BACK_END


def _xterm256(n):
    if n < 8:
        return _ANSI_BASE[n]
    if n < 16:
        return _ANSI_BRIGHT[n - 8]
    if n < 232:
        n -= 16
        lv = [0, 95, 135, 175, 215, 255]
        return '%02x%02x%02x' % (lv[n // 36], lv[(n // 6) % 6], lv[n % 6])
    g = 8 + (n - 232) * 10
    return '%02x%02x%02x' % (g, g, g)


def parse_mark(mark):
    """MARK_RE に一致した目印を ('clear',) または ('cursor', 行, 列) にする。"""
    if mark == CLEAR_MARK:
        return ('clear',)
    row, col = mark[1:-1].split(',')
    return ('cursor', int(row), int(col))


def ansi_to_snowleo(text):
    """標準Cの ANSI エスケープ(printf("\\033[31m...") など)を Snowleo Kernel の記法に変換する。

    * 文字色 30~37 / 90~97 / 38;5;n / 38;2;r;g;b / 39(既定色)  -> \\#RRGGBB|
    * 背景色 40~47 / 100~107 / 48;5;n / 48;2;r;g;b / 49(既定)   -> \\#RRGGBB\u00a5
    * 反転 7 / 反転解除 27 -> 文字色と背景色を入れ替えた2つのコード (文字列内で状態を追跡する)
    * 0(リセット) -> 既定の文字色(白)と背景色(黒)
    * ESC[2J / ESC[3J (画面消去)、ESC[行;列H / ESC[行;列f (カーソル位置) は目印にし、呼び出し側が
      CLEAR / 51 命令にする。太字などカーネルが表現できない指定は取り除く
    * 実行時に作られる文字列(%s の中身など)の ESC は対象外。状態は文字列の先頭で既定色と仮定する
    """
    if '\x1b' not in text:
        return text
    st = {'fg': DEFAULT_TEXT_COLOR, 'bg': DEFAULT_BACK_COLOR, 'inv': False}

    def seq(match):
        params, final = match.group(1), match.group(3)
        if final == 'J' and params in ('2', '3'):
            return CLEAR_MARK
        if final in ('H', 'f'):
            nums = [int(x) if x.isdigit() else 0 for x in params.split(';')] if params else []
            row = nums[0] if len(nums) > 0 and nums[0] > 0 else 1
            col = nums[1] if len(nums) > 1 and nums[1] > 0 else 1
            return '%s%d,%d%s' % (CURSOR_OPEN, row, col, CURSOR_CLOSE)
        if final != 'm':
            return ''                     # 上記以外のカーソル移動・消去は表現できないので捨てる
        nums = [int(x) if x.isdigit() else 0 for x in (params.split(';') if params else ['0'])]
        t_fg = t_bg = both = False
        i = 0
        while i < len(nums):
            n = nums[i]
            if n == 0:
                st.update(fg=DEFAULT_TEXT_COLOR, bg=DEFAULT_BACK_COLOR, inv=False); both = True
            elif n == 7:
                st['inv'] = True; both = True
            elif n == 27:
                st['inv'] = False; both = True
            elif n == 39:
                st['fg'] = DEFAULT_TEXT_COLOR; t_fg = True
            elif n == 49:
                st['bg'] = DEFAULT_BACK_COLOR; t_bg = True
            elif 30 <= n <= 37:
                st['fg'] = _ANSI_BASE[n - 30]; t_fg = True
            elif 90 <= n <= 97:
                st['fg'] = _ANSI_BRIGHT[n - 90]; t_fg = True
            elif 40 <= n <= 47:
                st['bg'] = _ANSI_BASE[n - 40]; t_bg = True
            elif 100 <= n <= 107:
                st['bg'] = _ANSI_BRIGHT[n - 100]; t_bg = True
            elif n in (38, 48):
                kind = nums[i + 1] if i + 1 < len(nums) else 0
                color = None
                if kind == 5 and i + 2 < len(nums):
                    color = _xterm256(max(0, min(255, nums[i + 2])))
                    i += 2
                elif kind == 2 and i + 4 < len(nums):
                    color = '%02x%02x%02x' % tuple(max(0, min(255, v)) for v in nums[i + 2:i + 5])
                    i += 4
                else:
                    i += 1
                if color:
                    if n == 38:
                        st['fg'] = color; t_fg = True
                    else:
                        st['bg'] = color; t_bg = True
            i += 1
        fg, bg = (st['bg'], st['fg']) if st['inv'] else (st['fg'], st['bg'])
        if both or (st['inv'] and (t_fg or t_bg)):
            return fg_code(fg) + bg_code(bg)
        return (fg_code(fg) if t_fg else '') + (bg_code(bg) if t_bg else '')
    text = _ANSI_CSI.sub(seq, text)
    return text.replace('\x1b', '')


def strip_marks(text):
    return MARK_RE.sub('', text)


class Lowerer:
    def __init__(self, gen):
        self.g = gen
        self.cells = {}
        self.noted = set()

    # ---- helpers
    def cell(self, name):
        if name not in self.cells:
            self.cells[name] = self.g.alloc(1, 'snowleo ' + name, track=False)
        return self.cells[name]

    def note(self, key, text):
        if key not in self.noted:
            self.noted.add(key)
            self.g.notes.append(text)

    def c(self, text):
        return self.g.const(text)

    def ptr(self, addr):
        return self.g.ptr_const(addr)

    def ret_to(self, dst, n):
        return [f'OURAI {self.ptr(dst)} {self.c(str(n))}']

    def call(self, routine, ret_cell):
        lab = self.g.newlabel()
        return [f'RAMI {ret_cell}"{lab}"', f'RAMI {self.cell("scr")}"{routine}"',
                f'JMP {self.cell("scr")}', f'LAB {lab}']

    # ---- instruction expansions
    def lower(self, lines):
        g = self.g
        used = {}
        for line in lines:
            used[line.split(' ', 1)[0]] = True
        self.used = used
        if used.keys() & {'LFILE', 'LS'}:
            self.note('lfile', 'LFILE/LS: Snowleo_Kernel_1.sb3 の返り3は各行の前に /n が付く形式(先頭にも /n)です')
        out = []
        if used.keys() & {'HALLOC', 'HCALLOC', 'HFREE'}:
            # 起動時にヒープ開始位置を RAM[map_cell](静的領域終端)+1 に設定
            out += [f'PLUS {g.map_cell} {self.c("1")}'] + self.ret_to(self.cell('brk'), 2)
            out += [f'RAMO {self.cell("brk")}'] + self.ret_to(self.cell('hb'), 2)
        if used.keys() & {'CPUTC', 'TGETC', 'CCHR'}:
            out += [f'RAMI {self.cell("tbl")}"{PRINTABLE}"']
        if used.keys() & {'TGETC', 'TKEYHIT'}:
            out += [f'RAMI {self.cell("kpb")}""', f'RAMI {self.cell("kpi")}"1"', f'RAMI {self.cell("krel")}"0"']
        if 'CPUTC' in used:
            out += [f'RAMI {self.cell("lb")}""']
        for line in lines:
            out += self.lower_one(line)
        routines = self.routines()
        if routines:
            out += routines
        # Snowleo_Kernel_1.sb3 の DEKAI は TRUE/FALSE ではなく 1/0 を返す。
        # コンパイラ内部の真偽値表現(TRUE/FALSE)をここで 1/0 に統一する
        res = []
        for ln in out:
            if ln.startswith('RAMI ') and (ln.endswith('"TRUE"') or ln.endswith('"FALSE"')):
                ln = ln[:ln.rindex('"', 0, len(ln) - 1)] + ('"1"' if ln.endswith('"TRUE"') else '"0"')
            res.append(ln)
        return res

    def flush_call(self):
        if 'CPUTC' in self.used:
            return self.call('RT_FLUSH', self.cell('pret'))
        return []

    def lower_one(self, line):
        op, _, rest = line.partition(' ')
        a = rest.split(' ') if rest and op not in ('RAMI', 'RAMIK') else []
        z = self.c('0')
        if op == 'IF':
            t, e = self.g.newlabel(), self.g.newlabel()
            scr, res = self.cell('scr'), self.cell('ifres')
            return [f'RAMI {scr}"{t}"', f'JT {a[0]} {a[1]} {scr}',
                    f'RAMI {res}"0"', f'RAMI {scr}"{e}"', f'JMP {scr}',
                    f'LAB {t}', f'RAMI {res}"1"', f'LAB {e}', f'RAMO {res}']
        if op in ('D', 'Y'):
            tmp = self.cell('datev')
            self.note('dy', 'D/Y: sb3 は値を返り1に置くため OURAI+RAMO で返り2へ移して生成')
            return [op, f'OURAI {self.ptr(tmp)} {self.c("1")}', f'RAMO {tmp}']
        if op in ('HALLOC', 'HCALLOC'):
            lines = [f'RAMO {a[0]}'] + self.ret_to(self.cell('hn'), 2)
            lines += self.call('RT_HALLOC', self.cell('hret'))
            if op == 'HCALLOC':
                lines += self.call('RT_ZFILL', self.cell('hret'))
            return lines + [f'RAMO {self.cell("hr")}']
        if op == 'HFREE':
            return [f'RAMO {a[0]}'] + self.ret_to(self.cell('hp'), 2) + self.call('RT_HFREE', self.cell('hret'))
        if op == 'CCHR':
            # 文字コード(32~126)を文字へ。範囲外は SUBSTR が空文字を返すので捨てられる
            idx = self.cell('cchr')
            return [f'MYEPT {a[0]} {self.c("31")}'] + self.ret_to(idx, 2) + [f'SUBSTR {self.cell("tbl")} {idx}']
        if op == 'TGETC':
            self.note('tgetc', 'TGETC: カーネルが RAM[1] に常時書き込む現在のキー(文字・/e[A等の矢印・/r・^a・\\x08)を読み、'
                              '文字コードに変換して1文字ずつ返す(ESC=27, Enter=13, Ctrl+英字=1~26, BackSpace=8)。'
                              '押しっぱなしのキーリピートは無く、離してから次のキーを受け付ける')
            return (self.flush_call() + self.call('RT_GETKEY', self.cell('kret'))
                    + [f'RAMIK {a[0]}"{self.cell("ordout")}"'])
        if op == 'TKEYHIT':
            self.note('tkeyhit', 'TKEYHIT: RAM[1](カーネルのキー入力)と未消費の入力を調べて 1/0 を返す')
            g = self.g
            pb, pi, pl, rel, k, t, res = (self.cell(x) for x in ('kpb', 'kpi', 'kpl', 'krel', 'kk', 'kt', 'khr'))
            lyes, lno, lend = g.newlabel(), g.newlabel(), g.newlabel()
            scr = self.cell('scr')
            one = self.c('1')

            def jt_(cond, lab): return [f'RAMI {scr}"{lab}"', f'JT {cond} {self.c("TRUE")} {scr}']

            def jf_(cond, lab): return [f'RAMI {scr}"{lab}"', f'JF {cond} {self.c("TRUE")} {scr}']

            def goto_(lab): return [f'RAMI {scr}"{lab}"', f'JMP {scr}']
            L = [f'LEN {pb}'] + self.ret_to(pl, 2) + [f'DEKAI {pl} {pi}'] + self.ret_to(t, 2) + jf_(t, lyes)
            L += ['RAMO 1'] + self.ret_to(k, 2) + [f'IF {k} {self.c("")}'] + self.ret_to(t, 2) + jf_(t, lno)
            L += [f'RAMI {rel}"0"', f'RAMI {res}"0"'] + goto_(lend)
            L += [f'LAB {lno}', f'IF {rel} {self.c("0")}'] + self.ret_to(t, 2) + jt_(t, lyes)
            L += [f'RAMI {res}"0"'] + goto_(lend)
            L += [f'LAB {lyes}', f'RAMI {res}"1"', f'LAB {lend}', f'RAMO {res}']
            out = []
            for ln in L:
                out += self.lower_one(ln) if ln.startswith('IF ') else [ln]
            return out
        if op == 'PENDOT':
            # Snowleo_Kernel_bfb350.sb3 の命令50は色・X・Yを RAM ではなく「即値」で受け取る。
            # そのため引数がコンパイル時定数(リテラル)のときだけ描画できる。
            rev = {cell: text for text, cell in self.g.consts.items()}
            try:
                color, x, y = (rev[int(v)] for v in a[:3])
                rgb = int(color)
                float(x), float(y)
            except (KeyError, ValueError, IndexError):
                raise CompileError('PENDOT の引数(色・X・Y)は定数(リテラル)のみ対応です。'
                                   'Snowleo Kernel の命令50は RAM の値ではなく即値を受け取るためです')
            return [f'PENDOT_RAW #{rgb & 0xFFFFFF:06X} {x} {y}']
        if op == 'TVSIZE':
            return [f'RAMO {self.c("480")} {self.c("360")}']
        if op == 'RAMKANRI':
            raise CompileError('RAMKANRI は Snowleo Kernel に同等の管理情報取得命令がなく、戻り値を再現できません')
        if op == 'CPUTC':
            self.note('cputc', 'CPUTC: 行バッファ(CAT)に溜め、改行(10)または終了/入力待ちの前に PRINT。印字不能文字は捨て、\" は \' で代用')
            return [f'RAMO {a[0]}'] + self.ret_to(self.cell('pa'), 2) + self.call('RT_PUTC', self.cell('pret'))
        if op == 'EXIT':
            return self.flush_call() + ['EXIT']
        return [line]

    # ---- runtime routines (emitted after the program)
    def routines(self):
        g, u = self.g, self.used
        R = []
        one, zero, two = self.c('1'), self.c('0'), self.c('2')
        true_ = self.c('TRUE')

        def less(a, b, dst):
            return [f'DEKAI {a} {b}'] + self.ret_to(dst, 2)

        def arith(opn, a, b, dst):
            return [f'{opn} {a} {b}'] + self.ret_to(dst, 2)

        def jt(cond, label):
            return [f'RAMI {self.cell("scr")}"{label}"', f'JT {cond} {true_} {self.cell("scr")}']

        def jf(cond, label):
            return [f'RAMI {self.cell("scr")}"{label}"', f'JF {cond} {true_} {self.cell("scr")}']

        def goto(label):
            return [f'RAMI {self.cell("scr")}"{label}"', f'JMP {self.cell("scr")}']

        def copy(dst, src):
            return [f'RAMO {src}'] + self.ret_to(dst, 2)

        if u.keys() & {'HALLOC', 'HCALLOC'}:
            N, P, H, S, Q, H2, T, NS, D, R2, E = (self.cell(x) for x in
                ('hn', 'hscan', 'hh', 'hs', 'hq', 'hh2', 'ht', 'hns', 'hd', 'hr2', 'he'))
            RES, BRK, HB = self.cell('hr'), self.cell('brk'), self.cell('hb')
            TOP = self.c(str(g.ram_size - 2))     # g.ram_size-1 は errno 用
            L = {k: g.newlabel() for k in ('min', 'scan', 'used', 'next', 'coal', 'cdone', 'whole', 'give', 'bump', 'fail', 'done')}
            R += ['LAB RT_HALLOC']
            R += less(N, one, T) + jf(T, L['min']) + copy(N, one) + [f'LAB {L["min"]}']
            R += copy(P, HB)
            R += [f'LAB {L["scan"]}'] + less(P, BRK, T) + jf(T, L['bump'])
            R += [f'RAMOK {P}'] + self.ret_to(H, 2)
            R += less(H, zero, T) + jf(T, L['used'])
            R += arith('MYEPT', zero, H, S)                              # S = -H
            R += [f'LAB {L["coal"]}'] + arith('PLUS', P, S, Q) + arith('PLUS', Q, one, Q)
            R += less(Q, BRK, T) + jf(T, L['cdone'])
            R += [f'RAMOK {Q}'] + self.ret_to(H2, 2)
            R += less(H2, zero, T) + jf(T, L['cdone'])
            R += arith('MYEPT', zero, H2, T) + arith('PLUS', S, T, S) + arith('PLUS', S, one, S)
            R += goto(L['coal'])
            R += [f'LAB {L["cdone"]}'] + arith('MYEPT', zero, S, NS) + [f'RAMIK {P}"{NS}"']
            R += less(S, N, T) + jt(T, L['next'])
            R += arith('MYEPT', S, N, D) + less(D, two, T) + jt(T, L['whole'])
            R += arith('PLUS', P, N, R2) + arith('PLUS', R2, one, R2)    # 残りを空きブロックとして分割
            R += arith('MYEPT', D, one, D) + arith('MYEPT', zero, D, D) + [f'RAMIK {R2}"{D}"']
            R += [f'RAMIK {P}"{N}"'] + goto(L['give'])
            R += [f'LAB {L["whole"]}', f'RAMIK {P}"{S}"']
            R += [f'LAB {L["give"]}'] + arith('PLUS', P, one, RES) + goto(L['done'])
            R += [f'LAB {L["used"]}'] + copy(S, H)
            R += [f'LAB {L["next"]}'] + arith('PLUS', P, S, P) + arith('PLUS', P, one, P) + goto(L['scan'])
            R += [f'LAB {L["bump"]}'] + arith('PLUS', BRK, N, E) + less(TOP, E, T) + jt(T, L['fail'])
            R += [f'RAMIK {BRK}"{N}"'] + arith('PLUS', BRK, one, RES)
            R += arith('PLUS', BRK, N, BRK) + arith('PLUS', BRK, one, BRK) + goto(L['done'])
            R += [f'LAB {L["fail"]}', f'RAMI {RES}""']
            R += [f'LAB {L["done"]}', f'JMP {self.cell("hret")}']
        if 'HCALLOC' in u:
            RES, N, A, E, T = self.cell('hr'), self.cell('hn'), self.cell('hza'), self.cell('hze'), self.cell('ht')
            Ld, Ll = g.newlabel(), g.newlabel()
            R += ['LAB RT_ZFILL', f'RAMI {self.cell("scr")}"{Ld}"',
                  f'JT {RES} {self.c("")} {self.cell("scr")}']          # 失敗(空)なら何もしない
            R += copy(A, RES) + arith('PLUS', RES, N, E)
            R += [f'LAB {Ll}'] + less(A, E, T) + jf(T, Ld)
            R += [f'RAMIK {A}"{zero}"'] + arith('PLUS', A, one, A) + goto(Ll)
            R += [f'LAB {Ld}', f'JMP {self.cell("hret")}']
        if 'HFREE' in u:
            P, HH, V, NV, T = (self.cell(x) for x in ('hp', 'hfh', 'hfv', 'hfn', 'ht'))
            Ld = g.newlabel()
            R += ['LAB RT_HFREE'] + arith('MYEPT', P, one, HH)
            R += [f'RAMOK {HH}'] + self.ret_to(V, 2)
            R += less(zero, V, T) + jf(T, Ld)                           # 使用中(正)のブロックだけ解放
            R += arith('MYEPT', zero, V, NV) + [f'RAMIK {HH}"{NV}"']
            R += [f'LAB {Ld}', f'JMP {self.cell("hret")}']
        if 'CPUTC' in u:
            A, LB, TBL, CH, IDX, T = (self.cell(x) for x in ('pa', 'lb', 'tbl', 'pch', 'pidx', 'pt'))
            Lf, Lend, Lskip = g.newlabel(), g.newlabel(), g.newlabel()
            R += ['LAB RT_PUTC', f'IF {A} {self.c("10")}']  # IF は lower_one 済みでないため後段で展開
            R += self.ret_to(T, 2) + jt(T, Lf)
            R += less(A, self.c('32'), T) + jt(T, Lskip) + less(A, self.c('127'), T) + jf(T, Lskip)
            R += arith('MYEPT', A, self.c('31'), IDX) + arith('SUBSTR', TBL, IDX, CH) + arith('CAT', LB, CH, LB)
            R += goto(Lskip)
            R += [f'LAB {Lf}', f'PRINT {LB}', f'RAMI {LB}""']
            R += [f'LAB {Lskip}', f'JMP {self.cell("pret")}']
            R += ['LAB RT_FLUSH', f'IF {LB} {self.c("")}']
            R += self.ret_to(T, 2) + jt(T, Lend)
            R += [f'PRINT {LB}', f'RAMI {LB}""']
            R += [f'LAB {Lend}', f'JMP {self.cell("pret")}']
        if 'TGETC' in u:
            CH, OUT, I, C, T, TBL = (self.cell(x) for x in ('ordin', 'ordout', 'ordi', 'ordc', 'ordt', 'tbl'))
            Lnone, Lloop, Lfound, Lend = (g.newlabel() for _ in range(4))
            R += ['LAB RT_ORD', f'IF {CH} {self.c("")}'] + self.ret_to(T, 2) + jf(T, Lloop + 'i')
            R += [f'RAMI {OUT}"10"'] + goto(Lend)
            R += [f'LAB {Lloop}i', f'RAMI {I}"{len(PRINTABLE)}"']
            R += [f'LAB {Lloop}'] + less(zero, I, T) + jf(T, Lnone)
            R += arith('SUBSTR', TBL, I, C) + [f'IF {C} {CH}'] + self.ret_to(T, 2) + jt(T, Lfound)
            R += arith('MYEPT', I, one, I) + goto(Lloop)
            R += [f'LAB {Lfound}'] + arith('PLUS', I, self.c('31'), OUT) + goto(Lend)
            R += [f'LAB {Lnone}', f'RAMI {OUT}"63"']
            R += [f'LAB {Lend}', f'JMP {self.cell("oret")}']
        if 'TGETC' in u:
            PB, PI, PL, REL, K, C1, C2, T, OUT, CH = (self.cell(x) for x in
                ('kpb', 'kpi', 'kpl', 'krel', 'kk', 'kc1', 'kc2', 'kt', 'ordout', 'ordin'))
            KR, OR_ = self.cell('kret'), self.cell('oret')
            L = {n: g.newlabel() for n in ('parse', 'wait', 'rel', 'reldone', 'got', 'caret', 'bs', 'plain', 'esc', 'cr',
                                           'ctl', 'ctl0', 'done', 'sl_alone')}
            em, wait = self.c(''), self.c('0.01')

            def eq(a, b, dst): return [f'IF {a} {b}'] + self.ret_to(dst, 2)
            R += ['LAB RT_GETKEY', f'LEN {PB}'] + self.ret_to(PL, 2) + less(PL, PI, T) + jf(T, L['parse'])
            R += eq(REL, zero, T) + jt(T, L['wait'])
            R += [f'LAB {L["rel"]}', 'RAMO 1'] + self.ret_to(K, 2) + eq(K, em, T) + jt(T, L['reldone'])
            R += [f'WAIT {wait}'] + goto(L['rel'])
            R += [f'LAB {L["reldone"]}', f'RAMI {REL}"0"']
            R += [f'LAB {L["wait"]}', 'RAMO 1'] + self.ret_to(K, 2) + eq(K, em, T) + jf(T, L['got'])
            R += [f'WAIT {wait}'] + goto(L['wait'])
            R += [f'LAB {L["got"]}'] + copy(PB, K) + [f'RAMI {PI}"1"', f'RAMI {REL}"1"']
            R += [f'LAB {L["parse"]}', f'SUBSTR {PB} {PI}'] + self.ret_to(C1, 2) + arith('PLUS', PI, one, PI)
            R += eq(C1, self.c('/'), T) + jf(T, L['caret'])
            R += [f'SUBSTR {PB} {PI}'] + self.ret_to(C2, 2)
            R += eq(C2, self.c('e'), T) + jt(T, L['esc']) + eq(C2, self.c('r'), T) + jt(T, L['cr'])
            R += [f'RAMI {OUT}"47"'] + goto(L['done'])
            R += [f'LAB {L["esc"]}'] + arith('PLUS', PI, one, PI) + [f'RAMI {OUT}"27"'] + goto(L['done'])
            R += [f'LAB {L["cr"]}'] + arith('PLUS', PI, one, PI) + [f'RAMI {OUT}"13"'] + goto(L['done'])
            R += [f'LAB {L["caret"]}'] + eq(C1, self.c('^'), T) + jf(T, L['bs'])
            R += [f'SUBSTR {PB} {PI}'] + self.ret_to(C2, 2) + eq(C2, em, T) + jf(T, L['ctl'])
            R += [f'RAMI {OUT}"94"'] + goto(L['done'])
            R += [f'LAB {L["ctl"]}'] + arith('PLUS', PI, one, PI) + eq(C2, self.c('['), T) + jf(T, L['ctl0'])
            R += [f'RAMI {OUT}"27"'] + goto(L['done'])
            R += [f'LAB {L["ctl0"]}'] + copy(CH, C2) + self.call('RT_ORD', OR_) + arith('MYEPT', OUT, self.c('96'), OUT)
            R += goto(L['done'])
            R += [f'LAB {L["bs"]}'] + eq(C1, self.c('\\'), T) + jf(T, L['plain'])
            R += [f'SUBSTR {PB} {PI}'] + self.ret_to(C2, 2) + eq(C2, self.c('x'), T) + jf(T, L['sl_alone'])
            R += arith('PLUS', PI, self.c('3'), PI) + [f'RAMI {OUT}"8"'] + goto(L['done'])
            R += [f'LAB {L["sl_alone"]}', f'RAMI {OUT}"92"'] + goto(L['done'])
            Lup = g.newlabel()
            R += [f'LAB {L["plain"]}'] + copy(CH, C1) + self.call('RT_ORD', OR_)
            # 矢印キー(/e[A など)の最後の英字は大文字。equals は大小を区別できないので位置で判定して -32 する
            R += less(self.c('4'), PI, T) + jf(T, L['done'])
            for idx, ch in ((1, '/'), (2, 'e'), (3, '[')):
                R += [f'SUBSTR {PB} {self.c(str(idx))}'] + self.ret_to(C2, 2) + eq(C2, self.c(ch), T) + jf(T, L['done'])
            R += arith('MYEPT', OUT, self.c('32'), OUT)
            R += [f'LAB {L["done"]}', f'JMP {KR}']
        # ルーチン内の IF も展開する
        out = []
        for line in R:
            out += self.lower_one(line) if line.startswith('IF ') else [line]
        return out


def encode(gen, lines):
    """名前付き命令列 -> Snowleo Kernel 数値コード列。
    ラベルは 45名前 の1行にする(Snowleo_Kernel_1.sb3 は JMP も 45名前 を検索)。未変換命令は誤動作防止のため拒否する。"""
    out, labels = [], {}
    for line in lines:
        op, _, rest = line.partition(' ')
        if op == 'LAB':
            name = rest.strip()
            low = name.lower()
            if low in labels and labels[low] != name:
                raise CompileError(f'ラベル {labels[low]} と {name} は大文字小文字しか違わず、sb3の検索で衝突します')
            labels[low] = name
            out.append(f'45{name}')      # sb3 の JMP/JT/JF はいずれも "45名前" を検索。実行時は未知コードで no-op
            continue
        if op not in KERNEL_OPCODES:
            # A silent PLUS 0 0 fallback produces a syntactically valid but
            # semantically broken program. Every non-native operation must be
            # expanded by Lowerer before encoding; anything left here is a
            # compiler/backend bug or an operation with no valid SB3 equivalent.
            raise CompileError(
                f'Snowleo Kernel に対応する命令がありません: {op}。'
                'SB3既存命令への展開が必要です。'
            )
        line_out = f'{KERNEL_OPCODES[op]} {rest}'.rstrip()
        if len(line_out) <= 1:
            line_out += ' 0'     # カーネルは1文字以下の行を実行しないため、引数なしの CLEAR(4) にダミー引数を付ける
        out.append(line_out)
    return out
