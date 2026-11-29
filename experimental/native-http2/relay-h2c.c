/* Native TLS 1.3 relay to an HTTP/2 cleartext backend. */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>
#include <openssl/err.h>
#include <openssl/ssl.h>

#ifndef DOWNSTREAM_CAPACITY
#define DOWNSTREAM_CAPACITY 65536
#endif

enum { upstream_capacity=16384, connection_limit=128, stall_ms=30000, read_budget=4, tls_write_quantum=32768 };
_Static_assert(DOWNSTREAM_CAPACITY >= 16384 && DOWNSTREAM_CAPACITY <= 65536,
               "unsupported downstream capacity");

enum { h2_frame_header=9, h2_data_piece=8192, h2_shape_headroom=128 };

struct h2_data_shape {
    unsigned char header[h2_frame_header];
    unsigned header_used, input_left, piece_left, max_frame;
    bool split;
};

static unsigned h2_min(unsigned a, unsigned b) {
    return a<b ? a : b;
}

enum { h2_default_max_frame=16384, h2_wire_max_frame=16777215, h2_setting_bytes=6 };
static const unsigned char h2_client_magic[]="PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n";

struct h2_peer_frame_limit {
    unsigned magic_used, header_used, setting_used, remaining, announced, pending;
    unsigned char header[h2_frame_header], setting[h2_setting_bytes];
    bool initial_seen, settings, disabled;
};

static void h2_observe_peer_frames(struct h2_peer_frame_limit *peer,
                                   const unsigned char *data, unsigned length) {
    const unsigned magic_len=sizeof(h2_client_magic)-1;
    if (peer->disabled) return;
    while (length && peer->magic_used<magic_len) {
        if (*data++!=h2_client_magic[peer->magic_used++]) goto disable;
        --length;
    }
    while (length) {
        if (peer->remaining==0) {
            unsigned n=h2_min(h2_frame_header-peer->header_used,length);
            memcpy(peer->header+peer->header_used,data,n);
            peer->header_used+=n;
            data+=n;
            length-=n;
            if (peer->header_used!=h2_frame_header) return;
            peer->header_used=0;
            const unsigned char *head=peer->header;
            peer->remaining=((unsigned)head[0]<<16)|((unsigned)head[1]<<8)|head[2];
            peer->settings=head[3]==4 && head[4]==0;
            if (!peer->initial_seen && !peer->settings) goto disable;
            if (head[3]==4 && (head[5] || head[6] || head[7] || head[8] ||
                (head[4]!=0 && (head[4]!=1 || peer->remaining!=0)))) goto disable;
            if (peer->settings) {
                if (peer->remaining>h2_default_max_frame || peer->remaining%h2_setting_bytes) goto disable;
                peer->pending=peer->announced;
                peer->setting_used=0;
                if (peer->remaining==0) peer->initial_seen=true;
            }
            if (!peer->remaining) continue;
        }

        unsigned n=h2_min(peer->remaining,length);
        if (peer->settings) {
            unsigned pos=0;
            while (pos<n) {
                unsigned take=h2_min(n-pos,h2_setting_bytes-peer->setting_used);
                memcpy(peer->setting+peer->setting_used,data+pos,take);
                peer->setting_used+=take;
                pos+=take;
                if (peer->setting_used!=h2_setting_bytes) continue;
                peer->setting_used=0;
                const unsigned char *s=peer->setting;
                unsigned id=((unsigned)s[0]<<8)|s[1];
                uint32_t value=((uint32_t)s[2]<<24)|((uint32_t)s[3]<<16)|((uint32_t)s[4]<<8)|s[5];
                if ((id==2 && value>1) || (id==4 && value>0x7fffffff)) goto disable;
                if (id==5) {
                    if (value<h2_default_max_frame || value>h2_wire_max_frame) goto disable;
                    peer->pending=value;
                }
            }
        }
        data+=n;
        length-=n;
        peer->remaining-=n;
        if (!peer->remaining && peer->settings) {
            peer->announced=peer->pending;
            peer->initial_seen=true;
        }
    }
    return;

disable:
    peer->disabled=true;
    peer->announced=0;
}

