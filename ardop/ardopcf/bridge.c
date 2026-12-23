/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#define _XOPEN_SOURCE 600
#include <ucontext.h>
#include <stdint.h>
#include <stdarg.h>
#include "common/ARDOPC.h"
#include "common/ardopcommon.h"
#include "rockliff/rrs.h"
static ucontext_t caller_ctx, modem_ctx;
/* Hex doubles native payload storage; reserve the native name, optional
   session argument and terminator so maximum frames reach the native parser. */
enum { COMMAND_BYTES = sizeof("TXFRAME ")-1 + sizeof(strFrameType[0])-1
                     + sizeof(" ")-1 + 2*BENCH_MAX_PAYLOAD + sizeof(" 0xFF") };
_Static_assert(BENCH_MAX_PAYLOAD > 0, "native payload catalog must be nonempty");
static char stack[4*1024*1024], events[262144], command[COMMAND_BYTES];
size_t bench_command_capacity(void) { return sizeof(command); }
static short dma[1200], tx[12000*120], rx[1200];
static size_t used, txlen, txpos, rxlen, admitted;
extern int bytQDataInProcessLen;
static uint64_t sample_now, wake_at;
static int job, suspended, rx_was_gated;
extern int Number, SampleNo, intFrameRepeatInterval, extraDelay;
extern unsigned int dttNextPlay;
extern BOOL SoundIsPlaying;
void ProcessCommandFromHost(char *);
void ProcessNewSamples(short *,int);
BOOL MainPoll(void);
void CheckTimers(void);
void generateBH(void);
void AddDataToDataToSend(UCHAR *,int);
void AddTrailer(void);
void setProtocolMode(char *);
static void event(const char *fmt,...) {
    va_list ap;va_start(ap,fmt);int n=vsnprintf(events+used,sizeof(events)-used,fmt,ap);va_end(ap);
    if(n<0 || (size_t)n>=sizeof(events)-used) abort(); used+=(size_t)n;
}
unsigned int getTicks(void) { return 1000+(unsigned int)(sample_now/12); }
static void suspend_until(uint64_t at) { wake_at=at;suspended=1;swapcontext(&modem_ctx,&caller_ctx);suspended=0; }
void txSleep(int ms) { suspend_until(sample_now+(uint64_t)ms*12); }
void PlatformSleep(int ms) { txSleep(ms); }
unsigned short *SoundInit(void) { if(txpos!=txlen) abort();txlen=txpos=0;event("TX %02x\n",bytEncodedBytes[0]);return (unsigned short*)dma; }
unsigned short *SendtoCard(unsigned short *buf,int n) {
    if(n<0 || txlen+(size_t)n>sizeof(tx)/sizeof(*tx)) abort();
    memcpy(tx+txlen,buf,(size_t)n*2);txlen+=(size_t)n;return (unsigned short*)dma;
}
BOOL KeyPTT(BOOL state) { event("PTT %d\n",state);return TRUE; }
void StopCapture(void) {}
void StartCapture(void) {}
void SoundFlush(void) {
    AddTrailer();SendtoCard((unsigned short*)dma,Number);Number=0;
    /* Native ALSASound completion formula, with its 20-ms PTT tail. Represent
       the tail as consumed silence so completion is still a sample boundary. */
    size_t end=(size_t)(SampleNo/12+20)*12;
    if(end<txlen || end>sizeof(tx)/sizeof(*tx))abort();
    memset(tx+txlen,0,(end-txlen)*2);txlen=end;
    suspend_until(sample_now+(txlen-txpos));
    if(txpos!=txlen) abort();
    SoundIsPlaying=FALSE;
    if(blnEnbARQRpt || blnDISCRepeating) dttNextPlay=Now+intFrameRepeatInterval+extraDelay;
    KeyPTT(FALSE);StartCapture();
}
void TCPQueueCommandToHost(char *msg) { event("CMD %s\n",msg); }
void TCPSendCommandToHost(char *msg) { event("CMD %s\n",msg); }
void TCPAddTagToDataAndSendToHost(UCHAR *data,char *tag,int n) {
    event("DATA %.3s ",tag);for(int i=0;i<n;i++)event("%02x",data[i]);event("\n");
}
static void loop(void) {
    for(;;) {
        if(job==1)ProcessCommandFromHost(command);
        else if(job==2 && !SoundIsPlaying)ProcessNewSamples(rx,(int)rxlen);
        else if(job==3) { CheckTimers();MainPoll(); }
        job=0;swapcontext(&modem_ctx,&caller_ctx);
    }
}
int bench_init(void) {
    int rs[]={2,4,8,16,32,36,50,64};init_rs(rs,8);srand(1);generateBH();
    getcontext(&modem_ctx);modem_ctx.uc_stack.ss_sp=stack;modem_ctx.uc_stack.ss_size=sizeof(stack);
    modem_ctx.uc_link=&caller_ctx;makecontext(&modem_ctx,loop,0);
    setProtocolMode("ARQ");SetARDOPProtocolState(DISC);return 0;
}
const char *bench_events(void) { events[used]=0;return events; }
void bench_clear(void) { used=0; }
void bench_complete(uint64_t now) { rx_was_gated=suspended || SoundIsPlaying;sample_now=now;if(suspended && now>=wake_at)swapcontext(&caller_ctx,&modem_ctx); }
void bench_host(const char *s,uint64_t now) {
    sample_now=now;if(suspended) { event("FAULT admission-during-native-wait\n");return; }
    if(strlen(s)>=sizeof(command))abort();strcpy(command,s);job=1;swapcontext(&caller_ctx,&modem_ctx);
}
void bench_data(const uint8_t *data,size_t n,uint64_t now) {
    sample_now=now;
    /* Same strict capacity predicate as AddDataToDataToSend. Never claim
       parser admission while a native continuation owns the station. */
    if(suspended || n >= DATABUFFERSIZE-(size_t)bytDataToSendLength) return;
    int before=bytDataToSendLength;
    AddDataToDataToSend((UCHAR*)data,(int)n);
    admitted+=(size_t)(bytDataToSendLength-before);
}
void bench_rx(const int16_t *samples,size_t n,uint64_t now) {
    sample_now=now;if(rx_was_gated || suspended || SoundIsPlaying)return;if(n>1200)abort();
    memcpy(rx,samples,n*2);rxlen=n;job=2;swapcontext(&caller_ctx,&modem_ctx);
}
void bench_timer(uint64_t now) { sample_now=now;if(suspended)return;job=3;swapcontext(&caller_ctx,&modem_ctx); }
size_t bench_tx(int16_t *out,size_t n) { if(n>txlen-txpos)n=txlen-txpos;memcpy(out,tx+txpos,n*2);txpos+=n;return n; }
uint64_t bench_due(void) { return suspended ? wake_at : UINT64_MAX; }
int bench_frame_type(void) { return bytEncodedBytes[0]; }
int bench_ready(void) { return !suspended; }

void TCPSendCommandToHostQuiet(char *s) { TCPSendCommandToHost(s); }
void TCPSendReplyToHost(char *s) { TCPSendCommandToHost(s); }

/* The native queue retains the current frame prefix until the ACK path
   removes bytQDataInProcessLen. Encoding/transmission does not retire it. */
size_t bench_flow(int field) {
    size_t total=(size_t)bytDataToSendLength;
    size_t arq=bytQDataInProcessLen > 0 ? (size_t)bytQDataInProcessLen : 0;
    if(arq>total) arq=total;
    switch(field) {
    case 0: return total-arq;
    case 1: return arq;
    case 2: return suspended ? 0 : DATABUFFERSIZE-1-total;
    case 3: return sizeof(tx)+sizeof(dma);  /* fixed native PCM copies */
    default: abort();
    }
}
size_t bench_admitted(void) { return admitted; }
