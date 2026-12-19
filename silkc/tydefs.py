"""構造体型の定義とメモリレイアウト。

構造体・配列は RAM 上の連続したセルに展開(フラット化)する。
  - スカラ(int/float/char* など)は 1 セル
  - 構造体はメンバをその順に並べた合計セル数
  - 配列は 要素サイズ × 要素数(多次元は行優先)
型の表現:
  スカラ            'val' / 'str' / 'bool'   (char* は文字列 'str' であり、ポインタではない)
  構造体            ('struct', StructDef)
  ポインタ          ('ptr', 指す先の型, 指す先の次元タプル)   値は RAM アドレス(1セル)
                    配列引数 int a[4][4] は ('ptr', 'val', (4,)) = 「int[4] の行へのポインタ」
"""
from .lexer import CompileError


def prod(xs):
    n = 1
    for x in xs:
        n *= x
    return n


def is_ptr(ty):
    return isinstance(ty, tuple) and ty[0] == 'ptr'


def is_struct(ty):
    return isinstance(ty, tuple) and ty[0] == 'struct'


def is_scalar(ty):
    """1セルに収まる値(文字列・数値・bool・ポインタ)か。"""
    return isinstance(ty, str) or ty[0] == 'ptr'


def esize(ty):
    """型 ty 1つぶんのセル数(配列の次元は含まない)。"""
    return ty[1].size if is_struct(ty) else 1


def ptr_stride(ty):
    """ポインタ ty を 1 進めたときに増えるセル数。"""
    return esize(ty[1]) * prod(ty[2])


class Field:
    def __init__(self, name, ty, dims, is_const=False):
        self.name, self.ty, self.dims = name, ty, list(dims)
        self.is_const = bool(is_const)

    @property
    def size(self):
        return esize(self.ty) * prod(self.dims)


class StructDef:
    def __init__(self, tag, is_union=False):
        self.tag = tag
        self.is_union = is_union
        self.fields = {}          # 定義順
        self.complete = False
        self._offs = None
        self._size = 0

    def add(self, field, line):
        if field.name in self.fields:
            raise CompileError(f'メンバ {field.name} が二重定義です', line)
        self.fields[field.name] = field

    def _layout(self):
        if self._offs is None:
            self._offs, off = {}, 0
            if self.is_union:
                max_size = 0
                for f in self.fields.values():
                    self._offs[f.name] = 0
                    max_size = max(max_size, f.size)
                self._size = max_size
            else:
                for f in self.fields.values():
                    self._offs[f.name] = off
                    off += f.size
                self._size = off

    @property
    def offsets(self):
        self._layout()
        return self._offs

    @property
    def size(self):
        self._layout()
        return self._size
