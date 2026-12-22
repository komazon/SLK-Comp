import re
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, 'tools')]

from silkc import compile_c, CompileError  # noqa: E402
from silk_vm import VM  # noqa: E402


def run(src, args=(), stdin=(), fs=None):
    text, _ = compile_c(src)
    vm = VM(text, args, stdin)
    vm.fs.update(fs or {})
    return vm.run(), vm


def indirect(text):
    """手書きアセンブリ用: OURAI d i の d を『dを値に持つセル』へ置換(OURAIはRAM[RAM[引数1]]へ書く)。"""
    out, ptrs = [], {}
    for ln in text.split('\n'):
        m = re.match(r'^OURAI (\d+) (\d+)$', ln)
        if m:
            d = int(m.group(1)); cell = 900000 + d
            ptrs[cell] = d
            ln = f'OURAI {cell} {m.group(2)}'
        out.append(ln)
    head = [f'RAMI {c}"{d}"' for c, d in sorted(ptrs.items())]
    return '\n'.join(head + out)


class Tests(unittest.TestCase):
    def test_hello(self):
        self.assertEqual(run('int main(){print("hi");}')[0], ['hi'])

    def test_arith(self):
        out, _ = run('int main(){int a=7; print(a+3*2); print(a%4); print(a/2); print(7.0/2); print(-a);}')
        self.assertEqual(out, ['13', '3', '3', '3.5', '-7'])

    def test_compare_and_logic(self):
        src = '''int main(){
            int a=3,b=5;
            bool t = a<b && b>=5; bool f = a>b || a==b;
            print(t); print(f); print(!t); print(a!=b);
            if (a<b && !(a==b)) print("ok1");
            if (a>b || b==5) print("ok2");
        }'''
        self.assertEqual(run(src)[0], ['TRUE', 'FALSE', 'FALSE', 'TRUE', 'ok1', 'ok2'])

    def test_loops(self):
        src = '''int main(){
            int s=0;
            for(int i=0;i<10;i++){ if(i==3) continue; if(i==6) break; s+=i; }
            int j=0; while(j<3) j++;
            do { j--; } while(j>0);
            print(s); print(j);
        }'''
        self.assertEqual(run(src)[0], ['12', '0'])

    def test_functions(self):
        src = '''
        int sq(int x){ return x*x; }
        int f(int a,int b){ return sq(a)+sq(b); }
        void hello(string n){ print(cat("hi ", n)); }
        int main(){ print(f(3,4)); print(f(1,2)+f(2,3)); hello("bob"); }'''
        self.assertEqual(run(src)[0], ['25', '18', 'hi bob'])

    def test_recursion_rejected(self):
        with self.assertRaises(CompileError):
            compile_c('int f(int n){ return f(n-1); } int main(){ f(3); }')

    def test_arrays(self):
        src = '''int a[3]={1,2,3};
        int main(){ int i=1; a[i]=a[i]+40; a[2]=a[0]; print(a[1]); print(a[2]); }'''
        self.assertEqual(run(src)[0], ['42', '1'])

    def test_strings(self):
        src = '''int main(){ string s="hello"; print(strlen(s)); print(s[1]);
        string t = s + "!"; print(t); print("a\\nb"); }'''
        self.assertEqual(run(src)[0], ['5', 'e', 'hello!', 'a/nb'])

    def test_input_args_files(self):
        src = '''int main(){ string n; input(n); print(cat("x=", n));
        string a = arg(1); wfile("o", readfile(a)); }'''
        out, vm = run(src, args=['in'], stdin=['abc'], fs={'in': 'DATA'})
        self.assertEqual(out, ['x=abc'])
        self.assertEqual(vm.fs['o'], 'DATA')

    def test_prototype_and_dynamic_write(self):
        src = '''int a[4]; int f(int x);
        int main(){ int i=0; while(i<4){ a[i]=f(i); i++; } a[i-1]=a[i-1]+1; print(a[0]+a[3]); }
        int f(int x){ return x*2; }'''
        self.assertEqual(run(src)[0], ['7'])

    def test_ansi_c90_switch_ternary_cast_sizeof(self):
        src = r"""
            typedef unsigned long U32;
            union Number { int i; char bytes[4]; };
            int main(void) {
                int n = 2;
                U32 x = (U32)7;
                union Number u = { 12 };
                int y = n ? (int)3.9 : 9;
                switch (n) {
                    case 1: print("bad"); break;
                    case 2: print(y);
                    default: print("fallthrough");
                }
                print(sizeof(int));
                print(sizeof(x));
                print(sizeof(u));
                return 0;
            }
        """
        self.assertEqual(run(src)[0], ['3', 'fallthrough', '1', '1', '1'])

    def test_ansi_c90_bitwise_goto_comma_char(self):
        src = r"""
            int main(void) {
                char c = 'A';
                int a = 0;
                int b = 1;
                int v = (a = 2, b = 3, a + b);
                if (v == 5) goto done;
                print("bad");
                done: print(c);
                print((~0) & 255);
                print(1 << 4);
                print(17 >> 2);
                return 0;
            }
        """
        self.assertEqual(run(src)[0], ['65', '255', '16', '4'])

    def test_preprocessor_stringify_paste_and_if_bitwise(self):
        src = r"""
            #define STR(x) #x
            #define JOIN(a,b) a##b
            #define BASE 20
            #if ((BASE << 1) == 40) && ((7 & 3) == 3)
            int JOIN(ans,wer) = BASE + 22;
            #else
            int answer = 0;
            #endif
            int main(void) { print(answer); print(STR(hello world)); }
        """
        self.assertEqual(run(src)[0], ['42', 'hello world'])

    def test_char_pointer_and_char_value(self):
        src = r"""int main(void) { char c = 'Z'; char *s = "ok"; print(c); print(s); }"""
        self.assertEqual(run(src)[0], ['90', 'ok'])

    def test_c_utility_functions_and_printf(self):
        src = r"""
            #include <stdio.h>
            #include <stdlib.h>
            #include <string.h>
            int main(void) {
                int a = -7, b = 12;
                printf("abs=%d min=%d max=%d\n", abs(a), min(a,b), max(a,b));
                puts(a < b ? "a is smaller" : "b is smaller");
                printf("cmp=%d\n", strcmp("apple", "banana"));
                return 0;
            }
        """
        self.assertEqual(run(src)[0], ['abs=7 min=-7 max=12', 'a is smaller', 'cmp=-1'])

    def test_errors(self):
        for bad in ['int main(){ x = 1; }', 'int main(){ foo(); }', 'int f(){}', 'int main(){ break; }']:
            with self.assertRaises(CompileError):
                compile_c(bad)

    # ---------------------------------------------------------------- 構造体など
    def test_struct_basic_and_nested(self):
        src = '''struct pos { int r; int c; };
        struct blk { struct pos p; int pat[2][2]; char name[8]; };
        struct blk b;
        int main(){
            b.p.r = 3; b.p.c = b.p.r * 2; b.pat[1][0] = 7; b.name = "ab";
            b.p.c += 1; b.p.r++;
            print(b.p.r); print(b.p.c); print(b.pat[1][0]); print(b.name); print(b.pat[0][1]);
        }'''
        self.assertEqual(run(src)[0], ['4', '7', '7', 'ab', '0'])

    def test_struct_array_dynamic(self):
        src = '''typedef struct { int x; int y; } P;
        P ps[3];
        int main(){
            for (int i = 0; i < 3; i++) { ps[i].x = i; ps[i].y = i * 10; }
            int j = 1; ps[j].y = ps[j].y + ps[2].x;
            print(ps[0].y); print(ps[1].y); print(ps[2].y); print(ps[j+1].x);
        }'''
        self.assertEqual(run(src)[0], ['0', '12', '20', '2'])

    def test_struct_assign_and_copy_dynamic(self):
        src = '''struct s { int a; int b[2]; };
        struct s u, v, w[2];
        int main(){
            u.a = 1; u.b[0] = 2; u.b[1] = 3;
            v = u; v.a = 9;
            int k = 1; w[k] = u; w[0] = w[k];
            print(v.a); print(v.b[1]); print(u.a); print(w[1].b[0]); print(w[0].b[1]);
        }'''
        self.assertEqual(run(src)[0], ['9', '3', '1', '2', '3'])

    def test_multidim_arrays(self):
        src = '''int g[3][4];
        int main(){
            for (int r = 0; r < 3; r++) for (int c = 0; c < 4; c++) g[r][c] = r * 10 + c;
            int r = 2; int c = 3; g[r][c] = g[r][c] + 100; g[1][c] += 1;
            print(g[2][3]); print(g[1][3]); print(g[0][1]); print(g[r-1][c-1]);
        }'''
        self.assertEqual(run(src)[0], ['123', '14', '1', '12'])

    def test_initializers(self):
        src = '''int a[2][3] = {{1,2,3},{4,5,6}};
        int f[2][2] = {1,2,3,4};
        int z[2][2] = {0};
        int h[5] = {7};
        struct q { int x; int y[2]; } s = {1, {2, 3}};
        struct q t[2] = {{4, {5, 6}}, 7, 8, 9};
        char *names[] = {"ab", "cd", "ef"};
        int main(){
            int i = 2;
            print(a[1][2]); print(f[1][0]); print(z[1][1]); print(h[4]); print(h[0]);
            print(s.y[1]); print(t[0].y[1]); print(t[1].x); print(t[1].y[1]); print(names[i]);
        }'''
        self.assertEqual(run(src)[0], ['6', '3', '0', '0', '7', '3', '6', '7', '9', 'ef'])

    def test_global_zero_init_and_compare(self):
        src = '''int n; int a[3]; struct s { int v; } t;
        int main(){ if (n == 0 && a[2] == 0 && t.v == 0) print("zero"); }'''
        self.assertEqual(run(src)[0], ['zero'])

    def test_enum_typedef_const_expr(self):
        src = '''enum { A, B = 4, C };
        typedef int Num;
        Num buf[A + C * 2];
        int main(){ buf[B] = C; print(buf[4]); print(B); print(C); }'''
        self.assertEqual(run(src)[0], ['5', '4', '5'])

    def test_preprocessor(self):
        src = '''#define MAX(a,b) ((a)>(b)?(a):(b))
        #define SQ(x) ((x)*(x))
        #define N 3
        #define TWICE(x) \\
            ((x)+(x))
        #ifdef N
        #  if N > 2 && !defined(NOPE)
        int v = SQ(N + 1) + TWICE(N);
        #  else
        int v = 0;
        #  endif
        #else
        int v = -1;
        #endif
        #undef N
        #ifndef N
        int w = 5;
        #endif
        int main(){ print(v); print(w); }'''
        src = src.replace('MAX(a,b) ((a)>(b)?(a):(b))', 'MAX(a,b) ((a)+(b))')
        self.assertEqual(run(src)[0], ['22', '5'])

    def test_include(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'h.h'), 'w', encoding='utf-8') as f:
                f.write('#ifndef H_H\n#define H_H\n#define K 7\nstruct p { int a; };\n#endif\n')
            with open(os.path.join(d, 'm.c'), 'w', encoding='utf-8') as f:
                f.write('#include <stdio.h>\n#include "h.h"\n#include "h.h"\n'
                        'struct p x;\nint main(){ x.a = K; print(x.a); }\n')
            with open(os.path.join(d, 'm.c'), encoding='utf-8') as f:
                text, _ = compile_c(f.read(), base_dir=d)
            self.assertEqual(VM(text).run(), ['7'])
            with self.assertRaises(CompileError):
                compile_c('#include "nothing.h"\nint main(){}', base_dir=d)

    def test_include_error_names_file(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'bad.h'), 'w', encoding='utf-8') as f:
                f.write('\n\nint x = @;\n')
            with self.assertRaises(CompileError) as cm:
                compile_c('#include "bad.h"\nint main(){}', base_dir=d)
            self.assertIn('bad.h line 3', str(cm.exception))

    def test_struct_errors(self):
        bad = ['struct s { int a; }; struct s v; int main(){ v.zz = 1; }',
               'struct s { int a; }; struct s v; int main(){ v.a.b = 1; }',
               'struct s { int a; }; struct s v; int main(){ print(v); }',
               'struct s { int a; }; struct s v; int main(){ v->a = 1; }',
               'int a[2]; int main(){ a[2] = 1; }',
               'struct s { int a; }; struct t { int a; }; struct s x; struct t y; int main(){ x = y; }']
        for b in bad:
            with self.assertRaises(CompileError, msg=b):
                compile_c(b)

    # ---------------------------------------------------------------- ポインタ
    def test_pointer_swap_and_deref(self):
        src = '''void swap(int *a, int *b){ int t = *a; *a = *b; *b = t; }
        int main(){
            int x = 1, y = 2; int *p = &x;
            swap(&x, &y); *p += 10;
            print(x); print(y); print(*p);
            int *q = &y; *q = *p * 2; print(y);
        }'''
        self.assertEqual(run(src)[0], ['12', '1', '12', '24'])

    def test_array_param_and_arithmetic(self):
        src = '''int g[5] = {5, 4, 3, 2, 1};
        void fill(int a[], int n, int v){ for (int i = 0; i < n; i++) a[i] = v + i; }
        int sum(int *a, int n){ int s = 0; for (int i = 0; i < n; i++) s += *(a + i); return s; }
        int main(){
            fill(g, 3, 10);
            print(g[0]); print(g[2]); print(g[3]);
            print(sum(g, 5));
            int *p = g; p++; p += 2;
            print(*p); print(p - g); print(p == &g[3]);
            *p++ = 99; print(g[3]); print(*p);
            int *e = g + 5; print(e - p);
        }'''
        self.assertEqual(run(src)[0], ['10', '12', '2', '36', '2', '3', 'TRUE', '99', '1', '1'])

    def test_2d_array_param_copy(self):
        src = '''int a[2][3] = {{1,2,3},{4,5,6}}; int b[2][3];
        void copy(int src[2][3], int dst[2][3]){
            for (int r = 0; r < 2; r++) for (int c = 0; c < 3; c++) dst[r][c] = src[r][c];
        }
        void rowset(int row[3], int v){ row[1] = v; }
        int main(){
            copy(a, b); int r = 1; rowset(b[r], 77); rowset(a[0], 55);
            print(b[0][2]); print(b[1][0]); print(b[1][1]); print(a[0][1]); print(b[0][1]);
        }'''
        self.assertEqual(run(src)[0], ['3', '4', '77', '55', '2'])

    def test_struct_pointer(self):
        src = '''struct node { int v; struct node *next; };
        struct node n[3];
        struct pt { int x; int y; };
        void mv(struct pt *p, int dx){ p->x += dx; p->y = p->x * 2; }
        int main(){
            for (int i = 0; i < 3; i++) { n[i].v = i * 10; n[i].next = NULL; }
            n[0].next = &n[1]; n[1].next = &n[2];
            struct node *c = &n[0]; int s = 0;
            while (c != NULL) { s += c->v; c = c->next; }
            print(s); print(n[0].next->next->v);
            struct pt q; q.x = 1; q.y = 0; mv(&q, 4); print(q.x); print(q.y);
            struct pt *pp = &q; (*pp).x = 9; print(pp->x);
            int k = 2; struct node *d = &n[k]; d->v = 7; print(n[2].v);
        }'''
        self.assertEqual(run(src)[0], ['30', '20', '5', '10', '9', '7'])

    def test_pointer_to_pointer_and_nested(self):
        src = '''struct in { int a[2]; }; struct out { struct in i; int z; };
        struct out o;
        void setp(int **pp, int *t){ *pp = t; }
        int main(){
            int x = 5; int *p = NULL; setp(&p, &x); *p = 8; print(x);
            struct out *q = &o; q->i.a[1] = 3; q->z = q->i.a[1] + 1;
            print(o.i.a[1]); print(o.z);
            int *r = &o.i.a[0]; r[1] = 6; print(o.i.a[1]);
        }'''
        self.assertEqual(run(src)[0], ['8', '3', '4', '6'])

    def test_pointer_decl_forms(self):
        src = '''int *a, b, *c;
        int main(){ b = 3; a = &b; c = a; *c = *a + 1; print(b); print(a == c); print(!a);
        int *n = NULL; print(n == NULL); if (!n) print("null"); }'''
        self.assertEqual(run(src)[0], ['4', 'TRUE', 'FALSE', 'TRUE', 'null'])

    def test_pointer_errors(self):
        bad = ['int main(){ int x; print(*x); }',
               'int main(){ int x; int *p = &x; print(p + p); }',
               'int main(){ int x; int *p = &x; print(x - p); }',
               'int main(){ int x; x->a = 1; }']
        for b in bad:
            with self.assertRaises(CompileError, msg=b):
                compile_c(b)

    def test_system_header_typedef_aliases_and_zero_char_array_init(self):
        src = r"""void log_message(const char *fmt, ...);
        void unused_param(int value __attribute__((unused))) { print("ok"); }
        int main(void) {
            time_t now = 10;
            size_t count = 2;
            ssize_t delta = 3;
            char query[32] = {0};
            char name[8] = {'k', 'i', 't', '\0'};
            print(now + count + delta);
            print(query);
            print(name);
            print("__attribute__((unused))");
            unused_param(1);
        }"""
        self.assertEqual(run(src)[0], ['15', '', 'kit', '__attribute__((unused))', 'ok'])

    def test_posix_header_struct_shapes_are_parseable(self):
        src = """int main(void) {
            struct termios t;
            struct winsize w;
            t.c_lflag = 3;
            t.c_cc[1] = 4;
            w.ws_row = 24;
            w.ws_col = 80;
            print(t.c_lflag + t.c_cc[1] + w.ws_row + w.ws_col);
        }"""
        self.assertEqual(run(src)[0], ['111'])

    def test_assembly_never_contains_slash_n(self):
        src = r'''int main(void) {
            string a = "line1\nline2";
            string b = "literal /n marker";
            print(a);
            print(b);
            printf("first\nsecond\n");
            print("octal\012line");
            print("hex\x0aline");
        }'''
        assembly, _ = compile_c(src)
        self.assertNotIn('/n', assembly)
        out, _ = run(src)
        self.assertEqual(out, [
            'line1/' + 'nline2',
            'literal /n marker',
            'first/' + 'nsecond',
            'octal/' + 'nline',
            'hex/' + 'nline',
        ])

    def test_inline_asm_rejects_slash_n(self):
        with self.assertRaises(CompileError):
            compile_c('int main(void) { asm("PRINT /n"); }')


    def test_silk_ext1_native_char_argv_and_recursive_frames(self):
        src = r"""
            int fact(int n) { if (n <= 1) return 1; return n * fact(n - 1); }
            int main(int argc, char **argv) {
                char buf[8] = "abc";
                char *p = buf;
                p[1] = 'Z';
                printf("argc=%d arg=%s buf=%s len=%d", argc, argv[1], buf, strlen(buf));
                print(fact(5));
                return 0;
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertNotIn('/n', text)
        self.assertIn('ARGC\n', text)
        self.assertIn('ARGV\n', text)
        self.assertNotIn('RAMSET', text)
        self.assertRegex(text, r'(?m)^RAMIK \d+"\d+"$')
        # 再帰フレームは FRAMEPUSH/POP ではなく HALLOC/HFREE の退避ブロックで保存する
        self.assertIn('HALLOC ', text)
        self.assertIn('HFREE ', text)
        from silk_vm import VM
        vm = VM(text, args=['sample.txt'])
        self.assertEqual(vm.run(), ['120'])
        self.assertEqual(bytes(vm.output_bytes), b'argc=2 arg=sample.txt buf=aZc len=3')

    def test_silk_ext1_full_ram_auto_mapping(self):
        src = r"""
            char large[70000];
            int main(void) {
                large[69999] = 65;
                print(large[69999]);
                return 0;
            }
        """
        text, gen = compile_c(src, target='silk-ext1')
        self.assertIn('RAMI 1048600"', text)
        self.assertEqual(gen.globals['large'].addr, 65536)  # 65535(errno)をまたがない
        self.assertGreater(gen.nperm, 65535)
        self.assertNotIn('/n', text)
        vm = VM(text)
        self.assertEqual(vm.run(), ['65'])
        self.assertEqual(vm.static_end, gen.nperm)
        self.assertGreater(vm.heap_next, gen.nperm)

    def test_silk_ext1_ramik_ramok_ramo_semantics(self):
        text = '\n'.join([
            'RAMI 1"200"',
            'RAMI 5"hello"',
            'RAMIK 1"5"',
            'RAMI 3"2"',
            'RAMOK 1',
            'OURAI 2 3',
            'RAMO 1',
            'OURAI 4 3',
            'EXIT',
        ])
        text = indirect(text)
        vm = VM(text)
        vm.run()
        self.assertEqual(vm.ram[200], 'hello')
        self.assertEqual(vm.ram[2], 'hello')
        self.assertEqual(vm.ram[4], '200')

    def test_silk_ext1_malloc_free_reuses_memory(self):
        text = '\n'.join([
            'RAMI 1048600"0"',
            'RAMI 1"8"',
            'RAMI 3"2"',
            'HALLOC 1',
            'OURAI 2 3',
            'RAMI 6"8"',
            'HFREE 2 6',
            'HALLOC 1',
            'OURAI 5 3',
            'EXIT',
        ])
        text = indirect(text)
        vm = VM(text)
        vm.run()
        self.assertEqual(vm.ram[2], vm.ram[5])
        self.assertEqual(vm.ram[65535], '')

    def test_silk_ext1_free_null_is_noop_and_invalid_pointer_fails(self):
        text = '\n'.join([
            'RAMI 1048600"0"',
            'RAMI 1"8"',
            'RAMI 2"0"',
            'RAMI 3"999"',
            'RAMI 8"1"',
            'HALLOC 1',
            'OURAI 4 3',
            'HFREE 2 1',
            'OURAI 5 8',
            'HFREE 3 1',
            'OURAI 6 8',
            'EXIT',
        ])
        text = indirect(text)
        vm = VM(text)
        vm.run()
        self.assertEqual(vm.ram[5], '0')  # NULL free is successful no-op
        self.assertEqual(vm.ram[6], '1')  # unknown pointer is rejected
        self.assertEqual(vm.ram[65535], '22')

    def test_silk_ext1_realloc_calloc_free_via_existing_instructions(self):
        src = r"""
            int main(void) {
                char *a = (char *)malloc(4);
                char *z = (char *)calloc(2, 3);
                int i;
                for (i = 0; i < 4; i++) a[i] = 'a' + i;
                a = (char *)realloc(a, 8);          /* 拡張: データ保持 */
                a[4] = 'e';
                print(a[0]); print(a[3]); print(a[4]);
                print(z[5]);                         /* calloc は0初期化 */
                a = (char *)realloc(a, 2);           /* 縮小: 同じポインタ */
                print(a[1]);
                a = (char *)realloc(NULL, 3);        /* 新規確保 */
                a[0] = 'x'; print(a[0]);
                print(realloc(a, 0) == NULL);        /* 0指定は解放しNULL */
                free(NULL);
                free(z);
                return 0;
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertNotIn('/n', text)
        for banned in ('RAMSET', 'HREALLOC'):
            self.assertNotIn(banned, text)
        self.assertNotIn('RAMKANRI', text)
        self.assertIn('HCALLOC ', text)
        vm = VM(text)
        out = vm.run()
        self.assertEqual(out, ['97', '100', '101', '0', '98', '120', 'TRUE'])
        self.assertEqual(vm.ram[65535], '0')

    def test_silk_ext1_malloc_failure_returns_null_and_realloc_keeps_old(self):
        src = r"""
            int main(void) {
                char *a = (char *)malloc(3);
                char *big;
                a[0] = 'q';
                big = (char *)malloc(2000000);
                print(big == NULL);
                big = (char *)realloc(a, 2000000);
                print(big == NULL);
                print(a[0]);
                return 0;
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertEqual(VM(text).run(), ['TRUE', 'TRUE', '113'])

    def test_silk_ext1_hfree_rejects_wrong_size_and_double_free(self):
        text = '\n'.join([
            'RAMI 1048600\"0\"', 'RAMI 1\"4\"', 'RAMI 3\"2\"', 'RAMI 5\"3\"', 'RAMI 8\"1\"', 'RAMI 10\"1\"',
            'HALLOC 1', 'OURAI 2 3',
            'HFREE 2 5', 'OURAI 6 10',      # サイズ不一致
            'HFREE 2 1', 'OURAI 7 10',      # 正常
            'HFREE 2 1', 'OURAI 9 10',      # 二重解放
            'EXIT',
        ])
        text = indirect(text)
        vm = VM(text); vm.run()
        self.assertEqual((vm.ram[6], vm.ram[7], vm.ram[9]), ('1', '0', '1'))
        self.assertEqual(vm.ram[65535], '22')

    def test_silk_ext1_tgetc_writes_through_destination_pointer(self):
        text = '\n'.join([
            'RAMI 1048600"10"',
            'RAMI 2"20"',
            'TGETC 2 3 4',
            'EXIT',
        ])
        vm = VM(text, stdin=['Z'])
        vm.run()
        self.assertEqual(vm.ram[20], str(ord('Z')))

    def test_silk_ext1_getchar_emits_tgetc_abi(self):
        text, _ = compile_c('int main(void) { int c = getchar(); print(c); }', target='silk-ext1')
        tgetc = [line for line in text.splitlines() if line.startswith('TGETC ')]
        self.assertEqual(len(tgetc), 1)
        self.assertEqual(len(tgetc[0].split()), 4)
        self.assertNotIn('/n', text)
        vm = VM(text, stdin=['Q'])
        self.assertEqual(vm.run(), ['81'])

    def test_silk_ext1_heap_memory_and_byte_io(self):
        src = r"""
            int main(void) {
                char *p = (char *)malloc(8);
                p[0] = 'O'; p[1] = 'K'; p[2] = 0;
                write(1, p, 2);
                print(strlen(p));
                free(p);
                return 0;
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertNotIn('/n', text)
        from silk_vm import VM
        vm = VM(text)
        self.assertEqual(vm.run(), ['2'])
        self.assertEqual(bytes(vm.output_bytes), b'OK')

    def test_silk_ext1_file_descriptors(self):
        src = r"""
            int main(void) {
                char path[] = "note.txt";
                char data[] = "abc";
                char copy[4] = {0};
                int fd = open(path, O_CREAT | O_RDWR | O_TRUNC, 0);
                write(fd, data, 3);
                lseek(fd, 0, SEEK_SET);
                read(fd, copy, 3);
                print(strcmp(data, copy));
                close(fd);
                return 0;
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        from silk_vm import VM
        vm = VM(text)
        self.assertEqual(vm.run(), ['0'])
        self.assertEqual(vm.fs['note.txt'], b'abc')

    def test_silk_ext1_user_variadic_function_and_va_list(self):
        src = r"""
            int format_into(char *dst, int cap, const char *fmt, ...) {
                va_list ap;
                va_start(ap, fmt);
                int n = vsnprintf(dst, cap, fmt, ap);
                va_end(ap);
                return n;
            }
            int main(void) {
                char text[32] = {0};
                format_into(text, sizeof(text), "%s:%d", "item", 42);
                puts(text);
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertIn('CVSNPRINTF ', text)
        self.assertNotIn('/n', text)
        from silk_vm import VM
        vm = VM(text)
        vm.run()
        self.assertEqual(bytes(vm.output_bytes), b'item:42\n')

    def test_silk_ext1_terminal_size(self):
        src = r"""
            int main(void) {
                int rows = 0, cols = 0;
                silk_terminal_size(&rows, &cols);
                print(rows); print(cols);
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertIn('TGETSZ ', text)
        from silk_vm import VM
        self.assertEqual(VM(text).run(), ['24', '80'])


    def test_silk_ext1_static_local_survives_calls(self):
        src = r"""
            int next_value(void) {
                static int value = 0;
                value++;
                return value;
            }
            int main(void) {
                print(next_value());
                print(next_value());
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        from silk_vm import VM
        self.assertEqual(VM(text).run(), ['1', '2'])

    def test_silk_ext1_atexit_callback(self):
        src = r"""
            int main(void) {
                atexit(on_exit);
                puts("before");
            }
            void on_exit(void) {
                puts("after");
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertIn('ATEXIT ', text)
        self.assertIn('CALLBACK_RET', text)
        from silk_vm import VM
        vm = VM(text)
        vm.run()
        self.assertEqual(bytes(vm.output_bytes), b'before\nafter\n')

    def test_silk_ext1_ctypes_and_posix_terminal(self):
        src = r"""
            int main(void) {
                struct termios t;
                struct winsize ws;
                int fd = 0;
                tcgetattr(fd, &t);
                t.c_lflag = 0;
                tcsetattr(fd, TCSAFLUSH, &t);
                ioctl(1, TIOCGWINSZ, &ws);
                print(isspace(' '));
                print(isprint('A'));
                print(isdigit('7'));
                print(ws.ws_row);
                print(ws.ws_col);
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        for op in ('CTYPE ', 'TTYGET ', 'TTYSET ', 'TTYIOCTL '):
            self.assertIn(op, text)
        from silk_vm import VM
        self.assertEqual(VM(text).run(), ['1', '1', '1', '24', '80'])



    def test_silk_ext1_errno_reserved_cell(self):
        src = r"""
            int main(void) {
                errno = ENOTTY;
                print(errno);
            }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertIn('RAMI 65535"0"', text)
        from silk_vm import VM
        self.assertEqual(VM(text).run(), ['25'])

    def test_silk_ext1_signal_callback_registration(self):
        src = r"""
            void resized(int sig) { puts("resize"); }
            int main(void) { signal(SIGWINCH, resized); }
        """
        text, _ = compile_c(src, target='silk-ext1')
        self.assertIn('SIGREG ', text)
        from silk_vm import VM
        vm = VM(text)
        vm.run()
        self.assertIn(28, vm.signal_handlers)
        self.assertGreater(vm.signal_handlers[28]['param_cell'], 0)



    def test_silk_ext1_exit_status(self):
        text, _ = compile_c('int main(void) { return 7; }', target='silk-ext1')
        from silk_vm import VM
        vm = VM(text)
        vm.run()
        self.assertEqual(vm.process_exit_code, 7)

    def test_ouarai_and_input_use_indirect_pointer_cells(self):
        # OURAI/INPUT は RAM[RAM[引数1]] へ書く: 引数1のセルは書き込み先アドレスを値に持つ定数セルであること。
        src = '''int main(){ string n; int i; input(n); i = 1 + 2; print(cat("a/nb", n)); return i; }'''
        for target in ('arc1', 'silk-ext1'):
            text, _ = compile_c(src, target=target)
            lines = text.split('\n')
            self.assertNotIn('/n', text)
            init = {}
            for ln in lines:
                m = re.match(r'^RAMI (\d+)"(.*)"$', ln)
                if m:
                    init[int(m.group(1))] = m.group(2)
            checked = 0
            for ln in lines:
                m = re.match(r'^(OURAI|INPUT) (\d+)\b', ln)
                if m:
                    cell = int(m.group(2))
                    self.assertIn(cell, init, ln)
                    self.assertTrue(init[cell].isdigit(), ln)
                    checked += 1
            self.assertGreaterEqual(checked, 3)

    def test_input_runs_on_reference_vm_with_indirect_write(self):
        text, _ = compile_c('int main(){ string n; input(n); print(cat("x=", n)); return 0; }')
        vm = VM(text)
        vm.stdin = ['abc']
        vm.run()
        self.assertEqual(vm.out[-1], 'x=abc')



    def test_silk_os_strlen_is_lowered_to_native_ram_scan(self):
        text, _ = compile_c('int main(void) { char s[] = "abc"; print(strlen(s)); return 0; }',
                            target='silk-os')
        vm = VM(text)
        self.assertEqual(vm.run(), ['3'])

    def test_silk_os_target_emits_only_real_opcodes_and_logs_fallbacks(self):
        text, gen = compile_c('int main(void) { char s[] = "abc"; return (int)strlen(s); }',
                              target='silk-os')
        real = set('RAMIK RAMOK PRINT CLEAR RAMI RAMO OURAI INPUT JMP IF MKDIR LS MKF CD LFILE RM WFILE PLUS MYEPT MTP DIV LAB DEKAI ERROR EXIT WAIT MOD SUBSTR CAT LEN APPEND PWD RAND H M S MO D Y JT JF PROG NSPLIT HIKI HALLOC TGETC HFREE HCALLOC'.split())
        ops = {line.split(' ', 1)[0] for line in text.splitlines()}
        self.assertFalse(ops - real)
        self.assertNotIn('/n', text)
        self.assertFalse(any('CSTRLEN' in note for note in gen.notes))
        self.assertIn('RAMOK', text)  # strlen is expanded into a native RAM scan


if __name__ == '__main__':
    unittest.main()
