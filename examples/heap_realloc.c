#include "silk_ext1.h"

int main(void) {
    char *s = (char *)malloc(4);
    s[0] = 'S'; s[1] = 'I'; s[2] = 'L'; s[3] = 0;
    s = (char *)realloc(s, 8);      /* 拡張: 旧データをコピー */
    s[3] = 'K'; s[4] = '!'; s[5] = 0;
    puts(s);
    free(s);
    return 0;
}
