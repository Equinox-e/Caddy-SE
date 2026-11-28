/* Copyright 2026 Bedolaga-Caddy contributors. SPDX-License-Identifier: Apache-2.0 */
#define _GNU_SOURCE
#include <sys/socket.h>
#include <sys/epoll.h>
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <sys/un.h>
#include <sys/stat.h>
#include <sys/prctl.h>
#include <sys/wait.h>
#include <linux/capability.h>
#include <sys/syscall.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <limits.h>

#define MAX_HELLO 16384
#define MAX_FRONT 4096
#define MAX_ROUTES 128
struct route {unsigned port;int proxy_v2;char host[256];struct stat identity;struct sockaddr_storage target;socklen_t target_len;};
struct relay {size_t chunk_size;int pipes[2][2],eof[2],shut[2],connected;size_t pending[2];uint32_t masks[2];unsigned char prefix[52];size_t prefix_sent,prefix_size,initial_size;unsigned char *initial;};
struct connection {int tcp,channel,route,pending_index;uint32_t generation;int tcp_armed;uint64_t started;struct relay *relay;};
static int log_level=3;
static uint64_t matching_timeout_ns=UINT64_C(3000000000);
static unsigned long coalesced_sessions;
static struct route routes[MAX_ROUTES];static int nr,ep,listenfd;static struct stat directory;
static struct connection connections[MAX_FRONT];static volatile sig_atomic_t stopping;
static int free_slots[MAX_FRONT],pending_slots[MAX_FRONT],free_count,pending_count;
static uint64_t event_key(int i,int direction){return (uint64_t)connections[i].generation<<32|((uint32_t)i*2+(uint32_t)direction);}
static void remove_pending(int i){
 int at=connections[i].pending_index;if(at<0)return;
 int last=pending_slots[--pending_count];pending_slots[at]=last;connections[last].pending_index=at;connections[i].pending_index=-1;
}
static int take_slot(int fd,uint64_t now){
 if(!free_count)return -1;
 int i=free_slots[--free_count];uint32_t generation=connections[i].generation+1;
 connections[i]=(struct connection){.tcp=fd,.channel=-1,.route=-1,.pending_index=pending_count,.generation=generation,.started=now};
 pending_slots[pending_count++]=i;return i;
}
static void signal_stop(int sig){(void)sig;stopping=1;}
static double clock_now(void){struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))abort();return t.tv_sec+t.tv_nsec/1e9;}
static uint64_t clock_ns(void){struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))abort();return (uint64_t)t.tv_sec*UINT64_C(1000000000)+(uint64_t)t.tv_nsec;}
static int expired(const struct connection *c,uint64_t now){return !c->relay && now-c->started>=(c->route<0?matching_timeout_ns:UINT64_C(3000000000));}
static void native_log(int level,int fd,const char *message){
 if(level<log_level)return;struct timespec stamp;if(clock_gettime(CLOCK_REALTIME,&stamp))return;char address[INET6_ADDRSTRLEN]="unknown";unsigned port=0;struct sockaddr_storage peer;socklen_t n=sizeof(peer);
 if(fd>=0&&getpeername(fd,(struct sockaddr*)&peer,&n)==0){
  if(peer.ss_family==AF_INET){struct sockaddr_in *a=(struct sockaddr_in*)&peer;inet_ntop(AF_INET,&a->sin_addr,address,sizeof(address));port=ntohs(a->sin_port);}
  else if(peer.ss_family==AF_INET6){struct sockaddr_in6 *a=(struct sockaddr_in6*)&peer;inet_ntop(AF_INET6,&a->sin6_addr,address,sizeof(address));port=ntohs(a->sin6_port);}
 }
 fprintf(stderr,"{\"level\":\"%s\",\"ts\":%.6f,\"logger\":\"layer4\",\"msg\":\"%s\",\"remote\":\"%s:%u\"}\n",level==1?"info":level==2?"warn":"error",((double)stamp.tv_sec+stamp.tv_nsec/1e9),message,address,port);
}
static void fail(const char *s){perror(s);exit(1);}
static unsigned u16(const unsigned char *p){return ((unsigned)p[0]<<8)|p[1];}

/* Returns 1 for a complete named ClientHello, 0 for an incomplete prefix,
 * and -1 for an unsupported/malformed/non-named prefix. Never consumes TCP. */