/* With no output, advance the same parser and measure the transformed size. */
static int h2_shape_walk(struct h2_data_shape *state, const unsigned char *src,
                         unsigned length, unsigned char *dst, unsigned *copied) {
    const unsigned char *end=src+length;
    unsigned out=0;
    while (src<end) {
        if (state->input_left==0) {
            unsigned n=h2_min(h2_frame_header-state->header_used,(unsigned)(end-src));
            memcpy(state->header+state->header_used,src,n);
            state->header_used+=n;
            src+=n;
            if (state->header_used!=h2_frame_header) break;

            const unsigned char *h=state->header;
            state->input_left=((unsigned)h[0]<<16)|((unsigned)h[1]<<8)|h[2];
            state->split=h[3]==0 && (h[4]&0xfe)==0 &&
                ((h[5]&0x7f) || h[6] || h[7] || h[8]) && !(h[5]&0x80) &&
                state->input_left>h2_data_piece && state->input_left<=(state->max_frame ? state->max_frame : 16384);
        }

        if (state->piece_left==0) {
            state->piece_left=state->input_left;
            bool more=state->split && state->piece_left>h2_data_piece;
            if (more) state->piece_left=h2_data_piece;
            if (dst) {
                unsigned char *header=dst+out;
                if (src-header<h2_frame_header) return -1;
                memcpy(header,state->header,h2_frame_header);
                if (state->split) {
                    header[0]=0;
                    header[1]=(unsigned char)(state->piece_left>>8);
                    header[2]=(unsigned char)state->piece_left;
                    if (more) header[4]&=(unsigned char)~1U;
                }
            }
            out+=h2_frame_header;
            if (state->input_left==0) {
                state->header_used=0;
                continue;
            }
        }

        unsigned n=h2_min(state->piece_left,(unsigned)(end-src));
        if (dst && n && dst+out!=src) {
            if (dst+out>src) return -1;
            memmove(dst+out,src,n);
            if (copied) *copied+=n;
        }
        out+=n;
        src+=n;
        state->input_left-=n;
        state->piece_left-=n;
        if (state->input_left==0) state->header_used=0;
    }
    return (int)out;
}

/* End the output at the last emitted input byte. This leaves the payload
 * after the final inserted header in place. Incomplete frame headers remain
 * in the parser state for the next read. */
static int h2_shape_data(struct h2_data_shape *state, unsigned char *buffer,
                         unsigned length, unsigned *offset, unsigned *copied) {
    if (state->piece_left>=length && length) {
        state->input_left-=length;
        state->piece_left-=length;
        if (state->input_left==0) state->header_used=0;
        *offset=h2_shape_headroom;
        return (int)length;
    }

    unsigned char *input=buffer+h2_shape_headroom;
    struct h2_data_shape after=*state;
    int planned=h2_shape_walk(&after,input,length,NULL,NULL);
    if (planned<=0) {
        *state=after;
        *offset=h2_shape_headroom;
        return planned;
    }

    unsigned held=after.input_left==0 ? after.header_used : 0;
    unsigned out_end=h2_shape_headroom+length-held;
    if ((unsigned)planned>out_end) return -1;
    *offset=out_end-(unsigned)planned;
    int output=h2_shape_walk(state,input,length,buffer+*offset,copied);
    return output==planned ? output : -1;
}

enum { h2_split_iov_count=10, downstream_prefetch_capacity=16384 };

