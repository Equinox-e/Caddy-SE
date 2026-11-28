#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <netinet/tcp.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
#include <event2/buffer.h>
#include <event2/bufferevent.h>
#include <event2/bufferevent_ssl.h>
#include <event2/event.h>
#include <event2/listener.h>
#include <nghttp2/nghttp2.h>
#include <llhttp.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>

enum { origin_capacity=64, header_capacity=64, header_bytes=16384,
       origin_header_limit=header_bytes+2*header_capacity, origin_inline_header_bytes=512,
       origin_read_size=16384, body_high=65536, body_low=32768,
       output_limit=65536, client_capacity=128, data_batch=16384,
       request_body_limit=65536, request_body_slots=64, client_request_body_slots=16 };

struct proxy;
struct client;
struct stream;
struct field {
    nghttp2_rcbuf *name;
    nghttp2_rcbuf *value;
};
struct origin_field {
    uint16_t name_offset, value_offset;
};
_Static_assert(origin_header_limit < UINT16_MAX,"response header offsets must fit in uint16_t");

struct origin {
    struct bufferevent *bev;
    struct stream *inflight;
    llhttp_t parser;
    struct origin_field headers[header_capacity];
    char inline_headers[origin_inline_header_bytes];
    char *header_overflow;
    size_t overflow_capacity;
    size_t used,header_count;
    uint64_t deadline_ms;
    bool head,headers_done,complete,paused,eof;
};
struct proxy {
    struct event_base *base;
    SSL_CTX *tls;
    nghttp2_session_callbacks *session_callbacks;
    struct evconnlistener *listener;
    struct event *control_event;
    struct client *connections;
    int control;
    bool draining, failed;
    struct in_addr origin_address;
    unsigned short port;
    unsigned clients,busy_request_bodies;
    struct origin origins[origin_capacity];
};
struct client {
    struct proxy *proxy;
    struct client *next, **prev;
    struct bufferevent *bev;
    nghttp2_session *session;
    struct event *batch_timer;
    struct stream *streams;
    unsigned busy_request_bodies;
    char peer[INET_ADDRSTRLEN];
};
struct stream {
    struct client *client;
    struct stream *next, **prev;
    struct origin *origin;
    struct evbuffer *body,*request_body;
    int32_t id;
    nghttp2_rcbuf *method, *path, *host;
    struct field headers[header_capacity];
    size_t fields, bytes, deferred_min;
    bool invalid, submitted, accepts_body, expect;
    const char *request_rejection;
    bool response_started, response_complete, deferred, batch_body, flush_partial;
};

/* Keep the normal DATA limit for streaming responses and batches. */
static nghttp2_ssize response_frame_length(nghttp2_session *session, uint8_t type,
        int32_t stream_id, int32_t connection_window, int32_t stream_window,
        uint32_t peer_frame_size, void *userdata) {
    (void)type; (void)connection_window; (void)stream_window;
    (void)peer_frame_size; (void)userdata;
    struct stream *s=nghttp2_session_get_stream_user_data(session,stream_id);
    const size_t maximum=16384;
    if (s && s->response_complete && !s->batch_body && s->body) {
        size_t available=evbuffer_get_length(s->body);
        if (available<maximum) return (nghttp2_ssize)(available ? available : 1);
    }
    return (nghttp2_ssize)maximum;
}

static bool named(const uint8_t *s, size_t len, const char *name) {
    return strlen(name)==len && !memcmp(s,name,len);
}

static bool hop_header(const char *name) {
    static const char *const names[]={
        "connection","keep-alive","proxy-connection","proxy-authenticate",
        "proxy-authorization","transfer-encoding","upgrade","te","trailer"
    };
    for (size_t i=0;i<sizeof(names)/sizeof(names[0]);i++)
        if (!strcasecmp(name,names[i])) return true;
    return false;
}

static void close_origin(struct origin *origin) {
    if (origin->bev) bufferevent_free(origin->bev);
    origin->bev=NULL;
    if (!origin->inflight) {
        free(origin->header_overflow);
        origin->header_overflow=NULL;
        origin->overflow_capacity=0;
    }
}

static void detach_origin(struct stream *s,bool reuse) {
    struct origin *o=s->origin;
    if (!o) return;
    o->inflight=NULL;
    s->origin=NULL;
    if (!reuse || !o->bev) close_origin(o);
}

static void free_request_body(struct stream *s) {
    if (!s->request_body) return;
    evbuffer_free(s->request_body);
    s->request_body=NULL;
    s->client->busy_request_bodies--;
    s->client->proxy->busy_request_bodies--;
}

static void release_request_headers(struct stream *s) {
    if (s->method) nghttp2_rcbuf_decref(s->method);
    if (s->path) nghttp2_rcbuf_decref(s->path);
    if (s->host) nghttp2_rcbuf_decref(s->host);
    s->method=s->path=s->host=NULL;
    for (size_t i=0;i<s->fields;i++) {
        nghttp2_rcbuf_decref(s->headers[i].name);
        nghttp2_rcbuf_decref(s->headers[i].value);
    }
    s->fields=0;
}

static void release_stream(struct stream *s) {
    free_request_body(s);
    if (s->client) {
        *s->prev=s->next;
        if (s->next) s->next->prev=s->prev;
        s->client=NULL;
    }
    detach_origin(s,s->response_complete);
    release_request_headers(s);
    if (s->body) evbuffer_free(s->body);
    free(s);
}

static void release_client(struct client *c) {
    struct proxy *p=c->proxy;
    if (c->batch_timer) event_free(c->batch_timer);
    if (c->session) nghttp2_session_del(c->session);
    while (c->streams) release_stream(c->streams);
    bufferevent_free(c->bev);
    *c->prev=c->next;
    if (c->next) c->next->prev=c->prev;
    p->clients--;
    free(c);
    if (p->draining && !p->clients) event_base_loopbreak(p->base);
}

