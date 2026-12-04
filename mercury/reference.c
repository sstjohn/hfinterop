/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
 * Independent driver of the native backend API. Link separately to pristine
 * native and adapter builds; no engine, host sockets or frame simulator. */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include "modem_backend.h"
#include "modem_freedv.h"
#include "modem_mfsk.h"
#include "modem_psk.h"
#include "modem_ctl.h"
#include "freedv_api.h"
#include "mercury_cli.h"
extern int freedv_modes[];
extern char *freedv_mode_names[];
int main(int argc,char **argv) {
    if(argc!=2)return 2;
    for(int i=0;i<mercury_cli_mode_count();i++) {
        int mode=freedv_modes[i];
        /* FSK_LDPC is the non-HF startup option, not an ARQ ladder mode. */
        if(mode==FREEDV_MODE_FSK_LDPC)continue;
        const modem_backend_t *be=mercury_mode_is_mfsk(mode)?&modem_backend_mfsk:
            mercury_mode_is_psk(mode)?&modem_backend_psk:
            mode==FREEDV_MODE_DATAC16?&modem_backend_ctl:&modem_backend_freedv;
        void *tx=be->open(mode),*rx=be->open(mode);
        if(!tx||!rx)return 3;
        be->configure(tx,1,0);be->configure(rx,1,0);
        int bytes=be->bits_per_frame(tx)/8;
        if(bytes<3||bytes>65536)return 4;
        uint8_t *frame=calloc(bytes,1),*got=calloc(bytes+4096,1);
        int16_t *pcm=calloc(8000*120,sizeof(*pcm));
        for(int j=0;j<bytes-2;j++)frame[j]=(uint8_t)(j*73+29);
        uint16_t crc=freedv_gen_crc16(frame,bytes-2);
        frame[bytes-2]=crc>>8;frame[bytes-1]=crc&255;
        int n=be->preamble_tx(tx,pcm);
        n+=be->rawdata_tx(tx,pcm+n,frame);
        n+=be->postamble_tx(tx,pcm+n);
        if(n<=0||n>8000*110)return 5;
        char path[4096];snprintf(path,sizeof(path),"%s/%02d.pcm",argv[1],i);
        FILE *file=fopen(path,"wb");if(!file)return 6;
        fwrite(pcm,sizeof(*pcm),n,file);fclose(file);
        int found=0,off=0;
        while(off<n+16000) {
            int nin=be->nin(rx);if(nin<=0||nin>8000*10)return 7;
            int count=be->rawdata_rx(rx,got,pcm+off);off+=nin;
            if(count>0){found=count;break;}
        }
        snprintf(path,sizeof(path),"%s/%02d.rx",argv[1],i);
        file=fopen(path,"wb");if(!file)return 8;
        fwrite(got,1,found,file);fclose(file);
        printf("%d %s %d %d %d\n",i,freedv_mode_names[i],n,bytes,found);
        free(frame);free(got);free(pcm);be->close(tx);be->close(rx);
    }
    return 0;
}