static unsigned h2_split_read_plan(const struct h2_data_shape *state,unsigned char *dst,
                                   size_t capacity,struct iovec *iov) {
    unsigned remaining=state->input_left, piece=state->piece_left, count=0;
    size_t used=0;
    while (remaining && used<capacity && count<h2_split_iov_count) {
        if (!piece) {
            if (capacity-used<=h2_frame_header) break;
            piece=h2_min(remaining,h2_data_piece);
            used+=h2_frame_header;
        }
        unsigned n=h2_min(piece,(unsigned)(capacity-used));
        iov[count++]=(struct iovec){ .iov_base=dst+used, .iov_len=n };
        used+=n;
        remaining-=n;
        piece-=n;
    }
    return count;
}

/* The kernel writes directly into the payload spans. Emit frame headers only
 * for spans that received data, including the last, short span. */
static int h2_split_read_finish(struct h2_data_shape *state,unsigned char *dst,
                                const struct iovec *iov,unsigned count,unsigned received) {
    size_t length=0;
    for (unsigned i=0;i<count && received;i++) {
        unsigned char *payload=iov[i].iov_base;
        if (!state->piece_left) {
            unsigned piece=h2_min(state->input_left,h2_data_piece);
            unsigned char *header=payload-h2_frame_header;
            memcpy(header,state->header,h2_frame_header);
            header[0]=0;
            header[1]=(unsigned char)(piece>>8);
            header[2]=(unsigned char)piece;
            if (state->input_left>piece) header[4]&=(unsigned char)~1U;
            state->piece_left=piece;
        }
        unsigned n=h2_min(received,(unsigned)iov[i].iov_len);
        if (n>state->piece_left || n>state->input_left) return -1;
        state->piece_left-=n;
        state->input_left-=n;
        received-=n;
        length=(size_t)(payload-dst)+n;
    }
    if (state->input_left==0) state->header_used=0;
    return received ? -1 : (int)length;
}

struct relay;
struct endpoint {
    struct relay *link;
    int fd;
    uint32_t interest;
};

struct server {
    int epoll_fd;
    SSL_CTX *tls;
    struct sockaddr_storage origin;
    socklen_t origin_length;
    struct relay *connections, *retired;
    struct relay *read_head, **read_tail;
    unsigned read_count;
    uint64_t now;
    unsigned active;
    bool stopping;
};

struct relay {
    struct server *server;
    struct relay *next, **prev;
    struct relay *read_next, **read_prev;
    struct endpoint front, back;
    SSL *tls;
    size_t upstream_at, upstream_length, downstream_at, downstream_length;
    size_t prefetched_at, prefetched_length;
    uint64_t connect_deadline, upstream_deadline, downstream_deadline;
    uint32_t handshake_need, read_need, write_need;
    bool handshake_complete, backend_connected, front_eof, back_eof, back_shutdown;
    bool closed, origin_ready;
    unsigned char upstream[upstream_capacity];
    struct h2_data_shape data_shape;
    struct h2_peer_frame_limit peer_frame_limit;
    unsigned char downstream[DOWNSTREAM_CAPACITY+downstream_prefetch_capacity];
};

static uint64_t monotonic_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now)) abort();
    return (uint64_t)now.tv_sec*1000 + (uint64_t)now.tv_nsec/1000000;
}

static int set_interest(struct endpoint *peer, uint32_t mask) {
    if (mask==peer->interest) return 0;
    int epoll_fd=peer->link->server->epoll_fd;
    int operation=mask ? (peer->interest ? EPOLL_CTL_MOD : EPOLL_CTL_ADD) : EPOLL_CTL_DEL;
    struct epoll_event event={.events=mask,.data.ptr=peer};
    if (epoll_ctl(epoll_fd,operation,peer->fd,&event)) return -1;
    peer->interest=mask;
    return 0;
}

static void unlink_origin_read(struct relay *link) {
    if (!link->read_prev) return;
    struct server *server=link->server;
    *link->read_prev=link->read_next;
    if (link->read_next) link->read_next->read_prev=link->read_prev;
    else server->read_tail=link->read_prev;
    link->read_prev=NULL;
    link->read_next=NULL;
    server->read_count--;
}

