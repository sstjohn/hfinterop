# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Experimental P2 sample seam over the pinned native renderers and receivers.

P2's synchronous render methods do not propagate emission completions. A
suspended call returns only after that emission completes, preserving the
native statements on both sides of its I/O. No field, control, timing or ARQ
algorithm is replaced. This surface is separate from qualified P1/P3.
"""
from pathlib import Path
import struct
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def runtime(call):
    from signum.emission import Emissions
    from hfmodem.shrike import onair, spec
    from hfmodem.shrike.completion import Completion, then
    from hfmodem.shrike.staged_runtime import StagedPactorRuntime, _Tx, CYCLE
    from shrike.contracts import RIG

    class Tx(_Tx):
        def __init__(self, owner):
            super().__init__(owner)
            self.emissions = Emissions(Completion, then)

        def _tx(self, *args, **kwargs):
            return self.emissions.wait(super()._tx(*args, **kwargs))

        def send_p2_cs(self, *args, **kwargs):
            return self.emissions.run(super().send_p2_cs, *args, **kwargs)

        def send_p2_packet(self, *args, **kwargs):
            return self.emissions.run(super().send_p2_packet, *args, **kwargs)

        def send_p2_long_packet(self, *args, **kwargs):
            return self.emissions.run(super().send_p2_long_packet, *args, **kwargs)

        def send_p2_breakin(self, *args, **kwargs):
            return self.emissions.run(super().send_p2_breakin, *args, **kwargs)

        def send_p2_entry_packet(self, *args, **kwargs):
            return self.emissions.run(super().send_p2_entry_packet, *args, **kwargs)

    class Runtime(StagedPactorRuntime):
        def __init__(self):
            super().__init__(mycall=call, level=3, **RIG)
            self.tx = Tx(self)
            self.ptc.peer = self.tx
            self.tx.attach(self.ptc)
            self.tx.sessrx = self.rx
            # Applying the native ceiling before admission prevents a P3 offer.
            self.ptc.pactor2_only = True
            self.ptc.settings['MYLEVEL'] = '2'

        def complete_tx(self, token, sample, outcome='sent'):
            if self._pending is not None and outcome == 'sent' and self.tx.raster is not None:
                emission = self._pending[0]
                lead = getattr(self.tx, '_p2_phase_lead', None)
                swapped = getattr(self.tx, '_p2_swap', None)
                # Native P2 readers require the physically emitted reply interval,
                # which RadioTx normally records at its device boundary.
                self.tx.raster._p2_keyed_reply = (
                    onair._P2KeyedReply(self.tx.slot, emission.start_sample + lead,
                        emission.end_sample, self.tx.raster.cycle_n, swapped)
                    if self.ptc.protocol == spec.Protocol.PACTOR2 and lead is not None
                    and swapped is not None else None)
                self.tx.raster._p2_capture_mark = (0, 0)
            return super().complete_tx(token, sample, outcome)

        def _decode(self):
            if self.ptc.protocol != spec.Protocol.PACTOR2:
                return super()._decode()
            self.rx.new_cycle()
            grid = self.tx.raster
            lo = max(0, len(self._buffer) - grid.cycle_n - CYCLE // 2)
            audio, origin = self._buffer[lo:], self._origin + lo
            self.rx.control_signal_in(audio, origin, grid)
            if self._pending is None:
                onair._scan_frame(self.rx, audio, origin)
            self._sync_role()

    return Runtime()


def main():
    from shrike.paths import imports, PIN, verify_checkout, release_commit
    from signum.paths import SHRIKE_PIN
    if PIN != SHRIKE_PIN or verify_checkout() != release_commit():
        raise RuntimeError(f'P2 requires hfmodem {SHRIKE_PIN}')
    imports()
    from shrike.staged import PipeOwner, MAX_REQUEST
    from shrike.contracts import setting

    class Owner(PipeOwner):
        def waveform_family(self, label):
            return 'p2-native' if label.startswith('P2 ') else super().waveform_family(label)

    call, remote = sys.argv[1:]
    cfg = dict(setting('pactor3'), level=2, protocol='pactor2', bandwidth_hz=500,
               identity='p2-native-sample-seam-v1', speed_levels=[1, 2, 3],
               receive_speed_levels=[1, 2, 3, 4])
    output = sys.stdout.buffer
    sys.stdout = sys.stderr
    owner = Owner('pactor2', 500, call, remote, runtime=runtime(call), configuration=cfg)
    try:
        while line := sys.stdin.buffer.readline(MAX_REQUEST + 1):
            if len(line) > MAX_REQUEST or not line.endswith(b'\n'):
                raise ValueError('invalid request framing')
            events, pcm = owner.request(line.decode('ascii').strip(), sys.stdin.buffer)
            output.write(struct.pack('<I', len(events)) + events + pcm)
            output.flush()
    finally:
        owner.close()


if __name__ == '__main__':
    main()
