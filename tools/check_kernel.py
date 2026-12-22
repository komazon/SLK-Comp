#!/usr/bin/env python3
"""Snowleo_Kernel*.sb3 の `基礎` ブロックを調べ、コンパイラ(silkc/snowleo.py)の前提とずれていないか確認する。

新しい sb3 が届いたら最初にこれを実行する。
  python tools/check_kernel.py Snowleo_Kernel_xxxx.sb3             # 前提の確認 + 基準との比較
  python tools/check_kernel.py Snowleo_Kernel_xxxx.sb3 --save      # 今回の版を基準として保存(確認後に)
基準は tools/snowleo_kernel_baseline.json (命令ごとの定義の指紋)。
終了コード: 0=変更なし/前提OK, 1=命令の変更・追加・削除あり, 2=コンパイラの前提が崩れている
"""
import argparse
import hashlib
import json
import os
import re
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
BASELINE = os.path.join(HERE, 'snowleo_kernel_baseline.json')


def load_project(path):
    with zipfile.ZipFile(path) as z:
        return json.loads(z.read('project.json'))


class Dumper:
    """ブロック列を、ID に依存しない文字列に整形する(命令定義の指紋用)。"""

    def __init__(self, blocks):
        self.B = blocks

    def val(self, inp):
        if inp is None:
            return '?'
        v = inp[1]
        if isinstance(v, list):
            return repr(v[1]) if v[0] in (4, 5, 6, 7, 8, 9, 10) else ('$' + str(v[1]) if v[0] == 12 else '@' + str(v[1]))
        if isinstance(v, str) and v in self.B:
            return '(' + self.expr(v) + ')'
        return repr(v)

    def expr(self, bid):
        b = self.B[bid]
        op, i, f = b['opcode'], b['inputs'], b['fields']
        if op == 'argument_reporter_string_number':
            return '%' + f['VALUE'][0]
        if op == 'data_variable':
            return '$' + f['VARIABLE'][0]
        if op == 'data_itemoflist':
            return f['LIST'][0] + '[' + self.val(i['INDEX']) + ']'
        fs = ','.join(str(v[0]) for v in f.values())
        return op + '[' + fs + '](' + ', '.join(k + '=' + self.val(v) for k, v in i.items()
                                                 if not k.startswith('SUBSTACK')) + ')'

    def stack(self, bid, ind=0):
        out = []
        while bid:
            b = self.B[bid]
            op, i, f = b['opcode'], b['inputs'], b['fields']
            pad = '  ' * ind
            if op == 'procedures_call':
                out.append(pad + 'CALL ' + b['mutation']['proccode'] + ' [' + ', '.join(self.val(v) for v in i.values()) + ']')
            elif op in ('control_if', 'control_if_else', 'control_repeat', 'control_forever', 'control_repeat_until'):
                c = self.val(i['CONDITION']) if 'CONDITION' in i else (self.val(i['TIMES']) if 'TIMES' in i else '')
                out.append(pad + op + ' ' + c)
                if i.get('SUBSTACK') and i['SUBSTACK'][1]:
                    out += self.stack(i['SUBSTACK'][1], ind + 1)
                if i.get('SUBSTACK2') and i['SUBSTACK2'][1]:
                    out.append(pad + 'else')
                    out += self.stack(i['SUBSTACK2'][1], ind + 1)
            else:
                out.append(pad + op + ' ' + ','.join(str(v[0]) for v in f.values()) + ' ' + ', '.join(
                    k + '=' + self.val(v) for k, v in i.items()))
            bid = b['next']
        return out


