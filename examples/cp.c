// cp <src> <dst>   ※ arg(1)=1番目の引数 (HIKI の添字の数え方は本物の実装で要確認)
int main(void) {
    string src = arg(1);
    string dst = arg(2);
    string data = readfile(src);   // LFILE の返り3 (data/ndata/n 形式)
    mkf(pwd(), dst);               // 無ければ作る(既存時の挙動は SILK OS 次第)
    wfile(dst, data);
    return 0;
}
