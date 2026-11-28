/* SPDX-License-Identifier: Apache-2.0
 * Experimental native HTTP framing/header layer. Not automatically enabled.
 */
#ifndef BEDOLAGA_NATIVE_HTTP_H
#define BEDOLAGA_NATIVE_HTTP_H
#include <stddef.h>
#include <stdint.h>
#include "llhttp.h"
#include "native-gzip.h"
#define HTTP_HEADER_LIMIT (1024 * 1024)
struct http_buffer { char *data; size_t len, cap; };
struct http_frame {
    llhttp_t parser;
    struct http_buffer header, wire, canonical;
    size_t wire_off;
    int response, header_done, message_done;
#ifdef NATIVE_HTTP_TLS
    int secure_upstream_headers;
#endif
    int method, status, chunked, keep_alive, upgrade;
    int expect_continue, local_options, coalesce_headers, missing_host;
    int auto_gzip, gzip_close, dechunk;
    struct http_gzip *gzip;
    int (*body_sink)(void *, const char *, size_t);
    void *body_context;
    uint64_t content_length, body_bytes;
};
int http_buffer_append(struct http_buffer *, const void *, size_t);
void http_frame_init(struct http_frame *, int);
void http_frame_reset(struct http_frame *);
void http_frame_free(struct http_frame *);
/* Header must end exactly at CRLFCRLF. Returns0 or HTTP error status. */
int http_prepare_header(struct http_frame *, const char *client_ip, int request_method);
/* Parse a complete mutable header in place. A NULL client IP selects local
 * request validation. The received storage must stay valid through the call. */
int http_prepare_received_header(struct http_frame *, struct http_buffer received, const char *client_ip, int request_method);
/* Validate body bytes. A completed message may consume only a prefix. */
int http_parse_body(struct http_frame *, const char *, size_t, size_t *consumed);
#endif
