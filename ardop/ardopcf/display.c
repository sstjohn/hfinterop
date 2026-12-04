/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include "common/ARDOPC.h"
#include "common/ardopcommon.h"
void wg_reset_rdata(const int cnum) {}
int wg_send_msg(int cnum, const char *data, unsigned int data_len) {return 0;}
int wg_send_hostdatat(int cnum, char *prefix, unsigned char *data, int datalen) {return 0;}
int wg_send_hostdatab(int cnum, char *prefix, unsigned char *data, int datalen) {return 0;}
int wg_send_hostmsg(int cnum, char msgtype, unsigned char *strText) {return 0;}
int wg_send_alert(int cnum, const char * format, ...) {return 0;}
int wg_send_protocolmode(int cnum) {return 0;}
int wg_send_state(int cnum) {return 0;}
int wg_send_bandwidth(int cnum) {return 0;}
int wg_send_currentlevel(int cnum, unsigned char level) {return 0;}
int wg_send_quality(int cnum, unsigned char quality,
	unsigned int totalRSErrors, unsigned int maxRSErrors) {return 0;}
int wg_send_drivelevel(int cnum) {return 0;}
int wg_send_avglen(int cnum) {return 0;}
int wg_send_rcall(int cnum, const char *call) {return 0;}
int wg_send_mycall(int cnum, char *call) {return 0;}
int wg_send_txframet(int cnum, const char *frame) {return 0;}
int wg_send_rxframet(int cnum, unsigned char state, const char *frame) {return 0;}
int wg_send_pttled(int cnum, bool isOn) {return 0;}
int wg_send_irsled(int cnum, bool isOn) {return 0;}
int wg_send_issled(int cnum, bool isOn) {return 0;}
int wg_send_busy(int cnum, bool isBusy) {return 0;}
int wg_send_pixels(int cnum, unsigned char *data, size_t datalen) {return 0;}
int wg_send_fftdata(float *mags, int magsLen) {return 0;}
int WebguiPort=0;
