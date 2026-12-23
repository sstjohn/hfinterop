/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#define _XOPEN_SOURCE 600
#include <errno.h>
#include <unistd.h>
#include <sys/wait.h>
#include "common/ARDOPC.h"
BOOL IsDataFrame(UCHAR);
static int counted_fsk(unsigned char, unsigned char *, int, unsigned char *);
static int counted_psk(unsigned char, unsigned char *, int, unsigned char *);
static void counted_retire(int);
static void counted_clear(void);
/* Inclusion exposes component preconditions without changing native sources. */
#define EncodeFSKData counted_fsk
#define EncodePSKData counted_psk
#define RemoveDataFromQueue counted_retire
#define ClearDataToSend counted_clear
#define ProcessRcvdARQFrame native_received_frame
#include "common/ARQ.c"
#undef EncodeFSKData
#undef EncodePSKData
#undef RemoveDataFromQueue
#undef ClearDataToSend
#undef ProcessRcvdARQFrame
#define SoundInit native_sound_init
#include "bridge.c"
#undef SoundInit

static int recording, tracing, first_event=1, pattern_id, queue_bound, feeder_exhausted;
static int read_count, actual_mode, tx_count, decoded_count, waits;
static size_t framed_end, interval_fresh, maximum_fresh, trigger_fresh;
static int interval_trigger;
static uint64_t pcm_hash=1469598103934665603ULL;
static const char *stage="HOST";
static unsigned char *feed;

static void fail(const char *why) {
    fprintf(stderr,"demand fixture: %s (stage=%s entry mode=%02x queue=%d reads=%d tx=%d decoded=%d)\n",
            why,stage,actual_mode,bytDataToSendLength,read_count,tx_count,decoded_count);
    exit(10);
}
static void item(void) {
    printf("%s",first_event ? "" : ",");first_event=0;
}
static int log_on(void) { return tracing && recording; }
static unsigned char original_byte(size_t offset) {
    uint64_t z=(uint64_t)offset+0x9e3779b97f4a7c15ULL*(uint64_t)(pattern_id+1);
    z=(z^(z>>30))*0xbf58476d1ce4e5b9ULL;
    z=(z^(z>>27))*0x94d049bb133111ebULL;
    return (unsigned char)(z^(z>>31));
}
static void count_read(unsigned char ft,unsigned char *payload,int n,const char *reader) {
    size_t origin=admitted-(size_t)bytDataToSendLength;
    if(payload!=bytDataToSend || n<=0 || n>bytDataToSendLength)fail("reader bounds");
    for(int i=0;i<n;i++)if(payload[i]!=original_byte(origin+(size_t)i))fail("payload/offset mismatch");
    size_t end=origin+(size_t)n;
    size_t fresh=end>framed_end ? end-max(origin,framed_end) : 0;
    framed_end=max(framed_end,end);
    if(tracing) {
        actual_mode=ft;read_count++;interval_fresh+=fresh;interval_trigger=1;
        if(log_on()) {
            item();printf("{\"event\":\"read\",\"stage\":\"%s\",\"reader\":\"SendData/%s\",\"mode\":\"0x%02x\",\"offset\":%zu,\"bytes\":%d,\"fresh_bytes\":%zu,\"triggered\":true,\"payload_hex\":\"",
                          stage,reader,ft,origin,n,fresh);
            for(int i=0;i<n;i++)printf("%02x",payload[i]);
            printf("\"}");
        }
    }
}
static int counted_fsk(unsigned char ft,unsigned char *p,int n,unsigned char *out) {
    count_read(ft,p,n,"EncodeFSKData");return EncodeFSKData(ft,p,n,out);
}
static int counted_psk(unsigned char ft,unsigned char *p,int n,unsigned char *out) {
    count_read(ft,p,n,"EncodePSKData");return EncodePSKData(ft,p,n,out);
}
static void queue_event(const char *kind,int n) {
    if(log_on()) {
        item();printf("{\"event\":\"%s\",\"stage\":\"%s\",\"offset\":%zu,\"bytes\":%d}",
                      kind,stage,admitted-(size_t)bytDataToSendLength,n);
    }
}
static void counted_retire(int n) { queue_event("retire",n);RemoveDataFromQueue(n); }
static void counted_clear(void) { queue_event("discard",bytDataToSendLength);ClearDataToSend(); }
void ProcessRcvdARQFrame(UCHAR ft,UCHAR *data,int n,BOOL ok) {
    if(tracing && ok)decoded_count++;
    if(log_on()) {
        item();printf("{\"event\":\"rx-frame\",\"stage\":\"%s\",\"mode\":\"0x%02x\",\"decoded\":%s}",stage,ft,ok ? "true" : "false");
    }
    native_received_frame(ft,data,n,ok);
}
unsigned short *SoundInit(void) {
    if(tracing)tx_count++;
    if(log_on()) {
        item();printf("{\"event\":\"TX\",\"stage\":\"%s\",\"mode\":\"0x%02x\",\"kind\":\"%s\"}",
                      stage,bytEncodedBytes[0],IsDataFrame(bytEncodedBytes[0]) ? "data" : "control");
    }
    return native_sound_init();
}
static void host(void) {
    stage="HOST";
    int usable=bench_ready();
    size_t before=admitted, free_before=bench_flow(2);
    if(usable) {
        maximum_fresh=max(maximum_fresh,interval_fresh);
        if(interval_trigger)trigger_fresh=max(trigger_fresh,interval_fresh);
        interval_fresh=0;interval_trigger=0;
        int n=feeder_exhausted ? 0 : queue_bound-bytDataToSendLength;
        if(n<0)fail("queue above bound");
        for(int i=0;i<n;i++)feed[i]=original_byte(admitted+(size_t)i);
        if(n)bench_data(feed,(size_t)n,sample_now);
        if(admitted-before!=(size_t)n)fail("short host admission");
    } else if(tracing)waits++;
    if(log_on()) {
        item();printf("{\"event\":\"HOST\",\"usable\":%s,\"at\":%llu,\"admitted\":%zu,\"added\":%zu,\"queue\":%d,\"native_free\":%zu}",
                      usable ? "true" : "false",(unsigned long long)sample_now,admitted,admitted-before,bytDataToSendLength,free_before);
    }
    bench_clear();
}
static void tick(const short *input,size_t n) {
    short output[1200];
    size_t got=bench_tx(output,n);
    if(tracing)for(size_t i=0;i<got;i++){pcm_hash^=(uint16_t)output[i];pcm_hash*=1099511628211ULL;}
    uint64_t end=sample_now+n;
    stage="COMPLETE"; /* The worker's COMPLETE stage only advances its clock. */
    stage="TX-COMPLETE";bench_complete(end);
    stage="RX";if(n)bench_rx(input,n,end);
    host();
    stage="TIMERS";bench_timer(end);
    bench_clear();
}

