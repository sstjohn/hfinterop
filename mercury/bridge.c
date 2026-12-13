/* SPDX-License-Identifier: AGPL-3.0-only
 * SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include <stdint.h>
#include <stdio.h>
#include <stdbool.h>
#include "mercury_host.h"
#include "mercury_engine.h"
#include "cfg_utils.h"
#include "arq.h"
#include "freedv_api.h"

int hfi_init(void) {
    mercury_config cfg;
    cfg_set_defaults(&cfg);
    cfg.tx_delay_ms=0;
    cfg.ui_enabled=false; cfg.waterfall_enabled=false; cfg.store_enabled=false;
    return mercury_engine_init(&cfg,"station.ini",NULL,false,FREEDV_MODE_DATAC3,0);
}
int hfi_send(const uint8_t *p, size_t n) { return arq_submit_tcp_payload(p,n); }
int hfi_connected(void) { return arq_is_link_connected(); }
void hfi_shutdown(void) { mercury_request_shutdown(); mercury_shutdown(); }
