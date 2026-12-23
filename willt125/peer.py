# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run the pinned modem in its own process: peer.py SOURCE OUT, request on stdin.

Audio is float64 at the modem's native 9600 samples/s."""
import json
from pathlib import Path
import sys

INTERLEAVE = dict(S='short', L='long', Z='zero', N='short')


def main():
    source, out = map(Path, sys.argv[1:3])
    sys.path.insert(0, str(source / 'src'))
    import numpy as np
    import m110c
    from m110c import framing, tx
    from m110c.modulate import Modulator
    from m110c.rx.receiver import Receiver
    from m110c.spec.modes import mode
    if not Path(m110c.__file__).resolve().is_relative_to(source.resolve()):
        raise RuntimeError('m110c came from outside the pinned source')
    ask = json.load(sys.stdin)
    fmt = None if ask['framing'] == 'SYNC' else framing.AsyncFormat.parse(ask['framing'])
    msb = ask['order'] == 'msb'

    def tribits(name, data):
        return np.asarray(tx.transmit_bytes(data, mode(int(name[:-1]), INTERLEAVE[name[-1]]),
                                            msb_first=msb, async_format=fmt))

    if ask['op'] == 'symbols':
        rows = [tribits(name, bytes.fromhex(data)) for name, data in ask['messages']]
        np.savez(out, *rows)
    elif ask['op'] == 'send':
        modulator = Modulator()
        audio = np.concatenate([modulator.process(tribits(ask['mode'], bytes.fromhex(ask['data']))), modulator.flush()])
        audio.real.astype('<f8').tofile(out)
    else:
        receiver = Receiver(msb_first=msb, async_format=fmt)
        audio = np.fromfile(ask['audio'], '<f8')
        got = b''.join(receiver.process(audio[i:i + 9600]) for i in range(0, audio.size, 9600)) + receiver.finish()
        rows = []
        for m in receiver.messages:
            rows.append(dict(mode=m.mode.name if m.mode.rate != 4800 else '4800N', bytes=m.n_bytes, complete=m.eom_found, lost=m.lost,
                             snr_db=None if m.snr_db is None else round(float(m.snr_db), 1),
                             clock_ppm=round(float(m.clock_ppm), 1)))
        out.write_text(json.dumps(dict(data=got.hex(), receptions=rows)))


if __name__ == '__main__':
    main()
