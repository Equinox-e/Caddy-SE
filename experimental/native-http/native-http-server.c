/* Experimental native HTTP/1.1 engine, not enabled by Caddy.
 * Single epoll loop, bounded buffers, explicit half-close and backpressure.
 * Build: python3 build.py (pinned generated parser plus native HTTP sources)
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <netinet/tcp.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <stddef.h>
#include <sys/stat.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <time.h>
#include "native-http.h"
#ifdef NATIVE_HTTP_TLS
#include <openssl/ssl.h>
#include <openssl/err.h>
#include <openssl/x509v3.h>
#include <sys/signalfd.h>
#endif

#ifdef NATIVE_HTTP_TLS
/* Build-time experiment: idle connections still release their I/O blocks.
 * Keep the per-event read budget independent of the chosen block size. */
#ifndef NATIVE_HTTP_TLS_BUFFER_SIZE
#define NATIVE_HTTP_TLS_BUFFER_SIZE 4096
#endif
#if NATIVE_HTTP_TLS_BUFFER_SIZE != 4096 && NATIVE_HTTP_TLS_BUFFER_SIZE != 16384 && NATIVE_HTTP_TLS_BUFFER_SIZE != 32768 && NATIVE_HTTP_TLS_BUFFER_SIZE != 65536
#error "TLS I/O buffers must be 4096, 16384, 32768 or 65536 bytes"
#endif
#define BUFFER_SIZE NATIVE_HTTP_TLS_BUFFER_SIZE
#else
#define BUFFER_SIZE 4096
#endif
#define READ_BUDGET 65536
#define REQUEST_QUEUE 128
#define EVENT_BATCH 256
#define MAX_PAIRS 16384
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
/* Keep at most 1 MiB of unused large-block payload per worker. */
#define BUFFER_CACHE_LIMIT 8
#else
#define BUFFER_CACHE_LIMIT 64
#endif
#define DRAIN_TIMEOUT_MS 30000
#define LOCAL_HEADER_SIZE 320
struct buffer_block {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    /* Cached blocks own no live bytes, so their link can reuse the payload.
     * Exact-page mappings let excess returned blocks leave RSS immediately
     * instead of remaining in a fragmented malloc arena after a burst. */
    union {
        unsigned char data[BUFFER_SIZE];
        struct buffer_block *next;
    };
#else
    unsigned char data[BUFFER_SIZE];
    struct buffer_block *next;
#endif
};
static struct buffer_block *buffer_cache;
static size_t buffer_cache_count;
static size_t buffer_cache_limit = BUFFER_CACHE_LIMIT;
/* A single event loop owns all buffers. Idle connections keep no I/O blocks;
 * blocked connections retain their own blocks until the bytes are consumed. */
static unsigned char *buffer_get(void) {
    struct buffer_block *b = buffer_cache;
    if (b) { buffer_cache = b->next; --buffer_cache_count; }
    else {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
        b = mmap(NULL,sizeof(*b),PROT_READ|PROT_WRITE,
                 MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
        if (b==MAP_FAILED) b=NULL;
#else
        b = malloc(sizeof(*b));
#endif
    }
    return b ? b->data : NULL;
}
static void buffer_release(struct buffer_block *b) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    if (munmap(b,sizeof(*b))<0) abort();
#else
    free(b);
#endif
}
static void buffer_put(unsigned char **bytes) {
    if (!*bytes) return;
    struct buffer_block *b = (struct buffer_block *)*bytes;
    *bytes = NULL;
    if (buffer_cache_count < buffer_cache_limit) {
        b->next = buffer_cache; buffer_cache = b; ++buffer_cache_count;
    } else buffer_release(b);
}
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#define POOLED_UPSTREAMS 1
struct upstream_ref;
#endif
struct pair;
struct endpoint {
    struct pair *pair;
    struct endpoint *peer;
    int fd, connecting, read_eof, write_eof, write_blocked;
    uint32_t interests;
#ifdef POOLED_UPSTREAMS
    struct upstream_ref *reference;
    uint64_t last_origin_quantum;
    unsigned short_origin_cooldown;
    unsigned cached_origin_read;
#endif
#ifdef NATIVE_HTTP_TLS
    SSL *tls;
    uint32_t handshake_wait, read_wait, write_wait;
    size_t pending_write;
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
    unsigned buffered_tls_read;
#endif
#if BUFFER_SIZE == 65536
    unsigned write64_cooldown;
#endif
#endif
    size_t off, len, ready;
    unsigned char *buf;
    unsigned char *input;
    size_t input_off, input_len;
    struct http_frame http;
};
struct request {
    int method;
    unsigned close_client:1, upgrade:1, local_options:1, local_static:1, body_done:1,
        expect_continue:1, continue_sent:1, response_started:1, http10:1, auto_gzip:1;
};
struct pair {
    struct endpoint down, up;
    struct pair *next, *prev, *retired_next;
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
    struct pair *tls_ready_next, *tls_ready_prev;
#endif
    int dead, raw, wait_upgrade, want_close, closing;
    char client_ip[INET6_ADDRSTRLEN];
    struct request requests[REQUEST_QUEUE];
    unsigned request_head, request_count, down_slot;
    struct pair *timer_next, *timer_prev;
    int timer_linked, continue_timer_paused;
    uint64_t continue_deadline, connect_deadline;
};
static int ep, listener, listener_marker;

#ifdef NATIVE_HTTP_TLS
static SSL_CTX *tls_context;
#endif
static size_t pair_count;
static struct pair *pairs, *retired, *timers;
static struct sockaddr_in upstream;
static struct sockaddr_un unix_upstream;
static socklen_t unix_upstream_length;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
static int singleton_dispatch;
static struct endpoint *extra_origin_turn;
static unsigned cached_origin_reads;
static unsigned origin_tls_backpressure;
enum { CACHED_ORIGIN_READS = 6, CACHED_ORIGIN_MIN_PENDING = 32768, CACHED_ORIGIN_PREFIX = BUFFER_SIZE };
#ifdef WRITE32_DIAGNOSTIC
static uint64_t two_event_origin_continuations, short_origin_misses, short_origin_skips;
static uint64_t short_origin_ready_skips, capped_batch_count, max_capped_batch;
static uint64_t cached_origin_read_count, cached_origin_read_32k, max_cached_origin_reads, max_cached_origin_bytes;
static uint64_t cached_origin_quantum_reads, deferred_origin_reads, immediate_origin_prefixes;
static uint64_t backpressure_polls, full_writes_deferred_under_pressure, batch_tail_origin_prefixes, tls_dispatch_yields, tls_dispatch_tail_writes, tls_dispatch_tail_bytes, tls_dispatch_tail_mask_skips;
static uint64_t single_pending_poll_batches, first_origin_continuations;
#endif
static int first_origin_continuation_selected;
static int origin_read_staging_available;
static struct endpoint *tls_dispatch_client, *tls_dispatch_tail;
static size_t tls_dispatch_remaining;
static int tls_dispatch_latched, tls_dispatch_in_busy_batch;
enum { TLS_DISPATCH_BYTES = 3*16384 };

static int tls_dispatch_limit_enabled(struct endpoint *e) {
    if (e!=tls_dispatch_client) return 0;
    if (tls_dispatch_latched) return 1;
    const struct pair *p=e->pair;
    const struct http_frame *f=&p->up.http;
    tls_dispatch_latched=e->tls && !p->raw && p->request_count==1 &&
        f->header_done && f->coalesce_headers && !f->chunked && !f->gzip &&
        f->content_length>=2*BUFFER_SIZE;
    return tls_dispatch_latched;
}

static size_t tls_dispatch_clamp(const struct endpoint *e, size_t size) {
    if (e==tls_dispatch_client && tls_dispatch_latched &&
        !e->pending_write && size>tls_dispatch_remaining)
        return tls_dispatch_remaining;
    return size;
}

/* Only a final record already marked ready may use the batch's tail turn.
 * Leave pending retries and larger buffered writes in ordinary epoll order. */
static int tls_dispatch_tail_ready(const struct endpoint *e) {
    return e && !e->pair->dead && e->fd>=0 && e->tls && !e->connecting &&
        !e->handshake_wait && e->read_wait!=EPOLLOUT && !e->write_blocked &&
        !e->write_wait && !e->pending_write && e->ready && e->ready<=16384;
}

static void tls_dispatch_spend(size_t size) {
    tls_dispatch_remaining-=size<tls_dispatch_remaining?size:tls_dispatch_remaining;
}
static int batch_full_write_available;
static uint64_t poll_sequence;
/* A recent empty speculative read predicts that another short fragment
 * may be followed by a producer pause. The ordinary readiness path remains
 * active and still flushes any bytes already parsed in this dispatch. */
static int allow_short_origin_probe(struct endpoint *origin) {
    if (!unix_upstream_length) return 1;
    /* An extra read after a short result spends a ready peer's turn.
     * Yield only this speculative path when the batch has other work. */
    if (!singleton_dispatch) {
#ifdef WRITE32_DIAGNOSTIC
        ++short_origin_ready_skips;
#endif
        return 0;
    }
    if (!origin->short_origin_cooldown) return 1;
    --origin->short_origin_cooldown;
#ifdef WRITE32_DIAGNOSTIC
    ++short_origin_skips;
#endif
    return 0;
}

static void note_short_origin_miss(struct endpoint *origin) {
    if (!unix_upstream_length) return;
    origin->short_origin_cooldown=4;
#ifdef WRITE32_DIAGNOSTIC
    ++short_origin_misses;
#endif
}

/* Separate readiness delivery from the accept limit. Keep the amount
 * of work that can precede the next ready peer bounded for Unix HTTPS. */
static int poll_event_limit(int using_tls) {
    if (!using_tls || !unix_upstream_length) return EVENT_BATCH;
    if (origin_tls_backpressure>1) return 2;
    return origin_tls_backpressure ? 3 : 4;
}

static int origin_write_under_backpressure(const struct endpoint *e) {
    return unix_upstream_length && e->write_wait==EPOLLOUT &&
           e->pending_write>=CACHED_ORIGIN_MIN_PENDING;
}

static void record_origin_tls_backpressure(const struct endpoint *e, int was_blocked) {
    int is_blocked=origin_write_under_backpressure(e);
    if (is_blocked && !was_blocked) ++origin_tls_backpressure;
    if (was_blocked && !is_blocked) --origin_tls_backpressure;
}

/* Continue only for already queued data after draining the first block.
 * In a two-event batch only the explicitly selected origin can continue. */
static size_t queued_origin_allowance(const struct endpoint *e, uint32_t events) {
    const struct pair *p=e->pair;
    const struct endpoint *down=&p->down;
    const struct http_frame *response=&e->http;
    /* The first header and body fragment may already occupy the output slot
     * without being ready for TLS. A continuation can fill that same slot. */
    int coalescing_first=extra_origin_turn==e && first_origin_continuation_selected &&
                         !down->ready && down->len<BUFFER_SIZE;
    if ((!singleton_dispatch && extra_origin_turn!=e) || !unix_upstream_length || e!=&p->up ||
        (events&(EPOLLIN|EPOLLRDHUP|EPOLLHUP|EPOLLERR))!=EPOLLIN ||
        p->dead || p->closing || p->raw || p->request_count!=1 || e->fd<0 ||
        e->input_len || !down->tls || (down->len && !coalescing_first) || down->write_blocked ||
        down->write_wait || down->pending_write ||
        !response->coalesce_headers || response->content_length<2*BUFFER_SIZE ||
        response->body_bytes>=response->content_length) return 0;
    uint64_t remaining=response->content_length-response->body_bytes;
    size_t length=remaining<32768?(size_t)remaining:32768;
    int queued=0;
    if (ioctl(e->fd,FIONREAD,&queued)<0 || queued<(int)length) return 0;
    if (extra_origin_turn==e) {
        extra_origin_turn=NULL;
#ifdef WRITE32_DIAGNOSTIC
        ++two_event_origin_continuations;
        if (first_origin_continuation_selected) ++first_origin_continuations;
#endif
    }
    return length;
}
#endif
static char upstream_authority[INET_ADDRSTRLEN+6];
static volatile sig_atomic_t stopping;
static int static_mode, static_type;
static unsigned char static_body[2048];
static size_t static_length;
static char cached_static_reply[LOCAL_HEADER_SIZE + sizeof(static_body)];
static size_t cached_static_length;
static time_t cached_static_second;

#ifdef POOLED_UPSTREAMS
/* Epoll refers to a physical upstream socket, not its temporary HTTP owner.
 * The low pointer bit distinguishes these malloc-aligned references from
 * embedded client endpoints. Retired references survive the epoll batch. */
struct upstream_ref {
    struct endpoint *owner;
    struct upstream_ref *prev, *next, *retired_next;
    int fd, idle, dead;
    uint32_t interests;
    uint64_t expires;
};
static struct upstream_ref *idle_first, *idle_last, *retired_upstreams;
static size_t idle_upstreams;
#define IDLE_UPSTREAM_LIMIT 4
#endif

static uint64_t monotonic_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now)<0) abort();
    return (uint64_t)now.tv_sec*1000+(uint64_t)now.tv_nsec/1000000;
}
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
static struct worker_affinity_state {
    cpu_set_t shared, preferred;
    uint64_t burst_started_ms, pin_until_ms, pinned_since_ms, pinned_total_ms;
    unsigned events, pins, shares;
    int enabled, pinned;
} worker_affinity;

enum {
    AFFINITY_BURST_EVENTS = 32,
    AFFINITY_BURST_MS = 20,
    AFFINITY_PIN_HOLD_MS = 250
};

static void set_worker_affinity(int pinned, uint64_t now) {
    if (worker_affinity.pinned==pinned) return;
    const cpu_set_t *mask=pinned?&worker_affinity.preferred:&worker_affinity.shared;
    if (sched_setaffinity(0,sizeof(*mask),mask)<0) {
        perror("adaptive HTTP worker affinity");
        worker_affinity.enabled=0;
        return;
    }
    worker_affinity.pinned=pinned;
    if (pinned) {
        worker_affinity.pinned_since_ms=now;
        ++worker_affinity.pins;
    } else {
        worker_affinity.pinned_total_ms+=now-worker_affinity.pinned_since_ms;
        ++worker_affinity.shares;
    }
}

