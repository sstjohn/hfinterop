/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include "mercury_host.h"
#include "virtual_clock.h"
#include "ring_buffer_posix.h"
#include "audioio.h"
#include <stdlib.h>
#include <errno.h>
#include <string.h>
extern int hfi_init(void);
extern void hfi_command(const uint8_t *,size_t);
extern int hfi_send(const uint8_t *,size_t);
static int logical_key(bool on,void *user) { (void)on; (void)user; return 0; }
int hfi_sample_init(void) {
    hfi_runtime_start(VIRTUAL_CLOCK_EPOCH_MS);
    /* Clocks are interposed independently of native transport selection.
     * Keep the daemon's TX delay, pacing and RX flushing/backlog policies. */
    mercury_host_radio_ops ops={0}; ops.key=logical_key;
    mercury_host_set_radio(&ops);
    return hfi_init();
}
void hfi_sample_stage(uint64_t sample,int phase) {
    hfi_runtime_stage(sample,phase);
}
/* One owned HOST operation at a time. The Python FIFO retains the rest and
 * counts this request against its byte bound until the result is collected.
 * The copy lives across native waits (TUNE OFF and MONITOR OFF can join). */
static uint8_t host_bytes[1024];
static size_t host_size;
static int host_state, host_kind, host_result, host_errno;
static pthread_t host_task;
static void *hfi_host_work(void *unused) {
    (void)unused;
    errno=0;
    if(host_kind==0) { hfi_command(host_bytes,host_size); host_result=0; }
    else host_result=hfi_send(host_bytes,host_size);
    host_errno=errno; host_state=2;
    return NULL;
}
int hfi_sample_host(int kind,const uint8_t *bytes,size_t n) {
    if(host_state) { errno=EBUSY; return -1; }
    if((kind!=0 && kind!=1) || !n || n>(kind?256:sizeof(host_bytes))) {
        errno=EINVAL; return -1;
    }
    memcpy(host_bytes,bytes,n); host_size=n; host_kind=kind; host_state=1;
    return pthread_create(&host_task,NULL,hfi_host_work,NULL);
}
int hfi_sample_host_result(int *result,int *error) {
    if(host_state!=2) return 0;
    if(pthread_join(host_task,NULL)) abort();
    *result=host_result; *error=host_errno; host_state=0;
    return 1;
}
/* Pull and push are separate: neither dispatches a native continuation. */
void hfi_sample_pull(int16_t *tx,size_t n) { mercury_host_audio_exchange(NULL,tx,n); }
void hfi_sample_push(const int16_t *rx,size_t n) {
    if(circular_buf_free_size(capture_buffer)<n*sizeof(int32_t)) abort();
    mercury_host_audio_exchange(rx,NULL,n);
}
