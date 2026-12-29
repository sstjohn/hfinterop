/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Upstream fskl1.c, unchanged, with the wait in l1_fsk_wait_request() routed
   through the driver so it can tell when L2 is blocked on L1. */
#include <pthread.h>
#include "sampleclock.h"

#define pthread_cond_wait sc_l2_wait
#include "fskl1.c"
#undef pthread_cond_wait

/* Retired slots are completions L2 has not yet collected. l1mutex held. */
int sc_retired_pending(void)
{
	int i;

	for (i = 0; i < NUMRXSLOTS; i++)
		if (l1rxslots[i].state == l1ss_retired)
			return 1;
	for (i = 0; i < NUMTXSLOTS; i++)
		if (l1txslots[i].state == l1ss_retired)
			return 1;
	return 0;
}
