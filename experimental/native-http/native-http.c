/* SPDX-License-Identifier: Apache-2.0 */
#include "native-http.h"
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
struct field { const char *name, *value; size_t name_len, value_len; };
static llhttp_settings_t settings, trailer_settings;
static int settings_ready;
static int http_buffer_reserve(struct http_buffer *b, size_t len) {
    if (len > HTTP_HEADER_LIMIT || b->len > HTTP_HEADER_LIMIT - len) return -1;
    size_t needed = b->len + len;
    if (needed > b->cap) {
        size_t capacity = b->cap ? b->cap : 512;
        while (capacity < needed) capacity *= 2;
        char *next = realloc(b->data, capacity);
        if (!next) return -1;
        b->data = next; b->cap = capacity;
    }
    return 0;
}
int http_buffer_append(struct http_buffer *b, const void *data, size_t len) {
    if (http_buffer_reserve(b,len)) return -1;
    if (len) memcpy(b->data + b->len, data, len);
    b->len += len;
    return 0;
}
static int headers_complete(llhttp_t *parser) {
    struct http_frame *f = parser->data;
    f->header_done = 1; f->method = parser->method;
    f->status = parser->status_code; f->content_length = parser->content_length;
    f->chunked = !!(parser->flags & F_CHUNKED);
    f->keep_alive = llhttp_should_keep_alive(parser); f->upgrade = parser->upgrade;
    if (f->response && f->method == HTTP_HEAD) return 1;
    return 0;
}
static int message_complete(llhttp_t *parser) {
    struct http_frame *f = parser->data;
    f->message_done = 1;
    return HPE_PAUSED;
}
static int body_bytes(llhttp_t *parser, const char *bytes, size_t len) {
    struct http_frame *f = parser->data;
    f->body_bytes += len;
    if (f->gzip && http_gzip_feed(f->gzip,bytes,len)) return HPE_USER;
    if (f->dechunk && (!f->body_sink || f->body_sink(f->body_context,bytes,len))) return HPE_USER;
    return 0;
}
/* Only compressed chunked replies install these callbacks after their
 * initial headers. Reuse the canonical-header block for bounded trailers;
 * the ordinary request/response parser has no extra header callbacks. */
