#define _GNU_SOURCE
/* Experimental multi-listener supervisor. Separate socket per backend port; not production qualified. */
#include <linux/seccomp.h>
#include <linux/inet_diag.h>
#include <linux/netlink.h>
#include <linux/sock_diag.h>
#include <netinet/tcp.h>
#include <sys/time.h>
#include <linux/filter.h>
#include <linux/audit.h>
#include <linux/capability.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <sys/un.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <sys/prctl.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <sys/stat.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <time.h>
#include <signal.h>

static volatile sig_atomic_t stopping=0;
static uid_t runtime_uid;
static gid_t runtime_gid;
static int shared_group;
static void stop_signal(int signal_number){(void)signal_number;stopping=1;}
static void fail(const char *s){perror(s);exit(1);}
static void check(int n,const char *s){if(n<0)fail(s);}
static void send_fd(int socket,int fd){
 char byte=1,control[CMSG_SPACE(sizeof(int))]={0};struct iovec v={&byte,1};
 struct msghdr m={.msg_iov=&v,.msg_iovlen=1,.msg_control=control,.msg_controllen=sizeof(control)};
 struct cmsghdr *c=CMSG_FIRSTHDR(&m);c->cmsg_level=SOL_SOCKET;c->cmsg_type=SCM_RIGHTS;c->cmsg_len=CMSG_LEN(sizeof(int));memcpy(CMSG_DATA(c),&fd,sizeof(fd));
 if(sendmsg(socket,&m,0)!=1)fail("send fd");
}
static int recv_fd(int socket){
 char byte=0,control[CMSG_SPACE(sizeof(int)*8)]={0};struct iovec v={&byte,1};
 struct msghdr m={.msg_iov=&v,.msg_iovlen=1,.msg_control=control,.msg_controllen=sizeof(control)};
 if(recvmsg(socket,&m,MSG_CMSG_CLOEXEC)!=1)fail("recv fd");
 int result=-1,count=0;
 for(struct cmsghdr *c=CMSG_FIRSTHDR(&m);c;c=CMSG_NXTHDR(&m,c)){
  if(c->cmsg_level!=SOL_SOCKET||c->cmsg_type!=SCM_RIGHTS)continue;
  size_t n=(c->cmsg_len-CMSG_LEN(0))/sizeof(int);int *fds=(int*)CMSG_DATA(c);
  for(size_t i=0;i<n;i++){if(count++==0)result=fds[i];else close(fds[i]);}
 }
 if(count!=1||(m.msg_flags&(MSG_CTRUNC|MSG_TRUNC))){if(result>=0)close(result);errno=EPROTO;fail("one fd required");}
 return result;
}
/* Refuse live sockets, symlinks, other owners and non-socket paths. Only a
   stale socket belonging to this dedicated UID/group may be removed. */
static void prepare_socket_path(const char *path){
 struct stat before,after;
 if(lstat(path,&before)<0){if(errno==ENOENT)return;fail("inspect old socket");}
 if(!S_ISSOCK(before.st_mode)||before.st_uid!=runtime_uid||before.st_gid!=runtime_gid||before.st_nlink!=1){errno=EPERM;fail("refuse unrelated socket path");}
 int fd=socket(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC|SOCK_NONBLOCK,0);check(fd,"probe old socket");
 struct sockaddr_un address={.sun_family=AF_UNIX};strcpy(address.sun_path,path);
 int result=connect(fd,(struct sockaddr*)&address,sizeof(address));int error=errno;close(fd);
 if(result==0||error!=ECONNREFUSED){errno=EADDRINUSE;fail("refuse live or ambiguous socket");}
 check(lstat(path,&after),"reinspect stale socket");
 if(after.st_dev!=before.st_dev||after.st_ino!=before.st_ino||after.st_uid!=runtime_uid||!S_ISSOCK(after.st_mode)){errno=EPERM;fail("socket path changed");}
 check(unlink(path),"remove own stale socket");
}
static void child_filter(int channel){
 struct sock_filter code[]={
  BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,arch)),
  BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,AUDIT_ARCH_X86_64,1,0),
  BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_KILL_PROCESS),
  BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(struct seccomp_data,nr)),
  BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,SYS_accept4,0,1),
  BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_USER_NOTIF),
  BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ALLOW)
 };
 struct sock_fprog prog={sizeof(code)/sizeof(code[0]),code};
 check(prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0),"nnp");
 int fd=syscall(SYS_seccomp,SECCOMP_SET_MODE_FILTER,SECCOMP_FILTER_FLAG_NEW_LISTENER|SECCOMP_FILTER_FLAG_WAIT_KILLABLE_RECV,&prog);check(fd,"seccomp listener");
 send_fd(channel,fd);close(fd);close(channel);
}
static void read_child(pid_t pid,uintptr_t address,void *buf,size_t size){
 struct iovec l={buf,size},r={(void*)address,size};
 if(process_vm_readv(pid,&l,1,&r,1,0)!=(ssize_t)size)fail("read own child memory");
}
static void write_child(pid_t pid,uintptr_t address,void *buf,size_t size){
 struct iovec l={buf,size},r={(void*)address,size};
 if(process_vm_writev(pid,&l,1,&r,1,0)!=(ssize_t)size)fail("write own child memory");
}
static unsigned long long listener_cache_hits=0,listener_cache_misses=0;
struct listener_cache_entry {uint64_t fd;unsigned long long inode;unsigned port;double checked;};
static struct listener_cache_entry listener_cache[32];

