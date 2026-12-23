/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include "codec/dataframe.h"
static int counted_encode(const ardop_rs *,uint8_t,uint8_t,const uint8_t *,int,uint8_t *);
/* Native static readers remain private outside this component executable. */
#define ardop_encode_data_frame counted_encode
#define emit link_emit
#include "link/link.c"
#undef emit
#undef ardop_encode_data_frame
#include "shell/runtime.c"
#include "bridge.c"
static int actual, consumed, reads, recording=1, first_read=1;
static int counted_encode(const ardop_rs *rs,uint8_t ft,uint8_t session,const uint8_t *p,int n,uint8_t *out) {
    if(p!=station.link.tx_data || n<0 || (size_t)n>station.link.tx_len)abort();
    actual=ft;consumed+=n;reads++;
    if(recording) {
        printf("%s{\"event\":\"read\",\"stage\":\"RX\",\"reader\":\"iss_send_next/ardop_encode_data_frame\",\"offset\":0,\"bytes\":%d,\"fresh_bytes\":%d}",first_read ? "" : ",",n,n);
        first_read=0;
    }
    return ardop_encode_data_frame(rs,ft,session,p,n,out);
}
int main(int argc,char **argv) {
    if(argc!=7)return 2;
    int bw=atoi(argv[1]),ft=atoi(argv[2]),available=atoi(argv[3]),pattern=atoi(argv[4]);
    int block=atoi(argv[5]);recording=atoi(argv[6]);
    if(block<=0 || block>1200 || bench_init())return 3;
    ardop_link *l=&station.link;
    if(available<=0 || (size_t)available>l->tx_cap) {
        fprintf(stderr,"native capacity %zu cannot admit reference queue %d\n",l->tx_cap,available);
        return 4;
    }
    l->session_bw=bw;l->session_id=0x42;
    l->modes=ardop_data_modes(bw,false,100,false,&l->modes_len);
    l->thresholds=ardop_shift_up_thresholds(bw,100,false);
    int rung=-1;
    for(size_t i=0;i<l->modes_len;i++)if(l->modes[i]==(ft&~1))rung=(int)i;
    if(rung<0)return 5;
    l->mode_ptr=rung;l->last_data_acked=(uint8_t)(ft^1);l->state=ARDOP_LINK_IDLE;
    uint8_t *data=malloc((size_t)available);if(!data)abort();
    for(int i=0;i<available;i++)data[i]=(uint8_t)(pattern ? i*73+19 : 0);
    bench_data(data,(size_t)available,0);free(data);
    if(l->tx_len!=(size_t)available)return 6;
    printf("{\"events\":[");
    ardop_link_input in={0};in.kind=ARDOP_IN_RX;
    in.as.rx.kind=ARDOP_EV_FRAME_DECODED;in.as.rx.frame_type=0xe0;
    step_and_perform(&station,&in,0);
    if(reads!=1)return 7;
    if(!bench_flow(2)) {
        fprintf(stderr,"native HOST has no free space at component return\n");
        return 8;
    }
    /* The runtime accepts HOST while a queued TX owns its audio interval. */
    printf("%s{\"event\":\"HOST\",\"usable\":true}],\"actual_mode\":\"0x%02x\",\"consumed_original\":%d,\"retained_ranges\":[],\"queue_origin\":0",first_read ? "" : ",",actual,consumed);
    uint64_t pcm_hash=1469598103934665603ULL;int16_t pcm[1200];size_t n;
    while((n=bench_tx(pcm,(size_t)block)))
        for(size_t i=0;i<n;i++){pcm_hash^=(uint16_t)pcm[i];pcm_hash*=1099511628211ULL;}
    printf(",\"pcm_hash\":\"%016llx\",\"retained\":%d,\"waits\":0,\"native_capacity\":%zu,\"native_host_free\":%zu}\n",(unsigned long long)pcm_hash,l->outstanding_len,l->tx_cap,bench_flow(2));
    return 0;
}
