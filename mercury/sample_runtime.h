/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#ifndef HFI_SAMPLE_RUNTIME_H
#define HFI_SAMPLE_RUNTIME_H
#include <pthread.h>
#include <stdint.h>
#include <time.h>
#include <unistd.h>
#include <sys/time.h>
/* Single owner, 48 kHz bus, 8 kHz native resolution. No OS worker runs DSP. */
enum { HFI_COMPLETE=0, HFI_TX_COMPLETE=1, HFI_RX=2, HFI_HOST=3, HFI_TIMERS=4 };
int hfi_create(pthread_t *, const pthread_attr_t *, void *(*)(void *), void *, const char *);
int hfi_join(pthread_t, void **);
pthread_t hfi_self(void);
int hfi_mutex_init(pthread_mutex_t *, const pthread_mutexattr_t *);
int hfi_mutex_destroy(pthread_mutex_t *);
int hfi_mutex_lock(pthread_mutex_t *);
int hfi_mutex_trylock(pthread_mutex_t *);
int hfi_mutex_unlock(pthread_mutex_t *);
int hfi_cond_wait(pthread_cond_t *, pthread_mutex_t *);
int hfi_cond_timedwait(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);
int hfi_cond_signal(pthread_cond_t *);
int hfi_cond_broadcast(pthread_cond_t *);
int hfi_usleep(useconds_t);
unsigned hfi_sleep(unsigned);
int hfi_clock_gettime(clockid_t, struct timespec *);
int hfi_gettimeofday(struct timeval *, void *);
time_t hfi_time(time_t *);
void hfi_runtime_start(uint64_t);
void hfi_runtime_stage(uint64_t, int);
uint64_t hfi_runtime_sample(void);
uint64_t hfi_runtime_next(void);
int hfi_runtime_phase(void);
int hfi_runtime_live(void);
/* Defer the remainder of an event-loop iteration to this boundary's TIMERS. */
void hfi_runtime_timers(void);
/* Header is force-included only in the separate staged native source build. */
#ifndef HFI_RUNTIME_IMPLEMENTATION
#define pthread_create(t,a,f,v) hfi_create(t,a,f,v,#f)
#define pthread_join hfi_join
#define pthread_self hfi_self
#define pthread_mutex_init hfi_mutex_init
#define pthread_mutex_destroy hfi_mutex_destroy
#define pthread_mutex_lock hfi_mutex_lock
#define pthread_mutex_trylock hfi_mutex_trylock
#define pthread_mutex_unlock hfi_mutex_unlock
#define pthread_cond_wait hfi_cond_wait
#define pthread_cond_timedwait hfi_cond_timedwait
#define pthread_cond_signal hfi_cond_signal
#define pthread_cond_broadcast hfi_cond_broadcast
#define usleep hfi_usleep
#define sleep hfi_sleep
#define clock_gettime hfi_clock_gettime
#define gettimeofday hfi_gettimeofday
#define time hfi_time
#endif
#endif
