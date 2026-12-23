# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare the 8-ary symbols both transmitters send for the same bytes."""
import json

import numpy as np

SIZES = (1, 37, 200)


def split(mode, bateleur, modem):
    """Differences by where they fall: the last two probes of the message, a shorter end, or anywhere else."""
    from hfmodem.bateleur.spec import MODES110
    m = MODES110[mode]
    lead = m.preamble_blocks * 480
    common = min(bateleur.size, modem.size)
    at = np.flatnonzero(bateleur[:common] != modem[:common])
    probes = np.zeros(common, dtype=bool)
    if m.known:
        frame = m.unknown + m.known
        place = np.arange(common) - lead
        probes = (place >= common - lead - 2 * frame) & (place % frame >= m.unknown)
    final = int(probes[at].sum())
    return dict(mode=mode, final_probe_symbols=final, other_symbols=int(at.size - final),
                bateleur_symbols=int(bateleur.size), modem_symbols=int(modem.size))


def compare(modes, sizes=SIZES):
    from hfmodem.bateleur import mil110
    from hfmodem.bateleur.spec import MODES110
    from willt125.pair import payload, peer
    cases = [(mode, payload(size)) for mode in modes for size in sizes]
    theirs = peer(dict(op='symbols', order='lsb', framing='SYNC', messages=[(m, d.hex()) for m, d in cases]))
    rows = []
    for (mode, data), modem in zip(cases, theirs):
        ours = np.concatenate([mil110.preamble(MODES110[mode]), mil110.data_symbols(MODES110[mode], data)])
        rows.append(dict(split(mode, np.asarray(ours), modem), size=len(data)))
    return rows


def recording():
    """Probe symbols of bateleur and of the recorded 2400S modem the source describes."""
    from hfmodem.bateleur import mil110
    from hfmodem.bateleur.spec import MODES110
    from willt125.paths import SOURCE
    vector = json.loads((SOURCE / 'tests/vectors/irl_fox_2400S.json').read_text())
    heard = np.array(list(vector['rx_data_tribits']), dtype=int)
    m = MODES110['2400S']
    sent = np.asarray(mil110.data_symbols(m, bytes(len(vector['payload_bits']) // 8)))
    if sent.size != heard.size:
        raise RuntimeError('the recording and bateleur differ in length')
    frame = m.unknown + m.known
    place = np.arange(heard.size)
    wrong = (sent != heard) & (place % frame >= m.unknown)
    last = place >= heard.size - 2 * frame
    return dict(probe_symbols=int((place % frame >= m.unknown).sum()),
                final_probe_differences=int((wrong & last).sum()), other_probe_differences=int((wrong & ~last).sum()))
