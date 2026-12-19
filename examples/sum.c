#define N 5

int data[N] = {3, 1, 4, 1, 5};
string label = "total=";

int add(int a, int b) {
    return a + b;
}

int sum_all(void) {
    int s = 0;
    for (int i = 0; i < N; i++) {
        s = add(s, data[i]);      // 動的添字の読み出し
    }
    return s;
}

int main(void) {
    print(cat(label, sum_all()));
    data[2] = 10;                  // 定数添字の書き込み
    int k = 4;
    data[k] = 0;                   // 動的添字の書き込み(ディスパッチ展開)
    print(cat(label, sum_all()));
    string w = "abc";
    print(w[1]);                   // 文字列の添字(0起点) -> b
    return 0;
}
