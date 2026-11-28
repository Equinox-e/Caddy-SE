#define _GNU_SOURCE
#include <openssl/bio.h>
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static volatile sig_atomic_t interrupted;
static void interrupt_read(int sig) { (void)sig; interrupted=1; }
static void nonblocking(int fd) { int f=fcntl(fd,F_GETFL);assert(f>=0);assert(fcntl(fd,F_SETFL,f|O_NONBLOCK)==0); }
static void tcp_pair(int pair[2]) {
    int listener=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0);assert(listener>=0);
    struct sockaddr_in address={.sin_family=AF_INET,.sin_addr={.s_addr=htonl(INADDR_LOOPBACK)}};
    assert(bind(listener,(struct sockaddr *)&address,sizeof(address))==0);
    socklen_t length=sizeof(address);assert(getsockname(listener,(struct sockaddr *)&address,&length)==0);
    assert(listen(listener,1)==0);
    pair[1]=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0);assert(pair[1]>=0);
    assert(connect(pair[1],(struct sockaddr *)&address,sizeof(address))==0);
    pair[0]=accept4(listener,NULL,NULL,SOCK_CLOEXEC);assert(pair[0]>=0);close(listener);
}
static void wait_for(int fd,short events) { struct pollfd p={.fd=fd,.events=events};assert(poll(&p,1,2000)==1); }
int main(int argc,char **argv) {
    assert(argc==2);
    int expect_reset=!strcmp(argv[1],"reset");
    signal(SIGPIPE,SIG_IGN);
    int pair[2];tcp_pair(pair);nonblocking(pair[0]);
    BIO *bio=BIO_new_socket(pair[0],BIO_NOCLOSE);assert(bio);
    char bytes[16384];memset(bytes,0x5a,sizeof(bytes));
    int n=BIO_read(bio,bytes,sizeof(bytes));assert(n<0 && (errno==EAGAIN || errno==EWOULDBLOCK));
    assert(BIO_should_retry(bio) && BIO_should_read(bio));
    assert(send(pair[1],"bio-state",9,0)==9);wait_for(pair[0],POLLIN);
    n=BIO_read(bio,bytes,sizeof(bytes));assert(n==9 && !memcmp(bytes,"bio-state",9) && !BIO_should_retry(bio));
    memset(bytes,0x5a,sizeof(bytes));
    int buffer=16384;assert(setsockopt(pair[0],SOL_SOCKET,SO_SNDBUF,&buffer,sizeof(buffer))==0);
    size_t written=0;int blocked=0;
    for(unsigned i=0;i<4096;i++) {
        n=BIO_write(bio,bytes,sizeof(bytes));
        if(n>0){written+=(size_t)n;assert(!BIO_should_retry(bio));continue;}
        assert(n<0 && (errno==EAGAIN || errno==EWOULDBLOCK));
        assert(BIO_should_retry(bio) && BIO_should_write(bio));blocked=1;break;
    }
    assert(blocked && written>0);nonblocking(pair[1]);
    size_t received=0;
    while(received<written) {
        ssize_t r=recv(pair[1],bytes,sizeof(bytes),0);
        if(r<0){assert(errno==EAGAIN || errno==EWOULDBLOCK);wait_for(pair[1],POLLIN);continue;}
        assert(r>0);for(ssize_t j=0;j<r;j++)assert((unsigned char)bytes[j]==0x5a);
        received+=(size_t)r;
    }
    assert(received==written);wait_for(pair[0],POLLOUT);
    assert(BIO_write(bio,"after",5)==5 && !BIO_should_retry(bio));wait_for(pair[1],POLLIN);
    assert(recv(pair[1],bytes,sizeof(bytes),0)==5 && !memcmp(bytes,"after",5));
    assert(shutdown(pair[1],SHUT_WR)==0);wait_for(pair[0],POLLIN);
    assert(BIO_read(bio,bytes,sizeof(bytes))==0 && !BIO_should_retry(bio));
    BIO_free(bio);close(pair[0]);close(pair[1]);

    tcp_pair(pair);bio=BIO_new_socket(pair[0],BIO_NOCLOSE);assert(bio);
    struct sigaction action={0},previous;action.sa_handler=interrupt_read;sigemptyset(&action.sa_mask);
    assert(sigaction(SIGALRM,&action,&previous)==0);ualarm(20000,0);
    n=BIO_read(bio,bytes,sizeof(bytes));
    assert(interrupted && n<0 && errno==EINTR && BIO_should_retry(bio) && BIO_should_read(bio));
    ualarm(0,0);assert(sigaction(SIGALRM,&previous,NULL)==0);
    BIO_free(bio);close(pair[0]);close(pair[1]);

    tcp_pair(pair);bio=BIO_new_socket(pair[0],BIO_NOCLOSE);assert(bio);
    struct linger reset={.l_onoff=1,.l_linger=0};
    assert(setsockopt(pair[1],SOL_SOCKET,SO_LINGER,&reset,sizeof(reset))==0);close(pair[1]);
    wait_for(pair[0],POLLIN|POLLERR);errno=0;
    n=BIO_read(bio,bytes,sizeof(bytes));int reset_errno=errno;
    assert(!BIO_should_retry(bio));
    if(expect_reset)assert(n<0 && reset_errno==ECONNRESET);else assert(n==0);
    BIO_free(bio);close(pair[0]);

    int closed=dup(STDOUT_FILENO);assert(closed>=0);close(closed);
    bio=BIO_new_socket(closed,BIO_NOCLOSE);assert(bio);
    assert(BIO_read(bio,bytes,sizeof(bytes))<0 && errno==EBADF && !BIO_should_retry(bio));BIO_free(bio);
    printf("{\"bio_real_io\":true,\"eagain_read_write\":true,\"eintr_read\":true,\"fin\":true,\"drained_bytes\":%zu,\"reset_return\":%d,\"reset_errno\":%d,\"reset_preserved\":%s,\"ebadf\":true}\n",written,n,reset_errno,expect_reset?"true":"false");
    return 0;
}