static int flush_client(struct client *c) {
    struct evbuffer *output=bufferevent_get_output(c->bev);
    while (evbuffer_get_length(output)<output_limit) {
        const uint8_t *bytes;
        nghttp2_ssize n=nghttp2_session_mem_send2(c->session,&bytes);
        if (n<0) return -1;
        if (!n) break;
        /* Keep small response headers and DATA in the same output chain. */
        if (n>=9 && n<=384 && bytes[3]==NGHTTP2_HEADERS &&
            !(bytes[4]&NGHTTP2_FLAG_END_STREAM) && !evbuffer_get_length(output))
            (void)evbuffer_expand(output,1536);
        if (evbuffer_add(output,bytes,(size_t)n)) return -1;
    }
    return 0;
}

static int resume_body(struct stream *s) {
    s->deferred=false;
    return nghttp2_session_resume_data(s->client->session,s->id);
}

static void flush_partial_bodies(evutil_socket_t fd,short events,void *arg) {
    (void)fd; (void)events;
    struct client *c=arg;
    bool ready=false;
    for (struct stream *s=c->streams;s;s=s->next) {
        if (!s->deferred || !s->body || !evbuffer_get_length(s->body)) continue;
        s->flush_partial=true;
        if (resume_body(s)) {
            release_client(c);
            return;
        }
        ready=true;
    }
    if (ready && flush_client(c)) release_client(c);
}

static int arm_batch_timer(struct client *c) {
    if (!c->batch_timer)
        c->batch_timer=evtimer_new(c->proxy->base,flush_partial_bodies,c);
    if (!c->batch_timer) return -1;
    if (evtimer_pending(c->batch_timer,NULL)) return 0;
    const struct timeval delay={0,1000};
    return evtimer_add(c->batch_timer,&delay);
}

static nghttp2_nv make_header(const char *name, const char *value) {
    return (nghttp2_nv){(uint8_t *)name,(uint8_t *)value,strlen(name),strlen(value),NGHTTP2_NV_FLAG_NONE};
}

static uint64_t monotonic_ms(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC_COARSE,&now)) abort();
    return (uint64_t)now.tv_sec*1000+(uint64_t)now.tv_nsec/1000000;
}

static nghttp2_ssize provide_body(nghttp2_session *session,int32_t id,uint8_t *bytes,
                                 size_t size,uint32_t *flags,nghttp2_data_source *source,void *ctx) {
    (void)session; (void)id; (void)ctx;
    struct stream *s=source->ptr;
    size_t available=s->body ? evbuffer_get_length(s->body) : 0;
    size_t minimum=1;
    if (s->batch_body && !s->flush_partial)
        minimum=size<data_batch ? size : data_batch;
    s->flush_partial=false;
    if (!s->response_complete && available<minimum) {
        if (available && arm_batch_timer(s->client))
            return NGHTTP2_ERR_TEMPORAL_CALLBACK_FAILURE;
        s->deferred=true;
        s->deferred_min=minimum;
        return NGHTTP2_ERR_DEFERRED;
    }
    int n=s->body ? evbuffer_remove(s->body,bytes,size) : 0;
    if (n<0) return NGHTTP2_ERR_TEMPORAL_CALLBACK_FAILURE;
    size_t pending=s->body ? evbuffer_get_length(s->body) : 0;
    if (s->response_complete) {
        if (!pending) {
            *flags|=NGHTTP2_DATA_FLAG_EOF;
            detach_origin(s,true);
        }
    } else {
        struct origin *o=s->origin;
        if (o && o->paused && pending<=body_low) {
            if (bufferevent_enable(o->bev,EV_READ))
                return NGHTTP2_ERR_TEMPORAL_CALLBACK_FAILURE;
            o->paused=false;
            o->deadline_ms=monotonic_ms()+5000;
            if (o->eof || evbuffer_get_length(bufferevent_get_input(o->bev)))
                bufferevent_trigger(o->bev,EV_READ,BEV_OPT_DEFER_CALLBACKS|BEV_TRIG_IGNORE_WATERMARKS);
        }
    }
    return n;
}

static int simple_response(struct stream *s,const char *status) {
    nghttp2_nv headers[]={make_header(":status",status),make_header("content-length","0")};
    return nghttp2_submit_response2(s->client->session,s->id,headers,2,NULL);
}

static char *origin_header_data(struct origin *o) {
    return o->header_overflow ? o->header_overflow : o->inline_headers;
}

static char *reserve_origin_headers(struct origin *o,size_t required) {
    size_t capacity=o->header_overflow ? o->overflow_capacity : sizeof(o->inline_headers);
    if (required<=capacity) return origin_header_data(o);
    do {
        capacity*=2;
    } while (capacity<required);
    if (capacity>origin_header_limit) capacity=origin_header_limit;
    char *data=realloc(o->header_overflow,capacity);
    if (!data) return NULL;
    if (!o->overflow_capacity) memcpy(data,o->inline_headers,o->used);
    o->header_overflow=data;
    o->overflow_capacity=capacity;
    return data;
}

