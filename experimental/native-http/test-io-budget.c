#define _GNU_SOURCE
#include <sys/socket.h>
ssize_t test_send(int fd, const void *data, size_t size, int flags);
#define send test_send
#define main native_server_main
#include "native-http-server.c"
#undef main
#undef send
#include <assert.h>

static int force_block;
static unsigned send_calls;

ssize_t test_send(int fd, const void *data, size_t size, int flags) {
    ++send_calls;
    if (force_block) { errno=EAGAIN;return -1; }
    return send(fd,data,size,flags);
}

static struct pair *new_raw_pair(int *source, int *destination) {
    int down[2],up[2];
    assert(socketpair(AF_UNIX,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0,down)==0);
    assert(socketpair(AF_UNIX,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0,up)==0);
    struct pair *p=calloc(1,sizeof(*p));assert(p);
    p->down=(struct endpoint){.pair=p,.peer=&p->up,.fd=down[0]};
    p->up=(struct endpoint){.pair=p,.peer=&p->down,.fd=up[0]};
    p->raw=1;
    p->next=pairs;if (pairs) pairs->prev=p;pairs=p;++pair_count;
    assert(update(&p->down,EPOLL_CTL_ADD)==0 && update(&p->up,EPOLL_CTL_ADD)==0);
    *source=down[1];*destination=up[1];return p;
}

static void free_pair(struct pair *p, int source, int destination) {
    retire(p);free_retired();close(source);close(destination);
    assert(!pairs && !pair_count);
}

int main(void) {
    ep=epoll_create1(EPOLL_CLOEXEC);assert(ep>=0);
    int source,destination;
    struct pair *p=new_raw_pair(&source,&destination);
    assert(queue_bytes(&p->up,"abc",3)==0);
    force_block=1;
    assert(flush(&p->up)==0 && p->up.write_blocked && send_calls==1);
    force_block=0;
    assert(flush(&p->up)==0 && send_calls==1 && p->up.ready==3);
    handle(&p->up,EPOLLOUT);
    assert(!p->up.write_blocked && !p->up.ready && send_calls==2);
    char reply[8];assert(recv(destination,reply,sizeof(reply),0)==3 && !memcmp(reply,"abc",3));
    free_pair(p,source,destination);

    p=new_raw_pair(&source,&destination);
    /* Exercise the same byte budget for every TLS block size. The input also
     * fits in the socket before the reader runs, including the 32KiB build. */
    unsigned char input[READ_BUDGET+16384],output[sizeof(input)];
    for (size_t i=0;i<sizeof(input);++i) input[i]=(unsigned char)i;
    assert(write(source,input,sizeof(input))==(ssize_t)sizeof(input));
    handle(&p->down,EPOLLIN);
    ssize_t first=recv(destination,output,sizeof(output),MSG_WAITALL);
    assert(first==READ_BUDGET);
    handle(&p->down,EPOLLIN);
    ssize_t last=recv(destination,output+first,sizeof(output)-(size_t)first,MSG_WAITALL);
    assert(last==16384 && !memcmp(input,output,sizeof(input)));
    free_pair(p,source,destination);
    close(ep);
    while (buffer_cache) {
        struct buffer_block *b=buffer_cache;buffer_cache=b->next;free(b);
    }
    puts("PASS: write readiness retry and bounded per-event reads");
    return 0;
}
