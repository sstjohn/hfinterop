# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native synchronous render references and staged policy verification."""
import itertools
from pathlib import Path
import numpy as np
from interop_sweep import exclusive_json
from shrike.contracts import RIG, setting
from shrike.staged import sweep_pcm


def family(label):
    """Stable native waveform families, independent of packet counters/content."""
    import re
    m = re.fullmatch(r'P4 ([T-Z]27)', label)
    if m: return 'p4-word-' + m[1]
    m = re.fullmatch(r'P4 ROBUST SHORT v(\d+)/(A|B)', label)
    if m: return 'p4-robust-short-' + m[1] + '-' + m[2]
    if label == 'P4 BODY': return 'p4-body'
    if label == 'P4 SL1 CHIRP': return 'p4-chirp-1'
    if label == 'P4 SL5 SHORT': return 'p4-short-5'
    m = re.fullmatch(r'P4 SL([1-9]\d*) LONG', label)
    if m: return 'p4-long-' + m[1]
    if label.startswith('connect->'): return 'p1-connect'
    if label.startswith(('0x59A', '0x6A9')): return 'p1-control-' + label.split()[0]
    m = re.match(r'P1 CS([1-4])', label)
    if m: return 'p1-control-' + m[1]
    m = re.match(r'P1 (pkt#\d+|BREAK-IN #\d+) (100|200)Bd', label)
    if m: return 'p1-' + ('changeover' if 'BREAK' in m[1] else 'data') + '-' + m[2] + ('-qrt' if 'QRT' in label else '')
    m = re.match(r'SL([1-6]) (ENTRY|LONG pkt|pkt)', label)
    if m: return 'p3-' + {'ENTRY':'entry', 'LONG pkt':'long', 'pkt':'short'}[m[2]] + '-' + m[1]
    if label.startswith('P3 BREAK-IN'): return 'p3-changeover'
    m = re.match(r'CS([1-6]) ', label)
    if m: return 'p3-control-' + m[1]
    raise ValueError('uncovered native TX family: ' + label)


def inventory(protocol):
    if protocol == 'pactor4':
        from shrike.p4 import require_fixture_seam
        require_fixture_seam()
    from hfmodem.shrike import pactor1, placement
    rows = [('p1-connect', 'connect_burst', ('N0CALL', 'N1CALL'), {}, 0, 'connect')]
    for index in range(6):
        rows.append((f'p1-cs-{index}', 'send_p1_cs', (index,), {}, 0, 'control'))
    for baud, turn, qrt in itertools.product((100,200), (False,True), (False,True)):
        maximum = (pactor1.BREAKIN_FIELD if turn else pactor1.DATA_FIELD)[baud]
        rows.append((f'p1-{baud}-{turn}-{qrt}', 'send_p1_breakin' if turn else 'send_p1_packet',
                     (None, baud, 0), dict(qrt=qrt), maximum, 'data'))
    if protocol == 'pactor3':
        for sl, long in itertools.product(range(1,7), (False,True)):
            n = (placement.LONG_PATHS if long else placement.SPEED_PATHS)[sl].crc_bytes - 3
            rows.append((f'p3-{sl}-{long}', 'send_long_packet' if long else 'send_packet', (sl,None,0), {}, n, 'data'))
        rows.append(('p3-entry', 'send_entry_packet', (1,None,0), {}, 0, 'transition'))
        rows.append(('p3-changeover', 'send_packet', (1,None,0,True), {}, placement.CHANGEOVER.crc_bytes-3, 'data'))
        for index in range(6):
            rows.append((f'p3-cs-{index}', 'send_cs', (index,), {}, 0, 'control'))
    if protocol == 'pactor4':
        from shrike.p4 import waveform_inventory
        rows.extend(waveform_inventory())
    return rows


def render(protocol, out):
    from shrike.paths import imports, current
    imports()
    from hfmodem.shrike import onair
    from hfmodem.shrike.ptc import PtcHost
    from hfmodem.shrike.staged_runtime import StagedPactorRuntime
    from hfmodem.tests.shrike.onair_support import _Bench, _Rig
    from throughput_workload import Payload
    cfg = setting(protocol)
    source_build = current()
    out = Path(out); out.mkdir(parents=True, exist_ok=False)
    fixtures, modes = [], []
    for base, method, args, kwargs, maximum, kind in inventory(protocol):
        for inverted in (False, True):
            mode = dict(id=base + f'-shift-{int(inverted)}', kind=kind, maximum_payload=maximum,
                        rate_ceiling_bps=3600 if protocol == 'pactor3' else 200, native_events=[])
            if method == '_p4':
                from shrike.p4 import rate_ceiling
                mode['rate_ceiling_bps'] = rate_ceiling(args[0], maximum)
                mode['rate_basis'] = 'native payload bits / p4turn.CYCLE; controls carry no payload'
            for seed in range(4) if kind == 'data' else (0,):
                payload = Payload('A', max(1, maximum), generation=seed).read(0, maximum)
                # Four independent deterministic payloads, including the byte alphabet.
                if seed:
                    payload = np.random.Generator(np.random.PCG64(seed)).bytes(maximum)
                call_args = tuple(payload if arg is None else arg for arg in args)
                runtime = StagedPactorRuntime(mycall='N0CALL', level=cfg['level'], **RIG)
                live = _Bench(seconds=10)
                reference = onair.RadioTx(rig=_Rig(), transmit=True, outdir=out, record_audio=False, settle=.04)
                reference.live = live
                reference.attach(PtcHost(peer=reference, mycall='N0CALL'))
                reference.host._command(f'MYLEVEL {cfg["level"]}')
                reference.host._command('MODE 0')
                reference.host.decode_pactor1_only = cfg['level'] == 1
                recordings = []
                transmit = live.transmit
                def capture(pcm, **kw):
                    recordings.append(pcm.copy())
                    return transmit(pcm, **kw)
                live.transmit = capture
                for tx in (reference, runtime.tx):
                    tx.shift_inverted = inverted
                    tx.p1_status_bits45 = 0
                if method == '_p4':
                    from shrike.p4 import render_component
                    recordings.append(render_component(runtime, reference, args[0], payload, seed))
                else:
                    getattr(reference, method)(*call_args, **kwargs)
                    getattr(runtime.tx, method)(*call_args, **kwargs)
                emission, _, label, *_ = runtime._pending
                assert len(recordings) == 1 and len(emission.pcm) == len(recordings[0])
                np.testing.assert_allclose(emission.pcm, recordings[0], rtol=1e-7, atol=1e-8)
                event = 'TXFAMILY ' + family(label)
                if event not in mode['native_events']: mode['native_events'].append(event)
                path = out / (mode['id'] + f'-{seed}.f64le')
                sweep_pcm(emission.pcm).astype('<f8').tofile(path)
                fixtures.append(dict(mode=mode['id'], fixture_seed=seed, payload_bytes=maximum,
                                     path=str(path.resolve()), native_complete_burst=True))
            modes.append(mode)
    if current() != source_build:
        raise ValueError('native source or cache changed during fidelity measurement')
    result = dict(schema='hfinterop.pactor-waveform-fidelity/1', setting=cfg, source_build=source_build,
                  comparison=dict(length='exact', rtol=1e-7, atol=1e-8), modes=modes, fixtures=fixtures,
                  scope='native staged owner against synchronous native renderers; normal core-session waveform inventory')
    exclusive_json(out / 'fidelity.json', result)
    return result
