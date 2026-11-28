/* SPDX-License-Identifier: Apache-2.0 */
#ifndef BEDOLAGA_NATIVE_GZIP_H
#define BEDOLAGA_NATIVE_GZIP_H
#include <stddef.h>
struct http_gzip;
struct http_gzip *http_gzip_new(void);
void http_gzip_free(struct http_gzip *);
int http_gzip_feed(struct http_gzip *, const char *, size_t);
/* -1 error, 0 needs input/output, 1 complete. Input/output bounded to4KiB. */
int http_gzip_step(struct http_gzip *, int, unsigned char *, size_t, size_t *, size_t *);
#endif
