# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Uncoded symbol ceilings from retained native FrameInfo geometry."""
BITS = {'4FSK': 2, '4PSK': 2, '8PSK': 3, '16QAM': 4}


def mode_rates(modes, geometry, events):
    result = []
    for mode in modes:
        shape = geometry[mode['id']]
        bits = BITS[shape['modulation']]
        carriers, baud = shape['carriers'], shape['baud']
        ceiling = carriers * baud * bits
        if min(carriers, baud) <= 0 or not 0 < ceiling <= 32768:
            raise ValueError('native geometry lacks a supported rate ceiling')
        maximum = carriers * shape['data_bytes'] if mode['kind'] == 'data' else 0
        if mode['kind'] == 'data' and maximum <= 0:
            raise ValueError('native data geometry lacks maximum payload')
        result.append(mode | dict(maximum_payload=maximum, rate_ceiling_bps=ceiling,
            rate_basis=dict(carriers=carriers, symbols_per_second=baud, bits_per_symbol=bits,
                            data_bytes_per_carrier=shape['data_bytes'], rs_bytes_per_carrier=shape['rs_bytes'],
                            derivation='carriers * baud * log2(alphabet); coding, framing, leader and trailer can only reduce application rate',
                            controls='positive signaling ceiling; zero application payload'),
            native_events=events[mode['id']]))
    return result
