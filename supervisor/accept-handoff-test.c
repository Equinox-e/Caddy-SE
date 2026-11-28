#define main accept_handoff_main
#include "accept-handoff.c"
#undef main

#include <assert.h>

static void check_receive(int tcp, int delayed)
{
 int pair[2];
 assert(socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_NONBLOCK, 0, pair) == 0);
 struct route route = {.payload = -1};
 struct channel channel = {.fd = pair[0], .since = 1};
 if (delayed) {
  receive_payload(&route, &channel, 2);
  assert(channel.fd == pair[0] && route.payload == -1 && channel.since == 1);
 }
 send_fd(pair[1], tcp);
 receive_payload(&route, &channel, 3);
 assert(channel.fd == -1 && route.payload >= 0 && route.payload_since == 3);
 struct sockaddr_in original, transferred;
 socklen_t original_len = sizeof(original), transferred_len = sizeof(transferred);
 assert(getpeername(tcp, (struct sockaddr *)&original, &original_len) == 0);
 assert(getpeername(route.payload, (struct sockaddr *)&transferred, &transferred_len) == 0);
 assert(original.sin_port == transferred.sin_port && original.sin_addr.s_addr == transferred.sin_addr.s_addr);
 int flags = fcntl(route.payload, F_GETFD);
 assert(flags >= 0 && (flags & FD_CLOEXEC));
 close(route.payload);
 close(pair[1]);
}

/* The broker must retain the proc-based path if NETLINK_SOCK_DIAG is denied. */
static void deny_netlink_socket(void)
{
 struct sock_filter code[] = {
  BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
  BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_socket, 0, 3),
  BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0])),
  BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AF_NETLINK, 0, 1),
  BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EAFNOSUPPORT),
  BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)
 };
 struct sock_fprog filter = {sizeof(code) / sizeof(code[0]), code};
 assert(prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == 0);
 assert(syscall(SYS_seccomp, SECCOMP_SET_MODE_FILTER, 0, &filter) == 0);
}

int main(void)
{
 int listener = socket(AF_INET, SOCK_STREAM, 0);
 int client = socket(AF_INET, SOCK_STREAM, 0);
 assert(listener >= 0 && client >= 0);
 struct sockaddr_in local = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
 socklen_t length = sizeof(local);
 assert(bind(listener, (struct sockaddr *)&local, length) == 0);
 assert(getsockname(listener, (struct sockaddr *)&local, &length) == 0);
 assert(listen(listener, 1) == 0 && connect(client, (struct sockaddr *)&local, length) == 0);
 int tcp = accept(listener, NULL, NULL);
 assert(tcp >= 0);
 check_receive(tcp, 0);
 check_receive(tcp, 1);
 deny_netlink_socket();
 assert(listener_port((uint32_t)getpid(), listener) == ntohs(local.sin_port));
 assert(proc_fallbacks == 1 && diag_hits == 0);
 assert(listener_port((uint32_t)getpid(), tcp) == 0);
 puts("PASS: proc discovery when netlink is denied");
 close(tcp);
 close(client);
 close(listener);
 puts("PASS: queued and delayed connected TCP descriptors");
 return 0;
}
