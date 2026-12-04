/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Independent synchronous virtual-device reference. No adapter coroutine,
   ctypes, converter, IPC, or adapter transmit queue is linked into this test. */
#include <stdint.h>
#include <stdarg.h>
#include "common/ARDOPC.h"
#include "common/ardopcommon.h"
#include "rockliff/rrs.h"
static uint64_t now, start;
static short dma[1200], waveform[12000*120], input[12000*120];
static size_t emitted;
extern int Number,SampleNo,intFrameRepeatInterval,extraDelay;
extern unsigned int dttNextPlay;
extern BOOL SoundIsPlaying;
void AddTrailer(void);void ProcessCommandFromHost(char *);void ProcessNewSamples(short *,int);
void CheckTimers(void);BOOL MainPoll(void);void generateBH(void);void setProtocolMode(char *);
static void event(const char *fmt,...) { fprintf(stderr,"%llu ",(unsigned long long)now);va_list ap;va_start(ap,fmt);vfprintf(stderr,fmt,ap);va_end(ap); }
unsigned int getTicks(void) {return 1000+(unsigned int)(now/12);}
void txSleep(int ms) {now+=(uint64_t)ms*12;}
void PlatformSleep(int ms) {txSleep(ms);}
unsigned short *SoundInit(void) {start=now;emitted=0;return (unsigned short*)dma;}
unsigned short *SendtoCard(unsigned short *p,int n) {if(start+emitted+n>=12000*120)abort();memcpy(waveform+start+emitted,p,n*2);emitted+=n;return (unsigned short*)dma;}
BOOL KeyPTT(BOOL b) {event("PTT %d\n",b);return TRUE;}
void StopCapture(void) {} void StartCapture(void) {}
void SoundFlush(void) {
    AddTrailer();SendtoCard((unsigned short*)dma,Number);Number=0;
    /* ALSASound.c's time mapping: SampleNo / 12 + 20 ms after PTT. */
    now=start+(uint64_t)(SampleNo/12+20)*12;
    SoundIsPlaying=FALSE;
    if(blnEnbARQRpt || blnDISCRepeating)dttNextPlay=Now+intFrameRepeatInterval+extraDelay;
    KeyPTT(FALSE);StartCapture();
}
void TCPQueueCommandToHost(char *s) {event("CMD %s\n",s);}
void TCPSendCommandToHost(char *s) {event("CMD %s\n",s);}
void TCPSendCommandToHostQuiet(char *s) {TCPSendCommandToHost(s);}
void TCPSendReplyToHost(char *s) {TCPSendCommandToHost(s);}
void TCPAddTagToDataAndSendToHost(UCHAR *d,char *tag,int n) {event("DATA %.3s ",tag);for(int i=0;i<n;i++)fprintf(stderr,"%02x",d[i]);fputc('\n',stderr);}
static void command(const char *s) {char c[2048];snprintf(c,sizeof(c),"%s",s);ProcessCommandFromHost(c);}
int main(int argc,char **argv) {
    if(argc!=5)return 2;
    int rs[]={2,4,8,16,32,36,50,64};init_rs(rs,8);srand(1);generateBH();setProtocolMode("ARQ");SetARDOPProtocolState(DISC);
    int listener=strcmp(argv[3],"listener")==0;
    if(strcmp(argv[2],"-")!=0){FILE *f=fopen(argv[2],"rb");if(!f)return 3;fread(input,2,12000*120,f);fclose(f);}
    command(listener?"MYCALL N0BBB":"MYCALL N0AAA");command("PROTOCOLMODE ARQ");command("LISTEN TRUE");command("ARQBW 500FORCED");command("ARQTIMEOUT 120");command("ARQBW 123FORCED");command("BOGUS");
    if(strcmp(argv[4],"-")!=0)command(argv[4]);else if(!listener)command("ARQCALL N0BBB 2");
    CheckTimers();MainPoll();
    uint64_t end=12000*45,previous=now;int queried=0;
    if(now>=12000){command("MYCALL");queried=1;}
    while(now<end) {
        uint64_t next=now+120-now%120;
        now=next;
        ProcessNewSamples(input+previous,(int)(next-previous));
        /* RX may synchronously transmit or wait; the device is gated then. */
        if(!queried && now>=12000){command("MYCALL");queried=1;}
        CheckTimers();MainPoll();previous=now;
    }
    FILE *f=fopen(argv[1],"wb");if(!f)return 4;fwrite(waveform,2,end,f);fclose(f);return 0;
}
