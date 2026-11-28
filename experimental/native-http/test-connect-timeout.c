/* Exercise the actual event-loop code with a deterministic pending dial.
 * Real socketpairs carry responses; only connect and the clock are replaced. */
#define clock_gettime test_clock_gettime
#define connect test_connect
#define main native_server_main
#include "native-http-server.c"
#undef main
#undef connect
#undef clock_gettime
#include <assert.h>

static uint64_t test_now=10000;
int test_clock_gettime(clockid_t id, struct timespec *ts) {
    assert(id==CLOCK_MONOTONIC);
    ts->tv_sec=(time_t)(test_now/1000);ts->tv_nsec=(long)(test_now%1000)*1000000;
    return 0;
}
int test_connect(int fd, const struct sockaddr *address, socklen_t size) {
    (void)fd;(void)address;(void)size;errno=EINPROGRESS;return -1;
}
static struct pair *new_pair(int *client, int expect_continue) {
    int fds[2];assert(socketpair(AF_UNIX,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0,fds)==0);
    struct pair *p=calloc(1,sizeof(*p));assert(p);
    p->down=(struct endpoint){.pair=p,.peer=&p->up,.fd=fds[0]};
    p->up=(struct endpoint){.pair=p,.peer=&p->down,.fd=-1};
    http_frame_init(&p->down.http,0);http_frame_init(&p->up.http,1);
    p->request_count=1;p->requests[0].expect_continue=expect_continue;
    p->next=pairs;if (pairs) pairs->prev=p;pairs=p;++pair_count;
    assert(update(&p->down,EPOLL_CTL_ADD)==0);
    assert(connect_upstream(p)==0);timer_update(p);*client=fds[1];return p;
}
static void expect_reply(int client, const char *expected) {
    char buf[256];ssize_t n=recv(client,buf,sizeof(buf)-1,0);assert(n>0);
    buf[n]=0;assert(strstr(buf,expected));
}
static void cleanup(struct pair *p, int client) {
    if (!p->dead) retire(p);
    close(client);free_retired();assert(!pairs && !timers && !pair_count);
}
static void check_header_boundaries(void) {
    unsigned char bytes[]="GET / HTTP/1.1\r\nHost: local\r\n\r\nGET /next";
    const size_t header_length=sizeof(bytes)-sizeof("GET /next");
    for (size_t split=0;split<header_length;++split) {
        struct endpoint endpoint={.input=bytes};
        struct http_buffer received;
        if (split) {
            endpoint.input_len=split;
            assert(collect_header(&endpoint,&received)==0 && endpoint.input_len==0);
        }
        endpoint.input_len=sizeof(bytes)-1-split;
        assert(collect_header(&endpoint,&received)==1);
        assert(endpoint.input_off==header_length && endpoint.input_len==strlen("GET /next"));
        assert(received.len==header_length && !memcmp(received.data,bytes,header_length));
        if (split) assert(received.data==endpoint.http.header.data);
        else assert(received.data==(char *)bytes && !endpoint.http.header.data);
        http_frame_free(&endpoint.http);
    }
    unsigned char folded[]="POST / HTTP/1.1\r\nHost: local\r\nX-Line: first\r\n second\r\nContent-Length: 1\r\n\r\nXGET /next";
    struct endpoint borrowed={.input=folded,.input_len=sizeof(folded)-1};
    struct http_buffer received;
    http_frame_init(&borrowed.http,0);
    assert(collect_header(&borrowed,&received)==1 && received.data==(char *)folded);
    assert(!http_prepare_received_header(&borrowed.http,received,"127.0.0.1",0));
    const char unfolded[]="X-Line: first second\r\n", suffix[]="XGET /next";
    assert(memmem(borrowed.http.wire.data,borrowed.http.wire.len,unfolded,sizeof(unfolded)-1));
    assert(borrowed.input_len==sizeof(suffix)-1 && !memcmp(folded+borrowed.input_off,suffix,sizeof(suffix)-1));
    size_t consumed=0;
    assert(!http_parse_body(&borrowed.http,(char *)folded+borrowed.input_off,borrowed.input_len,&consumed));
    assert(consumed==1 && borrowed.http.message_done);
    http_frame_free(&borrowed.http);
    unsigned char ending[]="\r\n\r\nnext";
    char *prefix=malloc(HTTP_HEADER_LIMIT);assert(prefix);
    memset(prefix,'x',HTTP_HEADER_LIMIT);
    struct endpoint endpoint={.input=ending,.input_len=sizeof(ending)-1};
    assert(!http_buffer_append(&endpoint.http.header,prefix,HTTP_HEADER_LIMIT-4));
    assert(collect_header(&endpoint,&received)==1 && received.len==HTTP_HEADER_LIMIT && endpoint.input_len==4);
    endpoint.input_off=0;endpoint.input_len=sizeof(ending)-1;
    assert(collect_header(&endpoint,&received)<0);
    free(prefix);http_frame_free(&endpoint.http);
    puts("PASS: fragmented header, pipelined suffix and size boundary");
}
int main(void) {
    check_header_boundaries();
    ep=epoll_create1(EPOLL_CLOEXEC);assert(ep>=0);
    int client;struct pair *p=new_pair(&client,0);
    assert(p->connect_deadline==13000 && p->timer_linked);
    test_now=12999;service_timers(test_now);assert(!p->closing && !p->dead);
    test_now=13000;assert(timer_timeout()==0);service_timers(test_now);
    expect_reply(client,"502 Bad Gateway");cleanup(p,client);

    test_now=20000;p=new_pair(&client,0);
    handle(&p->up,EPOLLOUT);assert(!p->up.connecting && !p->connect_deadline && !p->timer_linked);
    test_now=24000;service_timers(test_now);assert(!p->dead && !p->closing);cleanup(p,client);

    test_now=30000;p=new_pair(&client,1);
    assert(!p->continue_deadline && timer_deadline(p)==33000);
    test_now=31000;service_timers(test_now);assert(!p->requests[0].continue_sent);
    test_now=33000;service_timers(test_now);expect_reply(client,"502 Bad Gateway");cleanup(p,client);

    test_now=35000;p=new_pair(&client,1);handle(&p->up,EPOLLOUT);
    assert(p->continue_deadline==36000 && !p->connect_deadline);
    test_now=36000;service_timers(test_now);expect_reply(client,"100 Continue");
    assert(!p->timer_linked && !p->continue_deadline);cleanup(p,client);

    test_now=40000;p=new_pair(&client,1);
    p->continue_timer_paused=1;timer_link(p);assert(timer_deadline(p)==43000);
    test_now=43000;service_timers(test_now);expect_reply(client,"502 Bad Gateway");cleanup(p,client);

    test_now=50000;p=new_pair(&client,0);
    p->up.connecting=0;p->connect_deadline=0;p->request_count=0;timer_update(p);
    assert(!p->timer_linked && timer_timeout()==-1);cleanup(p,client);
    close(ep);
    while (buffer_cache) { struct buffer_block *b=buffer_cache;buffer_cache=b->next;free(b); }
    puts("PASS: pending dial boundary, completed dial, pending expect, connected expect, paused continue, idle connection");
    return 0;
}
