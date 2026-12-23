/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Independent synchronous TX fixture reference. Each stdin line is
   "PATH<TAB>HOST COMMAND"; the complete native burst is written to PATH as
   native PCM16. No adapter coroutine, ctypes, converter or IPC is linked. */
#include <stdint.h>
#include "common/ARDOPC.h"
#include "common/ardopcommon.h"
#include "rockliff/rrs.h"
static uint64_t now;
static short dma[1200], waveform[12000*120];
static size_t emitted;
static int frame;
extern int Number,SampleNo,intFrameRepeatInterval,extraDelay;
extern unsigned int dttNextPlay;
extern BOOL SoundIsPlaying;
void AddTrailer(void);void ProcessCommandFromHost(char *);void generateBH(void);void setProtocolMode(char *);
unsigned int getTicks(void) {return 1000+(unsigned int)(now/12);}
void txSleep(int ms) {now+=(uint64_t)ms*12;}
void PlatformSleep(int ms) {txSleep(ms);}
unsigned short *SoundInit(void) {emitted=0;frame=bytEncodedBytes[0];return (unsigned short*)dma;}
unsigned short *SendtoCard(unsigned short *p,int n) {
    if(n<0 || emitted+(size_t)n>sizeof(waveform)/sizeof(*waveform))abort();
    memcpy(waveform+emitted,p,(size_t)n*2);emitted+=(size_t)n;return (unsigned short*)dma;
}
BOOL KeyPTT(BOOL b) {(void)b;return TRUE;}
void StopCapture(void) {} void StartCapture(void) {}
void SoundFlush(void) {
    AddTrailer();SendtoCard((unsigned short*)dma,Number);Number=0;
    /* ALSASound's completion formula; its 20-ms PTT tail is silence on the bus. */
    size_t end=(size_t)(SampleNo/12+20)*12;
    if(end<emitted || end>sizeof(waveform)/sizeof(*waveform))abort();
    memset(waveform+emitted,0,(end-emitted)*2);emitted=end;now+=end;
    SoundIsPlaying=FALSE;
    if(blnEnbARQRpt || blnDISCRepeating)dttNextPlay=Now+intFrameRepeatInterval+extraDelay;
}
void TCPQueueCommandToHost(char *s) {(void)s;}
void TCPSendCommandToHost(char *s) {(void)s;}
void TCPSendCommandToHostQuiet(char *s) {(void)s;}
void TCPSendReplyToHost(char *s) {(void)s;}
void TCPAddTagToDataAndSendToHost(UCHAR *d,char *tag,int n) {(void)d;(void)tag;(void)n;}
static void command(const char *s) {static char c[4096];snprintf(c,sizeof(c),"%s",s);ProcessCommandFromHost(c);}
int main(void) {
    int rs[]={2,4,8,16,32,36,50,64};init_rs(rs,8);srand(1);generateBH();setProtocolMode("ARQ");SetARDOPProtocolState(DISC);
    command("MYCALL N0AAA");
    static char line[8192];
    while(fgets(line,sizeof(line),stdin)) {
        size_t n=strlen(line);
        if(!n || line[n-1]!='\n')return 2;
        line[n-1]=0;
        char *tab=strchr(line,'\t');
        if(!tab)return 2;
        *tab=0;frame=-1;emitted=0;
        command(tab+1);
        if(frame<0) {printf("none\n");fflush(stdout);continue;}
        FILE *f=fopen(line,"wb");
        if(!f || fwrite(waveform,2,emitted,f)!=emitted || fclose(f))return 3;
        printf("%02x %zu\n",frame,emitted);fflush(stdout);
    }
    return 0;
}