static void update_origin_queue(struct relay *link) {
    struct server *server=link->server;
    bool other_origin_ready=server->read_count>(unsigned)(link->read_prev!=NULL);
    bool defer_prefetch=link->downstream_length &&
        (other_origin_ready || link->prefetched_length || link->write_need!=EPOLLOUT);
    if (!link->backend_connected || !link->origin_ready || link->back_eof || defer_prefetch ||
        (link->read_need==EPOLLOUT && !link->front_eof)) {
        unlink_origin_read(link);
        return;
    }
    if (link->read_prev) return;
    *server->read_tail=link;
    link->read_prev=server->read_tail;
    server->read_tail=&link->read_next;
    server->read_count++;
}

static void close_relay(struct relay *link) {
    unlink_origin_read(link);
    struct server *server=link->server;
    *link->prev=link->next;
    if (link->next) link->next->prev=link->prev;
    set_interest(&link->front,0);
    set_interest(&link->back,0);
    SSL_free(link->tls);
    if (link->front.fd>=0) close(link->front.fd);
    if (link->back.fd>=0) close(link->back.fd);
    link->closed=true;
    /* The other endpoint may still be in this epoll_wait batch. */
    link->next=server->retired;
    server->retired=link;
    server->active--;
}

static void free_retired(struct server *server) {
    while (server->retired) {
        struct relay *link=server->retired;
        server->retired=link->next;
        free(link);
    }
}

static int update_interest(struct relay *link) {
    uint32_t front=0, back=0;
    if (!link->handshake_complete) {
        front=link->handshake_need;
    } else if (!link->backend_connected) {
        back=EPOLLOUT;
    } else {
        if (!link->front_eof && !link->upstream_length) front|=link->read_need;
        if (link->downstream_length) front|=link->write_need;
        /* Keep the backend registered across TLS backpressure. An edge can
         * arrive while TLS is blocked; origin_ready remembers it until EAGAIN. */
        if (!link->back_eof) back|=EPOLLIN|EPOLLET;
        if (link->upstream_length) back|=EPOLLOUT;
    }
    if (set_interest(&link->front,front) || set_interest(&link->back,back)) return -1;
    update_origin_queue(link);
    return 0;
}

/* Returns 0 after changing to the precise direction needed for a retry. */
static int tls_wait(SSL *tls, int result, uint32_t *interest) {
    switch (SSL_get_error(tls,result)) {
    case SSL_ERROR_WANT_READ:
        *interest=EPOLLIN;
        return 0;
    case SSL_ERROR_WANT_WRITE:
        *interest=EPOLLOUT;
        return 0;
    case SSL_ERROR_ZERO_RETURN:
        return 1;
    default:
        return -1;
    }
}

static int connect_origin(struct relay *link) {
    const unsigned char *protocol;
    unsigned length;
    SSL_get0_alpn_selected(link->tls,&protocol,&length);
    if (length!=2 || memcmp(protocol,"h2",2)) return -1;
    struct server *server=link->server;
    int family=server->origin.ss_family;
    int fd=socket(family,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0);
    if (fd<0) return -1;
    link->back.fd=fd;
    if (family==AF_INET) {
        int one=1;
        if (setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof(one))) return -1;
    }
    int result=connect(fd,(const struct sockaddr *)&server->origin,server->origin_length);
    if (result && errno!=EINPROGRESS) return -1;
    link->backend_connected=result==0;
    return 0;
}

static int write_origin(struct relay *link) {
    /* EPOLLOUT may remain set after a short write, so drain to EAGAIN. */
    while (link->upstream_length) {
        ssize_t sent=send(link->back.fd,link->upstream+link->upstream_at,
                          link->upstream_length,MSG_NOSIGNAL);
        if (sent<0 && errno==EINTR) continue;
        if (sent<0) return (errno==EAGAIN || errno==EWOULDBLOCK) ? 0 : -1;
        if (sent==0) return -1;
        link->upstream_length-=(size_t)sent;
        link->upstream_at+=(size_t)sent;
        link->upstream_deadline=link->server->now+stall_ms;
    }
    return 0;
}