static int append_origin_header(llhttp_t *parser,const char *data,size_t len,bool field) {
    struct origin *o=parser->data;
    if (o->headers_done) return 0;
    if (len>=origin_header_limit-o->used || o->header_count==header_capacity-1) return HPE_USER;
    char *storage=reserve_origin_headers(o,o->used+len+1);
    if (!storage) return HPE_USER;
    struct origin_field *header=&o->headers[o->header_count];
    uint16_t *start=field ? &header->name_offset : &header->value_offset;
    // Zero means no callback has supplied bytes yet. Offsets survive realloc.
    if (!*start) *start=(uint16_t)(o->used+1);
    if (field) {
        for (size_t i=0;i<len;i++) {
            char ch=data[i];
            storage[o->used++]=(ch>='A'&&ch<='Z')?(char)(ch+'a'-'A'):ch;
        }
    } else {
        memcpy(storage+o->used,data,len);
        o->used+=len;
    }
    return 0;
}

static int origin_field(llhttp_t *p,const char *data,size_t len) {
    return append_origin_header(p,data,len,true);
}

static int origin_value(llhttp_t *p,const char *data,size_t len) {
    return append_origin_header(p,data,len,false);
}

static int origin_field_end(llhttp_t *p) {
    struct origin *o=p->data;
    if (o->headers_done) return 0;
    if (o->used==origin_header_limit) return HPE_USER;
    char *storage=reserve_origin_headers(o,o->used+1);
    if (!storage) return HPE_USER;
    storage[o->used++]='\0';
    return 0;
}

static int origin_value_end(llhttp_t *p) {
    struct origin *o=p->data;
    if (o->headers_done) return 0;
    if (o->header_count==header_capacity-1 || o->used==origin_header_limit) return HPE_USER;
    struct origin_field *header=&o->headers[o->header_count];
    if (!header->name_offset) return HPE_USER;
    char *storage=reserve_origin_headers(o,o->used+1);
    if (!storage) return HPE_USER;
    if (!header->value_offset) header->value_offset=(uint16_t)(o->used+1);
    storage[o->used++]='\0';
    o->header_count++;
    return 0;
}

static int origin_headers_end(llhttp_t *p) {
    struct origin *o=p->data;
    o->headers_done=true;
    unsigned status=llhttp_get_status_code(p);
    if (status<200 || status>599 || llhttp_get_upgrade(p)) return HPE_USER;
    const char *storage=origin_header_data(o);
    for (size_t i=0;i<o->header_count;i++) {
        const struct origin_field *h=&o->headers[i];
        const char *name=storage+h->name_offset-1;
        const char *value=storage+h->value_offset-1;
        if (!strcmp(name,"connection") && strcasecmp(value,"close") && strcasecmp(value,"keep-alive"))
            return HPE_USER;
    }
    o->inflight->batch_body=!o->head && (p->flags&F_CONTENT_LENGTH) && p->content_length>body_high;
    return o->head ? 1 : 0;
}

static int origin_body(llhttp_t *p,const char *data,size_t len) {
    struct origin *o=p->data;
    struct stream *s=o->inflight;
    if (!len) return 0;
    if (!s->body && !(s->body=evbuffer_new())) return HPE_USER;
    return evbuffer_add(s->body,data,len) ? HPE_USER : 0;
}

static int origin_message_end(llhttp_t *p) {
    struct origin *o=p->data;
    o->complete=true;
    return HPE_PAUSED;
}

static const llhttp_settings_t origin_settings={
    .on_header_field=origin_field,
    .on_header_value=origin_value,
    .on_header_field_complete=origin_field_end,
    .on_header_value_complete=origin_value_end,
    .on_headers_complete=origin_headers_end,
    .on_body=origin_body,
    .on_message_complete=origin_message_end,
};

static int submit_origin_response(struct stream *s) {
    struct origin *o=s->origin;
    unsigned status=llhttp_get_status_code(&o->parser);
    char code[4];
    snprintf(code,sizeof(code),"%u",status);
    nghttp2_nv headers[header_capacity];
    size_t count=1;
    headers[0]=make_header(":status",code);
    const char *storage=origin_header_data(o);
    for (size_t i=0;i<o->header_count;i++) {
        const struct origin_field *h=&o->headers[i];
        const char *name=storage+h->name_offset-1;
        const char *value=storage+h->value_offset-1;
        if (!hop_header(name)) headers[count++]=make_header(name,value);
    }
    bool body=!o->head && status!=204 && status!=304 &&
        (!s->response_complete || (s->body && evbuffer_get_length(s->body)));
    nghttp2_data_provider2 provider={{.ptr=s},provide_body};
    int result=nghttp2_submit_response2(s->client->session,s->id,headers,count,body?&provider:NULL);
    if (result) return result;
    s->response_started=true;
    if (!body && s->response_complete) detach_origin(s,true);
    return 0;
}

static void flush_origin_response(struct stream *s,int result) {
    struct client *c=s->client;
    if (!result && s->deferred) {
        size_t pending=s->body ? evbuffer_get_length(s->body) : 0;
        if (s->response_complete || pending>=s->deferred_min) result=resume_body(s);
        else if (pending) result=arm_batch_timer(c);
    }
    if (result || flush_client(c)) release_client(c);
}

static void finish_origin(struct origin *o,bool success,bool reuse) {
    struct stream *s=o->inflight;
    if (!reuse) close_origin(o);
    if (!s) return;
    if (success) {
        // Keep the origin slot until the buffered body has been consumed.
        // This bounds queued response data even for many stalled streams.
        s->response_complete=true;
        int result=s->response_started ? 0 : submit_origin_response(s);
        flush_origin_response(s,result);
        return;
    }
    detach_origin(s,false);
    int result=s->response_started
        ? nghttp2_submit_rst_stream(s->client->session,NGHTTP2_FLAG_NONE,s->id,NGHTTP2_INTERNAL_ERROR)
        : simple_response(s,"502");
    // Reset supersedes any deferred DATA.
    s->deferred=false;
    flush_origin_response(s,result);
}

