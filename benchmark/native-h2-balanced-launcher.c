// Linux benchmark entrypoint for two native HTTP/2 workers.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

enum { worker_count = 2 };

static int listen_loopback(unsigned short port) {
    struct sockaddr_in address = {
        .sin_family = AF_INET,
        .sin_port = htons(port),
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
    };
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    int one = 1;
    if (fd < 0) return -1;
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one)) ||
        bind(fd, (struct sockaddr *)&address, sizeof(address)) ||
        listen(fd, 128)) {
        close(fd);
        return -1;
    }
    return fd;
}

static int expect(int fd, char expected) {
    struct pollfd event = {.fd = fd, .events = POLLIN};
    char ack;
    return poll(&event, 1, 4000) == 1 &&
        recv(fd, &ack, 1, MSG_TRUNC) == 1 && ack == expected ? 0 : -1;
}

static void exec_worker(int cpu, int listener, int control, char **argv, const sigset_t *mask_before) {
    cpu_set_t mask;
    CPU_ZERO(&mask);
    CPU_SET(cpu, &mask);
    if (sched_setaffinity(0, sizeof(mask), &mask) ||
        sigprocmask(SIG_SETMASK, mask_before, NULL) ||
        fcntl(listener, F_SETFD, 0) || fcntl(control, F_SETFD, 0)) {
        perror("prepare native HTTP/2 worker");
        _exit(1);
    }
    char listener_arg[32], control_arg[32];
    snprintf(listener_arg, sizeof(listener_arg), "%d", listener);
    snprintf(control_arg, sizeof(control_arg), "%d", control);
    execl("/caddy-worker", "/caddy-worker", "--tls-fd", listener_arg,
          "127.0.0.1", argv[2], argv[3], argv[4], "--control-fd",
          control_arg, (char *)NULL);
    perror("exec native HTTP/2 worker");
    _exit(1);
}

static int handoff_peer(int control, int peer) {
    char command='F';
    struct iovec io={.iov_base=&command,.iov_len=1};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } ancillary;
    struct msghdr message={.msg_iov=&io,.msg_iovlen=1,.msg_control=ancillary.bytes,
                          .msg_controllen=sizeof(ancillary.bytes)};
    memset(&ancillary,0,sizeof(ancillary));
    struct cmsghdr *header=CMSG_FIRSTHDR(&message);
    header->cmsg_level=SOL_SOCKET;
    header->cmsg_type=SCM_RIGHTS;
    header->cmsg_len=CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(header),&peer,sizeof(peer));
    ssize_t sent;
    do { sent=sendmsg(control,&message,MSG_DONTWAIT|MSG_NOSIGNAL); }
    while (sent<0 && errno==EINTR);
    return sent==1 ? 0 : -1;
}

static int dispatch_connections(int listener, int signals, const int *controls) {
    struct pollfd fds[]={{.fd=listener,.events=POLLIN},{.fd=signals,.events=POLLIN}};
    unsigned next=0;
    for (;;) {
        if (poll(fds,2,-1)<0) {
            if (errno==EINTR) continue;
            return 1;
        }
        if (fds[1].revents) {
            struct signalfd_siginfo info;
            if (read(signals,&info,sizeof(info))!=sizeof(info)) return 1;
            return info.ssi_signo==SIGCHLD ? 1 : 0;
        }
        if (!(fds[0].revents&POLLIN)) return 1;
        int peer=accept4(listener,NULL,NULL,SOCK_NONBLOCK|SOCK_CLOEXEC);
        if (peer<0) {
            if (errno==EINTR || errno==EAGAIN || errno==ECONNABORTED) continue;
            return 1;
        }
        if (handoff_peer(controls[next],peer)) {
            unsigned other=(next+1)%worker_count;
            if (handoff_peer(controls[other],peer)) {
                perror("dispatch native HTTP/2 connection");
            } else {
                next=other;
            }
        }
        next=(next+1)%worker_count;
        close(peer);
    }
}

int main(int argc, char **argv) {
    if (argc != 5) {
        fprintf(stderr, "usage: %s LISTEN_PORT ORIGIN_PORT CERT KEY\n", argv[0]);
        return 2;
    }
    char *end;
    long port = strtol(argv[1], &end, 10);
    if (*end || port < 1 || port > 65535) return 2;
    cpu_set_t mask;
    if (sched_getaffinity(0, sizeof(mask), &mask) || CPU_COUNT(&mask) < worker_count) {
        fprintf(stderr, "native HTTP/2 launcher requires two allowed CPUs\n");
        return 2;
    }

    sigset_t signals, mask_before;
    sigemptyset(&signals);
    sigaddset(&signals, SIGTERM);
    sigaddset(&signals, SIGINT);
    sigaddset(&signals, SIGCHLD);
    if (sigprocmask(SIG_BLOCK, &signals, &mask_before)) return 1;

    pid_t pids[worker_count] = {0};
    int controls[worker_count] = {-1, -1};
    int result = 1;
    int listener=listen_loopback((unsigned short)port);
    int signal_fd=signalfd(-1,&signals,SFD_CLOEXEC);
    if (listener<0 || signal_fd<0) {
        perror("prepare native HTTP/2 listener");
        goto cleanup;
    }
    int cpu = 0;
    for (int i = 0; i < worker_count; ++i) {
        while (!CPU_ISSET(cpu, &mask)) ++cpu;
        int control[2];
        if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, control)) {
            perror("open native HTTP/2 control");
            goto cleanup;
        }
        pids[i] = fork();
        if (pids[i] == 0) exec_worker(cpu, listener, control[1], argv, &mask_before);
        ++cpu;
        close(control[1]);
        controls[i] = control[0];
        if (pids[i] < 0 || expect(controls[i], 'R')) {
            fprintf(stderr, "native HTTP/2 worker did not become ready\n");
            goto cleanup;
        }
    }
    result=dispatch_connections(listener,signal_fd,controls);

cleanup:
    if (listener>=0) close(listener);
    if (signal_fd>=0) close(signal_fd);
    for (int i = 0; i < worker_count; ++i) {
        if (pids[i] > 0) kill(pids[i], SIGTERM);
        if (controls[i] >= 0) close(controls[i]);
    }
    for (int i = 0; i < worker_count; ++i) {
        if (pids[i] > 0)
            while (waitpid(pids[i], NULL, 0) < 0 && errno == EINTR) {}
    }
    return result;
}
