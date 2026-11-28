/*
 * Test-only TLS write observer. Never preload/link into a performance binary.
 * Shrinks SO_SNDBUF to produce genuine WANT_WRITE without injecting SSL errors.
 * SSL_get_error snapshots each pending write; its retry must preserve all bytes
 * and its exact length. STATIC_AWSLC uses compile-time aliases in the TLS backend.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <openssl/ssl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <sys/socket.h>
#ifdef STATIC_AWSLC
#define PROBE_WRITE __wrap_SSL_write
#define PROBE_ERROR __wrap_SSL_get_error
#else
#define PROBE_WRITE SSL_write
#define PROBE_ERROR SSL_get_error
#endif
struct pending { SSL *ssl; int length,send_buffer; unsigned active; unsigned char bytes[131072]; };
static struct pending slots[16];
static uint64_t writes,wants_write,wants_read,retry_attempts,retry_completed;
static SSL *last_ssl;
static const void *last_pointer;
static int last_length,last_result,await_error;
static struct pending *slot(SSL *ssl) {
    for (unsigned i=0;i<16;i++) if (slots[i].ssl==ssl) return &slots[i];
    for (unsigned i=0;i<16;i++) if (!slots[i].ssl) { slots[i].ssl=ssl;return &slots[i]; }
    abort();
}
int PROBE_WRITE(SSL *ssl,const void *buffer,int length) {
    static int (*real_write)(SSL *,const void *,int);
    int before_errno=errno;
#ifdef STATIC_AWSLC
    real_write=SSL_write;
#else
    if (!real_write) real_write=(void *)dlsym(RTLD_NEXT,"SSL_write");
#endif
    if (!real_write || length<0 || length>131072) abort();
    struct pending *state=slot(ssl);
    if (!state->send_buffer) {
        int fd;
#ifdef STATIC_AWSLC
        fd=SSL_get_fd(ssl);
#else
        static int (*real_fd)(const SSL *);
        if (!real_fd) real_fd=(void *)dlsym(RTLD_NEXT,"SSL_get_fd");
        if (!real_fd) abort();
        fd=real_fd(ssl);
#endif
        int requested=16384;socklen_t size=sizeof(state->send_buffer);
        if (fd<0 || setsockopt(fd,SOL_SOCKET,SO_SNDBUF,&requested,sizeof(requested)) ||
            getsockopt(fd,SOL_SOCKET,SO_SNDBUF,&state->send_buffer,&size)) abort();
    }
    if (state->active) {
        if (length!=state->length || memcmp(buffer,state->bytes,(size_t)length)) {
            dprintf(2,"actual_tls_retry_mismatch old_length=%d new_length=%d\n",state->length,length);
            abort();
        }
        retry_attempts++;
    }
    errno=before_errno;
    int result=real_write(ssl,buffer,length);
    int saved_errno=errno;
    writes++;
    last_ssl=ssl;last_pointer=buffer;last_length=length;last_result=result;await_error=result<=0;
    if (result>0 && state->active) { state->active=0;retry_completed++; }
    errno=saved_errno;
    return result;
}
int PROBE_ERROR(const SSL *ssl,int result) {
    static int (*real_error)(const SSL *,int);
    int saved_errno=errno;
#ifdef STATIC_AWSLC
    real_error=SSL_get_error;
#else
    if (!real_error) real_error=(void *)dlsym(RTLD_NEXT,"SSL_get_error");
#endif
    if (!real_error) abort();
    errno=saved_errno;
    int error=real_error(ssl,result);
    if (await_error && ssl==last_ssl && result==last_result) {
        await_error=0;
        if (error==SSL_ERROR_WANT_WRITE || error==SSL_ERROR_WANT_READ) {
            struct pending *state=slot(last_ssl);
            if (!state->active) {
                state->length=last_length;
                memcpy(state->bytes,last_pointer,(size_t)last_length);
                state->active=1;
            }
            if (error==SSL_ERROR_WANT_WRITE) wants_write++;else wants_read++;
        }
    }
    errno=saved_errno;
    return error;
}
__attribute__((destructor))
static void report(void) {
    unsigned active=0;int min_buffer=0,max_buffer=0;
    for (unsigned i=0;i<16;i++) {
        active+=slots[i].active;
        if (slots[i].send_buffer>0) {
            if (!min_buffer || slots[i].send_buffer<min_buffer) min_buffer=slots[i].send_buffer;
            if (slots[i].send_buffer>max_buffer) max_buffer=slots[i].send_buffer;
        }
    }
    if (writes) fprintf(stderr,"{\"actual_tls_pressure\":{\"writes\":%llu,\"want_write\":%llu,\"want_read\":%llu,\"exact_retry_attempts\":%llu,\"completed_retries\":%llu,\"pending\":%u,\"send_buffer_min\":%d,\"send_buffer_max\":%d}}\n",
        (unsigned long long)writes,(unsigned long long)wants_write,(unsigned long long)wants_read,
        (unsigned long long)retry_attempts,(unsigned long long)retry_completed,active,min_buffer,max_buffer);
}
