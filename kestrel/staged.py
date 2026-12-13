# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Launch the pinned native Kestrel sample owner without any devices."""
from pathlib import Path
from dataclasses import replace
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kestrel.flow import NativeFlow

from interop_kit import load_kit, validate_kestrel_imports


def sweep_pcm(native):
    """Retain the legacy Kestrel adapter's 0.12 RMS per-burst level policy."""
    rms = float(np.sqrt(np.mean(native**2))) if len(native) else 0.0
    scaled = native * (.12 / rms) if rms else native
    return np.frombuffer(np.asarray(scaled, dtype=np.float64).tobytes(), np.float64)


def main(argv=None):
    load_kit('kestrel').verify_checkout()
    validate_kestrel_imports()
    from hfmodem.kestrel.host.staged_pipe import PipeOwner, main as native_main

    class SweepOwner(PipeOwner):
        def __init__(self, *args):
            self.flow = NativeFlow()
            super().__init__(*args)
            self.runtime.echo_guard_samples = 0
            self.runtime.ptt_tail_samples = 0

        def request(self, line, stream):
            fields = line.split()
            if fields and fields[0] == 'FLOW':
                if len(fields) != 2 or int(fields[1]) != self.runtime.sample:
                    raise ValueError('FLOW must observe the current sample')
                state = self.flow.snapshot(self.runtime, self.transmissions)
                return ('FLOW '+' '.join(map(str, state.values()))+'\n').encode(), b''
            # Check SEND capacity before native host admission, including bytes
            # already in the runtime's deferred HOST queue.
            if len(fields) == 5 and fields[0] == 'HOST' and fields[3] == 'SEND':
                if self.runtime.station.session_compression == 'OFF':
                    state = self.flow.snapshot(self.runtime, self.transmissions)
                    if len(bytes.fromhex(fields[4])) > state['native_free']:
                        raise ValueError('native host admission exceeds free space')
            return super().request(line, stream)

        def collect(self, ack):
            self.flow.observe(self.runtime)
            transmissions = tuple(replace(tx, pcm=sweep_pcm(tx.pcm)) for tx in ack.transmissions)
            return super().collect(replace(ack, transmissions=transmissions))

    return native_main(argv, owner_factory=SweepOwner)


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
