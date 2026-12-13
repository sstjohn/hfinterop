/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
 * Include pristine native carousel code, as its own unit probes do. No modem
 * policy rewrite: ask each enabled rung for its native maximum round, with an
 * empty retained window and the same loss estimate at each host queue bound.
 * This is a synchronous queue-demand probe, not a PCM/throughput simulation. */
#include <stdio.h>
#include <stdlib.h>
#include "carousel.c"

typedef struct { size_t left, consumed, reads, largest; } host_t;
static size_t pending(void *ctx) { return ((host_t *)ctx)->left; }
static size_t take(void *ctx, uint8_t *buf, size_t max) {
    host_t *h = ctx;
    size_t n = h->left < max ? h->left : max;
    for (size_t i = 0; i < n; i++) buf[i] = (uint8_t)((h->consumed+i)*73+29);
    h->left -= n; h->consumed += n; h->reads++;
    if (n > h->largest) h->largest = n;
    return n;
}

int main(int argc, char **argv) {
    if (argc != 3) return 4;
    size_t low = strtoul(argv[1], NULL, 10), high = strtoul(argv[2], NULL, 10);
    if (!low || high <= low+256 || high >= 65536) return 4;
    const int settings[] = {500, 2300, 2750};
    const size_t bounds[] = {low+1, low+256, high, 65536};
    for (int b = 0; b < 3; b++)
    for (int piece = CAR_PIECE_FLOOR; piece <= CAR_PIECE; piece++)
    for (int level = 0; level < CAR_NLEVELS; level++)
    for (int loss = 0; loss <= 10; loss += 10)
    for (int a = 0; a < 4; a++) {
        host_t host = {.left=bounds[a]};
        car_io_t io = {.ctx=&host, .tx_read=take, .tx_pending=pending};
        car_t *c = calloc(1, sizeof(*c));
        car_frame_t frames[CAR_KEYDOWN_MAX];
        if (!c) return 2;
        car_init(c, &io, level, level);
        car_set_bandwidth(c, settings[b], car_bw_level_mode(settings[b], 0));
        c->piece = piece;
        c->tx_loss = loss/100.0;
        int requested = keydown_cap(c, level);
        int count = build_round(c, level, requested, 0, frames, 0);
        size_t retained = car_tx_inflight(c);
        if (retained != host.consumed || count < 1 || count > requested) return 3;
        printf("{\"bandwidth\":%d,\"piece\":%d,\"level\":%d,\"loss_percent\":%d,"
               "\"available\":%zu,\"requested_frames\":%d,\"frames\":%d,"
               "\"consumed\":%zu,\"retained\":%zu,\"reads\":%zu,\"largest_read\":%zu}\n",
               settings[b], piece, level, loss, bounds[a], requested, count,
               host.consumed, retained, host.reads, host.largest);
        free(c);
    }
    return 0;
}
