#ifndef SILK_OS_H
#define SILK_OS_H

/* 
silk-os target extensions. RGB uses 0xRRGGBB; direct "#RRGGBB" literals work too. 
license: CC-BY-SA-2.0
*/
#include <stddef.h>

/* SILK OS terminal stdio subset. scanf currently accepts whitespace and %d/%u. */
int getchar(void);
int putchar(int character);
int puts(const char *text);
int printf(const char *format, ...);
int scanf(const char *format, ...);

void PENDOT(int rgb, int x, int y);
int TVSIZE(void);       /* width, returned in result slot 2 */
int TVHEIGHT(void);     /* height from TVSIZE result slot 3 */

/* C byte-string routines lowered to SILK RAM loops for silk-os. */
int strlen(const char *text);
size_t strnlen(const char *text, size_t count);
int strcmp(const char *left, const char *right);
int strncmp(const char *left, const char *right, size_t count);
char *strcpy(char *dst, const char *src);
char *strncpy(char *dst, const char *src, size_t count);
char *strcat(char *dst, const char *src);
char *strncat(char *dst, const char *src, size_t count);
char *strchr(const char *text, int character);
char *strstr(const char *text, const char *needle);
int atoi(const char *text);
long atol(const char *text);

#endif