static unsigned long long diag_hits, proc_fallbacks;

/* A state-filtered dump excludes established VPN sockets from route discovery.
 * Each query owns its netlink socket, bounding outstanding message state. */
static unsigned diag_port_family(int family, uint32_t inode)
{
 int fd=socket(AF_NETLINK,SOCK_RAW|SOCK_CLOEXEC,NETLINK_SOCK_DIAG);
 if(fd<0)return 0;
 const struct timeval timeout={.tv_usec=10000};
 const struct sockaddr_nl kernel={.nl_family=AF_NETLINK};
 struct {
  struct nlmsghdr header;
  struct inet_diag_req_v2 request;
 } request={
  .header={.nlmsg_len=sizeof(request),.nlmsg_type=SOCK_DIAG_BY_FAMILY,
           .nlmsg_flags=NLM_F_REQUEST|NLM_F_DUMP,.nlmsg_seq=1},
  .request={.sdiag_family=family,.sdiag_protocol=IPPROTO_TCP,.idiag_states=1U<<TCP_LISTEN}
 };
 unsigned port=0;
 if(setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout))<0||
    sendto(fd,&request,sizeof(request),0,(const struct sockaddr*)&kernel,sizeof(kernel))!=(ssize_t)sizeof(request))
  goto done;
 /* Bound the amount of time a large namespace can hold this broker. */
 for(unsigned batch=0;batch<16;batch++){
  _Alignas(struct nlmsghdr) unsigned char buffer[8192];
  struct sockaddr_nl peer={0};
  struct iovec io={buffer,sizeof(buffer)};
  struct msghdr message={.msg_name=&peer,.msg_namelen=sizeof(peer),.msg_iov=&io,.msg_iovlen=1};
  ssize_t count=recvmsg(fd,&message,batch?MSG_DONTWAIT:0);
  if(count<=0||peer.nl_family!=AF_NETLINK||peer.nl_pid||(message.msg_flags&MSG_TRUNC))break;
  unsigned size=(unsigned)count;
  for(struct nlmsghdr *header=(struct nlmsghdr*)buffer;NLMSG_OK(header,size);header=NLMSG_NEXT(header,size)){
   if(header->nlmsg_seq!=request.header.nlmsg_seq)continue;
   if(header->nlmsg_type==NLMSG_DONE||header->nlmsg_type==NLMSG_ERROR)goto done;
   if(header->nlmsg_type!=SOCK_DIAG_BY_FAMILY||header->nlmsg_len<NLMSG_LENGTH(sizeof(struct inet_diag_msg)))continue;
   const struct inet_diag_msg *item=NLMSG_DATA(header);
   if(item->idiag_inode==inode&&item->idiag_family==family&&item->idiag_state==TCP_LISTEN){
    port=ntohs(item->id.idiag_sport);
    goto done;
   }
  }
 }
done:
 close(fd);
 return port;
}