static int read_front(struct relay *link) {
    ERR_clear_error();
    int received=SSL_read(link->tls,link->upstream,sizeof(link->upstream));
    if (received<=0) {
        int status=tls_wait(link->tls,received,&link->read_need);
        if (status==1) {
            link->front_eof=true;
            return 0;
        }
        return status;
    }
    link->read_need=EPOLLIN;
    link->upstream_at=0;
    h2_observe_peer_frames(&link->peer_frame_limit,link->upstream,(unsigned)received);
    link->data_shape.max_frame=link->peer_frame_limit.announced;
    link->upstream_length=(size_t)received;
    link->upstream_deadline=link->server->now+stall_ms;
    return write_origin(link);
}

static int write_front(struct relay *link) {
    /* Complete one 32 KiB or smaller write before revisiting epoll.
     * Start one more write when there is no competing origin read. */
    for (unsigned write=0;write<2;write++) {
        /* Keep the buffer and length unchanged across WANT_READ/WANT_WRITE. */
        ERR_clear_error();
        size_t length=link->downstream_length;
        if (length>tls_write_quantum) length=tls_write_quantum;
        int sent=SSL_write(link->tls,link->downstream+link->downstream_at,(int)length);
        if (sent<=0) return tls_wait(link->tls,sent,&link->write_need)==0 ? 0 : -1;
        link->write_need=EPOLLOUT;
        link->downstream_length-=(size_t)sent;
        if (!link->downstream_length && link->prefetched_length) {
            link->downstream_at=link->prefetched_at;
            link->downstream_length=link->prefetched_length;
            link->prefetched_length=0;
        } else {
            link->downstream_at+=(size_t)sent;
        }
        link->downstream_deadline=link->server->now+stall_ms;
        if (!link->downstream_length || link->server->read_head) break;
    }
    return 0;
}

static int read_origin(struct relay *link) {
    /* A pending SSL_write owns its current span until the retry succeeds.
     * The second region can hold one small, already shaped response span. */
    bool prefetch=link->downstream_length!=0;
    size_t region=prefetch && link->downstream_at<DOWNSTREAM_CAPACITY ? DOWNSTREAM_CAPACITY : 0;
    size_t capacity=prefetch ? downstream_prefetch_capacity : DOWNSTREAM_CAPACITY;
    unsigned char *buffer=link->downstream+region;
    struct h2_data_shape *shape=&link->data_shape;
    struct iovec pieces[h2_split_iov_count];
    unsigned count=0;
    if (shape->split && shape->input_left)
        count=h2_split_read_plan(shape,buffer,capacity,pieces);
    ssize_t received;
    do {
        if (count) received=readv(link->back.fd,pieces,(int)count);
        else received=recv(link->back.fd,buffer+h2_shape_headroom,capacity-h2_shape_headroom,0);
    }
    while (received<0 && errno==EINTR);
    if (received<0) {
        if (errno!=EAGAIN && errno!=EWOULDBLOCK) return -1;
        link->origin_ready=false;
        return 0;
    }
    if (received==0) {
        link->origin_ready=false;
        link->back_eof=true;
        return 0;
    }
    unsigned offset=0;
    int shaped=count ? h2_split_read_finish(shape,buffer,pieces,count,(unsigned)received) :
        h2_shape_data(shape,buffer,(unsigned)received,&offset,NULL);
    if (shaped<0) return -1;
    if (shaped==0) return 0;
    if (prefetch) {
        link->prefetched_at=region+offset;
        link->prefetched_length=(size_t)shaped;
        return 0;
    }
    link->downstream_at=offset;
    link->downstream_length=(size_t)shaped;
    link->downstream_deadline=link->server->now+stall_ms;
    return link->read_need==EPOLLOUT && !link->front_eof ? 0 : write_front(link);
}

