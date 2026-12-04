/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include <stdlib.h>
#include "shell/capture.h"
void ardop_capture_write_frame(ardop_capture *cap, ardop_capture_kind kind,
			       uint8_t frame_type, int16_t quality, int16_t sn,
			       uint16_t bandwidth_hz, const uint8_t *payload,
			       uint16_t payload_len) { abort(); }
void ardop_capture_write_leader(ardop_capture *cap, float offset_hz,
				int16_t sn) { abort(); }
void ardop_capture_write_state(ardop_capture *cap, uint8_t link_state,
			       const char *remote) { abort(); }
void ardop_capture_write_ptt(ardop_capture *cap, bool key) { abort(); }
void ardop_capture_write_bandwidth(ardop_capture *cap, uint16_t bandwidth_hz) { abort(); }
void ardop_capture_write_busy(ardop_capture *cap, bool busy) { abort(); }
void ardop_capture_write_rx_data(ardop_capture *cap, const char *tag,
				 const uint8_t *data, size_t data_len) { abort(); }
void ardop_capture_write_host_msg(ardop_capture *cap, const char *text) { abort(); }