static unsigned diag_listener_port(uint32_t pid, unsigned long long inode)
{
 char path[64];
 struct stat caller, tracee;
 snprintf(path,sizeof(path),"/proc/%u/ns/net",pid);
 if(inode>UINT32_MAX||stat("/proc/self/ns/net",&caller)||stat(path,&tracee)||
    caller.st_dev!=tracee.st_dev||caller.st_ino!=tracee.st_ino)return 0;
 unsigned port=diag_port_family(AF_INET,(uint32_t)inode);
 return port?port:diag_port_family(AF_INET6,(uint32_t)inode);
}

static unsigned listener_port(uint32_t pid,uint64_t fd){
 char path[128],link[128];snprintf(path,sizeof(path),"/proc/%u/fd/%llu",pid,(unsigned long long)fd);
 ssize_t n=readlink(path,link,sizeof(link)-1);if(n<0)return 0;link[n]=0;
 unsigned long long wanted=0;if(sscanf(link,"socket:[%llu]",&wanted)!=1)return 0;
 struct timespec clock_now;check(clock_gettime(CLOCK_MONOTONIC,&clock_now),"listener cache clock");
 double stamp=clock_now.tv_sec+clock_now.tv_nsec/1e9;
 unsigned slot=0;double oldest=listener_cache[0].checked;
 for(unsigned i=0;i<32;i++){
  struct listener_cache_entry *cached=&listener_cache[i];
  if(cached->inode&&cached->fd==fd){
   slot=i;
   if(cached->inode==wanted&&stamp-cached->checked<1.0){listener_cache_hits++;return cached->port;}
   oldest=-1;break;
  }
  if(cached->checked<oldest){oldest=cached->checked;slot=i;}
 }
 listener_cache_misses++;
 unsigned discovered=diag_listener_port(pid,wanted);
 if(discovered){
  diag_hits++;
  listener_cache[slot]=(struct listener_cache_entry){fd,wanted,discovered,stamp};
  return discovered;
 }
 proc_fallbacks++;

 for(int family=0;family<2;family++){
  snprintf(path,sizeof(path),"/proc/%u/net/%s",pid,family?"tcp6":"tcp");FILE *f=fopen(path,"r");if(!f)continue;
  char line[512];while(fgets(line,sizeof(line),f)){
   unsigned port=0,state=0;unsigned long long inode=0;
   if(sscanf(line,"%*u: %*[^:]:%x %*s %x %*s %*s %*s %*s %*s %llu",&port,&state,&inode)==3&&state==10&&inode==wanted){fclose(f);listener_cache[slot]=(struct listener_cache_entry){fd,wanted,port,stamp};return port;}
  }
  fclose(f);
 }
 return 0;
}

#define MAX_ROUTES 16
#define MAX_CHANNELS 128
#define MAX_REQUESTS 4096
struct waiting {struct waiting *next; unsigned char data[];};
struct route {unsigned port;int inbox,payload;char path[108];struct waiting *head,*tail;unsigned count;double payload_since;dev_t path_device;ino_t path_inode;};
struct channel {int fd,route;double since;};
static double now(void){struct timespec t;check(clock_gettime(CLOCK_MONOTONIC,&t),"clock");return t.tv_sec+t.tv_nsec/1e9;}
static void drop_request(struct route *r){struct waiting *w=r->head;r->head=w->next;if(!r->head)r->tail=NULL;r->count--;free(w);}
static int try_payload(int socket){
 char byte=0,control[CMSG_SPACE(sizeof(int)*8)]={0};struct iovec v={&byte,1};
 struct msghdr m={.msg_iov=&v,.msg_iovlen=1,.msg_control=control,.msg_controllen=sizeof(control)};
 ssize_t got=recvmsg(socket,&m,MSG_CMSG_CLOEXEC|MSG_DONTWAIT);if(got<0)return -1;
 int result=-1,count=0;
 for(struct cmsghdr *c=CMSG_FIRSTHDR(&m);c;c=CMSG_NXTHDR(&m,c)){
  if(c->cmsg_level!=SOL_SOCKET||c->cmsg_type!=SCM_RIGHTS)continue;
  size_t n=(c->cmsg_len-CMSG_LEN(0))/sizeof(int);int *fds=(int*)CMSG_DATA(c);
  for(size_t i=0;i<n;i++){if(count++==0)result=fds[i];else close(fds[i]);}
 }
 if(got!=1||byte!=1||count!=1||(m.msg_flags&(MSG_CTRUNC|MSG_TRUNC))){if(result>=0)close(result);errno=EPROTO;return -1;}
 struct sockaddr_storage peer;socklen_t length=sizeof(peer);int type=0,protocol=0;socklen_t tl=sizeof(type),pl=sizeof(protocol);
 if(getsockopt(result,SOL_SOCKET,SO_TYPE,&type,&tl)<0||type!=SOCK_STREAM||getsockopt(result,SOL_SOCKET,SO_PROTOCOL,&protocol,&pl)<0||protocol!=IPPROTO_TCP||getpeername(result,(struct sockaddr*)&peer,&length)<0||(peer.ss_family!=AF_INET&&peer.ss_family!=AF_INET6)){close(result);errno=EPROTO;return -1;}
 return result;
}

