"""SILK Arc1 コードジェネレータ。

方針
- 変数・定数・一時領域はすべて RAM 1..ram_size(既定10240)に静的割り当て(スタック無し)
- 式は「値の入っているRAMアドレス」を返す。演算結果は 返り2 -> OURAI でRAMへ
- 関数はラベル + JMP。戻り先ラベル名をRAMに入れて JMP する(再帰は不可)
- 真偽値は文字列 TRUE / FALSE
- バックエンド依存の部分は ret_to / RAMI 書式 / ラベル系に集約
"""
from .lexer import CompileError
from .intrinsics import INTRINSICS, EXT_INTRINSICS
from .tydefs import esize, prod, is_ptr, is_struct, is_scalar, ptr_stride

INF = float('inf')     # ポインタ添字 p[i] の『長さ不明の配列』の先頭次元

RAM_MAX = 10240   # SILK OS legacy RAM maximum
RAM_EXT_MAX = 1_048_600  # Current SILK OS RAM capacity (last cell is the static-map header)
RAM_EXT_ERRNO = 65_535
RAM_SNOWLEO = 1024  # Snowleo_Kernel.sb3 の ram容量


class Sym:
    """kind: 'var'(スカラ1セル) / 'agg'(配列・構造体: addr から size セルの連続領域)。
    agg の ty は要素型('val'/'str'/'bool' か ('struct', StructDef))、dims は配列の次元。"""
    def __init__(self, kind, addr, ty, size=0, dims=None, readonly=False):
        self.kind, self.addr, self.ty, self.size = kind, addr, ty, size
        self.dims = list(dims or [])
        self.name = ''
        self.readonly = bool(readonly)


class Place:
    """RAM 上の1か所。アドレス = (root.addr または 0) + off + [ptr セルの値] + [dyn セルの値]。
    root: 静的に決まる領域(Sym)、ptr: ポインタ値の入ったセル(*p, p->m, p[i] の場合)、
    dyn: 実行時の添字ぶんのオフセットが入ったセル。ptr も dyn もなければ静的。"""
    def __init__(self, root, off, dyn, ty, dims, ptr=None, readonly=False):
        self.root, self.off, self.dyn, self.ty, self.dims, self.ptr = root, off, dyn, ty, dims, ptr
        self.readonly = bool(readonly or (root is not None and root.readonly))

    @property
    def static(self):
        return self.ptr is None and self.dyn is None

    @property
    def is_leaf(self):
        return is_scalar(self.ty) and not self.dims

    @property
    def is_struct(self):
        return is_struct(self.ty) and not self.dims


class Ctx:
    def __init__(self, name, ret_ty, is_main=False):
        self.name, self.ret_ty, self.is_main = name, ret_ty, is_main
        self.pool, self.n = [], 0          # 一時領域(関数ごと)
        self.loops = []                    # continue_label を保持するループスタック
        self.breaks = []                    # loop/switch 共通の break スタック
        self.retslot = self.retval = None
        self.varargs_slot = None