static int trailer_append(llhttp_t *parser, const char *bytes, size_t len) {
    struct http_frame *f=parser->data;
    if (!(parser->flags & F_TRAILING)) return 0;
    if (f->canonical.len>4094 || len>4094-f->canonical.len ||
        http_buffer_append(&f->canonical,bytes,len)) return HPE_USER;
    return 0;
}
static int trailer_colon(llhttp_t *parser) {return trailer_append(parser,": ",2);}
static int trailer_end(llhttp_t *parser) {return trailer_append(parser,"\r\n",2);}
void http_frame_init(struct http_frame *f, int response) {
    memset(f, 0, sizeof(*f)); f->response = response;
    if (!settings_ready) {
        llhttp_settings_init(&settings);
        settings.on_headers_complete = headers_complete;
        settings.on_message_complete = message_complete;
        settings.on_body = body_bytes;
        trailer_settings=settings;
        trailer_settings.on_header_field=trailer_append;
        trailer_settings.on_header_field_complete=trailer_colon;
        trailer_settings.on_header_value=trailer_append;
        trailer_settings.on_header_value_complete=trailer_end;
        settings_ready = 1;
    }
    llhttp_init(&f->parser, response ? HTTP_RESPONSE : HTTP_REQUEST, &settings);
    f->parser.data = f;
}
void http_frame_reset(struct http_frame *f) {
    http_gzip_free(f->gzip);f->gzip=NULL;
    f->auto_gzip=f->gzip_close=f->dechunk=0;
    f->body_sink=NULL;f->body_context=NULL;
    f->header.len = f->wire.len = f->canonical.len = f->wire_off = 0;
    f->header_done = f->message_done = f->method = f->status = 0;
    f->chunked = f->keep_alive = f->upgrade = 0;
    f->expect_continue = f->local_options = f->coalesce_headers = 0;
    f->missing_host=0;
    f->content_length = f->body_bytes = 0;
    llhttp_reset(&f->parser); f->parser.data = f;f->parser.settings=&settings;
}
void http_frame_free(struct http_frame *f) {
    http_gzip_free(f->gzip);f->gzip=NULL;
    free(f->header.data); free(f->wire.data); free(f->canonical.data);
    f->header.data = f->wire.data = f->canonical.data = NULL;
}
static int equals(const char *s, size_t n, const char *literal) {
    return strlen(literal) == n && strncasecmp(s, literal, n) == 0;
}
static int token_contains(const char *s, size_t n, const char *token, size_t token_len) {
    size_t pos = 0;
    while (pos < n) {
        size_t start = pos;
        while (pos < n && s[pos] != ',') ++pos;
        size_t end = pos;
        while (start < end && (s[start] == ' ' || s[start] == '\t')) ++start;
        while (end > start && (s[end-1] == ' ' || s[end-1] == '\t')) --end;
        if (end-start == token_len && strncasecmp(s+start, token, token_len) == 0) return 1;
        if (pos < n) ++pos;
    }
    return 0;
}
static const char *line_end(const char *s, const char *end) {
    for (; s+1 < end; ++s) if (s[0] == '\r' && s[1] == '\n') return s;
    return NULL;
}
static int next_field(const char **cursor, const char *end, struct field *field) {
    const char *s = *cursor, *finish = line_end(s, end);
    if (!finish) return -1;
    *cursor = finish + 2;
    if (finish == s) return 0;
    if (*s==' ' || *s=='\t' ||
        (*cursor<end && (**cursor==' ' || **cursor=='\t'))) return -2;
    const char *colon = memchr(s, ':', (size_t)(finish-s));
    if (!colon || colon == s) return -1;
    const char *v = colon+1, *v_end = finish;
    while (v < v_end && (*v == ' ' || *v == '\t')) ++v;
    while (v_end > v && (v_end[-1] == ' ' || v_end[-1] == '\t')) --v_end;
    *field = (struct field){.name=s, .name_len=(size_t)(colon-s), .value=v, .value_len=(size_t)(v_end-v)};
    return 1;
}
struct connection_fields {
    const char *start, *end;
    size_t count;
    struct connection_value { const char *data; size_t len; } values[4];
};
static void record_connection(struct connection_fields *fields, const struct field *field, const char *end) {
    if (!fields->count) fields->start=field->name;
    if (fields->count < sizeof(fields->values)/sizeof(fields->values[0]))
        fields->values[fields->count]=(struct connection_value){field->value,field->value_len};
    ++fields->count;
    fields->end=end;
}
static int nominated(const struct connection_fields *fields, const char *name, size_t len) {
    if (fields->count <= sizeof(fields->values)/sizeof(fields->values[0])) {
        for (size_t i=0;i<fields->count;++i) {
            struct connection_value value=fields->values[i];
            if (token_contains(value.data,value.len,name,len)) return 1;
        }
        return 0;
    }
    /* Keep memory bounded for an arbitrary number of Connection fields. */
    const char *cursor=fields->start;
    struct field field;
    while (next_field(&cursor,fields->end,&field)>0)
        if (equals(field.name,field.name_len,"Connection") && token_contains(field.value,field.value_len,name,len)) return 1;
    return 0;
}
enum field_kind {
    FIELD_OTHER, FIELD_HOST, FIELD_EXPECT, FIELD_CONTENT_TYPE, FIELD_CONTENT_LENGTH,
    FIELD_CONTENT_ENCODING, FIELD_ACCEPT_ENCODING, FIELD_RANGE, FIELD_FORWARDED_FOR,
    FIELD_FORWARDED_HOST, FIELD_FORWARDED_PROTO,
    FIELD_CONNECTION, FIELD_KEEP_ALIVE, FIELD_PROXY_CONNECTION, FIELD_PROXY_AUTHENTICATE,
    FIELD_PROXY_AUTHORIZATION, FIELD_TE, FIELD_TRAILER, FIELD_TRANSFER_ENCODING, FIELD_UPGRADE
};

