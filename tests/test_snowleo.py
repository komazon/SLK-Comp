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


def run(src, stdin='', ram=None, steps=2_000_000, keys=()):
    text, _ = build(src, ram)
    prog = text.split('\n')
    if prog[-1] == '':
        prog.pop()
    vm = Kernel(prog, ram or 1024, stdin, keys)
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

    def test_ram_cell_1_is_reserved_for_kernel_key_input(self):
        text, _ = build('int main(void){ int a = 5; return a; }')
        for ln in text.split('\n'):
            if ln.startswith('5 1"'):
                self.fail('RAM[1] はカーネルが書き込むため変数に使えません: ' + ln)

    def test_getchar_reads_ram1_and_returns_char_code(self):
        src = 'int main(void){ int c = getchar(); printf("%d\\n", c); return 0; }'
        for key, code in (('a', 97), ('5', 53), (' ', 32), ('/r', 13), ('/e', 27), ('^c', 3), ('^a', 1),
                          ('\\x08', 8), ('/', 47), ('^', 94)):
            with self.subTest(key=key):
                self.assertEqual(run(src, keys=[key])[0], [str(code)])

    def test_getchar_splits_arrow_escape_sequence(self):
        src = 'int main(void){ printf("%d %d %d\\n", getchar(), getchar(), getchar()); return 0; }'
        self.assertEqual(run(src, keys=['/e[A'])[0], ['27 91 65'])

    def test_getchar_needs_release_between_keys(self):
        src = 'int main(void){ printf("%d %d\\n", getchar(), getchar()); return 0; }'
        self.assertEqual(run(src, keys=['a', 'a'])[0], ['97 97'])

    def test_kbhit_reports_pending_key_without_consuming_it(self):
        src = 'int main(void){ int n = 0; while (!kbhit()) n++; printf("%d\\n", getchar()); return 0; }'
        self.assertEqual(run(src, keys=['z'])[0], ['122'])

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
        self.assertEqual(set(KERNEL_OPCODES.values()), set(range(1, 45)) | {50, 51})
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
        for call in ('int a = getchar(); PENDOT(0xFF0000, a, 2);',
                     'RAMKANRI();'):
            with self.subTest(call=call):
                with self.assertRaises(CompileError):
                    build('int main(void){ ' + call + ' return 0; }')


class PenTests(unittest.TestCase):
    def test_pendot_with_literals_uses_opcode_50(self):
        text, _ = build('int main(void){ PENDOT(0xFF8000, 10, -20); return 0; }')
        self.assertIn('50 #FF8000 10 -20', text.split('\n'))
        out, _ = run('int main(void){ PENDOT("#00ff7f", 3, 4); return 0; }')
        self.assertEqual(out, ['<PEN #00FF7F 3 4>'])


class FprintfTests(unittest.TestCase):
    def test_fprintf_to_stdout_and_stderr_prints_to_cli(self):
        out, _ = run('int main(void){ int n = 5; fprintf(stderr, "n=%d\\n", n); fprintf(stdout, "ok\\n"); return 0; }')
        self.assertEqual(out, ['n=5', 'ok'])

    def test_fprintf_to_other_stream_is_rejected(self):
        with self.assertRaises(CompileError):
            build('int main(void){ fprintf(0, "x"); return 0; }')


class ColorCodeTests(unittest.TestCase):
    """Snowleo Kernel は文字列中の \\#RRGGBB| を描画せず、以降の文字をその色にする。"""

    def test_backslash_hash_escape_passes_through_to_print(self):
        out, _ = run('int main(void){ printf("\\#008080|hello\\n"); return 0; }')
        self.assertEqual(out, ['\\#008080|hello'])

    def test_color_code_can_be_built_with_putchar(self):
        out, _ = run('int main(void){ putchar(92); putchar(35); putchar(48); putchar(124); putchar(65); putchar(10); return 0; }')
        self.assertEqual(out, ['\\#0|A'])

    def test_snowleo_header_color_macros_concatenate(self):
        text, _ = compile_c('#include "snowleo.h"\nint main(void){ printf(SL_RED "error" SL_WHITE " ok\\n"); return 0; }',
                            target='snowleo', include_dirs=[os.path.join(ROOT, 'include')])
        vm = Kernel(text.split('\n')[:-1], 1024, '')
        self.assertEqual(vm.run(500000), ['\\#ff0000|error\\#ffffff| ok'])