static int hello_name(const unsigned char *wire,size_t size,char name[256]){
 unsigned char body[MAX_HELLO];size_t pos=0,used=0,needed=0;
 while(!needed||used<needed){
  if(size-pos<5)return size==MAX_HELLO?-1:0;
  if(wire[pos]!=22)return -1;
  size_t length=u16(wire+pos+3);pos+=5;
  if(length>MAX_HELLO-used||length>MAX_HELLO-pos)return -1;
  if(size-pos<length)return size==MAX_HELLO?-1:0;
  memcpy(body+used,wire+pos,length);used+=length;pos+=length;
  if(used>=4){if(body[0]!=1)return -1;needed=4+((size_t)body[1]<<16)+((size_t)body[2]<<8)+body[3];if(needed>MAX_HELLO||needed<4)return -1;}
 }
 size_t n=needed,p=4;if(n-p<35)return -1;p+=34;
 size_t length=body[p++];if(length>n-p)return -1;p+=length;
 if(n-p<2)return -1;length=u16(body+p);p+=2;if(length>n-p||(length&1))return -1;p+=length;
 if(n-p<1)return -1;length=body[p++];if(length>n-p)return -1;p+=length;
 if(n-p<2)return -1;size_t extensions=u16(body+p);p+=2;if(extensions!=n-p)return -1;
 while(p<n){
  if(n-p<4)return -1;unsigned type=u16(body+p);length=u16(body+p+2);p+=4;if(length>n-p)return -1;
  if(type==0){
   if(length<2)return -1;size_t end=p+length,list=u16(body+p);p+=2;if(list!=end-p)return -1;
   int found=0;
   while(p<end){
    if(end-p<3)return -1;unsigned kind=body[p++];size_t len=u16(body+p);p+=2;if(len>end-p)return -1;
    if(kind==0){if(found||len==0||len>255)return -1;for(size_t i=0;i<len;i++){unsigned char c=body[p+i];if(c==0||c>=128)return -1;name[i]=(char)((c>='A'&&c<='Z')?c+32:c);}name[len]=0;found=1;}
    p+=len;
   }
   return found?1:-1;
  }
  p+=length;
 }
 return -1;
}
static int arm_client(int i){
 struct connection *c=&connections[i];
 if(c->tcp_armed)return 0;
 struct epoll_event ev={.events=EPOLLIN|EPOLLET|EPOLLRDHUP,.data.u64=event_key(i,0)};
 if(epoll_ctl(ep,EPOLL_CTL_ADD,c->tcp,&ev))return -1;
 c->tcp_armed=1;
 return 0;
}
static void disarm_client(struct connection *c){
 if(!c->tcp_armed)return;
 epoll_ctl(ep,EPOLL_CTL_DEL,c->tcp,NULL);
 c->tcp_armed=0;
}
static void close_connection(int i){struct connection *c=&connections[i];if(c->tcp<0)return;remove_pending(i);disarm_client(c);close(c->tcp);if(c->channel>=0){epoll_ctl(ep,EPOLL_CTL_DEL,c->channel,NULL);close(c->channel);}if(c->relay){for(int d=0;d<2;d++)for(int k=0;k<2;k++)if(c->relay->pipes[d][k]>=0)close(c->relay->pipes[d][k]);free(c->relay->initial);free(c->relay);}uint32_t generation=c->generation;*c=(struct connection){.tcp=-1,.channel=-1,.route=-1,.pending_index=-1,.generation=generation};free_slots[free_count++]=i;}
static int same_stat(const struct stat *a,const struct stat *b){return a->st_dev==b->st_dev&&a->st_ino==b->st_ino;}
static int socket_identity(const char *dir,unsigned port,struct stat *s,char path[108]){
 struct stat d;if(lstat(dir,&d)||!same_stat(&d,&directory)||!S_ISDIR(d.st_mode)||d.st_uid!=geteuid()||(d.st_mode&0077))return -1;
 if(snprintf(path,108,"%s/%u.sock",dir,port)>=108)return -1;
 if(lstat(path,s)||!S_ISSOCK(s->st_mode)||s->st_nlink!=1||s->st_uid!=d.st_uid||s->st_gid!=d.st_gid||(s->st_mode&0077))return -1;
 return 0;
}
static int send_right(int i,const char *dir){
 struct connection *c=&connections[i];struct route *r=&routes[c->route];char path[108];struct stat before,after;
 if(socket_identity(dir,r->port,&before,path)||!same_stat(&before,&r->identity))return -1;
 if(c->channel<0){
  c->channel=socket(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC|SOCK_NONBLOCK,0);if(c->channel<0)return -1;
  struct sockaddr_un addr={.sun_family=AF_UNIX};strcpy(addr.sun_path,path);
  if(connect(c->channel,(struct sockaddr*)&addr,sizeof(addr))<0){
   if(errno==EAGAIN||errno==EINTR){close(c->channel);c->channel=-1;return 0;}
   if(errno!=EINPROGRESS)return -1;
  }
  struct epoll_event ev={.events=EPOLLOUT|EPOLLET,.data.u64=event_key(i,1)};if(epoll_ctl(ep,EPOLL_CTL_ADD,c->channel,&ev))return -1;
 }
 int error=0;socklen_t len=sizeof(error);if(getsockopt(c->channel,SOL_SOCKET,SO_ERROR,&error,&len)||error)return -1;
 struct ucred peer;len=sizeof(peer);if(getsockopt(c->channel,SOL_SOCKET,SO_PEERCRED,&peer,&len)||peer.uid!=before.st_uid)return -1;
 if(socket_identity(dir,r->port,&after,path)||!same_stat(&after,&before))return -1;
 char one=1,control[CMSG_SPACE(sizeof(int))]={0};struct iovec io={&one,1};struct msghdr msg={.msg_iov=&io,.msg_iovlen=1,.msg_control=control,.msg_controllen=sizeof(control)};
 struct cmsghdr *cm=CMSG_FIRSTHDR(&msg);cm->cmsg_level=SOL_SOCKET;cm->cmsg_type=SCM_RIGHTS;cm->cmsg_len=CMSG_LEN(sizeof(int));memcpy(CMSG_DATA(cm),&c->tcp,sizeof(int));
 ssize_t sent=sendmsg(c->channel,&msg,MSG_DONTWAIT|MSG_NOSIGNAL);if(sent<0&&(errno==EAGAIN||errno==EINTR))return 0;
 return sent==1?1:-1;
}
static int proxy_v2_header(int tcp, struct relay *relay)
{
 struct sockaddr_storage from,to;
 socklen_t from_size=sizeof(from),to_size=sizeof(to);
 if(getpeername(tcp,(struct sockaddr *)&from,&from_size)||
    getsockname(tcp,(struct sockaddr *)&to,&to_size)||
    from.ss_family!=to.ss_family)return -1;
 static const unsigned char signature[]={13,10,13,10,0,13,10,81,85,73,84,10};
 unsigned char *prefix=relay->prefix;
 memcpy(prefix,signature,sizeof(signature));
 prefix[12]=0x21;
 if(from.ss_family==AF_INET){
  const struct sockaddr_in *src=(const struct sockaddr_in *)&from,*dst=(const struct sockaddr_in *)&to;
  prefix[13]=0x11;prefix[14]=0;prefix[15]=12;
  memcpy(prefix+16,&src->sin_addr,4);memcpy(prefix+20,&dst->sin_addr,4);
  memcpy(prefix+24,&src->sin_port,2);memcpy(prefix+26,&dst->sin_port,2);
  relay->prefix_size=28;
 }else if(from.ss_family==AF_INET6){
  const struct sockaddr_in6 *src=(const struct sockaddr_in6 *)&from,*dst=(const struct sockaddr_in6 *)&to;
  if(IN6_IS_ADDR_V4MAPPED(&src->sin6_addr)&&IN6_IS_ADDR_V4MAPPED(&dst->sin6_addr)){
   prefix[13]=0x11;prefix[14]=0;prefix[15]=12;
   memcpy(prefix+16,&src->sin6_addr.s6_addr[12],4);memcpy(prefix+20,&dst->sin6_addr.s6_addr[12],4);
   memcpy(prefix+24,&src->sin6_port,2);memcpy(prefix+26,&dst->sin6_port,2);
   relay->prefix_size=28;
   return 0;
  }
  prefix[13]=0x21;prefix[14]=0;prefix[15]=36;
  memcpy(prefix+16,&src->sin6_addr,16);memcpy(prefix+32,&dst->sin6_addr,16);
  memcpy(prefix+48,&src->sin6_port,2);memcpy(prefix+50,&dst->sin6_port,2);
  relay->prefix_size=52;
 }else return -1;
 return 0;
}

