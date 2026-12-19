#!/usr/bin/env python3
"""SILK Arc1 参照インタプリタ(テスト用)。仕様書の記述どおりに書いた最小実装。
本物のインタプリタとの差異確認用。対応していない命令は NotImplementedError。

    python tools/silk_vm.py prog.silk [引数...]
"""
import datetime
import random
import re
import sys
import time

RAM_N = 10240   # Default Arc1 VM RAM; silk-ext1 expands to the current OS capacity


def isnum(v):
    try:
        return v.strip() != '' and float(v) == float(v)
    except (ValueError, AttributeError):
        return False


def num(v):
    try:
        return float(v)
    except (ValueError, TypeError):
        return 0.0


def fmt(x):
    if isinstance(x, float):
        if x != x:
            return 'NaN'
        if x == int(x) and abs(x) < 1e15:
            return str(int(x))
        return repr(x)
    return str(x)


def eq(a, b):
    if isnum(a) and isnum(b):
        return float(a) == float(b)
    return a.lower() == b.lower()


def lt(a, b):
    if isnum(a) and isnum(b):
        return float(a) < float(b)
    return a.lower() < b.lower()


class VM:
    def __init__(self, text, args=(), stdin=(), max_steps=2_000_000, ram_n=None):
        ext_ops = {
            'RAMKANRI', 'FRAMEPUSH', 'FRAMEPOP', 'ARGC', 'ARGV',
            'HALLOC', 'HCALLOC', 'HFREE',
            'CSTRLEN', 'CSTRCMP', 'CSTRSTR', 'CSTRCHR',
            'MEMCPY', 'MEMMOVE', 'MEMSET', 'MEMCMP', 'CTYPE', 'RTIME',
            'TTYGET', 'TTYSET', 'TTYIOCTL', 'TGETC', 'TPUTC', 'TKEYHIT',
            'TTYMODE', 'TGETSZ', 'TRESIZED', 'SYSOPEN', 'SYSFOPEN',
            'SYSREAD', 'SYSWRITE', 'SYSFREAD', 'SYSFWRITE', 'SYSCLOSE',
            'SYSSEEK', 'SYSFSEEK', 'SYSFTELL', 'SYSFTRUNC', 'SYSISTTY',
            'SYSGETLINE', 'CPUTS', 'CPRINTF', 'CFPRINTF', 'CSNPRINTF',
            'CVSNPRINTF', 'CSSCANF', 'CSTRERR', 'CPERROR', 'SIGREG',
            'ATEXIT', 'CALLBACK_RET'
        }
        has_map_header = bool(re.search(r'^RAMI 1048600\"[0-9]+\"$', text, re.M))
        ext = has_map_header or any(line.split(' ', 1)[0] in ext_ops for line in text.splitlines() if line.strip())
        if not ext:
            ext = any((m := re.match(r'^RAMI?K? (\d+)\"', line)) and int(m.group(1)) > RAM_N
                      for line in text.splitlines())
        self.ram_n = max(RAM_N if ram_n is None else ram_n, 1_048_600 if ext else 0)
        self.ram = [''] * (self.ram_n + 1)
        self.prog, self.labels = [], {}
        for ln in text.split('\n'):
            if not ln.strip():
                continue
            m = re.match(r'^(RAMIK?) (\d+)"(.*)"$', ln)
            if m:
                self.prog.append((m.group(1), [int(m.group(2)), m.group(3)]))
                continue
            p = ln.split(' ')
            self.prog.append((p[0], p[1:]))
        for i, (c, a) in enumerate(self.prog):
            if c == 'LAB':
                self.labels[a[0]] = i
        self.args, self.stdin = list(args), list(stdin)
        self.out, self.fs, self.max = [], {}, max_steps
        self.cwd = '/'
        self.stdin_bytes = bytearray(('\n'.join(self.stdin)).encode('utf-8'))
        self.stdin_pos = 0
        self.output_bytes = bytearray()
        self.fd_next = 3
        self.fd_table = {}
        # Compiler writes RAM[1_048_600] = highest static C address. The OS
        # dynamic arena (argv + HALLOC) starts immediately after that mark.
        map_match = re.search(r'^RAMI 1048600\"([0-9]+)\"$', text, re.M)
        self.static_end = int(map_match.group(1)) if map_match else 0
        self.heap_next = max(1, self.static_end + 1)
        if self.heap_next == 65535:  # errno is reserved by the C ABI
            self.heap_next += 1
        self.heap_allocs = {}
        self.heap_free_blocks = []
        self.call_frames = []
        self.exit_handlers = []
        self.signal_handlers = {}
        self.callback_frames = []
        self.process_exit_code = 0
        self.tty_raw = False
        self.tty_rows, self.tty_cols = 24, 80
        self.argv_base = self.heap_next if self.ram_n >= 65_536 else 0
        if self.argv_base:
            process_args = ['program'] + self.args
            table_size = len(process_args) + 1
            self.heap_next += table_size
            for i, arg in enumerate(process_args):
                ptr = self._alloc_static_cstr(str(arg))
                self.ram[self.argv_base + i] = str(ptr)
            self.ram[self.argv_base + len(process_args)] = '0'
            self.process_argc = len(process_args)
        else:
            self.process_argc = len(self.args)

    def _alloc_static_cstr(self, value):
        data = list(str(value).encode('utf-8')) + [0]
        base = self.heap_next
        end = base + len(data) - 1
        if base < 1 or end >= self.ram_n:
            raise RuntimeError('argv memory exhausted')
        self.heap_next = end + 1
        for i, b in enumerate(data):
            self.ram[base + i] = str(b)
        return base

    def _heap_size_at(self, addr):
        # RAMKANRI: ヒープ確保領域の全アドレスに、その領域のサイズが書かれている
        for ptr, size in self.heap_allocs.items():
            if ptr <= addr < ptr + size:
                return size
        return 0

    def _heap_alloc(self, size, zero=True):
        size = max(1, int(size))
        for i, (ptr, available) in enumerate(self.heap_free_blocks):
            if available >= size:
                if available == size:
                    self.heap_free_blocks.pop(i)
                else:
                    self.heap_free_blocks[i] = (ptr + size, available - size)
                self.heap_allocs[ptr] = size
                if zero:
                    for j in range(size):
                        self.ram[ptr + j] = '0'
                return ptr
        ptr = self.heap_next
        end = ptr + size - 1
        if ptr < 1 or end >= self.ram_n:
            return 0
        self.heap_next = end + 1
        self.heap_allocs[ptr] = size
        if zero:
            for j in range(size):
                self.ram[ptr + j] = '0'
        return ptr

    def _heap_free(self, ptr):
        ptr = int(ptr)
        if ptr == 0:
            return True
        size = self.heap_allocs.pop(ptr, None)
        if size is None:
            return False
        for i in range(size):
            self.ram[ptr + i] = ''
        self.heap_free_blocks.append((ptr, size))
        self.heap_free_blocks.sort()
        merged = []
        for start, length in self.heap_free_blocks:
            if merged and merged[-1][0] + merged[-1][1] == start:
                prev_start, prev_len = merged[-1]
                merged[-1] = (prev_start, prev_len + length)
            else:
                merged.append((start, length))
        self.heap_free_blocks = merged
        # Return the final free tail to the bump pointer.
        while self.heap_free_blocks and self.heap_free_blocks[-1][0] + self.heap_free_blocks[-1][1] == self.heap_next:
            start, length = self.heap_free_blocks.pop()
            self.heap_next = start
        return True

    def cstr(self, ptr):
        try:
            p = int(float(ptr))
        except (ValueError, TypeError):
            return ''
        out = bytearray()
        for i in range(1_048_576):
            a = p + i
            if a < 1 or a > self.ram_n:
                break
            b = int(num(self.ram[a]))
            if b == 0:
                break
            out.append(max(0, min(255, b)))
        return out.decode('utf-8', 'replace')

    def cbytes(self, ptr, count):
        try:
            p = int(float(ptr)); n = max(0, int(float(count)))
        except (ValueError, TypeError):
            return b''
        return bytes(max(0, min(255, int(num(self.A(str(p + i)))))) for i in range(n))

    def putbytes(self, ptr, data, limit=None, nul=True):
        try:
            p = int(float(ptr))
        except (ValueError, TypeError):
            return
        raw = bytes(data)
        if limit is not None:
            raw = raw[:max(0, int(limit))]
        for i, b in enumerate(raw):
            if 1 <= p + i <= self.ram_n:
                self.ram[p + i] = str(b)
        if nul and 1 <= p + len(raw) <= self.ram_n:
            self.ram[p + len(raw)] = '0'

    def c_format(self, fmt_ptr, argc, table_ptr):
        fmt = self.cstr(fmt_ptr)
        try:
            count, table = int(num(argc)), int(num(table_ptr))
        except (ValueError, TypeError):
            count, table = 0, 0
        vals = []
        for i in range(max(0, count)):
            cell = int(num(self.A(str(table + i))))
            vals.append(self.A(str(cell)))
        out, i, argi = [], 0, 0
        while i < len(fmt):
            if fmt[i] != '%':
                out.append(fmt[i]); i += 1; continue
            if i + 1 < len(fmt) and fmt[i + 1] == '%':
                out.append('%'); i += 2; continue
            j = i + 1
            while j < len(fmt) and fmt[j] in '-+ #0': j += 1
            while j < len(fmt) and (fmt[j].isdigit() or fmt[j] == '.'): j += 1
            while j < len(fmt) and fmt[j] in 'hlLz': j += 1
            if j >= len(fmt):
                out.append(fmt[i:]); break
            spec = fmt[j]
            raw = vals[argi] if argi < len(vals) else '0'
            argi += 1
            if spec == 's':
                value = self.cstr(raw)
            elif spec == 'c':
                value = chr(int(num(raw)) & 255)
            elif spec in 'diuoxX':
                iv = int(num(raw))
                if spec == 'o': value = format(iv, 'o')
                elif spec == 'x': value = format(iv, 'x')
                elif spec == 'X': value = format(iv, 'X')
                else: value = str(iv)
            elif spec in 'fFeEgG':
                value = ('%'+fmt[i+1:j+1]) % float(num(raw))
            elif spec == 'p':
                value = '0x' + format(int(num(raw)), 'x')
            else:
                value = '%' + spec
            out.append(value)
            i = j + 1
        return ''.join(out)

    def _file_bytes(self, path):
        v = self.fs.get(path, b'')
        return bytearray(v if isinstance(v, (bytes, bytearray)) else str(v).encode('utf-8'))

    def _write_fs(self, path, data):
        self.fs[path] = bytes(data)

    def A(self, a):
        i = int(a)
        return self.ram[i] if 1 <= i <= self.ram_n else ''

    def _frame_snapshot(self, ptr_cell, count_cell):
        table = int(num(self.A(str(ptr_cell))))
        count = max(0, int(num(self.A(str(count_cell)))))
        if table < 1 or table + count - 1 > self.ram_n:
            raise RuntimeError('callback frame table range error')
        addresses = [int(num(self.A(str(table + i)))) for i in range(count)]
        if any(addr < 1 or addr > self.ram_n for addr in addresses):
            raise RuntimeError('callback frame address error')
        return addresses, [self.ram[addr] for addr in addresses]

    def _start_exit_callback(self):
        if not self.exit_handlers:
            return None
        handler = self.exit_handlers.pop()
        addresses, saved = self._frame_snapshot(handler['frame_ptr_cell'], handler['frame_count_cell'])
        self.ram[handler['ret_cell']] = '__SILK_CALLBACK_RETURN'
        self.callback_frames.append({
            'addresses': addresses, 'saved': saved, 'reason': 'exit', 'resume_pc': None
        })
        return self.labels.get(handler['label'], -1) + 1

    def run(self):
        ret, pc, steps = ['0', '', '', ''], 0, 0
        while pc < len(self.prog):
            steps += 1
            if steps > self.max:
                raise RuntimeError('step limit')
            c, a = self.prog[pc]
            pc += 1
            new = ['0', '', '', '']
            R = self.ram
            if c == 'LAB':
                pass
            elif c == 'RAMI':
                R[a[0]] = a[1]
            elif c == 'RAMIK':          # RAM[RAM[引数1]] = RAM[引数2]
                k = self.A(a[0])
                if isnum(k) and 1 <= int(float(k)) <= self.ram_n:
                    R[int(float(k))] = self.A(a[1])
            elif c == 'RAMO':
                for i, x in enumerate(a[:3]):
                    new[i + 1] = self.A(x)
            elif c == 'RAMOK':
                for i, x in enumerate(a[:3]):
                    k = self.A(x)
                    if isnum(k):
                        new[i + 1] = self.A(int(float(k)))
            elif c == 'OURAI':
                # RAM[RAM[引数1]] = 返り値リスト[RAM[引数2]]
                idx = int(num(self.A(a[1])))
                dest = int(num(self.A(a[0])))
                if 1 <= dest <= self.ram_n:
                    R[dest] = ret[idx - 1] if 1 <= idx <= 4 else ''
            elif c == 'RAMKANRI':
                for i, x in enumerate(a[:3]):          # RAMO型: 引数は即値アドレス(RAM管理[引数])
                    new[i + 1] = str(self._heap_size_at(int(num(x))))
            elif c == 'FRAMEPUSH':
                table = int(num(self.A(a[0])))
                count = max(0, int(num(self.A(a[1]))))
                if table < 1 or table + count - 1 > self.ram_n:
                    raise RuntimeError('FRAMEPUSH table range error')
                addresses = [int(num(self.A(str(table + i)))) for i in range(count)]
                if any(addr < 1 or addr > self.ram_n for addr in addresses):
                    raise RuntimeError('FRAMEPUSH cell address error')
                self.call_frames.append((addresses, [R[addr] for addr in addresses]))
            elif c == 'FRAMEPOP':
                if not self.call_frames:
                    raise RuntimeError('FRAMEPOP without FRAMEPUSH')
                dst = int(num(self.A(a[0])))
                src = int(a[1])
                value = self.A(str(src)) if src else ''
                addresses, saved = self.call_frames.pop()
                for addr, old in zip(addresses, saved): R[addr] = old
                if dst and 1 <= dst <= self.ram_n:
                    R[dst] = value
            elif c == 'ARGC':
                new[1] = str(self.process_argc)
            elif c == 'ARGV':
                new[1] = str(self.argv_base)
            elif c in ('HALLOC', 'HCALLOC'):
                size = int(num(self.A(a[0])))
                ptr = self._heap_alloc(size, zero=(c == 'HCALLOC')) if size > 0 else 0
                new[0] = '0' if ptr else '1'
                new[1] = str(ptr) if ptr else ''
                if not ptr: R[65535] = '12'
            elif c == 'HFREE':
                ptr, size = int(num(self.A(a[0]))), int(num(self.A(a[1])))
                ok = ptr == 0 or self.heap_allocs.get(ptr) == size
                if ok: self._heap_free(ptr)
                new[0] = '0' if ok else '1'
                if not ok: R[65535] = '22'
            elif c == 'CSTRLEN':
                new[1] = str(len(self.cstr(self.A(a[0])).encode('utf-8')))
            elif c == 'CSTRCMP':
                x = self.cstr(self.A(a[0])).encode('utf-8'); y = self.cstr(self.A(a[1])).encode('utf-8')
                new[1] = str(0 if x == y else (-1 if x < y else 1))
            elif c == 'CSTRSTR':
                h, n = self.cstr(self.A(a[0])), self.cstr(self.A(a[1]))
                ix = h.find(n)
                new[1] = str(int(num(self.A(a[0]))) + len(h[:ix].encode('utf-8'))) if ix >= 0 else '0'
            elif c == 'CSTRCHR':
                h = self.cstr(self.A(a[0])); ch = int(num(self.A(a[1]))) & 255
                ix = h.encode('utf-8').find(bytes([ch]))
                new[1] = str(int(num(self.A(a[0]))) + ix) if ix >= 0 else '0'
            elif c in ('MEMCPY', 'MEMMOVE'):
                dst, src, count = int(num(self.A(a[0]))), int(num(self.A(a[1]))), max(0, int(num(self.A(a[2]))))
                data = [self.A(str(src + i)) for i in range(count)]
                for i, v in enumerate(data):
                    if 1 <= dst + i <= self.ram_n: R[dst + i] = v
                new[1] = str(dst)
            elif c == 'MEMSET':
                dst, value, count = int(num(self.A(a[0]))), int(num(self.A(a[1]))) & 255, max(0, int(num(self.A(a[2]))))
                for i in range(count):
                    if 1 <= dst + i <= self.ram_n: R[dst + i] = str(value)
                new[1] = str(dst)
            elif c == 'MEMCMP':
                x = [int(num(self.A(str(int(num(self.A(a[0]))) + i)))) for i in range(max(0, int(num(self.A(a[2])))))]
                y = [int(num(self.A(str(int(num(self.A(a[1]))) + i)))) for i in range(len(x))]
                new[1] = '0' if x == y else ('-1' if x < y else '1')
            elif c == 'CTYPE':
                value = int(num(self.A(a[0]))) & 255
                op = self.A(a[1])
                ch = chr(value)
                import string as _string
                pred = {
                    'isspace': ch in ' \t\n\r\v\f',
                    'isprint': 32 <= value <= 126,
                    'isdigit': '0' <= ch <= '9',
                    'isalnum': ch.isascii() and ch.isalnum(),
                    'isalpha': ch.isascii() and ch.isalpha(),
                    'iscntrl': value < 32 or value == 127,
                    'isgraph': 33 <= value <= 126,
                    'islower': 'a' <= ch <= 'z',
                    'isupper': 'A' <= ch <= 'Z',
                    'ispunct': ch in _string.punctuation,
                    'isxdigit': ch in '0123456789abcdefABCDEF',
                }
                if op == 'tolower': result = ord(ch.lower()) if ch.isascii() else value
                elif op == 'toupper': result = ord(ch.upper()) if ch.isascii() else value
                else: result = int(bool(pred.get(op, False)))
                new[1] = str(result)
            elif c == 'RTIME':
                now = int(datetime.datetime.now().timestamp())
                ptr = int(num(self.A(a[0])))
                if ptr and 1 <= ptr <= self.ram_n: R[ptr] = str(now)
                new[1] = str(now)
            elif c == 'TTYGET':
                fd, ptr = int(num(self.A(a[0]))), int(num(self.A(a[1])))
                if fd not in (0, 1, 2) or ptr < 1 or ptr + 35 > self.ram_n:
                    R[65535] = '25'; new[1] = '-1'
                else:
                    values = [0, 1 if not self.tty_raw else 0, 48, (8 | 2 | 32768 | 1) if not self.tty_raw else 0]
                    cc = [0] * 32; cc[5] = 1 if not self.tty_raw else 0; cc[6] = 1; values.extend(cc)
                    for i, v in enumerate(values): R[ptr + i] = str(v)
                    new[1] = '0'
            elif c == 'TTYSET':
                fd, action, ptr = int(num(self.A(a[0]))), int(num(self.A(a[1]))), int(num(self.A(a[2])))
                if fd not in (0, 1, 2) or ptr < 1 or ptr + 35 > self.ram_n:
                    R[65535] = '25'; new[1] = '-1'
                else:
                    self.tty_raw = int(num(self.A(str(ptr + 3)))) == 0
                    new[1] = '0'
            elif c == 'TTYIOCTL':
                fd, request, ptr = int(num(self.A(a[0]))), int(num(self.A(a[1]))), int(num(self.A(a[2])))
                if request == 21523 and fd in (0, 1, 2) and ptr >= 1 and ptr + 3 <= self.ram_n:
                    R[ptr] = str(self.tty_rows); R[ptr + 1] = str(self.tty_cols); R[ptr + 2] = '0'; R[ptr + 3] = '0'; new[1] = '0'
                else:
                    R[65535] = '25'; new[1] = '-1'
            elif c == 'CSTRERR':
                err = int(num(self.A(a[0])))
                message = {2: 'No such file or directory', 4: 'Interrupted system call', 5: 'Input/output error', 12: 'Not enough memory', 22: 'Invalid argument', 25: 'Inappropriate ioctl for device'}.get(err, 'Unknown error')
                new[1] = str(self._alloc_static_cstr(message))
            elif c == 'CPERROR':
                prefix = self.cstr(self.A(a[0])); err = int(num(self.ram[65535]))
                msg = {2: 'No such file or directory', 4: 'Interrupted system call', 5: 'Input/output error', 12: 'Not enough memory', 22: 'Invalid argument', 25: 'Inappropriate ioctl for device'}.get(err, 'Unknown error')
                self.output_bytes.extend((prefix + ': ' + msg + '\n').encode('utf-8'))
            elif c == 'TGETC':
                # TGETC destinationPointerCell unusedCell lineCell
                # The input widget writes one byte to RAM[RAM[destinationPointerCell]].
                if len(a) >= 3 and self.stdin_pos < len(self.stdin_bytes):
                    ptr_cell = int(num(a[0]))
                    dest = int(num(self.A(str(ptr_cell))))
                    byte = self.stdin_bytes[self.stdin_pos]
                    self.stdin_pos += 1
                    if 1 <= dest <= self.ram_n:
                        R[dest] = str(byte)
                        new[0] = '0'
                    else:
                        new[0] = '1'
                else:
                    if len(a) >= 1:
                        ptr_cell = int(num(a[0]))
                        dest = int(num(self.A(str(ptr_cell))))
                        if 1 <= dest < self.ram_n:
                            R[dest] = '-1'  # C EOF sentinel
                    new[0] = '1'
            elif c == 'TPUTC':
                ch = int(num(self.A(a[0]))) & 255; self.output_bytes.append(ch)
                new[1] = str(ch)
            elif c == 'TKEYHIT':
                new[1] = '1' if self.stdin_pos < len(self.stdin_bytes) else '0'
            elif c == 'TTYMODE':
                new[1] = '0'
            elif c == 'TGETSZ':
                rp, cp = int(num(self.A(a[0]))), int(num(self.A(a[1])))
                if 1 <= rp <= self.ram_n: R[rp] = '24'
                if 1 <= cp <= self.ram_n: R[cp] = '80'
                new[1] = '0'
            elif c == 'TRESIZED':
                new[1] = '0'
            elif c == 'SYSOPEN':
                path = self.cstr(self.A(a[0])); flags = int(num(self.A(a[1])))
                exists = path in self.fs
                if (not exists) and not (flags & 64): new[1] = '-1'
                else:
                    if flags & 512: self.fs[path] = b''
                    elif not exists: self.fs[path] = b''
                    fd = self.fd_next; self.fd_next += 1
                    self.fd_table[fd] = {'path': path, 'pos': len(self._file_bytes(path)) if flags & 1024 else 0, 'flags': flags}
                    new[1] = str(fd)
            elif c == 'SYSFOPEN':
                path, mode = self.cstr(self.A(a[0])), self.cstr(self.A(a[1]))
                flags = 0 if 'r' in mode and '+' not in mode else (2 if '+' in mode else 1)
                if 'w' in mode: flags |= 64 | 512
                if 'a' in mode: flags |= 64 | 1024
                fd = self.fd_next; self.fd_next += 1
                if path not in self.fs and 'r' in mode: new[1] = '-1'
                else:
                    self.fs.setdefault(path, b''); self.fd_table[fd] = {'path': path, 'pos': 0, 'flags': flags}; new[1] = str(fd)
            elif c in ('SYSREAD', 'SYSFREAD'):
                if c == 'SYSREAD': fd, ptr, count = int(num(self.A(a[0]))), int(num(self.A(a[1]))), max(0, int(num(self.A(a[2])))); size = 1
                else: ptr, size, count, fd = int(num(self.A(a[0]))), max(1, int(num(self.A(a[1])))), max(0, int(num(self.A(a[2])))), int(num(self.A(a[3])))
                need = size * count
                if fd == 0:
                    data = self.stdin_bytes[self.stdin_pos:self.stdin_pos + need]; self.stdin_pos += len(data)
                elif fd in self.fd_table:
                    ent = self.fd_table[fd]; raw = self._file_bytes(ent['path']); pos = ent['pos']; data = raw[pos:pos+need]; ent['pos'] += len(data)
                else: data = b''
                self.putbytes(ptr, data, nul=False)
                new[1] = str(len(data) // size if c == 'SYSFREAD' else len(data))
            elif c in ('SYSWRITE', 'SYSFWRITE'):
                if c == 'SYSWRITE': fd, ptr, count = int(num(self.A(a[0]))), int(num(self.A(a[1]))), max(0, int(num(self.A(a[2])))); size = 1
                else: ptr, size, count, fd = int(num(self.A(a[0]))), max(1, int(num(self.A(a[1])))), max(0, int(num(self.A(a[2])))), int(num(self.A(a[3])))
                data = self.cbytes(ptr, size * count)
                if fd in (1, 2): self.output_bytes.extend(data)
                elif fd in self.fd_table:
                    ent = self.fd_table[fd]; raw = self._file_bytes(ent['path']); pos = ent['pos']
                    if pos > len(raw): raw.extend(b'\0' * (pos - len(raw)))
                    if ent['flags'] & 1024: pos = len(raw)
                    end = pos + len(data)
                    if end > len(raw): raw.extend(b'\0' * (end - len(raw)))
                    raw[pos:end] = data; self._write_fs(ent['path'], raw); ent['pos'] = end
                new[1] = str(len(data) // size if c == 'SYSFWRITE' else len(data))
            elif c == 'SYSCLOSE':
                self.fd_table.pop(int(num(self.A(a[0]))), None); new[1] = '0'
            elif c in ('SYSSEEK', 'SYSFSEEK'):
                fd, off, whence = int(num(self.A(a[0]))), int(num(self.A(a[1]))), int(num(self.A(a[2])))
                if fd not in self.fd_table: new[1] = '-1'
                else:
                    ent = self.fd_table[fd]; size = len(self._file_bytes(ent['path']))
                    ent['pos'] = off if whence == 0 else (ent['pos'] + off if whence == 1 else size + off)
                    new[1] = '0' if c == 'SYSFSEEK' else str(ent['pos'])
            elif c == 'SYSFTELL':
                fd = int(num(self.A(a[0])))
                new[1] = str(self.fd_table[fd]['pos']) if fd in self.fd_table else '-1'
            elif c == 'SYSFTRUNC':
                fd, length = int(num(self.A(a[0]))), max(0, int(num(self.A(a[1]))))
                if fd not in self.fd_table: new[1] = '-1'
                else:
                    ent = self.fd_table[fd]; raw = self._file_bytes(ent['path'])[:length]
                    raw.extend(b'\0' * max(0, length - len(raw))); self._write_fs(ent['path'], raw); new[1] = '0'
            elif c == 'SYSISTTY':
                new[1] = '1' if int(num(self.A(a[0]))) in (0, 1, 2) else '0'
            elif c == 'SYSGETLINE':
                lineptr_cell, cap_cell, fd = int(num(self.A(a[0]))), int(num(self.A(a[1]))), int(num(self.A(a[2])))
                if fd not in self.fd_table: new[1] = '-1'
                else:
                    ent = self.fd_table[fd]; raw = self._file_bytes(ent['path']); pos = ent['pos']
                    end = raw.find(b'\n', pos); end = len(raw) if end < 0 else end + 1
                    data = raw[pos:end]; ent['pos'] = end
                    if not data: new[1] = '-1'
                    else:
                        buf = int(num(self.A(str(lineptr_cell))))
                        cap = int(num(self.A(str(cap_cell))))
                        if not buf or cap < len(data) + 1:
                            buf = self.heap_next; self.heap_next += len(data) + 1; self.heap_allocs[buf] = len(data) + 1
                            R[lineptr_cell] = str(buf); R[cap_cell] = str(len(data) + 1)
                        self.putbytes(buf, data); new[1] = str(len(data))
            elif c == 'CPUTS':
                text = self.cstr(self.A(a[0])) + '\n'; data = text.encode('utf-8'); self.output_bytes.extend(data); new[1] = str(len(data))
            elif c in ('CPRINTF', 'CSNPRINTF', 'CVSNPRINTF', 'CSSCANF', 'CFPRINTF'):
                if c == 'CPRINTF': fmt_ptr, argc, table = int(num(self.A(a[0]))), self.A(a[1]), self.A(a[2]); text = self.c_format(fmt_ptr, argc, table).encode('utf-8'); self.output_bytes.extend(text); new[1] = str(len(text))
                elif c == 'CFPRINTF':
                    fd, fmt_ptr, argc, table = int(num(self.A(a[0]))), int(num(self.A(a[1]))), self.A(a[2]), self.A(a[3])
                    data = self.c_format(fmt_ptr, argc, table).encode('utf-8')
                    if fd in (1, 2): self.output_bytes.extend(data)
                    elif fd in self.fd_table:
                        ent = self.fd_table[fd]; raw = self._file_bytes(ent['path']); pos = ent['pos']
                        end = pos + len(data)
                        if end > len(raw): raw.extend(b'\0' * (end - len(raw)))
                        raw[pos:end] = data; ent['pos'] = end; self._write_fs(ent['path'], raw)
                    else: R[65535] = '9'; new[1] = '-1'; data = b''
                    if new[1] == '': new[1] = str(len(data))
                elif c == 'CSNPRINTF': dst, cap, fmt_ptr, argc, table = int(num(self.A(a[0]))), int(num(self.A(a[1]))), int(num(self.A(a[2]))), self.A(a[3]), self.A(a[4]); text = self.c_format(fmt_ptr, argc, table).encode('utf-8'); self.putbytes(dst, text, max(0, cap - 1)); new[1] = str(len(text))
                elif c == 'CVSNPRINTF':
                    dst, cap, fmt_ptr, ap_cell = int(num(self.A(a[0]))), int(num(self.A(a[1]))), int(num(self.A(a[2]))), int(num(self.A(a[3])))
                    table = ap_cell
                    argc = self.A(str(table)) if table else '0'
                    text = self.c_format(fmt_ptr, argc, table + 1).encode('utf-8') if table else b''
                    self.putbytes(dst, text, max(0, cap - 1)); new[1] = str(len(text))
                else:
                    src, fmt_ptr, argc, table = self.cstr(self.A(a[0])), self.cstr(self.A(a[1])), self.A(a[2]), int(num(self.A(a[3])))
                    import re as _re
                    specs = list(_re.finditer(r'%([-+ #0]*\d*(?:\.\d+)?[hlLz]*)([diuxXsc])', fmt_ptr))
                    matches = _re.findall(r'-?\d+|[^\s]+', src); assigned = 0
                    for idx, m in enumerate(specs):
                        if idx >= max(0, int(num(argc))) or idx >= len(matches): break
                        cell = int(num(self.A(str(table + idx)))); target = int(num(self.A(str(cell))))
                        value = matches[idx]
                        if m.group(2) in 'diuxX': R[target] = str(int(value, 0))
                        elif m.group(2) == 'c': R[target] = str(ord(value[0]))
                        else: self.putbytes(target, value.encode('utf-8'))
                        assigned += 1
                    new[1] = str(assigned)
            elif c == 'PRINT':
                self.out.append(self.A(a[0]))
            elif c == 'CLEAR':
                self.out.append('<CLEAR>')
            elif c == 'INPUT':
                dest = int(num(self.A(a[0])))          # RAM[RAM[引数1]] へ書く
                if 1 <= dest <= self.ram_n:
                    R[dest] = self.stdin.pop(0) if self.stdin else ''
            elif c == 'JMP':
                pc = self.labels.get(self.A(a[0]), -1) + 1 if self.A(a[0]) in self.labels else 0
            elif c in ('JT', 'JF'):
                same = eq(self.A(a[0]), self.A(a[1]))
                if same == (c == 'JT'):
                    lab = self.A(a[2])
                    pc = self.labels[lab] + 1 if lab in self.labels else 0
            elif c == 'IF':
                new[1] = 'TRUE' if eq(self.A(a[0]), self.A(a[1])) else 'FALSE'
            elif c == 'DEKAI':
                new[1] = 'TRUE' if lt(self.A(a[0]), self.A(a[1])) else 'FALSE'
            elif c in ('PLUS', 'MYEPT', 'MTP', 'DIV', 'MOD'):
                x, y = num(self.A(a[0])), num(self.A(a[1]))
                if c == 'PLUS': r = x + y
                elif c == 'MYEPT': r = x - y
                elif c == 'MTP': r = x * y
                elif c == 'DIV': r = x / y if y else 0
                else:
                    r = float('nan') if y == 0 else x - y * (x // y)
                new[1] = fmt(r)
            elif c == 'CAT':
                new[1] = self.A(a[0]) + self.A(a[1])
            elif c == 'LEN':
                new[1] = str(len(self.A(a[0])))
            elif c == 'SUBSTR':
                s, i = self.A(a[0]), int(num(self.A(a[1])))
                new[1] = s[i - 1] if 1 <= i <= len(s) else ''
            elif c == 'RAND':
                lo, hi = num(self.A(a[0])), num(self.A(a[1]))
                new[1] = str(random.randint(int(lo), int(hi)))
            elif c == 'HIKI':
                for i, x in enumerate(a[:3]):
                    k = int(num(self.A(x)))
                    new[i + 1] = self.args[k - 1] if 1 <= k <= len(self.args) else ''
            elif c == 'NSPLIT':
                n, s = int(num(self.A(a[0]))), self.A(a[1]).split('/n')
                new[1] = s[n - 1] if 1 <= n <= len(s) else ''
            elif c == 'WFILE':
                self.fs[self.A(a[0])] = self.A(a[1])
            elif c == 'APPEND':
                self.fs[self.A(a[0])] = self.fs.get(self.A(a[0]), '') + self.A(a[1])
            elif c == 'LFILE':
                d = self.fs.get(self.A(a[0]), '')
                new[1], new[2] = str(len(d.split('/n'))), d
            elif c in ('MKF', 'MKDIR'):
                self.fs.setdefault(self.A(a[1]), '')
            elif c == 'CD':
                self.cwd = self.A(a[0])
            elif c == 'RM':
                self.fs.pop(self.A(a[0]), None)
            elif c == 'PWD':
                new[1] = self.cwd
            elif c in ('H', 'M', 'S', 'MO', 'D', 'Y'):
                t = datetime.datetime.now()
                new[1] = str({'H': t.hour, 'M': t.minute, 'S': t.second, 'MO': t.month, 'D': t.day, 'Y': t.year}[c])
            elif c == 'WAIT':
                pass
            elif c == 'ERROR':
                new[0] = '1'
            elif c == 'ATEXIT':
                label = self.A(a[0])
                self.exit_handlers.append({
                    'label': label, 'ret_cell': int(a[1]),
                    'frame_ptr_cell': int(a[2]), 'frame_count_cell': int(a[3])
                })
                new[1] = '0'
            elif c == 'SIGREG':
                signum = int(num(self.A(a[0])))
                self.signal_handlers[signum] = {
                    'label': self.A(a[1]), 'ret_cell': int(a[2]),
                    'param_cell': int(a[3]),
                    'frame_ptr_cell': int(a[4]), 'frame_count_cell': int(a[5])
                }
                new[1] = '0'
            elif c == 'CALLBACK_RET':
                if not self.callback_frames:
                    raise RuntimeError('CALLBACK_RET without callback')
                frame = self.callback_frames.pop()
                for addr, old in zip(frame['addresses'], frame['saved']): R[addr] = old
                if frame['reason'] == 'exit':
                    next_pc = self._start_exit_callback()
                    if next_pc is None:
                        break
                    pc = next_pc
                else:
                    pc = frame['resume_pc']
            elif c == 'EXIT':
                if a:
                    self.process_exit_code = int(num(self.A(a[0])))
                next_pc = self._start_exit_callback()
                if next_pc is None:
                    break
                pc = next_pc
            else:
                raise NotImplementedError(c)
            ret = new
        return self.out


if __name__ == '__main__':
    with open(sys.argv[1], encoding='utf-8') as f:
        for line in VM(f.read(), sys.argv[2:], sys.stdin.read().split('\n') if not sys.stdin.isatty() else []).run():
            print(line)
