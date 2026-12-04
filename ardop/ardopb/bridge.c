/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdarg.h>
#include "shell/host.h"
static ardop_runtime station;
static char events[262144];
static size_t used;
static int prefetched;
static int16_t first;
static int frame_type;
static int receive_interval, received;
static void event(const char *fmt, ...) {
    va_list ap; va_start(ap,fmt);
    int n=vsnprintf(events+used,sizeof(events)-used,fmt,ap); va_end(ap);
    if(n<0 || (size_t)n>=sizeof(events)-used) abort();
    used+=(size_t)n;
}
static void observe(void *ctx,const ardop_obs *o) {
    (void)ctx;
    switch(o->kind) {
    case ARDOP_OBS_HOST_MSG: event("CMD %s\n",o->text); break;
    case ARDOP_OBS_RX_DATA:
        event("DATA %s ",o->tag);
        for(size_t i=0;i<o->data_len;i++) event("%02x",o->data[i]);
        event("\n"); break;
    case ARDOP_OBS_PTT: event("PTT %d\n",o->key); break;
    case ARDOP_OBS_TX_FRAME: frame_type=o->frame_type; event("TX %02x\n",o->frame_type); break;
    case ARDOP_OBS_RX_FRAME: event("RX %02x\n",o->frame_type); break;
    case ARDOP_OBS_STATE: event("STATE %s %s\n",ardop_host_state_name(o->state),o->remote); break;
    case ARDOP_OBS_BANDWIDTH: event("BW %d\n",o->bandwidth); break;
    case ARDOP_OBS_BUSY: event("BUSY %d\n",o->busy); break;
    case ARDOP_OBS_BUFFER: event("BUFFER %zu\n",o->buffer_len); break;
    default: break;
    }
}
int bench_init(void) {
    int rs[]={2,4,8,16,32,36,50,64}; used=0; prefetched=0; receive_interval=1; received=0;
    if(!ardop_runtime_init(&station,rs,8)) return -1;
    ardop_runtime_observe(&station,observe,NULL); return 0;
}
const char *bench_events(void) { events[used]=0; return events; }
void bench_clear(void) { used=0; }
void bench_host(const char *line,uint64_t now) {
    char reply[2048]; ardop_host_command(&station,line,now,reply,sizeof(reply));
    if(reply[0]) event("CMD %s\n",reply);
}
void bench_data(const uint8_t *data,size_t n,uint64_t now) {
    ardop_host_cmd cmd={0}; cmd.kind=ARDOP_CMD_SEND_DATA;
    cmd.data=data; cmd.data_len=n; ardop_runtime_host(&station,&cmd,now);
}
/* shell/loop.c drains TX without capture or timer dispatch. The interval
   ending at completion was still TX; it must not enter the RX demodulator. */
void bench_rx(const int16_t *samples,size_t n,uint64_t now) {
    if(receive_interval) { received=1; ardop_runtime_rx(&station,samples,n,now); }
}
void bench_timer(uint64_t now) {
    /* serve_rx still services its timer if RX itself starts a response. */
    if(receive_interval && (received || !station.tx_active)) ardop_runtime_timer(&station,now);
}
size_t bench_tx(int16_t *out,size_t n) {
    if(prefetched && n) { out[0]=first; prefetched=0; return 1+ardop_runtime_pull_tx(&station,out+1,n-1); }
    return n ? ardop_runtime_pull_tx(&station,out,n) : 0;
}
/* A zero-length pull dispatches TX_DONE only after the previous interval consumed
   the last sample. rt->now is the native API's explicitly supplied clock. */
void bench_complete(uint64_t now) {
    receive_interval=!station.tx_active; received=0;
    station.now=now;
    if(station.tx_active && station.mod.frame_pos>=station.mod.frame_len) {
        prefetched=(int)ardop_runtime_pull_tx(&station,&first,1);
    }
}
uint64_t bench_due(void) {
    if(!station.tx_active)return UINT64_MAX;
    return station.now+station.mod.frame_len-station.mod.frame_pos+(size_t)prefetched;
}
int bench_frame_type(void) { return frame_type; }
#include "codec/dataframe.h"
int bench_frame(int ft,const uint8_t *payload,int n,int session) {
    uint8_t encoded[4096];int enc=ardop_encode_data_frame(&station.rs,(uint8_t)ft,(uint8_t)session,payload,n,encoded);
    if(enc<=0)return -1;
    ardop_mod_init(&station.mod,30);
    if(!ardop_mod_begin(&station.mod,(uint8_t)ft,encoded,(size_t)enc,240,station.tx_samples,ARDOP_MOD_MAX_SAMPLES))return -2;
    station.tx_active=true;return (int)station.mod.frame_len;
}
