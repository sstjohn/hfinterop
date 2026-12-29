/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Upstream msg.c, unchanged, minus its transport: the sample-clock driver
   reads frames and hands them to process_msg() between clock steps, and
   drains the output ring itself. io_process() keeps its upstream body under
   another name and is never run. */
#include <pthread.h>
#include "sampleclock.h"

#define io_process upstream_io_process
#define pthread_create sc_l2_create
#include "msg.c"
#undef pthread_create
#undef io_process

void sc_dispatch(struct hfapp_msg *msg)
{
	process_msg(msg);
}

/* send_msg() discards output while no application is attached. */
void sc_attach(int fd)
{
	pthread_mutex_lock(&txb_mutex);
	fd_app = fd;
	txb_rd = txb_wr = 0;
	pthread_mutex_unlock(&txb_mutex);
}

unsigned int sc_take_output(unsigned char *buf, unsigned int max)
{
	unsigned int n = 0;

	pthread_mutex_lock(&txb_mutex);
	while (txb_rd != txb_wr && n < max) {
		buf[n++] = txbuf[txb_rd];
		txb_rd = (txb_rd + 1) % sizeof(txbuf);
	}
	pthread_mutex_unlock(&txb_mutex);
	return n;
}
