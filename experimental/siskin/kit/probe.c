#include <errno.h>
#include <stdint.h>
#include <sys/epoll.h>
#include <sys/socket.h>

// Only the owning Go loop writes this array, and only between pump
// invocations. Each slot contains an integer flow token and two fds.
// No Go pointer is stored here or kept across a return.
typedef struct {
    uint64_t id;
    int downstream;
    int upstream;
} se_cell;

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
static se_result se_pump(int ep, const se_cell *cells, size_t nslots,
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
            const se_cell *cell=&cells[id % nslots];
            // Descriptors use level-triggered polling. Any subsequent
            // untouched events remain ready on the next epoll_wait.
            if (id==0 || cell->id!=id || events[j].events!=EPOLLIN)
                return (se_result){.code=SE_SLOW,.key=key,.events=events[j].events};
            int src=key&1 ? cell->upstream : cell->downstream;
            int dst=key&1 ? cell->downstream : cell->upstream;
            ssize_t k;
            do { k=recv(src,buf,length,MSG_DONTWAIT); } while (k<0 && errno==EINTR);
            if (k<0 && errno==EAGAIN) continue;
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
    cells[id%512]=(se_cell){id,dir?out[1]:in[1],dir?in[1]:out[1]};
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
    se_result r=se_pump(ep,cells,512,scratch,sizeof(scratch));
    assert(r.key==key);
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
int main(void){
    alarm(20);
    se_cell cells[4]={0};
    unsigned char buf[10];
    se_result broken=se_pump(-1,cells,4,buf,sizeof(buf));
    assert(broken.code==SE_WAIT && broken.failure==EBADF);
    for(int k=0;k<6;k++)for(int dir=0;dir<=1;dir++)for(int seed=1;seed<=80;seed++)
        run(dir,k,seed);
    puts("PUMP OK 960 socket pairs plus invalid epoll fd");
    return 0;
}
