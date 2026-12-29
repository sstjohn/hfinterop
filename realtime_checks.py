# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free real-time measurement and audio-fault fixtures."""
import sys

import numpy as np
import pytest

from audio_faults import FaultLine, declare, plan_record, realize
from interop_channel import Duplex, spec_from_dict
from interop_sweep import canonical, expand, verify_plan
from realtime import Seam, Tree, declare as declare_realtime
from sweep_checks import plan
from sweep_runner import ProcessEndpoint, SampleClock

WORKER = r'''
import math, struct, sys, time
mode, value = sys.argv[1], float(sys.argv[2])
pulls = 0
held = None
for line in sys.stdin.buffer:
    fields = line.decode().split()
    operation, at = fields[0], int(fields[1])
    pcm = b''
    if operation == 'STAGE':
        sys.stdin.buffer.read(int(fields[3])*8)
        reply = f'STAGE-ACK {at} {fields[2]}'
    elif operation == 'HOST':
        reply = f'HOST-ACK {at} {fields[2]}'
    elif operation == 'BARRIER':
        reply = f'BARRIER-ACK {at} none'
    else:
        count = int(fields[2])
        pulls += 1
        if mode == 'burn':
            start = time.process_time()
            while time.process_time()-start < value*count/48000: pass
        elif mode == 'alloc' and held is None:
            held = bytearray(int(value)*1048576)
            for i in range(0, len(held), 4096): held[i] = 1
        elif mode == 'late' and pulls % 10 == 0:
            time.sleep(value)
        elif mode == 'stall':
            # Wall time: Windows process_time ticks every 15.6 ms, longer than the block.
            if pulls == 10: time.sleep(value)
            start = time.perf_counter()
            while time.perf_counter()-start < .5*count/48000: pass
        reply = ''
        pcm = b''.join(struct.pack('<d', .12*math.sin(2*math.pi*1000*(at+i)/48000)) for i in range(count))
    encoded = reply.encode()
    sys.stdout.buffer.write(struct.pack('<I', len(encoded))+encoded+pcm)
    sys.stdout.buffer.flush()
'''


def cell(realtime=None, faults=None, front_end=None):
    channel = dict(models=['awgn/1'], noise_enabled=False)
    if faults is not None:
        channel['faults'] = faults
    if front_end is not None:
        channel['front_end'] = front_end
    spec = plan(channel=channel) | ({'realtime': realtime} if realtime else {})
    return expand(spec)['cells'][0]


def session(tmp_path, cell, modes, blocks):
    script = tmp_path/'worker.py'
    script.write_text(WORKER)
    endpoints = {}
    try:
        for side, (mode, value) in zip('AB', modes):
            descriptor = dict(worker=dict(kind='staged-pipe', clock_contract='staged-sample/1',
                                          argv=[sys.executable, '-I', str(script), mode, str(value)]))
            endpoints[side] = ProcessEndpoint(descriptor, cell, side, tmp_path, lambda event: None)
        seam = Seam(cell) if 'audio_faults' in cell or 'realtime' in cell['resolved'] or 'front_end' in cell else None
        channels = Duplex(spec_from_dict(cell['channel']), staged=True)
        audio = {k: [] for k in ('a', 'b', 'heard_a', 'heard_b')}
        def record(a, b, heard_a, heard_b, end):
            for key, x in zip(audio, (a, b, heard_a, heard_b)):
                audio[key].append(np.array(x))
        clock = SampleClock(endpoints, channels, record=record, seam=seam)
        while clock.now < blocks*480:
            clock.step(blocks*480)
    finally:
        for endpoint in endpoints.values():
            endpoint.close()
    receipt = seam.receipt(endpoints, cell, {}) if seam else {}
    return {k: np.concatenate(v) for k, v in audio.items()}, receipt


def test_peer_free_realtime_declaration_and_plan_identity():
    clean = expand(plan())
    assert 'realtime' not in clean['cells'][0]['resolved'] and 'audio_faults' not in clean['cells'][0]
    declared = expand(plan(realtime=dict(block_ms=20, paced=True)))
    verify_plan(declared)
    assert declared['cells'][0]['resolved']['realtime'] == dict(
        identity='realtime/1', block_ms=20, block_samples=960, paced=True, cpu_kernel=False,
        underrun_policy='late-tx-replaced-by-silence/1',
        overrun_policy='backlogged-station-loses-next-capture-block/1', repeatable=False)
    assert declared['cells'][0]['resolved']['deadlines']['wall_seconds'] >= 3600
    assert declared['plan_sha256'] != clean['plan_sha256']
    for bad in (dict(block_ms=0), dict(block_ms=10.5), dict(block_ms=10, paced='yes'), dict(block_ms=10, extra=1)):
        with pytest.raises(ValueError):
            declare_realtime(bad)


