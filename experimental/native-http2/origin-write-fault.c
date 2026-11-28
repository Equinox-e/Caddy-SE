#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

typedef ssize_t (*send_fn)(int,const void *,size_t,int);

ssize_t send(int fd,const void *buf,size_t len,int flags)
{
    static send_fn original;
    static unsigned calls;
    if (!original) {
        original=(send_fn)dlsym(RTLD_NEXT,"send");
        if (!original) abort();
    }
    bool match=len>6 && (flags & MSG_DONTWAIT) && (flags & MSG_NOSIGNAL) &&
               (!memcmp(buf,"GET /",5) || !memcmp(buf,"HEAD /",6));
    if (!match) return original(fd,buf,len,flags);
    /* Only intercept the first nonblocking write of a proxied request.
       The bufferevent fallback must still transmit the rest in order. */
    switch (++calls % 4) {
    case 1: {
        ssize_t sent=original(fd,buf,len/2,flags);
        if (sent>0 && (size_t)sent<len)
            dprintf(STDERR_FILENO,"origin_direct_test=partial\n");
        return sent;
    }
    case 2:
        dprintf(STDERR_FILENO,"origin_direct_test=eagain\n");
        errno=EAGAIN;
        return -1;
    case 3:
        dprintf(STDERR_FILENO,"origin_direct_test=eintr\n");
        errno=EINTR;
        return -1;
    default:
        return original(fd,buf,len,flags);
    }
}