static void expire_origins(evutil_socket_t fd,short events,void *arg) {
    (void)fd; (void)events;
    struct proxy *p=arg;
    uint64_t now=monotonic_ms();
    for (size_t i=0;i<origin_capacity;i++) {
        struct origin *o=&p->origins[i];
        if (o->inflight && !o->inflight->response_complete && !o->paused &&
            now>=o->deadline_ms) finish_origin(o,false,false);
    }
}

static void finish_origin_eof(struct origin *o) {
    llhttp_errno_t result=llhttp_finish(&o->parser);
    finish_origin(o,(result==HPE_OK || result==HPE_PAUSED) && o->complete,false);
}

static void read_origin(struct bufferevent *bev,void *arg) {
    struct origin *o=arg;
    struct stream *s=o->inflight;
    if (!s || s->response_complete) {
        close_origin(o);
        return;
    }
    if (o->paused) return;
    struct evbuffer *input=bufferevent_get_input(bev);
    size_t len=evbuffer_get_length(input);
    if (!len) {
        if (o->eof) finish_origin_eof(o);
        return;
    }
    if (len>origin_read_size) len=origin_read_size;
    const char *data=(const char *)evbuffer_pullup(input,(ev_ssize_t)len);
    if (!data) {
        finish_origin(o,false,false);
        return;
    }
    llhttp_errno_t result=llhttp_execute(&o->parser,data,len);
    if (result==HPE_OK) {
        evbuffer_drain(input,len);
        if (o->eof && !evbuffer_get_length(input)) {
            finish_origin_eof(o);
            return;
        }
        if (!o->headers_done) return;
        o->deadline_ms=monotonic_ms()+5000;
        if (s->body && evbuffer_get_length(s->body)>=body_high) {
            if (bufferevent_disable(bev,EV_READ)) {
                finish_origin(o,false,false);
                return;
            }
            o->paused=true;
        }
        int submit=s->response_started ? 0 : submit_origin_response(s);
        flush_origin_response(s,submit);
        return;
    }
    bool success=result==HPE_PAUSED && o->complete && llhttp_get_error_pos(&o->parser)==data+len &&
        evbuffer_get_length(input)==len;
    bool reuse=success && !o->eof && !evbuffer_get_length(bufferevent_get_output(bev)) &&
        llhttp_should_keep_alive(&o->parser);
    if (reuse) evbuffer_drain(input,len);
    finish_origin(o,success,reuse);
}

static void origin_event(struct bufferevent *bev,short events,void *arg) {
    struct origin *o=arg;
    if (events&BEV_EVENT_CONNECTED) return;
    if (o->inflight && o->inflight->response_complete) {
        close_origin(o);
        return;
    }
    if (events&BEV_EVENT_EOF && o->inflight) {
        o->eof=true;
        if (o->paused) return;
        read_origin(bev,o);
        return;
    }
    finish_origin(o,false,false);
}

static bool connect_origin(struct proxy *p,struct origin *o) {
    o->bev=bufferevent_socket_new(p->base,-1,BEV_OPT_CLOSE_ON_FREE);
    if (!o->bev) return false;
    bufferevent_setwatermark(o->bev,EV_READ,0,origin_read_size);
    bufferevent_setcb(o->bev,read_origin,NULL,origin_event,o);
    struct sockaddr_in addr={.sin_family=AF_INET,.sin_port=htons(p->port),
                             .sin_addr=p->origin_address};
    if (bufferevent_enable(o->bev,EV_READ|EV_WRITE) ||
        bufferevent_socket_connect(o->bev,(struct sockaddr *)&addr,sizeof(addr))) {
        close_origin(o);
        return false;
    }
    int yes=1;
    setsockopt(bufferevent_getfd(o->bev),IPPROTO_TCP,TCP_NODELAY,&yes,sizeof(yes));
    return true;
}

static bool omit_input(const char *name) {
    return hop_header(name) || !strcasecmp(name,"host") || !strcasecmp(name,"content-length")
        || !strcasecmp(name,"x-forwarded-for") || !strcasecmp(name,"x-forwarded-proto")
        || !strcasecmp(name,"x-forwarded-host") || !strcasecmp(name,"forwarded");
}

static int send_origin_request(struct origin *origin,const char *request,size_t bytes,bool reused) {
    /* An empty output queue lets a small request reuse the established socket
       without waiting for a separate writable event. Keep any unwritten bytes
       in the ordinary bufferevent queue. */
    if (reused && bytes<=2048 && !evbuffer_get_length(bufferevent_get_output(origin->bev))) {
        ssize_t sent=send(bufferevent_getfd(origin->bev),request,bytes,MSG_DONTWAIT|MSG_NOSIGNAL);
        if (sent>0) {
            if ((size_t)sent==bytes) return 0;
            request+=sent;
            bytes-=(size_t)sent;
        } else if (sent<0 && errno!=EAGAIN && errno!=EWOULDBLOCK && errno!=EINTR) {
            return -1;
        }
    }
    return bufferevent_write(origin->bev,request,bytes);
}