static enum field_kind classify_field(const struct field *field) {
    const char *name=field->name;
    size_t length=field->name_len;
    switch (length) {
    case 2:
        if (!strncasecmp(name,"TE",length)) return FIELD_TE;
        break;
    case 4:
        if (!strncasecmp(name,"Host",length)) return FIELD_HOST;
        break;
    case 5:
        if (!strncasecmp(name,"Range",length)) return FIELD_RANGE;
        break;
    case 6:
        if (!strncasecmp(name,"Expect",length)) return FIELD_EXPECT;
        break;
    case 7:
        if (!strncasecmp(name,"Trailer",length)) return FIELD_TRAILER;
        if (!strncasecmp(name,"Upgrade",length)) return FIELD_UPGRADE;
        break;
    case 10:
        if (!strncasecmp(name,"Connection",length)) return FIELD_CONNECTION;
        if (!strncasecmp(name,"Keep-Alive",length)) return FIELD_KEEP_ALIVE;
        break;
    case 12:
        if (!strncasecmp(name,"Content-Type",length)) return FIELD_CONTENT_TYPE;
        break;
    case 14:
        if (!strncasecmp(name,"Content-Length",length)) return FIELD_CONTENT_LENGTH;
        break;
    case 15:
        if (!strncasecmp(name,"Accept-Encoding",length)) return FIELD_ACCEPT_ENCODING;
        if (!strncasecmp(name,"X-Forwarded-For",length)) return FIELD_FORWARDED_FOR;
        break;
    case 16:
        if (!strncasecmp(name,"Content-Encoding",length)) return FIELD_CONTENT_ENCODING;
        if (!strncasecmp(name,"Proxy-Connection",length)) return FIELD_PROXY_CONNECTION;
        if (!strncasecmp(name,"X-Forwarded-Host",length)) return FIELD_FORWARDED_HOST;
        break;
    case 17:
        if (!strncasecmp(name,"Transfer-Encoding",length)) return FIELD_TRANSFER_ENCODING;
        if (!strncasecmp(name,"X-Forwarded-Proto",length)) return FIELD_FORWARDED_PROTO;
        break;
    case 18:
        if (!strncasecmp(name,"Proxy-Authenticate",length)) return FIELD_PROXY_AUTHENTICATE;
        break;
    case 19:
        if (!strncasecmp(name,"Proxy-Authorization",length)) return FIELD_PROXY_AUTHORIZATION;
        break;
    }
    return FIELD_OTHER;
}

static int append_field(struct http_buffer *b, const char *name, size_t name_len, const char *value, size_t value_len) {
    /* Field lengths come from bounded header blocks or local literals. */
    size_t length=name_len+value_len+4;
    if (http_buffer_reserve(b,length)) return -1;
    char *out=b->data+b->len;
    memcpy(out,name,name_len);
    memcpy(out+name_len,": ",2);
    memcpy(out+name_len+2,value,value_len);
    memcpy(out+name_len+2+value_len,"\r\n",2);
    b->len+=length;
    return 0;
}
static int append_wire_field(struct http_frame *frame, const struct connection_fields *connections,
                             const struct field *field, enum field_kind kind) {
    if (kind>=FIELD_CONNECTION || kind==FIELD_CONTENT_LENGTH ||
        (frame->gzip && kind==FIELD_CONTENT_ENCODING)) return 0;
    if (!frame->response && (kind==FIELD_HOST || kind==FIELD_FORWARDED_FOR ||
        kind==FIELD_FORWARDED_PROTO || kind==FIELD_FORWARDED_HOST ||
        memchr(field->name,'_',field->name_len))) return 0;
    if (nominated(connections,field->name,field->name_len)) return 0;
    return append_field(&frame->wire,field->name,field->name_len,field->value,field->value_len);
}

