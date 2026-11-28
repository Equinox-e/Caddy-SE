/* Test-only constructor failure. Never link into a performance worker. */
#include <openssl/ssl.h>
#include <event2/bufferevent_ssl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
static uintptr_t consumed;
static int failures, duplicate_free;
struct bufferevent *bedolaga_test_socket_new(struct event_base *base,
        evutil_socket_t fd, SSL *ssl, enum bufferevent_ssl_state state, int options) {
    (void)base; (void)fd; (void)state;
    if (!(options & BEV_OPT_CLOSE_ON_FREE) || failures) abort();
    consumed = (uintptr_t)ssl;
    SSL_free(ssl);
    failures++;
    return NULL;
}
void bedolaga_test_SSL_free(SSL *ssl) {
    if (ssl && (uintptr_t)ssl == consumed) {
        /* Detect the ownership violation without corrupting the test heap. */
        duplicate_free++;
        return;
    }
    SSL_free(ssl);
}
__attribute__((destructor))
static void report(void) {
    fprintf(stderr,"{\"tls_constructor_failure\":{\"injected\":%d,\"duplicate_free_calls\":%d}}\n",failures,duplicate_free);
}
