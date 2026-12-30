#include <errno.h>
#include <stdint.h>
#include <stddef.h>
#include <sys/epoll.h>
#include <sys/socket.h>

// Writers hold b.mu. A producer may fill a vacant entry while the
// consumer is in se_pump. Publish the entire pair with a release store.
// Only the consumer can invalidate or replace a live slot, and only
// after returning from se_pump. No Go pointer is retained by C.
typedef struct {
    uint64_t id;
    int downstream;
    int upstream;
    // 0=both readable, 1=downstream at EOF, 2=upstream at EOF.
    // The consumer alone can modify this until the slot is cleared.
    uint32_t half;
} se_cell;

_Static_assert(__atomic_always_lock_free(sizeof(uint64_t),0),"need atomic tags");
static int se_publish(se_cell *slot, uint64_t id, int down, int up) {
    if (!id || __atomic_load_n(&slot->id,__ATOMIC_ACQUIRE)) return 0;
    slot->downstream=down;
    slot->upstream=up;
    slot->half=0;
    __atomic_store_n(&slot->id,id,__ATOMIC_RELEASE);
    return 1;
}

typedef struct {
    uint64_t key;
    uint32_t events;
    int code;
    int failure;
    int count;
    int sent;
} se_result;

enum { SE_SLOW=0, SE_INPUT=1, SE_OUTPUT=2, SE_SHORT=3, SE_WAIT=4 };

