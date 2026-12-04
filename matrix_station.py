# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run one Kestrel station in a fresh process with its selected bank."""
from contextlib import ExitStack
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

from interop_kit import validate_kestrel_imports
from interop_receipts import write_json
from receipt_producers import bank_arrays, selected_bank


def pin_payload(endpoint, level):
    """Pin packet construction and retry geometry, after the native handshake."""
    from hfmodem.kestrel.arq import phy
    station = endpoint.modem.station
    key = phy.level_key(station.bw, level)
    station._over_level = lambda payload: key
    station._nak_repacketization = lambda *args, **kwargs: None
    station._read_level = lambda: level
    station._close_byte = lambda: level
    station._read_levels = lambda: (level,) if level > 4 else ()
    original = station._relevel
    station._relevel = lambda ignored, why: original(key, why)
    station._rec500 = key
    station._expect_level = station._next_500 = level
    station._tx_requested = level
    # Rate requests remain valid protocol symbols; payload construction above
    # is the authoritative lock even when a peer asks for fallback.
    endpoint.arq._irs_frame = lambda current, quality, ceiling, bw: endpoint.arq._STEP_FRAME[
        max(-1, min(4, level - current))]


def main():
    validate_kestrel_imports()
    import numpy as np
    from hfmodem.kestrel import banks
    from hfmodem.kestrel.arq import phy
    import interop_sessions as s
    bw, call, remote, data, control, family, donor, directory, level = sys.argv[1:]
    out, level = Path(directory), int(level)
    bank = selected_bank(data, control, None if family == 'none' else family + ':' + donor)
    np.savez(out / 'selected.npz', **bank_arrays(bank))
    write_json(out / 'control.json', dict(seed_offset=bank.control_offset,
                                         carry=bank.control_carry, call_key=bank.call_key))
    (out / 'control-offset.txt').write_text(str(bank.control_offset))
    acquisition = selected_bank(control, control)
    directory = out / 'acquisition'
    directory.mkdir()
    np.savez(directory / 'selected.npz', **bank_arrays(acquisition))
    (directory / 'control-offset.txt').write_text(str(acquisition.control_offset))
    banks.install(acquisition)
    events = []
    args = SimpleNamespace(registered=True, compression='OFF')
    with ExitStack() as resources:
        endpoint = s.Kestrel(args, int(bw), events.append, call, remote, resources)
        def metadata(**details):
            if details.get('speed_level') is not None:
                details['codec_record'] = details['speed_level']
                details['speed_level'] = phy.host_level(bw, details['codec_record'])
            events.append('FRAME:' + __import__('json').dumps(details))
        endpoint.wire.tx_metadata = metadata
        now, cursor, delivered = 0, 0, 0
        while line := sys.stdin.buffer.readline():
            parts = line.decode().split()
            pcm = b''
            if parts[0] == 'STEP':
                n = int(parts[1])
                if n != s.BLOCK:
                    raise ValueError('Kestrel matrix uses 480-sample blocks')
                samples = np.frombuffer(sys.stdin.buffer.read(n * 8), '<f8')
                pcm = endpoint.exchange(samples, now).astype('<f8').tobytes()
                now += n
            elif parts[0] == 'PAYLOAD':
                banks.install(bank)
                endpoint.modem.station.bank = bank
                if level: pin_payload(endpoint, level)
                events.append('PIN:' + str(level))
            elif parts[0] != 'PING':
                endpoint.command(line.decode().strip())
            messages = events[cursor:]
            cursor = len(events)
            # DATA already appears in trace; retain exactly one delivery event.
            messages = [m for m in messages if not m.startswith('DATA:')]
            if len(endpoint.got) > delivered:
                messages.append('DATA:' + bytes(endpoint.got[delivered:]).hex())
                delivered = len(endpoint.got)
            text = ('STATE:idle=' + str(endpoint.modem.station.state in (endpoint.arq.VaraState.DISCONNECTED, endpoint.arq.VaraState.LISTENING)).lower() + '\n' + '\n'.join(messages) + '\n').encode()
            sys.stdout.buffer.write(struct.pack('<I', len(text)) + text + pcm)
            sys.stdout.buffer.flush()


if __name__ == '__main__':
    main()