static struct {
    int fd, unavailable;
    uint64_t sample_ms, wait_ns, share_until_ms, next_release_ms;
    unsigned samples, releases;
} worker_pressure={.fd=-1};

enum {
    AFFINITY_PRESSURE_SAMPLE_MS=16,
    AFFINITY_PRESSURE_MAX_SAMPLE_MS=48,
    AFFINITY_PRESSURE_WAIT_NS=750000,
    AFFINITY_PRESSURE_SHARE_MS=40,
    AFFINITY_PRESSURE_COOLDOWN_MS=160
};

static void sample_worker_pressure(uint64_t now, unsigned events) {
    if (!events || !unix_upstream_length || !worker_affinity.pinned || worker_pressure.unavailable ||
        now-worker_pressure.sample_ms<AFFINITY_PRESSURE_SAMPLE_MS) return;
    if (worker_pressure.fd<0) {
        worker_pressure.fd=open("/proc/thread-self/schedstat",O_RDONLY|O_CLOEXEC);
        if (worker_pressure.fd<0) { worker_pressure.unavailable=1; return; }
    }
    char fields[128];
    ssize_t n=pread(worker_pressure.fd,fields,sizeof(fields)-1,0);
    if (n<=0) return;
    fields[n]='\0';
    char *start,*end;
    (void)strtoull(fields,&start,10);
    uint64_t wait=strtoull(start,&end,10);
    if (start==fields || *start!=' ' || start==end || *end!=' ') return;

    /* Ignore stale intervals and resets. Release only within the inherited
     * two-CPU group, and only for part of the cooldown. */
    if (worker_pressure.samples && now-worker_pressure.sample_ms<=AFFINITY_PRESSURE_MAX_SAMPLE_MS &&
        wait>=worker_pressure.wait_ns && wait-worker_pressure.wait_ns>=AFFINITY_PRESSURE_WAIT_NS &&
        now>=worker_pressure.next_release_ms) {
        worker_pressure.share_until_ms=now+AFFINITY_PRESSURE_SHARE_MS;
        worker_pressure.next_release_ms=now+AFFINITY_PRESSURE_COOLDOWN_MS;
        ++worker_pressure.releases;
    }
    worker_pressure.wait_ns=wait;
    worker_pressure.sample_ms=now;
    ++worker_pressure.samples;
}

static void update_worker_affinity(uint64_t now, unsigned events) {
    sample_worker_pressure(now,events);
    if (now<worker_pressure.share_until_ms) {
        set_worker_affinity(0,now);
        return;
    }
    if (!worker_affinity.events || now-worker_affinity.burst_started_ms>AFFINITY_BURST_MS) {
        worker_affinity.burst_started_ms=now;
        worker_affinity.events=0;
    }
    worker_affinity.events+=events;
    if (worker_affinity.events>=AFFINITY_BURST_EVENTS) {
        worker_affinity.events=0;
        worker_affinity.pin_until_ms=now+AFFINITY_PIN_HOLD_MS;
        set_worker_affinity(1,now);
    } else if (worker_affinity.pinned && now>=worker_affinity.pin_until_ms) {
        set_worker_affinity(0,now);
    }
}

static int worker_affinity_poll_timeout(int timeout) {
    uint64_t now=monotonic_ms();
    int remaining=worker_affinity.pin_until_ms<=now?0:(int)(worker_affinity.pin_until_ms-now);
    return timeout<0 || remaining<timeout?remaining:timeout;
}
#endif

static void timer_remove(struct pair *p) {
    if (!p->timer_linked) return;
    if (p->timer_prev) p->timer_prev->timer_next=p->timer_next;
    else timers=p->timer_next;
    if (p->timer_next) p->timer_next->timer_prev=p->timer_prev;
    p->timer_linked=0;p->timer_next=p->timer_prev=NULL;
}
static uint64_t timer_deadline(const struct pair *p) {
    uint64_t deadline=p->connect_deadline;
    if (!p->continue_timer_paused && p->continue_deadline &&
        (!deadline || p->continue_deadline<deadline)) deadline=p->continue_deadline;
    return deadline;
}
static void timer_link(struct pair *p) {
    if (p->dead || p->closing || !timer_deadline(p)) { timer_remove(p);return; }
    if (!p->timer_linked) {
        p->timer_next=timers;if (timers) timers->timer_prev=p;
        timers=p;p->timer_linked=1;
    }
}
static void timer_update(struct pair *p) {
    struct request *r=p->request_count?&p->requests[p->request_head]:NULL;
    if (!r || r->local_static || p->up.connecting || !r->expect_continue || r->continue_sent ||
        r->response_started || r->local_options) p->continue_deadline=0;
    else if (!p->continue_deadline) p->continue_deadline=monotonic_ms()+1000;
    p->continue_timer_paused=0;
    timer_link(p);
}
static int timer_timeout(void) {
    if (!timers) return -1;
    uint64_t now=monotonic_ms(),delay=1000;
    for (struct pair *p=timers;p;p=p->timer_next) {
        uint64_t deadline=timer_deadline(p);
        if (deadline<=now) return 0;
        uint64_t left=deadline-now;
        if (left<delay) delay=left;
    }
    return (int)delay;
}
#ifdef POOLED_UPSTREAMS
static void pool_unlink(struct upstream_ref *r) {
    if (!r->idle) return;
    if (r->prev) r->prev->next=r->next; else idle_first=r->next;
    if (r->next) r->next->prev=r->prev; else idle_last=r->prev;
    r->prev=r->next=NULL;r->idle=0;--idle_upstreams;
}
static void pool_close(struct upstream_ref *r) {
    if (r->dead) return;
    pool_unlink(r);r->dead=1;r->owner=NULL;
    if (r->fd>=0) close(r->fd);
    r->fd=-1;r->retired_next=retired_upstreams;retired_upstreams=r;
}
static void pool_free_retired(void) {
    while (retired_upstreams) {
        struct upstream_ref *r=retired_upstreams;
        retired_upstreams=r->retired_next;free(r);
    }
}
static void pool_store(struct endpoint *e) {
    struct upstream_ref *r=e->reference;
    if (!r) return;
    e->reference=NULL;e->fd=-1;e->interests=0;r->owner=NULL;
    if (idle_upstreams==IDLE_UPSTREAM_LIMIT) {pool_close(r);return;}
    uint32_t events=EPOLLIN|EPOLLRDHUP;
    if (r->interests!=events) {
        struct epoll_event event={.events=events,.data.ptr=(void *)((uintptr_t)r|1u)};
        if (epoll_ctl(ep,EPOLL_CTL_MOD,r->fd,&event)<0) {pool_close(r);return;}
        r->interests=events;
    }
    r->expires=monotonic_ms()+60000;
    r->idle=1;r->prev=NULL;r->next=idle_first;
    if (idle_first) idle_first->prev=r; else idle_last=r;
    idle_first=r;++idle_upstreams;
}
static int pool_take(struct endpoint *e) {
    while (idle_first) {
        struct upstream_ref *r=idle_first;pool_unlink(r);
        if (r->expires<=monotonic_ms()) {pool_close(r);continue;}
        unsigned char byte;
        ssize_t n;
        do {n=recv(r->fd,&byte,1,MSG_PEEK|MSG_DONTWAIT);} while(n<0 && errno==EINTR);
        if (n>=0 || (errno!=EAGAIN && errno!=EWOULDBLOCK)) {
            pool_close(r);continue;
        }
        r->owner=e;e->reference=r;e->fd=r->fd;e->interests=r->interests;
        e->connecting=e->read_eof=e->write_eof=e->write_blocked=0;
        return 1;
    }
    return 0;
}
static int pool_timeout(int timeout) {
    if (!idle_last) return timeout;
    uint64_t now=monotonic_ms();
    int left=idle_last->expires<=now?0:(int)(idle_last->expires-now);
    return timeout<0 || left<timeout?left:timeout;
}
static void pool_expire(uint64_t now) {
    while (idle_last && idle_last->expires<=now) pool_close(idle_last);
}
#endif
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
static void release_cached_origin_read(struct endpoint *up) {
    if (up->cached_origin_read) {
        up->cached_origin_read=0;
        --cached_origin_reads;
    }
}
#endif
static void close_upstream(struct endpoint *e) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    release_cached_origin_read(e);
#endif
#ifdef POOLED_UPSTREAMS
    if (e->reference) {pool_close(e->reference);e->reference=NULL;e->fd=-1;e->interests=0;return;}
#endif
    if (e->fd>=0) close(e->fd);
    e->fd=-1;e->interests=0;
}
static void stop(int sig) { (void)sig; stopping = 1; }
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
static struct pair *tls_ready_first, *tls_ready_last;

static void remove_tls_ready(struct pair *p) {
    if (p->tls_ready_prev) p->tls_ready_prev->tls_ready_next=p->tls_ready_next;
    else if (tls_ready_first==p) tls_ready_first=p->tls_ready_next;
    else return;
    if (p->tls_ready_next) p->tls_ready_next->tls_ready_prev=p->tls_ready_prev;
    else tls_ready_last=p->tls_ready_prev;
    p->tls_ready_prev=p->tls_ready_next=NULL;
}

static void update_tls_ready(struct endpoint *e, uint32_t interests) {
    struct pair *p=e->pair;
    if (!e->buffered_tls_read || !(interests&EPOLLIN) || e->handshake_wait || e->write_wait) {
        remove_tls_ready(p);
        return;
    }
    if (p->tls_ready_prev || tls_ready_first==p) return;
    p->tls_ready_prev=tls_ready_last;
    if (tls_ready_last) tls_ready_last->tls_ready_next=p;
    else tls_ready_first=p;
    tls_ready_last=p;
}
#endif

static void retire(struct pair *p) {
    if (p->dead) return;
    timer_remove(p);
    p->dead = 1;
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
    remove_tls_ready(p);
#endif
#ifdef NATIVE_HTTP_TLS
#if BUFFER_SIZE == 65536
    if (origin_write_under_backpressure(&p->down)) --origin_tls_backpressure;
#endif
    SSL_free(p->down.tls);
    p->down.tls=NULL;
#endif
    if (p->down.fd >= 0) close(p->down.fd);
    close_upstream(&p->up);
    if (p->prev) p->prev->next = p->next; else pairs = p->next;
    if (p->next) p->next->prev = p->prev;
    --pair_count;
    /* An epoll batch may contain both endpoints; defer free until its end. */
    p->retired_next = retired;
    retired = p;
}
static void free_retired(void) {
    while (retired) {
        struct pair *p = retired;
        retired = p->retired_next;
        http_frame_free(&p->down.http);
        http_frame_free(&p->up.http);
        buffer_put(&p->down.buf); buffer_put(&p->down.input);
        buffer_put(&p->up.buf); buffer_put(&p->up.input);
        free(p);
    }
#ifdef POOLED_UPSTREAMS
    pool_free_retired();
#endif
}
static int origin_waits_for_full_tls_block(const struct endpoint *e) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    const struct pair *p=e->pair;
    return unix_upstream_length && e==&p->up && !p->raw && e->http.coalesce_headers &&
           p->down.tls && p->down.write_blocked && p->down.pending_write && p->down.len==BUFFER_SIZE;
#else
    (void)e;
    return 0;
#endif
}
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
/* Drain one ready prefix using a block that is already resident. The blocked
 * TLS write retains its own immutable buffer. No allocation or speculative
 * receive is needed to make space for the Unix writer. */
static size_t resident_origin_read_size(const struct endpoint *up) {
    const struct pair *p=up->pair;
    const struct http_frame *response=&up->http;
    if (cached_origin_reads>=CACHED_ORIGIN_READS || up->cached_origin_read ||
        (!up->input && !buffer_cache) || up->input_len || up->input_off ||
        p->dead || p->closing || p->request_count!=1 ||
        !response->header_done || !response->coalesce_headers ||
        response->chunked || response->dechunk || response->gzip ||
        response->content_length<2*BUFFER_SIZE ||
        response->body_bytes>=response->content_length) return 0;
    uint64_t remaining=response->content_length-response->body_bytes;
    return remaining<CACHED_ORIGIN_PREFIX?(size_t)remaining:CACHED_ORIGIN_PREFIX;
}

static size_t cached_origin_read_size(const struct endpoint *up) {
    const struct endpoint *down=&up->pair->down;
    if (down->write_wait!=EPOLLOUT || down->pending_write<CACHED_ORIGIN_MIN_PENDING) return 0;
    return resident_origin_read_size(up);
}

static int read_cached_origin_prefix(struct endpoint *up, size_t size) {
    if (!up->input) up->input=buffer_get();
    ssize_t n;
    do { n=recv(up->fd,up->input,size,0); } while (n<0 && errno==EINTR);
    if (n>0) {
        up->input_len=(size_t)n;
        up->cached_origin_read=1;
        ++cached_origin_reads;
#ifdef WRITE32_DIAGNOSTIC
        ++cached_origin_read_count;
        if ((uint64_t)n>max_cached_origin_bytes) max_cached_origin_bytes=(uint64_t)n;
        if (up->pair->down.pending_write==CACHED_ORIGIN_MIN_PENDING) ++cached_origin_read_32k;
        if (cached_origin_reads>max_cached_origin_reads) max_cached_origin_reads=cached_origin_reads;
#endif
    } else if (!n) up->read_eof=1;
    else if (errno!=EAGAIN && errno!=EWOULDBLOCK) { retire(up->pair); return -1; }
    return 0;
}

/* Borrow one resident prefix after a full quantum, only when TLS output
 * is empty and the kernel already has more than one prefix ready. The
 * normal pump and flush consume it before returning to epoll. */