/* Auxiliary raw TCP forwarding keeps payload in bounded kernel pipes. LT
 * readiness is armed only for useful reads/writes, preventing both busy loops
 * under backpressure and stranded bytes when a fairness budget is exhausted. */
static int arm_relay(int i){
 struct connection *c=&connections[i];struct relay *r=c->relay;int fds[2]={c->tcp,c->channel};
 for(int d=0;d<2;d++){
  uint32_t mask=0;if(!r->connected||r->prefix_sent<r->prefix_size+r->initial_size){if(d==1)mask=EPOLLOUT;}
  else{if(!r->eof[d]&&!r->pending[d])mask|=EPOLLIN|EPOLLRDHUP;if(r->pending[1-d])mask|=EPOLLOUT;}
  if(mask!=r->masks[d]){struct epoll_event ev={.events=mask,.data.u64=event_key(i,d)};if(epoll_ctl(ep,EPOLL_CTL_MOD,fds[d],&ev))return -1;r->masks[d]=mask;}
 }
 return 0;
}
static int process_relay(int i){
 struct connection *c=&connections[i];struct relay *r=c->relay;int fds[2]={c->tcp,c->channel};
 if(!r->connected){
  int error=0;socklen_t n=sizeof(error);if(getsockopt(c->channel,SOL_SOCKET,SO_ERROR,&error,&n)||error)return -1;
  struct sockaddr_storage peer;n=sizeof(peer);if(getpeername(c->channel,(struct sockaddr*)&peer,&n)){if(errno==ENOTCONN)return arm_relay(i);return -1;}r->connected=1;
 }
 while(r->prefix_sent<r->prefix_size+r->initial_size){
  struct iovec vectors[2];
  size_t count=0;
  if(r->prefix_sent<r->prefix_size)
   vectors[count++]=(struct iovec){r->prefix+r->prefix_sent,r->prefix_size-r->prefix_sent};
  size_t initial_sent=r->prefix_sent>r->prefix_size?r->prefix_sent-r->prefix_size:0;
  if(initial_sent<r->initial_size)
   vectors[count++]=(struct iovec){r->initial+initial_sent,r->initial_size-initial_sent};
  struct msghdr head={.msg_iov=vectors,.msg_iovlen=count};
  ssize_t sent=sendmsg(c->channel,&head,MSG_NOSIGNAL);
  if(sent<0){
   if(errno==EINTR)continue;
   if(errno==EAGAIN)return arm_relay(i);
   return -1;
  }
  if(!sent)return -1;
  r->prefix_sent+=(size_t)sent;
 }
 if(r->initial){free(r->initial);r->initial=NULL;}
 for(int d=0;d<2;d++){
  size_t budget=256*1024;
  while(budget){
   if(r->pending[d]){
    ssize_t sent=splice(r->pipes[d][0],NULL,fds[1-d],NULL,r->pending[d],SPLICE_F_MOVE|SPLICE_F_NONBLOCK);
    if(sent<0){if(errno==EINTR)continue;if(errno==EAGAIN)break;return -1;}
    if(sent==0)return -1;r->pending[d]-=(size_t)sent;budget-=(size_t)sent<budget?(size_t)sent:budget;
    if(r->pending[d]||!budget)break;
   }
   if(r->eof[d])break;
   ssize_t received=splice(fds[d],NULL,r->pipes[d][1],NULL,r->chunk_size,SPLICE_F_MOVE|SPLICE_F_NONBLOCK);
   if(received<0){if(errno==EINTR)continue;if(errno==EAGAIN)break;return -1;}
   if(received==0){r->eof[d]=1;break;}r->pending[d]=(size_t)received;
  }
  if(r->eof[d]&&!r->pending[d]&&!r->shut[d]){if(shutdown(fds[1-d],SHUT_WR)&&errno!=ENOTCONN)return -1;r->shut[d]=1;}
 }
 if(r->eof[0]&&r->eof[1]&&!r->pending[0]&&!r->pending[1])return 1;
 return arm_relay(i);
}
static int start_relay(int i,size_t peeked){
 struct connection *c=&connections[i];struct route *route=&routes[c->route];
 c->relay=calloc(1,sizeof(struct relay));if(!c->relay)return -1;struct relay *r=c->relay;
 for(int d=0;d<2;d++){r->masks[d]=UINT32_MAX;for(int k=0;k<2;k++)r->pipes[d][k]=-1;}
 if(route->proxy_v2&&proxy_v2_header(c->tcp,r))return -1;
 if(route->proxy_v2&&peeked){
  /* The matcher owns this fd and has already looked at these bytes.
     Stream any unread bytes through the normal splice path. */
  if(peeked>2048)peeked=2048;
  r->initial=malloc(peeked);if(!r->initial)return -1;
  ssize_t amount;
  do{amount=recv(c->tcp,r->initial,peeked,MSG_DONTWAIT);}while(amount<0&&errno==EINTR);
  if(amount<0&&errno!=EAGAIN&&errno!=EWOULDBLOCK)return -1;
  if(amount>0){r->initial_size=(size_t)amount;coalesced_sessions++;}
 }
 r->chunk_size=route->proxy_v2?8192:4096;
 for(int d=0;d<2;d++){
  if(pipe2(r->pipes[d],O_NONBLOCK|O_CLOEXEC))return -1;
  int capacity=fcntl(r->pipes[d][0],F_SETPIPE_SZ,(int)r->chunk_size);
  if(capacity<0&&errno==EPERM)capacity=fcntl(r->pipes[d][0],F_GETPIPE_SZ);
  if(capacity<=0)return -1;
  if((size_t)capacity<r->chunk_size)r->chunk_size=(size_t)capacity;
 }
 c->channel=socket(route->target.ss_family,SOCK_STREAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0);if(c->channel<0)return -1;
 int yes=1,idle=15,interval=15,count=9;int sockets[2]={c->tcp,c->channel};
 int tcp_sockets=route->target.ss_family==AF_UNIX?1:2;
 for(int d=0;d<tcp_sockets;d++)if(setsockopt(sockets[d],IPPROTO_TCP,TCP_NODELAY,&yes,sizeof(yes))||setsockopt(sockets[d],SOL_SOCKET,SO_KEEPALIVE,&yes,sizeof(yes))||setsockopt(sockets[d],IPPROTO_TCP,TCP_KEEPIDLE,&idle,sizeof(idle))||setsockopt(sockets[d],IPPROTO_TCP,TCP_KEEPINTVL,&interval,sizeof(interval))||setsockopt(sockets[d],IPPROTO_TCP,TCP_KEEPCNT,&count,sizeof(count)))return -1;
 if(connect(c->channel,(struct sockaddr*)&route->target,route->target_len)<0){if(errno!=EINPROGRESS&&errno!=EINTR)return -1;}
 else r->connected=1;
 struct epoll_event ev={.events=EPOLLOUT,.data.u64=event_key(i,1)};if(epoll_ctl(ep,EPOLL_CTL_ADD,c->channel,&ev))return -1;r->masks[1]=EPOLLOUT;remove_pending(i);
 if(arm_relay(i))return -1;return process_relay(i);
}
static void process_client(int i,const char *dir){
 struct connection *c=&connections[i];if(c->tcp<0)return;
 if(c->relay){int result=process_relay(i);if(result){if(result<0)native_log(3,c->tcp,"upstream connection failed");close_connection(i);}return;}
 if(expired(c,clock_ns())){native_log(3,c->tcp,"matching timeout");close_connection(i);return;}
 if(c->route<0){unsigned char wire[MAX_HELLO];char host[256];ssize_t n=recv(c->tcp,wire,sizeof(wire),MSG_PEEK|MSG_DONTWAIT);
  if(n<0&&(errno==EAGAIN||errno==EINTR))return;if(n<=0){close_connection(i);return;}
  int status=hello_name(wire,(size_t)n,host);if(status==0)return;if(status<0){close_connection(i);return;}
  for(int r=0;r<nr;r++)if(strcmp(host,routes[r].host)==0){c->route=r;break;}
  if(c->route<0){close_connection(i);return;}
  /* Matching is complete; Unix inbox backpressure gets its own bounded wait. */
  c->started=clock_ns();
  if(routes[c->route].target_len){int result=arm_client(i)?-1:start_relay(i,(size_t)n);if(result){if(result<0)native_log(3,c->tcp,"upstream connection failed");close_connection(i);}return;}
  disarm_client(c);
 }
 int sent=send_right(i,dir);if(sent!=0)close_connection(i);
}
static int read_plan(const char *path,pid_t owner){
 int fd=open(path,O_RDONLY|O_NOFOLLOW|O_CLOEXEC);if(fd<0)return -1;struct stat st;
 if(fstat(fd,&st)||!S_ISREG(st.st_mode)||st.st_uid!=geteuid()||st.st_nlink!=1||(st.st_mode&0077)||st.st_size>65536){close(fd);return -1;}
 FILE *f=fdopen(fd,"r");if(!f){close(fd);return -1;}char line[512],*save=NULL,*end=NULL;
 if(!fgets(line,sizeof(line),f)){fclose(f);return -1;}
 char *version=strtok_r(line," \t\r\n",&save),*pid_text=strtok_r(NULL," \t\r\n",&save);
 if(!version||!pid_text){fclose(f);return -1;}
 errno=0;long pid=strtol(pid_text,&end,10);
 if(errno||*end||pid!=(long)owner){fclose(f);return -1;}
 int extended=strcmp(version,"BDFR3")==0;
 if(strcmp(version,"BDFR2")==0||extended){
  char *duration=strtok_r(NULL," \t\r\n",&save);
  if(!duration||duration[0]<'0'||duration[0]>'9'){fclose(f);return -1;}
  errno=0;unsigned long long ns=strtoull(duration,&end,10);
  if(errno||*end||ns==0||ns>INT64_MAX){fclose(f);return -1;}matching_timeout_ns=(uint64_t)ns;
 }else if(strcmp(version,"BDFR1")!=0){fclose(f);return -1;}
 if(extended){char *level=strtok_r(NULL," \t\r\n",&save);if(!level||strlen(level)!=1||level[0]<'1'||level[0]>'3'){fclose(f);return -1;}log_level=level[0]-'0';}
 if(strtok_r(NULL," \t\r\n",&save)){fclose(f);return -1;}
 while(fgets(line,sizeof(line),f)){
  if(extended){
   size_t line_length=strlen(line);int tabs=0;
   if(!line_length||line[line_length-1]!='\n'){fclose(f);return -1;}
   for(size_t k=0;k<line_length;k++){if(line[k]=='\t'){tabs++;if(k==0||line[k-1]=='\t'||k+1>=line_length||line[k+1]=='\n'||line[k+1]=='\r'){fclose(f);return -1;}}}
   if(nr==MAX_ROUTES){fclose(f);return -1;}
   char *cursor=NULL,*kind=strtok_r(line,"\t\r\n",&cursor);
   if(!kind||strlen(kind)!=1){fclose(f);return -1;}
   bool unix_target=kind[0]=='U';
   int fields=(kind[0]=='H'||unix_target)?2:3;
   if(tabs!=fields){fclose(f);return -1;}
   char *port_text=unix_target?NULL:strtok_r(NULL,"\t\r\n",&cursor);
   char *host=strtok_r(NULL,"\t\r\n",&cursor);
   char *target=strtok_r(NULL,"\t\r\n",&cursor);
   if(!host||!host[0]||strlen(host)>255||strtok_r(NULL,"\t\r\n",&cursor)){fclose(f);return -1;}
   unsigned long port=0;
   if(!unix_target){
    if(!port_text||port_text[0]<'0'||port_text[0]>'9'){fclose(f);return -1;}
    errno=0;port=strtoul(port_text,&end,10);
    if(errno||*end||port==0||port>65535){fclose(f);return -1;}
   }
   for(char *p=host;*p;p++)if(!((*p>='a'&&*p<='z')||(*p>='0'&&*p<='9')||*p=='.'||*p=='-'||*p=='_')){fclose(f);return -1;}
   struct route *r=&routes[nr];r->port=(unsigned)port;strcpy(r->host,host);
   if(unix_target){
    struct sockaddr_un *local=(struct sockaddr_un *)&r->target;
    if(!target||target[0]!='/'||!target[1]||strlen(target)>=sizeof(local->sun_path)){fclose(f);return -1;}
    local->sun_family=AF_UNIX;
    memcpy(local->sun_path,target,strlen(target)+1);
    r->target_len=sizeof(*local);
    r->proxy_v2=1;
   }else if(kind[0]=='H'){if(target){fclose(f);return -1;}}
   else if((kind[0]=='T'||kind[0]=='P')&&target){
    r->proxy_v2=kind[0]=='P';
    struct sockaddr_in *v4=(struct sockaddr_in*)&r->target;struct sockaddr_in6 *v6=(struct sockaddr_in6*)&r->target;
    if(inet_pton(AF_INET,target,&v4->sin_addr)==1){if(ntohl(v4->sin_addr.s_addr)>>24!=127){fclose(f);return -1;}v4->sin_family=AF_INET;v4->sin_port=htons((uint16_t)port);r->target_len=sizeof(*v4);}
    else if(inet_pton(AF_INET6,target,&v6->sin6_addr)==1&&memcmp(&v6->sin6_addr,&in6addr_loopback,sizeof(in6addr_loopback))==0){v6->sin6_family=AF_INET6;v6->sin6_port=htons((uint16_t)port);r->target_len=sizeof(*v6);}
    else{fclose(f);return -1;}
   }else{fclose(f);return -1;}nr++;continue;
  }
  if(nr==MAX_ROUTES){fclose(f);return -1;}char *tab=strchr(line,'\t'),*end=NULL;if(!tab){fclose(f);return -1;}*tab++=0;
  unsigned long port=strtoul(line,&end,10);size_t n=strcspn(tab,"\r\n");if(*end||port==0||port>65535||n==0||n>255){fclose(f);return -1;}
  tab[n]=0;for(size_t k=0;k<n;k++){unsigned char c=tab[k];if(!((c>='a'&&c<='z')||(c>='0'&&c<='9')||c=='.'||c=='-'||c=='_')){fclose(f);return -1;}}
  routes[nr].port=(unsigned)port;strcpy(routes[nr++].host,tab);
 }
 int ok=ferror(f)?-1:0;fclose(f);return nr?ok:-1;
}
static void cleanup_owned(const char *dir,const char *plan){
 struct stat current;if(lstat(dir,&current)||!same_stat(&current,&directory))return;
 const char *name=strrchr(dir,'/');if(!name||strncmp(name+1,"bedolaga-vpn-",13)!=0)return;
 char expected[PATH_MAX];if(snprintf(expected,sizeof(expected),"%s/front.routes",dir)>=(int)sizeof(expected)||strcmp(expected,plan))return;
 struct stat st;if(lstat(plan,&st)||!S_ISREG(st.st_mode)||st.st_uid!=geteuid()||st.st_nlink!=1)return;
 /* A killed broker cannot unlink its inbox. Only remove a socket whose
  * identity was observed during startup; preserve any replacement. */
 for(int i=0;i<nr;i++){if(routes[i].target_len)continue;char path[108];struct stat socket_stat;
  if(socket_identity(dir,routes[i].port,&socket_stat,path)==0&&same_stat(&socket_stat,&routes[i].identity))unlink(path);
 }
 unlink(plan);if(snprintf(expected,sizeof(expected),"%s/xray.json",dir)>=(int)sizeof(expected))return;
 if(lstat(expected,&st)==0&&S_ISREG(st.st_mode)&&st.st_uid==geteuid()&&st.st_nlink==1)unlink(expected);
 rmdir(dir);
}
static int child_exited(pid_t child) {
 if(child<0)return 0;
 pid_t result;
 do{result=waitpid(child,NULL,WNOHANG);}while(result<0&&errno==EINTR);
 if(result<0)fail("native child wait");
 return result==child;
}
static void stop_child(pid_t child) {
 if(child<0)return;
 kill(-child,SIGTERM);
 double deadline=clock_now()+3;
 while(clock_now()<deadline){
  if(child_exited(child))return;
  struct timespec pause={0,10000000};nanosleep(&pause,NULL);
 }
 kill(-child,SIGKILL);
 while(waitpid(child,NULL,0)<0&&errno==EINTR){}
}
static int extra_descriptor(const char *value) {
 char *end;errno=0;
 long fd=strtol(value,&end,10);
 if(errno||end==value||*end||fd<3||fd>INT_MAX)return -1;
 return (int)fd;
}
static pid_t start_child(char *const argv[],int listener_fd,int body_fd) {
 pid_t parent=getpid(),child=fork();
 if(child<0)return -1;
 if(child==0){
  if(setpgid(0,0)||prctl(PR_SET_PDEATHSIG,SIGTERM)||getppid()!=parent)_exit(1);
  if(listener_fd>=0&&fcntl(listener_fd,F_SETFD,0)<0)_exit(1);
  if(body_fd>=0&&fcntl(body_fd,F_SETFD,0)<0)_exit(1);
  execv(argv[0],argv);_exit(1);
 }
 return child;
}
#define MAX_HTTP_WORKERS 8
struct http_worker {
 int listener_fd,body_fd;
 char *args[6];
 pid_t pid;
};

