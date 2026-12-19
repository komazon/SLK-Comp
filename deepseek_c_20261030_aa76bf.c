/* silkcc minesweeper.c -o minesweeper.silk --map */

#define ROWS 8
#define COLS 8
#define SIZE 64
#define MINES 10

#define CELL_CLOSED 0
#define CELL_OPENED 1
#define CELL_FLAG   2

/* グローバル配列（RAM: 64+64+64+64 = 256 スロット） */
int mine[64];
int state[64];
int cnt[64];
int stack[64];
int sp;

int  count_mines(int r, int c);
void place_mines(int safe_r, int safe_c);
void flood_open(int sr, int sc);
void print_num(int n);
void print_board(int game_over);

int count_mines(int r, int c) {
    int n;
    int dr;
    int dc;
    int nr;
    int nc;
    n = 0;
    dr = -1;
    while (dr <= 1) {
        dc = -1;
        while (dc <= 1) {
            if (!(dr == 0 && dc == 0)) {
                nr = r + dr;
                nc = c + dc;
                if (nr >= 0 && nr < 8 && nc >= 0 && nc < 8) {
                    if (mine[nr * 8 + nc] != 0) {
                        n = n + 1;
                    }
                }
            }
            dc = dc + 1;
        }
        dr = dr + 1;
    }
    return n;
}

void place_mines(int safe_r, int safe_c) {
    int placed;
    int r;
    int c;
    int dr;
    int dc;
    int idx;
    placed = 0;
    while (placed < MINES) {
        r = rand(0, 7);
        c = rand(0, 7);
        dr = r - safe_r;
        dc = c - safe_c;
        /* 開始位置の3x3には置かない */
        if (dr < -1 || dr > 1 || dc < -1 || dc > 1) {
            idx = r * 8 + c;
            if (mine[idx] == 0) {
                mine[idx] = 1;
                placed = placed + 1;
            }
        }
    }
}

void flood_open(int sr, int sc) {
    int p;
    int r;
    int c;
    int dr;
    int dc;
    int nr;
    int nc;
    int nidx;
    sp = 0;
    stack[0] = sr * 8 + sc;
    sp = 1;
    while (sp > 0) {
        sp = sp - 1;
        p = stack[sp];
        r = p / 8;
        c = p % 8;
        if (state[r * 8 + c] == CELL_CLOSED) {
            state[r * 8 + c] = CELL_OPENED;
            if (cnt[r * 8 + c] == 0) {
                dr = -1;
                while (dr <= 1) {
                    dc = -1;
                    while (dc <= 1) {
                        if (!(dr == 0 && dc == 0)) {
                            nr = r + dr;
                            nc = c + dc;
                            if (nr >= 0 && nr < 8 && nc >= 0 && nc < 8) {
                                nidx = nr * 8 + nc;
                                if (state[nidx] == CELL_CLOSED) {
                                    if (mine[nidx] == 0) {
                                        stack[sp] = nidx;
                                        sp = sp + 1;
                                    }
                                }
                            }
                        }
                        dc = dc + 1;
                    }
                    dr = dr + 1;
                }
            }
        }
    }
}

void print_num(int n) {
    if (n == 0) print(".  ");
    else if (n == 1) print("1  ");
    else if (n == 2) print("2  ");
    else if (n == 3) print("3  ");
    else if (n == 4) print("4  ");
    else if (n == 5) print("5  ");
    else if (n == 6) print("6  ");
    else if (n == 7) print("7  ");
    else print("8  ");
}

void print_board(int game_over) {
    int r;
    int c;
    int idx;
    int d;
    print("   ");
    d = 0;
    while (d < 8) {
        if (d == 0) print("0  ");
        else if (d == 1) print("1  ");
        else if (d == 2) print("2  ");
        else if (d == 3) print("3  ");
        else if (d == 4) print("4  ");
        else if (d == 5) print("5  ");
        else if (d == 6) print("6  ");
        else if (d == 7) print("7  ");
        d = d + 1;
    }
    print("\n");
    r = 0;
    while (r < 8) {
        if (r == 0) print("0  ");
        else if (r == 1) print("1  ");
        else if (r == 2) print("2  ");
        else if (r == 3) print("3  ");
        else if (r == 4) print("4  ");
        else if (r == 5) print("5  ");
        else if (r == 6) print("6  ");
        else if (r == 7) print("7  ");
        c = 0;
        while (c < 8) {
            idx = r * 8 + c;
            if (game_over != 0 && mine[idx] != 0) {
                print("*  ");
            } else if (state[idx] == CELL_OPENED) {
                print_num(cnt[idx]);
            } else if (state[idx] == CELL_FLAG) {
                print("F  ");
            } else {
                print("#  ");
            }
            c = c + 1;
        }
        print("\n");
        r = r + 1;
    }
}

int main() {
    int i;
    int sr;
    int sc;
    int action;
    int tr;
    int tc;
    int idx;
    int opened;
    int j;
    int total_safe;
    int game_running;
    int r;
    int c;

    i = 0;
    while (i < 64) {
        mine[i]  = 0;
        state[i] = CELL_CLOSED;
        cnt[i]   = 0;
        i = i + 1;
    }

    print("Start row (0-7): ");
    sr = 0;
    input(sr);
    if (sr < 0) sr = 0;
    if (sr > 7) sr = 7;

    print("Start col (0-7): ");
    sc = 0;
    input(sc);
    if (sc < 0) sc = 0;
    if (sc > 7) sc = 7;

    place_mines(sr, sc);

    i = 0;
    while (i < 64) {
        r = i / 8;
        c = i % 8;
        cnt[i] = count_mines(r, c);
        i = i + 1;
    }

    flood_open(sr, sc);

    total_safe = 64 - MINES;
    game_running = 1;

    while (game_running == 1) {
        print_board(0);

        print("action (1=open 2=flag): ");
        action = 0;
        input(action);

        print("row: ");
        tr = 0;
        input(tr);
        if (tr < 0) tr = 0;
        if (tr > 7) tr = 7;

        print("col: ");
        tc = 0;
        input(tc);
        if (tc < 0) tc = 0;
        if (tc > 7) tc = 7;

        idx = tr * 8 + tc;

        if (action == 2) {
            if (state[idx] == CELL_CLOSED) {
                state[idx] = CELL_FLAG;
            } else if (state[idx] == CELL_FLAG) {
                state[idx] = CELL_CLOSED;
            }
        } else if (state[idx] == CELL_CLOSED) {
            if (mine[idx] != 0) {
                print_board(1);
                print("BOOM!\n");
                print("Game Over\n");
                game_running = 0;
            } else {
                flood_open(tr, tc);
                opened = 0;
                j = 0;
                while (j < 64) {
                    if (state[j] == CELL_OPENED) {
                        opened = opened + 1;
                    }
                    j = j + 1;
                }
                if (opened >= total_safe) {
                    print_board(0);
                    print("CLEAR!\n");
                    game_running = 0;
                }
            }
        }
    }

    return 0;
}