def kiso_branches(project):
    """基礎ブロックの分岐を {命令コード: 定義テキスト} で返す。"""
    main = next(t for t in project['targets'] if t['name'] == 'Main')
    B = main['blocks']
    proto = next(b for b in B.values() if isinstance(b, dict) and b['opcode'] == 'procedures_prototype'
                 and b['mutation']['proccode'].startswith('基礎'))
    first_arg = json.loads(proto['mutation']['argumentnames'])[0]
    d = Dumper(B)
    branches = {}
    for b in B.values():
        if not isinstance(b, dict) or b['opcode'] not in ('control_if_else', 'control_if'):
            continue
        cond = B.get(b['inputs']['CONDITION'][1]) if isinstance(b['inputs'].get('CONDITION', [0, None])[1], str) else None
        if not cond or cond['opcode'] != 'operator_equals':
            continue
        a, c = cond['inputs']['OPERAND1'][1], cond['inputs']['OPERAND2'][1]
        if not (isinstance(a, str) and a in B and B[a]['opcode'] == 'argument_reporter_string_number'
                and B[a]['fields']['VALUE'][0] == first_arg and isinstance(c, list)):
            continue
        if not re.fullmatch(r'\d+', str(c[1])):
            continue                      # 'INPUT' など数値でない比較は命令コードではない
        sub = b['inputs'].get('SUBSTACK')
        branches[str(c[1])] = '\n'.join(d.stack(sub[1])) if sub and sub[1] else ''
    return branches, B, d


RUNTIME_PROCS = ('命令読込', '命令実行', 'ジャンプ先', 'プロセス生成', 'プロセス実行', 'プロセス解放', 'Virtual-Ase-Run')


def runtime_procs(project):
    """実行ループ側(命令の読み込み・実行・ジャンプ・プロセス管理)の定義を {名前: テキスト} で返す。"""
    main = next(t for t in project['targets'] if t['name'] == 'Main')
    B = main['blocks']
    d = Dumper(B)
    out = {}
    for bid, b in B.items():
        if isinstance(b, dict) and b['opcode'] == 'procedures_definition':
            code = B[b['inputs']['custom_block'][1]]['mutation']['proccode']
            name = code.split(' ')[0]
            if name in RUNTIME_PROCS:
                out[name] = '\n'.join(d.stack(bid))
    return out


def key_writer(project):
    """常駐のキー入力スクリプト(RAM[1] へ書き込む)の有無と、キー文字列の一覧。"""
    main = next(t for t in project['targets'] if t['name'] == 'Main')
    B = main['blocks']
    strings, ram1 = [], False
    for bid, b in B.items():
        if not isinstance(b, dict) or not b.get('topLevel') or b['opcode'] != 'event_whenflagclicked':
            continue
        seen, st = set(), [bid]
        while st:
            x = st.pop()
            if not x or x in seen or x not in B or not isinstance(B[x], dict):
                continue
            seen.add(x)
            bb = B[x]
            if bb['opcode'] == 'data_replaceitemoflist' and bb['fields']['LIST'][0] == 'RAM':
                idx = bb['inputs']['INDEX'][1]
                ram1 = ram1 or (isinstance(idx, list) and str(idx[1]) == '1')
            if bb['opcode'] == 'operator_join':
                s2 = bb['inputs']['STRING2'][1]
                if isinstance(s2, list):
                    strings.append(str(s2[1]))
            for v in bb['inputs'].values():
                if isinstance(v, list):
                    st += [e for e in v[1:] if isinstance(e, str)]
            if bb['next']:
                st.append(bb['next'])
    return ram1, sorted(set(strings))