static int dispatch(struct stream *s) {
    if (s->submitted) return 0;
    s->submitted=true;
    if (s->request_rejection) return simple_response(s,s->request_rejection);
    if (s->invalid || !s->path || !s->host || !s->method)
        return simple_response(s,"400");
    const char *path=(const char *)nghttp2_rcbuf_get_buf(s->path).base;
    const char *host=(const char *)nghttp2_rcbuf_get_buf(s->host).base;
    const char *method=(const char *)nghttp2_rcbuf_get_buf(s->method).base;
    if (path[0]!='/' || strpbrk(path," \t")) return simple_response(s,"400");
    bool head=!strcmp(method,"HEAD");
    if (!head && !s->accepts_body && strcmp(method,"GET")) return simple_response(s,"405");
    struct proxy *p=s->client->proxy;
    struct origin *origin=p->origins;
    while (origin<p->origins+origin_capacity && origin->inflight) origin++;
    if (origin==p->origins+origin_capacity) return simple_response(s,"503");
    char request[header_bytes+1024];
    int n=snprintf(request,sizeof(request),"%s %s HTTP/1.1\r\nHost: %s\r\nX-Forwarded-For: %s\r\n"
       "X-Forwarded-Proto: https\r\nX-Forwarded-Host: %s\r\n",method,path,host,
       s->client->peer,host);
    if (n<0 || (size_t)n>=sizeof(request)) return simple_response(s,"400");
    size_t used=(size_t)n;
    for (size_t i=0;i<s->fields;i++) {
        const struct field *h=&s->headers[i];
        nghttp2_vec name=nghttp2_rcbuf_get_buf(h->name);
        if (omit_input((const char *)name.base)) continue;
        nghttp2_vec value=nghttp2_rcbuf_get_buf(h->value);
        if (name.len+value.len+6>sizeof(request)-used) return simple_response(s,"400");
        memcpy(request+used,name.base,name.len);
        used+=name.len;
        memcpy(request+used,": ",2);
        used+=2;
        memcpy(request+used,value.base,value.len);
        used+=value.len;
        memcpy(request+used,"\r\n",2);
        used+=2;
    }
    if (s->accepts_body) {
        size_t body_length=s->request_body ? evbuffer_get_length(s->request_body) : 0;
        n=snprintf(request+used,sizeof(request)-used,"Content-Length: %zu\r\n",body_length);
        if (n<0 || (size_t)n>=sizeof(request)-used) return simple_response(s,"400");
        used+=(size_t)n;
    }
    if (sizeof(request)-used<2) return simple_response(s,"400");
    memcpy(request+used,"\r\n",2);
    used+=2;
    release_request_headers(s);
    bool reuse_for_direct_write=origin->bev && !s->request_body;
    if (!origin->bev && !connect_origin(p,origin)) return simple_response(s,"502");
    if (send_origin_request(origin,request,used,reuse_for_direct_write) ||
        (s->request_body && bufferevent_write_buffer(origin->bev,s->request_body))) {
        close_origin(origin);
        return simple_response(s,"502");
    }
    free_request_body(s);
    llhttp_init(&origin->parser,HTTP_RESPONSE,&origin_settings);
    origin->parser.data=origin;
    origin->used=origin->header_count=0;
    origin->head=head;
    origin->headers_done=origin->complete=origin->paused=origin->eof=false;
    memset(origin->headers,0,sizeof(origin->headers));
    s->origin=origin;
    origin->inflight=s;
    origin->deadline_ms=monotonic_ms()+5000;
    return 0;
}

static int begin_headers(nghttp2_session *session,const nghttp2_frame *frame,void *arg) {
    if (frame->headers.cat!=NGHTTP2_HCAT_REQUEST) return 0;
    struct client *c=arg;
    struct stream *s=calloc(1,sizeof(*s));
    if (!s) return NGHTTP2_ERR_CALLBACK_FAILURE;
    s->client=c;
    s->id=frame->hd.stream_id;
    s->next=c->streams;
    s->prev=&c->streams;
    if (s->next) s->next->prev=&s->next;
    c->streams=s;
    if (nghttp2_session_set_stream_user_data(session,s->id,s)) {
        release_stream(s);
        return NGHTTP2_ERR_CALLBACK_FAILURE;
    }
    return 0;
}

static int receive_header(nghttp2_session *session,const nghttp2_frame *frame,nghttp2_rcbuf *name_ref,
                          nghttp2_rcbuf *value_ref,uint8_t flags,void *arg) {
    (void)flags; (void)arg;
    struct stream *s=nghttp2_session_get_stream_user_data(session,frame->hd.stream_id);
    if (!s || s->invalid || frame->headers.cat!=NGHTTP2_HCAT_REQUEST) return 0;
    nghttp2_vec name_vec=nghttp2_rcbuf_get_buf(name_ref), value_vec=nghttp2_rcbuf_get_buf(value_ref);
    const uint8_t *name=name_vec.base, *value=value_vec.base;
    size_t namelen=name_vec.len, valuelen=value_vec.len;
    s->bytes+=namelen+valuelen;
    if (s->bytes>header_bytes || s->fields==header_capacity) {
        s->invalid=true;
        return 0;
    }
    nghttp2_rcbuf **slot=NULL;
    if (named(name,namelen,":method")) {
        slot=&s->method;
        s->accepts_body=named(value,valuelen,"POST") || named(value,valuelen,"PUT") ||
                        named(value,valuelen,"PATCH") || named(value,valuelen,"DELETE");
    } else if (named(name,namelen,":path")) slot=&s->path;
    else if (named(name,namelen,":authority")) slot=&s->host;
    if (slot) {
        if (*slot) { s->invalid=true; return 0; }
        nghttp2_rcbuf_incref(value_ref);
        *slot=value_ref;
    } else if (namelen && name[0]!=':') {
        if (named(name,namelen,"expect")) s->expect=true;
        struct field *field=&s->headers[s->fields++];
        nghttp2_rcbuf_incref(name_ref);
        nghttp2_rcbuf_incref(value_ref);
        field->name=name_ref;
        field->value=value_ref;
    }
    return 0;
}