// Synchronous call from the sole owner of the flow table. New fds can be
// registered concurrently but are never used until publication by Go.
// The socket pair cannot be closed from any other thread. A cache miss,
// close, short write or error goes back to the owner, with exact progress.
static se_result se_pump(int ep, se_cell *cells, size_t nslots,
                         unsigned char *buf, size_t length) {
    struct epoll_event events[64];
    for (;;) {
        int n = epoll_wait(ep, events, 64, -1);
        if (n < 0) {
            if (errno == EINTR) continue;
            return (se_result){.code=SE_WAIT, .failure=errno};
        }
        for (int j=0; j<n; ++j) {
            uint64_t key=events[j].data.u64;
            uint64_t id=key>>1;
            se_cell *cell=&cells[id % nslots];
            // Descriptors use level-triggered polling. Any subsequent
            // untouched events remain ready on the next epoll_wait.
            if (id==0 || __atomic_load_n(&cell->id,__ATOMIC_ACQUIRE)!=id || (events[j].events!=EPOLLIN &&
                    events[j].events!=(EPOLLIN|EPOLLHUP)))
                return (se_result){.code=SE_SLOW,.key=key,.events=events[j].events};
            uint32_t side=1+(uint32_t)(key&1);
            if (cell->half==side)
                return (se_result){.code=SE_SLOW,.key=key,.events=events[j].events};
            int src=key&1 ? cell->upstream : cell->downstream;
            int dst=key&1 ? cell->downstream : cell->upstream;
            ssize_t k;
            do { k=recv(src,buf,length,MSG_DONTWAIT); } while (k<0 && errno==EINTR);
            if (k<0 && errno==EAGAIN) {
                if (events[j].events==EPOLLIN) continue;
                return (se_result){.code=SE_SLOW,.key=key,.events=events[j].events};
            }
            // Only pure read pairs may be cached, so at first EOF there is
            // no queued reverse write on src. Stop polling that descriptor
            // until the reverse flow blocks. Do not close either endpoint.
            if (k==0 && !cell->half &&
                 epoll_ctl(ep,EPOLL_CTL_DEL,src,NULL)==0) {
                (void)shutdown(dst,SHUT_WR);
                cell->half=side;
                continue;
            }
            if (k<=0)
                return (se_result){.code=SE_INPUT,.key=key,.failure=k==0 ? 0 : errno};
            ssize_t sent;
            do { sent=send(dst,buf,(size_t)k,MSG_DONTWAIT|MSG_NOSIGNAL); } while (sent<0 && errno==EINTR);
            if (sent==k) continue;
            if (sent<0 && errno==EAGAIN) sent=0;
            else if (sent<=0)
                return (se_result){.code=SE_OUTPUT,.key=key,.failure=sent==0 ? EIO : errno};
            return (se_result){.code=SE_SHORT,.key=key,.count=(int)k,.sent=(int)sent};
        }
    }
}
// Append to the source between the cgo delimiters before compiling.
#include <assert.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <signal.h>
#ifndef __linux__
#error Linux only
#endif
static void run(int dir,int kind,int seed) {
    unsigned char src[32768],dst[32768],scratch[32768];
    const uint64_t id=((uint64_t)seed<<48)+511;
    const uint64_t key=2*id+dir;
    for(size_t i=0;i<sizeof src;i++)src[i]=(unsigned char)(i^(i>>6)^seed);
    int in[2],out[2],sz=2048;
    assert(!socketpair(AF_UNIX,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0,in));
    assert(!socketpair(AF_UNIX,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0,out));
    int ep=epoll_create1(EPOLL_CLOEXEC);
    assert(ep>=0);
    se_cell cells[512]={0};
    assert(!se_publish(&cells[id%512],0,123,321));
    assert(se_publish(&cells[id%512],id,dir?out[1]:in[1],dir?in[1]:out[1]));
    assert(!se_publish(&cells[id%512],id+512,99,199));
    struct epoll_event ev={.events=EPOLLIN,.data.u64=key};
    if(kind==5)ev.events|=EPOLLOUT;
    if(kind==4)cells[id%512].id=id-512;
    assert(!epoll_ctl(ep,EPOLL_CTL_ADD,in[1],&ev));
    int amount=kind==1 || kind==2 ? 27019 : 1715;
    if(kind==1||kind==2){
        assert(!setsockopt(out[1],SOL_SOCKET,SO_SNDBUF,&sz,sizeof(sz)));
        if(kind==2){
            while(send(out[1],src,sizeof(src),MSG_DONTWAIT|MSG_NOSIGNAL)>0){}
            assert(errno==EAGAIN);
        }
    }
    if(kind==3){assert(!close(out[0]));out[0]=-1;}
    assert(send(in[0],src,(size_t)amount,MSG_NOSIGNAL)==amount);
    assert(!shutdown(in[0],SHUT_WR));
    if(kind==0) {
        struct epoll_event back={.events=EPOLLIN,.data.u64=key^1};
        assert(!epoll_ctl(ep,EPOLL_CTL_ADD,out[1],&back));
        assert(!shutdown(out[0],SHUT_WR));
    }
    se_result r=se_pump(ep,cells,512,scratch,sizeof(scratch));
    if(kind==0){
        assert((r.key>>1)==id);
        assert(cells[id%512].half==2-(r.key&1));
    }else assert(r.key==key);
    switch(kind){
    case 0:
        assert(r.code==SE_INPUT&&!r.failure);
        assert(recv(out[0],dst,sizeof(dst),0)==amount);
        assert(!memcmp(src,dst,(size_t)amount));break;
    case 1:
    case 2:
        assert(r.code==SE_SHORT && r.count==amount);
        if(kind==1){
            assert(r.sent>0&&r.sent<amount);
            assert(recv(out[0],dst,sizeof(dst),0)==r.sent);
            assert(!memcmp(src,dst,(size_t)r.sent));
        }else assert(!r.sent);
        assert(!memcmp(src+r.sent,scratch+r.sent,(size_t)(r.count-r.sent)));break;
    case 3:assert(r.code==SE_OUTPUT && r.failure==EPIPE);break;
    case 4:
    case 5:
        assert(r.code==SE_SLOW && (r.events & EPOLLIN));
        assert(recv(in[1],dst,sizeof(dst),0)==amount);
        assert(!memcmp(src,dst,(size_t)amount));break;
    }
    assert(!close(ep));
    assert(!close(in[0]));assert(!close(in[1]));assert(!close(out[1]));
    if(out[0]>=0)assert(!close(out[0]));
}

