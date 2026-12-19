#ifndef SILK_EXT1_H
#define SILK_EXT1_H
/*
 * SILK OS extended runtime ABI v1.
 * This header provides declarations only. The matching SILK OS opcodes are
 * listed in ../SILK_EXT1_OS_SPEC.md. char* is a pointer to byte-valued RAM cells.
 * license: CC-BY-SA-2.0
 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/types.h>
#include <ctype.h>
#include <time.h>
#include <termios.h>
#include <sys/ioctl.h>
#include <signal.h>
#include <errno.h>

int silk_get_argc(void);
char **silk_get_argv(void);
int silk_terminal_raw(int enabled);
int silk_terminal_size(int *rows, int *cols);
int silk_terminal_resized(void);
time_t time(time_t *timer);
int tcgetattr(int fd, struct termios *termios_p);
int tcsetattr(int fd, int optional_actions, const struct termios *termios_p);
int ioctl(int fd, unsigned long request, void *argp);
/* Callback names are passed directly; silkcc binds them to generated labels. */
int atexit(int handler_id);
int signal(int signum, int handler_id);
char *strerror(int errnum);
void perror(const char *s);

int getchar(void);
int putchar(int c);
int kbhit(void);
int read(int fd, void *buffer, size_t count);
int write(int fd, const void *buffer, size_t count);
int open(const char *path, int flags, int mode);
int close(int fd);
int lseek(int fd, int offset, int whence);
int ftruncate(int fd, int length);
int isatty(int fd);
FILE *fopen(const char *path, const char *mode);
int fclose(FILE *stream);
int fgetc(FILE *stream);
int getc(FILE *stream);
int fputc(int character, FILE *stream);
int putc(int character, FILE *stream);
char *fgets(char *buffer, int size, FILE *stream);
int fputs(const char *text, FILE *stream);
int fscanf(FILE *stream, const char *format, ...);
int fseek(FILE *stream, long offset, int whence);
long ftell(FILE *stream);
int fread(void *ptr, int size, int count, FILE *stream);
int fwrite(const void *ptr, int size, int count, FILE *stream);
int getline(char **lineptr, size_t *capacity, FILE *stream);

void *malloc(size_t size);
void *calloc(size_t count, size_t size);
void *realloc(void *ptr, size_t size);
void free(void *ptr);
void *memcpy(void *dst, const void *src, size_t count);
void *memmove(void *dst, const void *src, size_t count);
void *memset(void *dst, int value, size_t count);
int memcmp(const void *a, const void *b, size_t count);
size_t strlen(const char *s);
size_t strnlen(const char *s, size_t count);
int strcmp(const char *a, const char *b);
int strncmp(const char *a, const char *b, size_t count);
char *strcpy(char *dst, const char *src);
char *strncpy(char *dst, const char *src, size_t count);
char *strcat(char *dst, const char *src);
char *strncat(char *dst, const char *src, size_t count);
char *strstr(const char *haystack, const char *needle);
char *strchr(const char *s, int c);
int isspace(int c);
int isprint(int c);
int isdigit(int c);
int isalnum(int c);
int isalpha(int c);
int iscntrl(int c);
int isgraph(int c);
int islower(int c);
int isupper(int c);
int ispunct(int c);
int isxdigit(int c);
int tolower(int c);
int toupper(int c);
int atoi(const char *text);
long atol(const char *text);

int printf(const char *format, ...);
int scanf(const char *format, ...);
int puts(const char *s);
int snprintf(char *dst, size_t size, const char *format, ...);
int sscanf(const char *src, const char *format, ...);
int fprintf(FILE *stream, const char *format, ...);

#endif