static int finish_and_watch(struct relay *link) {
    if (link->back_eof && !link->downstream_length) return -1;
    if (link->front_eof && !link->upstream_length && !link->back_shutdown) {
        if (shutdown(link->back.fd,SHUT_WR) && errno!=ENOTCONN) return -1;
        link->back_shutdown=true;
    }
    return update_interest(link);
}

static int on_front(struct relay *link, uint32_t events) {
    if (!link->handshake_complete) {
        ERR_clear_error();
        int result=SSL_do_handshake(link->tls);
        if (result!=1) {
            if (tls_wait(link->tls,result,&link->handshake_need)!=0) return -1;
            return update_interest(link);
        }
        link->handshake_complete=true;
        if (connect_origin(link)) return -1;
        if (link->backend_connected && SSL_pending(link->tls)>0 && read_front(link)) return -1;
        return update_interest(link);
    }
    if (!link->backend_connected) return 0;
    bool tried_read=false;
    if (!link->front_eof && !link->upstream_length && link->read_need==EPOLLOUT && (events&EPOLLOUT)) {
        if (read_front(link)) return -1;
        tried_read=true;
    }
    if (link->downstream_length && (events&link->write_need) &&
        (link->read_need!=EPOLLOUT || link->front_eof)) {
        if (write_front(link)) return -1;
    }
    if (!tried_read && !link->front_eof && !link->upstream_length &&
        link->write_need!=EPOLLIN && ((events&link->read_need) || SSL_pending(link->tls)>0)) {
        if (read_front(link)) return -1;
    }
    return finish_and_watch(link);
}

static int on_back(struct relay *link, uint32_t events) {
    if (!link->backend_connected) {
        int error=0;
        socklen_t length=sizeof(error);
        if (getsockopt(link->back.fd,SOL_SOCKET,SO_ERROR,&error,&length) || error) return -1;
        link->backend_connected=true;
    }
    if (link->upstream_length && (events&EPOLLOUT) && write_origin(link)) return -1;
    if (!link->front_eof && !link->upstream_length && link->read_need==EPOLLIN &&
        link->write_need!=EPOLLIN && SSL_pending(link->tls)>0 && read_front(link)) return -1;
    if (events&EPOLLIN) link->origin_ready=true;
    return finish_and_watch(link);
}

static void accept_peer(struct server *server, int fd) {
    int flags=fcntl(fd,F_GETFL,0);
    int one=1;
    if (server->active>=connection_limit || flags<0 ||
        (!(flags&O_NONBLOCK) && fcntl(fd,F_SETFL,flags|O_NONBLOCK)) ||
        setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&one,sizeof(one))) {
        close(fd);
        return;
    }
    struct relay *link=calloc(1,sizeof(*link));
    if (!link) {
        close(fd);
        return;
    }
    /* Bound bytes awaiting transmission without disabling TCP send-buffer
     * autotuning. Linux can exceed the low-water mark by a write fragment. */
    unsigned int notsent_lowat=32U*1024U;
    if (setsockopt(fd,IPPROTO_TCP,TCP_NOTSENT_LOWAT,&notsent_lowat,sizeof(notsent_lowat))) {
        free(link);
        close(fd);
        return;
    }
    link->server=server;
    link->front=(struct endpoint){.link=link,.fd=fd};
    link->back=(struct endpoint){.link=link,.fd=-1};
    link->next=server->connections;
    link->prev=&server->connections;
    if (link->next) link->next->prev=&link->next;
    server->connections=link;
    server->active++;
    link->tls=SSL_new(server->tls);
    if (!link->tls || SSL_set_fd(link->tls,fd)!=1) {
        close_relay(link);
        return;
    }
    SSL_set_accept_state(link->tls);
    link->connect_deadline=server->now+stall_ms;
    link->handshake_need=EPOLLIN;
    link->read_need=EPOLLIN;
    link->write_need=EPOLLOUT;
    if (update_interest(link)) close_relay(link);
}

