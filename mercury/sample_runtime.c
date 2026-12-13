/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
 * Cooperative native continuations. Thread creation order is the tie breaker;
 * only a native wait yields. No decoded frames or protocol actions are invented.
 * Unsupported ownership/overflow is fatal, never an apparently quiet barrier. */
#define _XOPEN_SOURCE 700
#define _DEFAULT_SOURCE 1
#define _GNU_SOURCE 1
#define HFI_RUNTIME_IMPLEMENTATION
#include "sample_runtime.h"
#include <ucontext.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#define TASKS 64
#define LOCKS 2048
#define STACK (8*1024*1024)
#define NONE UINT64_MAX
struct task {
    ucontext_t ctx;
    void *stack, *arg, *result;
    void *(*fn)(void *);
    const char *name;
    void *wait;
    uint64_t due;
    uintptr_t sequence, handle;
    int state, role, timeout, joining, saved_errno;
};
/* state: 0 unused, 1 runnable, 2 condition, 3 sleep, 4 mutex, 5 join,
 * 6 done (unreaped), 7 same-boundary timer continuation */
struct lock { pthread_mutex_t *key; int owner, count, recursive; };
static struct task tasks[TASKS];
static struct lock locks[LOCKS];
static ucontext_t owner;
static int current, count, phase, started;
static uint64_t sample, epoch_ns;
static uintptr_t sequence;
static void fail(const char *why) { fprintf(stderr,"sample-runtime: %s\n",why); abort(); }
static struct task *self(void) {
    if (!current) fail("owner attempted a blocking native operation");
    return &tasks[current];
}
static void park(void) {
    self()->saved_errno=errno;
    if (swapcontext(&self()->ctx,&owner)) fail("swapcontext");
    errno=self()->saved_errno;
}
static void ready(struct task *t) { t->state=1; t->wait=NULL; t->due=NONE; }
static void entry(void) {
    struct task *t=self(); errno=0; t->result=t->fn(t->arg); t->state=6;
    for(int i=1;i<=count;i++) if(tasks[i].state==5 && tasks[i].wait==t) ready(&tasks[i]);
    park(); fail("resumed finished continuation");
}
void hfi_runtime_start(uint64_t epoch_ms) {
    if(started || epoch_ms>UINT64_MAX/1000000) fail("invalid runtime initialization");
    started=1; epoch_ns=epoch_ms*1000000; phase=HFI_TIMERS;
}
int hfi_create(pthread_t *id,const pthread_attr_t *a,void *(*fn)(void *),void *arg,const char *name) {
    size_t stack_size=STACK;
    if(a && pthread_attr_getstacksize(a,&stack_size)) fail("native stack size unavailable");
    if(stack_size>STACK) fail("native stack exceeds declared bound");
    int i;
    for(i=1;i<TASKS;i++) if(!tasks[i].state) break;
    if(!started || i==TASKS) fail("continuation inventory exceeded");
    if(sequence>=(UINTPTR_MAX-(TASKS-1))/TASKS) fail("continuation generation exceeded");
    if(i>count) count=i;
    struct task *t=&tasks[i];
    t->sequence=++sequence; t->handle=t->sequence*TASKS+(uintptr_t)i;
    t->fn=fn; t->arg=arg; t->name=name; t->due=NONE; t->state=1;
    t->role=strstr(name,"rx_")?HFI_RX:strstr(name,"tx_thread")?HFI_TX_COMPLETE:
            strstr(name,"hfi_host")?HFI_HOST:HFI_TIMERS;
    t->stack=malloc(stack_size); if(!t->stack || getcontext(&t->ctx)) fail("continuation allocation");
    t->ctx.uc_stack.ss_sp=t->stack; t->ctx.uc_stack.ss_size=stack_size; t->ctx.uc_link=&owner;
    makecontext(&t->ctx,entry,0); *id=(pthread_t)t->handle; return 0;
}
pthread_t hfi_self(void) { return (pthread_t)(current?tasks[current].handle:0); }
int hfi_join(pthread_t id,void **value) {
    uintptr_t handle=(uintptr_t)id;
    int i=(int)(handle%TASKS);
    if(i<1 || i>count || i==current || !tasks[i].state ||
       tasks[i].handle!=handle || tasks[i].joining) return EINVAL;
    struct task *t=&tasks[i];
    t->joining=1;
    while(t->state!=6) { self()->state=5; self()->wait=t; park(); }
    if(value) *value=t->result;
    free(t->stack); memset(t,0,sizeof(*t)); return 0;
}
static int static_recursive(const pthread_mutex_t *key) {
    /* Read only an untouched initializer, never a platform-internal field.
     * Linux and Darwin use distinct, stable static initializer representations.
     * Dynamically initialized locks are registered explicitly below. */
#if defined(PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP)
    static const pthread_mutex_t recursive=PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP;
#elif defined(PTHREAD_RECURSIVE_MUTEX_INITIALIZER)
    static const pthread_mutex_t recursive=PTHREAD_RECURSIVE_MUTEX_INITIALIZER;
#else
#error "Static recursive mutex initializer required on this staged platform"
#endif
    return memcmp(key,&recursive,sizeof(recursive))==0;
}
static struct lock *lock_for(pthread_mutex_t *key,int infer_type) {
    struct lock *free_slot=NULL;
    for(int i=0;i<LOCKS;i++) {
        if(locks[i].key==key) return &locks[i];
        if(!locks[i].key && !free_slot) free_slot=&locks[i];
    }
    if(!free_slot) fail("mutex inventory exceeded");
    free_slot->recursive=infer_type && static_recursive(key);
    free_slot->key=key; free_slot->owner=-1; return free_slot;
}
int hfi_mutex_init(pthread_mutex_t *key,const pthread_mutexattr_t *attr) {
    /* Explicit init may receive indeterminate storage: do not inspect it. */
    struct lock *l=lock_for(key,0); int type=PTHREAD_MUTEX_NORMAL;
    if(l->count) fail("initializing held mutex");
    if(attr && pthread_mutexattr_gettype(attr,&type)) fail("mutex type unavailable");
    l->recursive=type==PTHREAD_MUTEX_RECURSIVE; l->owner=-1; return 0;
}
int hfi_mutex_destroy(pthread_mutex_t *key) {
    struct lock *l=lock_for(key,0); if(l->count) return EBUSY;
    memset(l,0,sizeof(*l)); return 0;
}
int hfi_mutex_trylock(pthread_mutex_t *key) {
    struct lock *l=lock_for(key,1);
    if(l->owner==-1 || (l->owner==current && l->recursive)) { l->owner=current; l->count++; return 0; }
    return EBUSY;
}
int hfi_mutex_lock(pthread_mutex_t *key) {
    while(hfi_mutex_trylock(key)) { self()->state=4; self()->wait=key; park(); }
    return 0;
}
int hfi_mutex_unlock(pthread_mutex_t *key) {
    struct lock *l=lock_for(key,1);
    if(l->owner!=current || !l->count) fail("mutex ownership differs");
    if(--l->count==0) {
        l->owner=-1;
        for(int i=1;i<=count;i++) if(tasks[i].state==4 && tasks[i].wait==key) ready(&tasks[i]);
    }
    return 0;
}
static uint64_t absolute_sample(const struct timespec *ts) {
    if(ts->tv_sec<0 || ts->tv_nsec<0 || ts->tv_nsec>=1000000000) fail("invalid timespec");
    uint64_t ns=(uint64_t)ts->tv_sec*1000000000+(uint64_t)ts->tv_nsec;
    if(ns<=epoch_ns) return 0;
    ns-=epoch_ns;
    /* Round upward to one 8 kHz native sample (six bus samples). */
    return ((ns+124999)/125000)*6;
}
static int wait_cond(pthread_cond_t *c,pthread_mutex_t *m,uint64_t due) {
    struct task *t=self(); t->state=2; t->wait=c; t->due=due; t->timeout=0;
    hfi_mutex_unlock(m); park(); hfi_mutex_lock(m); return t->timeout?ETIMEDOUT:0;
}
int hfi_cond_wait(pthread_cond_t *c,pthread_mutex_t *m) { return wait_cond(c,m,NONE); }
int hfi_cond_timedwait(pthread_cond_t *c,pthread_mutex_t *m,const struct timespec *ts) {
    return wait_cond(c,m,absolute_sample(ts));
}
int hfi_cond_signal(pthread_cond_t *c) {
    struct task *first=NULL;
    for(int i=1;i<=count;i++) if(tasks[i].state==2 && tasks[i].wait==c &&
        (!first || tasks[i].sequence<first->sequence)) first=&tasks[i];
    if(first) ready(first);
    return 0;
}
int hfi_cond_broadcast(pthread_cond_t *c) {
    for(int i=1;i<=count;i++) if(tasks[i].state==2 && tasks[i].wait==c) ready(&tasks[i]);
    return 0;
}
int hfi_usleep(useconds_t us) {
    struct task *t=self(); t->state=3; t->due=sample+((uint64_t)us+124)/125*6;
    if(t->due==sample) t->due+=6;
    park(); return 0;
}
unsigned hfi_sleep(unsigned s) {
    if(s>UINT_MAX/1000000) fail("sleep overflow");
    hfi_usleep(s*1000000); return 0;
}
int hfi_clock_gettime(clockid_t id,struct timespec *ts) {
    if(id!=CLOCK_REALTIME && id!=CLOCK_MONOTONIC) fail("unsupported native clock");
    uint64_t ns=epoch_ns+(sample/6)*125000;
    ts->tv_sec=ns/1000000000; ts->tv_nsec=ns%1000000000; return 0;
}
int hfi_gettimeofday(struct timeval *tv,void *tz) {
    if(tz) fail("timezone request");
    struct timespec ts; hfi_clock_gettime(CLOCK_REALTIME,&ts);
    tv->tv_sec=ts.tv_sec; tv->tv_usec=ts.tv_nsec/1000; return 0;
}
time_t hfi_time(time_t *out) {
    struct timespec ts; hfi_clock_gettime(CLOCK_REALTIME,&ts); if(out) *out=ts.tv_sec; return ts.tv_sec;
}
static int allowed(struct task *t) {
    /* RX continuations may only hear in RX. Other signalled continuations
     * settle at the stage that caused the signal; expired timers run last. */
    return (t->role!=HFI_RX || phase==HFI_RX) &&
           (t->role!=HFI_HOST || phase==HFI_HOST);
}
void hfi_runtime_timers(void) {
    if(phase==HFI_TIMERS) return;
    self()->state=7; self()->due=sample; park();
}
void hfi_runtime_stage(uint64_t at,int p) {
    if(!started || current || at<sample || at%6 || p<0 || p>4) fail("invalid sample stage");
    sample=at; phase=p;
    if(p==HFI_COMPLETE) return;
    unsigned steps=0;
    for(;;) {
        int ran=0;
        uintptr_t after=0;
        for(;;) {
            /* Slot reuse must not change creation-order dispatch. Include
             * workers created during this pass, after their predecessors. */
            int i=0;
            for(int j=1;j<=count;j++) if(tasks[j].state && tasks[j].sequence>after &&
                (!i || tasks[j].sequence<tasks[i].sequence)) i=j;
            if(!i) break;
            struct task *t=&tasks[i];
            after=t->sequence;
            int wake=((t->state==2 || t->state==7) && p==HFI_TIMERS) ||
                     (t->state==3 && (t->role==p || (t->role!=HFI_RX && p==HFI_TIMERS)));
            if(wake && t->due<=sample) { t->timeout=t->state==2; ready(t); }
            if(t->state!=1 || !allowed(t)) continue;
            if(++steps>100000) fail("continuations failed to quiesce");
            current=i;
            if(swapcontext(&owner,&t->ctx)) fail("owner swapcontext");
            current=0; ran=1;
        }
        if(!ran) break;
    }
}
uint64_t hfi_runtime_sample(void) { return sample; }
int hfi_runtime_phase(void) { return phase; }
uint64_t hfi_runtime_next(void) {
    uint64_t next=NONE;
    for(int i=1;i<=count;i++) {
        struct task *t=&tasks[i];
        if(!t->state) continue;
        uint64_t due=t->state==1?sample+6:t->due;
        if(due!=NONE && due<=sample) due=sample+6;
        if(t->state!=6 && due<next) next=due;
    }
    return next;
}
int hfi_runtime_live(void) {
    int n=0; for(int i=1;i<=count;i++) if(tasks[i].state && tasks[i].state!=6) n++; return n;
}
