/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
 * Link-time accounting of native heap copies, PCM, codecs and continuations.
 * No allocation is shrunk or retried. Overflow is a harness failure. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <sys/types.h>
#define SLOTS 65536u
#define LIMIT ((size_t)2*1024*1024*1024)
void *__real_malloc(size_t);
void *__real_calloc(size_t,size_t);
void *__real_realloc(void *,size_t);
void __real_free(void *);
char *__real_strdup(const char *);
void *__real_memalign(size_t,size_t);
void *__real_aligned_alloc(size_t,size_t);
int __real_posix_memalign(void **,size_t,size_t);
static struct { void *p; size_t n; } allocations[SLOTS];
static size_t live, peak;
static unsigned slot(void *p) {
    unsigned at=((uintptr_t)p>>4)%SLOTS;
    for(unsigned i=0;i<SLOTS;i++,at=(at+1)%SLOTS)
        if(allocations[at].p==p || !allocations[at].p) return at;
    fputs("native allocation inventory overflow\n",stderr); abort();
}
static void check(size_t n) { if(n>LIMIT-live) { fputs("native storage bound exceeded\n",stderr); abort(); } }
static void add(void *p,size_t n) {
    if(!p) { fputs("native allocation failed\n",stderr); abort(); }
    unsigned at=slot(p); allocations[at].p=p; allocations[at].n=n;
    live+=n; if(live>peak)peak=live;
}
static void remove_ptr(void *p) {
    if(!p)return;
    unsigned at=slot(p);
    if(!allocations[at].p)return; /* libc-owned allocation, not native PCM/application storage */
    live-=allocations[at].n; allocations[at].p=NULL;
    /* Reinsert the collision cluster after deleting an entry. */
    for(unsigned j=(at+1)%SLOTS;allocations[j].p;j=(j+1)%SLOTS) {
        void *q=allocations[j].p; size_t n=allocations[j].n;
        allocations[j].p=NULL; unsigned k=slot(q);
        allocations[k].p=q; allocations[k].n=n;
    }
}
void *__wrap_malloc(size_t n) { if(!n)n=1;check(n); void *p=__real_malloc(n);add(p,n);return p; }
void *__wrap_calloc(size_t n,size_t s) {
    if(s && n>SIZE_MAX/s)abort();size_t bytes=n*s;if(!bytes)bytes=1;check(bytes);
    void *p=__real_calloc(1,bytes);add(p,bytes);return p;
}
void *__wrap_realloc(void *p,size_t n) {
    if(!n) { remove_ptr(p);__real_free(p);return NULL; }
    /* Count both copies during relocation, rather than assuming in-place growth. */
    check(n); void *q=__real_realloc(p,n);
    if(!q)abort();remove_ptr(p);add(q,n);return q;
}
void __wrap_free(void *p) { remove_ptr(p);__real_free(p); }
char *__wrap_strdup(const char *s) { size_t n=strlen(s)+1;check(n);char *p=__real_strdup(s);add(p,n);return p; }
void *__wrap_memalign(size_t a,size_t n) { check(n);void *p=__real_memalign(a,n);add(p,n);return p; }
void *__wrap_aligned_alloc(size_t a,size_t n) { check(n);void *p=__real_aligned_alloc(a,n);add(p,n);return p; }
int __wrap_posix_memalign(void **p,size_t a,size_t n) {
    check(n);int rc=__real_posix_memalign(p,a,n);if(rc)abort();add(*p,n);return 0;
}
void *__wrap_mmap(void *p,size_t n,int prot,int flags,int fd,off_t offset) {
    (void)p;(void)n;(void)prot;(void)flags;(void)fd;(void)offset;
    fputs("unaccounted native memory mapping\n",stderr);abort();
}
uint64_t hfi_storage_live(void) { return live; }
uint64_t hfi_storage_peak(void) { return peak; }
uint64_t hfi_storage_limit(void) { return LIMIT; }
uint64_t hfi_storage_inventory_bytes(void) { return sizeof(allocations); }
