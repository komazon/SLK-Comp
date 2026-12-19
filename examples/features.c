// 追加した書き方のデモ: switch / 三項演算子 / printf / puts / abs min max strcmp / 改行 \n
int grade(int score) {
    switch (score / 10) {
        case 10:
        case 9:  return 5;
        case 8:  return 4;
        case 7:  return 3;
        default: return 1;
    }
}

int main(void) {
    int a = -7, b = 12;
    printf("abs=%d min=%d max=%d\n", abs(a), min(a, b), max(a, b));
    puts(a < b ? "a is smaller" : "b is smaller");
    printf("grade(85)=%d grade(40)=%d\n", grade(85), grade(40));
    printf("cmp=%d\n", strcmp("apple", "banana"));
    string two_lines = "line1\nline2";      // 改行入りの文字列(アセンブリ上に /n は出ません)
    wfile("memo", two_lines);
    printf("lines in memo = %d\n", lines("memo"));
    return 0;
}
