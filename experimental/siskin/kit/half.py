from admit import change as sub

def transform(s):
 s=sub(s,'int upstream;\n} se_cell;', '''int upstream;
    // 0=both readable, 1=downstream at EOF, 2=upstream at EOF.
    // The consumer alone can modify this until the slot is cleared.
    uint32_t half;
} se_cell;''')
 s=sub(s,'slot->upstream=up;', 'slot->upstream=up;\n    slot->half=0;')
 s=sub(s,'int ep, const se_cell *cells','int ep, se_cell *cells')
 s=sub(s,'const se_cell *cell=&cells','se_cell *cell=&cells')
 s=sub(s,'events[j].events!=EPOLLIN)', '''(events[j].events!=EPOLLIN &&
                    events[j].events!=(EPOLLIN|EPOLLHUP)))''')
 s=sub(s,'int src=key&1 ?', '''uint32_t side=1+(uint32_t)(key&1);
            if (cell->half==side)
                return (se_result){.code=SE_SLOW,.key=key,.events=events[j].events};
            int src=key&1 ?''')
 s=sub(s,'if (k<0 && errno==EAGAIN) continue;', '''if (k<0 && errno==EAGAIN) {
                if (events[j].events==EPOLLIN) continue;
                return (se_result){.code=SE_SLOW,.key=key,.events=events[j].events};
            }
            // Only pure read pairs may be cached, so at first EOF there is
            // no queued reverse write on src. Stop polling that descriptor
            // until the reverse flow blocks. Do not close either endpoint.
            if (k==0 && !cell->half &&
                 epoll_ctl(ep,EPOLL_CTL_DEL,src,NULL)==0) {
                (void)shutdown(dst,SHUT_WR);
                cell->half=side;
                continue;
            }''')
 s=sub(s,'#include <stdint.h>','#include <stdint.h>\n#include <stddef.h>')
 s=sub(s,'if f!=nil && uint64(slot.id)==id {slot.id=0}', '''if f!=nil && uint64(slot.id)==id {
            // Import the consumer's event mask before handling even a
            // short reverse write. sync must ADD, not MOD, this fd when
            // reactivating it for EPOLLOUT. A stale key cannot clear it.
            if slot.half!=0 {
                side:=int(slot.half)-1
                f.eof[side]=true
                f.interests[side]=0
            }
            slot.id=0
        }''')
 return s