def md5(s):
    return hashlib.md5(s.encode('utf-8')).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('sb3')
    ap.add_argument('--save', action='store_true', help='今回の版を基準として保存する')
    a = ap.parse_args()
    project = load_project(a.sb3)
    branches, B, _ = kiso_branches(project)
    from silkc.snowleo import KERNEL_OPCODES
    expected = {str(v) for v in KERNEL_OPCODES.values()}
    found = set(branches)
    status = 0
    print(f'{os.path.basename(a.sb3)}: 基礎 の命令 {len(found)} 個')

    # 1. コンパイラが前提とする命令コード
    missing = sorted(expected - found, key=int)
    extra = sorted(found - expected, key=int)
    if missing:
        print('!! コンパイラが使う命令がカーネルに無い:', ', '.join(missing)); status = 2
    if extra:
        print('-- コンパイラ未対応の新しい命令コード:', ', '.join(extra), '(snowleo.py に追加するか確認)')

    # 2. 個別の前提
    def has(code, needle):
        return needle in branches.get(code, '')
    checks = [
        ('JMP(9) がラベルを "45名前" で検索', has('9', "'45'")),
        ('JT(40) がラベルを "45名前" で検索', has('40', "'45'")),
        ('JF(41) がラベルを "45名前" で検索', has('41', "'45'")),
        ('DEKAI(23) が 1/0 を返す', has('23', "'1'") and has('23', "'0'") and not has('23', 'TRUE')),
        ('IF(10) が即値比較(RAMを引かない)', "RAM[(%2)]" not in branches.get('10', '')),
        ('D(38)/Y(39) は値を返り1に置く(補正が必要)', not has('38', "'0'") ),
        ('LFILE(15) の返り3を空に上書きしない', not re.search(r"INDEX='3'.*ITEM=''", branches.get('15', '').splitlines()[-1] if branches.get('15') else '')),
    ]
    for name, ok in checks:
        print(('OK  ' if ok else 'NG  ') + name)
    rt = runtime_procs(project)
    if 'ジャンプ先' in rt:   # プロセス方式のカーネル: ラベル検索は ジャンプ先 が行う
        ok = "'45'" in rt['ジャンプ先']
        print(('OK  ' if ok else 'NG  ') + 'ジャンプ先 が自プロセスの行から "45名前" を検索')
        if not ok:
            status = 2
    if '命令読込' in rt:
        ok = "'46'" in rt['命令読込']
        print(('OK  ' if ok else 'NG  ') + '命令46 でプロセス終了')
        if not ok:
            status = 2
    ram1, keys = key_writer(project)
    print(('OK  ' if ram1 else 'NG  ') + 'RAM[1] へキー入力を書き込む常駐スクリプト' + (f' (キー文字列 {len(keys)} 種)' if ram1 else ''))
    if not ram1:
        status = 2
    if not all(ok for name, ok in checks[:4]):
        status = 2

    # 3. 基準との比較
    current = {'opcodes': {k: md5(v) for k, v in sorted(branches.items(), key=lambda kv: int(kv[0]))},
               'runtime': {k: md5(v) for k, v in sorted(rt.items())},
               'key_strings': keys}
    if a.save:
        json.dump({'sb3': os.path.basename(a.sb3), **current}, open(BASELINE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print('基準を保存しました:', BASELINE)
        return status
    if os.path.exists(BASELINE):
        base = json.load(open(BASELINE, encoding='utf-8'))
        print(f'基準({base["sb3"]})との比較:')
        bo, co = base['opcodes'], current['opcodes']
        added = sorted(set(co) - set(bo), key=int)
        removed = sorted(set(bo) - set(co), key=int)
        changed = sorted((k for k in co if k in bo and co[k] != bo[k]), key=int)
        for label, ks in (('追加', added), ('削除', removed), ('定義が変更', changed)):
            if ks:
                print(f'  {label}:', ', '.join(ks)); status = max(status, 1)
        br_, cr_ = base.get('runtime', {}), current['runtime']
        rchanged = sorted(k for k in set(br_) | set(cr_) if br_.get(k) != cr_.get(k))
        if rchanged:
            print('  実行ループ側(プロセス管理)が変更:', ', '.join(rchanged)); status = max(status, 1)
        if base.get('key_strings') != keys:
            print('  キー入力の文字列が変更'); status = max(status, 1)
        if not (added or removed or changed or rchanged) and base.get('key_strings') == keys:
            print('  命令・キー入力とも変更なし')
    else:
        print('基準ファイルがありません。--save で作成してください')
    return status


if __name__ == '__main__':
    sys.exit(main())
