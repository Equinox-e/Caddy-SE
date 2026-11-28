/* SPDX-License-Identifier: Apache-2.0 */
#define _GNU_SOURCE
#include "native-http.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
static void load(struct http_frame *f, const char *s) { assert(!http_buffer_append(&f->header,s,strlen(s))); }
static int contains(struct http_buffer *b,const char *s) { return memmem(b->data,b->len,s,strlen(s))!=NULL; }
int main(void) {
 struct http_frame request; http_frame_init(&request,0);
 load(&request,"GET /a%2Fb?x=1 HTTP/1.1\r\nHost: client.example\r\nX-Forwarded-For: forged\r\nX-Forwarded-Proto: https\r\nRemote_user: injected\r\nConnection: X-Hop\r\nX-Hop: remove\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0);
 assert(request.message_done && contains(&request.wire,"GET /a%2Fb?x=1 HTTP/1.1\r\n"));
 assert(contains(&request.wire,"X-Forwarded-For: 127.0.0.1\r\n") && contains(&request.wire,"X-Forwarded-Proto: http\r\n"));
 assert(!contains(&request.wire,"forged") && !contains(&request.wire,"Remote_user") && !contains(&request.wire,"X-Hop"));
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client.example\r\nX-First: strip\r\nConnection: x-first\r\nX-Keep: preserved\r\nX-Middle: strip\r\ncOnNeCtIoN: X-Middle, X-Last\r\nX-Last: strip\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0);
 assert(!contains(&request.wire,"X-First:") && !contains(&request.wire,"X-Middle:") && !contains(&request.wire,"X-Last:"));
 assert(contains(&request.wire,"X-Keep: preserved\r\n"));
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client.example\r\nX-Keep: preserved\r\nTE: trailers\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && contains(&request.wire,"X-Keep: preserved\r\n") && contains(&request.wire,"TE: trailers\r\n"));
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nContent-Length: 5\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && !request.message_done);
 size_t used=0;assert(!http_parse_body(&request,"he",2,&used) && used==2);
 assert(!http_parse_body(&request,"lloGET /next",12,&used) && used==3 && request.message_done);
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nTransfer-Encoding: chunked\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && request.chunked);
 const char *chunks="5\r\nhello\r\n0\r\n\r\nGET /next";
 assert(!http_parse_body(&request,chunks,strlen(chunks),&used) && used==15 && request.message_done);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: one\r\nHost: two\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==400);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: \r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==400);
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nContent-Length: 4\r\nExpect: unsupported\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==417);
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nContent-Length: 4\r\nExpect: other, 100-Continue\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client.example\r\nConnection: TE\r\nTE: trailers\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && !contains(&request.wire,"TE: trailers"));
 http_frame_reset(&request);
 load(&request,"GET / HTTP/1.1\r\nHost: client.example\r\nTE: trailers\r\n"
      "Connection: x-first\r\nX-First: strip\r\nConnection: x-second\r\n"
      "Connection: x-third\r\nConnection: x-fourth\r\nX-Keep: preserved\r\n"
      "cOnNeCtIoN: tE, x-last\r\nX-Last: strip\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 &&
        contains(&request.wire,"X-Keep: preserved\r\n") &&
        !contains(&request.wire,"X-First:") && !contains(&request.wire,"X-Last:") &&
        !contains(&request.wire,"TE: trailers"));
 http_frame_reset(&request);load(&request,"OPTIONS * HTTP/1.1\r\nHost: client.example\r\nContent-Length: 4\r\nExpect: 100-continue\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && request.local_options && request.expect_continue);
 assert(!http_parse_body(&request,"dataNEXT",8,&used) && used==4 && request.body_bytes==4);
 http_frame_reset(&request);load(&request,"OPTIONS /path HTTP/1.1\r\nHost: client.example\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && !request.local_options);
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nContent-Length: 0\r\nExpect: 100-continue\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && !request.expect_continue);
 http_frame_reset(&request);load(&request,"POST / HTTP/1.0\r\nHost: client.example\r\nContent-Length: 4\r\nExpect: 100-continue\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && !request.expect_continue);
 struct http_frame response;http_frame_init(&response,1);
 load(&response,"HTTP/1.1 200 OK\r\nContent-Length: 50\r\nConnection: X-Hop\r\nX-Hop: strip\r\n\r\n");
 assert(http_prepare_header(&response,"127.0.0.1",HTTP_HEAD)==0 && response.message_done);
 assert(!contains(&response.wire,"X-Hop") && contains(&response.wire,"Via: 1.1 Caddy\r\n"));
 http_frame_reset(&response);load(&response,"HTTP/1.1 200 OK\r\nX-First: strip\r\nConnection: X-First\r\nX-Keep: preserved\r\nConnection: x-last\r\nContent-Length: 0\r\nX-Last: strip\r\n\r\n");
 assert(http_prepare_header(&response,"",HTTP_GET)==0 && response.message_done);
 assert(!contains(&response.wire,"X-First:") && !contains(&response.wire,"X-Last:") && contains(&response.wire,"X-Keep: preserved\r\n"));
 http_frame_reset(&response);load(&response,"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: 1024\r\n\r\n");
 assert(http_prepare_header(&response,"",HTTP_GET)==0 && response.coalesce_headers);
 http_frame_reset(&response);load(&response,"HTTP/1.1 200 OK\r\nContent-Type: Text/Event-Stream; charset=utf-8\r\nContent-Length: 1024\r\n\r\n");
 assert(http_prepare_header(&response,"",HTTP_GET)==0 && !response.coalesce_headers);
 http_frame_reset(&response);load(&response,"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n");
 assert(http_prepare_header(&response,"",HTTP_GET)==0 && !response.coalesce_headers);
 http_frame_reset(&request);load(&request,"POST /fold HTTP/1.1\r\nHost: client.example\r\nX-Fold: one \t\r\n \t\r\n\t two \t\r\n three\r\nConnection: keep-alive,\r\n X-Hop\r\nX-Hop: strip\r\nContent-Length:\r\n 4\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && request.content_length==4);
 assert(contains(&request.wire,"X-Fold: one  two three\r\n") && !contains(&request.wire,"X-Hop:"));
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nContent-Length:\r\n 4\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && request.content_length==4);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\n X-Orphan: invalid\r\nHost: client.example\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==400);
 http_frame_reset(&request);load(&request,"POST / HTTP/1.1\r\nHost: client.example\r\nContent-Length: 4\r\n 5\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==400);
 http_frame_reset(&response);load(&response,"HTTP/1.1 200 OK\r\nX-Fold: one\r\n two: three\r\nContent-Length: 0\r\n\r\n");
 assert(http_prepare_header(&response,"",HTTP_GET)==0 && response.message_done);
 assert(contains(&response.wire,"X-Fold: one two: three\r\n"));
 http_frame_reset(&request);load(&request,"GET / HTTP/1.0\r\nAccept-Encoding: identity\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && request.missing_host);
 assert(!contains(&request.wire,"\r\nHost:") && contains(&request.wire,"X-Forwarded-Host: \r\n"));
 http_frame_reset(&request);load(&request,"GET / HTTP/1.0\r\nHost: \r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && request.missing_host && !contains(&request.wire,"\r\nHost:"));
 http_frame_reset(&request);load(&request,"GET http://authority.example/path HTTP/1.0\r\n\r\n");
 assert(http_prepare_header(&request,"127.0.0.1",0)==0 && !request.missing_host);
 assert(contains(&request.wire,"Host: authority.example\r\n"));
 http_frame_reset(&request);assert(!request.missing_host);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client\r\n\r\n");
 assert(!http_prepare_header(&request,"127.0.0.1",0) && request.auto_gzip);
 assert(contains(&request.wire,"Accept-Encoding: gzip\r\n"));
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client\r\nAccept-Encoding: \r\nRange: \r\n\r\n");
 assert(!http_prepare_header(&request,"127.0.0.1",0) && request.auto_gzip);
 assert(contains(&request.wire,"Accept-Encoding: \r\n") && contains(&request.wire,"Accept-Encoding: gzip\r\n"));
 http_frame_reset(&request);load(&request,"HEAD / HTTP/1.1\r\nHost: client\r\n\r\n");
 assert(!http_prepare_header(&request,"127.0.0.1",0) && !request.auto_gzip);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client\r\nRange: bytes=0-3\r\n\r\n");
 assert(!http_prepare_header(&request,"127.0.0.1",0) && !request.auto_gzip);
 http_frame_reset(&request);load(&request,"GET / HTTP/1.1\r\nHost: client\r\nAccept-Encoding: identity\r\n\r\n");
 assert(!http_prepare_header(&request,"127.0.0.1",0) && !request.auto_gzip);
 http_frame_reset(&response);response.auto_gzip=1;
 load(&response,"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 100\r\n\r\n");
 assert(!http_prepare_header(&response,"",HTTP_GET) && response.gzip);
 assert(!contains(&response.wire,"Content-Encoding:") && !contains(&response.wire,"Content-Length:"));
 assert(contains(&response.wire,"Transfer-Encoding: chunked\r\n"));
 http_frame_reset(&response);assert(!response.gzip && !response.auto_gzip);
 load(&response,"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 100\r\n\r\n");
 assert(!http_prepare_header(&response,"",HTTP_GET) && !response.gzip);
 assert(contains(&response.wire,"Content-Encoding: gzip\r\n") && contains(&response.wire,"Content-Length: 100\r\n"));
 http_frame_free(&request);http_frame_free(&response);
 puts("PASS headers,escaped-path,forwarded-trust,hop/underscore filtering,fixed/chunked framing,pipeline boundary,HEAD");
 return 0;
}