#include <pthread.h>
#include <sched.h>
enum { N=200000 };
static se_cell mailbox;
static void *producer(void *arg) {
    (void)arg;
    for(int i=1;i<=N;i++) {
        while (!se_publish(&mailbox,(1ULL<<48)+i,i,-i))
            sched_yield();
    }
    return NULL;
}
static void test_consumer(void) {
    pthread_t tid;
    assert(!pthread_create(&tid,NULL,producer,NULL));
    for (int i=1;i<=N;i++) {
        uint64_t id;
        while ((id=__atomic_load_n(&mailbox.id,__ATOMIC_ACQUIRE))==0)
            sched_yield();
        assert(id==(1ULL<<48)+i);
        assert(mailbox.downstream==i && mailbox.upstream==-i);
        __atomic_store_n(&mailbox.id,0,__ATOMIC_RELEASE);
    }
    assert(!pthread_join(tid,NULL));
}

static unsigned char reverse[24579];
static void *reverse_after_fin(void *p) {
    int fd=*(int*)p;
    unsigned char b;
    // The blocking peer must observe the original shutdown first.
    assert(recv(fd,&b,1,0)==0);
    assert(send(fd,reverse,sizeof(reverse),MSG_NOSIGNAL)==sizeof(reverse));
    return NULL;
}
static void half_short(void) {
    int a[2],b[2],ep=epoll_create1(EPOLL_CLOEXEC);
    int size=2048;
    unsigned char data[32768],head[32768];
    assert(ep>=0);
    assert(socketpair(AF_UNIX,SOCK_STREAM|SOCK_CLOEXEC,0,a)==0);
    assert(socketpair(AF_UNIX,SOCK_STREAM|SOCK_CLOEXEC,0,b)==0);
    assert(!setsockopt(a[1],SOL_SOCKET,SO_SNDBUF,&size,sizeof(size)));
    se_cell queue[2]={0};
    se_cell *slot=&queue[1];
    assert(se_publish(slot,1,a[1],b[1]));
    struct epoll_event from={.events=EPOLLIN,.data.u64=2},to={.events=EPOLLIN,.data.u64=3};
    assert(!epoll_ctl(ep,EPOLL_CTL_ADD,a[1],&from));
    assert(!epoll_ctl(ep,EPOLL_CTL_ADD,b[1],&to));
    for(unsigned int i=0;i<sizeof(reverse);i++)reverse[i]=(unsigned char)(i*83U);
    pthread_t tid;
    assert(!pthread_create(&tid,NULL,reverse_after_fin,&b[0]));
    assert(!shutdown(a[0],SHUT_WR));
    se_result r=se_pump(ep,queue,2,data,sizeof(data));
    assert(r.code==SE_SHORT && r.key==3 && r.count==(int)sizeof(reverse));
    assert(slot->half==1 && r.sent>0 && r.sent<r.count);
    assert(recv(a[0],head,sizeof(head),0)==r.sent && !memcmp(head,reverse,r.sent));
    assert(!memcmp(data+r.sent,reverse+r.sent,(size_t)(r.count-r.sent)));
    assert(!pthread_join(tid,NULL));
    // The old read interest must be gone before the reverse queue
    // can install a writable event on the half-closed socket.
    from.events=EPOLLOUT;
    assert(!epoll_ctl(ep,EPOLL_CTL_ADD,a[1],&from));
    assert(!close(ep));
    for(int i=0;i<2;++i){assert(!close(a[i]));assert(!close(b[i]));}
}
int main(void){
    alarm(25); test_consumer(); half_short();
    se_cell cells[4]={0};
    unsigned char buf[10];
    se_result broken=se_pump(-1,cells,4,buf,sizeof(buf));
    assert(broken.code==SE_WAIT && broken.failure==EBADF);
    for(int k=0;k<6;k++)for(int dir=0;dir<=1;dir++)for(int seed=1;seed<=80;seed++)
        run(dir,k,seed);
    puts("HALF OK reverse short write, 200000 publications, 960 socket pairs plus invalid epoll fd");
    return 0;
}