static void receive_peer(int fd,struct server *server) {
    char command;
    struct iovec byte={.iov_base=&command,.iov_len=1};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } rights;
    struct msghdr message={.msg_iov=&byte,.msg_iovlen=1,.msg_control=rights.bytes,
        .msg_controllen=sizeof(rights.bytes)};
    ssize_t size;
    do { size=recvmsg(fd,&message,MSG_DONTWAIT|MSG_TRUNC|MSG_CMSG_CLOEXEC); }
    while (size<0 && errno==EINTR);
    if (size<0 && (errno==EAGAIN || errno==EWOULDBLOCK)) return;
    if (size<=0) {
        server->stopping=true;
        return;
    }
    struct cmsghdr *header=CMSG_FIRSTHDR(&message);
    if (!header || header->cmsg_level!=SOL_SOCKET || header->cmsg_type!=SCM_RIGHTS ||
        header->cmsg_len<CMSG_LEN(sizeof(int))) return;
    size_t count=(header->cmsg_len-CMSG_LEN(0))/sizeof(int);
    for (size_t i=0;i<count;i++) {
        int peer;
        memcpy(&peer,CMSG_DATA(header)+i*sizeof(int),sizeof(peer));
        if (size==1 && command=='F' && count==1 && !(message.msg_flags&MSG_CTRUNC))
            accept_peer(server,peer);
        else close(peer);
    }
}

static int select_h2(SSL *ssl, const unsigned char **selected, unsigned char *outlen,
                     const unsigned char *offers, unsigned int len, void *arg) {
    (void)ssl;
    (void)arg;
    static const unsigned char h2[]={2,'h','2'};
    unsigned char *match;
    if (SSL_select_next_proto(&match,outlen,h2,sizeof(h2),offers,len)!=OPENSSL_NPN_NEGOTIATED)
        return SSL_TLSEXT_ERR_ALERT_FATAL;
    *selected=match;
    return SSL_TLSEXT_ERR_OK;
}

static int number(const char *text, int maximum) {
    char *end;
    long value=strtol(text,&end,10);
    return *text && !*end && value>=1 && value<=maximum ? (int)value : -1;
}

static int configure_origin(struct server *server, const char *host, const char *address) {
    if (!strncmp(address,"unix:",5)) {
        const char *path=address+5;
        struct sockaddr_un local={.sun_family=AF_UNIX};
        size_t length=strlen(path);
        if (path[0]!='/' || length>=sizeof(local.sun_path)) return -1;
        memcpy(local.sun_path,path,length+1);
        memcpy(&server->origin,&local,sizeof(local));
        server->origin_length=sizeof(local);
        return 0;
    }
    int port=number(address,65535);
    struct sockaddr_in loopback={.sin_family=AF_INET};
    if (port<1 || inet_pton(AF_INET,host,&loopback.sin_addr)!=1 ||
        ntohl(loopback.sin_addr.s_addr)>>24!=127) return -1;
    loopback.sin_port=htons((unsigned short)port);
    memcpy(&server->origin,&loopback,sizeof(loopback));
    server->origin_length=sizeof(loopback);
    return 0;
}

static void expire_relays(struct server *server) {
    struct relay *link=server->connections;
    while (link) {
        struct relay *next=link->next;
        if ((!link->backend_connected && server->now>=link->connect_deadline) ||
            (link->upstream_length && server->now>=link->upstream_deadline) ||
            (link->downstream_length && server->now>=link->downstream_deadline)) {
            close_relay(link);
        }
        link=next;
    }
}