static int receive_frame(nghttp2_session *session,const nghttp2_frame *frame,void *arg) {
    (void)arg;
    if (frame->hd.type!=NGHTTP2_HEADERS && frame->hd.type!=NGHTTP2_DATA) return 0;
    struct stream *s=nghttp2_session_get_stream_user_data(session,frame->hd.stream_id);
    if (!s || s->submitted) return 0;
    if (frame->hd.type==NGHTTP2_HEADERS && s->accepts_body) {
        if (frame->headers.cat!=NGHTTP2_HCAT_REQUEST) s->invalid=true;
        else if (s->expect) {
            s->submitted=true;
            return simple_response(s,"417") ? NGHTTP2_ERR_CALLBACK_FAILURE : 0;
        }
    }
    if (!(frame->hd.flags&NGHTTP2_FLAG_END_STREAM)) return 0;
    return dispatch(s) ? NGHTTP2_ERR_CALLBACK_FAILURE : 0;
}

static int receive_data(nghttp2_session *session,uint8_t flags,int32_t id,const uint8_t *data,
                        size_t len,void *arg) {
    (void)flags; (void)arg;
    struct stream *s=nghttp2_session_get_stream_user_data(session,id);
    if (!s || !len || s->submitted || s->invalid || s->request_rejection) return 0;
    if (!s->accepts_body) {
        s->invalid=true;
        return 0;
    }
    size_t pending=s->request_body ? evbuffer_get_length(s->request_body) : 0;
    if (len>request_body_limit-pending) {
        free_request_body(s);
        s->request_rejection="413";
        return 0;
    }
    if (!s->request_body) {
        struct client *c=s->client;
        struct proxy *p=c->proxy;
        if (c->busy_request_bodies>=client_request_body_slots || p->busy_request_bodies>=request_body_slots ||
            !(s->request_body=evbuffer_new())) {
            s->request_rejection="503";
            return 0;
        }
        c->busy_request_bodies++;
        p->busy_request_bodies++;
    }
    return evbuffer_add(s->request_body,data,len) ? NGHTTP2_ERR_CALLBACK_FAILURE : 0;
}

static int close_stream(nghttp2_session *session,int32_t id,uint32_t error,void *arg) {
    (void)error; (void)arg;
    struct stream *s=nghttp2_session_get_stream_user_data(session,id);
    if (s) release_stream(s);
    return 0;
}

static int init_session_callbacks(struct proxy *p) {
    nghttp2_session_callbacks *callbacks;
    if (nghttp2_session_callbacks_new(&callbacks)) return -1;
    nghttp2_session_callbacks_set_on_begin_headers_callback(callbacks,begin_headers);
    nghttp2_session_callbacks_set_on_header_callback2(callbacks,receive_header);
    nghttp2_session_callbacks_set_on_frame_recv_callback(callbacks,receive_frame);
    nghttp2_session_callbacks_set_on_data_chunk_recv_callback(callbacks,receive_data);
    nghttp2_session_callbacks_set_on_stream_close_callback(callbacks,close_stream);
    nghttp2_session_callbacks_set_data_source_read_length_callback2(callbacks,response_frame_length);
    p->session_callbacks=callbacks;
    return 0;
}

static int init_session(struct client *c) {
    int result=nghttp2_session_server_new(&c->session,c->proxy->session_callbacks,c);
    if (result) return -1;
    nghttp2_settings_entry settings[]={
        {NGHTTP2_SETTINGS_MAX_CONCURRENT_STREAMS,64},
        {NGHTTP2_SETTINGS_MAX_HEADER_LIST_SIZE,header_bytes},
    };
    return nghttp2_submit_settings(c->session,NGHTTP2_FLAG_NONE,settings,2);
}

static void client_read(struct bufferevent *bev,void *arg) {
    struct client *c=arg;
    if (!c->session) return;
    struct evbuffer *input=bufferevent_get_input(bev);
    while (evbuffer_get_length(input)) {
        size_t size=evbuffer_get_length(input);
        if (size>16384) size=16384;
        const uint8_t *bytes=evbuffer_pullup(input,(ev_ssize_t)size);
        if (!bytes) { release_client(c); return; }
        nghttp2_ssize used=nghttp2_session_mem_recv2(c->session,bytes,size);
        if (used<=0) { release_client(c); return; }
        evbuffer_drain(input,(size_t)used);
    }
    if (flush_client(c)) release_client(c);
}

static void client_write(struct bufferevent *bev,void *arg) {
    struct client *c=arg;
    if (!c->session) return;
    if (flush_client(c) ||
        (c->proxy->draining && !nghttp2_session_want_read(c->session) &&
         !nghttp2_session_want_write(c->session) &&
         !evbuffer_get_length(bufferevent_get_output(bev)))) release_client(c);
}

static void client_event(struct bufferevent *bev,short events,void *arg) {
    struct client *c=arg;
    if (events&BEV_EVENT_CONNECTED) {
        SSL *ssl=bufferevent_openssl_get_ssl(bev);
        const unsigned char *protocol;
        unsigned int length;
        SSL_get0_alpn_selected(ssl,&protocol,&length);
        if (length!=2 || memcmp(protocol,"h2",2) || init_session(c) || flush_client(c)) {
            release_client(c);
            return;
        }
        if (evbuffer_get_length(bufferevent_get_input(bev))) client_read(bev,c);
    } else {
        release_client(c);
    }
}

