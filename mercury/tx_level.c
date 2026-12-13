/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
 * Included in the candidate modem translation unit. Native burst builders,
 * CRCs, mode policy and playback timing are unchanged. */
static int hfi_level_enabled, hfi_fixture_active;
static int32_t *hfi_capture;
static size_t hfi_capture_n;
static double hfi_last_gain;
static uint64_t hfi_keydowns;
static int hfi_shape[6];
static int hfi_marks[32][6], hfi_mark_read, hfi_mark_write;
static void hfi_tx_mark(int mode,int prefix,int frames,int nav,int pattern) {
    int values[6]={mode,prefix,frames,nav,pattern,nav || pattern>=0 ? mfsk_pattern_geometry() : -1};
    memcpy(hfi_shape,values,sizeof(values));
}
int hfi_tx_event(int *out) {
    if(hfi_mark_read==hfi_mark_write)return 0;
    memcpy(out,hfi_marks[hfi_mark_read],sizeof(hfi_shape));hfi_mark_read=(hfi_mark_read+1)%32;return 1;
}

void hfi_level_enable(int enabled) { hfi_level_enabled = enabled; }
static int hfi_tx_prepare(int32_t *pcm, size_t n) {
    if (!n || n > 8000u*600u) abort();
    long double energy=0; size_t active=0;
    for (size_t i=0;i<n;i++) {
        double x=(double)pcm[i]/2147483648.0;
        if (fabs(x)>=1.) abort();
        if (pcm[i]) { energy+=(long double)x*x; active++; }
    }
    if (!active || energy<=0) abort();
    hfi_last_gain=hfi_level_enabled ? .12/sqrt((double)(energy/active)) : 1.;
    if (hfi_level_enabled) for (size_t i=0;i<n;i++) {
        double x=(double)pcm[i]*hfi_last_gain;
        if (!isfinite(x) || fabs(x)>=2147483647.) abort();
        pcm[i]=(int32_t)llround(x);
    }
    hfi_keydowns++;
    if (!hfi_fixture_active) {
        int next=(hfi_mark_write+1)%32;if(next==hfi_mark_read)abort();
        memcpy(hfi_marks[hfi_mark_write],hfi_shape,sizeof(hfi_shape));hfi_mark_write=next;
        return 0;
    }
    if (hfi_capture) abort();
    hfi_capture=malloc(n*sizeof(*pcm)); if (!hfi_capture) abort();
    memcpy(hfi_capture,pcm,n*sizeof(*pcm)); hfi_capture_n=n;
    return 1;
}

/* The fixture calls the same renderer as the modem TX continuation. It stops
 * at the marked complete buffer, before PTT. It cannot service native timers. */
int hfi_tx_fixture(int mode, int prefix, int frames, int nav, int pattern, int geometry, unsigned seed) {
    if (hfi_capture || frames<1 || frames>ARQ_KEYDOWN_FRAMES-1) return -1;
    generic_modem_t m={0}; size_t payload=0;
    m.codec=pooled_codec_for_mode_locked(mode,&payload);
    if (!modem_codec_valid(&m.codec)) return -2;
    m.mode=mode; m.payload_bytes_per_modem_frame=payload;
    hfi_fixture_active=1;
    if(geometry>=0)mfsk_pattern_set_geometry(geometry);
    mfsk_pattern_set_session(seed*7919);
    int rc;
    if (pattern>=0) {
        rc=send_pattern_ack(&m,mode,pattern);
    } else {
        arq_keydown_t kd={0}; kd.n=frames+(prefix>=0); kd.nav=nav; kd.crc_seed=seed*7919;
        for (int i=0;i<kd.n;i++) {
            int fm=(i==0 && prefix>=0)?prefix:mode; size_t fb=0;
            modem_codec_t c=pooled_codec_for_mode_locked(fm,&fb);
            if (!modem_codec_valid(&c)) return -3;
            size_t len=c.be->bits_per_frame(c.ctx)/8-2;
            if (len>ARQ_KEYDOWN_FRAME_MAX) return -4;
            kd.f[i].mode=fm; kd.f[i].len=len;
            kd.f[i].gap_ms=i==1 && prefix>=0 ? ARQ_ACK_DATA_GAP_MS :
                (fm==FREEDV_MODE_QAM16C2 || mercury_mode_is_mfsk(fm) ? 200 : 100);
            for (size_t j=0;j<len;j++) {
                seed=seed*1664525u+1013904223u; kd.f[i].bytes[j]=(uint8_t)(seed>>24);
            }
        }
        rc=send_modulated_keydown(&m,&kd);
    }
    hfi_fixture_active=0;
    return rc || !hfi_capture ? -5 : 0;
}
size_t hfi_tx_capture(int32_t *out, size_t cap) {
    if (!out) return hfi_capture_n;
    if (cap!=hfi_capture_n) abort();
    memcpy(out,hfi_capture,cap*sizeof(*out)); free(hfi_capture);
    hfi_capture=NULL; hfi_capture_n=0; return cap;
}
double hfi_tx_gain(void) { return hfi_last_gain; }
uint64_t hfi_tx_count(void) { return hfi_keydowns; }
int hfi_tx_modes(int index, int *mode, int *payload, int *samples) {
    if(index==0 && !modem_mode_pool_n && init_mode_pool_locked(1,0))abort();
    if (index<0 || index>=modem_mode_pool_n) return 0;
    *mode=modem_mode_pool[index].mode;
    size_t fb=0; modem_codec_t c=pooled_codec_for_mode_locked(*mode,&fb);
    if (!modem_codec_valid(&c)) abort();
    *payload=c.be->bits_per_frame(c.ctx)/8-2;
    *samples=c.be->n_tx_samples(c.ctx); return 1;
}
