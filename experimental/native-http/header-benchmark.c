/* SPDX-License-Identifier: Apache-2.0
 * Diagnostic header CPU cost only; not an end-to-end capacity benchmark. */
#define _POSIX_C_SOURCE 200809L
#include "native-http.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

static double cpu_seconds(void) {
    struct timespec t;
    assert(clock_gettime(CLOCK_PROCESS_CPUTIME_ID,&t)==0);
    return (double)t.tv_sec+(double)t.tv_nsec/1e9;
}
int main(void) {
    for (int response=0;response<=1;++response) {
        for (int connections=0;connections<=2;++connections) {
            for (int fields=4;fields<=64;fields*=16) {
                char header[16384];
                int used=snprintf(header,sizeof(header),"%s\r\n",
                    response?"HTTP/1.1 200 OK":"GET /a%2Fb?x=1 HTTP/1.1");
                used+=snprintf(header+used,sizeof(header)-(size_t)used,
                    "%s",response?"Content-Length: 1024\r\n":"Host: client.example\r\n");
                for (int i=0;i<fields;++i) {
                    if (connections && i==0)
                        used+=snprintf(header+used,sizeof(header)-(size_t)used,"Connection: X-0\r\n");
                    if (connections==2 && i==fields/2)
                        used+=snprintf(header+used,sizeof(header)-(size_t)used,"Connection: X-1\r\n");
                    used+=snprintf(header+used,sizeof(header)-(size_t)used,"X-%d: value-%d\r\n",i,i);
                }
                used+=snprintf(header+used,sizeof(header)-(size_t)used,"\r\n");
                assert(used>0 && (size_t)used<sizeof(header));
                struct http_frame f;http_frame_init(&f,response);
                unsigned iterations=fields==4?200000:10000;
                size_t wire_bytes=0;
                double start=cpu_seconds();
                for (unsigned i=0;i<iterations;++i) {
                    http_frame_reset(&f);
                    assert(http_buffer_append(&f.header,header,(size_t)used)==0);
                    assert(http_prepare_header(&f,"127.0.0.1",HTTP_GET)==0);
                    wire_bytes+=f.wire.len;
                }
                double elapsed=cpu_seconds()-start;
                printf("{\"response\":%d,\"connection_fields\":%d,\"other_fields\":%d,\"iterations\":%u,\"cpu_seconds\":%.9f,\"wire_bytes\":%zu,\"wire_hex\":\"",
                    response,connections,fields,iterations,elapsed,wire_bytes);
                for (size_t i=0;i<f.wire.len;++i) printf("%02x",(unsigned char)f.wire.data[i]);
                puts("\"}");
                http_frame_free(&f);
            }
        }
    }
    return 0;
}
