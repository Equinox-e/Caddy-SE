/* SPDX-License-Identifier: Apache-2.0 */
#include "native-gzip.h"
#include <stdlib.h>
#include <string.h>
#include <zlib.h>
#define INPUT_LIMIT 4096
struct http_gzip {
    z_stream stream;
    unsigned char input[INPUT_LIMIT];
    size_t offset, length;
    int member_end;
};
struct http_gzip *http_gzip_new(void) {
    struct http_gzip *g=calloc(1,sizeof(*g));
    if (!g) return NULL;
    if (inflateInit2(&g->stream,16+MAX_WBITS)!=Z_OK) {free(g);return NULL;}
    return g;
}
void http_gzip_free(struct http_gzip *g) {
    if (!g) return;
    inflateEnd(&g->stream);free(g);
}
int http_gzip_feed(struct http_gzip *g,const char *data,size_t len) {
    if (len>INPUT_LIMIT-g->length) return -1;
    if (g->offset+g->length+len>INPUT_LIMIT) {
        memmove(g->input,g->input+g->offset,g->length);g->offset=0;
    }
    memcpy(g->input+g->offset+g->length,data,len);g->length+=len;return 0;
}
int http_gzip_step(struct http_gzip *g,int body_done,unsigned char *out,size_t capacity,
                   size_t *produced,size_t *consumed) {
    *produced=*consumed=0;
    if (!capacity || capacity>INPUT_LIMIT) return -1;
    if (g->member_end) {
        if (!g->length) return body_done?1:0;
        /* Like Go gzip.Reader, accept concatenated members, reject garbage. */
        if (inflateReset2(&g->stream,16+MAX_WBITS)!=Z_OK) return -1;
        g->member_end=0;
    }
    g->stream.next_in=g->input+g->offset;g->stream.avail_in=(uInt)g->length;
    g->stream.next_out=out;g->stream.avail_out=(uInt)capacity;
    int status=inflate(&g->stream,Z_NO_FLUSH);
    *consumed=g->length-g->stream.avail_in;*produced=capacity-g->stream.avail_out;
    g->offset+=*consumed;g->length-=*consumed;
    if (!g->length) g->offset=0;
    if (status==Z_STREAM_END) {g->member_end=1;return body_done&&!g->length?1:0;}
    if (status!=Z_OK && status!=Z_BUF_ERROR) return -1;
    if (body_done && !*produced && !*consumed) return -1;
    return 0;
}
