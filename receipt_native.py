# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Default-table exports and audio through additional kit producers."""
import os
import sys
import numpy as np

from interop_kit import load_kit
from interop_receipts import export_answer, write_json
from interop_tables import LADDER
from receipt_producers import metadata, schedule, snapshot_selection, write_audio


def speedbird(out):
    kit = load_kit('speedbird')
    kit.validate()
    os.environ['NUMBA_CACHE_DIR'] = str(kit.CACHE / 'numba')
    sys.path.insert(0, str(kit.SOURCE / kit.MODEM))
    from speedbird_python.phy import tables
    from speedbird_python.phy.level import Bandwidth, Record
    from speedbird_python.phy.tx import Modulator
    from speedbird_python.phy.frame import build_frame, Control
    from speedbird_python.phy.rnd import VbRnd
    arrays = {}
    for bw, top in LADDER.items():
        band = Bandwidth.of(bw)
        for slot, table in enumerate(tables.tables(band)[:top]):
            level = band.level(Record(slot + 1))
            prefix = f'{bw}/r{slot:02d}/'
            arrays[prefix + 'channel'] = table.chan
            arrays[prefix + 'turbo'] = table.turbo
            if level.kind == 'fsk':
                n = level.symbols - 1
                refs = table.other[n:n+24] - 2
                arrays[prefix + 'hops'] = table.other[:n]
                arrays[prefix + 'pilot_indices'] = refs
                arrays[prefix + 'pilot_values'] = table.other[n+24+2*refs+1]
            else:
                arrays[prefix + 'markers'] = table.other[:level.nc()*level.markers()].reshape(level.nc(), level.markers())
    arrays['whitener'] = tables.whitening()[:31376]
    arrays['psk_phasors'] = tables.psk_phasors()
    arrays['ofdm_phasors'] = tables.ofdm_phasors()
    exports = snapshot_selection(out, arrays)
    frames = []
    def audio():
        rnd = VbRnd()
        for index, (bw, number) in enumerate(schedule()):
            mod = Modulator(Bandwidth.of(bw))
            frame = build_frame(mod.bw.level(Record(number)).frame_bytes(),
                                b'HF' + index.to_bytes(2, 'big'), Control(), None, 0)
            frames.append(dict(bw=bw, level=number, frame_hex=frame.hex()))
            pcm = mod.transmission(Record(number), [frame], rnd.draw)
            yield np.zeros(48000)
            yield pcm * (.12 / np.sqrt(np.mean(pcm * pcm)))
        yield np.zeros(48000)
    write_audio(out / 'a-to-b.wav', audio())
    write_json(out / 'frames.json', frames)
    meta = metadata('speedbird', 'builtin', arrays, kit.selection(), sys.executable, sys.argv)
    meta['selected_exports'] = exports
    meta['inputs'] = {'frames.json': frames}
    from interop_kit import sha256
    meta['input_hashes'] = {'frames.json': sha256(out / 'frames.json')}
    export_answer(out, arrays, meta, [('a-to-b.wav', 'a-to-b')])
    kit.validate()