def test_peer_free_fault_declarations_realize_deterministically():
    faults = [dict(kind='dropout', seam='rx-b', count=4, window_seconds=[1, 5], ms=20),
              dict(kind='underrun', seam='tx-a', at_seconds=2, ms=10, repeat=3, every_ms=40),
              dict(kind='slip', seam='rx-a', at_seconds=1.5, samples=-1)]
    first, second = cell(faults=faults), cell(faults=faults)
    assert first['audio_faults'] == second['audio_faults']
    events = first['audio_faults']['events']
    assert [e['start'] for e in events if e['seam'] == 'tx-a'] == [96000, 97920, 99840]
    assert sum(e['seam'] == 'rx-b' for e in events) == 4
    assert all(48000 <= e['start'] < 240000 for e in events if e['seam'] == 'rx-b')
    other = realize(declare(faults), root_seed_hex='1'*32, realization_group='fixture/1/awgn/1',
                    replicate=0, horizon_samples=10**7)
    assert [e['start'] for e in other if e['seam'] == 'rx-b'] != [e['start'] for e in events if e['seam'] == 'rx-b']
    models = expand(plan(channel=dict(models=['awgn/1', 'watterson-good/1'], snr_db=[10], faults=faults[:1])))['cells']
    assert len(models) == 2 and models[0]['audio_faults']['events'] == models[1]['audio_faults']['events']
    assert first['audio_faults']['preroll_samples'] == {'tx-a': 0, 'rx-a': 1, 'rx-b': 0}
    tight = plan_record(declare([dict(kind='dropout', seam='rx-a', count=40, window_seconds=[1, 1.05], ms=1.2),
                                 dict(kind='dropout', seam='rx-a', count=3, window_seconds=[1, 1.2], ms=10)]), first['channel'])['events']
    assert all(b['start'] >= a['start']+a['samples'] for a, b in zip(tight, tight[1:]))
    for bad in ([dict(kind='underrun', seam='rx-a', at_seconds=1, ms=5)],
                [dict(kind='dropout', seam='rx-a', count=10, window_seconds=[1, 1.01], ms=5)],
                [dict(kind='slip', seam='rx-a', at_seconds=t, samples=-200) for t in (1, 2, 3)], [dict(kind='slip', seam='tx-a', at_seconds=1, samples=0)],
                [dict(kind='dropout', seam='tx-a', ms=5)], [dict(kind='dropout', seam='tx-a', at_seconds=1, ms=5, gain=1)],
                [dict(kind='dropout', seam='tx-a', at_seconds=1, ms=50), dict(kind='dropout', seam='tx-a', at_seconds=1.01, ms=5)]):
        with pytest.raises(ValueError):
            plan_record(declare(bad), first['channel'])


def test_peer_free_fault_line_semantics():
    x = np.arange(1., 41.)
    def run(events, splits=(7, 13, 20)):
        line = FaultLine(events)
        parts = np.split(x, splits)
        return np.concatenate([line.process(p) for p in parts]), line.receipt()
    y, _ = run([])
    assert np.array_equal(y, x)
    y, _ = run([dict(kind='dropout', start=5, samples=3)])
    assert np.array_equal(y, np.r_[x[:5], 0, 0, 0, x[8:]])
    y, receipt = run([dict(kind='underrun', start=10, samples=4)])
    assert np.array_equal(y, np.r_[x[:10], 0, 0, 0, 0, x[10:36]]) and receipt['net_delay_samples'] == 4
    y, _ = run([dict(kind='slip', start=10, samples=2)])
    assert np.array_equal(y, np.r_[x[:10], x[10], x[10], x[10:38]])
    y, receipt = run([dict(kind='slip', start=10, samples=-2)])
    assert np.array_equal(y, np.r_[0, 0, x[:8], x[10:]]) and receipt['net_delay_samples'] == 0
    for splits in ((1,), (39,), tuple(range(1, 40))):
        assert np.array_equal(run([dict(kind='slip', start=10, samples=-2), dict(kind='underrun', start=20, samples=3)], splits)[0],
                              run([dict(kind='slip', start=10, samples=-2), dict(kind='underrun', start=20, samples=3)])[0])