static int method_token(const char *name, size_t len) {
    if (!len) return 0;
    for (size_t i=0;i<len;++i) {
        unsigned char c=(unsigned char)name[i];
        if ((c>='a'&&c<='z') || (c>='A'&&c<='Z') || (c>='0'&&c<='9')) continue;
        if (!strchr("!#$%&'*+-.^_`|~",c) || !c) return 0;
    }
    return 1;
}
/* Rare compatibility path: unfold physical field lines in place in linear
 * time. A continuation must follow a header, never just the start line. */
static int unfold_fields(struct http_buffer *header) {
    char *data=header->data;const char *end=data+header->len;
    const char *first=line_end(data,end);if (!first) return -1;
    size_t read=(size_t)(first-data)+2,write=read;int previous=0;
    while (read<header->len) {
        const char *finish=line_end(data+read,end);if (!finish) return -1;
        size_t next=(size_t)(finish-data)+2,start=read,last=(size_t)(finish-data);
        if (last==start) {data[write++]='\r';data[write++]='\n';header->len=write;return next==(size_t)(end-data)?0:-1;}
        if (data[start]==' ' || data[start]=='\t') {
            if (!previous) return -1;
            write-=2;data[write++]=' ';
            while (start<last && (data[start]==' ' || data[start]=='\t')) ++start;
        } else previous=1;
        while (last>start && (data[last-1]==' ' || data[last-1]=='\t')) --last;
        memmove(data+write,data+start,last-start);write+=last-start;
        data[write++]='\r';data[write++]='\n';read=next;
    }
    return -1;
}
int http_prepare_received_header(struct http_frame *f, struct http_buffer received, const char *client_ip, int request_method) {
    const char *header=received.data, *end=header+received.len, *first_end=line_end(header,end);
    int error=f->response?502:400;
    if (!first_end || received.len<4 || memcmp(end-4,"\r\n\r\n",4)) return error;
    const char *fields=first_end+2, *cursor=fields, *host=NULL, *upgrade=NULL, *length=NULL;
    struct connection_fields connections={0};
    size_t host_len=0, upgrade_len=0, length_len=0, expect_len=0;
    const char *expect=NULL, *content_type=NULL;size_t content_type_len=0;
    const char *encoding=NULL;size_t encoding_len=0;
    int host_count=0, te_trailers=0, length_count=0, transfer_count=0;
    struct field accept_field={0},range_field={0};
    struct field field; int code;
    /* These slices refer to the original, validated header storage. */
    struct {
        struct field field;
        enum field_kind kind;
    } cached_fields[16];
    size_t field_count=0;
    const size_t cache_limit=sizeof(cached_fields)/sizeof(cached_fields[0]);
    /* Canonicalize framing as Go's HTTP reader does, without parser leniency. */
    while ((code=next_field(&cursor,end,&field))>0) {
        enum field_kind kind=classify_field(&field);
        if (field_count<cache_limit) {
            cached_fields[field_count].field=field;
            cached_fields[field_count].kind=kind;
        }
        ++field_count;
        switch (kind) {
        case FIELD_CONNECTION:
            record_connection(&connections,&field,cursor);
            break;
        case FIELD_HOST:
            ++host_count;host=field.value;host_len=field.value_len;
            break;
        case FIELD_EXPECT:
            if (!expect) {expect=field.value;expect_len=field.value_len;}
            break;
        case FIELD_CONTENT_TYPE:
            if (!content_type) {content_type=field.value;content_type_len=field.value_len;}
            break;
        case FIELD_CONTENT_ENCODING:
            if (!encoding) {encoding=field.value;encoding_len=field.value_len;}
            break;
        case FIELD_ACCEPT_ENCODING:
            if (!f->response && !accept_field.name) accept_field=field;
            break;
        case FIELD_RANGE:
            if (!f->response && !range_field.name) range_field=field;
            break;
        case FIELD_UPGRADE:
            upgrade=field.value;upgrade_len=field.value_len;
            break;
        case FIELD_TE:
            if (!f->response && token_contains(field.value,field.value_len,"trailers",8)) te_trailers=1;
            break;
        case FIELD_CONTENT_LENGTH: {
            if (!field.value_len) return error;
            uint64_t value=0;
            for (size_t i=0;i<field.value_len;++i) {
                unsigned char digit=(unsigned char)field.value[i];
                if (digit<'0' || digit>'9' || value>((uint64_t)INT64_MAX-(digit-'0'))/10) return error;
                value=value*10+(digit-'0');
            }
            if (length_count && (length_len!=field.value_len || memcmp(length,field.value,length_len))) return error;
            ++length_count;length=field.value;length_len=field.value_len;
            break;
        }
        case FIELD_TRANSFER_ENCODING:
            ++transfer_count;
            if (transfer_count>1 || !equals(field.value,field.value_len,"chunked")) return f->response?502:501;
            break;
        default:
            break;
        }
    }
    if (code==-2) {
        if (unfold_fields(&received)) return error;
        return http_prepare_received_header(f,received,client_ip,request_method);
    }
    if (code<0) return error;
    const char *method=NULL, *target=NULL, *version=NULL;size_t method_len=0,target_len=0;
    int absolute=0,query_only=0;
    if (!f->response) {
        const char *space=memchr(header,' ',(size_t)(first_end-header));
        version=space?memchr(space+1,' ',(size_t)(first_end-space-1)):NULL;
        if (!space || !version || !method_token(header,(size_t)(space-header))) return error;
        method=header;method_len=(size_t)(space-header);target=space+1;target_len=(size_t)(version-target);
        size_t scheme=target_len>=7 && !strncasecmp(target,"http://",7)?7:
                      target_len>=8 && !strncasecmp(target,"https://",8)?8:0;
        if (scheme) {
            absolute=1;host=target+scheme;const char *authority_end=host;
            while (authority_end<version && *authority_end!='/' && *authority_end!='?' && *authority_end!='#') ++authority_end;
            if (authority_end==host) return error;
            host_len=(size_t)(authority_end-host);target=authority_end;target_len=(size_t)(version-target);
            query_only=target_len && *target=='?';
        }
    }
    if (!f->response && (host_count>1 || (!absolute && (!host_count || !host_len) && version && (size_t)(first_end-version)==9 && !memcmp(version," HTTP/1.1",9)))) return error;
    if (!f->response && host) for (size_t i=0;i<host_len;++i) if ((unsigned char)host[i]<=32 || (unsigned char)host[i]==127 || host[i]=='/' || host[i]=='\\') return error;
    if (!f->response) f->missing_host=!host || !host_len;
    const char *parse_bytes=header;size_t parse_len=received.len;
    f->canonical.len=0;
    if (length_count>1 || (length_count && transfer_count)) {
        if (http_buffer_append(&f->canonical,header,(size_t)(fields-header))) return 500;
        cursor=fields;int kept=0;
        while ((code=next_field(&cursor,end,&field))>0) {
            if (equals(field.name,field.name_len,"Content-Length") && (transfer_count || kept++)) continue;
            if (append_field(&f->canonical,field.name,field.name_len,field.value,field.value_len)) return 500;
        }
        if (http_buffer_append(&f->canonical,"\r\n",2)) return 500;
        parse_bytes=f->canonical.data;parse_len=f->canonical.len;
    }
    if (f->response) f->parser.method=(uint8_t)request_method;
    llhttp_errno_t parse=llhttp_execute(&f->parser,parse_bytes,parse_len);
    if (!f->response && parse==HPE_INVALID_METHOD) {
        struct http_buffer substitute={0};
        if (http_buffer_append(&substitute,"GET",3) || http_buffer_append(&substitute,parse_bytes+method_len,parse_len-method_len)) { free(substitute.data);return 500; }
        free(f->canonical.data);f->canonical=substitute;llhttp_reset(&f->parser);
        parse=llhttp_execute(&f->parser,f->canonical.data,f->canonical.len);
    }
    if ((parse!=HPE_OK && parse!=HPE_PAUSED && parse!=HPE_PAUSED_UPGRADE) || !f->header_done) return error;
    if (f->parser.http_major!=1 || f->parser.http_minor>1) return error;
    /* Match net/http's first Expect value and case-insensitive token policy. */
    if (!f->response && expect_len && !token_contains(expect,expect_len,"100-continue",12)) return 417;
    if (!f->response) {
        f->expect_continue = expect_len && token_contains(expect,expect_len,"100-continue",12) &&
            f->parser.http_minor == 1 && (f->chunked || f->content_length);
        f->local_options = method_len == 7 && !memcmp(method,"OPTIONS",7) &&
            target_len == 1 && *target == '*';
        /* Local static requests use the same validation and body parser,
         * but there is no upstream request to serialize. */
        if (!client_ip) {
            f->wire.len=f->wire_off=0;
            return 0;
        }
    }
    if (!f->response) {
        size_t accept_len=accept_field.name && !nominated(&connections,accept_field.name,accept_field.name_len)?accept_field.value_len:0;
        size_t range_len=range_field.name && !nominated(&connections,range_field.name,range_field.name_len)?range_field.value_len:0;
        f->auto_gzip=!accept_len && !range_len && !(method_len==4 && !memcmp(method,"HEAD",4));
    } else if (f->auto_gzip && equals(encoding,encoding_len,"gzip") &&
               f->status>=200 && f->status!=204 && f->status!=304) {
        f->gzip=http_gzip_new();if (!f->gzip) return 500;
    }
    f->dechunk=f->response && f->gzip_close && f->chunked && !f->gzip && f->status>=200;
    /* Default Caddy HTTP1 flushing buffers ordinary fixed-length headers
     * until a body write. SSE and unknown-length streams flush immediately.
     * Conservatively recognize SSE even if its optional parameters are odd. */
    f->coalesce_headers=f->response && !f->gzip && length_count && !f->chunked &&
        f->content_length && !f->upgrade;
    if (f->coalesce_headers && content_type) {
        const char *semicolon=memchr(content_type,';',content_type_len);
        size_t n=semicolon?(size_t)(semicolon-content_type):content_type_len;
        while (n && (content_type[n-1]==' ' || content_type[n-1]=='\t')) --n;
        if (equals(content_type,n,"text/event-stream")) f->coalesce_headers=0;
    }
    f->wire.len=f->wire_off=0;
    if (f->response) {
        if ((size_t)(first_end-header)<9 || http_buffer_append(&f->wire,"HTTP/1.1",8) || http_buffer_append(&f->wire,header+8,(size_t)(first_end-header)-8) || http_buffer_append(&f->wire,"\r\n",2)) return 500;
    } else {
        if (http_buffer_append(&f->wire,method,method_len) || http_buffer_append(&f->wire," ",1)) return 500;
        if ((!target_len || query_only) && http_buffer_append(&f->wire,"/",1)) return 500;
        if (http_buffer_append(&f->wire,target,target_len) || http_buffer_append(&f->wire," HTTP/1.1\r\n",11)) return 500;
        if (host && host_len && append_field(&f->wire,"Host",4,host,host_len)) return 500;
    }
    if (field_count<=cache_limit) {
        for (size_t i=0;i<field_count;++i)
            if (append_wire_field(f,&connections,&cached_fields[i].field,cached_fields[i].kind)) return 500;
    } else {
        cursor=fields;
        while ((code=next_field(&cursor,end,&field))>0)
            if (append_wire_field(f,&connections,&field,classify_field(&field))) return 500;
    }
    if (f->gzip) {
        const char *framing=f->gzip_close?"Connection: close\r\n":"Transfer-Encoding: chunked\r\n";
        if (http_buffer_append(&f->wire,framing,strlen(framing))) return 500;
    } else if (f->chunked) {
        if (!f->dechunk && http_buffer_append(&f->wire,"Transfer-Encoding: chunked\r\n",28)) return 500;
    } else if ((length_count && (f->content_length || f->response)) || (!f->response && (equals(method,method_len,"POST") || equals(method,method_len,"PUT") || equals(method,method_len,"PATCH")))) {
        char value[24];int len=snprintf(value,sizeof(value),"%llu",(unsigned long long)f->content_length);
        if (len<0 || (size_t)len>=sizeof(value) || append_field(&f->wire,"Content-Length",14,value,(size_t)len)) return 500;
    }
    if (f->chunked) {
        cursor=fields;
        while ((code=next_field(&cursor,end,&field))>0)
            if (equals(field.name,field.name_len,"Trailer") &&
                append_field(&f->wire,"Trailer",7,field.value,field.value_len)) return 500;
    }
    if (f->gzip && f->chunked) {
        f->canonical.len=0;
        f->parser.settings=&trailer_settings;
    }
    if (f->upgrade && upgrade && upgrade_len) {
        if (http_buffer_append(&f->wire,"Connection: Upgrade\r\n",21) || append_field(&f->wire,"Upgrade",7,upgrade,upgrade_len)) return 500;
    }
    if (f->parser.http_major==1 && f->parser.http_minor<=1) {
        char via[]="Via: 1.0 Caddy\r\n";
        via[7]=(char)('0'+f->parser.http_minor);
        if (http_buffer_append(&f->wire,via,sizeof(via)-1)) return 500;
    } else {
        char via[40];
        int len=snprintf(via,sizeof(via),"%u.%u Caddy",f->parser.http_major,f->parser.http_minor);
        if (len<0 || (size_t)len>=sizeof(via) || append_field(&f->wire,"Via",3,via,(size_t)len)) return 500;
    }
    if (!f->response) {
        if (f->auto_gzip && http_buffer_append(&f->wire,"Accept-Encoding: gzip\r\n",23)) return 500;
        const char *scheme="http";
        size_t scheme_len=4;
#ifdef NATIVE_HTTP_TLS
        if (f->secure_upstream_headers) { scheme="https"; scheme_len=5; }
#endif
        if (append_field(&f->wire,"X-Forwarded-For",15,client_ip,strlen(client_ip)) ||
            append_field(&f->wire,"X-Forwarded-Proto",17,scheme,scheme_len) ||
            append_field(&f->wire,"X-Forwarded-Host",16,host?host:"",host_len)) return 500;
        if (te_trailers && !nominated(&connections,"TE",2) && http_buffer_append(&f->wire,"TE: trailers\r\n",14)) return 500;
    }
    return http_buffer_append(&f->wire,"\r\n",2)?500:0;
}

int http_prepare_header(struct http_frame *f, const char *client_ip, int request_method) {
    return http_prepare_received_header(f,f->header,client_ip,request_method);
}

int http_parse_body(struct http_frame *f, const char *bytes, size_t len, size_t *consumed) {
    if (f->message_done) { *consumed=0; return 0; }
    llhttp_errno_t err=llhttp_execute(&f->parser,bytes,len);
    if (err==HPE_OK) { *consumed=len; return 0; }
    if (err==HPE_PAUSED || err==HPE_PAUSED_UPGRADE) {
        const char *position=llhttp_get_error_pos(&f->parser);
        if (position<bytes || position>bytes+len) return -1;
        *consumed=(size_t)(position-bytes); return 0;
    }
    *consumed=0; return -1;
}
