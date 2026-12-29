/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* msg.c dispatches CW and MT63 unconditionally. This kit carries the FSK
   modes only, so those requests are refused here instead of linking the
   C++ MT63 modem and the CW elbug. */
#include <pthread.h>
#include <syslog.h>
#include "fskl1.h"
#include "msg.h"
#include "main.h"
#include "cw.h"
#include "mt63hflink.h"

int lastcwmsg;
int elbug_rts;

static void *unsupported(const char *mode)
{
	errprintf(SEV_WARNING, "%s is not built into this hfkernel\n", mode);
	return NULL;
}

void *mode_cw_tx(void *dummy) { (void)dummy; return unsupported("CW"); }
void *mode_mt63_tx(void *dummy) { (void)dummy; return unsupported("MT63"); }
void *mode_mt63_rx(void *dummy) { (void)dummy; return unsupported("MT63"); }

void cw_set_params(unsigned int wpm, unsigned int tone,
		   unsigned int farnsworth, unsigned int dtr)
{
	(void)wpm; (void)tone; (void)farnsworth; (void)dtr;
	unsupported("CW");
}

void mt63_set_params(unsigned int bandwidth, unsigned int integration,
		     const unsigned char *cwcall, unsigned int doubleinterleave)
{
	(void)bandwidth; (void)integration; (void)cwcall; (void)doubleinterleave;
	unsupported("MT63");
}