static int stage_queued_origin_read(struct endpoint *up, size_t prefix) {
    const struct pair *p=up->pair;
    const struct endpoint *down=&p->down;
    if (!origin_read_staging_available || !unix_upstream_length || up!=&p->up ||
        up->fd<0 || up->read_eof || up->connecting || p->raw || !down->tls ||
        down->len || down->write_blocked || down->write_wait || down->pending_write ||
        resident_origin_read_size(up)<=prefix) return 0;
    int queued=0;
    if (ioctl(up->fd,FIONREAD,&queued)<0 || queued<=(int)prefix) return 0;
    origin_read_staging_available=0;
    if (read_cached_origin_prefix(up,prefix)<0) return -1;
#ifdef WRITE32_DIAGNOSTIC
    if (up->cached_origin_read) ++deferred_origin_reads;
#endif
    return up->cached_origin_read != 0;
}

/* If the full read budget left bytes in the Unix socket behind a pending
 * TLS write, use the same bounded cache slot before waiting for EPOLLIN
 * again. The established readiness path still handles a partial queue. */
static int cache_after_origin_quantum(struct endpoint *up, uint32_t events) {
    if (events!=EPOLLIN || !origin_waits_for_full_tls_block(up)) return 0;
    size_t size=cached_origin_read_size(up);
    if (!size) return 0;
    int queued=0;
    if (ioctl(up->fd,FIONREAD,&queued)<0 || queued<(int)size) return 0;
    if (read_cached_origin_prefix(up,size)<0) return -1;
#ifdef WRITE32_DIAGNOSTIC
    if (up->cached_origin_read) ++cached_origin_quantum_reads;
#endif
    return 0;
}
#endif
static int update(struct endpoint *e, int operation) {
    if (e->fd<0) return 0;
    struct epoll_event event = {.events = 0, .data.ptr = e};
#ifdef POOLED_UPSTREAMS
    if (e->reference) event.data.ptr=(void *)((uintptr_t)e->reference|1u);
#endif
    if (!e->connecting && !e->read_eof && !e->pair->closing &&
        e->input_len < BUFFER_SIZE &&
        !(e == &e->pair->down && e->pair->wait_upgrade)) {
        /* Keep peer shutdown observable while a full TLS block owns the
         * downstream slot. A successful retry refreshes both endpoints. */
        event.events |= EPOLLRDHUP;
        if (!origin_waits_for_full_tls_block(e)
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
            || cached_origin_read_size(e)
#endif
        ) event.events |= EPOLLIN;
    }
    if (e->connecting || e->ready > 0) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536 && defined(POOLED_UPSTREAMS)
        /* This batch still owns the selected tail. Arm a new write event
         * only if it remains necessary after that bounded attempt. */
        if (operation==EPOLL_CTL_MOD && e==tls_dispatch_tail &&
            !(e->interests&EPOLLOUT) && tls_dispatch_tail_ready(e)) {
#ifdef WRITE32_DIAGNOSTIC
            ++tls_dispatch_tail_mask_skips;
#endif
        } else
#endif
        event.events |= EPOLLOUT;
    }
#ifdef NATIVE_HTTP_TLS
    if (e->tls) {
        if (e->handshake_wait || e->write_wait)
            event.events=(e->handshake_wait | e->write_wait) | EPOLLRDHUP;
        else if (e->read_wait==EPOLLOUT)
            event.events=(event.events & ~EPOLLIN) | EPOLLOUT | EPOLLRDHUP;
    }
#endif
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
    if (e->tls) update_tls_ready(e,event.events);
#endif
    if (operation == EPOLL_CTL_MOD && e->interests == event.events) return 0;
    if (epoll_ctl(ep, operation, e->fd, &event) < 0) return -1;
    e->interests = event.events;
#ifdef POOLED_UPSTREAMS
    if (e->reference) e->reference->interests=event.events;
#endif
    return 0;
}
static int refresh(struct pair *p) {
    if (p->dead) return -1;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    if (!p->up.input_len) release_cached_origin_read(&p->up);
#endif
    if (p->closing) {
        close_upstream(&p->up);
        if (!p->down.len) {
#ifdef NATIVE_HTTP_TLS
            if (p->down.tls) { ERR_clear_error(); (void)SSL_shutdown(p->down.tls); }
#endif
            retire(p); return -1;
        }
        if (update(&p->down, EPOLL_CTL_MOD) < 0) { retire(p); return -1; }
        return 0;
    }
    if (p->down.read_eof && p->up.fd<0 && !p->down.len) {
        retire(p);return -1;
    }
    struct endpoint *ends[] = {&p->down, &p->up};
    for (size_t i = 0; i < 2; ++i) {
        struct endpoint *e = ends[i];
        if (e->fd<0) continue;
        if (!e->connecting && e->peer->read_eof && !e->peer->input_len && !e->peer->http.gzip && e->peer->http.wire_off == e->peer->http.wire.len && !e->len && !e->write_eof) {
#ifdef NATIVE_HTTP_TLS
            if (e->tls) {
                ERR_clear_error();
                (void)SSL_shutdown(e->tls);
            } else
#endif
            if (shutdown(e->fd, SHUT_WR) < 0 && errno != ENOTCONN) {
                retire(p); return -1;
            }
            e->write_eof = 1;
        }
    }
    if (p->down.read_eof && p->up.read_eof && !p->down.len && !p->up.len) {
        retire(p); return -1;
    }
    if (update(&p->down, EPOLL_CTL_MOD) < 0 || update(&p->up, EPOLL_CTL_MOD) < 0) {
        retire(p); return -1;
    }
    return 0;
}
#ifdef NATIVE_HTTP_TLS
#if BUFFER_SIZE == 65536 && defined(WRITE32_DIAGNOSTIC)
static uint64_t write32_caps,write32_retries,write64_new,write64_retries,multi_batch_full_writes;
static uint64_t write64_cooldown_started,write64_cooldown_caps;
static uint64_t prefix_adoptions,prefix_adopted_bytes,first_origin_dispatches,body_origin_dispatches;
static uint64_t initial_large_adoptions;
static uint64_t complete_response_small_writes,complete_response_large_writes;
#endif
#if BUFFER_SIZE == 65536
enum { WIDE_TLS_WRITE_SIZE = 3 * 16384 };

static int claim_full_tls_write(const struct endpoint *e, size_t size) {
    const struct pair *p=e->pair;
    if (size!=BUFFER_SIZE || e->write64_cooldown || !unix_upstream_length || e!=&p->down ||
        p->raw || p->closing || p->request_count!=1 ||
        !p->up.http.coalesce_headers || p->up.http.content_length<2*BUFFER_SIZE) return 0;
    /* Preserve progress for connections with a pending large write before
     * starting another 64 KiB write. Existing retries bypass this choice. */
    if (origin_tls_backpressure) {
#ifdef WRITE32_DIAGNOSTIC
        ++full_writes_deferred_under_pressure;
#endif
        return 0;
    }
    if (singleton_dispatch) return 1;
    if (!batch_full_write_available) return 0;
    batch_full_write_available=0;
#ifdef WRITE32_DIAGNOSTIC
    ++multi_batch_full_writes;
#endif
    return 1;
}
#endif
static int tls_io(struct endpoint *e, void *buffer, size_t size, int writing) {
    uint32_t *wait=writing?&e->write_wait:&e->read_wait;
#if BUFFER_SIZE == 65536
    int was_blocked=writing && origin_write_under_backpressure(e);
#endif
    if (writing && e->pending_write) {
        size=e->pending_write;
#if BUFFER_SIZE == 65536 && defined(WRITE32_DIAGNOSTIC)
        ++write32_retries;
        if (size==WIDE_TLS_WRITE_SIZE) ++write64_retries;
#endif
    }
#if BUFFER_SIZE == 65536
    else if (writing && size>32768) {
        if ((e!=tls_dispatch_client || !tls_dispatch_latched || tls_dispatch_remaining>=WIDE_TLS_WRITE_SIZE) &&
            claim_full_tls_write(e,size)) {
            /* Complete three standard records before trying the tail. A
             * positive result releases their part of the output buffer. */
            size=WIDE_TLS_WRITE_SIZE;
#ifdef WRITE32_DIAGNOSTIC
            ++write64_new;
#endif
        } else {
#ifdef WRITE32_DIAGNOSTIC
            if (e->write64_cooldown && size==BUFFER_SIZE) ++write64_cooldown_caps;
            ++write32_caps;
#endif
            size=32768;
        }
    }
#endif
#if BUFFER_SIZE == 65536
    if (writing) size=tls_dispatch_clamp(e,size);
#endif
    ERR_clear_error();
    int n=writing?SSL_write(e->tls,buffer,(int)size):SSL_read(e->tls,buffer,(int)size);
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
    /* On WANT_READ, any retained ciphertext needs data from the socket.
     * Only a successful read proves there may be another buffered record. */
    if (!writing) e->buffered_tls_read=n>0 && SSL_has_pending(e->tls);
#endif
    if (n>0) {
        *wait=0;
        if (writing) {
            e->pending_write=0;
#if BUFFER_SIZE == 65536
            if (was_blocked) --origin_tls_backpressure;
            if (n==32768 && e->write64_cooldown) --e->write64_cooldown;
#endif
        }
        return n;
    }
    int error=SSL_get_error(e->tls,n);
    if (error==SSL_ERROR_WANT_READ || error==SSL_ERROR_WANT_WRITE) {
        *wait=error==SSL_ERROR_WANT_READ?EPOLLIN:EPOLLOUT;
        if (writing) {
            e->pending_write=size;
#if BUFFER_SIZE == 65536
            record_origin_tls_backpressure(e,was_blocked);
            /* Keep the blocked OpenSSL write intact. After it completes,
             * regain the large-write path through successful shorter sends. */
            if (size==WIDE_TLS_WRITE_SIZE && error==SSL_ERROR_WANT_WRITE) {
                e->write64_cooldown=4;
#ifdef WRITE32_DIAGNOSTIC
                ++write64_cooldown_started;
#endif
            }
#endif
        }
        errno=EAGAIN;
        return -1;
    }
    *wait=0;
#if BUFFER_SIZE == 65536
    if (was_blocked) --origin_tls_backpressure;
#endif
    if (error==SSL_ERROR_ZERO_RETURN && !writing) return 0;
    errno=EIO;
    return -1;
}
#endif
static int flush(struct endpoint *e) {
    if (e->fd<0 || e->connecting || e->write_blocked) return 0;
#ifdef NATIVE_HTTP_TLS
    if (e->handshake_wait || e->read_wait==EPOLLOUT) return 0;
#endif
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    int limited=tls_dispatch_limit_enabled(e);
#endif
    while (e->ready) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
        if (limited && !tls_dispatch_remaining && !e->pending_write) {
            if (!tls_dispatch_tail && tls_dispatch_tail_ready(e))
                tls_dispatch_tail=e;
#ifdef WRITE32_DIAGNOSTIC
            ++tls_dispatch_yields;
#endif
            break;
        }
#endif
#ifdef NATIVE_HTTP_TLS
        ssize_t n=e->tls?tls_io(e,e->buf+e->off,e->ready,1):send(e->fd,e->buf+e->off,e->ready,MSG_NOSIGNAL);
#else
        ssize_t n=send(e->fd,e->buf+e->off,e->ready,MSG_NOSIGNAL);
#endif
        if (n>0) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
            if (limited) tls_dispatch_spend((size_t)n);
#endif
            e->off+=(size_t)n;
            e->len-=(size_t)n;
            e->ready-=(size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            e->write_blocked = 1;
            break;
        }
        retire(e->pair); return -1;
    }
    if (!e->len) { e->off = 0; buffer_put(&e->buf); }
    return 0;
}

#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
static int flush_tls_dispatch_tail(void) {
    struct endpoint *e=tls_dispatch_tail;
    tls_dispatch_tail=NULL;
    if (!tls_dispatch_tail_ready(e)) {
        if (e && !e->pair->dead) (void)refresh(e->pair);
        return 0;
    }
#ifdef WRITE32_DIAGNOSTIC
    size_t before=e->ready;
#endif
    if (flush(e)<0) return 1;
#ifdef WRITE32_DIAGNOSTIC
    if (e->ready<before) {
        ++tls_dispatch_tail_writes;
        tls_dispatch_tail_bytes+=before-e->ready;
    }
#endif
    if (!e->pair->dead) (void)refresh(e->pair);
    return 1;
}
#endif

static void fail_http(struct pair *p, int status) {
    if (p->dead || p->closing) return;
    timer_remove(p);p->connect_deadline=p->continue_deadline=0;
    /* This prototype does not append a second status to a partially sent body. */
    if (p->up.http.header_done && p->up.http.wire_off) { retire(p); return; }
    close_upstream(&p->up);
    const char *reason = status == 431 ? "Request Header Fields Too Large" :
                         status == 400 ? "Bad Request" :
                         status == 417 ? "Expectation Failed" :
                         status == 500 ? "Internal Server Error" :
                         status == 501 ? "Not Implemented" : "Bad Gateway";
    p->down.off = 0;
    if (!p->down.buf && !(p->down.buf = buffer_get())) { retire(p); return; }
    int count = snprintf((char *)p->down.buf, BUFFER_SIZE,
        "HTTP/1.1 %d %s\r\nContent-Length: 0\r\nConnection: close\r\nServer: Caddy\r\n\r\n",status,reason);
    if (count <= 0 || count >= BUFFER_SIZE) { retire(p); return; }
    p->down.len = p->down.ready = (size_t)count; p->closing = 1;
}
static int append_bytes(struct endpoint *destination, const void *bytes, size_t n, int ready) {
    if (n > BUFFER_SIZE-destination->len) return -1;
    if (!n) return 0;
    if (!destination->buf && !(destination->buf = buffer_get())) {
        retire(destination->pair); return -1;
    }
    if (destination->off + destination->len + n > BUFFER_SIZE) {
        memmove(destination->buf,destination->buf+destination->off,destination->len);
        destination->off=0;
    }
    memcpy(destination->buf+destination->off+destination->len,bytes,n);
    destination->len+=n;
    if (ready) destination->ready=destination->len;
    return 0;
}
static int queue_bytes(struct endpoint *destination, const void *bytes, size_t n) {
    return append_bytes(destination,bytes,n,1);
}
static void pop_request(struct pair *p) {
    struct request *r=&p->requests[p->request_head];
    if (r->close_client) p->want_close=1;
    timer_remove(p);p->continue_deadline=0;
    p->request_head=(p->request_head+1)%REQUEST_QUEUE;--p->request_count;
    timer_update(p);
}
static int local_reply_header(char *message, size_t capacity, const struct request *r, time_t now) {
    char date[40];struct tm utc;
    if (!gmtime_r(&now,&utc) || !strftime(date,sizeof(date),"%a, %d %b %Y %H:%M:%S GMT",&utc)) return -1;
    const char *connection=r->close_client?"Connection: close\r\n":
        r->http10 && r->local_static?"Connection: keep-alive\r\n":"";
    if (r->local_static && (r->method==HTTP_CONNECT || (r->http10 && r->close_client))) connection="";
    const char *type=r->local_static && static_type==1?"Content-Type: text/plain; charset=utf-8\r\n":
        r->local_static && static_type==2?"Content-Type: application/json\r\n":"";
    char length[64];int written=snprintf(length,sizeof(length),"Content-Length: %zu\r\n",r->local_static?static_length:0);
    if (written<0 || (size_t)written>=sizeof(length)) return -1;
    if (r->local_static && (r->method==HTTP_CONNECT || (r->method==HTTP_HEAD && !static_length))) length[0]=0;
    int n=snprintf(message,capacity,"HTTP/1.%d 200 OK\r\n%sDate: %s\r\n%s%s%s\r\n",
        r->http10?0:1,length,date,r->local_static?"Server: Caddy\r\n":"",type,connection);
    return n<0 || (size_t)n>=capacity?-1:n;
}
/* Local and interim replies share the response FIFO with origin replies.
 * A ready later request must never insert bytes into an earlier body. */