struct waveform { short *pcm; size_t n; };
static int generate_type, generate_quality;
static void generator(void) {
    if(generate_type==DataACKmin)EncLen=EncodeDATAACK(generate_quality,bytSessionID,bytEncodedBytes);
    else if(generate_type==DataNAKmin)EncLen=EncodeDATANAK(generate_quality,bytSessionID,bytEncodedBytes);
    else if(generate_type>=ConAckmin && generate_type<=ConAckmax)
        EncLen=EncodeConACKwTiming(generate_type,240,bytSessionID,bytEncodedBytes);
    else EncLen=Encode4FSKControl(generate_type,bytSessionID,bytEncodedBytes);
    if(EncLen<=0)_exit(21);
    Mod4FSKDataAndPlay(bytEncodedBytes[0],bytEncodedBytes,EncLen,LeaderLength);
    job=0;swapcontext(&modem_ctx,&caller_ctx);_exit(22);
}
static void transfer(int fd,void *data,size_t n,int writing) {
    unsigned char *p=data;
    while(n) {
        ssize_t k=writing ? write(fd,p,n) : read(fd,p,n);
        if(k<0 && errno==EINTR)continue;
        if(k<=0)fail("child PCM pipe");
        p+=k;n-=(size_t)k;
    }
}
static struct waveform control_pcm(int ft,int quality) {
    int fds[2];if(pipe(fds))fail("pipe");
    fflush(NULL);
    pid_t pid=fork();if(pid<0)fail("fork");
    if(pid==0) {
        close(fds[0]);tracing=0;recording=0;
        generate_type=ft;generate_quality=quality;
        txlen=txpos=0;sample_now=0;blnEnbARQRpt=FALSE;
        getcontext(&modem_ctx);modem_ctx.uc_stack.ss_sp=stack;modem_ctx.uc_stack.ss_size=sizeof(stack);
        modem_ctx.uc_link=&caller_ctx;makecontext(&modem_ctx,generator,0);
        job=1;swapcontext(&caller_ctx,&modem_ctx);
        /* SoundFlush yields with the complete native waveform still in tx. */
        size_t n=txlen;
        if(!suspended || !n)_exit(23);
        transfer(fds[1],&n,sizeof(n),1);transfer(fds[1],tx,n*sizeof(short),1);
        txpos=txlen;bench_complete(wake_at);
        if(job || suspended)_exit(24);
        close(fds[1]);_exit(0);
    }
    close(fds[1]);size_t n;
    transfer(fds[0],&n,sizeof(n),0);
    if(n>12000*120)fail("child waveform size");
    struct waveform w={calloc(n+4800,sizeof(short)),n+4800};
    if(!w.pcm)fail("allocate PCM");
    transfer(fds[0],w.pcm+2400,n*sizeof(short),0);close(fds[0]);
    int status;if(waitpid(pid,&status,0)!=pid || !WIFEXITED(status) || WEXITSTATUS(status))fail("child modulation");
    return w;
}
static int block_size;
static void drive(struct waveform w) {
    size_t pos=0;int steps=0;short silence[1200]={0};
    while(pos<w.n || suspended || txpos!=txlen) {
        if(++steps>30000)fail("continuation timeout");
        size_t n=(size_t)block_size;
        if(pos<w.n)n=min(n,w.n-pos);
        uint64_t due=bench_due();
        if(due>sample_now && due-sample_now<n)n=(size_t)(due-sample_now);
        if(due<=sample_now) { tick(silence,0);continue; }
        tick(pos<w.n ? w.pcm+pos : silence,n);
        if(pos<w.n)pos+=n;
    }
    /* A final full stage cycle includes HOST after all TX continuations. */
    tick(silence,0);
    if(!bench_ready() || job || txpos!=txlen)fail("unfinished native continuation");
}
static int rung_of(int ft) {
    for(int i=0;i<bytFrameTypesForBWLength;i++)if(bytFrameTypesForBW[i]==(ft&~1))return i;
    fail("mode outside ladder");return -1;
}
static int frame_capacity(int ft) {
    int odd,carriers,baud,len,rs;UCHAR qual;char mod[16],name[32];
    if(!FrameInfo(ft,&odd,&carriers,mod,&baud,&len,&rs,&qual,name))fail("FrameInfo");
    return carriers*len;
}
static void select_mode(int ft) {
    intFrameTypePtr=rung_of(ft);bytCurrentFrameType=ft;
    bytLastARQDataFrameAcked=ft^1;intShiftUpDn=0;
}
static uint64_t state_hash(void) {
    uint64_t h=1469598103934665603ULL;
    int state[]={ProtocolState,ARQState,intFrameTypePtr,bytCurrentFrameType,
        bytLastARQDataFrameAcked,bytLastARQDataFrameSent,bytQDataInProcessLen,
        bytDataToSendLength,intAvgQuality,intACKctr,intNAKctr,intShiftUpDn,
        blnEnbARQRpt,blnARQConnected,blnLastFrameSentData,intRepeatCount,EncLen,
        suspended,job,(int)admitted,State,ProtocolMode,bytSessionID,blnPending,
        (int)Now,dttTimeoutTrip,(int)LastIDFrameTime,intFrameRepeatInterval,
        (int)dttNextPlay,rx_was_gated,intLinkTurnovers};
    const unsigned char *parts[]={(void*)state,bytDataToSend,bytEncodedBytes,
                                  (void*)ModeHasWorked,(void*)ModeHasBeenTried,(void*)ModeNAKS};
    size_t sizes[]={sizeof(state),(size_t)bytDataToSendLength,(size_t)EncLen,
                    sizeof(ModeHasWorked),sizeof(ModeHasBeenTried),sizeof(ModeNAKS)};
    for(size_t p=0;p<sizeof(sizes)/sizeof(*sizes);p++)for(size_t i=0;i<sizes[p];i++){h^=parts[p][i];h*=1099511628211ULL;}
    return h;
}
int main(int argc,char **argv) {
    if(argc!=10)return 2;
    int bw=atoi(argv[1]),ft=atoi(argv[2]),bound=atoi(argv[3]);
    pattern_id=atoi(argv[4]);block_size=atoi(argv[5]);recording=atoi(argv[6]);
    const char *entry=argv[7];int from=atoi(argv[8]);int partial=atoi(argv[9]);
    if(block_size<=0 || block_size>1200 || bound<0 || bound>=DATABUFFERSIZE)return 3;
    if(bench_init())return 4;
    feed=malloc(DATABUFFERSIZE);if(!feed)fail("allocate feeder");
    intSessionBW=bw;GetNextFrameData(&intShiftUpDn,NULL,NULL,TRUE);
    stationid_from_str("W9SSJ",&ARQStationLocal);stationid_from_str("W1AW",&ARQStationRemote);
    stationid_from_str("W9SSJ",&Callsign);locator_from_str("EN50",&GridSquare);
    bytSessionID=GenerateSessionID(ARQStationLocal.str,ARQStationRemote.str);
    dttTimeoutTrip=Now;blnARQConnected=TRUE;
    struct waveform ack_low=control_pcm(DataACKmin,38),ack_high=control_pcm(DataACKmin,100);
    struct waveform nak_low=control_pcm(DataNAKmin,38),nak_high=control_pcm(DataNAKmin,100);
    struct waveform brk=control_pcm(BREAK,0);
    int conft=bw==200 ? ConAck200 : bw==500 ? ConAck500 : bw==1000 ? ConAck1000 : ConAck2000;
    struct waveform conack=control_pcm(conft,0);
    int prior=from>=0 ? from : ft;
    int needs_prior=!strncmp(entry,"ack",3) || !strncmp(entry,"nak",3) ||
                    !strncmp(entry,"retry",5) || !strcmp(entry,"break") || !strcmp(entry,"completion");
    if(needs_prior && frame_capacity(prior)!=FrameSize[prior])fail("native setup capacity differs");
    queue_bound=partial ? (needs_prior ? frame_capacity(prior)+1 : 1) : bound;
    if(queue_bound<=0 || queue_bound>=DATABUFFERSIZE || queue_bound!=bound)fail("declared/native queue bound differs");
    select_mode(prior);ProtocolState=IDLE;ARQState=ISSData;
    host();
    if(needs_prior) {
        drive(ack_low);
        if(bytQDataInProcessLen!=frame_capacity(prior) || bytCurrentFrameType!=prior)fail("prior native data frame");
    }
    int retained=needs_prior ? bytQDataInProcessLen : 0;
    if(!strcmp(entry,"completion")) {
        if(bytDataToSendLength!=retained || retained!=bound)fail("final retained frame differs");
        feeder_exhausted=1;
    }
    if(!needs_prior)framed_end=0;
    size_t origin=admitted-(size_t)bytDataToSendLength, initial_admitted=admitted;
    if(!strncmp(entry,"connect-",8)) {
        char bw_command[32];snprintf(bw_command,sizeof(bw_command),"ARQBW %dFORCED",bw);
        ProtocolState=DISC;blnARQConnected=FALSE;
        bench_host(bw_command,sample_now);
        bench_host("ARQCALL W1AW 10",sample_now);
        stage="TIMERS";bench_timer(sample_now);
        drive((struct waveform){NULL,0});
        int request_ft=bw==200 ? ConReq200F : bw==500 ? ConReq500F : bw==1000 ? ConReq1000F : ConReq2000F;
        if(ProtocolState!=ISS || ARQState!=ISSConReq || !blnPending || !blnEnbARQRpt ||
           bytEncodedBytes[0]!=request_ft ||
           bytSessionID!=GenerateSessionID(ARQStationLocal.str,ARQStationRemote.str))
            fail("native ARQCALL setup");
    } else if(!strcmp(entry,"turn") || !strcmp(entry,"turn-init")) {
        select_mode(ft);ProtocolState=IRStoISS;ARQState=IRSBreak;
        if(!strcmp(entry,"turn-init"))bytCurrentFrameType=0;
    } else if(!strcmp(entry,"idle-resume") || !strcmp(entry,"idle-id")) {
        select_mode(ft);ProtocolState=IDLE;
    }
    intACKctr=0;intNAKctr=0;intAvgQuality=38;
    memset(ModeHasWorked,0,sizeof(ModeHasWorked));memset(ModeHasBeenTried,0,sizeof(ModeHasBeenTried));
    ModeHasWorked[intFrameTypePtr]=1;
    if(strstr(entry,"-up")) { intACKctr=2;intAvgQuality=100; }
    if(strstr(entry,"-down"))intNAKctr=!strncmp(entry,"nak",3) ? 1 : 2;
    if(!strcmp(entry,"idle-id")) {
        /* Only the component clock precondition ages; native timing is unchanged. */
        sample_now+=600000ULL*12;LastIDFrameTime=1;dttTimeoutTrip=Now;
    }
    actual_mode=ft;tracing=1;pcm_hash=1469598103934665603ULL;
    interval_fresh=maximum_fresh=trigger_fresh=0;
    printf("{\"trace_version\":2,\"events\":[");host();
    if(!strncmp(entry,"connect-",8)) {
        drive(conack);
        if(ARQState!=ISSConAck)fail("ConACK not decoded");
        drive(!strcmp(entry,"connect-break") ? brk : ack_low);
    } else if(!strcmp(entry,"retry-timer")) {
        /* Keep the native repeat deadline; drive silence until it fires. */
        short silence[1200]={0};int steps=0;
        while(tx_count==0) {
            if(++steps>30000)fail("repeat timer did not fire");
            tick(silence,(size_t)block_size);
        }
        drive((struct waveform){NULL,0});
    } else if(!strcmp(entry,"break"))drive(brk);
    else if(!strncmp(entry,"nak",3) || !strcmp(entry,"retry-nak"))drive(strstr(entry,"-up") ? nak_high : nak_low);
    else drive(strstr(entry,"-up") ? ack_high : ack_low);
    int zero=!strncmp(entry,"retry",5) || !strcmp(entry,"break") || !strcmp(entry,"completion");
    if(zero ? read_count!=0 : read_count!=1)fail("trigger reader count");
    int expected_tx=!strcmp(entry,"retry-nak") ? 0 :
        (!strncmp(entry,"connect-",8) || !strcmp(entry,"idle-id")) ? 2 : 1;
    int expected_rx=!strncmp(entry,"connect-",8) ? 2 :
        (!strncmp(entry,"turn",4) || !strcmp(entry,"retry-timer")) ? 0 : 1;
    if(tx_count!=expected_tx || decoded_count!=expected_rx)fail("RX/TX entry inventory");
    if(!zero && actual_mode!=ft)fail("requested/exercised mode differs");
    if(!strcmp(entry,"retry-nak") && (decoded_count<1 || intNAKctr!=1))fail("NAK not decoded without shift");
    if(!strcmp(entry,"break") && ProtocolState!=IRS)fail("BREAK did not turn");
    if(!strcmp(entry,"completion") && (ProtocolState!=IDLE || bytDataToSendLength!=0))
        fail("completion did not empty queue and enter IDLE");
    if(!strcmp(entry,"idle-id") && tx_count!=2)fail("ID/data interval not exercised");
    if(!zero && trigger_fresh!=maximum_fresh)fail("maximum outside triggered interval");
    if(bench_flow(2)==0)fail("closing HOST has no free space");
    if(zero)actual_mode=bytCurrentFrameType;
    if(actual_mode!=ft)fail("zero-read current mode differs");
    if(!strcmp(entry,"turn") || !strcmp(entry,"turn-init"))
        if(ProtocolState!=ISS || ARQState!=ISSData || intLinkTurnovers!=1)fail("turn did not complete");
    printf("],\"actual_mode\":\"0x%02x\",\"consumed_original\":%zu,\"triggered_consumed\":%zu,\"retained_ranges\":[",actual_mode,maximum_fresh,trigger_fresh);
    if(retained)printf("[%zu,%d]",origin,retained);
    printf("],\"final_state\":\"%s\",\"final_arq_state\":\"%s\",\"queue_origin\":%zu,\"initial_admitted\":%zu,\"available\":%zu,\"queue_bound\":%d,\"pcm_hash\":\"%016llx\",\"state_hash\":\"%016llx\",\"retained\":%d,\"reads\":%d,\"tx_count\":%d,\"decoded_count\":%d,\"waits\":%d,\"native_capacity\":%d,\"native_host_free\":%zu}\n",
           ARDOPStates[ProtocolState],ARQSubStates[ARQState],origin,initial_admitted,initial_admitted-origin,queue_bound,(unsigned long long)pcm_hash,(unsigned long long)state_hash(),
           bytQDataInProcessLen,read_count,tx_count,decoded_count,waits,DATABUFFERSIZE-1,bench_flow(2));
    free(feed);free(ack_low.pcm);free(ack_high.pcm);free(nak_low.pcm);free(nak_high.pcm);free(brk.pcm);free(conack.pcm);
    return 0;
}