static void accept_client(struct evconnlistener *listener,evutil_socket_t fd,
                          struct sockaddr *peer,int length,void *arg) {
    (void)listener; (void)length;
    struct proxy *p=arg;
    if (peer->sa_family!=AF_INET || p->clients==client_capacity) { evutil_closesocket(fd); return; }
    struct client *c=calloc(1,sizeof(*c));
    SSL *ssl=SSL_new(p->tls);
    if (!c || !ssl) {
        free(c); SSL_free(ssl); evutil_closesocket(fd);
        return;
    }
    int yes=1;
    setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&yes,sizeof(yes));
    c->proxy=p;
    struct sockaddr_in *ipv4=(struct sockaddr_in *)peer;
    inet_ntop(AF_INET,&ipv4->sin_addr,c->peer,sizeof(c->peer));
    c->bev=bufferevent_openssl_socket_new(p->base,fd,ssl,BUFFEREVENT_SSL_ACCEPTING,
                                         BEV_OPT_CLOSE_ON_FREE|BEV_OPT_DEFER_CALLBACKS);
    /* CLOSE_ON_FREE consumes ssl on constructor failure too. */
    if (!c->bev) { free(c); evutil_closesocket(fd); return; }
    c->next=p->connections;
    c->prev=&p->connections;
    if (c->next) c->next->prev=&c->next;
    p->connections=c;
    p->clients++;
    struct timeval timeout={30,0};
    bufferevent_set_timeouts(c->bev,&timeout,&timeout);
    bufferevent_setwatermark(c->bev,EV_READ,0,65536);
    bufferevent_setcb(c->bev,client_read,client_write,client_event,c);
    bufferevent_enable(c->bev,EV_READ|EV_WRITE);
}

static int select_h2(SSL *ssl,const unsigned char **selected,unsigned char *outlen,
                     const unsigned char *offers,unsigned int len,void *arg) {
    (void)ssl; (void)arg;
    static const unsigned char h2[]={2,'h','2'};
    unsigned char *out;
    if (SSL_select_next_proto(&out,outlen,h2,sizeof(h2),offers,len)!=OPENSSL_NPN_NEGOTIATED)
        return SSL_TLSEXT_ERR_ALERT_FATAL;
    *selected=out;
    return SSL_TLSEXT_ERR_OK;
}

static int verify_server_name(SSL *ssl,int *alert,void *arg) {
    (void)arg;
    X509 *cert=SSL_get_certificate(ssl);
    const char *name=SSL_get_servername(ssl,TLSEXT_NAMETYPE_host_name);
    int match=0;
    if (name) {
        size_t length=strlen(name);
        if (length && name[length-1]=='.') length--;
        if (length && name[0]!='.')
            match=X509_check_host(cert,name,length,
                X509_CHECK_FLAG_NEVER_CHECK_SUBJECT|X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS,NULL);
    } else {
        struct sockaddr_in local;
        socklen_t length=sizeof(local);
        if (getsockname(SSL_get_fd(ssl),(struct sockaddr *)&local,&length)==0 &&
            local.sin_family==AF_INET)
            match=X509_check_ip(cert,(const unsigned char *)&local.sin_addr,sizeof(local.sin_addr),0);
    }
    if (match==1) return SSL_TLSEXT_ERR_OK;
    *alert=SSL_AD_UNRECOGNIZED_NAME;
    return SSL_TLSEXT_ERR_ALERT_FATAL;
}

static int number(const char *value,int max) {
    char *end;
    errno=0;
    long n=strtol(value,&end,10);
    return errno || end==value || *end || n<0 || n>max ? -1 : (int)n;
}

static bool socket_option_is(int fd,int option,int expected) {
    int value;
    socklen_t length=sizeof(value);
    return getsockopt(fd,SOL_SOCKET,option,&value,&length)==0 && value==expected;
}

static int adopt_listener(int fd) {
    if (!socket_option_is(fd,SO_DOMAIN,AF_INET) || !socket_option_is(fd,SO_TYPE,SOCK_STREAM) ||
        !socket_option_is(fd,SO_PROTOCOL,IPPROTO_TCP) || !socket_option_is(fd,SO_ACCEPTCONN,1))
        return -1;
    return evutil_make_socket_nonblocking(fd) || evutil_make_socket_closeonexec(fd) ? -1 : 0;
}

static int adopt_control(int fd) {
    struct sockaddr_storage address;
    socklen_t length=sizeof(address);
    if (!socket_option_is(fd,SO_DOMAIN,AF_UNIX) || !socket_option_is(fd,SO_TYPE,SOCK_SEQPACKET) ||
        getpeername(fd,(struct sockaddr *)&address,&length))
        return -1;
    return evutil_make_socket_closeonexec(fd);
}

static int acknowledge(int fd,char message) {
    ssize_t sent;
    do { sent=send(fd,&message,1,MSG_DONTWAIT|MSG_NOSIGNAL); } while (sent<0 && errno==EINTR);
    return sent==1 ? 0 : -1;
}

static void drain_connections(struct proxy *p) {
    p->draining=true;
    struct timeval timeout={30,0};
    event_base_loopexit(p->base,&timeout);
    for (struct client *c=p->connections,*next;c;c=next) {
        next=c->next;
        if (!c->session ||
            nghttp2_submit_goaway(c->session,NGHTTP2_FLAG_NONE,
                nghttp2_session_get_last_proc_stream_id(c->session),NGHTTP2_NO_ERROR,NULL,0) ||
            flush_client(c))
            release_client(c);
    }
    if (!p->clients) event_base_loopbreak(p->base);
}

static void close_drained_listener(evutil_socket_t fd,short events,void *arg) {
    (void)fd; (void)events;
    struct proxy *p=arg;
    evconnlistener_free(p->listener);
    p->listener=NULL;
    int result=acknowledge(p->control,'D');
    close(p->control);
    p->control=-1;
    if (result) {
        p->failed=true;
        event_base_loopbreak(p->base);
        return;
    }
    drain_connections(p);
}

