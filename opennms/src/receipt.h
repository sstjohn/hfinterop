// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Export the selected native defaults before rendering generated frames.
#include "hf_frame.h"
#include "hf_dat.h"
#include <math.h>
#include <complex.h>

static FILE *receipt_file(const char *out, const char *name) {
    char path[4096];
    if (snprintf(path, sizeof path, "%s/%s", out, name) >= (int)sizeof path) exit(2);
    FILE *f = fopen(path, "wb");
    if (!f) exit(2);
    return f;
}
static void receipt_double(FILE *f, double value) {
    uint64_t bits; memcpy(&bits, &value, sizeof bits);
    for (int i=0; i<8; ++i) fputc((int)((bits >> (8*i)) & 255), f);
}
static uint32_t receipt_draw(void *ctx, uint32_t n) {
    return opennmsmodem_rnd_draw((opennmsmodem_rnd *)ctx, n);
}
static void receipt_array(FILE *f, const char *prefix, const char *field, const uint32_t *v, size_t n) {
    fprintf(f, "\"%s%s\":[", prefix, field);
    for (size_t i=0;i<n;++i) fprintf(f, "%s%u", i?",":"", v[i]);
    fputs("],", f);
}
static int receipt_produce(const char *out) {
    int hz[] = {500,2300,2750};
    FILE *json = receipt_file(out, "selected-discrete.json");
    fputc('{', json);
    for (int b=0;b<3;++b) {
        opennmsmodem_bw bw = (opennmsmodem_bw)b;
        const opennmsmodem_rtab *tables = opennmsmodem_hf_tables(bw);
        for (int lv=1;lv<=opennmsmodem_bw_num_levels(bw);++lv) {
            const opennmsmodem_rtab *t = &tables[lv-1];
            const opennmsmodem_hf_level *l = opennmsmodem_hf_level_get(bw,lv);
            char prefix[64]; snprintf(prefix,sizeof prefix,"%d/r%02d/",hz[b],lv-1);
            receipt_array(json,prefix,"channel",t->chan,t->nchan);
            receipt_array(json,prefix,"turbo",t->turbo,t->nturbo);
            if (l->wf == OPENNMSMODEM_WF_FSK) {
                size_t n=l->spf-1;
                uint32_t *hops=malloc(n*sizeof *hops), indices[24], values[24];
                if (!hops) exit(2);
                for(size_t i=0;i<n;++i) hops[i]=t->other[i];
                for(size_t i=0;i<24;++i) { indices[i]=t->other[n+i]-2; values[i]=t->other[n+24+2*indices[i]+1]; }
                receipt_array(json,prefix,"hops",hops,n); free(hops);
                receipt_array(json,prefix,"pilot_indices",indices,24);
                receipt_array(json,prefix,"pilot_values",values,24);
            } else {
                fprintf(json,"\"%smarkers\":[",prefix);
                for(size_t c=0;c<opennmsmodem_hfl_nc(l);++c) {
                    fprintf(json,"%s[",c?",":"");
                    for(size_t m=0;m<l->markers;++m) fprintf(json,"%s%u",m?",":"",t->other[c*l->markers+m]);
                    fputc(']',json);
                }
                fputs("],",json);
            }
        }
    }
    const uint8_t *white=opennmsmodem_hf_whitening();
    fputs("\"whitener\":[",json);
    for(size_t i=0;i<31376;++i) fprintf(json,"%s%u",i?",":"",white[i]);
    fputs("]}",json); fclose(json);
    for(int family=0;family<2;++family) {
        int rows=family?128:13, cols=family?469:471;
        const cpx *p=family?opennmsmodem_hf_ofdm_phasors():opennmsmodem_hf_psk_phasors();
        FILE *f=receipt_file(out,family?"ofdm.c128le":"psk.c128le");
        for(int i=0;i<rows*cols;++i) { receipt_double(f,creal(p[i])); receipt_double(f,cimag(p[i])); }
        fclose(f);f=receipt_file(out,family?"ofdm.shape":"psk.shape");fprintf(f,"%d %d",rows,cols);fclose(f);
    }
    FILE *audio=receipt_file(out,"audio.f64le"), *frames=receipt_file(out,"frames.json");
    fputc('[',frames);
    opennmsmodem_rnd rnd=opennmsmodem_rnd_new();
    const char *setting=getenv("HFINTEROP_FRAMES_PER_LEVEL");
    int repeats=setting?atoi(setting):1, index=0;
    if(repeats<1 || repeats>100) return 2;
    for(int b=-1;b<3;++b) {
        opennmsmodem_bw bw=(opennmsmodem_bw)(b<0?0:b);
        int top=b<0?3:opennmsmodem_bw_num_levels(bw);
        opennmsmodem_hf_modulator mod;opennmsmodem_hf_modulator_init(&mod,bw);
        for(int step=0;step<(b<0?12:top*repeats);++step) {
            int lv=b<0?step%3+1:step/repeats+1;
            const opennmsmodem_hf_level *l=opennmsmodem_hf_level_get(bw,lv);
            size_t n=l->k/8;
            uint8_t payload[]={72,70,(uint8_t)(index>>8),(uint8_t)index,(uint8_t)lv};
            uint8_t *frame=malloc(n);if(!frame) exit(2);
            opennmsmodem_hf_control ctrl={0,false,0};
            opennmsmodem_build_frame(n,payload,sizeof payload,ctrl,false,0,0,frame);
            fprintf(frames,"%s{\"bw\":%d,\"level\":%d,\"frame\":[",index?",":"",hz[b<0?0:b],lv);
            for(size_t i=0;i<n;++i) fprintf(frames,"%s%u",i?",":"",frame[i]);
            fputs("]}",frames);++index;
            opennmsmodem_f64v pcm={0};const uint8_t *p=frame;
            opennmsmodem_hf_transmission(&mod,lv,&p,&n,1,receipt_draw,&rnd,&pcm);
            double power=0;for(size_t i=0;i<pcm.n;++i) power+=pcm.v[i]*pcm.v[i];
            double gain=.12/sqrt(power/pcm.n);
            for(int i=0;i<48000;++i) receipt_double(audio,0);
            for(size_t i=0;i<pcm.n;++i) receipt_double(audio,pcm.v[i]*gain);
            opennmsmodem_vec_free(&pcm);free(frame);
        }
    }
    for(int i=0;i<48000;++i) receipt_double(audio,0);
    fputs("]\n",frames);fclose(frames);fclose(audio);
    return 0;
}