def test_peer_free_faults_off_is_bit_identical_and_faults_are_deterministic(tmp_path):
    for name in ('clean', 'measured'):
        (tmp_path/name).mkdir()
    clean, _ = session(tmp_path/'clean', cell(), [('burn', 0)]*2, 40)
    measured, _ = session(tmp_path/'measured', cell(realtime=dict(block_ms=20)), [('burn', 0)]*2, 40)
    for key in clean:
        assert np.array_equal(clean[key], measured[key])
    faults = [dict(kind='dropout', seam='tx-a', at_seconds=.1, ms=20), dict(kind='slip', seam='rx-b', at_seconds=.2, samples=-1),
              dict(kind='underrun', seam='tx-b', at_seconds=.15, ms=10)]
    runs = []
    for i in range(2):
        (tmp_path/f'f{i}').mkdir()
        runs.append(session(tmp_path/f'f{i}', cell(faults=faults), [('burn', 0)]*2, 40))
    for key in clean:
        assert np.array_equal(runs[0][0][key], runs[1][0][key])
    assert runs[0][1] == runs[1][1]
    a = runs[0][0]['a']
    assert not a[4800:5760].any() and np.array_equal(a[:4800], clean['a'][:4800]) and np.array_equal(a[5760:], clean['a'][5760:])
    b = runs[0][0]['b']
    assert not b[7200:7680].any() and np.array_equal(b[7680:], clean['b'][7200:-480])
    seams = runs[0][1]['audio_faults']['seams']
    assert seams['rx-b']['preroll_samples'] == 1 and seams['tx-b']['net_delay_samples'] == 480


@pytest.mark.skipif(sys.platform == 'win32', reason='process tree sampling supports Linux and macOS')
def test_peer_free_rtf_and_rss_accounting(tmp_path):
    rt = cell(realtime=dict(block_ms=10))
    _, receipt = session(tmp_path, rt, [('burn', .3), ('alloc', 96)], 60)
    a, b = receipt['realtime']['endpoints']['A'], receipt['realtime']['endpoints']['B']
    assert a['blocks'] == b['blocks'] == 60
    assert a['cpu_per_block']['p50'] == pytest.approx(.3, abs=.12)
    assert a['sampled_cpu_seconds'] == pytest.approx(.18, abs=.08)
    assert a['rtf'] == pytest.approx(.3, abs=.25) and a['rtf'] >= a['sampled_cpu_seconds']/.6-.05
    assert b['cpu_per_block']['p50'] < .1
    assert b['sampled_peak_memory_bytes'] >= 96*1048576 > a['sampled_peak_memory_bytes']
    assert b['max_process_peak_rss_bytes'] >= 96*1048576
    assert 'deadlines' not in a and receipt['realtime']['cpu_kernel'] is None


def test_peer_free_paced_deadline_misses(tmp_path):
    rt = cell(realtime=dict(block_ms=10, paced=True, cpu_kernel=True))
    audio, receipt = session(tmp_path, rt, [('late', .025), ('burn', 0)], 60)
    a, b = receipt['realtime']['endpoints']['A'], receipt['realtime']['endpoints']['B']
    misses = a['deadlines']
    # Every tenth pull sleeps 25 ms against a 10 ms block. A loaded host can add
    # misses at either station, never remove the scheduled ones.
    assert {9, 19, 29, 39, 49} <= {m['block'] for m in misses['misses']}
    assert misses['missed_blocks'] > b['deadlines']['missed_blocks']
    assert misses['lateness_ms']['max'] >= 10
    assert misses['silenced_samples'] == 480*misses['missed_blocks']
    silent = [m['sample'] for m in misses['misses']]
    assert all(not audio['a'][s:s+480].any() for s in silent)
    assert receipt['realtime']['cpu_kernel']['seconds'] > 0 and 'kernel_units_per_audio_second' in a
    assert receipt['realtime']['underrun_policy'] == 'late-tx-replaced-by-silence/1'
    assert all('bench_late_ms' in m and 'endpoint_cpu_seconds' in m for m in misses['misses'])


def test_peer_free_paced_stall_loses_capture_once(tmp_path):
    rt = cell(realtime=dict(block_ms=10, paced=True))
    _, receipt = session(tmp_path, rt, [('stall', .05), ('burn', 0)], 60)
    deadlines = receipt['realtime']['endpoints']['A']['deadlines']
    # A 5-block stall at half load: an overrun drops one capture block and clears
    # the backlog, so later blocks meet their deadlines.
    assert deadlines['overruns'] >= 1 and deadlines['max_backlog_blocks'] >= 3
    assert deadlines['lost_capture_samples'] == 480*deadlines['overruns']
    assert 9 in {m['block'] for m in deadlines['misses']} and deadlines['missed_blocks'] <= 10


