#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <event2/event.h>
#include <event2/bufferevent_ssl.h>
#include <openssl/ssl.h>
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

/* Actual Libevent allocation hooks, not a replacement constructor. Every
 * process tests one fault point; an original-library crash stays observable. */
static void *allocations[4096];
static size_t live;
static int armed, fail_at=-1, attempts, fired;
static SSL *target;
static int target_frees;
void bedolaga_ctor_SSL_free(SSL *ssl) {
    if (ssl && ssl==target) ++target_frees;
    SSL_free(ssl);
}
static void remember(void *p) {
    if (!p) return;
    assert(live<4096);
    allocations[live++]=p;
}
static void forget(void *p) {
    if (!p) return;
    for (size_t i=0;i<live;++i) if (allocations[i]==p) {
        allocations[i]=allocations[--live];return;
    }
    abort();
}
static int fail_now(void) {
    if (!armed) return 0;
    int index=attempts++;
    if (index!=fail_at) return 0;
    ++fired;errno=ENOMEM;return 1;
}
static void *test_malloc(size_t n) {
    if (fail_now()) return NULL;
    void *p=malloc(n);remember(p);return p;
}
static void *test_realloc(void *p,size_t n) {
    if (fail_now()) return NULL;
    void *next=realloc(p,n);
    if (next || !n) {forget(p);remember(next);}
    return next;
}
static void test_free(void *p) {forget(p);free(p);}
static size_t count_fds(void) {
    DIR *dir=opendir("/proc/self/fd");assert(dir);
    size_t count=0;struct dirent *entry;
    while ((entry=readdir(dir))) if (strcmp(entry->d_name,".") && strcmp(entry->d_name,"..")) ++count;
    assert(closedir(dir)==0);return count;
}
int main(int argc,char **argv) {
    assert(argc==4);
    fail_at=atoi(argv[1]);int close_on_free=atoi(argv[2]),invalid_state=atoi(argv[3]);
    assert(close_on_free==0 || close_on_free==1);
    event_set_mem_functions(test_malloc,test_realloc,test_free);
    SSL_CTX *ctx=SSL_CTX_new(TLS_server_method());assert(ctx);
    target=SSL_new(ctx);assert(target);
    size_t initial_fds=count_fds();
    struct event_base *base=event_base_new();assert(base);
    int sockets[2];assert(socketpair(AF_UNIX,SOCK_STREAM|SOCK_NONBLOCK,0,sockets)==0);
    size_t before=live;
    armed=1;
    struct bufferevent *bev=bufferevent_openssl_socket_new(base,sockets[0],target,
        invalid_state?(enum bufferevent_ssl_state)99:BUFFEREVENT_SSL_ACCEPTING,
        close_on_free?BEV_OPT_CLOSE_ON_FREE:0);
    armed=0;
    int required_failure=fired || invalid_state;
    assert((bev==NULL)==required_failure);
    if (bev) bufferevent_free(bev);
    event_base_loop(base,EVLOOP_NONBLOCK);
    if (close_on_free) assert(target_frees==1);
    else {assert(target_frees==0);bedolaga_ctor_SSL_free(target);assert(target_frees==1);}
    int closed=fcntl(sockets[0],F_GETFD)<0 && errno==EBADF;
    assert(closed==(close_on_free && !required_failure));
    if (!closed) assert(close(sockets[0])==0);
    assert(close(sockets[1])==0);
    /* Event registration can retain reusable event-base storage, so the final
     * leak check happens after freeing the entire base, not against before. */
    size_t after=live;
    SSL_CTX_free(ctx);event_base_free(base);assert(live==0);
    assert(count_fds()==initial_fds);
    printf("{\"fail_at\":%d,\"close_on_free\":%d,\"invalid_state\":%d,\"attempts\":%d,\"fired\":%d,\"ssl_frees\":%d,\"live_before\":%zu,\"live_after\":%zu,\"live_final\":%zu,\"passed\":true}\n",fail_at,close_on_free,invalid_state,attempts,fired,target_frees,before,after,live);
    return 0;
}
