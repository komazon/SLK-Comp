#!/usr/bin/env python3
"""Snowleo_Kernel.sb3 の `基礎` ブロック(数値コード1~44)と Virtual-Ase-Run の実行ループを
Python で再現した検証用VM。コンパイラ出力(--target snowleo)の動作確認に使う。

sb3 の挙動をそのまま再現している点(仕様書と異なる部分):
  * IF(10) は引数を RAM アドレスではなく即値として比較する
  * JMP(9) も JT/JF(40/41) も prog から "45名前" の行を探す (Snowleo_Kernel_1.sb3)
  * IF(10)/DEKAI(23) の結果は TRUE/FALSE ではなく 1/0
  * D(38)/Y(39) は値を返り1に置く
  * RAM[1] はカーネルの常駐スクリプトが現在のキーを書き込む(--keys で再現)
  * 未知コード(例: "LAB x", "45x")は何もしない
  * LFILE(15) の返り3は各行の前に /n が付く
使い方: python tools/snowleo_vm.py prog.silk [--ram 1024] [--stdin "text"]
"""
import argparse
import datetime
import math
import random
import sys


def is_ws(s):
    return s.strip() == ''


def num(v):
    s = str(v)
    if is_ws(s):
        return float('nan') if s != '' else 0.0
    try:
        return float(s)
    except ValueError:
        return float('nan')


def tonum(v):
    n = num(v)
    return 0.0 if n != n else n


def fmt(x):
    if isinstance(x, str):
        return x
    if x != x:
        return 'NaN'
    if x in (float('inf'), float('-inf')):
        return 'Infinity' if x > 0 else '-Infinity'
    if x == int(x) and abs(x) < 1e21:
        return str(int(x))
    return repr(x)


def cmp(a, b):
    a, b = str(a), str(b)
    n1 = 0.0 if a == '' else num(a)
    n2 = 0.0 if b == '' else num(b)
    if a != '' and is_ws(a):
        n1 = float('nan')
    if b != '' and is_ws(b):
        n2 = float('nan')
    if n1 != n1 or n2 != n2 or a == '' or b == '':
        if a == '' or b == '':
            a2, b2 = a.lower(), b.lower()
            return (a2 > b2) - (a2 < b2)
        a2, b2 = a.lower(), b.lower()
        return (a2 > b2) - (a2 < b2)
    return (n1 > n2) - (n1 < n2)


def eq(a, b):
    return cmp(a, b) == 0