static int relay_loop(struct server *server,int control) {
    server->read_tail=&server->read_head;
    struct epoll_event supervisor_event={.events=EPOLLIN,.data.ptr=NULL};
    if (epoll_ctl(server->epoll_fd,EPOLL_CTL_ADD,control,&supervisor_event) ||
        send(control,"R",1,MSG_NOSIGNAL)!=1) return -1;
    server->now=monotonic_ms();
    uint64_t scan_deadline=server->now+1000;
    while (!server->stopping) {
        struct epoll_event ready[64];
        int count=epoll_wait(server->epoll_fd,ready,64,server->read_head ? 0 : 1000);
        if (count<0) {
            if (errno==EINTR) continue;
            return -1;
        }
        server->now=monotonic_ms();
        for (int i=0;i<count;i++) {
            struct endpoint *peer=ready[i].data.ptr;
            if (!peer) {
                receive_peer(control,server);
                if (server->stopping) break;
                continue;
            }
            struct relay *link=peer->link;
            if (link->closed || !peer->interest) continue;
            uint32_t events=ready[i].events;
            if (events&EPOLLERR) {
                close_relay(link);
                continue;
            }
            if (events&EPOLLHUP) events|=peer->interest;
            events&=peer->interest;
            if (!events) continue;
            int result=peer==&link->front ? on_front(link,events) : on_back(link,events);
            if (result) close_relay(link);
        }
        /* Pop one backend at a time, then put it at the end if it can keep
         * reading. Bound this round so frontend events are polled again. */
        unsigned budget=server->read_count*2;
        if (budget>read_budget) budget=read_budget;
        for (unsigned i=0;!server->stopping && i<budget && server->read_head;i++) {
            struct relay *link=server->read_head;
            unlink_origin_read(link);
            /* A ready origin can arrive after this link queued a prefetch.
             * Leave origin_ready set and retry when the active TLS write
             * makes progress. A blocked link keeps its frontend interest. */
            if (link->downstream_length && server->read_head) continue;
            if (read_origin(link) || finish_and_watch(link)) close_relay(link);
        }
        if (server->now>=scan_deadline) {
            expire_relays(server);
            scan_deadline=server->now+1000;
        }
        free_retired(server);
    }
    return 0;
}

int main(int argc,char **argv) {
    if (argc!=9 || strcmp(argv[1],"--tls-fd") || strcmp(argv[7],"--control-fd")) {
        fprintf(stderr,"usage: %s --tls-fd FD ORIGIN_IP ORIGIN_PORT_OR_UNIX_SOCKET CERT KEY --control-fd FD\n",argv[0]);
        return 2;
    }
    int listener=number(argv[2],INT_MAX);
    int control=number(argv[8],INT_MAX);
    struct server server={0};
    if (listener<3 || control<3 || listener==control || configure_origin(&server,argv[3],argv[4])) return 2;
    close(listener);
    signal(SIGPIPE,SIG_IGN);
    server.epoll_fd=epoll_create1(EPOLL_CLOEXEC);
    server.tls=SSL_CTX_new(TLS_server_method());
    if (server.epoll_fd<0 || !server.tls ||
        !SSL_CTX_set_min_proto_version(server.tls,TLS1_3_VERSION) ||
        !SSL_CTX_set_max_proto_version(server.tls,TLS1_3_VERSION) ||
        SSL_CTX_use_certificate_chain_file(server.tls,argv[5])!=1 ||
        SSL_CTX_use_PrivateKey_file(server.tls,argv[6],SSL_FILETYPE_PEM)!=1 ||
        SSL_CTX_check_private_key(server.tls)!=1) return 1;
    SSL_CTX_set_alpn_select_cb(server.tls,select_h2,NULL);
    SSL_CTX_set_num_tickets(server.tls,0);
    int status=relay_loop(&server,control);
    while (server.connections) close_relay(server.connections);
    free_retired(&server);
    SSL_CTX_free(server.tls);
    close(server.epoll_fd);
    close(control);
    return status<0 ? 1 : 0;
}