@pytest.mark.skipif(sys.platform == 'win32', reason='process tree sampling supports Linux and macOS')
def test_peer_free_tree_sampler_follows_children(tmp_path):
    import subprocess, time
    child = subprocess.Popen([sys.executable, '-c', 'import subprocess,sys,time\n'
                              'p=subprocess.Popen([sys.executable,"-c","import time\\ns=time.process_time()\\nwhile time.process_time()-s<.3:pass\\ntime.sleep(5)"])\n'
                              'time.sleep(5)'])
    try:
        tree = Tree(child.pid)
        deadline = time.monotonic()+10
        while time.monotonic() < deadline:
            cpu, rss, members = tree.sample()
            if members == 2 and cpu >= .3:
                break
            time.sleep(.05)
        assert members == 2 and cpu >= .3 and rss > 0
    finally:
        child.kill()
        child.wait()


def test_peer_free_throughput_plans_carry_declarations(monkeypatch):
    import sweep_backends
    import throughput_plan as planning
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, station, surface, receipt=None:
        dict(status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500], source_receipt={'fixture': station},
             calibration=None, worker={'clock_contract': 'staged-sample/1', 'kind': 'synthetic'}))
    selection = [dict(protocol=p, stations=[k], pairs=[[k, k]], bandwidths_hz=[500]) for p, k in (('vara', 'v'), ('ardop1', 'a'))]
    def build(**extra):
        return planning.build_plans('characterize-hf/1', selection, disk_budget=10**15, root_seed='0'*32, smoke=True, **extra)
    faults = [dict(kind='dropout', seam='rx-a', count=2, window_seconds=[5, 100], ms=20)]
    plain, declared = build(), build(realtime=dict(block_ms=20, paced=True), faults=faults)
    assert not any('audio_faults' in c or 'realtime' in c['resolved'] for p in plain['plans'] for c in p['cells'])
    cells = [c for p in declared['plans'] for c in p['cells']]
    assert all(c['resolved']['realtime']['paced'] and c['audio_faults']['declared'] == declare(faults) for c in cells)
    assert all(e['start']+960 <= c['resolved']['capture_samples'] for c in cells for e in c['audio_faults']['events'])
    groups = {canonical(c['resolved']['comparison']['group']) for c in cells}
    assert all(b'audio_faults' in g and b'realtime' in g for g in groups)
    for p in declared['plans']:
        verify_plan(p)


def test_peer_free_offers_charge_the_receiving_station():
    import time
    class Fake:
        def snapshot(self, at):
            time.sleep(.01)
        def offer(self, blob, offset, at):
            self.snapshot(at)
            time.sleep(.02)
            return dict(accepted=len(blob))
    def hook(endpoint, at):
        endpoint.snapshot(at)
        endpoint.offer(b'x', 0, at)
    a, b = Fake(), Fake()
    seam = Seam(cell(realtime=dict(block_ms=10, paced=True)))
    seam.attach(dict(A=a, B=b))
    seam.start(0)
    start = time.perf_counter()
    seam.bench(hook, a, 0)
    total = time.perf_counter()-start
    station = seam.stations['A']
    # The offer's own 20 ms lands on A; both 10 ms snapshots, one inside the offer, stay bench work.
    assert station.service >= .02 and seam.bench_service >= .02 and station.virtual is not None
    assert station.service+seam.bench_service == pytest.approx(total, abs=.002)
    assert station.service-.02 < seam.bench_service
    assert seam.stations['B'].service == 0 and seam.stations['B'].virtual is None
    assert 'offer' not in vars(a) and 'snapshot' not in vars(a)


def test_peer_free_front_end_declarations():
    from front_end import PROFILES, declare as declare_front_end
    plain = expand(plan(channel=dict(models=['awgn/1'], noise_enabled=False)))
    ideal = expand(plan(channel=dict(models=['awgn/1'], noise_enabled=False, front_end=dict(A='ideal/1', B={'profile': 'ideal/1'}))))
    assert ideal == plain and 'front_end' not in ideal['cells'][0]
    declared = cell(front_end=dict(A='ssb-narrow/1', B=dict(profile='ideal/1', key_up_ms=30, turnaround_ms=0)))
    record = declared['front_end']
    assert record['declared'] == {'A': 'ssb-narrow/1', 'B': {'profile': 'ideal/1', 'key_up_ms': 30., 'turnaround_ms': 0.}}
    assert record['stations']['A'] == dict(PROFILES['ssb-narrow/1'], profile='ssb-narrow/1', key_up_ms=0., turnaround_ms=None)
    assert record['stations']['B'] == dict(profile='ideal/1', key_up_ms=30., turnaround_ms=0.)
    both = expand(plan(channel=dict(conditions=[dict(model='awgn/1', noise_enabled=False),
                                                dict(model='awgn/1', noise_enabled=False, front_end=dict(B='data-wide/1'))])))
    assert ['front_end' in c for c in both['cells']] == [False, True]
    assert declare_front_end({}) is None
    for bad in (dict(C='ideal/1'), dict(A='radio/1'), dict(A=dict(profile='data-wide/1', key_up_ms=-1)),
                dict(A=dict(profile='data-wide/1', gain=1)), dict(A=3)):
        with pytest.raises(ValueError):
            declare_front_end(bad)