class CallAndStringTests(unittest.TestCase):
    def test_function_arguments_and_return_values(self):
        out, _ = run('int g(int n){ if(n<2) return 1; return n+1; } int main(void){ printf("%d %d\\n", g(1), g(5)); return 0; }')
        self.assertEqual(out, ['1 6'])

    def test_recursion(self):
        src = ('int f(int n){ if(n<2) return 1; return n*f(n-1); } '
               'int fib(int n){ return n<2?n:fib(n-1)+fib(n-2); } '
               'int main(void){ printf("%d %d\\n", f(5), fib(7)); return 0; }')
        self.assertEqual(run(src, ram=4096)[0], ['120 13'])

    def test_mutual_recursion_and_locals_survive(self):
        src = ('int ev(int n); int od(int n){ return n==0?0:ev(n-1); } int ev(int n){ return n==0?1:od(n-1); } '
               'int f(int n){ int a=n*10; if(n>0){ int r=f(n-1); return a+r; } return a; } '
               'int main(void){ printf("%d %d %d\\n", ev(4), ev(5), f(3)); return 0; }')
        self.assertEqual(run(src, ram=4096)[0], ['1 0 60'])

    def test_printf_percent_s_prints_the_string(self):
        out, _ = run('int main(void){ char b[8]; b[0]=72; b[1]=105; b[2]=0; printf("[%s] [%s] %d\\n", b, "lit", 3); return 0; }')
        self.assertEqual(out, ['[Hi] [lit] 3'])

    def test_puts_and_print_literal(self):
        out, _ = run('int main(void){ char *p="hello"; puts(p); puts("world"); print("hi there"); return 0; }')
        self.assertEqual(out, ['hello', 'world', 'hi there'])

    def test_percent_s_can_carry_color_code(self):
        out, _ = run('int main(void){ printf("%s%s\\n", "\\#ff0000|", "red"); return 0; }')
        self.assertEqual(out, ['\\#ff0000|red'])


class AnsiColorTests(unittest.TestCase):
    """標準Cの ANSI エスケープ(<stdio.h> の printf だけ)で色を付けられる。"""

    def test_basic_sgr_colors_and_reset(self):
        out, _ = run('int main(void){ printf("\\033[31mred\\033[0m ok\\n"); return 0; }')
        self.assertEqual(out, ['\\#cd0000|red\\#ffffff|\\#000000\u00a5 ok'])

    def test_bright_256_and_truecolor(self):
        src = ('int main(void){ puts("\\033[94mblue"); print("\\e[38;2;1;2;3mrgb"); '
               'printf("\\033[38;5;208mo\\n"); return 0; }')
        self.assertEqual(run(src)[0], ['\\#5c5cff|blue', '\\#010203|rgb', '\\#ff8700|o'])

    def test_unrepresentable_attributes_are_dropped(self):
        out, _ = run('int main(void){ printf("\\033[1m\\033[4mAB\\n"); return 0; }')
        self.assertEqual(out, ['AB'])

    def test_background_colors_use_yen_terminator(self):
        src = 'int main(void){ printf("\\033[44mA\\033[101mB\\033[48;2;1;2;3mC\\033[49mD\\n"); return 0; }'
        self.assertEqual(run(src)[0], ['\\#0000ee\u00a5A\\#ff0000\u00a5B\\#010203\u00a5C\\#000000\u00a5D'])

    def test_inverse_swaps_foreground_and_background(self):
        src = 'int main(void){ printf("\\033[31;42mA\\033[7mB\\033[27mC\\033[0m\\n"); return 0; }'
        self.assertEqual(run(src)[0], [
            '\\#cd0000|\\#00cd00\u00a5A'
            '\\#00cd00|\\#cd0000\u00a5B'
            '\\#cd0000|\\#00cd00\u00a5C'
            '\\#ffffff|\\#000000\u00a5'])

    def test_cursor_position_becomes_instruction_51(self):
        src = ('int main(void){ printf("\\033[5;10Hhello %d\\n", 3); puts("\\033[H"); print("\\033[3;1Hx"); '
               'return 0; }')
        self.assertEqual(run(src)[0], ['<CURSOR 5 10>', 'hello 3', '<CURSOR 1 1>', '<CURSOR 3 1>', 'x'])
        text, _ = build('int main(void){ printf("\\033[5;10Hz\\n"); return 0; }')
        self.assertIn('51 5 10', text.split('\n'))

    def test_yen_sign_is_written_as_utf8(self):
        text, _ = build('int main(void){ printf("\\033[44mX\\n"); return 0; }')
        self.assertIn('\u00a5', text)

    def test_fprintf_stderr_with_ansi(self):
        out, _ = run('int main(void){ fprintf(stderr, "\\033[91merr:\\033[0m %d\\n", 5); return 0; }')
        self.assertEqual(out, ['\\#ff0000|err:\\#ffffff|\\#000000\u00a5 5'])


class OneCharLineTests(unittest.TestCase):
    def test_no_instruction_line_is_shorter_than_two_characters(self):
        text, _ = build('int main(void){ clear(); return 0; }')
        self.assertFalse([ln for ln in text.split('\n') if ln and len(ln) <= 1], 'カーネルは1文字の行を実行しません')
        self.assertIn('4 0', text.split('\n'))


if __name__ == '__main__':
    unittest.main()
