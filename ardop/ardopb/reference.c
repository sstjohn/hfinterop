/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Independent native runtime driver. No bridge, Python, or bus conversion. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "shell/host.h"
#include "shell/loop.h"
static ardop_runtime rt;
static ardop_loop loop;
static FILE *output, *input;
/* Only the device boundary is substituted. Scheduling is pinned shell/loop.c. */
static size_t read_audio(void *ctx, int16_t *buf, size_t n) {
    (void)ctx;
    memset(buf,0,n*sizeof(*buf));
    if(input) { fseek(input,(long)(loop.t*2),SEEK_SET); (void)fread(buf,2,n,input); }
    int16_t zero=0;
    for(size_t i=0;i<n;i++)fwrite(&zero,2,1,output);
    return n;
}
static void write_audio(void *ctx,const int16_t *buf,size_t n) {
    (void)ctx; fwrite(buf,2,n,output);
}
static void observe(void *ctx,const ardop_obs *o) {
    (void)ctx;
    if(o->kind==ARDOP_OBS_HOST_MSG)fprintf(stderr,"%llu CMD %s\n",(unsigned long long)rt.now,o->text);
    if(o->kind==ARDOP_OBS_PTT)fprintf(stderr,"%llu PTT %d\n",(unsigned long long)rt.now,o->key);
    if(o->kind==ARDOP_OBS_TX_FRAME)fprintf(stderr,"%llu TX %02x\n",(unsigned long long)rt.now,o->frame_type);
}
int main(int argc,char **argv) {
    if(argc!=4)return 2;
    int listener=strcmp(argv[3],"listener")==0;
    int rs[]={2,4,8,16,32,36,50,64};if(!ardop_runtime_init(&rt,rs,8))return 3;
    ardop_runtime_observe(&rt,observe,NULL);
    char reply[2048];
    const char *cmds[]={"MYCALL N0AAA","PROTOCOLMODE ARQ","LISTEN TRUE","ARQBW 500FORCED","ARQTIMEOUT 120","ARQBW 123FORCED","BOGUS","ARQCALL N0BBB 2"};
    for(size_t i=0;i<sizeof(cmds)/sizeof(*cmds)-(listener?1:0);i++){
        const char *cmd=listener && i==0 ? "MYCALL N0BBB" : cmds[i];
        ardop_host_command(&rt,cmd,0,reply,sizeof(reply));if(reply[0])fprintf(stderr,"0 CMD %s\n",reply);
    }
    output=fopen(argv[1],"wb");input=strcmp(argv[2],"-")?fopen(argv[2],"rb"):NULL;
    if(!output || (strcmp(argv[2],"-") && !input))return 4;
    ardop_platform_ops ops={.read_audio=read_audio,.write_audio=write_audio};
    ardop_loop_init(&loop,&rt,&ops);loop.block=1;
    while(loop.t<12000*45)ardop_loop_step(&loop);
    fclose(output);if(input)fclose(input);return 0;
}