def test_peer_free_front_end_ideal_is_bit_identical_and_declared_is_deterministic(tmp_path):
    runs = {}
    for name, front_end, realtime in (('clean', None, None), ('ideal', dict(A='ideal/1'), None),
                                      ('rig', dict(A='ssb-narrow/1', B='data-wide/1'), None),
                                      ('again', dict(A='ssb-narrow/1', B='data-wide/1'), None),
                                      ('blocks', dict(A='ssb-narrow/1', B='data-wide/1'), dict(block_ms=7))):
        (tmp_path/name).mkdir()
        runs[name] = session(tmp_path/name, cell(realtime=realtime, front_end=front_end), [('burn', 0)]*2, 40)
    for key in runs['clean'][0]:
        assert np.array_equal(runs['clean'][0][key], runs['ideal'][0][key])
        assert np.array_equal(runs['rig'][0][key], runs['again'][0][key])
        assert np.array_equal(runs['rig'][0][key], runs['blocks'][0][key])
        assert not np.array_equal(runs['rig'][0][key], runs['clean'][0][key])
    assert runs['ideal'][1] == {} and runs['rig'][1] == runs['again'][1]
    applied = runs['rig'][1]['front_end']['applied']
    assert applied['A']['tx_samples'] == applied['A']['rx_samples'] == 19200 and applied['A']['keyings'] == 1
    # The worker's 0.12 peak tone sits below the ALC threshold.
    assert applied['A']['filter']['order'] == 6 and applied['A']['alc_largest_reduction_db'] == 0
    assert applied['A']['agc_gain_db']['lowest'] < applied['A']['agc_gain_db']['highest'] == 20.
    assert applied['B']['agc_gain_db'] == dict(lowest=6., highest=6.)


def test_peer_free_front_end_leads_mute_tx_and_rx(tmp_path):
    rig = cell(front_end=dict(A=dict(profile='ideal/1', key_up_ms=25), B=dict(profile='ideal/1', turnaround_ms=5)))
    (tmp_path/'clean').mkdir()
    clean, _ = session(tmp_path/'clean', cell(), [('burn', 0)]*2, 20)
    audio, receipt = session(tmp_path, rig, [('burn', 0)]*2, 20)
    # The worker's tone starts at sin(0) = 0, so the keying starts at sample 1.
    assert not audio['a'][:1201].any() and np.array_equal(audio['a'][1201:], clean['a'][1201:])
    assert np.array_equal(audio['b'], clean['b']) and np.array_equal(audio['heard_a'][3600:], clean['heard_a'][3600:])
    assert not audio['heard_b'].any()
    applied = receipt['front_end']['applied']
    assert applied['A']['lead_muted_samples'] == 1200 and applied['B']['rx_muted_samples'] == 9599


def test_peer_free_front_end_takes_empty_blocks_from_slow_station_clocks():
    import math
    from front_end import declare as declare_front_end, plan_record as front_end_record
    from propagation_validation import fixture
    pair = Duplex(fixture(path_profile='short-path/1', delay_seconds=.01, clock_a={'mean_ppm': -200.}, clock_b={'mean_ppm': 0.}),
                  staged=True)
    class Endpoint:
        next_event = None
        def __init__(self): self.heard = 0
        def bind_sample_clock(self, law): self.law = law
        def command(self, command, at): pass
        def barrier(self, at): pass
        def stage(self, stage, at, samples=None):
            if stage == 'RX': self.heard += len(samples)
        def pull_tx(self, count, at): return .1*np.cos(np.arange(count)+at)
    seam = Seam(dict(resolved={}, front_end=front_end_record(declare_front_end(dict(A='ssb-narrow/1', B='data-wide/1')))))
    ends = {s: Endpoint() for s in 'AB'}
    clock = SampleClock(ends, pair, seam=seam)
    while clock.now < 9600:
        clock.step(clock.now+1)
    applied = seam.receipt(ends, dict(front_end={}, resolved={}), {})['front_end']['applied']
    assert applied['A']['tx_samples'] == math.floor(9600*(1-200e-6)) and applied['B']['tx_samples'] == 9600