static int http_workers_exited(struct http_worker *workers,int count) {
 for(int i=0;i<count;i++){
  if(child_exited(workers[i].pid)){
   workers[i].pid=-1;
   return 1;
  }
 }
 return 0;
}

static void stop_http_workers(struct http_worker *workers,int count) {
 /* Signal all workers first so shutdown deadlines do not accumulate normally. */
 for(int i=0;i<count;i++)if(workers[i].pid>0)kill(-workers[i].pid,SIGTERM);
 for(int i=0;i<count;i++)stop_child(workers[i].pid);
}
int main(int argc,char **argv){
 int frontend_only=argc==5&&!strcmp(argv[4],"--frontend-only");
 if(!frontend_only&&argc<9){fprintf(stderr,"native router requires inherited listener, owned plan, runtime directory and backend argv\n");return 2;}
 char *end=NULL;long inherited=strtol(argv[1],&end,10);if(*end||inherited<3||inherited>INT_MAX)return 2;listenfd=(int)inherited;
 int protocol=0;socklen_t protocol_len=sizeof(protocol);if(getsockopt(listenfd,SOL_SOCKET,SO_PROTOCOL,&protocol,&protocol_len)||protocol!=IPPROTO_TCP){fprintf(stderr,"native frontend requires a TCP listener; MPTCP is unsupported\n");return 2;}
 int yes=0;socklen_t yn=sizeof(yes);if(getsockopt(listenfd,SOL_SOCKET,SO_ACCEPTCONN,&yes,&yn)||!yes)return 2;
 if(lstat(argv[3],&directory)||!S_ISDIR(directory.st_mode)||directory.st_uid!=geteuid()||(directory.st_mode&0077)||read_plan(argv[2],frontend_only?getppid():getpid()))return 2;
 if(prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0))fail("native nnp");struct __user_cap_header_struct h={_LINUX_CAPABILITY_VERSION_3,0};struct __user_cap_data_struct caps[2]={{0},{0}};if(syscall(SYS_capset,&h,caps))fail("native drop capabilities");
 if(fcntl(listenfd,F_SETFD,FD_CLOEXEC)<0)fail("listener cloexec");int flags=fcntl(listenfd,F_GETFL);if(flags<0||fcntl(listenfd,F_SETFL,flags|O_NONBLOCK)<0)fail("nonblocking listener");
 struct sigaction action={.sa_handler=signal_stop};sigemptyset(&action.sa_mask);if(sigaction(SIGTERM,&action,NULL)||sigaction(SIGINT,&action,NULL))fail("native signals");
 struct sigaction ignored={.sa_handler=SIG_IGN};sigemptyset(&ignored.sa_mask);if(sigaction(SIGPIPE,&ignored,NULL))fail("native SIGPIPE");
 int backend_arg=5,http_count=0;
 struct http_worker http[MAX_HTTP_WORKERS]={0};
 if(!frontend_only){
  while(backend_arg<argc){
   char **fields=argv+backend_arg;
   int is_static=!strcmp(fields[0],"--http-static");
   if(!is_static&&strcmp(fields[0],"--http-proxy"))break;
   int width=is_static?4:5;
   if(http_count==MAX_HTTP_WORKERS||argc-backend_arg<width+4)return 2;
   struct http_worker *worker=&http[http_count];
   worker->pid=-1;
   worker->listener_fd=extra_descriptor(fields[1]);
   worker->body_fd=is_static?extra_descriptor(fields[2]):-1;
   if(worker->listener_fd<0||worker->listener_fd==listenfd||
      (is_static&&(worker->body_fd<0||worker->body_fd==listenfd||
       worker->body_fd==worker->listener_fd)))return 2;
   for(int i=0;i<http_count;i++){
    if(worker->listener_fd==http[i].listener_fd||worker->listener_fd==http[i].body_fd||
       (is_static&&(worker->body_fd==http[i].listener_fd||worker->body_fd==http[i].body_fd)))return 2;
   }
   worker->args[0]=fields[width-1];
   worker->args[1]=is_static?"--static-fd":"--listen-fd";
   worker->args[2]=fields[1];
   worker->args[3]=fields[2];
   if(!is_static)worker->args[4]=fields[3];
   if(fcntl(worker->listener_fd,F_SETFD,FD_CLOEXEC)<0||
      (is_static&&fcntl(worker->body_fd,F_SETFD,FD_CLOEXEC)<0))return 2;
   http_count++;
   backend_arg+=width;
  }
 }
 pid_t child=-1;
 if(!frontend_only){
  char **child_args=calloc((size_t)argc+1,sizeof(char*));if(!child_args)fail("backend argv");
  child_args[0]=argv[backend_arg];child_args[1]=argv[3];child_args[2]=argv[4];
  for(int i=backend_arg+1;i<argc;i++)child_args[i-backend_arg+2]=argv[i];
  child=start_child(child_args,-1,-1);free(child_args);if(child<0)fail("native backend fork");
  for(int i=0;i<http_count;i++){
   struct http_worker *worker=&http[i];
   worker->pid=start_child(worker->args,worker->listener_fd,worker->body_fd);
   close(worker->listener_fd);
   if(worker->body_fd>=0)close(worker->body_fd);
   if(worker->pid<0){
    stop_http_workers(http,i);
    stop_child(child);
    cleanup_owned(argv[3],argv[2]);
    return 1;
   }
  }
 }
 int ready=0,exit_code=1;double deadline=clock_now()+5;
 while(!stopping&&clock_now()<deadline){
  if(child_exited(child)){child=-1;break;}
  if(http_workers_exited(http,http_count))break;
  ready=1;
  for(int i=0;i<nr;i++){if(routes[i].target_len)continue;char path[108];if(socket_identity(argv[3],routes[i].port,&routes[i].identity,path)){ready=0;break;}}
  if(ready)break;struct timespec pause={0,10000000};nanosleep(&pause,NULL);
 }
 if(ready&&!stopping){
  ep=epoll_create1(EPOLL_CLOEXEC);if(ep<0)fail("native epoll");for(int i=0;i<MAX_FRONT;i++){connections[i]=(struct connection){.tcp=-1,.channel=-1,.route=-1,.pending_index=-1};free_slots[free_count++]=MAX_FRONT-1-i;}
  struct epoll_event listen_ev={.events=EPOLLIN,.data.u64=UINT64_MAX};if(epoll_ctl(ep,EPOLL_CTL_ADD,listenfd,&listen_ev))fail("native listen epoll");
  fprintf(stderr,"{\"native_frontend_pid\":%d,\"backend_supervisor_pid\":%d,\"literal_sni_routes\":%d}\n",getpid(),child,nr);
  native_log(1,-1,"native frontend ready");
  while(!stopping){
   if(child_exited(child)){child=-1;break;}
   if(http_workers_exited(http,http_count))break;
   /* Only handshake deadlines and the standalone broker poll need the fast
    * tick. Socket readiness still wakes active relays and new accepts. Bound
    * the idle wait in case a stop signal arrives just before epoll_wait. */
   int wait_ms=frontend_only&&!pending_count?1000:10;
   struct epoll_event events[128];int count=epoll_wait(ep,events,128,wait_ms);if(count<0&&errno==EINTR)continue;if(count<0)fail("native epoll wait");
   for(int j=0;j<count;j++){
    uint64_t key=events[j].data.u64;
    if(key==UINT64_MAX){
     for(int accepted=0;accepted<128&&!stopping;accepted++){int fd=accept4(listenfd,NULL,NULL,SOCK_CLOEXEC|SOCK_NONBLOCK);if(fd<0&&(errno==EAGAIN||errno==EINTR))break;if(fd<0)fail("native accept");
      int i=take_slot(fd,clock_ns());if(i<0){close(fd);continue;}
      process_client(i,argv[3]);
      /* ADD checks current readiness, including bytes arriving during the peek. */
      if(connections[i].tcp>=0&&connections[i].route<0&&arm_client(i))close_connection(i);
     }
    }else{unsigned i=(uint32_t)key/2;if(i<MAX_FRONT&&connections[i].generation==(uint32_t)(key>>32))process_client((int)i,argv[3]);}
   }
   uint64_t now=clock_ns();for(int at=0;at<pending_count;){int i=pending_slots[at];if(expired(&connections[i],now)){native_log(3,connections[i].tcp,"matching timeout");close_connection(i);}else if(connections[i].route>=0)process_client(i,argv[3]);if(at<pending_count&&pending_slots[at]==i)at++;}
  }
  for(int i=0;i<MAX_FRONT;i++)close_connection(i);close(ep);
 }
 if(coalesced_sessions)fprintf(stderr,"{\"coalesced_sessions\":%lu}\n",coalesced_sessions);
 close(listenfd);
 stop_http_workers(http,http_count);
 stop_child(child);
 if(stopping){native_log(1,-1,"native frontend stopped");exit_code=0;}if(!frontend_only)cleanup_owned(argv[3],argv[2]);return exit_code;
}
