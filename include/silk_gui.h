#ifndef SILK_GUI_H
#define SILK_GUI_H

/*
 * Small pixel GUI helpers for programs targeting SILK OS.
 * Coordinates use the centered 480x360 stage: x=-240..239, y=-180..179.
 * Text uses an uppercase 5x7 bitmap font. Input is read from the keyboard.
 * license: CC-BY-SA-2.0
 */
#include "silk_os.h"
#include <stdio.h>

static const unsigned char silk_gui_font[40][7] = {
    {14,17,17,31,17,17,17}, {30,17,17,30,17,17,30},
    {14,17,16,16,16,17,14}, {30,17,17,17,17,17,30},
    {31,16,16,30,16,16,31}, {31,16,16,30,16,16,16},
    {14,17,16,23,17,17,15}, {17,17,17,31,17,17,17},
    {14,4,4,4,4,4,14}, {7,2,2,2,18,18,12},
    {17,18,20,24,20,18,17}, {16,16,16,16,16,16,31},
    {17,27,21,21,17,17,17}, {17,25,21,19,17,17,17},
    {14,17,17,17,17,17,14}, {30,17,17,30,16,16,16},
    {14,17,17,17,21,18,13}, {30,17,17,30,20,18,17},
    {15,16,16,14,1,1,30}, {31,4,4,4,4,4,4},
    {17,17,17,17,17,17,14}, {17,17,17,17,17,10,4},
    {17,17,17,21,21,21,10}, {17,17,10,4,10,17,17},
    {17,17,10,4,4,4,4}, {31,1,2,4,8,16,31},
    {14,17,19,21,25,17,14}, {4,12,4,4,4,4,14},
    {14,17,1,2,4,8,31}, {30,1,1,14,1,1,30},
    {2,6,10,18,31,2,2}, {31,16,16,30,1,1,30},
    {14,16,16,30,17,17,14}, {31,1,2,4,8,8,8},
    {14,17,17,14,17,17,14}, {14,17,17,15,1,1,14},
    {0,0,0,0,0,12,12}, {0,12,12,0,12,12,0},
    {0,0,0,31,0,0,0}, {1,2,4,8,16,0,0}
};

static int silk_gui_glyph_index(int c)
{
    if (c >= 'a' && c <= 'z') c -= ('a' - 'A');
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= '0' && c <= '9') return 26 + c - '0';
    if (c == '.') return 36;
    if (c == ':') return 37;
    if (c == '-') return 38;
    if (c == '/') return 39;
    return -1;
}

static void silk_gui_fill(int x, int y, int width, int height, int rgb)
{
    int px, py;
    if (width <= 0 || height <= 0) return;
    for (py = 0; py < height; ++py)
        for (px = 0; px < width; ++px)
            PENDOT(rgb, x + px, y - py);
}

static void silk_gui_rect(int x, int y, int width, int height, int rgb)
{
    int i;
    if (width <= 0 || height <= 0) return;
    for (i = 0; i < width; ++i) {
        PENDOT(rgb, x + i, y);
        PENDOT(rgb, x + i, y - height + 1);
    }
    for (i = 1; i < height - 1; ++i) {
        PENDOT(rgb, x, y - i);
        PENDOT(rgb, x + width - 1, y - i);
    }
}

static int silk_gui_text(int x, int y, const char *text, int rgb)
{
    int cursor, row, col, glyph;
    cursor = x;
    if (text == 0) return cursor;
    while (*text) {
        glyph = silk_gui_glyph_index((unsigned char)*text++);
        if (glyph >= 0) {
            for (row = 0; row < 7; ++row)
                for (col = 0; col < 5; ++col)
                    if (silk_gui_font[glyph][row] & (16 >> col))
                        PENDOT(rgb, cursor + col, y - row);
        }
        cursor += 6;
    }
    return cursor;
}

static void silk_gui_window(int x, int y, int width, int height,
                            const char *title, int title_rgb)
{
    silk_gui_fill(x, y, width, height, 0xC0C0C0);
    silk_gui_rect(x, y, width, height, 0x202020);
    silk_gui_fill(x + 2, y - 2, width - 4, 18, 0x000080);
    silk_gui_text(x + 7, y - 7, title, title_rgb);
    silk_gui_fill(x + 3, y - 21, width - 6, 1, 0xFFFFFF);
}

static void silk_gui_button(int x, int y, int width, int height,
                            const char *label)
{
    int text_width = 0;
    const char *p = label;
    while (p && *p) { text_width += 6; ++p; }
    silk_gui_fill(x, y, width, height, 0xC0C0C0);
    silk_gui_rect(x, y, width, height, 0x202020);
    silk_gui_fill(x + 1, y - 1, width - 2, 1, 0xFFFFFF);
    silk_gui_fill(x + 1, y - 1, 1, height - 2, 0xFFFFFF);
    silk_gui_text(x + (width - text_width) / 2, y - (height - 7) / 2,
                  label, 0x000000);
}

static int silk_gui_key_available(void)
{
    return kbhit();
}

static int silk_gui_get_key(void)
{
    return getchar();
}

/* Read one editable keyboard line into a caller-provided C byte buffer. */
static int silk_gui_readline(char *buffer, int capacity)
{
    int length, ch;
    if (buffer == 0 || capacity <= 0) return -1;
    length = 0;
    while (length < capacity - 1) {
        ch = getchar();
        if (ch == 13 || ch == 10) break;
        if (ch == 8 || ch == 127) {
            if (length > 0) --length;
            continue;
        }
        if (ch >= 0) buffer[length++] = (char)ch;
    }
    buffer[length] = 0;
    return length;
}

#endif
