/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include "sample_runtime.h"
#include <assert.h>
#include <errno.h>
#include <stdio.h>
static pthread_mutex_t mutex=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cond=PTHREAD_COND_INITIALIZER;
static int signal_seen, expired, heard, resumed;
static void *waiter(void *arg) {
    (void)arg; struct timespec ts;
    pthread_mutex_lock(&mutex); clock_gettime(CLOCK_REALTIME,&ts); ts.tv_nsec+=1000000;
    assert(pthread_cond_timedwait(&cond,&mutex,&ts)==0);
    assert(hfi_runtime_sample()==54 && hfi_runtime_phase()==HFI_TX_COMPLETE);
    signal_seen++; pthread_mutex_unlock(&mutex); return NULL;
}
static void *tx_thread(void *arg) {
    (void)arg; usleep(1000); pthread_mutex_lock(&mutex); pthread_cond_signal(&cond);
    /* Deliberately park while retaining a mutex: another continuation must
     * park too, rather than blocking the owning OS thread. */
    usleep(125); pthread_mutex_unlock(&mutex); return NULL;
}
static void *timeout_worker(void *arg) {
    (void)arg; pthread_cond_t own=PTHREAD_COND_INITIALIZER; pthread_mutex_t m=PTHREAD_MUTEX_INITIALIZER;
    struct timespec ts; pthread_mutex_lock(&m); clock_gettime(CLOCK_REALTIME,&ts); ts.tv_nsec+=1000000;
    assert(pthread_cond_timedwait(&own,&m,&ts)==ETIMEDOUT);
    assert(hfi_runtime_sample()==48 && hfi_runtime_phase()==HFI_TIMERS);
    expired++; pthread_mutex_unlock(&m); pthread_mutex_destroy(&m); return NULL;
}
static void *rx_worker(void *arg) { (void)arg; heard++; usleep(1000); heard++; return NULL; }
static void *lock_waiter(void *arg) {
    (void)arg; usleep(1000); pthread_mutex_lock(&mutex); resumed++;
    assert(hfi_runtime_sample()==54); pthread_mutex_unlock(&mutex); return NULL;
}
int main(void) {
    pthread_t a,b,c,d,e;
    hfi_runtime_start(1700000000000ULL);
    pthread_create(&a,NULL,waiter,NULL); pthread_create(&b,NULL,tx_thread,NULL);
    pthread_create(&c,NULL,timeout_worker,NULL); pthread_create(&d,NULL,rx_worker,NULL);
    pthread_create(&e,NULL,lock_waiter,NULL);
    hfi_runtime_stage(0,HFI_RX); hfi_runtime_stage(0,HFI_TIMERS);
    assert(heard==1 && hfi_runtime_next()==48);
    for(int i=0;i<100;i++) assert(hfi_runtime_sample()==0 && hfi_runtime_next()==48);
    hfi_runtime_stage(48,HFI_COMPLETE); assert(!signal_seen && !expired && heard==1);
    hfi_runtime_stage(48,HFI_TX_COMPLETE); assert(!signal_seen && !expired);
    hfi_runtime_stage(48,HFI_RX); assert(heard==2 && !expired);
    hfi_runtime_stage(48,HFI_HOST); assert(!expired);
    hfi_runtime_stage(48,HFI_TIMERS); assert(expired==1 && !resumed);
    /* waiter wakes on signal at 48 but cannot reacquire the held mutex until 54. */
    hfi_runtime_stage(54,HFI_TX_COMPLETE);
    assert(signal_seen==1 && resumed==1 && !hfi_runtime_live());
    assert(hfi_runtime_next()==UINT64_MAX);
    pthread_join(a,NULL); pthread_join(b,NULL); pthread_join(c,NULL); pthread_join(d,NULL); pthread_join(e,NULL);
    puts("sample-runtime: PASS"); return 0;
}
