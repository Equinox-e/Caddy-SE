/* Actual listener adoption/address conversion, without starting an event loop. */
#define main native_server_main
#include "native-http-server.c"
#undef main
#include <assert.h>

static void listening_socket(int family) {
    int fd=socket(family,SOCK_STREAM,IPPROTO_TCP);assert(fd>=0);
    struct sockaddr_storage address={0};socklen_t size;
    if (family==AF_INET) {
        struct sockaddr_in *v4=(struct sockaddr_in *)&address;
        v4->sin_family=AF_INET;v4->sin_addr.s_addr=htonl(INADDR_LOOPBACK);size=sizeof(*v4);
    } else {
        struct sockaddr_in6 *v6=(struct sockaddr_in6 *)&address;
        v6->sin6_family=AF_INET6;v6->sin6_addr=in6addr_loopback;size=sizeof(*v6);
    }
    assert(bind(fd,(struct sockaddr *)&address,size)==0 && listen(fd,7)==0);
    struct sockaddr_storage before,after;socklen_t n=sizeof(before);
    memset(&before,0,sizeof(before));assert(getsockname(fd,(struct sockaddr *)&before,&n)==0);
    assert(adopt_listener(fd)==0 && (fcntl(fd,F_GETFD)&FD_CLOEXEC) && (fcntl(fd,F_GETFL)&O_NONBLOCK));
    socklen_t m=sizeof(after);memset(&after,0,sizeof(after));assert(getsockname(fd,(struct sockaddr *)&after,&m)==0);
    assert(n==m && !memcmp(&before,&after,n));close(fd);
}
int main(void) {
    const char *invalid[]={"","-1","+1"," 1","1 ","1x","2147483648","99999999999999999999999"};
    for (size_t i=0;i<sizeof(invalid)/sizeof(*invalid);++i) assert(descriptor(invalid[i])==-1);
    assert(descriptor("0")==0 && descriptor("2147483647")==INT_MAX);
    assert(adopt_listener(-1)<0);int fd=open("/dev/null",O_RDONLY);assert(fd>=0 && adopt_listener(fd)<0);close(fd);
    fd=socket(AF_INET,SOCK_DGRAM,0);assert(fd>=0 && adopt_listener(fd)<0);close(fd);
    fd=socket(AF_UNIX,SOCK_STREAM,0);assert(fd>=0 && adopt_listener(fd)<0);close(fd);
    fd=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);assert(fd>=0 && adopt_listener(fd)<0);close(fd);
    listening_socket(AF_INET);listening_socket(AF_INET6);
    struct sockaddr_storage address={0};char ip[INET6_ADDRSTRLEN];
    struct sockaddr_in *v4=(struct sockaddr_in *)&address;v4->sin_family=AF_INET;
    assert(inet_pton(AF_INET,"192.0.2.7",&v4->sin_addr)==1);
    assert(!client_address(&address,sizeof(*v4),ip,sizeof(ip)) && !strcmp(ip,"192.0.2.7"));
    assert(client_address(&address,sizeof(*v4)-1,ip,sizeof(ip))<0);
    memset(&address,0,sizeof(address));struct sockaddr_in6 *v6=(struct sockaddr_in6 *)&address;v6->sin6_family=AF_INET6;
    assert(inet_pton(AF_INET6,"2001:db8::7",&v6->sin6_addr)==1);
    assert(!client_address(&address,sizeof(*v6),ip,sizeof(ip)) && !strcmp(ip,"2001:db8::7"));
    assert(client_address(&address,sizeof(*v6),ip,2)<0);
    v6->sin6_scope_id=1;
    assert(inet_pton(AF_INET6,"fe80::7",&v6->sin6_addr)==1);
    assert(!client_address(&address,sizeof(*v6),ip,sizeof(ip)) && !strcmp(ip,"fe80::7"));
    v6->sin6_scope_id=UINT32_MAX;
    assert(!client_address(&address,sizeof(*v6),ip,sizeof(ip)) && !strcmp(ip,"fe80::7"));
    v6->sin6_scope_id=0;assert(inet_pton(AF_INET6,"::ffff:192.0.2.7",&v6->sin6_addr)==1);
    assert(!client_address(&address,sizeof(*v6),ip,sizeof(ip)) && !strcmp(ip,"192.0.2.7"));
    address.ss_family=AF_UNIX;assert(client_address(&address,sizeof(address),ip,sizeof(ip))<0);
    puts("PASS: strict descriptor parsing, TCP listener guards, IPv4/IPv6 identity/flags, mapped/scoped peer addresses");
    return 0;
}
