# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""ARDOP 1 and ARDOP Burst station and clean-pair contracts. No peer imports or setup effects."""
import hashlib
import importlib.util
import itertools
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def local_kits():
    """Kits in their own directory beside this one, each described by an ardop-kit.json."""
    return {p.parent.name: json.loads(p.read_text()) for p in sorted(HERE.parent.glob('*/ardop-kit.json'))}


def capabilities(path=HERE / 'capabilities.json'):
    kits = json.loads(Path(path).read_text())['kits']
    return {**kits, **{k: v['capabilities'] for k, v in local_kits().items()}}


def local_module(kit, name):
    """A module from a local kit's directory, under a name of its own."""
    spec = importlib.util.spec_from_file_location(f'{kit.replace("-", "_")}_{name}', HERE.parent / kit / f'{name}.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


KITS = ('ardopcf', 'ardopb', 'm0lte', 'besra')
ARDOP2_KITS = tuple(json.loads((HERE / 'ardop2-pins.json').read_text())['kits'])
BANDWIDTHS = (200, 500, 1000, 2000)
BURST_KITS = (*ARDOP2_KITS, *(k for k, v in local_kits().items() if v['capabilities']['protocol'] == 'ARDOP Burst'))
BURST_WIDTHS = (500, 1000, 2000, 2400)
BURST_CALLS = ('ARQCALL', 'BURSTCALL')
BURST_SCENARIOS = ('baseline-bidi', 'bulk-a', 'bulk-b', 'sizes-and-turns', 'idle-close-reconnect', 'negative-paths')
PREPARED = KITS + BURST_KITS
SURFACES = ('core-session', 'native-host-parser', 'tcp-host')
RATE, NATIVE_RATE, BLOCK, CABLE = 48000, 12000, 480, 2400
CLOCK = 'hfinterop.ardop-clock/1'
LEVEL = 'fixed-tx-rms-012/1'
BURST_LEVEL = 'fixed-tx-peak-019/1'
BOUNDS = dict(connect=120, delivery=300, bulk=7200, close=60, cleanup=10, wall=14400)
SCENARIOS = ('baseline-bidi', 'bulk-a', 'bulk-b', 'sizes-and-turns',
             'idle-close-reconnect', 'mode-coverage', 'forced-4fsk','forced-4psk','forced-8psk','forced-16qam',
             'negative-paths', 'host-contract', 'loss-recovery')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def negotiate(a, policy_a, b, policy_b):
    """Intersection of offered/accepted widths; forced is a singleton.

    ARDOP ConReq MAX offers all narrower widths. A forced listener accepts only
    its width, including a caller MAX that includes it. Unequal forced rejects.
    """
    if a not in BANDWIDTHS or b not in BANDWIDTHS or policy_a not in ('MAX', 'FORCED') or policy_b not in ('MAX', 'FORCED'):
        raise ValueError('invalid ARDOP 1 bandwidth/policy')
    aa = {v for v in BANDWIDTHS if v <= a} if policy_a == 'MAX' else {a}
    bb = {v for v in BANDWIDTHS if v <= b} if policy_b == 'MAX' else {b}
    return max(aa & bb) if aa & bb else None


def payload(n, sender, generation=0):
    if n < 1 or sender not in ('A', 'B') or generation < 0:
        raise ValueError('invalid payload identity')
    # SHAKE gives a deterministic binary fixture, independent of host chunking.
    return hashlib.shake_256(f'hfinterop.ardop-payload/1:{sender}:{generation}'.encode()).digest(n)


def scenario(name):
    if name not in SCENARIOS:
        raise ValueError(f'unknown ARDOP scenario: {name}')
    if name in ('baseline-bidi','mode-coverage') or name.startswith('forced-'): lengths, senders = [1024, 1024, 257, 257], ['A', 'B', 'A', 'B']
    elif name in ('bulk-a', 'bulk-b'): lengths, senders = [65536], [name[-1].upper()]
    elif name == 'sizes-and-turns':
        lengths = [n for n in (1, 255, 256, 257, 1024, 4096) for _ in range(2)]
        senders = ['A', 'B'] * 6
    else: lengths, senders = [], []
    transfers = [dict(sender=s, size=n, generation=i,
                      sha256=hashlib.sha256(payload(n, s, i)).hexdigest(),
                      host_chunks=[1, 255, 17, 1024]) for i, (n, s) in enumerate(zip(lengths, senders))]
    return dict(schema='hfinterop.ardop-scenario/1', name=name, transfers=transfers,
                idle_samples=5 * RATE if name == 'baseline-bidi' else 0,
                idle_periods=[0, 5, 30] if name == 'idle-close-reconnect' else [],
                close_initiators=['A', 'B'] if name == 'idle-close-reconnect' else ['caller'],
                bounds_seconds=BOUNDS.copy(), arq_timeout_seconds=120, connect_attempts=5,
                compression='native', busy='native-default', forced_mode=name[7:].upper() if name.startswith('forced-') else None,
                variants=['wrong-target','listener-disabled','incompatible-forced','zero-a-to-b','zero-b-to-a','total-isolation'] if name=='negative-paths' else [],
                unavailable_reason='directional channel fault simulation is outside this kit release' if name=='loss-recovery' else None)


def matrix(kits=KITS, bandwidths=BANDWIDTHS, callers=('A', 'B'), scenarios=('baseline-bidi',), profile='forced-both', surface='native-host-parser'):
    if not kits or len(set(kits)) != len(kits) or any(k not in KITS for k in kits):
        raise ValueError('select distinct ARDOP kits')
    if not bandwidths or any(b not in BANDWIDTHS for b in bandwidths): raise ValueError('invalid bandwidth')
    if not callers or any(c not in ('A', 'B') for c in callers): raise ValueError('invalid caller')
    if surface not in SURFACES: raise ValueError('invalid result surface')
    if profile == 'negotiation': widths = itertools.product(bandwidths, bandwidths, ('MAX', 'FORCED'), ('MAX', 'FORCED'))
    elif profile in ('forced-both', 'max-both'):
        p = 'FORCED' if profile == 'forced-both' else 'MAX'
        widths = [(b, b, p, p) for b in bandwidths]
    else: raise ValueError('invalid bandwidth profile')
    widths, rows = list(widths), []
    for (a, b), (wa, wb, pa, pb), caller, name in itertools.product(itertools.combinations_with_replacement(kits, 2), widths, callers, scenarios):
        row = dict(schema='hfinterop.ardop-cell/1', protocol='ardop1', a=a, b=b, caller=caller,
                   calls={'A': 'N0AAA', 'B': 'N0BBB'}, bandwidth_a=wa, bandwidth_b=wb,
                   policy_a=pa, policy_b=pb, expected_bandwidth=negotiate(wa, pa, wb, pb),
                   scenario=scenario(name), surface=surface, clock=CLOCK, level=LEVEL,
                   cable=dict(sample_rate=RATE, block_samples=BLOCK, delay_samples=CABLE,
                              conversion_delay_samples=256,padding_samples=CABLE-256))
        row['id'] = digest(row)
        rows.append(row)
    if len({r['id'] for r in rows}) != len(rows): raise ValueError('duplicate cells')
    return rows


def burst_matrix(kits=BURST_KITS, widths=BURST_WIDTHS, callers=('A', 'B'), calls=BURST_CALLS,
                 scenarios=('baseline-bidi',), profile='matched', surface='native-host-parser'):
    """Cells whose transfers must travel in one agreed Burst stream."""
    if not kits or len(set(kits)) != len(kits) or any(k not in BURST_KITS for k in kits):
        raise ValueError('select distinct Burst kits')
    if not widths or any(w not in BURST_WIDTHS for w in widths): raise ValueError('invalid Burst width')
    if not callers or any(c not in ('A', 'B') for c in callers): raise ValueError('invalid caller')
    if not calls or any(c not in BURST_CALLS for c in calls): raise ValueError('invalid Burst call')
    if any(s not in BURST_SCENARIOS for s in scenarios): raise ValueError('scenario does not apply to Burst')
    if surface not in SURFACES: raise ValueError('invalid result surface')
    if profile == 'matched': limits = [(w, w) for w in widths]
    elif profile == 'negotiation':
        limits = list(itertools.product(widths, widths))
        if tuple(calls) != ('ARQCALL',): raise ValueError('width negotiation applies to ARQCALL only')
    else: raise ValueError('invalid Burst width profile')
    rows = []
    for (a, b), (wa, wb), caller, call, name in itertools.product(
            itertools.combinations_with_replacement(kits, 2), limits, callers, calls, scenarios):
        row = dict(schema='hfinterop.ardop-cell/1', protocol='ardop-burst', a=a, b=b, caller=caller, call=call,
                   calls={'A': 'N0AAA', 'B': 'N0BBB'}, bandwidth_a=wa, bandwidth_b=wb,
                   policy_a='MAX', policy_b='MAX', expected_bandwidth=min(wa, wb, 2000), expected_burst=min(wa, wb),
                   seeds={side: int.from_bytes(payload(8, side, 0)[:6], 'big') for side in ('A', 'B')},
                   scenario=scenario(name), surface=surface, clock=CLOCK, level=BURST_LEVEL,
                   cable=dict(sample_rate=RATE, block_samples=BLOCK, delay_samples=CABLE,
                              conversion_delay_samples=256, padding_samples=CABLE-256))
        row['id'] = digest(row)
        rows.append(row)
    return rows
