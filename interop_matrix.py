# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Test the opt-in nonstandard table matrix.
Retain evidence for every required cell."""
import argparse
from contextlib import ExitStack
from itertools import combinations_with_replacement
import json
import os
from pathlib import Path
import re
import sys
import time
import wave

from interop_kit import INTEROP, load_kit, sha256
from interop_receipts import digest, load_arrays, run_process, source_environment, write_json
from interop_tables import compare_v02
from interop_connection import connection_evidence, connection_ready
from interop_ipc import cancellation, defer_termination, worker_evidence, worker_ok

FAMILIES = ('channel', 'turbo', 'hops', 'pilot-values', 'markers', 'psk', 'ofdm', 'whitener')
# Xara-family keyings carry no whitener, so those fixtures cannot select one.
KEYED = FAMILIES[:-1]
# What each station fixture can do: the table families it selects (none: built-in
# tables only), whether it exports the tables it runs, and whether it pins the payload level.
STATIONS = {
    'kestrel': dict(select=FAMILIES, export=True, pin=True),
    'xara-streisand': dict(select=KEYED, export=True, pin=True),
    'xaranext': dict(select=KEYED, export=True, pin=True),
    'xara': dict(select=(), export=True, pin=False),
    'verityrf': dict(select=(), export=False, pin=True),
    'speedbird': dict(select=(), export=False, pin=False),
    'opennms': dict(select=(), export=False, pin=False),
}
PAIRS = list(combinations_with_replacement(STATIONS, 2))
A, B = 'hfinterop-A', 'hfinterop-B'


class HarnessError(ValueError):
    """Keep invalid experiment evidence separate from session verdicts."""


def matrix_counts(cells):
    counts = {s: sum(c['status'] == s for c in cells)
              for s in ('pass', 'fail', 'harness-error', 'not-applicable')}
    return counts, bool(counts['pass']) and not (counts['fail'] or counts['harness-error'])


def selection(data=A, control=A, family='none'):
    return dict(data=data, control=control, family=family, donor=B)


def levels(bw, component):
    # Every applicable modulation family, with an explicitly requested data level.
    choices = {'FSK': 3 if bw == 500 else 4, 'PSK': 5, 'OFDM': 10 if bw == 500 else 12}
    if component in ('hops','pilot-values'):
        return {'FSK': choices['FSK']}
    if component == 'markers':
        return {k: v for k, v in choices.items() if k != 'FSK'}
    if component in ('psk', 'ofdm'):
        return {component.upper(): choices[component.upper()]}
    return choices


def unselectable(case):
    unable = set()
    for side, chosen in (('a', 'left'), ('b', 'right')):
        station, choice = case[side], case[chosen]
        if not STATIONS[station]['select'] and {choice['data'], choice['control']} != {'builtin'}:
            unable.add(f'{station} station fixture runs only built-in tables')
        elif choice['family'] not in ('none', *STATIONS[station]['select']):
            unable.add(f'{station} station fixture cannot select {choice["family"]} tables')
    return '; '.join(sorted(unable))


def cases(pairs, bandwidths):
    """Every pair runs the same built-in cells and the combined mismatches; pairs whose
    fixtures both select tables add the rest of the keyed matrix. A cell a fixture
    cannot run is N/A, whichever side that station takes."""
    for a, b in pairs:
        pa, pb = STATIONS[a], STATIONS[b]
        builtin = not (pa['export'] and pb['export'])
        pinned = pa['pin'] and pb['pin']
        selecting = bool(pa['select'] and pb['select'])
        for bw in bandwidths:
            for caller in ('a', 'b'):
                common = dict(a=a, b=b, bw=bw, caller=caller)
                own = selection('builtin', 'builtin')
                base = dict(common, kind='positive', left=own, right=own, component='all',
                            modulation=None, level=0, builtin=builtin)
                yield base
                for mod, lv in levels(bw, 'all').items():
                    row = dict(base, modulation=mod, level=lv)
                    if not pinned:
                        row['unavailable'] = 'a station fixture cannot pin the payload level'
                    yield row
                for row in keyed(common, bw, builtin, pinned):
                    if selecting or row['kind'] == 'combined':
                        reason = unselectable(row)
                        yield dict(row, unavailable=reason) if reason else row


def keyed(common, bw, builtin, pinned):
    def row(kind, left, right, component='all', modulation=None, level=0):
        # A level is requested only where both fixtures can hold it.
        return dict(common, kind=kind, left=left, right=right, component=component, modulation=modulation,
                    level=(level or levels(bw, 'all')['FSK']) if pinned else 0, builtin=builtin)
    for name in (A, B):
        yield row('positive', selection(name, name), selection(name, name))
    for c in (A, B):
        for d in (A, B):
            if d != c:
                yield row('positive', selection(d, c), selection(d, c))
            for mod, lv in levels(bw, 'all').items():
                yield row('positive', selection(d, c), selection(d, c), level=lv, modulation=mod)
        for component in FAMILIES:
            for mod, lv in levels(bw, component).items():
                base, altered = selection(A, c), selection(A, c, component)
                yield row('positive', altered, altered, component, mod, lv)
                yield row('data-only', base, altered, component, mod, lv)
                yield row('data-only', altered, base, component, mod, lv)
        yield row('data-only', selection(A, c), selection(B, c))
        yield row('data-only', selection(B, c), selection(A, c))
    for d in (A, B):
        yield row('control-only', selection(d, A), selection(d, B))
        yield row('control-only', selection(d, B), selection(d, A))
    for left, right in ((A, B), (B, A), ('builtin', A), (A, 'builtin')):
        yield row('combined', selection(left, left), selection(right, right))


def array_hashes(arrays):
    import numpy as np
    return {name: digest(dict(shape=list(a.shape), values=sha256_bytes(
        np.asarray(a, '<c16' if name.endswith('_phasors') else '<i8').tobytes()))) for name, a in arrays.items()}


def sha256_bytes(blob):
    import hashlib
    return hashlib.sha256(blob).hexdigest()


def read_selection(directory):
    import numpy as np
    directory = Path(directory)
    if (directory / 'selected.npz').exists():
        arrays = load_arrays(directory / 'selected.npz')
    else:
        arrays = {n: np.asarray(v, dtype='<i8') for n, v in
                  json.loads((directory / 'selected-discrete.json').read_text()).items()}
        for family in ('psk', 'ofdm'):
            shape = tuple(map(int, (directory / f'{family}.shape').read_text().split()))
            arrays[family + '_phasors'] = np.fromfile(directory / f'{family}.c128le', '<c16').reshape(shape)
    from interop_receipts import declared_profile
    shapes = declared_profile()
    if set(arrays) != set(shapes) or any(list(arrays[n].shape) != shape for n,shape in shapes.items()):
        raise ValueError('station export differs from canonical 163-array profile')
    control = dict(seed_offset=int((directory / 'control-offset.txt').read_text()))
    if (directory / 'acquisition').exists():
        framing, _ = read_selection(directory / 'acquisition')
        control['framing_sha256'] = digest(array_hashes(framing))
    return arrays, control


def selected_evidence(left, right, case):
    import numpy as np
    la, lc = left
    ra, rc = right
    required = {n: np.ones(a.shape, bool) for n, a in la.items()}
    comparison = compare_v02(la, ra, required, relation='key-key')
    lh, rh = array_hashes(la), array_hashes(ra)
    changed = sorted(n for n in set(lh) | set(rh) if lh.get(n) != rh.get(n))
    evidence = dict(left=dict(control=lc, control_sha256=digest(lc), data_sha256=digest(lh), tables=lh),
                    right=dict(control=rc, control_sha256=digest(rc), data_sha256=digest(rh), tables=rh),
                    changed_tables=changed, key_key=comparison)
    if case['kind'] == 'positive' and case['left']['data'] == case['right']['data'] == 'builtin':
        # Nothing was selected, so there is no isolation to prove; each station's
        # own tables are the experiment and their differences stay in evidence.
        valid = True
        evidence['selection_requirement'] = 'built-in tables at both stations; differences retained'
    elif case['kind'] == 'positive':
        valid = lc == rc and comparison['complete_key_pass']
    elif case['kind'] == 'control-only':
        valid = lc != rc and not changed and comparison['complete_key_pass']
    elif case['kind'] == 'data-only':
        valid = lc == rc and bool(changed)
        family = case['component']
        expected = {'channel':('channel',), 'turbo':('turbo',),
                    'hops':('hops',), 'pilot-values':('pilot_values',), 'markers':('markers',),
                    'psk':('psk_phasors',), 'ofdm':('ofdm_phasors',), 'whitener':('whitener',)}
        if family in expected:
            valid &= all(n.split('/')[-1] in expected[family] for n in changed)
    else:
        valid = lc != rc and bool(changed)
    evidence['valid_isolation'] = bool(valid)
    return evidence


def exercised(left, right, bw, level, component):
    """Find differences in the selected record and transmitted phase/whitener slices."""
    import numpy as np
    from hfmodem.kestrel.banks.bank import layouts
    layout = layouts()[bw][level-1]
    prefix = f'{bw}/r{level-1:02d}/'
    names = [n for n in left if n.startswith(prefix)]
    if component != 'all':
        allowed = {'channel':['channel'], 'turbo':['turbo'], 'markers':['markers'],
                   'hops':['hops'], 'pilot-values':['pilot_values']}.get(component, [])
        names = [n for n in names if n.split('/')[-1] in allowed]
    entries = {}
    for name in names:
        a, b = left[name], right.get(name)
        if b is not None and a.shape == b.shape:
            bad = np.argwhere(a != b)
            if len(bad):
                entries[name] = dict(count=len(bad), first=bad[0].tolist())
    if component in ('all','whitener'):
        a, b = left['whitener'][:layout.k], right['whitener'][:layout.k]
        bad = np.flatnonzero(a != b)
        if len(bad): entries['whitener'] = dict(count=len(bad), first=int(bad[0]))
    phase = 'psk' if layout.kind == 'psk' else 'ofdm' if layout.kind in ('ofdm','qam') else None
    if phase and component in ('all', phase):
        name = phase + '_phasors'
        start = layout.first if phase == 'ofdm' else 0
        a = left[name][start:start+layout.carriers, :layout.symbols-1]
        b = right[name][start:start+layout.carriers, :layout.symbols-1]
        bad = np.argwhere(np.abs(a-b) > 1.1e-6)
        if len(bad): entries[name] = dict(count=len(bad), first=(bad[0]+[start,0]).tolist())
    return entries


def requested_level_satisfied(actual, level, negative):
    if not level:
        return True
    if negative:
        return (any(actual.values()) and
                all(set(values) <= {level} for values in actual.values()))
    # Exact delivery after a failed requested-level attempt and a successful
    # fallback is not a matching-family positive control.
    return bool(actual) and all(values and set(values) == {level} for values in actual.values())


@cancellation()
def run_cell(case, out, connect_seconds=30, data_seconds=35):
    result = None
    try:
        with ExitStack() as finalization:
            result = _run_cell(case, out, connect_seconds, data_seconds, finalization)
    except KeyboardInterrupt:
        if result is None:
            raise
        result.update(cancelled=True, cancelled_during_finalization=True)
        with defer_termination():
            write_json(Path(out)/'result.json', result)
    return result


def _run_cell(case, out, connect_seconds, data_seconds, finalization):
    import numpy as np
    import interop_sessions as s
    from interop_pair import Xara
    class Peer(Xara):
        idle = False
        def event(self, event):
            if event.startswith('STATE:idle='):
                self.idle = event == 'STATE:idle=true'
            super().event(event)
        def connected(self):
            return super().connected()
        def disconnected(self):
            return super().disconnected() or 'DISCONNECTED' in self.messages
    class KPeer(Peer):
        def __init__(self, argv, log, trace):
            s.Pipe.__init__(self, argv, log, timeout=10)
            self.trace = trace
    out = Path(out)
    events, endpoints = [], []
    now, stage, acquired = 0, 'startup', False
    result = dict(case, harness={n:sha256(INTEROP/n) for n in ('interop_matrix.py','matrix_station.py','receipt_producers.py','receipt_xara.rs','receipt_profile.json')}, status='fail', ok=False, acquisition=False, application_bytes=[0,0])
    expected_connection = (*(('W9AAA', 'W9BBB') if case['caller'] == 'a' else ('W9BBB', 'W9AAA')), case['bw'])
    start = time.monotonic()
    try:
        resources = ExitStack()
        try:
            for side in ('a', 'b'):
                label = case[side]
                chosen = case['left' if side == 'a' else 'right']
                directory = out / side
                directory.mkdir()
                call, remote = ('W9AAA','W9BBB') if side == 'a' else ('W9BBB','W9AAA')
                args = [case['bw'], call, remote, chosen['data'], chosen['control'],
                        chosen['family'], chosen['donor'], directory, case['level']]
                if label == 'kestrel':
                    if case.get('builtin'): load_kit('kestrel').validate()
                    argv = [sys.executable, INTEROP / 'matrix_station.py', *args]
                elif label == 'verityrf':
                    kit = load_kit(label)
                    kit.validate()
                    argv = [kit.PROBE, 'station', case['bw'], call, remote, 'true', 'OFF']
                elif case.get('builtin') and label in ('speedbird','opennms'):
                    from types import SimpleNamespace
                    from interop_pair import station
                    kit, factory = station(label)
                    kit.validate()
                    endpoint = factory.open(SimpleNamespace(registered=True,compression='OFF'),
                        case['bw'], lambda event, side=side: events.append(dict(side=side,sample=now,stage=stage,event=event)),
                        call, remote, directory/'station.log', resources)
                    endpoints.append(endpoint)
                    continue
                else:
                    kit = load_kit(label)
                    (kit.validate_probe if label == 'xara' else kit.validate)()
                    argv = [kit.PROBE, 'matrix-station', *args]
                    if label == 'xaranext' and case.get('keying_directory'):
                        argv.append(case['keying_directory'])
                with defer_termination():
                    endpoint = KPeer(argv, directory / 'station.log',
                                     lambda event, side=side: events.append(dict(side=side, sample=now, stage=stage, event=event)))
                    resources.callback(endpoint.close)
                    endpoints.append(endpoint)
                endpoint.command('PING')  # Ensures selection is exported and station responsive.
            if case.get('builtin'):
                result['selection'] = dict(scope='implementation built-in tables; no key-key comparison',
                    peers={label:(load_kit(label).provenance() if hasattr(load_kit(label),'provenance') else load_kit(label).selection()) for label in (case['a'],case['b'])})
            else:
                left, right = (read_selection(out / side) for side in ('a','b'))
                result['selection'] = selected_evidence(left, right, case)
                if not result['selection']['valid_isolation']:
                    raise HarnessError('selected keys do not satisfy the declared component isolation')
            recordings = []
            if case.get('record_audio'):
                for direction in ('a-to-b', 'b-to-a'):
                    wav = resources.enter_context(wave.open(str(out / f'{direction}.wav'), 'wb'))
                    wav.setparams((1, 2, s.RATE, 0, 'NONE', 'not compressed'))
                    recordings.append(wav)
            cables = (s.Cable(), s.Cable())
            expected = [b'', b'']
            def check_delivery():
                for endpoint, want in zip(endpoints, expected):
                    s.check_prefix(endpoint.got, want)
            def step():
                nonlocal now
                heard = (cables[1].next_block(), cables[0].next_block())
                for i, endpoint in enumerate(endpoints):
                    pcm = endpoint.exchange(heard[i], now)
                    if recordings:
                        recordings[i].writeframesraw((np.clip(pcm, -1, 1) * 32767).round().astype('<i2').tobytes())
                    cables[i].process(pcm)
                now += s.BLOCK
                check_delivery()
            def wait(done, seconds):
                end = now + round(seconds*s.RATE)
                while now < end:
                    if done(): return True
                    step()
                return done()
            for _ in range(100): step()
            stage = 'acquire'
            endpoints[0 if case['caller']=='a' else 1].command('CONNECT')
            acquired = wait(lambda: all(connection_ready(e.messages, expected_connection) for e in endpoints), connect_seconds)
            result['acquisition'] = acquired
            result['acquisition_sample'] = now if acquired else None
            negative = case['kind'] != 'positive'
            if case['kind'] == 'data-only' and not acquired:
                raise ValueError('data-only mismatch did not acquire control before data')
            if case['kind'] == 'control-only' and acquired:
                raise ValueError('control-only mismatch acquired a payload session')
            if case['kind'] == 'positive' and not acquired:
                raise ValueError('positive control did not acquire')
            payload = bytes((i*37+11)%256 for i in range(64))
            result['payload_sha256'] = sha256_bytes(payload)
            stage = 'data'
            data_start = now
            if acquired:
                for label, endpoint in zip((case['a'],case['b']), endpoints):
                    if label == 'verityrf': endpoint.command(f'PAYLOAD {case["level"]}')
                    elif label not in ('speedbird','opennms'): endpoint.command('PAYLOAD')
                for i in ([1,0] if case['caller']=='a' else [0,1]):
                    endpoint = endpoints[i]
                    if not negative: expected[1-i] = payload
                    endpoint.command('SEND ' + payload.hex())
                    check_delivery()
                    wait(lambda: len(endpoints[1-i].got)>=len(payload), data_seconds)
                    if negative and any(e.got for e in endpoints): break
            actual = {side: [] for side in ('a','b')}
            for event in events:
                if event['sample'] < data_start: continue
                text = event['event']
                match = (re.search(r'Bitrate \{ level: (\d+),.*tx: true', text) or
                         re.search(r'BITRATE \((\d+)\).*TX', text) or
                         re.search(r'tx L(\d+)x', text))
                if match: actual[event['side']].append(int(match[1]))
                if text.startswith('FRAME:'):
                    frame = json.loads(text[6:])
                    if frame.get('packet_kind') == 'data' and frame.get('speed_level'):
                        actual[event['side']].append(frame['speed_level'])
            result['actual_tx_levels'] = actual
            if acquired and not requested_level_satisfied(actual, case['level'], negative):
                raise HarnessError('requested level was not held in required directions; fallback invalidates cell')
            if case['kind'] == 'data-only':
                used = sorted(set(v for values in actual.values() for v in values))
                result['exercised_differences'] = {str(lv): exercised(left[0],right[0],case['bw'],lv,case['component']) for lv in used}
                if not any(result['exercised_differences'].values()):
                    raise HarnessError('no changed entries evidenced in transmitted data records')
            if negative and any(e.got for e in endpoints):
                raise ValueError('negative cell delivered application bytes')
            if not negative and any(bytes(e.got) != payload for e in endpoints):
                raise ValueError('positive cell payload differs or is incomplete')
            stage = 'close'
            for endpoint in endpoints:
                endpoint.command('ABORT' if negative else 'DISCONNECT')
                check_delivery()
            close_start = now
            close_done = lambda: all(e.disconnected() or getattr(e, 'idle', False) for e in endpoints)
            closed = wait(close_done, 10)
            result['close_at_10_seconds'] = closed
            # Allow 30 seconds for abort, reply windows and CW identification.
            # Retain the separate 10-second close observation.
            if not closed: closed = wait(close_done, 20)
            result['close_seconds'] = (now - close_start) / s.RATE
            result['close_budget_seconds'] = 30
            # Every endpoint must continue responding after bounded abort, even before a link existed.
            for endpoint in endpoints:
                endpoint.command('PING')
                check_delivery()
            for _ in range(100): step()
            result['responsive_after_close'] = True  # Every PING above completed without reaping leaders.
            if not negative and not closed:
                raise ValueError('positive session did not close orderly')
            if negative and not (closed or all(getattr(e, 'idle', False) for e in endpoints)):
                raise ValueError('negative session did not abort cleanly')
            if any(e.got for e in endpoints) and negative:
                raise ValueError('late delivery after negative abort')
            check_delivery()
            if not negative and any(bytes(e.got) != payload for e in endpoints):
                raise ValueError('positive cell delivery is incomplete after drain')
            result.update(status='pass', ok=True, orderly_close=closed, bounded_abort=negative)
        finally:
            finalization.enter_context(defer_termination())
            resources.close()
    except (Exception, KeyboardInterrupt) as exc:
        result['error'] = str(exc)
        if isinstance(exc, KeyboardInterrupt): result['cancelled'] = True
        if isinstance(exc, HarnessError) or stage == 'startup': result['status'] = 'harness-error'
    finally:
        result['connection'] = [connection_evidence(e.messages, *expected_connection) for e in endpoints]
        if any(c['errors'] for c in result['connection']) or (acquired and not all(c['ok'] for c in result['connection'])):
            result.update(ok=False, status='harness-error', error='connection identity or bandwidth failed')
        result['application_bytes'] = [len(e.got) for e in endpoints]
        result['endpoint_workers'] = [worker_evidence(e) for e in endpoints]
        result['live_processes'] = sum(w.get('live_processes', 0) for w in result['endpoint_workers'])
        result['endpoint_returncodes'] = [e.process.returncode for e in endpoints]
        if any(not worker_ok(w) for w in result['endpoint_workers']):
            result.update(ok=False, status='harness-error', error='endpoint exit or cleanup failed')
        result['elapsed_seconds'] = time.monotonic()-start
        result['simulated_seconds'] = now/s.RATE
        result['failed_stage'] = None if result['ok'] else stage
        if result['live_processes']:
            result.update(status='fail', ok=False, error='endpoint leak')
        write_json(out / 'events.json', events)
        write_json(out / 'result.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--pair', action='append', help='Select pair A,B. Repeat to restrict the pair set.')
    parser.add_argument('--bw', action='append', type=int, choices=(500,2300,2750))
    parser.add_argument('--kind', action='append', choices=('positive','data-only','control-only','combined'))
    parser.add_argument('--component', action='append', choices=('all', *FAMILIES))
    parser.add_argument('--timeout', type=float, default=120)
    parser.add_argument('--connect-seconds', type=float, default=30)
    parser.add_argument('--data-seconds', type=float, default=35)
    parser.add_argument('--analyzers', action='store_true', help='Test every available producer with both analyzers.')
    args = parser.parse_args(sys.argv[2:] if argv is None else argv)
    out = args.out.resolve()
    if out.exists(): parser.error('--out must be fresh')
    pairs = [tuple(p.split(',')) for p in args.pair] if args.pair else PAIRS
    if any(len(p)!=2 or not set(p)<=set(STATIONS) for p in pairs): parser.error('invalid pair')
    # A pair's cells cover both orientations, so the order given selects nothing.
    pairs = [tuple(sorted(p, key=list(STATIONS).index)) for p in pairs]
    if len(pairs) != len(set(tuple(sorted(p)) for p in pairs)):
        parser.error('duplicate pair selection')
    out.mkdir(parents=True)
    report = dict(harness={n:sha256(INTEROP/n) for n in ('interop_matrix.py','matrix_station.py','receipt_producers.py','receipt_xara.rs','receipt_profile.json')}, schema='hfinterop.matrix/2', cells=[], analyzers={}, complete_matrix_pass=False)
    if args.analyzers:
        from receipt_producers import PRODUCERS
        report['analyzer_inventory'] = [dict(producer=producer, name=name, analyzers=['hfmodem','vara-by-ear'])
            for producer in PRODUCERS for name in ('builtin',A)]
    else:
        report['analyzer_inventory'] = []
    write_json(out/'result.json', report)
    planned = [c for c in cases(pairs,args.bw or [500,2300,2750])
               if (not args.kind or c['kind'] in args.kind)
               and (not args.component or c['component'] in args.component)]
    write_json(out/'plan.json',planned)
    for i, case in enumerate(planned):
        target = out/f'cell-{i:05d}'
        target.mkdir()
        if case.get('unavailable'):
            result = dict(case,status='not-applicable',ok=False,reason=case['unavailable'],live_processes=0)
        else:
            write_json(target/'case.json',case)
            worker = run_process([sys.executable,INTEROP/'interop_matrix.py','--cell',target,
                                  args.connect_seconds,args.data_seconds],target,timeout=args.timeout,env=source_environment())
            if worker_ok(worker) and (target/'result.json').exists():
                result=json.loads((target/'result.json').read_text())
            else:
                result=dict(case,status='harness-error',ok=False,error=f'cell worker failure: {worker}',live_processes=worker.get('live_processes',1))
            result['worker']=worker
        result['cell']=target.name
        write_json(target/'result.json',result)
        store = out / 'objects'
        store.mkdir(exist_ok=True)
        for path in target.rglob('*'):
            if path.is_file() and path.name not in ('result.json','events.json','case.json','worker.log','station.log'):
                pin = sha256(path)
                obj = store / pin
                if not obj.exists(): os.link(path, obj)
                if path.stat().st_ino != obj.stat().st_ino:
                    path.unlink(); os.link(obj, path)
        summary = {k:v for k,v in result.items() if k not in ('selection','worker','exercised_differences')}
        summary['result_sha256'] = sha256(target/'result.json')
        report['cells'].append(summary)
        if i % 20 == 0: write_json(out/'result.json',report)
        print(f'matrix {i+1}/{len(planned)} {case["a"]}/{case["b"]} BW{case["bw"]} {case["kind"]} {case["component"]}: {result["status"]}',flush=True)
    if args.analyzers:
        from receipt_producers import PRODUCERS, produce
        from interop_receipts import recover, recovery_outcomes
        for producer in PRODUCERS:
            for name in ('builtin',A):
                target=out/f'{producer}-{name}'
                target.mkdir()
                try:
                    produce(producer,name,target,timeout=args.timeout)
                    recovery = recover(target,timeout=args.timeout)
                    outcomes = recovery_outcomes(recovery['cells'])
                    recovery['outcomes'] = outcomes
                    if set(outcomes) != {'hfmodem','vara-by-ear'}:
                        recovery['error'] = f'analyzer inventory mismatch: expected hfmodem/vara-by-ear, detected {sorted(outcomes)}'
                    recovery['ok'] = (recovery['receipt'].get('binding_ok', False) and
                                      set(outcomes) == {'hfmodem','vara-by-ear'} and
                                      all(row['ok'] for row in outcomes.values()))
                    report['analyzers'][target.name] = recovery
                except (RuntimeError,ValueError,OSError) as exc:
                    report['analyzers'][target.name]=dict(status='harness-error',ok=False,error=str(exc))
                write_json(out/'result.json',report)
    report['counts'], report['subset_pass'] = matrix_counts(report['cells'])
    report['analyzer_counts'] = dict.fromkeys(('agree','unresolved','disagree','error'), 0)
    for requested in report['analyzer_inventory']:
        recovery = report['analyzers'].get(f"{requested['producer']}-{requested['name']}", {})
        for name in requested['analyzers']:
            outcome = recovery.get('outcomes', {}).get(name, {})
            status = outcome.get('status', 'error') if recovery.get('receipt', {}).get('binding_ok') else 'error'
            report['analyzer_counts'][status] += 1
    report['analyzers_pass'] = all(r.get('ok', False) for r in report['analyzers'].values())
    report['subset_pass'] &= report['analyzers_pass']
    full = list(cases(PAIRS,[500,2300,2750]))
    report['scope_complete'] = {digest(c) for c in planned} == {digest(c) for c in full}
    report['complete_matrix_pass'] = report['scope_complete'] and report['subset_pass']
    report['live_processes']=(sum(c['live_processes'] for c in report['cells']) +
        sum(score.get('worker', {}).get('live_processes', 0)
            for recovery in report['analyzers'].values() for score in recovery.get('cells', {}).values()))
    write_json(out/'result.json',report)
    return 0 if report['complete_matrix_pass'] else 1


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='--cell':
        target=Path(sys.argv[2]); case=json.loads((target/'case.json').read_text())
        run_cell(case,target,float(sys.argv[3]),float(sys.argv[4]))
    else:
        raise SystemExit(main())