/* An authenticated sender may already have queued its descriptor before
 * accept4 returns. Leave a delayed sender armed for the next poll. */
static void receive_payload(struct route *route, struct channel *channel, double stamp)
{
 int payload = try_payload(channel->fd);
 if (payload < 0 && (errno == EAGAIN || errno == EINTR))
  return;
 close(channel->fd);
 channel->fd = -1;
 if (payload >= 0) {
  route->payload = payload;
  route->payload_since = stamp;
 }
}

int main(int argc,char **argv){
 if(argc<5){fprintf(stderr,"requires socket directory, comma-separated ports, child argv\n");return 2;}
 runtime_uid=geteuid();runtime_gid=getegid();
 check(prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0),"supervisor nnp");
 struct __user_cap_header_struct h={_LINUX_CAPABILITY_VERSION_3,0};struct __user_cap_data_struct caps[2]={{0},{0}};
 check(syscall(SYS_capset,&h,caps),"drop capabilities");
 check(syscall(SYS_capget,&h,caps),"capget");if(caps[0].effective||caps[1].effective||caps[0].permitted||caps[1].permitted)return 2;
 if(mkdir(argv[1],0700)<0&&errno!=EEXIST)fail("create socket directory");
 struct stat directory;check(lstat(argv[1],&directory),"socket directory");
 if(!S_ISDIR(directory.st_mode)||directory.st_uid!=runtime_uid||directory.st_gid!=runtime_gid||(directory.st_mode&0007)){errno=EPERM;fail("requires dedicated private socket directory owned by this runtime");}
 shared_group=(directory.st_mode&0060)==0060;
 struct route routes[MAX_ROUTES]={0};int nr=0;char *ports=strdup(argv[2]);if(!ports)fail("ports");
 char *save=NULL;
 for(char *word=strtok_r(ports,",",&save);word;word=strtok_r(NULL,",",&save)){
  char *end=NULL;unsigned long port=strtoul(word,&end,10);if(*end||port==0||port>65535||nr==MAX_ROUTES)return 2;
  for(int i=0;i<nr;i++)if(routes[i].port==port)return 2;
  struct route *r=&routes[nr++];r->port=port;r->payload=-1;
  if(snprintf(r->path,sizeof(r->path),"%s/%u.sock",argv[1],r->port)>=(int)sizeof(r->path))return 2;
  r->inbox=socket(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC|SOCK_NONBLOCK,0);check(r->inbox,"inbox");
  struct sockaddr_un address={.sun_family=AF_UNIX};strcpy(address.sun_path,r->path);
  prepare_socket_path(r->path);
  check(bind(r->inbox,(struct sockaddr*)&address,sizeof(address)),"bind new socket");
  struct stat owned;check(lstat(r->path,&owned),"record own socket inode");r->path_device=owned.st_dev;r->path_inode=owned.st_ino;check(chmod(r->path,shared_group?0660:0600),"chmod socket");check(listen(r->inbox,256),"listen inbox");
 }
 free(ports);if(nr==0)return 2;
 int pair[2];check(socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,pair),"pair");pid_t parent=getpid(),child=fork();check(child,"fork");
 if(child==0){check(prctl(PR_SET_PDEATHSIG,SIGKILL),"parent death");if(getppid()!=parent)_exit(1);for(int i=0;i<nr;i++)close(routes[i].inbox);close(pair[0]);child_filter(pair[1]);execv(argv[3],&argv[3]);fail("exec child");}
 struct sigaction action={.sa_handler=stop_signal};sigemptyset(&action.sa_mask);
 check(sigaction(SIGTERM,&action,NULL),"SIGTERM handler");check(sigaction(SIGINT,&action,NULL),"SIGINT handler");
 close(pair[1]);int listener=recv_fd(pair[0]);close(pair[0]);
 struct seccomp_notif_sizes sizes;check(syscall(SYS_seccomp,SECCOMP_GET_NOTIF_SIZES,0,&sizes),"sizes");
 struct seccomp_notif *incoming=calloc(1,sizes.seccomp_notif);if(!incoming)fail("incoming");
 struct channel channels[MAX_CHANNELS];for(int i=0;i<MAX_CHANNELS;i++)channels[i].fd=-1;
 unsigned injected=0;
 fprintf(stderr,"{\"binary_child_pid\":%d,\"supervisor_pid\":%d,\"managed_ports\":%d}\n",child,getpid(),nr);
 for(;;){
  int status=0;pid_t ended=0;
  if(stopping){
   if(kill(child,SIGTERM)<0&&errno!=ESRCH)fail("stop own child");
   double limit=now()+2;
   while(!ended&&now()<limit){
    ended=waitpid(child,&status,WNOHANG);if(ended<0&&errno==EINTR){ended=0;continue;}check(ended,"wait stopping child");
    if(!ended){struct timespec pause={0,10000000};nanosleep(&pause,NULL);}
   }
   if(!ended){
    if(kill(child,SIGKILL)<0&&errno!=ESRCH)fail("kill unresponsive own child");
    do{ended=waitpid(child,&status,0);}while(ended<0&&errno==EINTR);check(ended,"reap own child");
   }
  }else{
   ended=waitpid(child,&status,WNOHANG);if(ended<0&&errno==EINTR)continue;check(ended,"wait child");
  }
  if(ended){
   for(int i=0;i<MAX_CHANNELS;i++)if(channels[i].fd>=0)close(channels[i].fd);
   for(int i=0;i<nr;i++){struct route *r=&routes[i];if(r->payload>=0)close(r->payload);while(r->head)drop_request(r);close(r->inbox);struct stat owned;if(lstat(r->path,&owned)==0&&S_ISSOCK(owned.st_mode)&&owned.st_uid==runtime_uid&&owned.st_dev==r->path_device&&owned.st_ino==r->path_inode)unlink(r->path);}
   close(listener);free(incoming);return stopping?0:(!WIFEXITED(status)||WEXITSTATUS(status)||injected==0);
  }
  struct pollfd fds[1+MAX_ROUTES+MAX_CHANNELS];int nf=1+nr+MAX_CHANNELS;
  fds[0]=(struct pollfd){listener,POLLIN,0};int free_slot=0;while(free_slot<MAX_CHANNELS&&channels[free_slot].fd>=0)free_slot++;
  for(int i=0;i<nr;i++)fds[1+i]=(struct pollfd){routes[i].inbox,free_slot<MAX_CHANNELS?POLLIN:0,0};
  /* events=0 still reports POLLHUP. Hide deferred closed channels entirely,
     otherwise a full route payload makes poll spin and starves the same quota. */
  for(int i=0;i<MAX_CHANNELS;i++){
   int readable=channels[i].fd>=0&&routes[channels[i].route].payload<0;
   fds[1+nr+i]=(struct pollfd){readable?channels[i].fd:-1,readable?POLLIN:0,0};
  }
  int polled=poll(fds,nf,100);if(polled<0&&errno==EINTR)continue;check(polled,"poll");double stamp=now();
  if(fds[0].revents&POLLIN){
   memset(incoming,0,sizes.seccomp_notif);int rc=ioctl(listener,SECCOMP_IOCTL_NOTIF_RECV,incoming);
   if(rc<0&&(errno==ENOENT||errno==EINTR)){continue;}check(rc,"receive notification");
   unsigned port=listener_port(incoming->pid,incoming->data.args[0]);int selected=-1;for(int i=0;i<nr;i++)if(routes[i].port==port)selected=i;
   if(selected<0){struct seccomp_notif_resp response={.id=incoming->id,.flags=SECCOMP_USER_NOTIF_FLAG_CONTINUE};rc=ioctl(listener,SECCOMP_IOCTL_NOTIF_SEND,&response);if(rc<0&&errno!=ENOENT)fail("continue unrelated accept");}
   else{
    struct route *r=&routes[selected];if(r->count==MAX_REQUESTS){errno=ENOBUFS;fail("request bound");}
    struct waiting *w=calloc(1,sizeof(*w)+sizes.seccomp_notif);if(!w)fail("request allocation");memcpy(w->data,incoming,sizes.seccomp_notif);
    if(r->tail){r->tail->next=w;}else{r->head=w;}r->tail=w;r->count++;
   }
  }
  for(int i=0;i<MAX_CHANNELS;i++)if(channels[i].fd>=0){
   struct route *r=&routes[channels[i].route];
   if(r->payload<0&&(fds[1+nr+i].revents&(POLLIN|POLLHUP|POLLERR))){
    receive_payload(r, &channels[i], stamp);
   }else if(stamp-channels[i].since>5){close(channels[i].fd);channels[i].fd=-1;}
  }
  for(int i=0;i<nr;i++)if(fds[1+i].revents&POLLIN){
   int slot=0;while(slot<MAX_CHANNELS&&channels[slot].fd>=0)slot++;if(slot==MAX_CHANNELS)break;
   int fd=accept4(routes[i].inbox,NULL,NULL,SOCK_CLOEXEC|SOCK_NONBLOCK);if(fd<0&&(errno==EAGAIN||errno==EINTR))continue;check(fd,"inbox accept");
   struct ucred peer;socklen_t len=sizeof(peer);check(getsockopt(fd,SOL_SOCKET,SO_PEERCRED,&peer,&len),"sender credentials");
   if(peer.uid!=runtime_uid&&!(shared_group&&peer.gid==runtime_gid)){close(fd);continue;}
   channels[slot]=(struct channel){fd,i,stamp};
   if(routes[i].payload<0)
    receive_payload(&routes[i], &channels[slot], stamp);
  }
  for(int i=0;i<nr;i++){
   struct route *r=&routes[i];
   while(r->head){struct seccomp_notif *request=(struct seccomp_notif*)r->head->data;uint64_t id=request->id;if(ioctl(listener,SECCOMP_IOCTL_NOTIF_ID_VALID,&id)==0)break;drop_request(r);}
   if(r->payload<0||!r->head){if(r->payload>=0&&stamp-r->payload_since>5){close(r->payload);r->payload=-1;}continue;}
   struct seccomp_notif *request=(struct seccomp_notif*)r->head->data;uint64_t id=request->id;
   struct sockaddr_storage peer;socklen_t length=sizeof(peer);check(getpeername(r->payload,(struct sockaddr*)&peer,&length),"original peer");
   if(request->data.args[1]&&request->data.args[2]){
    socklen_t capacity=0;read_child(request->pid,request->data.args[2],&capacity,sizeof(capacity));
    if(ioctl(listener,SECCOMP_IOCTL_NOTIF_ID_VALID,&id)<0){drop_request(r);continue;}
    write_child(request->pid,request->data.args[1],&peer,capacity<length?capacity:length);write_child(request->pid,request->data.args[2],&length,sizeof(length));
   }
   int flags=fcntl(r->payload,F_GETFL);check(flags,"flags");
   int accepted_flags=(request->data.args[3]&SOCK_NONBLOCK)?flags|O_NONBLOCK:flags&~O_NONBLOCK;
   if(accepted_flags!=flags)
    check(fcntl(r->payload,F_SETFL,accepted_flags),"accepted flags");
   struct seccomp_notif_addfd add={.id=id,.flags=SECCOMP_ADDFD_FLAG_SEND,.srcfd=r->payload,.newfd_flags=(request->data.args[3]&SOCK_CLOEXEC)?O_CLOEXEC:0};
   int rc=ioctl(listener,SECCOMP_IOCTL_NOTIF_ADDFD,&add);if(rc<0&&errno==ENOENT){drop_request(r);continue;}check(rc,"atomic FD injection");
   close(r->payload);r->payload=-1;drop_request(r);injected++;
   fprintf(stderr,"{\"injected_fd\":%d,\"backend_port\":%u,\"supervisor_uid\":%u,\"cap_eff\":0,\"listener_cache_hits\":%llu,\"listener_cache_misses\":%llu,\"diag_hits\":%llu,\"proc_fallbacks\":%llu}\n",rc,r->port,(unsigned)runtime_uid,listener_cache_hits,listener_cache_misses,diag_hits,proc_fallbacks);
  }
 }
}