static int service_head(struct pair *p) {
    while (p->request_count && !p->dead && !p->closing) {
        struct request *r=&p->requests[p->request_head];
        if (!r->local_static && r->expect_continue && !r->continue_sent && !r->response_started &&
            (r->local_options || (p->continue_deadline && p->continue_deadline<=monotonic_ms()))) {
            static const char message[]="HTTP/1.1 100 Continue\r\n\r\n";
            if (BUFFER_SIZE-p->down.len<sizeof(message)-1) {
                if (flush(&p->down)<0) return -1;
                if (BUFFER_SIZE-p->down.len<sizeof(message)-1) {
                    /* EPOLLOUT will retry; do not spin an expired timer. */
                    p->continue_timer_paused=1;timer_link(p);return 0;
                }
            }
            if (queue_bytes(&p->down,message,sizeof(message)-1)<0) return -1;
            r->continue_sent=1;timer_update(p);
        }
        if (!r->local_options && !r->local_static) return 1;
        if (!r->body_done) return 0;
        char message[LOCAL_HEADER_SIZE];
        const char *reply=message;
        size_t reply_size;
        time_t now=time(NULL);
        size_t body=r->local_static && r->method!=HTTP_HEAD?static_length:0;
        if (r->local_static && !r->http10 && !r->close_client && r->method!=HTTP_HEAD && r->method!=HTTP_CONNECT) {
            /* The worker owns one immutable body. Refresh the full reply when
             * the Date changes, then queue a single piece in FIFO order. */
            if (!cached_static_length || now!=cached_static_second) {
                int n=local_reply_header(cached_static_reply,LOCAL_HEADER_SIZE,r,now);
                if (n<0) { retire(p);return -1; }
                memcpy(cached_static_reply+n,static_body,body);
                cached_static_length=(size_t)n+body;
                cached_static_second=now;
            }
            reply=cached_static_reply;reply_size=cached_static_length;body=0;
        } else {
            int n=local_reply_header(message,sizeof(message),r,now);
            if (n<0) { retire(p);return -1; }
            reply_size=(size_t)n;
        }
        if (reply_size+body>BUFFER_SIZE-p->down.len) {
            if (flush(&p->down)<0) return -1;
            if (reply_size+body>BUFFER_SIZE-p->down.len) return 0;
        }
        if (queue_bytes(&p->down,reply,reply_size)<0) return -1;
        if (body && queue_bytes(&p->down,static_body,body)<0) return -1;
        p->wait_upgrade=0;
        pop_request(p);
        if (p->want_close) { p->closing=1;return 0; }
    }
    return 1;
}
static int complete_message(struct endpoint *e) {
    struct pair *p=e->pair; struct http_frame *f=&e->http;
#ifdef POOLED_UPSTREAMS
    int reusable=f->response && f->status>=200 && f->status!=101 &&
        f->keep_alive && !p->raw && !p->wait_upgrade && p->request_count==1 &&
        p->requests[p->request_head].body_done && !p->requests[p->request_head].close_client &&
        (p->requests[p->request_head].method==HTTP_GET || p->requests[p->request_head].method==HTTP_HEAD) &&
        !p->down.read_eof && !e->read_eof && !e->connecting && !e->len &&
        !e->input_len && !p->down.input_len;
#endif
    /* A complete reply is always sendable, even when the following reply is
     * still buffered. Keep the ready prefix separate from the queued tail. */
    if (f->response) e->peer->ready=e->peer->len;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    /* A single complete record can go out before returning the Unix
     * socket to the pool. Keep the pending write path and budget intact. */
    struct endpoint *down=&p->down;
    if (unix_upstream_length && f->response && f->status>=200 && f->coalesce_headers &&
        f->message_done && f->keep_alive && !e->input_len && !p->raw && p->request_count==1 &&
        p->requests[p->request_head].method==HTTP_GET &&
        p->requests[p->request_head].body_done && down->tls && down->ready && down->ready<=16384 &&
        !down->write_blocked && !down->write_wait && !down->pending_write &&
        !down->handshake_wait && down->read_wait!=EPOLLOUT &&
        (tls_dispatch_client!=down || !tls_dispatch_latched || down->ready<=tls_dispatch_remaining)) {
#ifdef WRITE32_DIAGNOSTIC
        size_t before=down->ready;
#endif
        if (flush(down)<0) return -1;
#ifdef WRITE32_DIAGNOSTIC
        if (down->ready<before) {
            if (f->content_length<=8192) ++complete_response_small_writes;
            else ++complete_response_large_writes;
        }
#endif
    }
#endif
    if (f->response && (f->status>=200 || f->status==101)) {
        if (!p->request_count) { fail_http(p,502); return -1; }
        unsigned head=p->request_head;
        if (f->status==101 && p->requests[head].upgrade) {
            p->raw=1; p->wait_upgrade=0;
        } else {
            p->wait_upgrade=0;
            if (p->requests[head].close_client || !f->keep_alive) p->want_close=1;
        }
        pop_request(p);
    } else if (!f->response) {
        p->requests[p->down_slot].body_done=1;
        if (f->upgrade && !static_mode) p->wait_upgrade=1;
    }
    http_frame_reset(f);
#ifdef POOLED_UPSTREAMS
    if (reusable && !p->request_count && !p->want_close) pool_store(e);
#endif
    if (p->want_close) { p->closing=1; return -1; }
    return 0;
}
static int connect_upstream(struct pair *p);
static int decoded_body(void *destination, const char *bytes, size_t len) {
    return append_bytes(destination,bytes,len,1);
}
/* Consume the first complete header or the available fragment. A complete
 * header in this receive block can be parsed in place before the next read.
 * Bytes after CRLFCRLF belong to the body or the next pipelined request. */
static int collect_header(struct endpoint *e, struct http_buffer *received) {
    static const char delimiter[]="\r\n\r\n";
    struct http_buffer *header=&e->http.header;
    unsigned char *input=e->input+e->input_off;
    size_t used=e->input_len;
    int complete=0;
    for (size_t prefix=3;prefix>0;--prefix) {
        size_t remaining=4-prefix;
        if (header->len>=prefix && used>=remaining &&
            !memcmp(header->data+header->len-prefix,delimiter,prefix) &&
            !memcmp(input,delimiter+prefix,remaining)) {
            used=remaining;complete=1;break;
        }
    }
    if (!complete) {
        const unsigned char *found=memmem(input,used,delimiter,4);
        if (found) { used=(size_t)(found-input)+4;complete=1; }
    }
    if (complete && !header->len) {
        *received=(struct http_buffer){.data=(char *)input,.len=used};
    } else {
        if (http_buffer_append(header,input,used)) return -1;
        if (complete) *received=*header;
    }
    e->input_off+=used;
    e->input_len-=used;
    return complete;
}

#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
/* Move an entire parsed response fragment into the TLS output slot. A
 * queued prefix may occupy bytes already consumed by the HTTP parser. */
static int adopt_response_block(struct endpoint *e, size_t used) {
    struct endpoint *peer=e->peer;
    const struct http_frame *f=&e->http;
    if (used<16384 || used!=e->input_len || !f->response || f->chunked ||
        f->gzip || f->dechunk || f->local_options || !peer->tls ||
        peer->ready || peer->write_wait || peer->pending_write) return 0;

    size_t prefix=peer->len;
    if (e->input_off || prefix) {
        if (!unix_upstream_length || e!=&e->pair->up || e->pair->request_count!=1 ||
            !f->coalesce_headers || f->content_length<2*BUFFER_SIZE ||
            !prefix || peer->off || peer->write_blocked || prefix>e->input_off) return 0;
        memcpy(e->input+e->input_off-prefix,peer->buf,prefix);
#ifdef WRITE32_DIAGNOSTIC
        ++prefix_adoptions;
        prefix_adopted_bytes+=used;
#endif
    }
    unsigned char *spare=peer->buf;
    peer->buf=e->input;
    e->input=spare;
    peer->off=e->input_off-prefix;
    peer->len=prefix+used;
    peer->ready=f->coalesce_headers?0:peer->len;
    e->input_off=e->input_len=0;
    return 1;
}
#endif

#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
/* The rewritten header can occupy the space before the body in the first
 * origin read. The ordinary parser still validates the body, and flush
 * owns the resulting slot until a positive TLS write consumes its bytes. */
static int queue_initial_response_block(struct endpoint *e) {
    if (e->input_len<16384) return 0;
    struct pair *p=e->pair;
    struct endpoint *down=e->peer;
    struct http_frame *f=&e->http;
    if (!unix_upstream_length || e!=&p->up || p->request_count!=1 ||
        p->requests[p->request_head].method!=HTTP_GET ||
        !down->tls || down->len || down->ready || down->write_blocked ||
        down->write_wait || down->pending_write ||
        !f->header_done || !f->coalesce_headers || f->message_done ||
        f->status<200 || f->dechunk || f->gzip || f->body_bytes ||
        f->wire_off || !f->wire.len || f->wire.len>e->input_off ||
        e->input_len>f->content_length) return 0;

    size_t used;
    unsigned char *body=e->input+e->input_off;
    if (http_parse_body(f,(char *)body,e->input_len,&used)<0 || (!used && !f->message_done)) {
        retire(p);return -1;
    }
    if (used!=e->input_len) {
        /* Keep any following bytes in the origin buffer. This also retains
         * the normal ordering for replies whose parser ends before len. */
        if (append_bytes(down,f->wire.data,f->wire.len,0)<0 ||
            append_bytes(down,body,used,0)<0) return -1;
        e->input_off+=used;
        e->input_len-=used;
    } else {
        unsigned char *spare=down->buf;
        size_t offset=e->input_off-f->wire.len;
        memcpy(e->input+offset,f->wire.data,f->wire.len);
        down->buf=e->input;
        down->off=offset;
        down->len=f->wire.len+used;
        e->input=spare;
        e->input_len=e->input_off=0;
#ifdef WRITE32_DIAGNOSTIC
        ++initial_large_adoptions;
        ++prefix_adoptions;
        prefix_adopted_bytes+=used;
#endif
    }
    f->wire_off=f->wire.len;
    return 1;
}
#endif

#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#ifdef WRITE32_DIAGNOSTIC
static uint64_t direct_origin_headers;
#endif
static int send_origin_header(struct endpoint *client) {
    struct endpoint *origin=client->peer;
    const struct http_frame *request=&client->http;
    if (!unix_upstream_length || !client->tls || !request->message_done ||
        (request->method!=HTTP_GET && request->method!=HTTP_HEAD) ||
        request->content_length || request->chunked || request->upgrade ||
        request->expect_continue || client->input_len || client->pair->request_count!=1 ||
        origin->fd<0 || origin->connecting || origin->write_eof || origin->write_blocked ||
        origin->len || request->wire_off || request->wire.len>4096) return 0;

    /* The canonical header already owns contiguous storage. A partial send
     * keeps its unsent suffix on the ordinary buffered path below. */
    ssize_t sent;
    do { sent=send(origin->fd,request->wire.data,request->wire.len,MSG_NOSIGNAL); }
    while (sent<0 && errno==EINTR);
    if (sent>0) {
        client->http.wire_off=(size_t)sent;
#ifdef WRITE32_DIAGNOSTIC
        if ((size_t)sent==request->wire.len) ++direct_origin_headers;
#endif
        return 0;
    }
    if (sent<0 && (errno==EAGAIN || errno==EWOULDBLOCK)) {
        origin->write_blocked=1;
        return 0;
    }
    retire(client->pair);
    return -1;
}
#endif