static void control_command(evutil_socket_t fd,short events,void *arg) {
    (void)events;
    struct proxy *p=arg;
    char command;
    ssize_t size;
    do { size=recv(fd,&command,1,MSG_DONTWAIT|MSG_TRUNC); } while (size<0 && errno==EINTR);
    if (size<0 && (errno==EAGAIN || errno==EWOULDBLOCK)) return;
    if (size==1) {
        switch (command) {
        case 'A':
            if (!evconnlistener_enable(p->listener) && !acknowledge(fd,command)) return;
            break;
        case 'P':
            if (!evconnlistener_disable(p->listener) && !acknowledge(fd,command)) return;
            break;
        case 'D': {
            /* A controller can hold another reference to the listening socket.
             * Let epoll remove its registration before we close our descriptor. */
            struct timeval after_dispatch={0,1};
            if (!evconnlistener_disable(p->listener) && !event_del(p->control_event) &&
                !event_base_once(p->base,-1,EV_TIMEOUT,close_drained_listener,p,&after_dispatch))
                return;
            break;
        }
        }
    }
    p->failed=true;
    event_base_loopbreak(p->base);
}

static struct event_base *create_event_base(void) {
    struct event_base *base=NULL;
#ifdef __linux__
    struct event_config *config=event_config_new();
    if (config) {
        if (!event_config_set_flag(config,EVENT_BASE_FLAG_EPOLL_USE_CHANGELIST))
            base=event_base_new_with_config(config);
        event_config_free(config);
    }
#endif
    return base ? base : event_base_new();
}

int main(int argc,char **argv) {
    bool managed=argc==9 && !strcmp(argv[1],"--tls-fd") && !strcmp(argv[7],"--control-fd");
    if (!managed && argc!=5) {
        fprintf(stderr,"usage: %s LISTEN_PORT ORIGIN_PORT CERT KEY\n"
                       "       %s --tls-fd FD ORIGIN_IP ORIGIN_PORT CERT KEY --control-fd FD\n",
                argv[0],argv[0]);
        return 2;
    }
    int listen=number(argv[managed?2:1],managed?INT_MAX:65535);
    int upstream=number(argv[managed?4:2],65535);
    struct proxy p={.port=(unsigned short)upstream,.control=-1,
                    .origin_address.s_addr=htonl(INADDR_LOOPBACK)};
    if (listen<0 || upstream<=0) return 2;
    if (managed) {
        p.control=number(argv[8],INT_MAX);
        if (listen<3 || p.control<3 || listen==p.control ||
            inet_pton(AF_INET,argv[3],&p.origin_address)!=1 ||
            (ntohl(p.origin_address.s_addr)>>24)!=127 ||
            adopt_listener(listen) || adopt_control(p.control)) return 2;
    } else if (!listen || listen==upstream) return 2;
    signal(SIGPIPE,SIG_IGN);
    p.base=create_event_base();
    if (p.base) fprintf(stderr,"event_backend=%s\n",event_base_get_method(p.base));
    p.tls=SSL_CTX_new(TLS_server_method());
    if (p.tls) SSL_CTX_set_mode(p.tls,SSL_MODE_RELEASE_BUFFERS);
    if (!p.base || !p.tls || !SSL_CTX_set_min_proto_version(p.tls,TLS1_3_VERSION)
        || !SSL_CTX_set_max_proto_version(p.tls,TLS1_3_VERSION)
        || SSL_CTX_use_certificate_chain_file(p.tls,argv[managed?5:3])!=1
        || SSL_CTX_use_PrivateKey_file(p.tls,argv[managed?6:4],SSL_FILETYPE_PEM)!=1
        || SSL_CTX_check_private_key(p.tls)!=1) return 1;
    SSL_CTX_set_num_tickets(p.tls,0);
    SSL_CTX_set_alpn_select_cb(p.tls,select_h2,NULL);
    if (managed) {
        X509 *cert=SSL_CTX_get0_certificate(p.tls);
        if (!cert || X509_cmp_current_time(X509_get0_notBefore(cert))>=0 ||
            X509_cmp_current_time(X509_get0_notAfter(cert))<=0) return 1;
        SSL_CTX_set_tlsext_servername_callback(p.tls,verify_server_name);
        p.listener=evconnlistener_new(p.base,accept_client,&p,
            LEV_OPT_CLOSE_ON_FREE|LEV_OPT_CLOSE_ON_EXEC|LEV_OPT_DISABLED,0,listen);
    } else {
        struct sockaddr_in address={.sin_family=AF_INET,.sin_port=htons((unsigned short)listen),
                                    .sin_addr.s_addr=htonl(INADDR_LOOPBACK)};
        p.listener=evconnlistener_new_bind(p.base,accept_client,&p,
            LEV_OPT_CLOSE_ON_FREE|LEV_OPT_REUSEABLE,128,(struct sockaddr *)&address,sizeof(address));
    }
    if (!p.listener || init_session_callbacks(&p)) return 1;
    struct event *expiry=event_new(p.base,-1,EV_PERSIST,expire_origins,&p);
    struct timeval interval={0,250000};
    if (!expiry || event_add(expiry,&interval)) return 1;
    if (managed) {
        p.control_event=event_new(p.base,p.control,EV_READ|EV_PERSIST,control_command,&p);
        if (!p.control_event || event_add(p.control_event,NULL) || acknowledge(p.control,'R')) return 1;
    }
    int result=event_base_dispatch(p.base);
    while (p.connections) release_client(p.connections);
    for (size_t i=0;i<origin_capacity;i++) finish_origin(&p.origins[i],false,false);
    if (p.listener) evconnlistener_free(p.listener);
    if (p.control_event) event_free(p.control_event);
    if (p.control>=0) close(p.control);
    event_free(expiry);
    nghttp2_session_callbacks_del(p.session_callbacks);
    SSL_CTX_free(p.tls);
    event_base_free(p.base);
    return result<0 || p.failed ? 1 : 0;
}
