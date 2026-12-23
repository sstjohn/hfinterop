# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""hfmodem's bateleur station, keyed and heard as audio at the card rate."""
import numpy as np

CARD = 48000
BLOCK = 480


def _modem(sent, observer, mode, order, framing):
    from hfmodem.bateleur.modem import BateleurModem, Mode
    station = BateleurModem(lambda audio, rate: sent.append((audio, rate)), card_rate=CARD,
                            max_key_s=3600, observer=observer, log=observer.log)
    station.set_bit_order(order)
    station.set_framing(framing)
    station.set_mode(Mode.parse('110', mode))
    station.set_zero_interleave(mode.endswith('Z'))
    return station


def _observer():
    from hfmodem.bateleur.modem import Observer

    class Record(Observer):
        def __init__(self):
            self.data, self.receptions, self.failures = b'', [], []

        def log(self, *text):
            self.failures.append(' '.join(map(str, text)))

        def rx_started(self, standard, mode, freq_hz):
            self.receptions.append(dict(mode=mode if standard == '110' else f'{standard} {mode}',
                                        offset_hz=round(float(freq_hz), 2), bytes=0, complete=False))

        def rx_data(self, data):
            self.data += data
            self.receptions[-1]['bytes'] += len(data)

        def rx_ended(self, complete, snr_db, why):
            self.receptions[-1].update(complete=bool(complete), snr_db=round(float(snr_db), 1), why=why)

        def tx_ended(self, sent, why):
            if not sent:
                self.failures.append(why)
    return Record()


def send(mode, data, order='lsb', framing='SYNC'):
    from hfmodem.core.resample import for_card
    sent, observer = [], _observer()
    _modem(sent, observer, mode, order, framing).transmit(data)
    if len(sent) != 1 or observer.failures:
        raise RuntimeError(f'bateleur keyed {len(sent)} times: {observer.failures}')
    return for_card(*sent[0]).astype(float)


def receive(mode, audio, order='lsb', framing='SYNC'):
    observer = _observer()
    station = _modem([], observer, mode, order, framing)
    for at in range(0, len(audio), BLOCK):
        station._audio(np.asarray(audio[at:at + BLOCK], dtype=np.float32))
    return dict(data=observer.data.hex(), receptions=observer.receptions, failures=observer.failures)