static int pump(struct endpoint *e) {
    struct pair *p=e->pair; struct endpoint *peer=e->peer; struct http_frame *f=&e->http;
    while (!p->dead && !p->closing) {
        /* Only local replies and Expect can change the head without input. */
        if (f->response && !p->raw && p->request_count) {
            const struct request *head=&p->requests[p->request_head];
            if ((head->local_options || head->local_static || head->expect_continue) &&
                service_head(p)<=0) return p->dead?-1:0;
        }
        if (peer->len == BUFFER_SIZE) {
            /* Ordinary responses retain at most one output block. Streams,
             * interim replies and requests never wait for this threshold. */
            peer->ready=peer->len;
            if (flush(peer) < 0) return -1;
            if (peer->len == BUFFER_SIZE) return 0;
        }
        if (p->raw) {
            size_t n=e->input_len;
            if (n>BUFFER_SIZE-peer->len) n=BUFFER_SIZE-peer->len;
            if (!n) return 0;
            if (queue_bytes(peer,e->input+e->input_off,n)<0) return -1;
            e->input_off+=n;e->input_len-=n;continue;
        }
        if (f->wire_off<f->wire.len) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
            if (!f->response) {
                if (send_origin_header(e)<0) return -1;
                if (f->wire_off==f->wire.len) continue;
            } else {
                int adopted=queue_initial_response_block(e);
                if (adopted<0) return -1;
                if (adopted) continue;
            }
#endif
            size_t n=f->wire.len-f->wire_off;
            if (n>BUFFER_SIZE-peer->len) n=BUFFER_SIZE-peer->len;
            if (!n) return 0;
            if (append_bytes(peer,f->wire.data+f->wire_off,n,
                !f->response || !f->coalesce_headers)<0) return -1;
            f->wire_off+=n;continue;
        }
        if (f->gzip) {
            /* Decode only into available downstream space. Compressed payload
             * is captured by llhttp, so chunk syntax never reaches zlib. */
            size_t space=BUFFER_SIZE-peer->len;
            if (space<=16) {
                peer->ready=peer->len;
                if (flush(peer)<0) return -1;
                space=BUFFER_SIZE-peer->len;if (space<=16) return 0;
            }
            unsigned char output[BUFFER_SIZE];size_t produced,consumed;
            int done=http_gzip_step(f->gzip,f->message_done,output,space-16,&produced,&consumed);
            if (done<0) {retire(p);return -1;}
            if (produced) {
                if (!f->gzip_close) {
                    char size[16];int length=snprintf(size,sizeof(size),"%zx\r\n",produced);
                    if (length<0 || (size_t)length>=sizeof(size) || queue_bytes(peer,size,(size_t)length)<0) return -1;
                }
                if (queue_bytes(peer,output,produced)<0) return -1;
                if (!f->gzip_close && queue_bytes(peer,"\r\n",2)<0) return -1;
            }
            if (done) {
                /* Trailer output may span the downstream block. Reuse the
                 * normal partial header writer before completing this reply;
                 * never reset its parser or admit the next reply early. */
                f->wire.len=f->wire_off=0;
                if (!f->gzip_close && (http_buffer_append(&f->wire,"0\r\n",3) ||
                    http_buffer_append(&f->wire,f->canonical.data,f->chunked?f->canonical.len:0) ||
                    http_buffer_append(&f->wire,"\r\n",2))) {retire(p);return -1;}
                http_gzip_free(f->gzip);f->gzip=NULL;
                continue;
            }
            if (produced || consumed) continue;
        }
        if (f->header_done && f->message_done && !f->gzip) {
            if (complete_message(e)<0) return 0;
            continue;
        }
        if (!e->input_len || (!f->response && p->wait_upgrade)) {
            /* Socket EOF is not parser EOF until all buffered input has been
             * consumed. Backpressure can leave a final partial block here. */
            if (!e->input_len && e->read_eof && f->header_done && !f->message_done) {
                llhttp_errno_t code=llhttp_finish(&f->parser);
                if ((code!=HPE_OK && code!=HPE_PAUSED) || !f->message_done) {
                    if (static_mode && !f->response && !f->local_options) {
                        p->requests[p->down_slot].close_client=1;
                        f->message_done=1;continue;
                    }
                    retire(p);return -1;
                }
                continue;
            }
            return 0;
        }
        if (!f->header_done) {
            if (!f->response && !f->header.len && p->request_count==REQUEST_QUEUE) return 0;
            struct http_buffer received;
            int complete=collect_header(e,&received);
            if (complete<0) { fail_http(p,f->response?502:431); return -1; }
            if (!complete) continue;
            if (f->response && !p->request_count) { fail_http(p,502); return -1; }
            int method=f->response?p->requests[p->request_head].method:0;
            if (f->response) {
                f->auto_gzip=p->requests[p->request_head].auto_gzip;
                f->gzip_close=p->requests[p->request_head].http10;
            }
            const char *client_ip=static_mode && !f->response?NULL:p->client_ip;
            int error=http_prepare_received_header(f,received,client_ip,method);
            if (error) { fail_http(p,error); return -1; }
            if (!f->response) {
                if (!static_mode && f->missing_host && !f->local_options) {
                    /* Transport supplies upstream authority for a valid
                     * HTTP/1.0 request without Host. Forwarded-Host retains
                     * the original empty value prepared by the header layer. */
                    f->wire.len-=2;
                    if (http_buffer_append(&f->wire,"Host: ",6) ||
                        http_buffer_append(&f->wire,upstream_authority,strlen(upstream_authority)) ||
                        http_buffer_append(&f->wire,"\r\n\r\n",4)) { fail_http(p,500);return -1; }
                }
                if (!static_mode && !f->local_options && p->up.fd<0 && connect_upstream(p)<0) {
                    fail_http(p,502);return -1;
                }
                unsigned tail=(p->request_head+p->request_count)%REQUEST_QUEUE;
                p->down_slot=tail;
                p->requests[tail]=(struct request){.method=f->method,
                    .close_client=!f->keep_alive,.upgrade=f->upgrade,
                    .local_options=f->local_options,.expect_continue=f->expect_continue,
                    .local_static=static_mode && !f->local_options,
                    .http10=f->parser.http_minor==0,.auto_gzip=f->auto_gzip};
                ++p->request_count;timer_update(p);
                if (static_mode && !f->local_options &&
                    (!f->keep_alive || f->expect_continue || f->method==HTTP_CONNECT ||
                     (!f->chunked && f->content_length>=256*1024))) {
                    p->requests[tail].close_client=1;
                    p->requests[tail].body_done=1;f->message_done=1;e->read_eof=1;
                }
                if (f->local_options || static_mode) {
                    f->wire.len=0;
                    if (service_head(p)<0) return -1;
                }
            } else {
                struct request *r=&p->requests[p->request_head];
                if (f->gzip && r->http10) {f->wire.data[7]='0';r->close_client=1;}
                if (f->dechunk) {
                    f->wire.data[7]='0';
                    f->body_sink=decoded_body;f->body_context=peer;
                    /* Unknown-length HTTP/1.0 bodies end with connection EOF.
                     * llhttp strips chunk syntax and trailers into the existing
                     * output block; HEAD and no-body statuses never emit body. */
                    if (r->method!=HTTP_HEAD && f->status!=204 && f->status!=304) r->close_client=1;
                }
                /* The origin speaks HTTP/1.1, but a fixed/close-delimited
                 * reply must retain the downstream client's HTTP/1.0 version. */
                if (r->http10 && !f->chunked && f->status>=200) {
                    if (f->wire.len<8) { fail_http(p,502);return -1; }
                    f->wire.data[7]='0';
                    if (!r->close_client && f->keep_alive) {
                        f->wire.len-=2;
                        if (http_buffer_append(&f->wire,"Connection: keep-alive\r\n\r\n",26)) {
                            fail_http(p,500);return -1;
                        }
                    }
                }
                if (f->status==101 && !r->upgrade) { fail_http(p,502);return -1; }
                if (f->status==100 && r->expect_continue) {
                    r->continue_sent=1;
                }
                if (f->status>=200 || f->status==101) r->response_started=1;
                timer_update(p);
            }
            continue;
        }
        size_t n=e->input_len;
        if (n>BUFFER_SIZE-peer->len) n=BUFFER_SIZE-peer->len;
        if (!n) return 0;
        if (!f->response && f->expect_continue &&
            !p->requests[p->down_slot].continue_sent &&
            !p->requests[p->down_slot].response_started) return 0;
        size_t used=0;
        if (http_parse_body(f,(char *)e->input+e->input_off,n,&used)<0) {
            if (static_mode && !f->response && !f->local_options) {
                p->requests[p->down_slot].close_client=1;
                f->message_done=1;e->read_eof=1;e->input_len=0;continue;
            }
            if (f->response) retire(p); else fail_http(p,400);
            return -1;
        }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
        if (!adopt_response_block(e,used))
#endif
        {
            if (used && !f->gzip && !f->dechunk && !f->local_options && !(static_mode && !f->response) && append_bytes(peer,e->input+e->input_off,used,
                !f->response || !f->coalesce_headers)<0) return -1;
            e->input_off+=used;
            e->input_len-=used;
        }
        if (f->local_options && f->body_bytes>4096) {
            p->requests[p->down_slot].close_client=1;
            f->message_done=1;e->read_eof=1;
        }
        if (static_mode && !f->response && !f->local_options && f->body_bytes>=256*1024 && !f->message_done) {
            p->requests[p->down_slot].close_client=1;
            f->message_done=1;e->read_eof=1;
        }
        if (!used && !f->message_done) { retire(p);return -1; }
    }
    return p->dead?-1:0;
}
#ifdef NATIVE_HTTP_TLS
static int advance_handshake(struct endpoint *e) {
    ERR_clear_error();
    int n=SSL_accept(e->tls);
    if (n==1) {
        e->handshake_wait=0;
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
        e->buffered_tls_read=SSL_has_pending(e->tls);
#endif
        e->pair->connect_deadline=0;
        timer_update(e->pair);
        return 1;
    }
    int error=SSL_get_error(e->tls,n);
    if (error!=SSL_ERROR_WANT_READ && error!=SSL_ERROR_WANT_WRITE) {
        retire(e->pair);
        return -1;
    }
    e->handshake_wait=error==SSL_ERROR_WANT_READ?EPOLLIN:EPOLLOUT;
    if (update(e,EPOLL_CTL_MOD)<0) retire(e->pair);
    return 0;
}
#endif
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#define handle handle_impl
#endif
static void handle(struct endpoint *e, uint32_t events) {
    struct pair *p=e->pair;
    if (p->dead) return;
#ifdef NATIVE_HTTP_TLS
    if (e->handshake_wait) {
        if (advance_handshake(e)<=0) return;
        events|=EPOLLIN;
    }
#endif
    if (e->connecting && (events&(EPOLLOUT|EPOLLERR|EPOLLHUP))) {
        int error=0;socklen_t size=sizeof(error);
        if (getsockopt(e->fd,SOL_SOCKET,SO_ERROR,&error,&size)<0 || error) {
            fail_http(p,502);(void)refresh(p);return;
        }
        e->connecting=0;
        p->connect_deadline=0;timer_update(p);
    }
    if (events&EPOLLERR) { retire(p);return; }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    int stage_after_quantum=0;
#endif
    uint32_t write_events=EPOLLOUT;
    uint32_t read_events=EPOLLIN|EPOLLRDHUP|EPOLLHUP;
#ifdef NATIVE_HTTP_TLS
    if (e->write_wait) {
        write_events=e->write_wait;
        read_events=0;
    } else if (e->read_wait==EPOLLOUT) read_events=EPOLLOUT|EPOLLRDHUP|EPOLLHUP;
#endif
    if (events&write_events) {
        e->write_blocked=0;
        if (flush(e)<0) return;
    }
    if (!p->closing && pump(e->peer)<0 && p->dead) return;
#ifdef NATIVE_HTTP_TLS
    /* A write retry may have completed above, making reads eligible again. */
    if (e->write_wait) read_events=0;
    else if (!read_events)
        read_events=(e->read_wait?e->read_wait:EPOLLIN)|EPOLLRDHUP|EPOLLHUP;
#endif
    if (!e->connecting && !e->read_eof && !p->closing && (events&read_events)) {
        /* Yield between large reads so ready peers can send their replies. */
        size_t read_budget=READ_BUDGET;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
        int continued=0, short_probe=0;
#endif
        while (read_budget && e->input_len<BUFFER_SIZE && !p->dead && !p->closing) {
            /* The current batch can still contain a stale origin EPOLLIN. */
            if (origin_waits_for_full_tls_block(e) && !(events&(EPOLLRDHUP|EPOLLHUP))) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
                size_t prefix=events==EPOLLIN?cached_origin_read_size(e):0;
                if (prefix && read_cached_origin_prefix(e,prefix)<0) return;
#endif
                break;
            }
            if (!e->input && !(e->input = buffer_get())) { retire(p); return; }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
            /* Leave room for ordinary response header expansion (e.g. Via)
             * in the same input block. Charge it to the original quantum. */
            const size_t header_headroom=64;
            if (unix_upstream_length && e==&p->up && !p->raw &&
                p->request_count==1 && p->down.tls && !e->input_off &&
                !e->input_len && !e->http.header_done && !e->http.header.len &&
                read_budget>header_headroom) {
                e->input_off=header_headroom;
                read_budget-=header_headroom;
            }
#endif
            if (e->input_off+e->input_len==BUFFER_SIZE) {
                memmove(e->input,e->input+e->input_off,e->input_len);e->input_off=0;
            }
            size_t available=BUFFER_SIZE-e->input_off-e->input_len;
            if (available>read_budget) available=read_budget;
            unsigned char *data=e->input+e->input_off+e->input_len;
#ifdef NATIVE_HTTP_TLS
            ssize_t n=e->tls?tls_io(e,data,available,0):recv(e->fd,data,available,0);
#else
            ssize_t n=recv(e->fd,data,available,0);
#endif
            if (n>0) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
                short_probe=0;
#endif
                read_budget-=(size_t)n;
#ifdef POOLED_UPSTREAMS
                if (e==&p->up)
                    e->last_origin_quantum=!read_budget && (size_t)n==available ? poll_sequence : 0;
#endif
                e->input_len+=(size_t)n;
                (void)pump(e);
#ifdef POOLED_UPSTREAMS
                /* A complete response may transfer this socket to the pool.
                 * No further read belongs to this former owner. */
                if (e->fd<0) break;
#endif
                if (!e->input_len) e->input_off=0;
                if (e==&p->down && p->wait_upgrade) break;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
                if (continued) break;
                if (!read_budget && (size_t)n==available) {
                    if (cache_after_origin_quantum(e,events)<0) return;
                    read_budget=queued_origin_allowance(e,events);
                    continued=read_budget!=0;
                    stage_after_quantum=!continued && e==&p->up && events==EPOLLIN;
                }
#endif
                /* EPOLLIN is level-triggered: a short read need not pay for a
                 * second recv(EAGAIN). More data schedules another event.
                 * Drain a signaled half-close so EOF is observed immediately. */
#ifdef NATIVE_HTTP_TLS
                if (e->tls) {
                    /* Drain OpenSSL's buffered records and signaled EOF.
                     * If the socket still has data, level-triggered EPOLLIN
                     * will report it without a speculative SSL_read. */
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
                    if (e->buffered_tls_read || (events&(EPOLLRDHUP|EPOLLHUP))) continue;
#else
                    if (SSL_has_pending(e->tls) || (events&(EPOLLRDHUP|EPOLLHUP))) continue;
#endif
                    break;
                }
#endif
                if ((size_t)n<available && !(events&(EPOLLRDHUP|EPOLLHUP))) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
                    /* Coalesce only bytes already available. One final
                     * nonblocking read distinguishes a producer pause from
                     * an immediately following fragment, within READ_BUDGET. */
                    if (e==&p->up && p->down.tls && e->http.coalesce_headers &&
                        e->http.content_length>=2*BUFFER_SIZE && read_budget &&
                        p->down.len && !p->down.ready && !p->down.pending_write &&
                        allow_short_origin_probe(e)) {
                        short_probe=1;
                        continue;
                    }
#endif
                    break;
                }
                continue;
            }
            if (!n) {
                e->read_eof=1;
                if (!p->raw) (void)pump(e);
                break;
            }
            if (errno==EINTR) continue;
            if (errno==EAGAIN || errno==EWOULDBLOCK) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
                if (short_probe) note_short_origin_miss(e);