class Codegen:
    def __init__(self, prog, dispatch='binary', ram_size=RAM_MAX, target='arc1'):
        if target not in ('arc1', 'silk-ext1', 'silk-os', 'snowleo'):
            raise CompileError(f'未知のターゲット {target}')
        # snowleo は silk-os と同じCコンパイル規約で生成し、最後に Snowleo Kernel 命令へ変換する
        self.snowleo = target == 'snowleo'
        if self.snowleo:
            target = 'silk-os'
        self.target = target
        self.native_char = target in ('silk-ext1', 'silk-os')
        if ram_size < 1:
            raise CompileError('RAM 容量は1以上を指定してください')
        self.prog = prog
        # Stable scalar identities let function designators survive static
        # initializers for callback tables. Indirect invocation is handled
        # separately from ordinary direct calls.
        self.function_ids = {name: i + 1 for i, name in enumerate(sorted(prog.funcs))}
        self.predeclared_globals = {}
        if target in ('silk-ext1', 'silk-os') and ram_size > RAM_EXT_MAX:
            raise CompileError(f'silk-ext1 のRAM容量は最大 {RAM_EXT_MAX} セルです')
        if self.snowleo:
            if ram_size < 64:
                raise CompileError('snowleo は errno/マップ用に末尾2セルを使うため --ram は 64 以上にしてください')
            # 65535番地は小さなRAMに存在しないため、末尾から2セルを予約する
            self.map_cell = ram_size
            self.errno_cell = ram_size - 1
        else:
            if target in ('silk-ext1', 'silk-os') and ram_size < RAM_EXT_ERRNO + 1:
                raise CompileError(f'silk-ext1 は errno 用RAM {RAM_EXT_ERRNO} を使うため --ram は {RAM_EXT_ERRNO + 1} 以上にしてください')
            self.map_cell = RAM_EXT_MAX if target in ('silk-ext1', 'silk-os') else None
            self.errno_cell = RAM_EXT_ERRNO if target in ('silk-ext1', 'silk-os') else None
        self.ram_size = ram_size
        self.dispatch = dispatch
        self.out = []
        self.consts = {}
        self.native_strings = {}
        self.nperm = 1 if self.snowleo else 0   # snowleo: RAM[1] はカーネルが常にキー入力を書き込むため予約
        self.js_by_owner = {}
        self.labn = 0
        self.ram_map = {}
        self.globals = {}
        self.scopes = [self.globals]
        self.ctx = None
        self.fn_info = {}
        self.dyn_arrays = []
        self.in_globals = False
        self.esc_roots, self.esc_cells = [], set()   # アドレスが外に出た領域(ポインタ書き込みの対象)
        self.ptr_w = None
        self.rt_heap = {}
        self.heap_used = set()
        self.current_function = 'main'
        self.current_labels = {}
        self.current_cases = {}
        # Extended ABI: track each function's private static activation cells.
        # Only these cells are saved on recursive/re-entrant calls; caller buffers,
        # globals and heap objects must remain visible after a call.
        self.alloc_owner = None
        self.function_cells = {}
        self.notes = []
        self.os_real = target == 'silk-os'

    # ------------------------------------------------------------ RAM / emit
    def alloc(self, n=1, desc='', track=True):
        # SILK OS の C ABI では errno(65535) と最終セルのマップヘッダを予約する。
        # 配列/構造体の連続領域が予約セルをまたぐ場合は、ブロック全体を次へ移す。
        n = max(1, int(n))
        base = self.nperm + 1
        reserved = set()
        if self.target in ('silk-ext1', 'silk-os'):
            reserved.add(self.errno_cell)
            reserved.add(self.map_cell)
        while any(base <= r < base + n for r in reserved):
            base = max(r for r in reserved if base <= r < base + n) + 1
        end = base + n - 1
        limit = self.ram_size - (1 if self.target in ('silk-ext1', 'silk-os') and not self.snowleo else 0)
        if end > limit:
            raise CompileError(f'RAM が足りません(1~{limit})。変数/定数/一時領域を減らすか --ram を増やしてください')
        self.nperm = end
        if track and self.alloc_owner is not None:
            cells = self.function_cells.setdefault(self.alloc_owner, set())
            cells.update(range(base, end + 1))
        for i in range(n):
            self.ram_map[base + i] = desc + (f'[{i}]' if n > 1 else '')
        return base

    def const(self, text):
        text = str(text)
        if '"' in text:
            raise CompileError('リテラルに " は使えません')
        if text not in self.consts:
            self.consts[text] = self.alloc(1, f'const "{text}"', track=False)
        return self.consts[text]

    def ptr_const(self, addr):
        """RAMアドレス addr を値として持つ定数セル(間接書き込み命令の引数1用)。"""
        return self.const(str(int(addr)))

    def jsaddr(self):
        # Each C function needs its own jump scratch cell. A signal callback or
        # recursive call must never overwrite the interrupted caller's target.
        owner = self.alloc_owner if self.alloc_owner is not None else '<root>'
        if owner not in self.js_by_owner:
            self.js_by_owner[owner] = self.alloc(1, f'jump-label scratch({owner})')
        return self.js_by_owner[owner]

    def tmp(self):
        c = self.ctx
        if c.n == len(c.pool):
            c.pool.append(self.alloc(1, f'tmp({c.name})'))
        a = c.pool[c.n]
        c.n += 1
        return a

    def reset_tmp(self):
        self.ctx.n = 0

    def emit(self, *parts):
        line = ' '.join(str(p) for p in parts)
        if line.startswith('RAMI ') and self.out and self.out[-1] == line:
            return
        self.out.append(line)

    def ram_imm(self, addr, text):
        self.emit(f'RAMI {addr}"{text}"')

    def ret_to(self, dst, n):
        """返り値リストの n 番目(1始まり)を RAM[dst] へ。"""
        # OURAI は RAM[RAM[引数1]] へ書く(間接)。引数1にはdstのアドレスを値に持つ定数セルを渡す。
        self.emit('OURAI', self.ptr_const(dst), self.const(n))

    def copy(self, dst, src):
        if dst != src:
            self.emit('RAMO', src)
            self.ret_to(dst, 2)

    def newlabel(self):
        self.labn += 1
        return f'L{self.labn}'

    def goto(self, label):
        self.ram_imm(self.jsaddr(), label)
        self.emit('JMP', self.jsaddr())

    # ------------------------------------------------------------ symbols
    def lookup(self, name, line):
        for sc in reversed(self.scopes):
            if name in sc:
                return sc[name]
        raise CompileError(f'未定義の変数 {name}', line)

    def declare(self, name, sym, line):
        if name in self.scopes[-1]:
            raise CompileError(f'{name} が二重定義です', line)
        self.scopes[-1][name] = sym

    # ------------------------------------------------------------ labels / validation
    def walk_nodes(self, node):
        if isinstance(node, tuple):
            yield node
            for item in node[1:]:
                yield from self.walk_nodes(item)
        elif isinstance(node, list):
            for item in node:
                yield from self.walk_nodes(item)

    def prepare_function_labels(self, name, body):
        labels, gotos = set(), []
        for node in self.walk_nodes(body):
            if node and node[0] == 'label':
                if node[1] in labels:
                    raise CompileError(f'ラベル {node[1]} が重複しています', node[-1])
                labels.add(node[1])
            elif node and node[0] == 'goto':
                gotos.append((node[1], node[-1]))
        for target, line in gotos:
            if target not in labels:
                raise CompileError(f'未定義のラベル {target}', line)
        self.current_function = name
        self.current_labels = {x: f'G_{name}_{x}' for x in labels}
        self.current_cases = {}

    def collect_switch_cases(self, node, cases=None, defaults=None, root=True):
        cases = [] if cases is None else cases
        defaults = [] if defaults is None else defaults
        if isinstance(node, tuple) and not node:
            return cases, defaults
        if not isinstance(node, tuple):
            if isinstance(node, list):
                for x in node:
                    self.collect_switch_cases(x, cases, defaults, False)
            return cases, defaults
        kind = node[0]
        if kind == 'switch' and not root:
            return cases, defaults
        if kind == 'case':
            cases.append(node)
            self.collect_switch_cases(node[2], cases, defaults, False)
            return cases, defaults
        if kind == 'default':
            defaults.append(node)
            self.collect_switch_cases(node[1], cases, defaults, False)
            return cases, defaults
        for x in node[1:]:
            self.collect_switch_cases(x, cases, defaults, False)
        return cases, defaults

    # ------------------------------------------------------------ program
    def indirect_targets(self, call_node):
        """Find callback functions named by the callee object's initializer."""
        callee = call_node[1]
        args = call_node[2]
        line = call_node[3]
        roots = set()

        def roots_in(node):
            found = set()
            if isinstance(node, tuple):
                if node and node[0] == 'var':
                    found.add(node[1])
                for item in node[1:]:
                    found.update(roots_in(item))
            elif isinstance(node, list):
                for item in node:
                    found.update(roots_in(item))
            return found
        roots.update(roots_in(callee))
        candidates = set()
        roots_declared = False

        def collect_functions(node):
            if isinstance(node, tuple):
                if node and node[0] == 'var' and node[1] in self.function_ids:
                    candidates.add(node[1])
                for item in node[1:]:
                    collect_functions(item)
            elif isinstance(node, list):
                for item in node:
                    collect_functions(item)

        roots_to_scan = []
        for node in self.prog.globals:
            if node[2] in roots and node[4] is not None:
                roots_declared = True
                roots_to_scan.append(node[4])
        for func in self.prog.funcs.values():
            for node in self.walk_nodes(func.body):
                if node and node[0] == 'decl' and len(node) > 4 and node[2] in roots and node[4] is not None:
                    roots_declared = True
                    roots_to_scan.append(node[4])
                elif node and node[0] == 'assign' and len(node) > 2:
                    if roots_in(node[1]) & roots:
                        collect_functions(node[2])
        for init in roots_to_scan:
            collect_functions(init)
        names = candidates if roots_declared else set(self.function_ids)
        signature = None
        try:
            callee_ty, _ = self.expression_type(callee)
            signature = callee_ty[1] if is_ptr(callee_ty) else callee_ty
            if not (isinstance(signature, tuple) and signature and signature[0] == 'fn'):
                signature = None
        except CompileError:
            signature = None
        return [name for name in sorted(names, key=lambda n: self.function_ids[n])
                if name in self.prog.funcs
                and (len(self.prog.funcs[name].params) == len(args)
                     or self.prog.funcs[name].variadic)
                and (signature is None
                     or (self.prog.funcs[name].ret == signature[1]
                         and tuple(p[0] for p in self.prog.funcs[name].params) == signature[2]))]

    def calls_in(self, node):
        if isinstance(node, tuple):
            if node and node[0] == 'var' and node[1] in self.prog.funcs:
                # Function designators stored in callback variables/tables
                # keep their definitions reachable even without direct calls.
                yield node[1]
            if node and node[0] == 'call':
                yield node[1]
                # POSIX callbacks are not ordinary call expressions. Keep their
                # functions in the emitted program and allocate their frame ABI.
                if node[1] in ('signal', 'atexit'):
                    callback_args = node[2][1:] if node[1] == 'signal' else node[2][:1]
                    for arg in callback_args:
                        if arg and arg[0] == 'var' and arg[1] in self.prog.funcs:
                            yield arg[1]
            elif node and node[0] == 'callptr':
                yield from self.indirect_targets(node)
            elif node and node[0] == 'call' and node[1] not in self.prog.funcs:
                yield from self.indirect_targets(('callptr', ('var', node[1], node[3]), node[2], node[3]))
            for x in node:
                yield from self.calls_in(x)
        elif isinstance(node, list):
            for x in node:
                yield from self.calls_in(x)

    def reachable(self):
        funcs, order, state = self.prog.funcs, [], {}

        def dfs(name, path):
            state[name] = 1
            for c in self.calls_in(funcs[name].body):
                if c not in funcs:
                    continue
                if state.get(c) == 1:
                    if self.target in ('silk-ext1', 'silk-os'):
                        continue  # emitted heap snapshots preserve recursive activation cells
                    raise CompileError(
                        f'再帰呼び出しは未対応です({" -> ".join(path + [name, c])})。'
                        '静的割り当てのためループで書き直してください')
                if c not in state:
                    dfs(c, path + [name])
            state[name] = 2
            order.append(name)
        dfs('main', [])
        for decl in self.prog.globals:
            if len(decl) > 4 and decl[4] is not None:
                for callback in self.calls_in(decl[4]):
                    if callback in funcs and callback not in state:
                        dfs(callback, [])
        return [n for n in reversed(order) if n != 'main']   # main は別扱い

    def compile(self):
        if self.os_real:
            self.const('0')  # no-op lowering uses a valid initialized zero cell
        funcs = self.prog.funcs
        if 'main' not in funcs:
            raise CompileError('main 関数がありません')
        if funcs['main'].params and self.target not in ('silk-ext1', 'silk-os'):
            raise CompileError('main は引数なしにしてください(引数は arg(n) で取得)。main(argc, argv) は --target silk-ext1 で使用できます', funcs['main'].line)
        if funcs['main'].params and len(funcs['main'].params) != 2:
            raise CompileError('拡張ABIの main は main(void) または main(int argc, char **argv) にしてください', funcs['main'].line)

        others = self.reachable()

        # Globals occupy the fixed low-memory segment and are deliberately
        # excluded from recursive activation snapshots.
        self.ctx = Ctx('main', funcs['main'].ret, True)
        self.prepare_function_labels('main', funcs['main'].body)
        self.scopes = [self.globals]
        if self.target in ('silk-ext1', 'silk-os'):
            self.globals['errno'] = Sym('var', self.errno_cell, 'val')  # OS-managed errno ABI cell
        self.in_globals = True
        # C allows initializers to refer to objects defined later in the
        # translation unit. Select one effective definition per name, reserve
        # every address first, then emit initializers in source order.
        selected = {}
        for d in self.prog.globals:
            name, init = d[2], d[4]
            if len(d) > 8 and d[8] and init is None:
                continue
            old = selected.get(name)
            if old is None or (old[4] is None and init is not None):
                selected[name] = d
        for d in selected.values():
            _, ty, name, dims, init, line = d[:6]
            readonly = bool(d[6]) if len(d) > 6 else False
            if dims is None and is_scalar(ty):
                addr = self.alloc(1, name)
                sym = Sym('var', addr, ty, readonly=readonly)
            else:
                shape = list(dims or [])
                addr = self.alloc(esize(ty) * prod(shape), name)
                sym = Sym('agg', addr, ty, esize(ty) * prod(shape), shape,
                          readonly=readonly)
                sym.name = name
            self.declare(name, sym, line)
            self.predeclared_globals[name] = sym
        for d in selected.values():
            self.decl(d)
        self.in_globals = False

        # Reserve each function's parameter/return slots in its private area.
        # Frame metadata cells live outside that area and point to a generated
        # table of exactly the addresses that must be preserved on recursion.
        for name in others:
            f = funcs[name]
            for pty, pname in f.params:
                if is_struct(pty):
                    raise CompileError(f'構造体引数 {pname} の値渡しは未対応です', f.line)
            self.alloc_owner = name
            info = {
                'params': [self.alloc(1, f'{name}.{p}') for _, p in f.params],
                'retslot': self.alloc(1, f'{name}.<ret label>'),
                'retval': self.alloc(1, f'{name}.<ret value>'),
                'varargs': self.alloc(1, f'{name}.<varargs table>') if f.variadic else None,
            }
            self.alloc_owner = None
            if self.target in ('silk-ext1', 'silk-os'):
                info['frame_ptr_cell'] = self.alloc(1, f'{name}.<frame table pointer>', track=False)
                info['frame_count_cell'] = self.alloc(1, f'{name}.<frame table count>', track=False)
            self.fn_info[name] = info

        # C main(argc, argv) receives the process argument count and argv table
        # from the extended OS ABI. Legacy main(void) remains unchanged.
        if funcs['main'].params:
            main_slots = [self.alloc(1, f'main.{pname or "arg"}') for _, pname in funcs['main'].params]
            for (pty, pname), addr in zip(funcs['main'].params, main_slots):
                if pname:
                    self.declare(pname, Sym('var', addr, pty), funcs['main'].line)
            self.emit('ARGC')
            self.ret_to(main_slots[0], 2)
            self.emit('ARGV')
            self.ret_to(main_slots[1], 2)

        self.alloc_owner = None  # main is the root process frame
        self.block_body(funcs['main'].body)
        self.emit('EXIT')

        # Emit all reachable functions. Recursive calls share static RAM slots;
        # Generated HALLOC/HFREE snapshots make these slots activation-local.
        for name in others:
            f, info = funcs[name], self.fn_info[name]
            self.ctx = Ctx(name, f.ret)
            self.alloc_owner = name
            self.prepare_function_labels(name, f.body)
            self.ctx.retslot, self.ctx.retval = info['retslot'], info['retval']
            self.ctx.varargs_slot = info['varargs']
            self.scopes = [self.globals, {}]
            for (pty, pname), addr in zip(f.params, info['params']):
                if pname:
                    self.declare(pname, Sym('var', addr, pty), f.line)
            self.emit('LAB', f'F_{name}')
            self.block_body(f.body)
            self.emit('JMP', info['retslot'])
            self.alloc_owner = None

        # Callback return trampoline used by signal/atexit OS dispatch.
        if self.target in ('silk-ext1', 'silk-os') and any(
                node and node[0] == 'call' and node[1] in ('signal', 'atexit')
                for node in self.walk_nodes([f.body for f in funcs.values()])):
            self.emit('LAB', '__SILK_CALLBACK_RETURN')
            self.emit('CALLBACK_RET')

        # Build immutable address tables after all function-local temporaries
        # have been allocated. Call-site heap snapshots read these tables.
        frame_init = []
        if self.target in ('silk-ext1', 'silk-os'):
            for name in others:
                info = self.fn_info[name]
                cells = sorted(self.function_cells.get(name, ()))
                table = self.alloc(len(cells), f'{name}.<frame address table>', track=False) if cells else self.alloc(1, f'{name}.<empty frame table>', track=False)
                frame_init.append(f'RAMI {info["frame_ptr_cell"]}"{table}"')
                frame_init.append(f'RAMI {info["frame_count_cell"]}"{len(cells)}"')
                for i, cell in enumerate(cells):
                    frame_init.append(f'RAMI {table + i}"{cell}"')

        if self.heap_used:
            self.emit_heap_routines()
        for s in self.dyn_arrays:                 # dynamic array write routines
            self.write_routine(s)
        if self.ptr_w:                            # legacy pointer write dispatch
            cells = set(self.esc_cells)
            for r in self.esc_roots:
                cells.update(range(r.addr, r.addr + r.size))
            self.emit_dispatch(self.ptr_w, [(a, a) for a in sorted(cells)])

        # Final output: string-literal linefeeds are materialized by CAT at
        # startup. In silk-ext1, C string literals are byte arrays in RAM.
        newline_constants = [
            (value, addr, value.split('/n'))
            for value, addr in list(self.consts.items()) if '/n' in value
        ]
        runtime_init = []
        if newline_constants:
            slash_addr = self.const('/')
            n_addr = self.const('n')
            ret2_addr = self.const('2')
            newline_addr = self.alloc(1, "runtime newline token (built by CAT)")
            fragments = {}
            for _, _, parts in newline_constants:
                for part in parts[1:]:
                    if part and part not in fragments:
                        fragments[part] = self.const(part)
            runtime_init.extend([
                f'CAT {slash_addr} {n_addr}',
                f'OURAI {self.ptr_const(newline_addr)} {ret2_addr}',
            ])
            for value, addr, parts in newline_constants:
                runtime_init.append(f'RAMI {addr}"{parts[0]}"')
                for part in parts[1:]:
                    runtime_init.extend([
                        f'CAT {addr} {newline_addr}',
                        f'OURAI {self.ptr_const(addr)} {ret2_addr}',
                    ])
                    if part:
                        runtime_init.extend([
                            f'CAT {addr} {fragments[part]}',
                            f'OURAI {self.ptr_const(addr)} {ret2_addr}',
                        ])

        rest = frame_init + runtime_init + self.out
        if self.snowleo:
            from . import snowleo as _sn
            rest = _sn.Lowerer(self).lower(rest)     # consts/nperm を確定させるため init より前に展開
        _tf = {'TRUE': '1', 'FALSE': '0'} if self.snowleo else {}   # snowleo の DEKAI は 1/0 を返す
        init = [
            f'RAMI {a}"{_tf.get(t, t)}"'
            for t, a in sorted(self.consts.items(), key=lambda x: x[1])
            if '/n' not in t
        ]
        if self.target in ('silk-ext1', 'silk-os'):
            init.insert(0, f'RAMI {self.errno_cell}"0"')  # process errno cell is always initialized
            # OS HALLOC/ARGV start after this compiler-generated static high-water mark.
            init.insert(0, f'RAMI {self.map_cell}"{self.nperm}"')
        body = init + frame_init + runtime_init + self.out
        if self.snowleo:
            body = init + rest
        elif self.os_real:
            real_ops = set('RAMIK RAMOK PRINT CLEAR RAMI RAMO OURAI INPUT JMP IF MKDIR LS MKF CD LFILE RM WFILE PLUS MYEPT MTP DIV LAB DEKAI ERROR EXIT WAIT MOD SUBSTR CAT LEN APPEND PWD RAND H M S MO D Y JT JF PROG NSPLIT HIKI HALLOC TGETC TKEYHIT PENDOT TVSIZE HFREE HCALLOC CPUTC'.split())
            zero = self.const('0')
            lowered = []
            dropped = {}
            for line in body:
                op = line.split(' ', 1)[0]
                if op not in real_ops:
                    dropped[op] = dropped.get(op, 0) + 1
                    line = f'PLUS {zero} {zero}'
                lowered.append(line)
            body = lowered
            self.notes.extend(f'{op}: SILK OSに実在しないため無視して生成 ({count}箇所)' for op, count in sorted(dropped.items()))
        if self.snowleo:
            from . import snowleo as _sn
            body = _sn.encode(self, body)
        assembly = '\n'.join(body) + '\n'
        if '/n' in assembly:
            raise CompileError("内部エラー: 生成アセンブリに禁止文字列 '/n' が残っています")
        return assembly

    HEAP_CELLS = {
        'alloc': ('n', 'z', 'r', 'ret', 't', 'f'),
        'free': ('p', 'ret', 'h', 't', 'o', 'f'),
        'realloc': ('p', 'n', 'r', 'ret', 'old', 'i', 'sa', 'da', 'tmp', 'f', 'h'),
    }

    def heap_cells(self, kind):
        """malloc/free/realloc 共有ルーチン用のRAMセル(呼び出しをまたいで保存しない)。"""
        if kind not in self.rt_heap:
            self.rt_heap[kind] = {nm: self.alloc(1, f'<{kind} {nm}>', track=False)
                                  for nm in self.HEAP_CELLS[kind]}
        return self.rt_heap[kind]

    def rt_call(self, kind, label):
        c = self.heap_cells(kind)
        back = self.newlabel()
        self.ram_imm(c['ret'], back)
        self.goto(label)
        self.emit('LAB', back)
        return c

    def call_heap(self, name, args, dest, line):
        """malloc/calloc/realloc/free。確保ブロックの先頭1セルにユーザーサイズを記録し、
        HALLOC/HCALLOC/HFREE と既存命令(RAMOK/RAMIK)だけで実装する(RAMKANRI は使わない)。"""
        want = {'malloc': 1, 'calloc': 2, 'realloc': 2, 'free': 1}[name]
        if len(args) != want:
            raise CompileError(f'{name} は引数 {want} 個です', line)
        addrs = [self.val(a)[0] for a in args]
        ty = ('ptr', 'val', ())
        self.heap_used.add(name)
        if name in ('malloc', 'calloc'):
            a = self.heap_cells('alloc')
            if name == 'calloc':
                self.emit('MTP', addrs[0], addrs[1]); self.ret_to(a['n'], 2)
            else:
                self.copy(a['n'], addrs[0])
            self.ram_imm(a['z'], '1' if name == 'calloc' else '0')
            self.rt_call('alloc', 'RT_ALLOC')
            out = dest or self.tmp(); self.copy(out, a['r'])
            return out, ty
        if name == 'free':
            f = self.heap_cells('free')
            self.copy(f['p'], addrs[0])
            self.rt_call('free', 'RT_FREE')
            return None, 'void'
        c = self.heap_cells('realloc')
        self.copy(c['p'], addrs[0]); self.copy(c['n'], addrs[1])
        self.rt_call('realloc', 'RT_REALLOC')
        out = dest or self.tmp(); self.copy(out, c['r'])
        return out, ty

    def call_c_strlen(self, args, dest, line):
        """NUL 終端 C 文字列を RAM セル列として走査し、長さを返す。"""
        if len(args) != 1:
            raise CompileError('strlen は引数1個です', line)
        ptr_value, _ = self.val(args[0])
        ptr = self.tmp()
        ch = self.tmp()
        count = dest or self.tmp()
        one, zero = self.const('1'), self.const('0')
        loop, done = self.newlabel(), self.newlabel()
        self.copy(ptr, ptr_value)
        self.ram_imm(count, '0')
        self.emit('LAB', loop)
        self.emit('RAMOK', ptr)
        self.ret_to(ch, 2)
        is_end = self.emit_if(ch, zero)
        self.emit_jump(is_end, done, True)
        self.emit('PLUS', ptr, one)
        self.ret_to(ptr, 2)
        self.emit('PLUS', count, one)
        self.ret_to(count, 2)
        self.goto(loop)
        self.emit('LAB', done)
        return count, 'val'

    def call_c_strnlen(self, args, dest, line):
        if len(args) != 2:
            raise CompileError('strnlen は引数2個です', line)
        source, _ = self.val(args[0]); limit, _ = self.val(args[1])
        ptr, ch = self.tmp(), self.tmp()
        count = dest or self.tmp()
        self.copy(ptr, source); self.ram_imm(count, '0')
        loop, done = self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(count, limit), done, False)
        self.emit('RAMOK', ptr); self.ret_to(ch, 2)
        self.emit_jump(self.emit_if(ch, self.const('0')), done, True)
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)
        self.emit('PLUS', count, self.const('1')); self.ret_to(count, 2)
        self.goto(loop)
        self.emit('LAB', done)
        return count, 'val'

    def call_c_strcmp(self, args, dest, line):
        if len(args) != 2:
            raise CompileError('strcmp は引数2個です', line)
        a, _ = self.val(args[0]); b, _ = self.val(args[1])
        left, right, out = self.tmp(), self.tmp(), dest or self.tmp()
        self.copy(left, a); self.copy(right, b); self.ram_imm(out, '0')
        loop, equal, less, greater, done = (self.newlabel() for _ in range(5))
        self.emit('LAB', loop)
        ca, cb = self.tmp(), self.tmp()
        self.emit('RAMOK', left); self.ret_to(ca, 2)
        self.emit('RAMOK', right); self.ret_to(cb, 2)
        self.emit_jump(self.emit_if(ca, cb), equal, True)
        self.emit_jump(self.emit_less(ca, cb), less, True)
        self.goto(greater)
        self.emit('LAB', equal)
        self.emit_jump(self.emit_if(ca, self.const('0')), done, True)
        self.emit('PLUS', left, self.const('1')); self.ret_to(left, 2)
        self.emit('PLUS', right, self.const('1')); self.ret_to(right, 2)
        self.goto(loop)
        self.emit('LAB', less); self.ram_imm(out, '-1'); self.goto(done)
        self.emit('LAB', greater); self.ram_imm(out, '1'); self.goto(done)
        self.emit('LAB', done)
        return out, 'val'

    def call_c_strchr(self, args, dest, line):
        if len(args) != 2:
            raise CompileError('strchr は引数2個です', line)
        source, _ = self.val(args[0]); wanted, _ = self.val(args[1])
        ptr, ch, out = self.tmp(), self.tmp(), dest or self.tmp()
        self.copy(ptr, source); self.ram_imm(out, '0')
        loop, found, done = self.newlabel(), self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit('RAMOK', ptr); self.ret_to(ch, 2)
        self.emit_jump(self.emit_if(ch, wanted), found, True)
        self.emit_jump(self.emit_if(ch, self.const('0')), done, True)
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)
        self.goto(loop)
        self.emit('LAB', found); self.copy(out, ptr); self.goto(done)
        self.emit('LAB', done)
        return out, ('ptr', 'val', ())

    def call_c_strstr(self, args, dest, line):
        if len(args) != 2:
            raise CompileError('strstr は引数2個です', line)
        haystack, _ = self.val(args[0]); needle, _ = self.val(args[1])
        start, hp, np, hc, nc = (self.tmp() for _ in range(5))
        out = dest or self.tmp(); self.copy(start, haystack); self.ram_imm(out, '0')
        first, compare, next_start, found, done = (self.newlabel() for _ in range(5))
        self.emit('RAMOK', needle); self.ret_to(nc, 2)
        empty_needle = self.emit_if(nc, self.const('0'))
        self.emit_jump(empty_needle, found, True)
        self.emit('LAB', first)
        self.emit('RAMOK', start); self.ret_to(hc, 2)
        self.emit_jump(self.emit_if(hc, self.const('0')), done, True)
        self.copy(hp, start); self.copy(np, needle)
        self.emit('LAB', compare)
        self.emit('RAMOK', np); self.ret_to(nc, 2)
        self.emit_jump(self.emit_if(nc, self.const('0')), found, True)
        self.emit('RAMOK', hp); self.ret_to(hc, 2)
        self.emit_jump(self.emit_if(hc, self.const('0')), next_start, True)
        self.emit_jump(self.emit_if(hc, nc), next_start, False)
        self.emit('PLUS', hp, self.const('1')); self.ret_to(hp, 2)
        self.emit('PLUS', np, self.const('1')); self.ret_to(np, 2)
        self.goto(compare)
        self.emit('LAB', next_start)
        self.emit('PLUS', start, self.const('1')); self.ret_to(start, 2)
        self.goto(first)
        self.emit('LAB', found); self.copy(out, start); self.goto(done)
        self.emit('LAB', done)
        return out, ('ptr', 'val', ())

    def call_c_string_mutator(self, name, args, dest, line):
        """Lower common C string copy/append routines to RAM cell loops."""
        expected = 3 if name in ('strncpy', 'strncat') else 2
        if len(args) != expected:
            raise CompileError(f'{name} は引数{expected}個です', line)
        dv, _ = self.val(args[0]); sv, _ = self.val(args[1])
        dst, src = self.tmp(), self.tmp()
        self.copy(dst, dv); self.copy(src, sv)
        out = dest or self.tmp(); self.copy(out, dst)

        if name in ('strcat', 'strncat'):
            scan, done_scan = self.newlabel(), self.newlabel()
            ch = self.tmp()
            self.emit('LAB', scan)
            self.emit('RAMOK', dst); self.ret_to(ch, 2)
            self.emit_jump(self.emit_if(ch, self.const('0')), done_scan, True)
            self.emit('PLUS', dst, self.const('1')); self.ret_to(dst, 2)
            self.goto(scan)
            self.emit('LAB', done_scan)

        if name in ('strcpy', 'strcat'):
            loop, done = self.newlabel(), self.newlabel()
            ch = self.tmp()
            self.emit('LAB', loop)
            self.emit('RAMOK', src); self.ret_to(ch, 2)
            self.emit(f'RAMIK {dst}"{ch}"')
            self.emit_jump(self.emit_if(ch, self.const('0')), done, True)
            self.emit('PLUS', dst, self.const('1')); self.ret_to(dst, 2)
            self.emit('PLUS', src, self.const('1')); self.ret_to(src, 2)
            self.goto(loop)
            self.emit('LAB', done)
            return out, ('ptr', 'val', ())

        count, index = self.val(args[2])[0], self.tmp()
        ended, ch = self.tmp(), self.tmp()
        self.ram_imm(index, '0'); self.ram_imm(ended, '0')
        loop, copy_zero, got_char, done = (self.newlabel() for _ in range(4))
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(index, count), done, False)
        if name == 'strncpy':
            self.emit_jump(self.emit_if(ended, self.const('1')), copy_zero, True)
        self.emit('RAMOK', src); self.ret_to(ch, 2)
        self.emit_jump(self.emit_if(ch, self.const('0')), got_char, True)
        if name == 'strncat':
            self.goto(done)
        else:
            self.ram_imm(ended, '1')
            self.goto(copy_zero)
        self.emit('LAB', got_char)
        self.emit('PLUS', src, self.const('1')); self.ret_to(src, 2)
        self.emit('LAB', copy_zero)
        self.emit(f'RAMIK {dst}"{ch}"')
        self.emit('PLUS', dst, self.const('1')); self.ret_to(dst, 2)
        self.emit('PLUS', index, self.const('1')); self.ret_to(index, 2)
        self.goto(loop)
        self.emit('LAB', done)
        if name == 'strncat':
            zero = self.const('0')
            self.emit(f'RAMIK {dst}"{zero}"')
        return out, ('ptr', 'val', ())

    def call_c_strncmp(self, args, dest, line):
        if len(args) != 3:
            raise CompileError('strncmp は引数3個です', line)
        av, _ = self.val(args[0]); bv, _ = self.val(args[1])
        limit, _ = self.val(args[2])
        left, right, index = self.tmp(), self.tmp(), self.tmp()
        self.copy(left, av); self.copy(right, bv); self.ram_imm(index, '0')
        out = dest or self.tmp(); self.ram_imm(out, '0')
        loop, unequal, less, done = (self.newlabel() for _ in range(4))
        ca, cb = self.tmp(), self.tmp()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(index, limit), done, False)
        self.emit('RAMOK', left); self.ret_to(ca, 2)
        self.emit('RAMOK', right); self.ret_to(cb, 2)
        self.emit_jump(self.emit_if(ca, cb), unequal, False)
        self.emit_jump(self.emit_if(ca, self.const('0')), done, True)
        self.emit('PLUS', left, self.const('1')); self.ret_to(left, 2)
        self.emit('PLUS', right, self.const('1')); self.ret_to(right, 2)
        self.emit('PLUS', index, self.const('1')); self.ret_to(index, 2)
        self.goto(loop)
        self.emit('LAB', unequal)
        self.emit_jump(self.emit_less(ca, cb), less, True)
        self.ram_imm(out, '1'); self.goto(done)
        self.emit('LAB', less); self.ram_imm(out, '-1')
        self.emit('LAB', done)
        return out, 'val'

    def call_c_atoi(self, args, dest, line):
        """Lower atoi/atol decimal parsing for native C byte strings."""
        if len(args) != 1:
            raise CompileError('atoi/atol は引数1個です', line)
        source, _ = self.val(args[0])
        ptr, ch, digit = self.tmp(), self.tmp(), self.tmp()
        value, negative = self.tmp(), self.tmp()
        out = dest or self.tmp()
        self.copy(ptr, source)
        self.ram_imm(value, '0'); self.ram_imm(negative, '0')

        skip_loop, skip_char, after_space = (self.newlabel() for _ in range(3))
        self.emit('LAB', skip_loop)
        self.emit('RAMOK', ptr); self.ret_to(ch, 2)
        whitespace = (9, 10, 11, 12, 13, 32)
        checks = [self.newlabel() for _ in whitespace]
        for code, next_check in zip(whitespace, checks):
            self.emit_jump(self.emit_if(ch, self.const(str(code))), skip_char, True)
            self.emit('LAB', next_check)
        self.goto(after_space)
        self.emit('LAB', skip_char)
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)
        self.goto(skip_loop)
        self.emit('LAB', after_space)

        sign_negative, sign_positive, digits = (self.newlabel() for _ in range(3))
        self.emit('RAMOK', ptr); self.ret_to(ch, 2)
        self.emit_jump(self.emit_if(ch, self.const('45')), sign_negative, True)
        self.emit_jump(self.emit_if(ch, self.const('43')), sign_positive, True)
        self.goto(digits)
        self.emit('LAB', sign_negative)
        self.ram_imm(negative, '1')
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)
        self.goto(digits)
        self.emit('LAB', sign_positive)
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)

        loop, done = self.newlabel(), self.newlabel()
        product = self.tmp()
        self.emit('LAB', loop)
        self.emit('RAMOK', ptr); self.ret_to(ch, 2)
        self.emit_jump(self.emit_less(ch, self.const('48')), done, True)
        self.emit_jump(self.emit_less(self.const('57'), ch), done, True)
        self.emit('MYEPT', ch, self.const('48')); self.ret_to(digit, 2)
        self.emit('MTP', value, self.const('10')); self.ret_to(product, 2)
        self.emit('PLUS', product, digit); self.ret_to(value, 2)
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)
        self.goto(loop)
        self.emit('LAB', done)
        positive, finish = self.newlabel(), self.newlabel()
        self.emit_jump(self.emit_if(negative, self.const('1')), positive, False)
        self.emit('MYEPT', self.const('0'), value); self.ret_to(out, 2)
        self.goto(finish)
        self.emit('LAB', positive)
        self.copy(out, value)
        self.emit('LAB', finish)
        return out, 'val'

    def call_c_memory(self, name, args, dest, line):
        """Expand the byte-oriented C memory primitives into SILK OS RAM loops."""
        if len(args) != 3:
            raise CompileError(f'{name} は引数3個です', line)
        dv, _ = self.val(args[0]); sv, _ = self.val(args[1]); nv, _ = self.val(args[2])
        dst, src, count = (self.tmp() for _ in range(3))
        self.copy(dst, dv); self.copy(src, sv); self.copy(count, nv)
        out = dest or self.tmp()
        one, zero = self.const('1'), self.const('0')
        if name in ('memcpy', 'memmove'):
            self.copy(out, dst)
            if name == 'memmove':
                self._emit_memmove(src, dst, count, one, zero)
            else:
                self._emit_copy_loop(src, dst, count, one, zero)
            return out, ('ptr', 'val', ())
        if name == 'memset':
            value = self.tmp()
            self.emit('MOD', sv, self.const('256')); self.ret_to(value, 2)
            keep, normalized = self.newlabel(), self.newlabel()
            self.emit_jump(self.emit_less(value, zero), normalized, False)
            self.emit('PLUS', value, self.const('256')); self.ret_to(value, 2)
            self.goto(keep)
            self.emit('LAB', normalized)
            self.emit('LAB', keep)
            idx = self.tmp(); self.ram_imm(idx, '0')
            loop, done = self.newlabel(), self.newlabel()
            self.emit('LAB', loop)
            self.emit_jump(self.emit_less(idx, count), done, False)
            addr = self.tmp(); self.emit('PLUS', dst, idx); self.ret_to(addr, 2)
            self.emit(f'RAMIK {addr}"{value}"')
            self.emit('PLUS', idx, one); self.ret_to(idx, 2); self.goto(loop)
            self.emit('LAB', done)
            self.copy(out, dst)
            return out, ('ptr', 'val', ())
        idx, left, right = self.tmp(), self.tmp(), self.tmp()
        result = out
        self.ram_imm(idx, '0'); self.ram_imm(result, '0')
        loop, unequal, less, done = self.newlabel(), self.newlabel(), self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(idx, count), done, False)
        da, sa = self.tmp(), self.tmp()
        self.emit('PLUS', dst, idx); self.ret_to(da, 2)
        self.emit('PLUS', src, idx); self.ret_to(sa, 2)
        self.emit('RAMOK', da); self.ret_to(left, 2)
        self.emit('RAMOK', sa); self.ret_to(right, 2)
        self.emit_jump(self.emit_if(left, right), unequal, False)
        self.emit('PLUS', idx, one); self.ret_to(idx, 2); self.goto(loop)
        self.emit('LAB', unequal)
        self.emit_jump(self.emit_less(left, right), less, True)
        self.ram_imm(result, '1'); self.goto(done)
        self.emit('LAB', less); self.ram_imm(result, '-1'); self.goto(done)
        self.emit('LAB', done)
        return result, 'val'

    def call_c_type(self, name, args, dest, line):
        """Lower the ASCII C90 ctype operations to existing SILK comparisons."""
        if len(args) != 1:
            raise CompileError(f'{name} は引数1個です', line)
        value, _ = self.val(args[0])
        out = dest or self.tmp()
        if name in ('tolower', 'toupper'):
            done = self.newlabel()
            ranges = ((65, 90),) if name == 'tolower' else ((97, 122),)
            for low, high in ranges:
                outside = self.newlabel()
                self.emit_jump(self.emit_less(value, self.const(str(low))), outside, True)
                self.emit_jump(self.emit_less(self.const(str(high)), value), outside, True)
                self.emit('PLUS' if name == 'tolower' else 'MYEPT', value, self.const('32'))
                self.ret_to(out, 2)
                self.goto(done)
                self.emit('LAB', outside)
            self.copy(out, value)
            self.emit('LAB', done)
            return out, 'val'

        yes, done = self.newlabel(), self.newlabel()
        ranges = {
            'isdigit': ((48, 57),),
            'isupper': ((65, 90),),
            'islower': ((97, 122),),
            'isalpha': ((65, 90), (97, 122)),
            'isalnum': ((48, 57), (65, 90), (97, 122)),
            'isprint': ((32, 126),),
            'isgraph': ((33, 126),),
            'isxdigit': ((48, 57), (65, 70), (97, 102)),
            'iscntrl': ((0, 31), (127, 127)),
            'isspace': tuple((c, c) for c in (9, 10, 11, 12, 13, 32)),
        }.get(name)
        if name == 'ispunct':
            for low, high in ((33, 47), (58, 64), (91, 96), (123, 126)):
                self._emit_c_range(value, low, high, yes)
        elif ranges is not None:
            for low, high in ranges:
                self._emit_c_range(value, low, high, yes)
        else:
            raise CompileError(f'{name} はsilk-osで未対応です', line)
        self.ram_imm(out, '0'); self.goto(done)
        self.emit('LAB', yes); self.ram_imm(out, '1')
        self.emit('LAB', done)
        return out, 'val'

    def _emit_c_range(self, value, low, high, label):
        outside = self.newlabel()
        self.emit_jump(self.emit_less(value, self.const(str(low))), outside, True)
        self.emit_jump(self.emit_less(self.const(str(high)), value), outside, True)
        self.goto(label)
        self.emit('LAB', outside)

    def _emit_copy_loop(self, src, dst, count, one, zero):
        idx, value = self.tmp(), self.tmp()
        self.ram_imm(idx, '0')
        loop, done = self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(idx, count), done, False)
        sa, da = self.tmp(), self.tmp()
        self.emit('PLUS', src, idx); self.ret_to(sa, 2)
        self.emit('PLUS', dst, idx); self.ret_to(da, 2)
        self.emit('RAMOK', sa); self.ret_to(value, 2)
        self.emit(f'RAMIK {da}"{value}"')
        self.emit('PLUS', idx, one); self.ret_to(idx, 2); self.goto(loop)
        self.emit('LAB', done)

    def _emit_memmove(self, src, dst, count, one, zero):
        """Copy backward only when dst starts inside the source range."""
        forward, backward, done = self.newlabel(), self.newlabel(), self.newlabel()
        self.emit_jump(self.emit_less(src, dst), forward, False)
        src_end = self.tmp()
        self.emit('PLUS', src, count); self.ret_to(src_end, 2)
        self.emit_jump(self.emit_less(dst, src_end), backward, True)
        self.goto(forward)
        self.emit('LAB', backward)
        index = self.tmp(); self.copy(index, count)
        loop, back_done = self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(zero, index), back_done, False)
        self.emit('MYEPT', index, one); self.ret_to(index, 2)
        sa, da, value = self.tmp(), self.tmp(), self.tmp()
        self.emit('PLUS', src, index); self.ret_to(sa, 2)
        self.emit('PLUS', dst, index); self.ret_to(da, 2)
        self.emit('RAMOK', sa); self.ret_to(value, 2)
        self.emit(f'RAMIK {da}"{value}"')
        self.goto(loop)
        self.emit('LAB', back_done)
        self.goto(done)
        self.emit('LAB', forward)
        self._emit_copy_loop(src, dst, count, one, zero)
        self.emit('LAB', done)

    def emit_heap_routines(self):
        zero = self.const('0'); one = self.const('1')
        used = self.heap_used
        if used & {'malloc', 'calloc', 'realloc'}:
            c = self.heap_cells('alloc')
            N, Z, R, RET, T, F = (c[k] for k in ('n', 'z', 'r', 'ret', 't', 'f'))
            Lc, Lchk, Lfail = self.newlabel(), self.newlabel(), self.newlabel()
            self.emit('LAB', 'RT_ALLOC')
            self.emit('PLUS', N, one); self.ret_to(T, 2)                  # ヘッダ1セル分を足す
            self.emit_jump(self.emit_if(Z, one, F), Lc, True)
            self.emit('HALLOC', T); self.ret_to(R, 2)
            self.goto(Lchk)
            self.emit('LAB', Lc)
            self.emit('HCALLOC', T); self.ret_to(R, 2)
            self.emit('LAB', Lchk)
            self.emit('PLUS', R, zero); self.ret_to(R, 2)                  # 失敗時の空文字を0へ
            self.emit_jump(self.emit_if(R, zero, F), Lfail, True)
            self.emit(f'RAMIK {R}"{N}"')                                   # ヘッダ = ユーザーサイズ
            self.emit('PLUS', R, one); self.ret_to(R, 2)
            self.emit('JMP', RET)
            self.emit('LAB', Lfail)
            self.ram_imm(R, '0')
            self.emit('JMP', RET)
        if used & {'free', 'realloc'}:
            c = self.heap_cells('free')
            P, RET, H, T, O, F = (c[k] for k in ('p', 'ret', 'h', 't', 'o', 'f'))
            Lend = self.newlabel()
            self.emit('LAB', 'RT_FREE')
            self.emit_jump(self.emit_if(P, zero, F), Lend, True)           # free(NULL)
            self.emit('MYEPT', P, one); self.ret_to(H, 2)
            self.emit('RAMOK', H); self.ret_to(O, 2)
            self.emit('PLUS', O, one); self.ret_to(T, 2)
            self.emit('HFREE', H, T)
            self.emit('LAB', Lend)
            self.emit('JMP', RET)
        if 'realloc' in used:
            c = self.heap_cells('realloc')
            P, N, R, RET, OLD, I, SA, DA, TMP, F, H = (c[k] for k in ('p', 'n', 'r', 'ret', 'old', 'i', 'sa', 'da', 'tmp', 'f', 'h'))
            a, f = self.heap_cells('alloc'), self.heap_cells('free')
            L_new, L_zero, L_grow, L_loop, L_done = (self.newlabel() for _ in range(5))
            self.emit('LAB', 'RT_REALLOC')
            self.emit_jump(self.emit_if(P, zero, F), L_new, True)         # realloc(NULL,n)
            self.emit_jump(self.emit_if(N, zero, F), L_zero, True)        # realloc(p,0)
            self.emit('MYEPT', P, one); self.ret_to(H, 2)
            self.emit('RAMOK', H); self.ret_to(OLD, 2)                    # 元のユーザーサイズ
            self.emit_jump(self.emit_less(OLD, N, F), L_grow, True)
            self.copy(R, P)                                               # 縮小・同サイズ: そのまま
            self.emit('JMP', RET)
            self.emit('LAB', L_grow)
            self.copy(a['n'], N); self.ram_imm(a['z'], '0')
            self.rt_call('alloc', 'RT_ALLOC')
            self.copy(R, a['r'])
            self.emit_jump(self.emit_if(R, zero, F), L_done, True)        # 確保失敗: 旧領域維持して0
            self.ram_imm(I, '0')
            self.emit('LAB', L_loop)
            Lcopied = self.newlabel()
            self.emit_jump(self.emit_if(I, OLD, F), Lcopied, True)
            self.emit('PLUS', P, I); self.ret_to(SA, 2)
            self.emit('PLUS', R, I); self.ret_to(DA, 2)
            self.emit('RAMOK', SA); self.ret_to(TMP, 2)
            self.emit(f'RAMIK {DA}"{TMP}"')
            self.emit('PLUS', I, one); self.ret_to(I, 2)
            self.goto(L_loop)
            self.emit('LAB', Lcopied)
            self.copy(f['p'], P)
            self.rt_call('free', 'RT_FREE')
            self.emit('LAB', L_done)
            self.emit('JMP', RET)
            self.emit('LAB', L_zero)
            self.copy(f['p'], P)
            self.rt_call('free', 'RT_FREE')
            self.ram_imm(R, '0')
            self.emit('JMP', RET)
            self.emit('LAB', L_new)
            self.copy(a['n'], N); self.ram_imm(a['z'], '0')
            self.rt_call('alloc', 'RT_ALLOC')
            self.copy(R, a['r'])
            self.emit('JMP', RET)

    def write_routine(self, s):
        """RAM[s.addr + widx] = wval を行う共有ルーチン。範囲外は何もせず戻る。"""
        self.emit_dispatch(s.w, [(k, s.addr + k) for k in range(s.size)])

    def emit_dispatch(self, w, targets):
        """widx が targets の key と一致する宛先へ wval を書く共有ルーチン(比較ディスパッチ)。
        targets は key 昇順の [(key, 宛先アドレス)]。一致なしなら何もせず戻る。"""
        widx, wval, wret, wlab, wtmp = w
        self.emit('LAB', wlab)
        if not targets:
            self.emit('JMP', wret)
            return
        if self.dispatch == 'linear':
            for key, dst in targets:
                nxt = self.newlabel()
                self.ram_imm(self.jsaddr(), nxt)
                self.emit('JF', widx, self.const(key), self.jsaddr())
                self.copy(dst, wval)
                self.emit('JMP', wret)
                self.emit('LAB', nxt)
            self.emit('JMP', wret)
            return

        def rec(lo, hi):                          # 二分探索 [lo, hi)
            if hi - lo == 1:
                self.emit('JF', widx, self.const(targets[lo][0]), wret)   # 違えばそのまま戻る
                self.copy(targets[lo][1], wval)
                self.emit('JMP', wret)
                return
            mid, right = (lo + hi) // 2, self.newlabel()
            self.emit('DEKAI', widx, self.const(targets[mid][0]))
            self.ret_to(wtmp, 2)
            self.ram_imm(self.jsaddr(), right)
            self.emit('JF', wtmp, self.const('TRUE'), self.jsaddr())   # widx >= key -> 右へ
            rec(lo, mid)
            self.emit('LAB', right)
            rec(mid, hi)
        rec(0, len(targets))

    # ------------------------------------------------------------ statements
    def block_body(self, blk):
        self.scopes.append({})
        for s in blk[1]:
            self.stmt(s)
        self.scopes.pop()

    def zero_of(self, ty):
        if is_ptr(ty):
            return '0'                                     # NULL
        return {'val': '0', 'float': '0', 'bool': 'FALSE'}.get(ty)       # str は最初から空

    def elems(self, ty, dims, off):
        """集合体の直下の要素 [(型, 次元, オフセット)] を並び順に返す。"""
        if dims:
            stride = prod(dims[1:]) * esize(ty)
            return [(ty, dims[1:], off + i * stride) for i in range(dims[0])]
        sd = ty[1]
        fields = list(sd.fields.values())
        if sd.is_union:
            fields = fields[:1]   # C の共用体初期化は最初のメンバのみ
        return [(f.ty, f.dims, off + sd.offsets[f.name]) for f in fields]

    def cells(self, ty, dims, off=0):
        """領域内のスカラセルを (オフセット, スカラ型) でメモリ順に列挙する。"""
        if not dims and is_scalar(ty):
            yield off, ty
            return
        for et, ed, eo in self.elems(ty, dims, off):
            yield from self.cells(et, ed, eo)

    def consume(self, items, pos, ty, dims, off, vals, line):
        """初期化リスト items[pos:] から (ty,dims) を埋める(ブレース省略対応)。次の pos を返す。"""
        for et, ed, eo in self.elems(ty, dims, off):
            if pos >= len(items):
                return pos
            it = items[pos]
            if not ed and is_scalar(et):
                if it[0] == 'initlist':                 # int x = {1} 形式
                    it = it[1][0] if it[1] else None
                if it is not None:
                    vals[eo] = it
                pos += 1
            elif it[0] == 'initlist':
                if self.consume(it[1], 0, et, ed, eo, vals, line) < len(it[1]):
                    raise CompileError('初期化子が多すぎます', line)
                pos += 1
            else:
                pos = self.consume(items, pos, et, ed, eo, vals, line)
        return pos

    def decl(self, d):
        _, ty, name, dims, init, line = d[:6]
        readonly = bool(d[6]) if len(d) > 6 else False
        static_storage = bool(d[7]) if len(d) > 7 else False
        static_storage = static_storage and not self.in_globals
        predeclared = self.predeclared_globals.get(name) if self.in_globals else None
        self.reset_tmp()

        # A block-scope static object has program lifetime and must not be part
        # of the automatic activation snapshot. Its initializer is evaluated
        # exactly once, guarded by a process-lifetime cell.
        static_guard = None
        static_skip = None
        saved_owner = self.alloc_owner
        if static_storage:
            self.alloc_owner = None
        if predeclared is not None:
            addr = predeclared.addr
        elif dims is None and is_scalar(ty):
            addr = self.alloc(1, name, track=not static_storage)
            if static_storage:
                static_guard = self.alloc(1, name + '.<static-init-guard>', track=False)
        else:
            dims = list(dims or [])
            total = esize(ty) * prod(dims)
            addr = self.alloc(total, name, track=not static_storage)
            if static_storage:
                static_guard = self.alloc(1, name + '.<static-init-guard>', track=False)
        if static_storage:
            self.alloc_owner = saved_owner
            static_skip = self.newlabel()
            self.ram_imm(self.jsaddr(), static_skip)
            self.emit('JT', static_guard, self.const('1'), self.jsaddr())

        if dims is None and is_scalar(ty):                     # scalar (including pointers)
            if init is not None:
                if init[0] == 'initlist':
                    if len(init[1]) != 1:
                        raise CompileError('スカラ初期化子は1要素にしてください', line)
                    init = init[1][0]
                a, _ = self.val(init, dest=addr)
                self.copy(addr, a)
            elif self.in_globals or static_storage:
                zero = self.zero_of(ty)
                if zero is not None:
                    self.ram_imm(addr, zero)
            elif readonly:
                raise CompileError('const 変数には初期化子が必要です', line)
            if predeclared is None:
                self.declare(name, Sym('var', addr, ty, readonly=readonly), line)
        else:
            dims = list(dims or [])
            if init is not None:
                if init[0] != 'initlist':
                    raise CompileError('配列/構造体の初期化には {…} が必要です', line)
                vals = {}
                if self.consume(init[1], 0, ty, dims, 0, vals, line) < len(init[1]):
                    raise CompileError('初期化子が多すぎます', line)
                for off, t in self.cells(ty, dims):
                    e = vals.get(off)
                    self.reset_tmp()
                    if e is not None:
                        a, _ = self.val(e, dest=addr + off)
                        self.copy(addr + off, a)
                    elif self.zero_of(t) is not None:
                        self.ram_imm(addr + off, self.zero_of(t))
            elif self.in_globals or static_storage:
                for off, t in self.cells(ty, dims):
                    if self.zero_of(t) is not None:
                        self.ram_imm(addr + off, self.zero_of(t))
            sym = Sym('agg', addr, ty, esize(ty) * prod(dims), dims, readonly=readonly)
            sym.name = name
            if predeclared is None:
                self.declare(name, sym, line)

        if static_storage:
            self.ram_imm(static_guard, '1')
            self.emit('LAB', static_skip)

    def stmt(self, s):
        k = s[0]
        self.reset_tmp()
        if k == 'block':
            self.block_body(s)
        elif k == 'decls':
            for d in s[1]:
                self.decl(d)
        elif k == 'expr':
            e = s[1]
            if e[0] == 'incdec' and e[3]:
                e = ('incdec', e[1], e[2], False, e[4])
            if e[0] == 'call' and e[1] in self.prog.funcs:
                self.call_user(e, None, want=False)
            else:
                self.expr(e)
        elif k == 'empty':
            pass
        elif k == 'if':
            _, c, th, el, _ = s
            Lelse, Lend = self.newlabel(), self.newlabel()
            self.jump_if(c, Lelse, False)
            self.stmt(th)
            if el:
                self.goto(Lend)
                self.emit('LAB', Lelse)
                self.stmt(el)
                self.emit('LAB', Lend)
            else:
                self.emit('LAB', Lelse)
        elif k == 'while':
            Ltop, Lend = self.newlabel(), self.newlabel()
            self.emit('LAB', Ltop)
            self.jump_if(s[1], Lend, False)
            self.ctx.loops.append((Lend, Ltop))
            self.ctx.breaks.append(Lend)
            self.stmt(s[2])
            self.ctx.breaks.pop()
            self.ctx.loops.pop()
            self.goto(Ltop)
            self.emit('LAB', Lend)
        elif k == 'dowhile':
            Ltop, Lcont, Lend = self.newlabel(), self.newlabel(), self.newlabel()
            self.emit('LAB', Ltop)
            self.ctx.loops.append((Lend, Lcont))
            self.ctx.breaks.append(Lend)
            self.stmt(s[1])
            self.ctx.breaks.pop()
            self.ctx.loops.pop()
            self.emit('LAB', Lcont)
            self.reset_tmp()
            self.jump_if(s[2], Ltop, True)
            self.emit('LAB', Lend)
        elif k == 'for':
            _, init, cond, step, body, _ = s
            self.scopes.append({})
            if init:
                self.stmt(init)
            Ltop, Lcont, Lend = self.newlabel(), self.newlabel(), self.newlabel()
            self.emit('LAB', Ltop)
            if cond:
                self.reset_tmp()
                self.jump_if(cond, Lend, False)
            self.ctx.loops.append((Lend, Lcont))
            self.ctx.breaks.append(Lend)
            self.stmt(body)
            self.ctx.breaks.pop()
            self.ctx.loops.pop()
            self.emit('LAB', Lcont)
            if step:
                self.stmt(('expr', step, s[-1]))
            self.goto(Ltop)
            self.emit('LAB', Lend)
            self.scopes.pop()
        elif k == 'break':
            if not self.ctx.breaks:
                raise CompileError('ループ/ switch 外の break', s[1])
            self.goto(self.ctx.breaks[-1])
        elif k == 'continue':
            if not self.ctx.loops:
                raise CompileError('ループ外の continue', s[1])
            self.goto(self.ctx.loops[-1][1])
        elif k == 'switch':
            value, body, line = s[1], s[2], s[3]
            a, _ = self.val(value)
            cases, defaults = self.collect_switch_cases(body)
            keys = set()
            for case in cases:
                key = case[1]
                if key in keys:
                    raise CompileError(f'switch の case {key!r} が重複しています', case[-1])
                keys.add(key)
            if len(defaults) > 1:
                raise CompileError('switch に default が複数あります', defaults[1][-1])
            end = self.newlabel()
            case_labels = {id(node): self.newlabel() for node in cases + defaults}
            self.current_cases.update(case_labels)
            for case in cases:
                target = case_labels[id(case)]
                self.ram_imm(self.jsaddr(), target)
                self.emit('JT', a, self.const(case[1]), self.jsaddr())
            if defaults:
                self.goto(case_labels[id(defaults[0])])
            else:
                self.goto(end)
            self.ctx.breaks.append(end)
            self.stmt(body)
            self.ctx.breaks.pop()
            self.emit('LAB', end)
        elif k == 'case':
            self.emit('LAB', self.current_cases.get(id(s), self.newlabel()))
            self.stmt(s[2])
        elif k == 'default':
            self.emit('LAB', self.current_cases.get(id(s), self.newlabel()))
            self.stmt(s[1])
        elif k == 'label':
            self.emit('LAB', self.current_labels[s[1]])
            self.stmt(s[2])
        elif k == 'goto':
            self.goto(self.current_labels[s[1]])
        elif k == 'return':
            e, line = s[1], s[2]
            c = self.ctx
            if c.is_main:
                if e is not None:
                    status, _ = self.val(e)
                    self.emit('EXIT', status) if self.target in ('silk-ext1', 'silk-os') else self.emit('EXIT')
                else:
                    self.emit('EXIT')
            else:
                if e is not None:
                    if c.ret_ty == 'void':
                        raise CompileError('void 関数が値を返しています', line)
                    a, _ = self.val(e, dest=c.retval)
                    self.copy(c.retval, a)
                self.emit('JMP', c.retslot)
        else:
            raise CompileError(f'未対応の文 {k}')

    # ------------------------------------------------------------ jumps
    def jump_if(self, n, label, sense):
        """n が sense(True/False) のとき label へ飛ぶ。&& || は短絡評価。"""
        k = n[0]
        if k == 'not':
            return self.jump_if(n[1], label, not sense)
        if k == 'bin' and n[1] in ('&&', '||'):
            is_and = n[1] == '&&'
            if is_and != sense:                  # (&&,False) か (||,True): どちらかで飛ぶ
                self.jump_if(n[2], label, sense)
                self.reset_tmp()
                self.jump_if(n[3], label, sense)
            else:                                # (&&,True) か (||,False)
                skip = self.newlabel()
                self.jump_if(n[2], skip, not sense)
                self.reset_tmp()
                self.jump_if(n[3], label, sense)
                self.emit('LAB', skip)
            return
        if k == 'bin' and n[1] in ('==', '!='):
            a, _ = self.val(n[2])
            b, _ = self.val(n[3])
            want_eq = (n[1] == '==') == sense    # 等しいときに飛ぶ?
            self.ram_imm(self.jsaddr(), label)
            self.emit('JT' if want_eq else 'JF', a, b, self.jsaddr())
            return
        a, t = self.val(n)
        a, _ = self.as_bool(a, t)
        self.ram_imm(self.jsaddr(), label)
        self.emit('JT' if sense else 'JF', a, self.const('TRUE'), self.jsaddr())

    # ------------------------------------------------------------ expressions
    def val(self, n, dest=None):
        a, t = self.expr(n, dest)
        if a is None:
            raise CompileError('値を返さない関数の結果は使えません', n[-1])
        return a, t

    def as_bool(self, a, t):
        if t == 'bool':
            return a, t
        out = self.tmp()
        self.emit('IF', a, self.const('0'))
        self.ret_to(out, 2)
        self.emit('IF', out, self.const('FALSE'))
        self.ret_to(out, 2)
        return out, 'bool'

    def lnot(self, a, t, dest):
        out = dest or self.tmp()
        self.emit('IF', a, self.const('FALSE' if t == 'bool' else '0'))
        self.ret_to(out, 2)
        return out, 'bool'

    def emit_jump(self, cond, label, sense=True):
        self.ram_imm(self.jsaddr(), label)
        self.emit('JT' if sense else 'JF', cond, self.const('TRUE'), self.jsaddr())

    def emit_if(self, a, b, dest=None):
        out = dest or self.tmp()
        self.emit('IF', a, b)
        self.ret_to(out, 2)
        return out

    def emit_less(self, a, b, dest=None):
        out = dest or self.tmp()
        self.emit('DEKAI', a, b)
        self.ret_to(out, 2)
        return out

    def integer_div(self, a, b, dest):
        """C の整数除算(0方向への切り捨て)。SILK DIV自体は小数除算。"""
        aa, bb = self.tmp(), self.tmp()
        na, nb, same, rem, numer = (self.tmp() for _ in range(5))
        self.copy(aa, a); self.copy(bb, b)
        self.ram_imm(na, 'FALSE'); self.ram_imm(nb, 'FALSE')
        zero, done, neg_a = self.newlabel(), self.newlabel(), self.newlabel()
        # 0除算は ANSI C では未定義だが SILK の安全な互換値0にする。
        self.emit('IF', bb, self.const('0')); self.ret_to(same, 2)
        self.emit_jump(same, zero, True)
        self.emit('DEKAI', aa, self.const('0')); self.ret_to(same, 2)
        self.emit_jump(same, neg_a, True)
        # A の符号反転
        lab_after_a = self.newlabel()
        self.goto(lab_after_a)
        self.emit('LAB', neg_a)
        self.ram_imm(na, 'TRUE')
        self.emit('MYEPT', self.const('0'), aa); self.ret_to(aa, 2)
        self.emit('LAB', lab_after_a)
        self.emit('DEKAI', bb, self.const('0')); self.ret_to(same, 2)
        lab_neg_b = self.newlabel(); lab_after_b = self.newlabel()
        self.emit_jump(same, lab_neg_b, True)
        self.goto(lab_after_b)
        self.emit('LAB', lab_neg_b)
        self.ram_imm(nb, 'TRUE')
        self.emit('MYEPT', self.const('0'), bb); self.ret_to(bb, 2)
        self.emit('LAB', lab_after_b)
        self.emit('MOD', aa, bb); self.ret_to(rem, 2)
        self.emit('MYEPT', aa, rem); self.ret_to(numer, 2)
        self.emit('DIV', numer, bb); self.ret_to(dest, 2)
        self.emit('IF', na, nb); self.ret_to(same, 2)
        self.emit_jump(same, done, True)
        self.emit('MYEPT', self.const('0'), dest); self.ret_to(dest, 2)
        self.goto(done)
        self.emit('LAB', zero)
        self.ram_imm(dest, '0')
        self.emit('LAB', done)
        # 関数内の内部ラベルは通常ラベルと同じLAB/JMP名前空間を使う。
        return dest

    def integer_mod(self, a, b, dest):
        """C の剰余。結果の符号は被除数に合わせる。"""
        aa, bb, neg, cond, rem = (self.tmp() for _ in range(5))
        self.copy(aa, a); self.copy(bb, b)
        self.ram_imm(neg, 'FALSE')
        isneg, done = self.newlabel(), self.newlabel()
        self.emit('DEKAI', aa, self.const('0')); self.ret_to(cond, 2)
        self.emit_jump(cond, isneg, True)
        after_a = self.newlabel(); self.goto(after_a)
        self.emit('LAB', isneg)
        self.ram_imm(neg, 'TRUE')
        self.emit('MYEPT', self.const('0'), aa); self.ret_to(aa, 2)
        self.emit('LAB', after_a)
        # abs(divisor) を使用
        isneg_b = self.newlabel(); after_b = self.newlabel()
        self.emit('DEKAI', bb, self.const('0')); self.ret_to(cond, 2)
        self.emit_jump(cond, isneg_b, True)
        self.goto(after_b)
        self.emit('LAB', isneg_b)
        self.emit('MYEPT', self.const('0'), bb); self.ret_to(bb, 2)
        self.emit('LAB', after_b)
        self.emit('MOD', aa, bb); self.ret_to(rem, 2)
        self.emit('IF', neg, self.const('TRUE')); self.ret_to(cond, 2)
        skip = self.newlabel(); self.emit_jump(cond, skip, False)
        self.emit('MYEPT', self.const('0'), rem); self.ret_to(rem, 2)
        self.emit('LAB', skip)
        self.copy(dest, rem)
        # 0除算はCでは未定義だがSILK MODに合わせNaNを残す。
        self.emit('LAB', done)
        return dest

    def signed_32(self, value):
        """32bit 2の補数として符号付き値に正規化する。"""
        threshold = self.const('2147483648')
        is_eq = self.emit_if(value, threshold)
        neg = self.newlabel(); done = self.newlabel()
        self.emit_jump(is_eq, neg, True)
        greater = self.emit_less(threshold, value)
        self.emit_jump(greater, neg, True)
        self.goto(done)
        self.emit('LAB', neg)
        self.emit('MYEPT', value, self.const('4294967296'))
        self.ret_to(value, 2)
        self.emit('LAB', done)
        return value

    def bitwise(self, op, left, right, dest):
        """SILK の基本演算だけで32bit整数の &, |, ^ を合成する。"""
        a, b, result, place = (self.tmp() for _ in range(4))
        abit, bbit, tmp, cond = (self.tmp() for _ in range(4))
        self.copy(a, left); self.copy(b, right)
        self.emit('MOD', a, self.const('4294967296')); self.ret_to(a, 2)
        self.emit('MOD', b, self.const('4294967296')); self.ret_to(b, 2)
        self.ram_imm(result, '0'); self.ram_imm(place, '1')
        for _ in range(32):
            self.emit('MOD', a, self.const('2')); self.ret_to(abit, 2)
            self.emit('MOD', b, self.const('2')); self.ret_to(bbit, 2)
            add, skip = self.newlabel(), self.newlabel()
            if op == '&':
                c = self.emit_if(abit, self.const('1'))
                self.emit_jump(c, skip, False)
                c = self.emit_if(bbit, self.const('1'))
                self.emit_jump(c, add, True)
                self.goto(skip)
            elif op == '|':
                c = self.emit_if(abit, self.const('1'))
                self.emit_jump(c, add, True)
                c = self.emit_if(bbit, self.const('1'))
                self.emit_jump(c, add, True)
                self.goto(skip)
            else:  # XOR
                c = self.emit_if(abit, bbit)
                self.emit_jump(c, skip, True)
                self.goto(add)
            self.emit('LAB', add)
            self.emit('PLUS', result, place); self.ret_to(result, 2)
            self.emit('LAB', skip)
            self.emit('MYEPT', a, abit); self.ret_to(tmp, 2)
            self.emit('DIV', tmp, self.const('2')); self.ret_to(a, 2)
            self.emit('MYEPT', b, bbit); self.ret_to(tmp, 2)
            self.emit('DIV', tmp, self.const('2')); self.ret_to(b, 2)
            self.emit('MTP', place, self.const('2')); self.ret_to(place, 2)
        self.copy(dest, result)
        self.signed_32(dest)
        return dest, 'val'

    def bitnot(self, src, dest):
        a = self.tmp()
        self.copy(a, src)
        self.emit('MOD', a, self.const('4294967296')); self.ret_to(a, 2)
        self.emit('MYEPT', self.const('4294967295'), a); self.ret_to(dest, 2)
        self.signed_32(dest)
        return dest, 'val'

    def shift(self, op, value, count, dest):
        """32bit shift。右シフトはSILK上で再現可能な論理右シフトとして定義。"""
        v, n, rem, tmp = (self.tmp() for _ in range(4))
        self.copy(v, value); self.copy(n, count)
        self.emit('MOD', v, self.const('4294967296')); self.ret_to(v, 2)
        zero = self.newlabel(); top = self.newlabel(); end = self.newlabel()
        neg = self.emit_less(n, self.const('0'))
        self.emit_jump(neg, zero, True)
        too_big = self.emit_less(self.const('31'), n)
        self.emit_jump(too_big, zero, True)
        self.emit('LAB', top)
        eqzero = self.emit_if(n, self.const('0'))
        self.emit_jump(eqzero, end, True)
        if op == '<<':
            self.emit('MTP', v, self.const('2')); self.ret_to(v, 2)
            self.emit('MOD', v, self.const('4294967296')); self.ret_to(v, 2)
        else:
            self.emit('MOD', v, self.const('2')); self.ret_to(rem, 2)
            self.emit('MYEPT', v, rem); self.ret_to(tmp, 2)
            self.emit('DIV', tmp, self.const('2')); self.ret_to(v, 2)
        self.emit('MYEPT', n, self.const('1')); self.ret_to(n, 2)
        self.goto(top)
        self.emit('LAB', zero)
        self.ram_imm(v, '0')
        self.emit('LAB', end)
        self.copy(dest, v)
        self.signed_32(dest)
        return dest, 'val'

    def expression_type(self, n):
        """sizeof 用の副作用を起こさない簡易型推論。戻り値は (型, 次元)。"""
        k = n[0]
        if k == 'var':
            try:
                sym = self.lookup(n[1], n[-1])
            except CompileError:
                if n[1] in getattr(self.prog, 'enums', {}):
                    return 'val', ()
                raise
            return sym.ty, tuple(sym.dims) if sym.kind == 'agg' else ()
        if k in ('num',):
            return ('float' if '.' in n[1] else 'val'), ()
        if k == 'str':
            return ('val', (len(n[1].encode('utf-8')) + 1,)) if self.native_char else ('str', ())
        if k == 'chr':
            return 'val', ()
        if k == 'bool':
            return 'bool', ()
        if k == 'cast':
            return n[1], n[2]
        if k == 'sizeof_type' or k == 'sizeof_expr':
            return 'val', ()
        if k == 'addr':
            ty, dims = self.expression_type(n[1])
            return ('ptr', ty, dims), ()
        if k == 'deref':
            ty, dims = self.expression_type(n[1])
            return (ty[1], ty[2]) if is_ptr(ty) else ('val', ())
        if k == 'index':
            ty, dims = self.expression_type(n[1])
            if dims:
                return ty, tuple(dims[1:])
            if is_ptr(ty):
                return ty[1], tuple(ty[2])
            return ty, ()
        if k == 'member':
            ty, dims = self.expression_type(n[1])
            if is_ptr(ty):
                ty = ty[1]
            if is_struct(ty):
                f = ty[1].fields.get(n[2])
                if f:
                    return f.ty, tuple(f.dims)
            return 'val', ()
        if k == 'call':
            if n[1] in self.prog.funcs:
                return self.prog.funcs[n[1]].ret, ()
            if n[1] in INTRINSICS:
                return INTRINSICS[n[1]][3], ()
            if n[1] in ('TVSIZE', 'tvsize', 'TVHEIGHT', 'tvheight'):
                return 'val', ()
            if n[1] in ('PENDOT', 'pendot'):
                return 'void', ()
            if n[1] in ('strcpy', 'strncpy', 'strcat', 'strncat'):
                return ('ptr', 'val', ()), ()
            if n[1] == 'strncmp':
                return 'val', ()
            if n[1] == 'fgets':
                return ('ptr', 'val', ()), ()
            if n[1] in ('scanf', 'fscanf', 'fgetc', 'getc', 'fputc', 'putc', 'fputs'):
                return 'val', ()
            if n[1] in ('printf', 'puts', 'putchar', 'getchar', 'getch', 'abs', 'labs', 'min', 'max', 'strcmp', 'atoi', 'atol', 'strnlen'):
                return 'val', ()
        if k == 'callptr':
            targets = self.indirect_targets(n)
            rets = {self.prog.funcs[name].ret for name in targets}
            return (next(iter(rets)) if len(rets) == 1 else 'val'), ()
        if k in ('neg', 'bitnot', 'not', 'incdec', 'assign', 'bin', 'conditional', 'comma'):
            if k == 'conditional':
                return self.expression_type(n[2])
            if k == 'comma':
                return self.expression_type(n[2])
            if k == 'assign':
                return self.expression_type(n[1])
            if k == 'bin':
                lt, _ = self.expression_type(n[2]); rt, _ = self.expression_type(n[3])
                if n[1] in ('==', '!=', '<', '>', '<=', '>=', '&&', '||'):
                    return 'bool', ()
                return ('float' if 'float' in (lt, rt) else 'val'), ()
            return ('bool' if k == 'not' else self.expression_type(n[1])[0]), ()
        return 'val', ()

    def sizeof_type(self, ty, dims=()):
        if isinstance(ty, tuple) and ty and ty[0] == 'arraytype':
            return self.sizeof_type(ty[1], ty[2])
        if is_ptr(ty):
            return 1
        return esize(ty) * prod(dims) if dims else esize(ty)

    def native_string_addr(self, value):
        """C ABI用の文字列リテラルをNUL終端RAMバイト配列として配置する。"""
        if value not in self.native_strings:
            data = list(value.encode('utf-8')) + [0]
            addr = self.alloc(len(data), 'C string literal')
            self.native_strings[value] = addr
            for i, byte in enumerate(data):
                self.ram_imm(addr + i, str(byte))
        return self.native_strings[value]

    def expr(self, n, dest=None):
        k = n[0]
        if k == 'num':
            return self.const(n[1]), ('float' if '.' in n[1] else 'val')
        if k == 'str':
            if self.native_char:
                return self.const(self.native_string_addr(n[1])), ('ptr', 'val', ())
            return self.const(n[1]), 'str'
        if k == 'chr':
            value = ord(n[1]) if len(n[1]) == 1 else sum(ord(ch) << (8 * (len(n[1]) - i - 1)) for i, ch in enumerate(n[1]))
            return self.const(str(value)), 'val'
        if k == 'bool':
            return self.const(n[1]), 'bool'
        if k == 'sizeof_type':
            return self.const(self.sizeof_type(n[1], n[2])), 'val'
        if k == 'sizeof_expr':
            ty, dims = self.expression_type(n[1])
            return self.const(self.sizeof_type(ty, dims)), 'val'
        if k == 'cast':
            ty, dims, child = n[1], n[2], n[3]
            if ty == 'void':
                self.expr(child)
                return None, 'void'
            if dims or is_struct(ty):
                raise CompileError('配列/構造体へのキャストはできません', n[-1])
            a, source_ty = self.val(child, dest=dest)
            # C の整数型への浮動小数点変換は 0 方向への切り捨て。
            if ty == 'val' and source_ty == 'float':
                a = self.integer_div(a, self.const('1'), dest or self.tmp())
            return a, ty
        if k == 'comma':
            self.expr(n[1])
            return self.expr(n[2], dest)
        if k == 'conditional':
            out = dest or self.tmp()
            otherwise, done = self.newlabel(), self.newlabel()
            self.jump_if(n[1], otherwise, False)
            a, at = self.val(n[2], dest=out)
            self.copy(out, a)
            self.goto(done)
            self.emit('LAB', otherwise)
            b, bt = self.val(n[3], dest=out)
            self.copy(out, b)
            self.emit('LAB', done)
            if at == 'void' or bt == 'void':
                raise CompileError('三項演算子の分岐は値を返す必要があります', n[-1])
            return out, ('float' if 'float' in (at, bt) else at)
        if k == 'var':
            try:
                s = self.lookup(n[1], n[-1])
            except CompileError:
                enums = getattr(self.prog, 'enums', {})
                if n[1] in enums:
                    return self.const(str(enums[n[1]])), 'val'
                if n[1] in self.function_ids:
                    return self.const(str(self.function_ids[n[1]])), 'val'
                raise
            if s.kind == 'agg':
                if s.dims:
                    return self.decay(Place(s, 0, None, s.ty, s.dims))
                raise CompileError(f'{n[1]} は構造体です。メンバまで指定してください', n[-1])
            return s.addr, s.ty
        if k in ('index', 'member', 'deref'):
            return self.access_read(n, dest)
        if k == 'addr':
            return self.addr_of(n)
        if k == 'neg':
            a, t = self.val(n[1])
            out = dest or self.tmp()
            self.emit('MYEPT', self.const('0'), a)
            self.ret_to(out, 2)
            return out, t
        if k == 'not':
            a, t = self.val(n[1])
            return self.lnot(a, t, dest)
        if k == 'bitnot':
            a, _ = self.val(n[1])
            out = dest or self.tmp()
            return self.bitnot(a, out)
        if k == 'bin':
            return self.binary(n, dest)
        if k == 'assign':
            return self.assign(n)
        if k == 'incdec':
            lv, delta, post, line = n[1], n[2], n[3], n[4]
            nv = ('bin', '+' if delta > 0 else '-', lv, ('num', '1', line), line)
            if post:
                cur, t = self.val(lv)
                old = self.tmp()
                self.copy(old, cur)
                self.assign(('assign', lv, nv, line))
                return old, t
            return self.assign(('assign', lv, nv, line))
        if k == 'call':
            return self.call(n, dest)
        if k == 'callptr':
            return self.call_indirect(n, dest)
        raise CompileError(f'未対応の式 {k}', n[-1])

    ARITH = {'+': 'PLUS', '-': 'MYEPT', '*': 'MTP', '/': 'DIV', '%': 'MOD'}

    def binary(self, n, dest):
        op, l, r = n[1], n[2], n[3]
        if op in ('&&', '||'):
            # 値として使う場合は短絡しない(CATしてSILKのTRUE/FALSEを合成)。
            la, lt = self.as_bool(*self.val(l))
            ra, rt = self.as_bool(*self.val(r))
            t = self.tmp()
            self.emit('CAT', la, ra)
            self.ret_to(t, 2)
            out = dest or self.tmp()
            if op == '&&':
                self.emit('IF', t, self.const('TRUETRUE'))
                self.ret_to(out, 2)
            else:
                self.emit('IF', t, self.const('FALSEFALSE'))
                self.ret_to(out, 2)
                self.emit('IF', out, self.const('FALSE'))
                self.ret_to(out, 2)
            return out, 'bool'
        la, lt = self.val(l)
        ra, rt = self.val(r)
        if op in ('+', '-') and (is_ptr(lt) or is_ptr(rt)):
            return self.ptr_arith(op, la, lt, ra, rt, dest, n[-1])
        out = dest or self.tmp()
        if op in ('&', '|', '^'):
            return self.bitwise(op, la, ra, out)
        if op in ('<<', '>>'):
            return self.shift(op, la, ra, out)
        if op in self.ARITH:
            if op == '+' and 'str' in (lt, rt):
                self.emit('CAT', la, ra)
                self.ret_to(out, 2)
                return out, 'str'
            if op == '/' and lt != 'float' and rt != 'float':
                return self.integer_div(la, ra, out), 'val'
            if op == '%' and lt != 'float' and rt != 'float':
                return self.integer_mod(la, ra, out), 'val'
            self.emit(self.ARITH[op], la, ra)
            self.ret_to(out, 2)
            if op in ('==', '!=', '<', '>', '<=', '>='):
                return out, 'bool'
            return out, ('float' if 'float' in (lt, rt) else 'val')
        if op == '<':
            self.emit('DEKAI', la, ra); self.ret_to(out, 2)
        elif op == '>':
            self.emit('DEKAI', ra, la); self.ret_to(out, 2)
        elif op == '==':
            self.emit('IF', la, ra); self.ret_to(out, 2)
        elif op == '!=':
            self.emit('IF', la, ra); self.ret_to(out, 2)
            self.emit('IF', out, self.const('FALSE')); self.ret_to(out, 2)
        elif op == '<=':
            self.emit('DEKAI', ra, la); self.ret_to(out, 2)
            self.emit('IF', out, self.const('FALSE')); self.ret_to(out, 2)
        elif op == '>=':
            self.emit('DEKAI', la, ra); self.ret_to(out, 2)
            self.emit('IF', out, self.const('FALSE')); self.ret_to(out, 2)
        else:
            raise CompileError(f'未対応の演算子 {op}', n[-1])
        return out, 'bool'

    def ptr_arith(self, op, la, lt, ra, rt, dest, line):
        """ポインタ ± 整数(指す先の大きさぶん進む)、ポインタ - ポインタ(要素数)。"""
        out = dest or self.tmp()
        if is_ptr(lt) and is_ptr(rt):
            if op != '-':
                raise CompileError('ポインタどうしは足せません', line)
            self.emit('MYEPT', la, ra)
            self.ret_to(out, 2)
            st = ptr_stride(lt)
            if st != 1:
                self.emit('DIV', out, self.const(st))
                self.ret_to(out, 2)
            return out, 'val'
        if is_ptr(lt):
            pa, pt, ia = la, lt, ra
        else:
            if op == '-':
                raise CompileError('整数 - ポインタ は計算できません', line)
            pa, pt, ia = ra, rt, la
        st = ptr_stride(pt)
        if st != 1:
            t = self.tmp()
            self.emit('MTP', ia, self.const(st))
            self.ret_to(t, 2)
            ia = t
        self.emit('PLUS' if op == '+' else 'MYEPT', pa, ia)
        self.ret_to(out, 2)
        return out, pt

    # ---- arrays / structs / strings
    def mark_escape(self, root):
        if root is not None and root not in self.esc_roots:
            self.esc_roots.append(root)

    def index_base(self, b, line):
        """添字 b[i] の b を『配列として添字を付けられる Place』にする。
        配列ならそのまま、ポインタなら 長さ不明の配列(先頭次元 INF)として扱う。"""
        if b[0] == 'var':
            s = self.lookup(b[1], line)
            if s.kind == 'agg':
                return Place(s, 0, None, s.ty, s.dims)
            if is_ptr(s.ty):
                return Place(None, 0, None, s.ty[1], [INF] + list(s.ty[2]), ptr=s.addr)
            raise CompileError(f'{b[1]} には添字を付けられません', line)
        if b[0] in ('index', 'member', 'deref'):
            p = self.locate(b)
            if p.dims:
                return p
            if p.is_leaf and is_ptr(p.ty):               # ポインタ値を持つ場所(n->next[i] など)
                cell = self.place_read(p)
                return Place(None, 0, None, p.ty[1], [INF] + list(p.ty[2]), ptr=cell)
            raise CompileError('添字を付けられるのは配列かポインタだけです', line)
        a, t = self.val(b)                                # (p + 1)[i] など
        if not is_ptr(t):
            raise CompileError('添字を付けられるのは配列かポインタだけです', line)
        return Place(None, 0, None, t[1], [INF] + list(t[2]), ptr=a)

    def locate(self, n, allow_one_past=False):
        """var/index/member/deref の連鎖を Place(RAM 上の場所)に解決する。添字・ポインタが
        実行時の値ならアドレス計算のコードを出す。"""
        k = n[0]
        if k == 'var':
            s = self.lookup(n[1], n[-1])
            if s.kind != 'agg':
                raise CompileError(f'{n[1]} は配列でも構造体でもありません', n[-1])
            return Place(s, 0, None, s.ty, s.dims)
        if k == 'deref':
            a, t = self.val(n[1])
            if not is_ptr(t):
                raise CompileError('* の対象がポインタではありません(-> も同様)', n[-1])
            return Place(None, 0, None, t[1], list(t[2]), ptr=a)
        if k == 'index':
            p = self.index_base(n[1], n[-1])
            if not p.dims:
                raise CompileError('添字を付けられるのは配列かポインタだけです', n[-1])
            stride = prod(p.dims[1:]) * esize(p.ty)
            idx = n[2]
            if idx[0] == 'num':
                try:
                    i = int(idx[1])
                except ValueError:
                    raise CompileError('添字は整数にしてください', n[-1])
                one_past = allow_one_past and i == p.dims[0]
                if p.dims[0] != INF and not 0 <= i < p.dims[0] and not one_past:
                    raise CompileError(f'添字 {i} が範囲外です(サイズ {p.dims[0]})', n[-1])
                return Place(p.root, p.off + i * stride, p.dyn, p.ty, p.dims[1:], p.ptr)
            ia, _ = self.val(idx)
            term = ia
            if stride != 1:
                term = self.tmp()
                self.emit('MTP', ia, self.const(stride))
                self.ret_to(term, 2)
            if p.dyn is not None:
                acc = self.tmp()
                self.emit('PLUS', p.dyn, term)
                self.ret_to(acc, 2)
                term = acc
            return Place(p.root, p.off, term, p.ty, p.dims[1:], p.ptr)
        if k == 'member':
            p = self.locate(n[1])
            if not p.is_struct:
                raise CompileError('. / -> の左側が構造体ではありません', n[-1])
            f = p.ty[1].fields.get(n[2])
            if f is None:
                raise CompileError(f'struct {p.ty[1].tag} にメンバ {n[2]} はありません', n[-1])
            return Place(p.root, p.off + p.ty[1].offsets[n[2]], p.dyn, f.ty, list(f.dims), p.ptr,
                         p.readonly or f.is_const)
        raise CompileError('配列/構造体/ポインタの要素ではありません', n[-1])

    def is_str_scalar(self, n):
        """str 型スカラ変数への添字(s[i])か。"""
        if n[0] == 'index' and n[1][0] == 'var':
            s = self.lookup(n[1][1], n[-1])
            return s.kind == 'var' and s.ty == 'str'
        return False

    def addr_cell(self, p, k=0):
        """Place のセル(+k)の絶対アドレスが入った RAM セルを返す。"""
        c = (p.root.addr if p.root else 0) + p.off + k
        terms = [t for t in (p.ptr, p.dyn) if t is not None]
        if not terms:
            return self.const(c)
        acc = terms[0]
        if c:
            t = self.tmp()
            self.emit('PLUS', self.const(c), acc)
            self.ret_to(t, 2)
            acc = t
        for t2 in terms[1:]:
            t = self.tmp()
            self.emit('PLUS', acc, t2)
            self.ret_to(t, 2)
            acc = t
        return acc

    def addr_of(self, n):
        """&x : アドレス(RAM 番号)を値にする。アドレスが外に出た領域を記録する。"""
        o = n[1]
        if o[0] == 'var':
            s = self.lookup(o[1], n[-1])
            if s.kind == 'var':
                self.esc_cells.add(s.addr)
                return self.const(s.addr), ('ptr', s.ty, ())
        p = self.locate(o, allow_one_past=True)
        self.mark_escape(p.root)
        return self.addr_cell(p), ('ptr', p.ty, tuple(p.dims))

    def decay(self, p):
        """配列を値として使う(関数に渡す等) → 先頭要素へのポインタ。"""
        self.mark_escape(p.root)
        return self.addr_cell(p), ('ptr', p.ty, tuple(p.dims[1:]))

    def place_read(self, p, dest=None, k=0):
        """Place のセル(+k)を読む。値の入った RAM アドレスを返す。"""
        if p.static:
            return p.root.addr + p.off + k
        A = self.addr_cell(p, k)
        out = dest or self.tmp()
        self.emit('RAMOK', A)
        self.ret_to(out, 2)
        return out

    def ptr_writer(self):
        if self.ptr_w is None:
            self.ptr_w = (self.alloc(1, '<ptr w idx>'), self.alloc(1, '<ptr w val>'),
                          self.alloc(1, '<ptr w ret>'), 'W_PTR', self.alloc(1, '<ptr w tmp>'))
        return self.ptr_w

    def place_write(self, p, a, k=0):
        """RAM[a] の値を Place のセル(+k)へ書く。"""
        if p.static:
            self.copy(p.root.addr + p.off + k, a)
            return
        # 実行時アドレスへの書き込み: RAMIK はリテラル専用なので、共有の書き込みルーチン
        # (比較ディスパッチ)を作ってそこへ飛ぶ。添字のみなら領域ごと、ポインタ経由なら
        # アドレスが外に出た領域全体を対象にした共有ルーチンになる
        if p.ptr is not None:
            if self.target in ('silk-ext1', 'silk-os'):
                # RAMIK ptrCell"valueCell" = RAM[RAM[ptrCell]] = RAM[valueCell]
                self.emit(f'RAMIK {self.addr_cell(p, k)}"{a}"')
                return
            widx, wval, wret, wlab, _ = self.ptr_writer()
            self.copy(widx, self.addr_cell(p, k))
        else:
            s = p.root
            if not hasattr(s, 'w'):
                nm = s.name or 'agg'
                s.w = (self.alloc(1, f'{nm}.<w idx>'), self.alloc(1, f'{nm}.<w val>'),
                       self.alloc(1, f'{nm}.<w ret>'), f'W_{nm}_{s.addr}',
                       self.alloc(1, f'{nm}.<w tmp>'))
                self.dyn_arrays.append(s)
            widx, wval, wret, wlab, _ = s.w
            if p.off + k:
                t = self.tmp()
                self.emit('PLUS', p.dyn, self.const(p.off + k))
                self.ret_to(t, 2)
                self.copy(widx, t)
            else:
                self.copy(widx, p.dyn)
        self.copy(wval, a)
        back = self.newlabel()
        self.ram_imm(wret, back)
        self.goto(wlab)
        self.emit('LAB', back)

    def access_read(self, n, dest):
        if self.is_str_scalar(n):                  # 文字列 s[i] (0起点 -> SUBSTR は1起点)
            s = self.lookup(n[1][1], n[-1])
            ia, _ = self.val(n[2])
            A = self.tmp()
            self.emit('PLUS', ia, self.const('1'))
            self.ret_to(A, 2)
            out = dest or self.tmp()
            self.emit('SUBSTR', s.addr, A)
            self.ret_to(out, 2)
            return out, 'str'
        p = self.locate(n)
        if p.is_leaf:
            return self.place_read(p, dest), p.ty
        if p.dims:
            return self.decay(p)
        raise CompileError('構造体は値として使えません(メンバまで指定してください)', n[-1])

    def assign(self, n):
        lv, rhs = n[1], n[2]
        if lv[0] == 'var':
            s = self.lookup(lv[1], lv[-1])
            if s.readonly:
                raise CompileError(f'const 変数 {lv[1]} には代入できません', n[-1])
            if s.kind == 'var':
                a, _ = self.val(rhs, dest=s.addr)
                self.copy(s.addr, a)
                return s.addr, s.ty
        elif self.is_str_scalar(lv):
            raise CompileError('文字列の添字には代入できません', n[-1])
        p = self.locate(lv)
        if p.readonly:
            raise CompileError('const のオブジェクトには代入できません', n[-1])
        if p.is_leaf:
            if p.static:
                dst = p.root.addr + p.off
                a, _ = self.val(rhs, dest=dst)
                self.copy(dst, a)
                return dst, p.ty
            a, _ = self.val(rhs)
            self.place_write(p, a)
            return a, p.ty
        if p.is_struct and rhs[0] in ('var', 'index', 'member', 'deref'):   # 構造体の代入(丸ごとコピー)
            q = self.locate(rhs)
            if not q.is_struct or q.ty[1] is not p.ty[1]:
                raise CompileError('同じ構造体型どうしでのみ代入できます', n[-1])
            n0 = self.ctx.n                       # セルごとの一時領域を使い回す
            for k in range(p.ty[1].size):
                self.ctx.n = n0
                self.place_write(p, self.place_read(q, None, k), k)
            return None, 'void'
        raise CompileError('配列には代入できません(要素ごとに代入してください)', n[-1])

    # ---- calls
    def emit_arg_packet(self, args):
        """可変長C APIへ渡す引数セルアドレスのテーブルを静的RAMに作る。"""
        values = [self.val(arg)[0] for arg in args]
        if not values:
            return self.const('0'), self.const('0')
        table = self.alloc(len(values), 'C varargs address table')
        for i, addr in enumerate(values):
            self.ram_imm(table + i, str(addr))
        return self.const(len(values)), self.const(table)

    def call_extended_variadic(self, name, args, dest, line):
        if name == 'printf':
            if not args:
                raise CompileError('printf は書式文字列が必要です', line)
            fmt, _ = self.val(args[0])
            count, table = self.emit_arg_packet(args[1:])
            self.emit('CPRINTF', fmt, count, table)
        elif name == 'snprintf':
            if len(args) < 3:
                raise CompileError('snprintf(dst, size, format, ...) が必要です', line)
            dst, _ = self.val(args[0]); size, _ = self.val(args[1]); fmt, _ = self.val(args[2])
            count, table = self.emit_arg_packet(args[3:])
            self.emit('CSNPRINTF', dst, size, fmt, count, table)
        elif name == 'sscanf':
            if len(args) < 2:
                raise CompileError('sscanf(src, format, ...) が必要です', line)
            src, _ = self.val(args[0]); fmt, _ = self.val(args[1])
            count, table = self.emit_arg_packet(args[2:])
            self.emit('CSSCANF', src, fmt, count, table)
        elif name == 'fprintf':
            if len(args) < 2:
                raise CompileError('fprintf(stream, format, ...) が必要です', line)
            stream, _ = self.val(args[0]); fmt, _ = self.val(args[1])
            count, table = self.emit_arg_packet(args[2:])
            self.emit('CFPRINTF', stream, fmt, count, table)
        else:
            raise CompileError(f'{name} は拡張ABIの可変長関数ではありません', line)
        out = dest or self.tmp()
        self.ret_to(out, 2)
        return out, 'val'

    def call(self, n, dest):
        name, args, line = n[1], n[2], n[3]
        if name in self.prog.funcs:
            return self.call_user(n, dest)
        # C permits calling an object whose type is a function pointer using
        # the ordinary `callback(args)` spelling.
        try:
            callback = self.lookup(name, line)
        except CompileError:
            callback = None
        if callback is not None and is_ptr(callback.ty):
            return self.call_indirect(('callptr', ('var', name, line), args, line), dest)

        if self.target in ('silk-ext1', 'silk-os') and name == 'gettimeofday':
            if len(args) not in (1, 2):
                raise CompileError('gettimeofday(tv, tz) は引数2個です', line)
            tv_arg, _ = self.val(args[0])
            # RTIME writes epoch seconds through the supplied time pointer.
            self.emit('RTIME', tv_arg)
            tv_base = self.tmp()
            self.emit('RAMOK', tv_arg); self.ret_to(tv_base, 2)
            usec_addr = self.tmp()
            self.emit('PLUS', tv_base, self.const('1')); self.ret_to(usec_addr, 2)
            zero = self.const('0')
            self.emit(f'RAMIK {usec_addr}"{zero}"')
            result = dest or self.tmp()
            self.ram_imm(result, '0')
            return result, 'val'

        if self.target in ('silk-ext1', 'silk-os') and name == 'feof':
            if len(args) != 1:
                raise CompileError('feof は引数1個です', line)
            stream = self.val(args[0])[0]
            current, endpos = self.tmp(), self.tmp()
            self.emit('SYSFTELL', stream); self.ret_to(current, 2)
            self.emit('SYSFSEEK', stream, self.const('0'), self.const('2'))
            self.emit('SYSFTELL', stream); self.ret_to(endpos, 2)
            self.emit('SYSFSEEK', stream, current, self.const('0'))
            result = dest or self.tmp()
            done, at_end = self.newlabel(), self.newlabel()
            self.ram_imm(result, '0')
            greater = self.emit_less(endpos, current)
            self.emit_jump(greater, at_end, True)
            equal = self.emit_if(endpos, current)
            self.emit_jump(equal, at_end, True)
            self.goto(done)
            self.emit('LAB', at_end); self.ram_imm(result, '1')
            self.emit('LAB', done)
            return result, 'val'

        if self.target == 'silk-os' and name == 'scanf':
            return self.call_silk_os_scanf(args, dest, line)
        if self.target == 'silk-ext1' and name == 'scanf':
            return self.call_silk_ext1_scanf(args, dest, line)
        if self.target == 'silk-ext1' and name == 'fscanf':
            return self.call_silk_ext1_fscanf(args, dest, line)
        if self.target == 'silk-ext1' and name in ('fgetc', 'getc', 'fputc', 'putc', 'fgets', 'fputs'):
            return self.call_silk_ext1_stream(name, args, dest, line)
        if self.target == 'silk-os' and name == 'fprintf':
            # Snowleo/SILK OS の出力先は CLI 1つだけ。stdout/stderr への fprintf は printf と同じ出力にする
            if len(args) >= 2 and args[0][0] == 'num' and args[0][1] in ('1', '2'):   # stdout=1 / stderr=2
                return self.printf(args[1:], dest, line)
            raise CompileError('fprintf は stdout/stderr 宛てのみ対応です(silk-os にはファイルストリームがありません)', line)
        if self.target == 'silk-os' and name in ('snprintf', 'sscanf'):
            raise CompileError(f'{name} は silk-os では未対応です。silk-ext1 を使用してください', line)
        if (self.target == 'silk-ext1' and name in ('printf', 'snprintf', 'sscanf', 'fprintf')):
            return self.call_extended_variadic(name, args, dest, line)
        if self.target == 'silk-os' and name == 'printf':
            return self.printf(args, dest, line)
        if self.target in ('silk-ext1', 'silk-os') and name == 'vsnprintf':
            if len(args) != 4:
                raise CompileError('vsnprintf(dst, size, format, ap) が必要です', line)
            dst, _ = self.val(args[0]); size, _ = self.val(args[1]); fmt, _ = self.val(args[2]); ap, _ = self.val(args[3])
            self.emit('CVSNPRINTF', dst, size, fmt, ap)
            out = dest or self.tmp(); self.ret_to(out, 2)
            return out, 'val'
        if self.target in ('silk-ext1', 'silk-os') and name == 'va_start':
            if len(args) != 2 or args[0][0] != 'var' or self.ctx.varargs_slot is None:
                raise CompileError('va_start は可変長関数内で va_start(ap, last) の形にしてください', line)
            ap = self.lookup(args[0][1], line)
            if ap.kind != 'var':
                raise CompileError('va_start の第1引数は va_list 変数にしてください', line)
            self.copy(ap.addr, self.ctx.varargs_slot)
            return None, 'void'
        if self.target in ('silk-ext1', 'silk-os') and name == 'va_end':
            if len(args) != 1:
                raise CompileError('va_end は引数1個です', line)
            return None, 'void'
        if self.target in ('silk-ext1', 'silk-os') and name == 'va_copy':
            if len(args) != 2 or args[0][0] != 'var' or args[1][0] != 'var':
                raise CompileError('va_copy(dst, src) の形にしてください', line)
            dst_sym = self.lookup(args[0][1], line); src_sym = self.lookup(args[1][1], line)
            self.copy(dst_sym.addr, src_sym.addr)
            return None, 'void'
        if name == 'asm':
            if len(args) != 1 or args[0][0] != 'str':
                raise CompileError('asm("命令行") の形で書いてください', line)
            if '/n' in args[0][1]:
                raise CompileError("asm() の命令文字列に禁止文字列 '/n' は指定できません", line)
            self.emit(args[0][1])
            return None, 'void'
        if name in ('abs', 'labs'):
            if len(args) != 1:
                raise CompileError(f'{name} は引数1個です', line)
            value, _ = self.val(args[0])
            out = dest or self.tmp()
            negative, done = self.newlabel(), self.newlabel()
            cond = self.emit_less(value, self.const('0'))
            self.emit_jump(cond, negative, True)
            self.copy(out, value)
            self.goto(done)
            self.emit('LAB', negative)
            self.emit('MYEPT', self.const('0'), value); self.ret_to(out, 2)
            self.emit('LAB', done)
            return out, 'val'
        if name in ('min', 'max'):
            if len(args) != 2:
                raise CompileError(f'{name} は引数2個です', line)
            av, at = self.val(args[0]); a = self.tmp(); self.copy(a, av)
            bv, bt = self.val(args[1]); b = self.tmp(); self.copy(b, bv)
            out = dest or self.tmp()
            choose_a, done = self.newlabel(), self.newlabel()
            cond = self.emit_less(a, b) if name == 'min' else self.emit_less(b, a)
            self.emit_jump(cond, choose_a, True)
            self.copy(out, b)
            self.goto(done)
            self.emit('LAB', choose_a)
            self.copy(out, a)
            self.emit('LAB', done)
            return out, ('float' if 'float' in (at, bt) else 'val')
        if self.target in ('silk-ext1', 'silk-os') and name in ('strcpy', 'strncpy', 'strcat', 'strncat'):
            return self.call_c_string_mutator(name, args, dest, line)
        if self.target in ('silk-ext1', 'silk-os') and name == 'strncmp':
            return self.call_c_strncmp(args, dest, line)
        if self.target in ('silk-ext1', 'silk-os') and name in ('atoi', 'atol'):
            return self.call_c_atoi(args, dest, line)
        if self.target in ('silk-ext1', 'silk-os') and name == 'strnlen':
            return self.call_c_strnlen(args, dest, line)
        if name == 'strlen' and self.target == 'silk-os':
            return self.call_c_strlen(args, dest, line)
        if name in ('memset', 'memcpy', 'memmove', 'memcmp') and self.target == 'silk-os':
            return self.call_c_memory(name, args, dest, line)
        if name == 'strcmp' and self.target == 'silk-os':
            return self.call_c_strcmp(args, dest, line)
        if name == 'strchr' and self.target == 'silk-os':
            return self.call_c_strchr(args, dest, line)
        if name == 'strstr' and self.target == 'silk-os':
            return self.call_c_strstr(args, dest, line)
        if name == 'read' and self.target == 'silk-os':
            return self.call_silk_os_read(args, dest, line)
        if self.target == 'silk-os' and name in ('pendot', 'PENDOT'):
            if len(args) != 3:
                raise CompileError('PENDOT は色・X・Yの引数3個です', line)
            color_node = args[0]
            if color_node[0] == 'str':
                hex_color = color_node[1]
                if hex_color.startswith('#'):
                    hex_color = hex_color[1:]
                if len(hex_color) != 6 or any(c not in '0123456789abcdefABCDEF' for c in hex_color):
                    raise CompileError('PENDOT の文字列色は #RRGGBB 形式にしてください', line)
                color = self.const(str(int(hex_color, 16)))
            elif color_node[0] == 'num' and color_node[1].lower().startswith('0x'):
                color = self.const(str(int(color_node[1], 16)))
            else:
                color = self.val(color_node)[0]
            x, y = (self.val(arg)[0] for arg in args[1:])
            self.emit('PENDOT', color, x, y)
            return None, 'void'
        if self.target == 'silk-os' and name in ('tvsize', 'TVSIZE', 'tvheight', 'TVHEIGHT'):
            if args:
                raise CompileError(f'{name} は引数0個です', line)
            self.emit('TVSIZE')
            out = dest or self.tmp()
            self.ret_to(out, 3 if name in ('tvheight', 'TVHEIGHT') else 2)
            return out, 'val'
        if name == 'strcmp' and self.target in ('silk-ext1', 'silk-os'):
            if len(args) != 2:
                raise CompileError('strcmp は引数2個です', line)
            addrs = [self.val(a)[0] for a in args]
            self.emit('CSTRCMP', *addrs)
            out = dest or self.tmp(); self.ret_to(out, 2)
            return out, 'val'
        if name == 'strcmp':
            if len(args) != 2:
                raise CompileError('strcmp は引数2個です', line)
            av, _ = self.val(args[0]); a = self.tmp(); self.copy(a, av)
            bv, _ = self.val(args[1]); b = self.tmp(); self.copy(b, bv)
            out = dest or self.tmp()
            less, equal, done = self.newlabel(), self.newlabel(), self.newlabel()
            eqv = self.emit_if(a, b)
            self.emit_jump(eqv, equal, True)
            lv = self.emit_less(a, b)
            self.emit_jump(lv, less, True)
            self.ram_imm(out, '1')
            self.goto(done)
            self.emit('LAB', less); self.ram_imm(out, '-1'); self.goto(done)
            self.emit('LAB', equal); self.ram_imm(out, '0')
            self.emit('LAB', done)
            return out, 'val'
        if name == 'printf':
            return self.printf(args, dest, line)
        if name == 'putchar' and self.target == 'silk-os':
            if len(args) != 1:
                raise CompileError('putchar は引数1個です', line)
            value = self.val(args[0])[0]
            out = dest or self.tmp()
            self.emit('MOD', value, self.const('256')); self.ret_to(out, 2)
            negative, done = self.newlabel(), self.newlabel()
            is_negative = self.emit_less(out, self.const('0'))
            self.emit_jump(is_negative, negative, True)
            self.goto(done)
            self.emit('LAB', negative)
            self.emit('PLUS', out, self.const('256')); self.ret_to(out, 2)
            self.emit('LAB', done)
            self.emit('CPUTC', out)
            return out, 'val'
        if name == 'puts' and self.target == 'silk-ext1':
            if len(args) != 1:
                raise CompileError('puts は引数1個です', line)
            value, _ = self.val(args[0]); self.emit('CPUTS', value)
            out = dest or self.tmp(); self.ram_imm(out, '0')
            return out, 'val'
        if name == 'puts':
            if len(args) != 1:
                raise CompileError('puts は引数1個です', line)
            if self.snowleo and args[0][0] == 'str':
                self.print_literal(args[0][1])
            else:
                value = self.cstring_text(args[0]) if self.snowleo else self.val(args[0])[0]
                self.emit('PRINT', value)
            result = dest or self.tmp()
            self.ram_imm(result, '0')
            return result, 'val'
        if name == 'input':
            if not 1 <= len(args) <= 3:
                raise CompileError('input(変数 [, 終了キー, 行])', line)
            t = args[0]
            if t[0] == 'var' and self.lookup(t[1], line).kind == 'var':
                target = self.lookup(t[1], line).addr
            elif t[0] in ('var', 'index', 'member'):
                p = self.locate(t)
                if not p.is_leaf or not p.static:
                    raise CompileError('input の第1引数は変数か定数添字の配列/メンバ要素です', line)
                target = p.root.addr + p.off
            else:
                raise CompileError('input の第1引数は変数か定数添字の配列/メンバ要素です', line)
            endk = self.val(args[1])[0] if len(args) > 1 else self.const('enter')
            ln = self.val(args[2])[0] if len(args) > 2 else self.const('1')
            self.emit('INPUT', self.ptr_const(target), endk, ln)
            return None, 'void'
        if name == 'exit':
            if len(args) not in (0, 1):
                raise CompileError('exit は引数0個または1個です', line)
            if args:
                status, _ = self.val(args[0])
                self.emit('EXIT', status) if self.target in ('silk-ext1', 'silk-os') else self.emit('EXIT')
            else:
                self.emit('EXIT')
            return None, 'void'
        if self.target in ('silk-ext1', 'silk-os') and name in ('getchar', 'getch'):
            if args:
                raise CompileError(f'{name} は引数0個です', line)
            out = dest or self.tmp()
            target_cell = self.tmp()
            self.ram_imm(target_cell, str(out))
            if self.target == 'silk-os':
                read_count = self.tmp()
                self.call_silk_os_read_values(self.const('0'), target_cell,
                                              self.const('1'), read_count, line)
                return out, 'val'
            # TGETC destPtrCell unusedCell lineCell: argument 1 contains the
            # destination address, argument 3 selects the input UI row.
            self.emit('TGETC', target_cell, self.const(''), self.const('1'))
            return out, 'val'
        if self.target in ('silk-ext1', 'silk-os') and name in ('isspace', 'isprint', 'isdigit', 'isalnum', 'isalpha', 'iscntrl', 'isgraph', 'islower', 'isupper', 'ispunct', 'isxdigit', 'tolower', 'toupper'):
            if len(args) != 1:
                raise CompileError(f'{name} は引数1個です', line)
            if self.target == 'silk-os':
                return self.call_c_type(name, args, dest, line)
            value = self.val(args[0])[0]
            self.emit('CTYPE', value, self.const(name))
            out = dest or self.tmp(); self.ret_to(out, 2)
            return out, 'val'
        if self.target in ('silk-ext1', 'silk-os') and name == 'time':
            if len(args) != 1:
                raise CompileError('time は引数1個です', line)
            arg = self.val(args[0])[0]
            self.emit('RTIME', arg)
            out = dest or self.tmp(); self.ret_to(out, 2)
            return out, 'val'
        if self.target in ('silk-ext1', 'silk-os') and name == 'signal':
            if len(args) != 2 or args[1][0] != 'var' or args[1][1] not in self.prog.funcs:
                raise CompileError('signal(sig, handler) は関数名を直接指定してください', line)
            handler = args[1][1]
            info = self.fn_info.get(handler)
            if info is None:
                raise CompileError(f'signal handler {handler} のABI情報がありません', line)
            sig = self.val(args[0])[0]
            label = self.const(f'F_{handler}')
            handler_param = info['params'][0] if info['params'] else 0
            self.emit('SIGREG', sig, label, info['retslot'], handler_param, info['frame_ptr_cell'], info['frame_count_cell'])
            out = dest or self.tmp(); self.ram_imm(out, '0')
            return out, ('ptr', ('ptr', 'val', ()), ())
        if self.target in ('silk-ext1', 'silk-os') and name == 'atexit':
            if len(args) != 1 or args[0][0] != 'var' or args[0][1] not in self.prog.funcs:
                raise CompileError('atexit(handler) は関数名を直接指定してください', line)
            handler = args[0][1]
            info = self.fn_info.get(handler)
            if info is None:
                raise CompileError(f'atexit handler {handler} のABI情報がありません', line)
            label = self.const(f'F_{handler}')
            self.emit('ATEXIT', label, info['retslot'], info['frame_ptr_cell'], info['frame_count_cell'])
            out = dest or self.tmp(); self.ram_imm(out, '0')
            return out, 'val'
        if self.target in ('silk-ext1', 'silk-os') and name in ('malloc', 'calloc', 'realloc', 'free'):
            return self.call_heap(name, args, dest, line)
        spec = EXT_INTRINSICS.get(name) if self.target in ('silk-ext1', 'silk-os') else None
        if spec:
            cmd, arity, ret, rty = spec
            allowed = arity if isinstance(arity, tuple) else (arity,)
            if len(args) not in allowed:
                expected = ' または '.join(map(str, allowed))
                raise CompileError(f'{name} は引数 {expected} 個です', line)
            addrs = [self.val(a)[0] for a in args]
            # open(path, flags) は mode=0 を補う。OS側のopen命令は常に3引数。
            if name == 'open' and len(addrs) == 2:
                addrs.append(self.const('0'))
            self.emit(cmd, *addrs)
            if ret is None:
                return None, rty
            out = dest or self.tmp(); self.ret_to(out, ret)
            return out, rty
        spec = INTRINSICS.get(name)
        if not spec:
            raise CompileError(f'未定義の関数 {name}', line)
        cmd, nargs, ret, rty = spec
        if len(args) != nargs:
            raise CompileError(f'{name} は引数 {nargs} 個です', line)
        if self.snowleo and name == 'print' and args[0][0] == 'str':
            # print("文字列"): リテラルは文字コード配列ではなく表示用の文字列として出力する
            self.print_literal(args[0][1])
            return None, 'void'
        addrs = [self.val(a)[0] for a in args]
        self.emit(cmd, *addrs)
        if ret is None:
            return None, 'void'
        out = dest or self.tmp()
        self.ret_to(out, ret)
        return out, rty

    def call_silk_os_read(self, args, dest, line):
        """Lower byte reads from stdin to SILK OS terminal input.

        SILK OS has no file-descriptor read command. For fd 0 and a one-cell
        read, TGETC supplies one key. An Up Arrow event waits for at most
        300ms for a letter and turns that letter into its Ctrl code. Other
        descriptors/counts return -1 instead of silently pretending success.
        """
        if len(args) != 3:
            raise CompileError('read は引数3個です', line)
        fd, _ = self.val(args[0]); buf, _ = self.val(args[1]); count, _ = self.val(args[2])
        return self.call_silk_os_read_values(fd, buf, count, dest, line)

    def call_silk_os_read_values(self, fd, buf, count, dest, line):
        result = dest or self.tmp()
        done = self.newlabel()
        bad = self.newlabel()
        fd_zero = self.emit_if(fd, self.const('0'))
        self.emit_jump(fd_zero, bad, False)
        count_one = self.emit_if(count, self.const('1'))
        self.emit_jump(count_one, bad, False)

        if self.snowleo:
            # Snowleo INPUT is blocking and has no key-polling primitive.
            # Read one character directly instead of emitting TKEYHIT polling
            # and SILK OS arrow-key/chord handling.
            line_cell = self.tmp()
            self.ram_imm(line_cell, '1')
            self.emit('TGETC', buf, self.const(''), line_cell)
            self.ram_imm(result, '1')
            self.goto(done)
            self.emit('LAB', bad)
            self.ram_imm(result, '-1')
            self.emit('LAB', done)
            return result, 'val'

        line_cell = self.tmp()
        self.ram_imm(line_cell, '1')
        self.emit('TGETC', buf, self.const(''), line_cell)
        key = self.tmp()
        self.emit('RAMOK', buf); self.ret_to(key, 2)

        chord = self.newlabel()
        char_ready = self.newlabel()
        # Convert Scratch key names to Kilo's soft-key codes.
        for key_name, code in (('left arrow', 1000), ('right arrow', 1001),
                               ('down arrow', 1003), ('enter', 13),
                               ('backspace', 127)):
            match = self.emit_if(key, self.const(key_name))
            next_key = self.newlabel()
            self.emit_jump(match, next_key, False)
            value = self.tmp(); self.ram_imm(value, str(code))
            self.emit(f'RAMIK {buf}"{value}"')
            self.ram_imm(result, '1')
            self.goto(done)
            self.emit('LAB', next_key)
        is_up = self.emit_if(key, self.const('up arrow'))
        self.emit_jump(is_up, chord, True)
        is_empty = self.emit_if(key, self.const(''))
        self.emit_jump(is_empty, chord, True)
        self.ram_imm(result, '1')
        self.goto(done)

        self.emit('LAB', chord)
        # Allow one short release interval, keeping the total window below 300ms.
        self.emit('WAIT', self.const('0.01'))
        elapsed = self.tmp(); self.ram_imm(elapsed, '0')
        poll, timeout = self.newlabel(), self.newlabel()
        self.emit('LAB', poll)
        # Scratch WAIT is frame-scheduled (often about 1/30s even for 0.01),
        # so cap the poll loop at seven short waits plus the initial release wait.
        over = self.emit_less(self.const('6'), elapsed)
        self.emit_jump(over, timeout, True)
        self.emit('TKEYHIT')
        hit = self.tmp(); self.ret_to(hit, 2)
        self.emit_jump(hit, char_ready, True)
        self.emit('WAIT', self.const('0.01'))
        self.emit('PLUS', elapsed, self.const('1')); self.ret_to(elapsed, 2)
        self.goto(poll)

        self.emit('LAB', char_ready)
        self.emit('TGETC', buf, self.const(''), line_cell)
        self.emit('RAMOK', buf); self.ret_to(key, 2)
        keep_arrow = self.newlabel()
        mapped = self.newlabel()
        # SILK OS TGETC returns the character code; map both cases to 1..26.
        for offset, lower in enumerate('abcdefghijklmnopqrstuvwxyz'):
            upper = lower.upper()
            match_lower = self.emit_if(key, self.const(str(ord(lower))))
            next_letter = self.newlabel()
            self.emit_jump(match_lower, mapped, True)
            match_upper = self.emit_if(key, self.const(str(ord(upper))))
            self.emit_jump(match_upper, mapped, True)
            self.emit('LAB', next_letter)
        self.goto(keep_arrow)
        self.emit('LAB', mapped)
        # The matched spelling is selected by a compact equality chain.
        # Recheck the character to choose the corresponding control value.
        for offset, lower in enumerate('abcdefghijklmnopqrstuvwxyz'):
            for spelling in (lower, lower.upper()):
                match = self.emit_if(key, self.const(str(ord(spelling))))
                next_match = self.newlabel()
                self.emit_jump(match, next_match, False)
                value = self.tmp(); self.ram_imm(value, str(offset + 1))
                self.emit(f'RAMIK {buf}"{value}"')
                self.ram_imm(result, '1')
                self.goto(done)
                self.emit('LAB', next_match)
        self.goto(keep_arrow)

        self.emit('LAB', timeout)
        self.emit('LAB', keep_arrow)
        value = self.tmp(); self.ram_imm(value, '1002')
        self.emit(f'RAMIK {buf}"{value}"')
        self.ram_imm(result, '1')
        self.goto(done)

        self.emit('LAB', bad)
        self.ram_imm(result, '-1')
        self.emit('LAB', done)
        return result, 'val'

    def call_silk_os_scanf(self, args, dest, line):
        """Support the interactive integer subset of scanf on line-input OSes."""
        if not args or args[0][0] != 'str':
            raise CompileError('silk-os の scanf は書式文字列リテラルが必要です', line)
        fmt = args[0][1]
        conversions = []
        i = 0
        while i < len(fmt):
            if fmt[i].isspace():
                i += 1
                continue
            if fmt[i] != '%':
                raise CompileError('silk-os の scanf は空白区切りの %d / %u のみ対応です', line)
            i += 1
            if i < len(fmt) and fmt[i] in 'hlL':
                while i < len(fmt) and fmt[i] in 'hlL':
                    i += 1
            if i >= len(fmt) or fmt[i] not in 'du':
                raise CompileError('silk-os の scanf は %d / %u のみ対応です', line)
            conversions.append(fmt[i])
            i += 1
        if len(args) - 1 != len(conversions):
            raise CompileError('scanf の変換指定子と出力先の個数が一致しません', line)

        result = dest or self.tmp()
        self.ram_imm(result, '0')
        input_line = self.tmp(); self.ram_imm(input_line, '1')
        for target in args[1:]:
            pointer, _ = self.val(target)
            self.emit('INPUT', pointer, self.const('enter'), input_line)
            self.emit('PLUS', result, self.const('1')); self.ret_to(result, 2)
            self.emit('PLUS', input_line, self.const('1')); self.ret_to(input_line, 2)
        return result, 'val'

    def call_silk_ext1_scanf(self, args, dest, line):
        """Read one terminal line and pass it to the extended scanf runtime."""
        if not args:
            raise CompileError('scanf は書式文字列が必要です', line)

        # TGETC reads one byte at a time. Keep one line in a bounded native
        # C-string buffer, draining extra input through newline if it is long.
        capacity = 256
        buffer = self.alloc(capacity, 'scanf input line')
        base = self.const(str(buffer))
        index, address, character = self.tmp(), self.tmp(), self.tmp()
        result = dest or self.tmp()
        line_cell = self.const('1')
        eof = self.newlabel()
        parse = self.newlabel()
        done = self.newlabel()
        loop = self.newlabel()
        self.ram_imm(index, '0')
        self.ram_imm(result, '0')

        self.emit('LAB', loop)
        self.emit('PLUS', base, index); self.ret_to(address, 2)
        self.emit('TGETC', address, self.const(''), line_cell)
        self.emit('RAMOK', address); self.ret_to(character, 2)
        is_eof = self.emit_less(character, self.const('0'))
        self.emit_jump(is_eof, eof, True)
        is_newline = self.emit_if(character, self.const('10'))
        self.emit_jump(is_newline, parse, True)

        # Retain at most 255 bytes plus the terminator, but keep consuming the
        # line so a long input cannot become the next scanf call's input.
        full = self.emit_if(index, self.const(str(capacity - 1)))
        self.emit_jump(full, loop, True)
        self.emit('PLUS', index, self.const('1')); self.ret_to(index, 2)
        self.goto(loop)

        self.emit('LAB', eof)
        self.ram_imm(result, '-1')
        empty = self.emit_if(index, self.const('0'))
        self.emit_jump(empty, done, True)
        # EOF after bytes still parses the final unterminated line.

        self.emit('LAB', parse)
        self.emit('PLUS', base, index); self.ret_to(address, 2)
        self.emit(f'RAMIK {address}"{self.const("0")}"')
        fmt, _ = self.val(args[0])
        count, table = self.emit_arg_packet(args[1:])
        self.emit('CSSCANF', base, fmt, count, table)
        self.ret_to(result, 2)
        self.emit('LAB', done)
        return result, 'val'

    def call_silk_ext1_fscanf(self, args, dest, line):
        """Read one file-stream line and pass it to the extended scanf runtime."""
        if len(args) < 2:
            raise CompileError('fscanf はストリームと書式文字列が必要です', line)
        stream, _ = self.val(args[0])
        fmt, _ = self.val(args[1])
        capacity = 256
        buffer = self.alloc(capacity, 'fscanf input line')
        base = self.const(str(buffer))
        index, address, read_count = self.tmp(), self.tmp(), self.tmp()
        result = dest or self.tmp()
        eof, parse, done, loop = (self.newlabel() for _ in range(4))
        self.ram_imm(index, '0'); self.ram_imm(result, '0')

        self.emit('LAB', loop)
        self.emit('PLUS', base, index); self.ret_to(address, 2)
        self.emit('SYSFREAD', address, self.const('1'), self.const('1'), stream)
        self.ret_to(read_count, 2)
        read_byte = self.emit_if(read_count, self.const('1'))
        self.emit_jump(read_byte, eof, False)
        character = self.tmp(); self.emit('RAMOK', address); self.ret_to(character, 2)
        newline = self.emit_if(character, self.const('10'))
        self.emit_jump(newline, parse, True)
        full = self.emit_if(index, self.const(str(capacity - 1)))
        self.emit_jump(full, loop, True)
        self.emit('PLUS', index, self.const('1')); self.ret_to(index, 2)
        self.goto(loop)

        self.emit('LAB', eof)
        self.ram_imm(result, '-1')
        empty = self.emit_if(index, self.const('0'))
        self.emit_jump(empty, done, True)

        self.emit('LAB', parse)
        self.emit('PLUS', base, index); self.ret_to(address, 2)
        self.emit(f'RAMIK {address}"{self.const("0")}"')
        count, table = self.emit_arg_packet(args[2:])
        self.emit('CSSCANF', base, fmt, count, table)
        self.ret_to(result, 2)
        self.emit('LAB', done)
        return result, 'val'

    def call_silk_ext1_stream(self, name, args, dest, line):
        """Lower the byte/string stdio functions through the descriptor ABI."""
        expected = {'fgetc': 1, 'getc': 1, 'fputc': 2, 'putc': 2,
                    'fgets': 3, 'fputs': 2}[name]
        if len(args) != expected:
            raise CompileError(f'{name} は引数{expected}個です', line)

        if name in ('fgetc', 'getc'):
            stream, _ = self.val(args[0])
            result = dest or self.tmp()
            ptr = self.tmp(); self.ram_imm(ptr, str(result))
            self.emit('SYSFREAD', ptr, self.const('1'), self.const('1'), stream)
            count = self.tmp(); self.ret_to(count, 2)
            ok = self.newlabel(); done = self.newlabel()
            got_byte = self.emit_if(count, self.const('1'))
            self.emit_jump(got_byte, ok, True)
            self.ram_imm(result, '-1'); self.goto(done)
            self.emit('LAB', ok)
            self.emit('LAB', done)
            return result, 'val'

        if name in ('fputc', 'putc'):
            value, _ = self.val(args[0]); stream, _ = self.val(args[1])
            byte = self.tmp()
            self.emit('MOD', value, self.const('256')); self.ret_to(byte, 2)
            negative, normalized = self.newlabel(), self.newlabel()
            is_negative = self.emit_less(byte, self.const('0'))
            self.emit_jump(is_negative, negative, True)
            self.goto(normalized)
            self.emit('LAB', negative)
            self.emit('PLUS', byte, self.const('256')); self.ret_to(byte, 2)
            self.emit('LAB', normalized)
            ptr = self.tmp(); self.ram_imm(ptr, str(byte))
            self.emit('SYSFWRITE', ptr, self.const('1'), self.const('1'), stream)
            count = self.tmp(); self.ret_to(count, 2)
            result = dest or self.tmp(); done = self.newlabel(); failed = self.newlabel()
            wrote = self.emit_if(count, self.const('1'))
            self.emit_jump(wrote, failed, False)
            self.copy(result, byte); self.goto(done)
            self.emit('LAB', failed); self.ram_imm(result, '-1')
            self.emit('LAB', done)
            return result, 'val'

        if name == 'fputs':
            string, _ = self.val(args[0]); stream, _ = self.val(args[1])
            length = self.tmp(); self.emit('CSTRLEN', string); self.ret_to(length, 2)
            self.emit('SYSFWRITE', string, self.const('1'), length, stream)
            written = self.tmp(); self.ret_to(written, 2)
            result = dest or self.tmp(); done = self.newlabel(); success = self.newlabel()
            complete = self.emit_if(written, length)
            self.emit_jump(complete, success, True)
            self.ram_imm(result, '-1'); self.goto(done)
            self.emit('LAB', success); self.ram_imm(result, '0')
            self.emit('LAB', done)
            return result, 'val'

        # fgets(buffer, size, stream): retain newline, NUL-terminate, and return
        # NULL only when no byte was read (or size is not positive).
        buffer_arg, _ = self.val(args[0]); size, _ = self.val(args[1]); stream, _ = self.val(args[2])
        result = dest or self.tmp(); self.ram_imm(result, '0')
        base = self.tmp(); self.emit('RAMOK', buffer_arg); self.ret_to(base, 2)
        done, one_byte, loop, finish = (self.newlabel() for _ in range(4))
        too_small = self.emit_less(size, self.const('1'))
        self.emit_jump(too_small, done, True)
        one = self.emit_if(size, self.const('1'))
        self.emit_jump(one, one_byte, True)

        limit, index = self.tmp(), self.tmp()
        self.emit('MYEPT', size, self.const('1')); self.ret_to(limit, 2)
        self.ram_imm(index, '0')
        self.emit('LAB', loop)
        room = self.emit_less(index, limit)
        self.emit_jump(room, finish, False)
        address = self.tmp(); self.emit('PLUS', base, index); self.ret_to(address, 2)
        self.emit('SYSFREAD', address, self.const('1'), self.const('1'), stream)
        read_count = self.tmp(); self.ret_to(read_count, 2)
        read_ok = self.emit_if(read_count, self.const('1'))
        self.emit_jump(read_ok, finish, False)
        character = self.tmp(); self.emit('RAMOK', address); self.ret_to(character, 2)
        self.emit('PLUS', index, self.const('1')); self.ret_to(index, 2)
        newline = self.emit_if(character, self.const('10'))
        self.emit_jump(newline, finish, True)
        self.goto(loop)

        self.emit('LAB', finish)
        empty = self.emit_if(index, self.const('0'))
        self.emit_jump(empty, done, True)
        end_address = self.tmp(); self.emit('PLUS', base, index); self.ret_to(end_address, 2)
        self.emit(f'RAMIK {end_address}"{self.const("0")}"')
        self.copy(result, buffer_arg); self.goto(done)

        self.emit('LAB', one_byte)
        self.emit(f'RAMIK {base}"{self.const("0")}"')
        self.copy(result, buffer_arg)
        self.emit('LAB', done)
        return result, ('ptr', 'val', ())

    def printf(self, args, dest, line):
        """SILK の行指向 PRINT に合わせた printf の互換実装。
        bare %d/%i/%u/%f/%F/%e/%E/%g/%G/%s と %% を扱う。
        幅・精度・符号・基数指定および %c/%n は未対応。
        """
        if not args or args[0][0] != 'str':
            raise CompileError('printf の書式文字列は文字列リテラルにしてください', line)
        fmt = args[0][1]
        if self.snowleo:
            from .snowleo import ansi_to_snowleo
            fmt = ansi_to_snowleo(fmt)          # \033[31m などの ANSI 色指定 -> \#RRGGBB|
            from .snowleo import MARK_RE, parse_mark, strip_marks
            m = MARK_RE.search(fmt)
            if m:
                head, tail = fmt[:m.start()], fmt[m.end():]
                if '%' in head:
                    fmt = strip_marks(fmt)               # 変換指定をまたぐ画面消去・カーソル移動は無視
                else:
                    if head.replace('/n', ''):
                        self.printf([('str', head)], None, line)
                    self.emit_mark(parse_mark(m.group()))
                    if tail == '' and len(args) == 1:
                        result = dest or self.tmp()
                        self.ram_imm(result, '0')
                        return result, 'val'
                    return self.printf([('str', tail)] + list(args[1:]), dest, line)
        trailing_newline = fmt.endswith('/n')
        if trailing_newline:
            fmt = fmt[:-2]
        values, pos, pieces = args[1:], 0, []
        literal = []
        allowed = set('diufFeEgGs')
        i = 0
        while i < len(fmt):
            if fmt[i] != '%':
                literal.append(fmt[i]); i += 1; continue
            if literal:
                pieces.append(('literal', ''.join(literal))); literal = []
            i += 1
            if i < len(fmt) and fmt[i] == '%':
                literal.append('%'); i += 1; continue
            # C90 の long/short 修飾子は値の内部表現では同じなので読み飛ばす。
            while i < len(fmt) and fmt[i] in 'hlL':
                i += 1
            if i >= len(fmt) or fmt[i] not in allowed:
                raise CompileError('printf の書式指定子は %d/%i/%u/%f/%e/%g/%s/%% のみ対応です', line)
            spec = fmt[i]; i += 1
            if pos >= len(values):
                raise CompileError('printf の引数が不足しています', line)
            if spec == 's':
                pieces.append(('cstr' if self.snowleo else 'value', values[pos]))
            else:
                if spec in ('e', 'E', 'g', 'G'):
                    raise CompileError('指数形式の printf は未対応です', line)
                pieces.append(('value', values[pos]))
            pos += 1
        if literal:
            pieces.append(('literal', ''.join(literal)))
        if pos != len(values):
            raise CompileError('printf の引数が多すぎます', line)

        # Build one formatted text value, then split explicit newlines because
        # SILK PRINT itself is line-oriented and always terminates a line.
        chunks, current = [], self.const('')
        for kind, item in pieces:
            if kind == 'literal':
                value = self.const(item)
            elif kind == 'cstr':
                value = self.cstring_text(item)
            else:
                value, _ = self.val(item)
            joined = self.tmp()
            self.emit('CAT', current, value); self.ret_to(joined, 2)
            current = joined
        if not pieces:
            current = self.const('')
        # Remove a trailing C newline: PRINT already ends the line.
        # Embedded newlines are represented as separate PRINT instructions.
        out_string = self.tmp()
        self.copy(out_string, current)
        # The target cannot emit a partial line, so the entire formatted string
        # is printed once. A literal /n remains the target's in-band newline.
        self.emit('PRINT', out_string)
        result = dest or self.tmp()
        self.emit('LEN', out_string); self.ret_to(result, 2)
        if trailing_newline:
            self.emit('PLUS', result, self.const('1')); self.ret_to(result, 2)
        return result, 'val'

    def emit_mark(self, mark):
        """ANSI 由来の目印(画面消去・カーソル位置)を命令にする。"""
        if mark[0] == 'clear':
            self.emit('CLEAR')
        else:
            self.emit('CURSOR_RAW', str(mark[1]), str(mark[2]))

    def print_literal(self, text):
        """snowleo: print/puts の文字列リテラル。ESC[2J / ESC[r;cH は命令にして、文字列を順に出力する。"""
        from .snowleo import ansi_to_snowleo, MARK_RE, parse_mark
        parts = MARK_RE.split(ansi_to_snowleo(text))     # 偶数番目=文字列、奇数番目=目印
        for k, part in enumerate(parts):
            if k % 2:
                self.emit_mark(parse_mark(part))
            elif part or len(parts) == 1:
                self.emit('PRINT', self.cstring_text(('str', part)))

    def cstring_text(self, item):
        """snowleo: C文字列(文字コードが並ぶ0終端の配列)を表示用の文字列(1つの値)にする。

        リテラルはそのまま定数にし、それ以外はポインタをたどって CCHR(コード→文字)と CAT で連結する。
        """
        if item[0] == 'str':
            from .snowleo import ansi_to_snowleo, strip_marks
            text = strip_marks(ansi_to_snowleo(item[1]))
            if '"' not in text and '/n' not in text:
                return self.const(text)
        pointer, _ = self.val(item)
        ptr, code, char, text = self.tmp(), self.tmp(), self.tmp(), self.tmp()
        self.copy(ptr, pointer)
        self.copy(text, self.const(''))
        loop, done = self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit('RAMOK', ptr); self.ret_to(code, 2)
        self.emit_jump(self.emit_if(code, self.const('0')), done, True)
        self.emit_jump(self.emit_if(code, self.const('')), done, True)
        self.emit('CCHR', code); self.ret_to(char, 2)
        self.emit('CAT', text, char); self.ret_to(text, 2)
        self.emit('PLUS', ptr, self.const('1')); self.ret_to(ptr, 2)
        self.goto(loop)
        self.emit('LAB', done)
        return text

    def activation_cells(self):
        """退避/復元コード専用の作業セル。フレーム表(再帰時に退避されるセル)に含めない。

        一時セル(tmp)を使うと、再帰した内側の呼び出しが同じ呼び出し位置の作業セルを上書きしたり、
        復元ループが自分のループ変数を復元してしまう。そこで退避ブロックは後入れ先出しの連結リスト
        (cur = 最新ブロック、ブロック末尾に1つ前の cur を保存)で管理し、復元時に cur から読み直す。
        """
        if not hasattr(self, '_act_cells'):
            names = ('table', 'count', 'size', 'block', 'index', 'entry', 'address', 'value', 'slot', 'link', 'cur')
            self._act_cells = {n: self.alloc(1, f'<activation {n}>', track=False) for n in names}
        return self._act_cells

    def activation_save(self, info):
        """Save a callee's static activation cells in a heap block.

        Block layout: [saved cells...][return value][previous cur].
        """
        state = dict(self.activation_cells())
        self.emit('RAMO', info['frame_ptr_cell']); self.ret_to(state['table'], 2)
        self.emit('RAMO', info['frame_count_cell']); self.ret_to(state['count'], 2)
        self.emit('PLUS', state['count'], self.const('2')); self.ret_to(state['size'], 2)
        self.emit('HALLOC', state['size']); self.ret_to(state['block'], 2)
        failed = self.newlabel(); allocated = self.newlabel()
        no_block = self.emit_if(state['block'], self.const('0'))
        self.emit_jump(no_block, failed, True)

        self.ram_imm(state['index'], '0')
        loop, done = self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(state['index'], state['count']), done, False)
        self.emit('PLUS', state['table'], state['index']); self.ret_to(state['entry'], 2)
        self.emit('RAMOK', state['entry']); self.ret_to(state['address'], 2)
        self.emit('RAMOK', state['address']); self.ret_to(state['value'], 2)
        self.emit('PLUS', state['block'], state['index']); self.ret_to(state['slot'], 2)
        self.emit(f"RAMIK {state['slot']}\"{state['value']}\"")
        self.emit('PLUS', state['index'], self.const('1')); self.ret_to(state['index'], 2)
        self.goto(loop)
        self.emit('LAB', done)
        # 1つ前の cur をブロック末尾へ保存し、cur を今回のブロックにする
        self.emit('PLUS', state['block'], state['count']); self.ret_to(state['slot'], 2)
        self.emit('PLUS', state['slot'], self.const('1')); self.ret_to(state['slot'], 2)
        self.emit(f"RAMIK {state['slot']}\"{state['cur']}\"")
        self.copy(state['cur'], state['block'])
        self.goto(allocated)
        self.emit('LAB', failed)
        self.emit('EXIT')
        self.emit('LAB', allocated)
        return state

    def activation_restore(self, info, state, result_dest=None):
        """Restore one activation and release its heap snapshot."""
        state = self.activation_cells()
        # 呼び出し中に作業セルが上書きされているので、すべて読み直す
        self.emit('RAMO', info['frame_ptr_cell']); self.ret_to(state['table'], 2)
        self.emit('RAMO', info['frame_count_cell']); self.ret_to(state['count'], 2)
        self.emit('PLUS', state['count'], self.const('2')); self.ret_to(state['size'], 2)
        self.emit('RAMO', state['cur']); self.ret_to(state['block'], 2)
        if result_dest is not None:
            self.emit('RAMO', info['retval']); self.ret_to(state['value'], 2)
            self.emit('PLUS', state['block'], state['count']); self.ret_to(state['slot'], 2)
            self.emit(f"RAMIK {state['slot']}\"{state['value']}\"")

        self.ram_imm(state['index'], '0')
        loop, done = self.newlabel(), self.newlabel()
        self.emit('LAB', loop)
        self.emit_jump(self.emit_less(state['index'], state['count']), done, False)
        self.emit('PLUS', state['table'], state['index']); self.ret_to(state['entry'], 2)
        self.emit('RAMOK', state['entry']); self.ret_to(state['address'], 2)
        self.emit('PLUS', state['block'], state['index']); self.ret_to(state['slot'], 2)
        self.emit('RAMOK', state['slot']); self.ret_to(state['value'], 2)
        self.emit(f"RAMIK {state['address']}\"{state['value']}\"")
        self.emit('PLUS', state['index'], self.const('1')); self.ret_to(state['index'], 2)
        self.goto(loop)
        self.emit('LAB', done)

        if result_dest is not None:
            self.emit('PLUS', state['block'], state['count']); self.ret_to(state['slot'], 2)
            self.emit('RAMOK', state['slot']); self.ret_to(state['value'], 2)
            self.copy(result_dest, state['value'])
        # cur を1つ前のブロックへ戻してから解放する
        self.emit('PLUS', state['block'], state['count']); self.ret_to(state['slot'], 2)
        self.emit('PLUS', state['slot'], self.const('1')); self.ret_to(state['slot'], 2)
        self.emit('RAMOK', state['slot']); self.ret_to(state['link'], 2)
        self.copy(state['cur'], state['link'])
        self.emit('HFREE', state['block'], state['size'])

    def call_user(self, n, dest, want=True):
        name, args, line = n[1], n[2], n[3]
        f, info = self.prog.funcs[name], self.fn_info[name]
        if len(args) < len(f.params) or (not f.variadic and len(args) != len(f.params)):
            expected = f'{len(f.params)}以上' if f.variadic else str(len(f.params))
            raise CompileError(f'{name} は引数 {expected} 個です', line)
        fixed_addrs = [self.val(a)[0] for a in args[:len(f.params)]]
        extra_addrs = [self.val(a)[0] for a in args[len(f.params):]] if f.variadic else []
        # Capture argument values before writing any callee parameter cells.
        # This is required for permutations such as f(b, a), and for variadic
        # arguments that alias parameters in a recursive call.
        fixed_values = []
        for source in fixed_addrs:
            value = self.tmp(); self.copy(value, source); fixed_values.append(value)
        extra_values = []
        for source in extra_addrs:
            value = self.tmp(); self.copy(value, source); extra_values.append(value)
        vararg_table = None
        if f.variadic:
            vararg_table = self.alloc(len(extra_values) + 1, f'{name}.<call varargs>')
            self.ram_imm(vararg_table, str(len(extra_values)))
            for i, addr in enumerate(extra_values):
                self.ram_imm(vararg_table + i + 1, str(addr))
        result_out = (dest or self.tmp()) if (want and f.ret != 'void') else 0
        activation = None
        if self.target in ('silk-ext1', 'silk-os'):
            activation = self.activation_save(info)
        for p, a in zip(info['params'], fixed_values):
            self.copy(p, a)
        if f.variadic:
            self.ram_imm(info['varargs'], str(vararg_table))
        back = self.newlabel()
        self.ram_imm(info['retslot'], back)
        self.goto(f'F_{name}')
        self.emit('LAB', back)
        if self.target in ('silk-ext1', 'silk-os'):
            result_cell = result_out if f.ret != 'void' and want else None
            self.activation_restore(info, activation, result_cell)
            if f.ret == 'void' or not want:
                return None, f.ret
            return result_out, f.ret
        if f.ret == 'void':
            return None, 'void'
        if not want:
            return None, f.ret
        out = dest or self.tmp()
        self.copy(out, info['retval'])
        return out, f.ret

    def call_indirect(self, n, dest=None, want=True):
        callee, args, line = n[1], n[2], n[3]
        targets = self.indirect_targets(n)
        if not targets:
            raise CompileError('関数ポインタの呼び出し先を特定できません', line)
        returns = {self.prog.funcs[name].ret for name in targets}
        if len(returns) != 1:
            raise CompileError('異なる戻り値型を持つ関数ポインタ呼び出しは未対応です', line)
        ret_ty = next(iter(returns))
        pointer_expr = callee
        # `(*fp)(...)` is equivalent to `fp(...)`: the unary `*` creates a
        # function designator and does not mean to load RAM at the code ID.
        if callee[0] == 'deref':
            inner_ty, _ = self.expression_type(callee[1])
            inner_sig = inner_ty[1] if is_ptr(inner_ty) else inner_ty
            if isinstance(inner_sig, tuple) and inner_sig and inner_sig[0] == 'fn':
                pointer_expr = callee[1]
        pointer, _ = self.val(pointer_expr)
        result = (dest or self.tmp()) if (want and ret_ty != 'void') else None
        done = self.newlabel()
        for name in targets:
            next_target = self.newlabel()
            match = self.emit_if(pointer, self.const(str(self.function_ids[name])))
            self.emit_jump(match, next_target, False)
            self.call_user(('call', name, args, line), result, want)
            self.goto(done)
            self.emit('LAB', next_target)
        # Invalid or null callback values produce the zero-initialized result;
        # calling through such a pointer is undefined in C.
        if result is not None:
            self.ram_imm(result, '0')
        self.emit('LAB', done)
        return result, ret_ty

    # ------------------------------------------------------------ misc
    def memory_map(self):
        return '\n'.join(f'{a:4d}  {d}' for a, d in sorted(self.ram_map.items()))
