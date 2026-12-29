/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* The sample-clock driver's hooks into the two upstream units it reaches
   past their public interfaces. */
#ifndef SAMPLECLOCK_H
#define SAMPLECLOCK_H

#include <pthread.h>
#include <sys/types.h>
#include "msg.h"

/* l1_seam.c: fskl1.c with its one condition wait routed through the driver */
int sc_l2_wait(pthread_cond_t *cond, pthread_mutex_t *mutex);
int sc_retired_pending(void);

/* msg.c's L2 thread creation, routed through the driver */
int sc_l2_create(pthread_t *thread, const pthread_attr_t *attr,
		 void *(*routine)(void *), void *arg);

/* msg_seam.c: msg.c's dispatcher and output ring */
void sc_dispatch(struct hfapp_msg *msg);
void sc_attach(int fd);
unsigned int sc_take_output(unsigned char *buf, unsigned int max);

#endif