#endif
                break;
            }
            retire(p);return;
        }
    }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#ifdef WRITE32_DIAGNOSTIC
    const uint64_t before_staging=deferred_origin_reads;
#endif
    if (stage_after_quantum && stage_queued_origin_read(e,32768)<0) return;
#endif
    if (!p->dead && !p->closing) { (void)pump(&p->down);(void)pump(&p->up); }
    if (!p->down.input_len) { p->down.input_off=0;buffer_put(&p->down.input); }
    if (!p->up.input_len) { p->up.input_off=0;buffer_put(&p->up.input); }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    /* Flush parsed partial replies at the end of a read event. A fixed
     * Content-Length does not mean the origin will immediately produce more
     * bytes: waiting for a minimum block can withhold headers and body chunks.
     * Full blocks still transfer ownership in pump; pending retries stay exact. */
    const struct http_frame *response=&p->up.http;
    if (!p->dead && !p->raw && !p->closing && p->down.tls &&
        response->coalesce_headers &&
        p->down.len && !p->down.ready && !p->down.pending_write)
        p->down.ready=p->down.len;
#endif
    /* Flush only the ready prefix. A partial ordinary response may follow a
     * completed reply in the same block; it must neither delay that reply nor
     * cause an EPOLLOUT spin. Full blocks flush in pump; streams are immediate. */
    if (!p->dead && flush(&p->down) < 0) return;
    if (!p->dead && !p->closing && flush(&p->up) < 0) return;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536 && defined(WRITE32_DIAGNOSTIC)
    if (deferred_origin_reads!=before_staging && !p->dead && !p->up.input_len && !p->down.len)
        ++immediate_origin_prefixes;
#endif
    if (!p->dead) (void)refresh(p);
}
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#undef handle
static void handle(struct endpoint *e, uint32_t events) {
    tls_dispatch_client=unix_upstream_length && tls_dispatch_in_busy_batch ? &e->pair->down : NULL;
    tls_dispatch_remaining=TLS_DISPATCH_BYTES;
    tls_dispatch_latched=0;
    handle_impl(e,events);
    tls_dispatch_client=NULL;
}
#endif
#ifdef POOLED_UPSTREAMS
static int first_origin_response_ready(const struct upstream_ref *r, uint32_t events) {
    if (events!=EPOLLIN || r->dead || !r->owner) return 0;
    const struct endpoint *up=r->owner;
    const struct pair *p=up->pair;
    if (up!=&p->up || up->fd<0 || up->connecting || up->read_eof || up->input_len ||
        up->http.header_done || up->http.header.len || p->dead || p->raw || p->closing ||
        p->request_count!=1 || !p->down.tls || p->down.len || p->down.write_wait ||
        p->down.pending_write) return 0;
    const struct request *request=&p->requests[p->request_head];
    return request->method==HTTP_GET && request->body_done && !request->response_started;
}
/* A ready origin that already exhausted a read quantum can skip the rest
 * of one batch. Its next read still uses the ordinary byte budget. */
static uint64_t origin_body_turn(const struct upstream_ref *r, uint32_t events) {
    if (events!=EPOLLIN || r->dead || !r->owner) return 0;
    const struct endpoint *up=r->owner;
    const struct pair *p=up->pair;
    const struct endpoint *down=&p->down;
    if (!up->last_origin_quantum || up!=&p->up || up->fd<0 || up->connecting ||
        up->read_eof || up->input_len || p->dead || p->raw || p->closing ||
        p->request_count!=1 || !down->tls || down->len || down->write_blocked ||
        down->write_wait || down->pending_write || !up->http.coalesce_headers ||
        up->http.content_length<2*BUFFER_SIZE || !up->http.body_bytes ||
        up->http.body_bytes>=up->http.content_length) return 0;
    const struct request *request=&p->requests[p->request_head];
    return request->method==HTTP_GET && request->body_done && request->response_started
        ? up->last_origin_quantum : 0;
}

#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
/* After existing peers have run, reuse the batch's unspent staging turn
 * for one origin that consumed a full read quantum in this batch. */
static struct endpoint *stage_origin_batch_tail(const struct epoll_event *events, int count) {
    if (count<3 || !origin_read_staging_available || origin_tls_backpressure) return NULL;
    for (int i=0; i<count; ++i) {
        uintptr_t tag=(uintptr_t)events[i].data.ptr;
        if (!(tag&1u)) continue;
        struct upstream_ref *ref=(void *)(tag&~(uintptr_t)1u);
        if (origin_body_turn(ref,events[i].events)!=poll_sequence) continue;
        struct endpoint *up=ref->owner;
        return stage_queued_origin_read(up,16384)>0 ? up : NULL;
    }
    return NULL;
}

static void flush_batch_tail_origin(struct endpoint *up) {
    struct pair *p=up->pair;
    struct endpoint *down=&p->down;
#ifdef WRITE32_DIAGNOSTIC
    ++batch_tail_origin_prefixes;
#endif
    if (pump(up)<0) return;
    if (!up->input_len) {
        up->input_off=0;
        buffer_put(&up->input);
    }
    if (!p->dead && !p->closing) {
        if (down->len && !down->ready && !down->pending_write)
            down->ready=down->len;
        if (flush(down)<0) return;
    }
    if (!p->dead) (void)refresh(p);
}
#endif

