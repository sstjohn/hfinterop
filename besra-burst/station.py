# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Besra with its Burst receiver on the unbroken capture, as its radio link runs it."""
import os
import random

import numpy as np

from ardop.audio import pcm16
from ardop.besra import Besra


def seed_marks(seed):
    """Draw the Burst challenges, which name the stream, from a seed."""
    from hfmodem.besra.burst import wire
    source = random.Random(int(seed))
    wire.secrets = type('Seeded', (), dict(token_bytes=staticmethod(source.randbytes)))


class Station(Besra):
    def __init__(self, root):
        super().__init__(root)
        # HFINTEROP_MAX_KEY_S is the rig's max_key_s, applied as a station applies it, with no PTT lead.
        if limit := os.environ.get('HFINTEROP_MAX_KEY_S'):
            from hfmodem.station.arbiter import longest_burst_s
            self.modem.longest_key_s = longest_burst_s(float(limit))

    def modem_options(self):
        seed_marks(os.environ.get('HFINTEROP_STATION_SEED', '1'))
        # HFINTEROP_BURST=off starts the modem as options.burst = false and --no-burst do.
        return dict(burst=os.environ.get('HFINTEROP_BURST') != 'off')

    def emit(self, samples):
        gain = self.levels['gain'] if self.levels else 1
        self.tx.enqueue(self.at, gain * np.asarray(samples, dtype=float) / 32768)

    def rx(self, samples, at):
        self.at = at
        quantized, clips = pcm16(samples); self.clips += clips
        self.receiver.push(quantized)
        self.receiver.pump()
        self.receiver.rest(self.modem.receive_stream(quantized))
