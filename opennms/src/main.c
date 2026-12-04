// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
// Offline adapter around upstream's unchanged station and TNC. Its VARA host ports run on upstream's in-memory
// example network, so every command, status line and data byte crosses their real host interface.
//
// stdin: one line per request, then binary f64le PCM for STEP:
//   STEP n         process n samples (a multiple of 480) and return n samples
//   HOST text      send "text\r" on the command port
//   DATA hex       send bytes on the data port
// stdout: per request, u32le byte length + UTF-8 events ("CMD:line" or "DATA:hex"), then the PCM for STEP.
// stderr: upstream's own console log, its engine traces included, timed by the sample clock.
// No sockets, wall-clock pacing, audio devices, PTT or radio access.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "hf_tx.h"
#include "log.h"
#include "mem.h"
#include "opennmsmodem_example_network.h"
#include "opennmsmodem_port_audio.h"
#include "sample_clock.h"
#include "tnc.h"
#include "receipt.h"

#define BLOCK OPENNMSMODEM_AUDIO_BLOCK
#define MAX_STEP (10 * BLOCK)

static void fail(const char *what) {
    fprintf(stderr, "kestrel-opennms-probe: %s\n", what);
    exit(2);
}

typedef struct {
    char *v;
    size_t n, cap;
} text;

static void append(text *t, const char *s, size_t n) {
    if (t->n+n+1 > 1048576) fail("event buffer exceeds bound");
    if (t->n + n + 1 > t->cap) {
        t->cap = (t->n + n + 1) * 2;
        t->v = realloc(t->v, t->cap);
        if (!t->v)
            fail("out of memory");
    }
    memcpy(t->v + t->n, s, n);
    t->n += n;
}

// The command port yields CR-terminated lines; partial lines wait for their terminator.
static void drain(int cmd, int data, text *line, text *events) {
    uint8_t b[4096];
    long n;
    while ((n = opennmsmodem_example_net_read(cmd, b, sizeof b)) > 0)
        for (long i = 0; i < n; i++) {
            if (b[i] == '\r') {
                append(events, "CMD:", 4);
                append(events, line->v ? line->v : "", line->n);
                append(events, "\n", 1);
                line->n = 0;
            } else if (b[i] != '\n')
                append(line, (const char *) &b[i], 1);
        }
    if (n < 0)
        fail("command port closed");
    while ((n = opennmsmodem_example_net_read(data, b, sizeof b)) > 0) {
        append(events, "DATA:", 5);
        for (long i = 0; i < n; i++) {
            char h[3];
            snprintf(h, sizeof h, "%02x", b[i]);
            append(events, h, 2);
        }
        append(events, "\n", 1);
    }
    if (n < 0)
        fail("data port closed");
}

static void put(opennmsmodem_tnc *tnc, int client, const uint8_t *b, size_t n) {
    for (int stalled = 0; n; ) {
        long w = opennmsmodem_example_net_write(client, b, n);
        if (w < 0)
            fail("host port closed");
        b += w;
        n -= (size_t) w;
        if (n) {
            opennmsmodem_tnc_service(tnc);
            if (!w && ++stalled > 100000)
                fail("host port does not drain");
        }
    }
}

static int hexval(char c) {
    return c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
}

extern opennmsmodem_time hfinterop_tnc_now(opennmsmodem_tnc *);
extern void hfinterop_tnc_flow(opennmsmodem_tnc *, size_t *, size_t *, size_t *, size_t *, size_t *);
extern void hfinterop_tnc_stage(opennmsmodem_tnc *, int, opennmsmodem_time, const double *, size_t);
extern void hfinterop_tnc_tx(opennmsmodem_tnc *, double *, size_t);
extern opennmsmodem_time hfinterop_tnc_next(opennmsmodem_tnc *);