static void handle_io(void *pointer,uint32_t events) {
    if (!((uintptr_t)pointer&1u)) {handle(pointer,events);return;}
    struct upstream_ref *r=(void *)((uintptr_t)pointer&~(uintptr_t)1u);
    if (r->dead) return;
    if (r->owner) {handle(r->owner,events);return;}
    if (r->idle && (events&(EPOLLIN|EPOLLRDHUP|EPOLLHUP|EPOLLERR))) {
        unsigned char byte;ssize_t n;
        do {n=recv(r->fd,&byte,1,MSG_PEEK|MSG_DONTWAIT);} while(n<0 && errno==EINTR);
        if (n>=0 || (errno!=EAGAIN && errno!=EWOULDBLOCK) ||
            (events&(EPOLLRDHUP|EPOLLHUP|EPOLLERR))) pool_close(r);
    }
}
#endif
static void nodelay(int fd) {
    int one = 1;
    (void)setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
}
static int connect_upstream(struct pair *p) {
#ifdef POOLED_UPSTREAMS
    int method=p->down.http.method;
    if ((method==HTTP_GET || method==HTTP_HEAD) && pool_take(&p->up))
        return update(&p->up,EPOLL_CTL_MOD);
#endif
    int family = unix_upstream_length ? AF_UNIX : AF_INET;
    p->up.fd=socket(family,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0);
    if (p->up.fd<0) return -1;
#ifdef POOLED_UPSTREAMS
    struct upstream_ref *reference=calloc(1,sizeof(*reference));
    if (!reference) {close_upstream(&p->up);return -1;}
    reference->owner=&p->up;reference->fd=p->up.fd;p->up.reference=reference;
#endif
    if (family == AF_INET) nodelay(p->up.fd);
    const struct sockaddr *target = family == AF_UNIX
        ? (const struct sockaddr *)&unix_upstream : (const struct sockaddr *)&upstream;
    socklen_t target_length = family == AF_UNIX ? unix_upstream_length : sizeof(upstream);
    if (connect(p->up.fd,target,target_length)<0) {
        if (errno!=EINPROGRESS) return -1;
        p->up.connecting=1;
        // Match Caddy's default HTTP transport dial timeout, without a knob.
        p->connect_deadline=monotonic_ms()+3000;
        timer_link(p);
    }
    return update(&p->up,EPOLL_CTL_ADD);
}
static int client_address(const struct sockaddr_storage *address, socklen_t length,
                          char *output, size_t size) {
    if (address->ss_family==AF_INET && length>=sizeof(struct sockaddr_in)) {
        const struct sockaddr_in *v4=(const struct sockaddr_in *)address;
        return inet_ntop(AF_INET,&v4->sin_addr,output,size)?0:-1;
    }
    if (address->ss_family!=AF_INET6 || length<sizeof(struct sockaddr_in6)) return -1;
    const struct sockaddr_in6 *v6=(const struct sockaddr_in6 *)address;
    if (IN6_IS_ADDR_V4MAPPED(&v6->sin6_addr))
        return inet_ntop(AF_INET,&v6->sin6_addr.s6_addr[12],output,size)?0:-1;
    /* Caddy removes an IPv6 zone before setting X-Forwarded-For. */
    return inet_ntop(AF_INET6,&v6->sin6_addr,output,size)?0:-1;
}
static void accept_clients(void) {
    /* Bound each accept batch so established connections cannot starve. */
    for (int count = 0; count < EVENT_BATCH; ++count) {
        struct sockaddr_storage client;socklen_t client_len=sizeof(client);
        int down = accept4(listener, (struct sockaddr *)&client, &client_len, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (down < 0) {
            if (errno == EINTR) { --count; continue; }
            if (errno != EAGAIN && errno != EWOULDBLOCK) perror("accept4");
            return;
        }
        if (pair_count >= MAX_PAIRS) { close(down); continue; }
        struct pair *p = calloc(1, sizeof(*p));
        if (!p) { close(down); continue; }
        p->down = (struct endpoint){.pair=p, .peer=&p->up, .fd=down};
        p->up = (struct endpoint){.pair=p, .peer=&p->down, .fd=-1};
        http_frame_init(&p->down.http,0);http_frame_init(&p->up.http,1);
        if (client_address(&client,client_len,p->client_ip,sizeof(p->client_ip))<0) { http_frame_free(&p->down.http);http_frame_free(&p->up.http);close(down);free(p);continue; }
        p->next = pairs; if (pairs) pairs->prev = p; pairs = p; ++pair_count;
        /* Idle and locally handled requests do not need an origin socket. */
        nodelay(down);
#ifdef NATIVE_HTTP_TLS
        if (tls_context) {
#if BUFFER_SIZE == 65536
            /* Limit queued unsent ciphertext per socket, without altering
             * retry semantics. */
#ifdef WRITE32_TEST_SNDBUF
            int test_send_buffer=4096;
            if (setsockopt(down,SOL_SOCKET,SO_SNDBUF,&test_send_buffer,sizeof(test_send_buffer))<0) {retire(p);continue;}
#else
            /* Limit queued TCP memory, including data awaiting TCP ACKs. */
            int send_buffer=64*1024;
            if (setsockopt(down,SOL_SOCKET,SO_SNDBUF,&send_buffer,sizeof(send_buffer))<0) {
                retire(p);continue;
            }
#endif
            /* Per HTTP accepted socket only. VPN/control/origin algorithms
             * and the namespace default remain unchanged. */
            const char congestion[]="cubic";
            if (setsockopt(down,IPPROTO_TCP,TCP_CONGESTION,congestion,sizeof(congestion))<0) {
                retire(p);continue;
            }
            unsigned notsent_lowat=65536;
            if (setsockopt(down,IPPROTO_TCP,TCP_NOTSENT_LOWAT,&notsent_lowat,sizeof(notsent_lowat))<0) {
                retire(p);continue;
            }
#endif
            p->down.tls=SSL_new(tls_context);
            if (!p->down.tls || SSL_set_fd(p->down.tls,down)!=1) { retire(p);continue; }
            p->down.http.secure_upstream_headers=1;
            p->down.handshake_wait=EPOLLIN;
            p->connect_deadline=monotonic_ms()+3000;
            timer_link(p);
        }
#endif
        if (update(&p->down,EPOLL_CTL_ADD)<0) retire(p);
    }
}
static int port(const char *value) {
    char *end; errno = 0; long n = strtol(value, &end, 10);
    if (errno || *end || n < 1 || n > 65535) return -1;
    return (int)n;
}
static int descriptor(const char *value) {
    if (!*value) return -1;
    for (const char *p=value;*p;++p) if (*p<'0' || *p>'9') return -1;
    char *end;errno=0;long n=strtol(value,&end,10);
    if (errno || *end || n>INT_MAX) return -1;
    return (int)n;
}
static int adopt_listener(int fd) {
    int type=0,domain=0,protocol=0,accepting=0;socklen_t size=sizeof(int);
    if (getsockopt(fd,SOL_SOCKET,SO_TYPE,&type,&size)<0 || type!=SOCK_STREAM ||
        getsockopt(fd,SOL_SOCKET,SO_DOMAIN,&domain,&size)<0 || (domain!=AF_INET && domain!=AF_INET6) ||
        getsockopt(fd,SOL_SOCKET,SO_PROTOCOL,&protocol,&size)<0 || protocol!=IPPROTO_TCP ||
        getsockopt(fd,SOL_SOCKET,SO_ACCEPTCONN,&accepting,&size)<0 || !accepting) return -1;
    int flags=fcntl(fd,F_GETFD),status=fcntl(fd,F_GETFL);
    if (flags<0 || status<0 || fcntl(fd,F_SETFD,flags|FD_CLOEXEC)<0 ||
        fcntl(fd,F_SETFL,status|O_NONBLOCK)<0) return -1;
    return 0;
}
static int adopt_control(int fd) {
    int type,domain;socklen_t size=sizeof(int);
    struct sockaddr_storage peer;socklen_t peer_size=sizeof(peer);
    if (getsockopt(fd,SOL_SOCKET,SO_TYPE,&type,&size)<0 || type!=SOCK_SEQPACKET ||
        getsockopt(fd,SOL_SOCKET,SO_DOMAIN,&domain,&size)<0 || domain!=AF_UNIX ||
        getpeername(fd,(struct sockaddr *)&peer,&peer_size)<0) return -1;
    int flags=fcntl(fd,F_GETFD);
    return flags<0?-1:fcntl(fd,F_SETFD,flags|FD_CLOEXEC);
}
static int acknowledge(int fd, char command) {
    ssize_t sent;
    do { sent=send(fd,&command,1,MSG_NOSIGNAL|MSG_DONTWAIT); } while (sent<0 && errno==EINTR);
    return sent==1?0:-1;
}
/* The controller keeps its own listener reference. A pause is reversible;
 * draining relinquishes this worker's copy without shutting down that socket. */
static int control_command(int fd, int *accepting, uint64_t *drain_until) {
    char command;
    ssize_t received;
    do { received=recv(fd,&command,1,MSG_TRUNC|MSG_DONTWAIT); } while (received<0 && errno==EINTR);
    if (received<0 && (errno==EAGAIN || errno==EWOULDBLOCK)) return 0;
    if (received!=1) return -1;
    if (command=='D') {
        if (epoll_ctl(ep,EPOLL_CTL_DEL,listener,NULL)<0) return -1;
        close(listener); listener=-1; *accepting=0;
        *drain_until=monotonic_ms()+DRAIN_TIMEOUT_MS;
    } else if (command=='A' || command=='P') {
        int enable=command=='A';
        if (enable!=*accepting) {
            struct epoll_event event={.events=enable?EPOLLIN:0,.data.ptr=&listener_marker};
            if (epoll_ctl(ep,EPOLL_CTL_MOD,listener,&event)<0) return -1;
            *accepting=enable;
        }
    } else return -1;
    return acknowledge(fd,command);
}
static int load_static(int fd) {
    struct stat info;
    if (fstat(fd,&info)<0 || !S_ISREG(info.st_mode) || info.st_size<1 || info.st_size>2049) return -1;
    unsigned char data[2049];size_t size=(size_t)info.st_size,used=0;
    while (used<size) {
        ssize_t n=read(fd,data+used,size-used);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return -1;
        used+=(size_t)n;
    }
    if (data[0]>2 || ((size==1)!=(data[0]==0))) return -1;
    static_type=data[0];static_length=size-1;
    memcpy(static_body,data+1,static_length);static_mode=1;
    return 0;
}
static void service_timers(uint64_t now) {
    for (struct pair *p=timers,*next;p;p=next) {
        next=p->timer_next;
        if (timer_deadline(p)>now) continue;
        timer_remove(p);
        if (p->connect_deadline && p->connect_deadline<=now) {
#ifdef NATIVE_HTTP_TLS
            if (p->down.handshake_wait) { retire(p);continue; }
#endif
            fail_http(p,502);
        }
        else (void)service_head(p);
        if (!p->dead && !p->closing) { (void)pump(&p->down);(void)pump(&p->up); }
        if (!p->dead && flush(&p->down)<0) continue;
        if (!p->dead && !p->closing && flush(&p->up)<0) continue;
        if (!p->dead) (void)refresh(p);
    }
}
#ifdef NATIVE_HTTP_TLS
static int select_http1(SSL *ssl,const unsigned char **selected,unsigned char *selected_len,
                        const unsigned char *offers,unsigned offers_len,void *arg) {
    static const unsigned char protocols[]={8,'h','t','t','p','/','1','.','1'};
    unsigned char *match=NULL;
    (void)ssl;
    (void)arg;
    if (SSL_select_next_proto(&match,selected_len,protocols,sizeof(protocols),offers,offers_len)!=OPENSSL_NPN_NEGOTIATED)
        return SSL_TLSEXT_ERR_ALERT_FATAL;
    *selected=match;
    return SSL_TLSEXT_ERR_OK;
}

static int match_certificate_name(SSL *ssl,int *alert,void *arg) {
    (void)arg;
    X509 *certificate=SSL_get_certificate(ssl);
    const char *name=SSL_get_servername(ssl,TLSEXT_NAMETYPE_host_name);
    int match=0;
    if (name) {
        size_t length=strlen(name);
        if (length && name[length-1]=='.') --length;
        if (length && name[0]!='.')
            match=X509_check_host(certificate,name,length,
                X509_CHECK_FLAG_NEVER_CHECK_SUBJECT|X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS,NULL);
    } else {
        struct sockaddr_storage local;
        socklen_t length=sizeof(local);
        char address[INET6_ADDRSTRLEN];
        if (getsockname(SSL_get_fd(ssl),(struct sockaddr *)&local,&length)==0 &&
            client_address(&local,length,address,sizeof(address))==0)
            match=X509_check_ip_asc(certificate,address,0);
    }
    if (match==1) return SSL_TLSEXT_ERR_OK;
    *alert=SSL_AD_UNRECOGNIZED_NAME;
    return SSL_TLSEXT_ERR_ALERT_FATAL;
}
static SSL_CTX *load_tls_context(const char *certificate,const char *key) {
    SSL_CTX *ctx=SSL_CTX_new(TLS_server_method());
    if (!ctx) return NULL;
    SSL_CTX_set_mode(ctx,SSL_MODE_ACCEPT_MOVING_WRITE_BUFFER|SSL_MODE_RELEASE_BUFFERS);
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
    if (!SSL_CTX_set_read_ahead(ctx,1) || !SSL_CTX_set_default_read_buffer_len(ctx,512)) {
        SSL_CTX_free(ctx);
        return NULL;
    }
#endif
    SSL_CTX_set_num_tickets(ctx,0);
    SSL_CTX_set_alpn_select_cb(ctx,select_http1,NULL);
    SSL_CTX_set_tlsext_servername_callback(ctx,match_certificate_name);
    if (!SSL_CTX_set_min_proto_version(ctx,TLS1_3_VERSION) ||
        !SSL_CTX_set_max_proto_version(ctx,TLS1_3_VERSION) ||
        !SSL_CTX_use_certificate_chain_file(ctx,certificate) ||
        !SSL_CTX_use_PrivateKey_file(ctx,key,SSL_FILETYPE_PEM) ||
        !SSL_CTX_check_private_key(ctx)) {
        SSL_CTX_free(ctx);
        return NULL;
    }
    X509 *leaf=SSL_CTX_get0_certificate(ctx);
    if (!leaf || X509_cmp_current_time(X509_get0_notBefore(leaf))>=0 ||
        X509_cmp_current_time(X509_get0_notAfter(leaf))<=0) {
        SSL_CTX_free(ctx);
        return NULL;
    }
    return ctx;
}
#endif
int main(int argc, char **argv) {
#ifdef NATIVE_HTTP_TLS
    /* Bound unused blocks for the listener group, not separately per process.
     * Live connection buffers remain owned until their bytes are consumed. */
    const char *workers = getenv("BEDOLAGA_HTTP_WORKER_COUNT");
    if (workers && strcmp(workers,"1") && strcmp(workers,"2")) {
        fprintf(stderr,"invalid managed HTTP worker count\n"); return 2;
    }
#if BUFFER_SIZE == 65536
    if (workers && workers[0]=='2') buffer_cache_limit /= 2;
#endif
    const char *slot = getenv("BEDOLAGA_HTTP_WORKER_INDEX");
    if (slot && (strcmp(slot,"0") && strcmp(slot,"1"))) {
        fprintf(stderr,"invalid managed HTTP worker index\n"); return 2;
    }
    if (slot && slot[0]=='1' && (!workers || workers[0]!='2')) {
        fprintf(stderr,"managed HTTP worker index exceeds group\n"); return 2;
    }
    int pin_worker=1;
#if BUFFER_SIZE == 65536
    int adaptive_worker=0;
    const char *cpu_policy=getenv("BEDOLAGA_HTTP_WORKER_CPU_POLICY");
    if (cpu_policy) {
        if (!strcmp(cpu_policy,"shared")) pin_worker=0;
        else if (!strcmp(cpu_policy,"adaptive")) adaptive_worker=1;
        else if (strcmp(cpu_policy,"pinned")) {
            fprintf(stderr,"invalid managed HTTP worker CPU policy\n"); return 2;
        }
    }
#endif
    if (pin_worker && slot && workers && workers[0]=='2') {
        cpu_set_t allowed, selected;
        if (sched_getaffinity(0,sizeof(allowed),&allowed)<0) {
            perror("sched_getaffinity"); return 2;
        }
        /* Only split an explicitly two-CPU group. Broader CPU sets retain
         * their scheduler policy instead of selecting arbitrary host cores. */
        if (CPU_COUNT(&allowed)==2) {
            int ordinal=0;
            CPU_ZERO(&selected);
            for (int cpu=0;cpu<CPU_SETSIZE;++cpu) {
                if (CPU_ISSET(cpu,&allowed) && ordinal++==slot[0]-'0') {
                    CPU_SET(cpu,&selected);break;
                }
            }
#if BUFFER_SIZE == 65536
            if (adaptive_worker) {
                worker_affinity.shared=allowed;
                worker_affinity.preferred=selected;
                worker_affinity.enabled=1;
            } else
#endif
            if (sched_setaffinity(0,sizeof(selected),&selected)<0) {
                perror("sched_setaffinity"); return 2;
            }
        }
    }
#endif

    int control=-1;
    if (argc>=3 && !strcmp(argv[argc-2],"--control-fd")) {
        control=descriptor(argv[argc-1]);
        if (control<0) return 2;
        argc-=2;
    }
    int local=argc==4 && !strcmp(argv[1],"--static-fd");
    int inherited=argc==5 && !strcmp(argv[1],"--listen-fd");
#ifdef NATIVE_HTTP_TLS
    int tls_mode=argc==7 && !strcmp(argv[1],"--tls-fd");
    const char *certificate=NULL,*key=NULL;
    if (tls_mode) {
        certificate=argv[5];key=argv[6];
        tls_context=load_tls_context(certificate,key);
        if (!tls_context) { ERR_print_errors_fp(stderr);return 2; }
        argc-=2;
    }
    inherited=inherited || tls_mode;
#endif
    if (!inherited && argc!=4) { fprintf(stderr, "usage: relay LISTEN_PORT UPSTREAM_IP UPSTREAM_PORT or relay --listen-fd FD UPSTREAM_IP UPSTREAM_PORT\n"); return 2; }
    if (control>=0 && ((!local && !inherited) || adopt_control(control)<0)) return 2;
    const char *upstream_ip=local?"127.0.0.1":argv[inherited?3:2];
    int listen_value=inherited || local?descriptor(argv[2]):port(argv[1]);
    int upstream_port=local?1:port(argv[inherited?4:3]);
    int body_fd=local?descriptor(argv[3]):-1;
    if (listen_value < 0 || (local && (body_fd<0 || load_static(body_fd)<0)) || upstream_port < 0 || inet_pton(AF_INET, upstream_ip, &upstream.sin_addr) != 1)
        return 2;
    if (local) close(body_fd);
    upstream.sin_family = AF_INET; upstream.sin_port = htons((uint16_t)upstream_port);
    int authority_len=snprintf(upstream_authority,sizeof(upstream_authority),"%s:%d",upstream_ip,upstream_port);
    if (authority_len<0 || (size_t)authority_len>=sizeof(upstream_authority)) return 2;
    /* Private lab option. The HTTP Host fallback stays independent of transport. */
    const char *unix_path = getenv("BEDOLAGA_LAB_HTTP_UNIX_ORIGIN");
    if (unix_path) {
        size_t length = strlen(unix_path);
        if (local || unix_path[0]!='/' || length>=sizeof(unix_upstream.sun_path)) {
            fprintf(stderr, "invalid Unix origin path\n");
            return 2;
        }
        unix_upstream.sun_family = AF_UNIX;
        memcpy(unix_upstream.sun_path,unix_path,length+1);
        unix_upstream_length = (socklen_t)(offsetof(struct sockaddr_un,sun_path)+length+1);
    }
    signal(SIGPIPE, SIG_IGN); signal(SIGINT, stop); signal(SIGTERM, stop);
#ifdef NATIVE_HTTP_TLS
    sigset_t reload_signals;
    sigemptyset(&reload_signals);
    sigaddset(&reload_signals,SIGHUP);
    if (tls_mode && sigprocmask(SIG_BLOCK,&reload_signals,NULL)<0) return 1;
#endif
    if (inherited || local) {
        listener=listen_value;
        if (adopt_listener(listener)<0) { fprintf(stderr,"inherited descriptor must be a listening IPv4/IPv6 TCP socket\n");return 2; }
    } else {
        listener = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (listener < 0) { perror("socket"); return 1; }
        int one = 1; setsockopt(listener, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
        struct sockaddr_in address = {.sin_family=AF_INET, .sin_addr.s_addr=htonl(INADDR_ANY), .sin_port=htons((uint16_t)listen_value)};
        if (bind(listener, (struct sockaddr *)&address, sizeof(address)) < 0 || listen(listener, 4096) < 0) {
            perror("listen"); close(listener); return 1;
        }
    }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    /* Select the HTTP algorithm on the listener before managed readiness,
     * so future children start in Cubic rather than switching from BBR after
     * their handshake. The accepted-socket setter remains an idempotent
     * fallback for connections queued before the worker became ready. */
    if (tls_context) {
        const char congestion[]="cubic";
        if (setsockopt(listener,IPPROTO_TCP,TCP_CONGESTION,congestion,sizeof(congestion))<0) {
            perror("HTTP listener congestion control");close(listener);return 1;
        }
    }
#endif
    ep = epoll_create1(EPOLL_CLOEXEC);
    if (ep < 0) { perror("epoll_create1"); close(listener); return 1; }
    int accepting=control<0, control_marker;
    struct epoll_event event = {.events=accepting?EPOLLIN:0, .data.ptr=&listener_marker};
    if (epoll_ctl(ep, EPOLL_CTL_ADD, listener, &event) < 0) { perror("epoll_ctl"); close(ep); close(listener); return 1; }
    if (control>=0) {
        struct epoll_event channel={.events=EPOLLIN,.data.ptr=&control_marker};
        if (epoll_ctl(ep,EPOLL_CTL_ADD,control,&channel)<0 || acknowledge(control,'R')<0) {
            close(ep); close(listener); close(control); return 1;
        }
    }
#ifdef NATIVE_HTTP_TLS
    int reload_fd=-1,reload_marker,reload_tls=0;
    if (tls_mode) {
        reload_fd=signalfd(-1,&reload_signals,SFD_NONBLOCK|SFD_CLOEXEC);
        struct epoll_event event={.events=EPOLLIN,.data.ptr=&reload_marker};
        if (reload_fd<0 || epoll_ctl(ep,EPOLL_CTL_ADD,reload_fd,&event)<0) return 1;
    }
#endif
    struct epoll_event events[EVENT_BATCH];
    int exit_status = 0;
    uint64_t drain_until=0;
    while (!stopping) {
#ifdef NATIVE_HTTP_TLS
        if (reload_tls) {
            reload_tls=0;
            SSL_CTX *next=load_tls_context(certificate,key);
            if (next) {
                SSL_CTX *old=tls_context;
                tls_context=next;
                SSL_CTX_free(old);
                fprintf(stderr,"TLS certificate reload accepted\n");
            } else {
                ERR_clear_error();
                fprintf(stderr,"TLS certificate reload rejected\n");
            }
        }
#endif
        int timeout=timer_timeout();
#ifdef POOLED_UPSTREAMS
        timeout=pool_timeout(timeout);
#endif
        if (drain_until) {
            uint64_t now=monotonic_ms();
            if (!pair_count || now>=drain_until) break;
            int remaining=(int)(drain_until-now);
            if (timeout<0 || remaining<timeout) timeout=remaining;
        }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
        /* Re-enter epoll sooner while at least one Unix HTTPS stream waits
         * to retry a large TLS write. Idle and ordinary batches stay at four. */
        int poll_limit=poll_event_limit(tls_mode);
#ifdef WRITE32_DIAGNOSTIC
        if (origin_tls_backpressure) ++backpressure_polls;
        if (poll_limit==3) ++single_pending_poll_batches;
#endif
#else
        const int poll_limit=EVENT_BATCH;
#endif
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
        if (worker_affinity.enabled && worker_affinity.pinned)
            timeout=worker_affinity_poll_timeout(timeout);
#endif
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
        /* The kernel cannot report TLS records that are already in userspace. */
        if (tls_ready_first) timeout=0;
#endif
        int n = epoll_wait(ep, events, poll_limit, timeout);
        if (n < 0) {
            if (errno == EINTR) continue;
            perror("epoll_wait"); exit_status = 1; break;
        }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#ifdef WRITE32_DIAGNOSTIC
        if (poll_limit<EVENT_BATCH) {
            if (n==poll_limit) ++capped_batch_count;
            if ((uint64_t)n>max_capped_batch) max_capped_batch=(uint64_t)n;
        }
#endif
        singleton_dispatch=n==1;
        tls_dispatch_in_busy_batch=n>=3;
        tls_dispatch_tail=NULL;
        batch_full_write_available=0;
        if (n>0) ++poll_sequence;
        /* Resume blocked client writes before processing more origin reads
         * from the same epoll batch. A retry still uses its original bytes. */
        unsigned char dispatched[EVENT_BATCH]={0};
        int admit_first_origin=unix_upstream_length && n>1;
        int tls_retry_dispatched=0;
        for (int i=0; i<n; ++i) {
            void *ptr=events[i].data.ptr;
            if (ptr==&control_marker || ptr==&reload_marker) admit_first_origin=0;
            if (ptr==&listener_marker || ptr==&control_marker || ptr==&reload_marker ||
                ((uintptr_t)ptr&1u)) continue;
            struct endpoint *client=ptr;
            if (client!=&client->pair->down || client->pair->dead || !client->tls ||
                !(client->write_wait&events[i].events)) continue;
            dispatched[i]=1;
            tls_retry_dispatched=1;
            handle(client,events[i].events);
        }
        /* A large fresh write can replace two 32 KiB calls. Allow only one
         * in an ordinary batch and let pending writes keep their exact size. */
        batch_full_write_available=admit_first_origin && !tls_retry_dispatched;
        origin_read_staging_available=batch_full_write_available;
        if (admit_first_origin) {
            int selected=-1;
            uint64_t oldest=0;
            /* Prefer one waiting first response. With none ready, choose
             * the oldest large response that previously used its full turn. */
            for (int i=0; i<n; ++i) {
                uintptr_t tag=(uintptr_t)events[i].data.ptr;
                if (!(tag&1u)) continue;
                struct upstream_ref *ref=(void *)(tag&~(uintptr_t)1u);
                if (first_origin_response_ready(ref,events[i].events)) {
                    selected=i;
                    oldest=0;
                    break;
                }
                uint64_t turn=origin_body_turn(ref,events[i].events);
                if (turn && (!oldest || turn<oldest)) {
                    selected=i;
                    oldest=turn;
                }
            }
            if (selected>=0) {
                uintptr_t tag=(uintptr_t)events[selected].data.ptr;
                struct upstream_ref *ref=(void *)(tag&~(uintptr_t)1u);
                dispatched[selected]=1;
                if (oldest) ref->owner->last_origin_quantum=0;
#ifdef WRITE32_DIAGNOSTIC
                if (oldest) ++body_origin_dispatches;
                else ++first_origin_dispatches;
#endif
                /* A first response can spend the entire read quantum too.
                 * Give the selected origin the same single continuation
                 * whether it just delivered headers or was already streaming. */
                if (n==2 && poll_limit==4 && !tls_retry_dispatched &&
                    events[1-selected].data.ptr!=&listener_marker)
                    extra_origin_turn=ref->owner;
                first_origin_continuation_selected=extra_origin_turn && !oldest;
                handle(ref->owner,events[selected].events);
                extra_origin_turn=NULL;
                first_origin_continuation_selected=0;
            }
        }
#endif
        for (int i = 0; i < n; ++i) {
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
            if (dispatched[i]) continue;
#endif
#ifdef NATIVE_HTTP_TLS
            if (events[i].data.ptr == &reload_marker) {
                struct signalfd_siginfo information;
                if (read(reload_fd,&information,sizeof(information))==(ssize_t)sizeof(information))
                    reload_tls=1;
                continue;
            }
#endif
            if (events[i].data.ptr == &listener_marker) {
                if (accepting) accept_clients();
            } else if (events[i].data.ptr == &control_marker) {
                if (control_command(control,&accepting,&drain_until)<0) { exit_status=1; break; }
                if (drain_until) { close(control); control=-1; }
            } else {
#ifdef POOLED_UPSTREAMS
                handle_io(events[i].data.ptr,events[i].events);
#else
                handle(events[i].data.ptr,events[i].events);
#endif
            }
        }
        if (exit_status) break;
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536 && defined(POOLED_UPSTREAMS)
        if (!flush_tls_dispatch_tail()) {
            struct endpoint *tail=stage_origin_batch_tail(events,n);
            if (tail) flush_batch_tail_origin(tail);
        }
#endif
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
#ifdef NATIVE_HTTP_TLS_READ_AHEAD
        /* Poll kernel events and run timers between bounded userspace turns. */
        tls_dispatch_in_busy_batch=0;
        for (unsigned i=0; i<4 && tls_ready_first; ++i) {
            struct pair *p=tls_ready_first;
            remove_tls_ready(p);
            handle(&p->down,EPOLLIN);
        }
#endif
        if (worker_affinity.enabled) update_worker_affinity(monotonic_ms(),(unsigned)n);
#endif
        service_timers(monotonic_ms());
#ifdef POOLED_UPSTREAMS
        pool_expire(monotonic_ms());
#endif
        free_retired();
    }
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536
    if (worker_affinity.enabled) {
        uint64_t pinned_ms=worker_affinity.pinned_total_ms;
        if (worker_affinity.pinned) pinned_ms+=monotonic_ms()-worker_affinity.pinned_since_ms;
        fprintf(stderr,"{\"worker_affinity_switches\":{\"pinned\":%u,\"shared\":%u,\"pinned_ms\":%llu}}\n",
                worker_affinity.pins,worker_affinity.shares,(unsigned long long)pinned_ms);
        fprintf(stderr,"{\"worker_affinity_pressure\":{\"samples\":%u,\"releases\":%u,\"unavailable\":%d}}\n",
                worker_pressure.samples,worker_pressure.releases,worker_pressure.unavailable);
    }
    if (worker_pressure.fd>=0) close(worker_pressure.fd);
#endif
    while (pairs) retire(pairs);
#ifdef POOLED_UPSTREAMS
    while (idle_first) pool_close(idle_first);
#endif
    free_retired(); close(ep);
    if (listener>=0) close(listener);
    if (control>=0) close(control);
#ifdef NATIVE_HTTP_TLS
    if (reload_fd>=0) close(reload_fd);
#endif
    while (buffer_cache) {
        struct buffer_block *b=buffer_cache;
        buffer_cache=b->next; buffer_release(b);
    }
#ifdef NATIVE_HTTP_TLS
    SSL_CTX_free(tls_context);
#endif
#if defined(NATIVE_HTTP_TLS) && BUFFER_SIZE == 65536 && defined(WRITE32_DIAGNOSTIC)
    fprintf(stderr,"{\"batch_tail_origin_prefixes\":%llu}\n",(unsigned long long)batch_tail_origin_prefixes);
    fprintf(stderr,"{\"tls_dispatch_yields\":%llu}\n",(unsigned long long)tls_dispatch_yields);
    fprintf(stderr,"{\"tls_dispatch_tail_writes\":%llu,\"tls_dispatch_tail_bytes\":%llu}\n",
            (unsigned long long)tls_dispatch_tail_writes,(unsigned long long)tls_dispatch_tail_bytes);
    fprintf(stderr,"{\"tls_dispatch_tail_mask_skips\":%llu}\n",
            (unsigned long long)tls_dispatch_tail_mask_skips);
    fprintf(stderr,"{\"initial_small_adoptions\":0,\"initial_large_adoptions\":%llu}\n",
            (unsigned long long)initial_large_adoptions);
    fprintf(stderr,"{\"complete_response_small_writes\":%llu,\"complete_response_large_writes\":%llu}\n",
            (unsigned long long)complete_response_small_writes,(unsigned long long)complete_response_large_writes);
    fprintf(stderr,"{\"direct_origin_headers\":%llu}\n",(unsigned long long)direct_origin_headers);
    fprintf(stderr,"write32 caps=%llu retries=%llu\n",(unsigned long long)write32_caps,(unsigned long long)write32_retries);
    fprintf(stderr,"{\"first_origin_dispatches\":%llu}\n",
            (unsigned long long)first_origin_dispatches);
    fprintf(stderr,"{\"body_origin_dispatches\":%llu}\n",
            (unsigned long long)body_origin_dispatches);
    fprintf(stderr,"{\"multi_batch_full_writes\":%llu}\n",
            (unsigned long long)multi_batch_full_writes);
    fprintf(stderr,"{\"two_event_origin_continuations\":%llu,\"first_origin_continuations\":%llu}\n",
            (unsigned long long)two_event_origin_continuations,(unsigned long long)first_origin_continuations);
    fprintf(stderr,"{\"short_origin_probe_misses\":%llu,\"short_origin_probe_skips\":%llu}\n",
            (unsigned long long)short_origin_misses,(unsigned long long)short_origin_skips);
    fprintf(stderr,"{\"short_origin_ready_skips\":%llu}\n",
            (unsigned long long)short_origin_ready_skips);
    fprintf(stderr,"{\"capped_batch_count\":%llu,\"max_capped_batch\":%llu}\n",
            (unsigned long long)capped_batch_count,(unsigned long long)max_capped_batch);
    fprintf(stderr,"{\"cached_origin_read_count\":%llu,\"cached_origin_read_32k\":%llu,\"max_cached_origin_reads\":%llu,\"max_cached_origin_bytes\":%llu}\n",
            (unsigned long long)cached_origin_read_count,(unsigned long long)cached_origin_read_32k,
            (unsigned long long)max_cached_origin_reads,(unsigned long long)max_cached_origin_bytes);
    fprintf(stderr,"{\"deferred_origin_reads\":%llu,\"immediate_origin_prefixes\":%llu}\n",
            (unsigned long long)deferred_origin_reads,(unsigned long long)immediate_origin_prefixes);
    fprintf(stderr,"{\"cached_origin_quantum_reads\":%llu}\n",(unsigned long long)cached_origin_quantum_reads);
    fprintf(stderr,"{\"backpressure_polls\":%llu,\"backpressure_left\":%u,\"single_pending_poll_batches\":%llu}\n",
            (unsigned long long)backpressure_polls,origin_tls_backpressure,
            (unsigned long long)single_pending_poll_batches);
    fprintf(stderr,"{\"full_writes_deferred_under_pressure\":%llu}\n",
            (unsigned long long)full_writes_deferred_under_pressure);
    fprintf(stderr,"{\"full_write_cooldown\":true,\"starts\":%llu,\"caps\":%llu}\n",
            (unsigned long long)write64_cooldown_started,(unsigned long long)write64_cooldown_caps);
    fprintf(stderr,"{\"full_tls_write\":true,\"new\":%llu,\"retries\":%llu,\"wide_write_bytes\":%u}\n",
            (unsigned long long)write64_new,(unsigned long long)write64_retries,WIDE_TLS_WRITE_SIZE);
    fprintf(stderr,"{\"body_transfer\":\"prefix\",\"matches\":%llu,\"payload_bytes\":%llu}\n",
            (unsigned long long)prefix_adoptions,(unsigned long long)prefix_adopted_bytes);
#endif
    return exit_status;
}
