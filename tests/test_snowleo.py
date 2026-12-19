"""--target snowleo (Snowleo_Kernel.sb3 の数値コード命令) の検証。tools/snowleo_vm.py は sb3 `基礎` の挙動を再現している。"""
import datetime
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'tools')]

from silkc import compile_c, CompileError  # noqa: E402
from silkc.snowleo import KERNEL_OPCODES, encode  # noqa: E402
from snowleo_vm import Kernel  # noqa: E402


def build(src, ram=None):
    text, gen = compile_c(src, target='snowleo', ram_size=ram)
    return text, gen


def run(src, stdin='', ram=None, steps=2_000_000):
    text, _ = build(src, ram)
    prog = text.split('\n')
    if prog[-1] == '':
        prog.pop()
    vm = Kernel(prog, ram or 1024, stdin)
    return vm.run(steps), vm


class SnowleoTests(unittest.TestCase):
    def test_only_numeric_codes_and_label_markers(self):
        text, _ = build('int main(void){ int i; for(i=0;i<3;i++) printf("%d\\n", i); return 0; }')
        allowed = set(str(v) for v in KERNEL_OPCODES.values())
        for ln in text.split('\n'):
            if not ln:
                continue
            head = ln.split(' ', 1)[0]
            self.assertTrue(head in allowed or re.match(r'^45\S+$', head), ln)
        self.assertNotIn('/n', text)

    def test_labels_are_only_45_lines(self):
        text, _ = build('int main(void){ int i=0; while(i<2) i++; return i; }')
        lines = text.split('\n')
        self.assertFalse([ln for ln in lines if ln.startswith('LAB ')])
        self.assertTrue([ln for ln in lines if re.match(r'^45\S+$', ln)])

    def test_comparison_results_are_1_and_0(self):
        text, _ = build('int main(void){ return 1 < 2; }')
        self.assertNotIn('TRUE', text)
        self.assertNotIn('FALSE', text)

    def test_if_compares_ram_values_not_immediates(self):
        out, _ = run('int main(void){ int a=5; int b=5; int c=6; printf("%d %d\\n", a==b, a==c); return 0; }')
        self.assertEqual(out, ['1 0'])

    def test_printf_putchar_and_flush_at_exit(self):
        out, _ = run('int main(void){ putchar(72); putchar(105); putchar(10); putchar(33); return 0; }')
        self.assertEqual(out, ['Hi', '!'])

    def test_malloc_free_reuse_and_calloc_zero(self):
        src = '''int main(void){
          int *a = malloc(6); int i; for(i=0;i<6;i++) a[i]=9;
          int *b = malloc(2); b[0]=1; b[1]=2;
          free(a);
          int *c = calloc(3,1);
          printf("%d %d %d %d\\n", c[0], c[1], c[2], b[1]);
          free(c); free(b);
          int *d = malloc(9);
          for(i=0;i<9;i++) d[i]=i;
          printf("%d %d\\n", d[0], d[8]);
          return 0; }'''
        out, _ = run(src)
        self.assertEqual(out, ['0 0 0 2', '0 8'])

    def test_malloc_failure_returns_null(self):
        out, _ = run('int main(void){ int *p = malloc(5000); printf("%d\\n", p == 0); return 0; }')
        self.assertEqual(out, ['1'])

    def test_getchar_uses_input_any_and_returns_char_code(self):
        src = 'int main(void){ int c = getchar(); printf("%d\\n", c); return 0; }'
        self.assertEqual(run(src, stdin='a')[0], ['97'])
        self.assertEqual(run(src, stdin='5')[0], ['53'])
        self.assertEqual(run(src, stdin=' ')[0], ['32'])
        self.assertEqual(run(src, stdin='\n')[0], ['10'])      # Enter は文字が入らず空 -> 10

    def test_day_and_year_read_from_return1(self):
        out, _ = run('int main(void){ printf("%d %d\\n", year(), day()); return 0; }')
        now = datetime.datetime.now()
        self.assertEqual(out, [f'{now.year} {now.day}'])

    def test_case_insensitive_label_collision_is_rejected(self):
        src = 'int Foo(void){return 1;} int foo(void){return 2;} int main(void){ return Foo()+foo(); }'
        with self.assertRaises(CompileError):
            build(src)

    def test_small_ram_is_reported(self):
        with self.assertRaises(CompileError):
            build('int main(void){ int big[2000]; big[0]=1; return 0; }')
        build('int main(void){ int big[2000]; big[0]=1; return 0; }', ram=4096)

    def test_opcode_table_matches_sb3_numeric_range(self):
        # SB3 基礎 block's executable command IDs are 1..44.
        # 45-prefixed rows are label-search markers, not executable opcodes;
        # 46 is the interpreter's exit/end marker, not a C instruction.
        self.assertEqual(set(KERNEL_OPCODES.values()), set(range(1, 45)))
        self.assertEqual(len(KERNEL_OPCODES), len(set(KERNEL_OPCODES.values())))

    def test_unlowered_instruction_is_rejected(self):
        class Dummy:
            def newlabel(self):
                return 'L0'
            def const(self, value):
                return 1
            notes = []
        with self.assertRaises(CompileError):
            encode(Dummy(), ['NOT_IN_SB3 1 2'])

    def test_unemulatable_operations_fail_instead_of_silent_noop(self):
        for call in ('PENDOT(0xFF0000, 1, 2);',
                     'TKEYHIT();',
                     'RAMKANRI();'):
            with self.subTest(call=call):
                with self.assertRaises(CompileError):
                    build('int main(void){ ' + call + ' return 0; }')


if __name__ == '__main__':
    unittest.main()