int main(int argc, char **argv) {
    if (argc == 4 && !strcmp(argv[1], "receipt") && !strcmp(argv[2], "builtin")) {
        mm_mem_install();
        return receipt_produce(argv[3]);
    }
    if (argc != 5)
        fail("usage: station BW CALL REGISTERED(true|false)");
    if (strcmp(argv[1], "station"))
        fail("unknown operation");
    int hz = atoi(argv[2]);
    opennmsmodem_bw bw = hz == 500 ? OPENNMSMODEM_BW500 : hz == 2300 ? OPENNMSMODEM_BW2300 : hz == 2750 ? OPENNMSMODEM_BW2750 : (opennmsmodem_bw) -1;
    if ((int) bw < 0)
        fail("bandwidth must be 500, 2300 or 2750");
    mm_mem_install();
    opennmsmodem_log_init("opennmsmodem", false);
    opennmsmodem_hf_config cfg;
    opennmsmodem_hf_config_init(&cfg, bw, argv[3]);
    cfg.seed = 20261025;
    cfg.host.registered = !strcmp(argv[4], "true");
    opennmsmodem_station_opts opts = {.drive_db = OPENNMSMODEM_DEFAULT_DRIVE_DB};
    opennmsmodem_host *host = opennmsmodem_host_bind("127.0.0.1", 0);
    if (!host)
        fail("cannot bind the in-memory host ports");
    uint16_t cmd_port = opennmsmodem_host_cmd_port(host), data_port = opennmsmodem_host_data_port(host);
    opennmsmodem_tnc *tnc = opennmsmodem_tnc_new(opennmsmodem_station_new_hf(&cfg, &opts), host);
    opennmsmodem_tnc_set_echo(tnc, true);
    for (int b = OPENNMSMODEM_BW500; b <= OPENNMSMODEM_BW2750; b++)
        opennmsmodem_hf_warm((opennmsmodem_bw) b);
    int cmd = opennmsmodem_example_net_connect(cmd_port), data = opennmsmodem_example_net_connect(data_port);
    if (cmd < 0 || data < 0)
        fail("cannot attach to the host ports");
    opennmsmodem_tnc_service(tnc);

    text line = {0}, events = {0};
    char request[1 << 16];
    double in[MAX_STEP], out[MAX_STEP];
    uint8_t bytes[sizeof request / 2];
    while (fgets(request, sizeof request, stdin)) {
        size_t len = strcspn(request, "\n");
        if (request[len] != '\n')
            fail("request line too long");
        request[len] = 0;
        size_t n = 0;
        char ack[512] = "";
        long long at;
        unsigned long sequence;
        int consumed = 0;
        if (sscanf(request, "HOST %lld %lu %n", &at, &sequence, &consumed) == 2 && consumed) {
            snprintf(ack, sizeof ack, "HOST-ACK %lld %lu\n", at, sequence);
            memmove(request, request+consumed, strlen(request+consumed)+1);
        }
        if (sscanf(request, "FLOW %lld", &at) == 1) {
            if (at != hfinterop_tnc_now(tnc)) fail("stale flow request");
            size_t pending, arq, free, admitted, encoded;
            hfinterop_tnc_flow(tnc,&pending,&arq,&free,&admitted,&encoded);
            snprintf(ack,sizeof ack,"FLOW %lld %zu %zu %zu %zu %zu\n",at,pending,arq,free,admitted,encoded);
        } else if (!strncmp(request, "STAGE ", 6)) {
            char stage[24]; size_t count;
            if (sscanf(request, "STAGE %lld %23s %zu", &at, stage, &count) != 3 || count > BLOCK) fail("invalid stage");
            if (fread(in, sizeof *in, count, stdin) != count) fail("short PCM");
            int kind = !strcmp(stage, "COMPLETE") ? 0 : !strcmp(stage, "TX-COMPLETE") ? 1 :
                !strcmp(stage, "RX") ? 2 : !strcmp(stage, "TIMERS") ? 3 : -1;
            if (kind < 0) fail("unknown stage");
            static long long clock_at = 0;
            if (kind == 0) { kestrel_sample_clock_advance(at-clock_at); clock_at = at; }
            hfinterop_tnc_stage(tnc, kind, at, in, count);
            snprintf(ack, sizeof ack, "STAGE-ACK %lld %s\n", at, stage);
        } else if (sscanf(request, "BARRIER %lld", &at) == 1) {
            opennmsmodem_time next = hfinterop_tnc_next(tnc);
            if (next == OPENNMSMODEM_NO_TIME) snprintf(ack, sizeof ack, "BARRIER-ACK %lld none\n", at);
            else snprintf(ack, sizeof ack, "BARRIER-ACK %lld %lld\n", at, (long long)next);
        } else if (sscanf(request, "TX %lld %zu", &at, &n) == 2) {
            if (!n || n > BLOCK) fail("invalid TX count");
            hfinterop_tnc_tx(tnc, out, n);
        } else if (!strncmp(request, "STEP ", 5)) {
            n = strtoul(request + 5, NULL, 10);
            if (!n || n > MAX_STEP || n % BLOCK)
                fail("STEP takes a multiple of 480 samples, at most 4800");
            if (fread(in, sizeof *in, n, stdin) != n)
                fail("short PCM");
            for (size_t i = 0; i < n; i += BLOCK) {
                opennmsmodem_tnc_process(tnc, in + i, out + i, BLOCK);
                kestrel_sample_clock_advance(BLOCK);
            }
        } else if (!strncmp(request, "HOST ", 5)) {
            size_t m = strlen(request + 5);
            request[5 + m] = '\r';
            put(tnc, cmd, (const uint8_t *) request + 5, m + 1);
            opennmsmodem_tnc_service(tnc);
        } else if (!strncmp(request, "DATA ", 5)) {
            const char *h = request + 5;
            size_t m = strlen(h);
            if (m % 2)
                fail("odd hex length");
            for (size_t i = 0; i < m / 2; i++) {
                int hi = hexval(h[2 * i]), lo = hexval(h[2 * i + 1]);
                if (hi < 0 || lo < 0)
                    fail("bad hex");
                bytes[i] = (uint8_t) (hi << 4 | lo);
            }
            put(tnc, data, bytes, m / 2);
            opennmsmodem_tnc_service(tnc);
        } else
            fail("unknown request");
        events.n = 0;
        append(&events, ack, strlen(ack));
        drain(cmd, data, &line, &events);
        uint32_t size = (uint32_t) events.n;
        fwrite(&size, sizeof size, 1, stdout);
        fwrite(events.v ? events.v : "", 1, events.n, stdout);
        if (n)
            fwrite(out, sizeof *out, n, stdout);
        fflush(stdout);
    }
    opennmsmodem_tnc_free(tnc);
    opennmsmodem_log_close();
    return 0;
}