class Kernel:
    def __init__(self, prog, ram=1024, stdin='', keys=()):
        self.keys = list(keys)       # RAM[1] に現れるキー文字列(カーネルの常駐キー入力スクリプトの再現)
        self.cur = ''
        self.kp = 0
        self.prog = prog
        self.RAM = [''] * (ram + 1)    # 1始まり。[0] は未使用
        self.ret = ['0', '', '', '']
        self.PC = 0
        self.out = []
        self.stdin = list(stdin)
        self.files = {}
        self.steps = 0

    # Scratch の list 操作
    def item(self, lst, idx):
        i = num(idx)
        if i != i or i != int(i):
            return ''
        i = int(i)
        return lst[i] if 1 <= i < len(lst) else ''

    def R(self, idx):
        i = num(idx)
        if i == 1:
            return self.keyread()
        return self.item(self.RAM, idx)

    def keyread(self):
        """RAM[1] は常駐スクリプトが現在押されているキーを書き込む(無押下は空)。
        空のまま2回読まれたら次のキーが現れ、3回読まれたら離される、として再現する。"""
        self.kp += 1
        if self.cur == '':
            if self.keys and self.kp >= 2:
                self.cur = self.keys.pop(0)
                self.kp = 0
            return self.cur
        v = self.cur
        if self.kp >= 3:
            self.cur = ''
            self.kp = 0
        return v

    def setram(self, idx, val):
        i = num(idx)
        if i != i or i != int(i):
            return
        i = int(i)
        if 1 <= i < len(self.RAM):
            self.RAM[i] = val

    def itemnum(self, text):
        for i, line in enumerate(self.prog, 1):
            if eq(line, text):
                return i
        return 0

    def setret(self, a='0', b='', c='', d=''):
        self.ret = [a, b, c, d]

    def run(self, max_steps=5_000_000):
        self.PC = 0
        code = ''
        while not (self.PC == len(self.prog) + 1 or code == '46'):
            self.steps += 1
            if self.steps > max_steps:
                raise RuntimeError('step limit')
            self.PC += 1
            line = self.prog[self.PC - 1] if self.PC <= len(self.prog) else ''
            code, a1, a2, a3, a4 = '', '', '', '', ''
            if line != '' and len(line) > 1:
                i = 0
                while i < len(line) and line[i] != ' ':
                    code += line[i]
                    i += 1
                if code == '46':
                    break
                i += 1
                if code in ('1', '5'):
                    while i < len(line) and line[i] != '"':
                        a1 += line[i]
                        i += 1
                    i += 1
                    while i < len(line) and line[i] != '"':
                        a2 += line[i]
                        i += 1
                else:
                    args = []
                    for _ in range(3):
                        t = ''
                        while i < len(line) and line[i] != ' ':
                            t += line[i]
                            i += 1
                        i += 1
                        args.append(t)
                    a1, a2, a3 = args
            self.kiso(code, a1, a2, a3, a4)
        if self.out:
            pass
        return self.out

    # 基礎 %1=code %2.. = 引数1..  (sb3 の %2 が仕様書の「引数1」)
    def kiso(self, code, p2, p3, p4, p5):
        R, ret = self.R, self.setret
        c = code
        try:
            n = int(float(c)) if num(c) == num(c) and c.strip() != '' else None
        except ValueError:
            n = None
        if n == 50:
            self.out.append(f'<PEN {p2} {p3} {p4}>'); self.setret(); return
        if n == 51:
            self.out.append(f'<CURSOR {p2} {p3}>'); self.setret(); return
        if n is None or n < 1 or n > 44:
            return
        if n == 1:
            self.setram(R(p2), R(p3)); ret()
        elif n == 2:
            ret('0', R(R(p2)), R(R(p3)), R(R(p4)))
        elif n == 3:
            self.out.append(str(R(p2))); ret()
        elif n == 4:
            self.out.append('<CLEAR>'); ret()
        elif n == 5:
            self.setram(p2, p3); ret()
        elif n == 6:
            ret('0', R(p2), R(p3), R(p4))
        elif n == 7:
            self.setram(R(p2), self.item(self.ret_list(), R(p3))); ret()
        elif n == 8:
            s = ''
            while self.stdin:
                ch = self.stdin.pop(0)
                if ch == '\n':
                    break
                s += ch
                if R(p3) == 'any':
                    break
            self.setram(R(p2), s); ret()
        elif n == 9:
            self.PC = self.itemnum('45' + str(R(p2))); ret()
        elif n == 10:
            ret('0', '1' if eq(p2, p3) else '0')
        elif n in (11, 13, 14, 16):
            ret()
        elif n == 15:
            lines = self.files.get(R(p2), '')
            parts = lines.split('/n') if lines else []
            ret('0', str(len(parts)), ''.join('/n' + x for x in parts))
        elif n == 17:
            self.files[R(p2)] = R(p3); ret()
        elif n == 31:
            self.files[R(p2)] = self.files.get(R(p2), '') + str(R(p3)); ret()
        elif n == 18:
            ret('0', fmt(tonum(R(p2)) + tonum(R(p3))))
        elif n == 19:
            ret('0', fmt(tonum(R(p2)) - tonum(R(p3))))
        elif n == 20:
            ret('0', fmt(tonum(R(p2)) * tonum(R(p3))))
        elif n == 21:
            d = tonum(R(p3))
            x = tonum(R(p2))
            ret('0', fmt(x / d if d != 0 else (float('inf') if x > 0 else float('-inf') if x < 0 else float('nan'))))
        elif n == 22:
            pass
        elif n == 23:
            ret('0', '1' if cmp(R(p2), R(p3)) < 0 else '0')
        elif n == 24:
            ret('1')
        elif n == 25:
            self.PC = len(self.prog) + 1; ret()
        elif n == 26:
            ret()
        elif n == 27:
            a, b = tonum(R(p2)), tonum(R(p3))
            if b == 0:
                r = float('nan')
            else:
                r = math.fmod(a, b)
                if r / b < 0:
                    r += b
            ret('0', fmt(r))
        elif n == 28:
            s, k = str(R(p2)), num(R(p3))
            ch = ''
            if k == k and k == int(k) and 1 <= k <= len(s):
                ch = s[int(k) - 1]
            ret('0', ch)
        elif n == 29:
            ret('0', fmt(R(p2)) + fmt(R(p3)))
        elif n == 30:
            ret('0', str(len(str(R(p2)))))
        elif n == 32:
            ret('0', '/')
        elif n == 33:
            a, b = tonum(R(p2)), tonum(R(p3))
            lo, hi = min(a, b), max(a, b)
            v = random.randint(int(lo), int(hi)) if lo == int(lo) and hi == int(hi) else random.uniform(lo, hi)
            ret('0', fmt(v))
        elif 34 <= n <= 39:
            t = datetime.datetime.now()
            v = {34: t.hour, 35: t.minute, 36: t.second, 37: t.month, 38: t.day, 39: t.year}[n]
            if n >= 38:
                ret(str(v), '', '', '')            # sb3 は D/Y を返り1に置く
            else:
                ret('0', str(v))
        elif n == 40:
            if eq(R(p2), R(p3)):
                self.PC = self.itemnum('45' + str(R(p4)))
        elif n == 41:
            if not eq(R(p2), R(p3)):
                self.PC = self.itemnum('45' + str(R(p4)))
        elif n == 12:
            ret('0', '0', '')
        elif n == 42 or n == 43 or n == 44:
            ret()

    def ret_list(self):
        return [''] + self.ret


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('file')
    ap.add_argument('--ram', type=int, default=1024)
    ap.add_argument('--stdin', default='')
    ap.add_argument('--steps', type=int, default=5_000_000)
    ap.add_argument('--keys', default='', help='RAM[1] に現れるキー文字列をカンマ区切りで (例: a,/e[A,/r,^c)')
    a = ap.parse_args()
    prog = open(a.file, encoding='utf-8').read().split('\n')
    if prog and prog[-1] == '':
        prog.pop()
    vm = Kernel(prog, a.ram, a.stdin, [k for k in a.keys.split(',') if k])
    out = vm.run(a.steps)
    print('\n'.join(out))
    print(f'[steps={vm.steps}]', file=sys.stderr)


if __name__ == '__main__':
    main()
