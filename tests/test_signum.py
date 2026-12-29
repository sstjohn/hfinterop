# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free seam tests also run with unittest, without repository fixtures."""
import contextlib
import io
import importlib.util
import json
import os
from pathlib import Path
import struct
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from signum.host import crc, frame, response


def reply(code, data=b''):
    body = bytes((4, code)) + (bytes((len(data) - 1,)) + data if code == 7 else
                              data + b'\0' if code in (1, 2, 3) else b'')
    return b'\xaa\xaa' + (body + struct.pack('<H', crc(body))).replace(b'\xaa', b'\xaa\0')


class Native:
    def __init__(self, level=1):
        self.level = level
        self.rx, self.commands, self.services = [], [], []
        self.queue = []

    def request(self, text):
        if text == 'Q':
            return dict(mode=0, listen=0, mylevel=self.level)
        if text.startswith('T '):
            self.rx.append(int(text[2:]))
            return dict(tx=(len(self.rx) * 13) % 400)
        if text == 'S':
            assert len(self.rx) % 24 == 0
            self.services.append(len(self.rx))
            return dict(state=0, caller=False, level=0, speed=0, rx_speed=0,
                        sending=False, pending=0, remote='', link={})
        raw = bytes.fromhex(text[2:])
        if raw == b'JHOST4\r':
            return dict(host=b'\r\n'.hex())
        raw = raw[2:].replace(b'\xaa\0', b'\xaa')
        assert crc(raw[:-2]) == int.from_bytes(raw[-2:], 'little')
        command, payload = bool(raw[1] & 1), raw[3:-2]
        self.commands.append((len(self.rx), command, payload))
        if command and payload == b'G' and self.queue:
            return dict(host=reply(*self.queue.pop(0)).hex())
        return dict(host=reply(0).hex())

    def close(self):
        pass


def ask(owner, line, samples=()):
    events, pcm = owner.request(line, io.BytesIO(np.asarray(samples, '<f8').tobytes()))
    return events.decode().splitlines(), np.frombuffer(pcm, '<f8')


def boundary(owner, at, samples):
    events = []
    for stage in ('COMPLETE', 'TX-COMPLETE'):
        events += ask(owner, f'STAGE {at} {stage} 0')[0]
    return events + ask(owner, f'STAGE {at} RX {len(samples)}', samples)[0]


def settle(owner, at):
    events = []
    for stage in ('HOST', 'TIMERS'):
        events += ask(owner, f'STAGE {at} {stage} 0')[0]
    return events + ask(owner, f'BARRIER {at}')[0]


class Test_peer_free_signum(unittest.TestCase):
    def test_dispatch_empty_rx_and_invalid_wire_rx_keep_validation_order(self):
        from signum.staged import PipeOwner
        owner = PipeOwner(None, 'pactor1', 'N0CALL', 'N1CALL', native=Native())
        events, pcm = owner.dispatch('STAGE 0 RX 0')
        self.assertIn('STAGE-ACK 0 RX', events)
        self.assertEqual(pcm.nbytes, 0)
        class Unreadable:
            def read(self, count):
                raise AssertionError('invalid stage must fail before reading PCM')
        with self.assertRaisesRegex(ValueError, 'RX outside consumed interval'):
            owner.request('STAGE 5 RX 5', Unreadable())

    def test_scalar_rx_rounding_matches_original_pcm16(self):
        from types import SimpleNamespace
        from signum.staged import PipeOwner
        from signum.audio import pcm16
        owner = PipeOwner(None, 'pactor1', 'N0CALL', 'N1CALL', native=Native())
        rng = np.random.default_rng(54)
        values = np.r_[rng.uniform(-32768, 32767, 500),
                       [-32768, -32767.5, -.5, 0., .5, 1.5, 2.5, 32766.5, 32767]] / 32768
        for value in values:
            owner.sample = 0
            owner.down = SimpleNamespace(down=lambda bus: np.array([value]))
            owner.receive(np.zeros(5))
            self.assertEqual(owner.last_rx, int(pcm16([value])[0][0]))
        for value in (-2., 2., float('nan'), float('inf')):
            owner.down = SimpleNamespace(down=lambda bus: np.array([value]))
            with self.assertRaises(ValueError):
                owner.receive(np.zeros(5))

    def test_fast_fir_preserves_every_output_and_state_byte(self):
        from scipy.signal import lfilter
        from signum.audio import Convert, RATIO, COEFFICIENTS
        rng = np.random.default_rng(941)
        for direction in ('up', 'down'):
            converter = Convert()
            state = np.zeros(len(COEFFICIENTS) - 1)
            offset = 0
            for count in [1, 5, 2, 3, 24, 120, 480, 384, 1] * 20:
                samples = rng.normal(0, .1, count)
                samples[::3] = -0.
                if direction == 'up':
                    x = np.zeros(count * RATIO)
                    x[::RATIO] = samples
                    wanted, state = lfilter(RATIO * COEFFICIENTS, [1.], x, zi=state)
                    got = converter.up(samples)
                else:
                    full, state = lfilter(COEFFICIENTS, [1.], samples, zi=state)
                    wanted = full[(-offset) % RATIO::RATIO]
                    offset = (offset + count) % RATIO
                    got = converter.down(samples)
                self.assertEqual(got.tobytes(), wanted.tobytes())
                self.assertEqual(converter.state.tobytes(), state.tobytes())

    def test_log_discovery_preserves_growth_replacement_and_new_files(self):
        from throughput_runner import journal_log_bytes
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('A', 'B', '.hidden', 'worker'):
                (root / name).mkdir()
                (root / name / 'adapter.log').write_bytes(b'abc')
            (root / 'A' / '.hidden.log').write_bytes(b'xyz')
            (root / 'ignored.log').write_bytes(b'outside depth')
            (root / 'linked').symlink_to(root / 'A', target_is_directory=True)
            (root / 'B' / 'linked.log').symlink_to(root / 'A' / 'adapter.log')
            for operation in range(4):
                self.assertEqual(journal_log_bytes(root), sum(p.stat().st_size for p in root.glob('*/*.log')))
                if operation == 0:
                    with (root / 'A' / 'adapter.log').open('ab') as log:
                        log.write(b'growth')
                elif operation == 1:
                    (root / 'B' / 'new.log').write_bytes(b'new file')
                elif operation == 2:
                    (root / 'A' / 'adapter.log').unlink()
                    (root / 'A' / 'adapter.log').write_bytes(b'replaced')

    @unittest.skipUnless(shutil.which('git'), 'reference regression needs the starting commit')
    def test_speed_paths_match_starting_commit_protocol_artifacts(self):
        from signum.speed_check import MODULES, REFERENCE, standalone_cell, run, compare
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reference = root / 'baseline'
            for name in MODULES:
                relative = name.replace('.', '/') + '.py'
                result = subprocess.run(['git', 'show', REFERENCE + ':' + relative],
                                        cwd=repo, capture_output=True)
                if result.returncode:
                    self.skipTest('starting commit is unavailable; use speed_check with an extracted reference')
                path = reference / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(result.stdout)
            cell = standalone_cell()
            cell['resolved']['observation_samples'] = 48960
            cell['resolved']['capture_samples'] = 50000
            cell['resolved']['deadlines']['close_seconds'] = .01
            cell['resolved']['workload']['post_close_seconds'] = .01
            for name, source in (('old', reference), ('new', None)):
                row = run(cell, root / name, reference=source, standalone=True)
                self.assertGreater(row['useful_bits'], 0)
            result = compare(root / 'old', root / 'new')
            self.assertTrue(result['identical'], result['failures'])
            path = root / 'new' / 'tx-a.f64le'
            original = path.read_bytes()
            path.write_bytes(b'X' + original[1:])
            self.assertFalse(compare(root / 'old', root / 'new')['identical'])

    def test_plan_cells_compare_timing_past_the_demand_gate(self):
        from signum import speed_check
        runner = SimpleNamespace(demand_defect=lambda *args: ('native-round-demand-unverified', ''))
        runner.observe = lambda cell, directory, tag: dict(defect=runner.demand_defect([], [], 500))
        with patch.object(speed_check, 'implementation', return_value=contextlib.nullcontext(runner)), \
                patch.object(speed_check, 'protocol_observation', return_value={}), \
                tempfile.TemporaryDirectory() as tmp:
            row = speed_check.run({}, Path(tmp) / 'plan')
        self.assertIsNone(row['defect'])

    def test_host_crc_and_binary_reply(self):
        self.assertEqual(crc(b'123456789'), 0x906e)
        payload = bytes(range(256))
        self.assertEqual(response(reply(7, payload)), (4, 7, payload))
        wire = frame(4, False, 1, payload)
        plain = wire[2:].replace(b'\xaa\0', b'\xaa')
        self.assertEqual(plain[:3], bytes((4, 128, 255)))
        self.assertEqual(plain[3:-2], payload)
        with self.assertRaises(ValueError):
            response(reply(7, payload)[:-1] + b'\0')
        with self.assertRaises(ValueError):
            response(b'\xaa\xaa\xaa\x55')

    def test_keying_uses_energy_and_fixed_sample_hang(self):
        from signum.audio import Keying
        k = Keying()
        self.assertFalse(k.tick(500))
        self.assertTrue(k.tick(-501))
        for _ in range(191):
            self.assertTrue(k.tick(0))
        self.assertFalse(k.tick(0))

    def test_conversion_is_partition_independent(self):
        from signum.audio import Convert
        signal = np.random.default_rng(3).normal(size=1000)
        whole = Convert().down(signal)
        split = Convert()
        parts = np.concatenate([split.down(signal[i:i + 17]) for i in range(0, len(signal), 17)])
        np.testing.assert_allclose(parts, whole, rtol=0, atol=2e-15)
        one = Convert().up(signal[:200])
        split = Convert()
        parts = np.concatenate([split.up(signal[i:i + 1]) for i in range(200)])
        np.testing.assert_allclose(parts, one, rtol=0, atol=2e-15)

    def test_native_cadence_and_tx_are_independent_of_bus_splits(self):
        from signum.staged import PipeOwner
        signal = np.random.default_rng(7).normal(0, .01, 480)
        runs = []
        for block in (1, 3, 5):
            native = Native()
            owner = PipeOwner(None, 'pactor1', 'N0CALL', 'N1CALL', native=native)
            boundary(owner, 0, [])
            settle(owner, 0)
            chunks, at = [], 0
            while at < len(signal):
                count = min(block, 5 - at % 5, len(signal) - at)
                chunks.append(ask(owner, f'TX {at} {count}')[1])
                at += count
                boundary(owner, at, signal[at - count:at])
                settle(owner, at)
            self.assertEqual(native.services, [24, 48, 72, 96])
            self.assertEqual(len(native.rx), 97)
            self.assertEqual(native.rx[0], 0)
            runs.append((np.concatenate(chunks), native.rx))
        for pcm, rx in runs[1:]:
            np.testing.assert_array_equal(pcm, runs[0][0])
            self.assertEqual(rx, runs[0][1])

    def test_host_admission_does_not_rewrite_bytes_or_repeat_commands(self):
        from signum.staged import PipeOwner
        native = Native(2)
        owner = PipeOwner(None, 'pactor2', 'N0CALL', 'N1CALL', native=native)
        boundary(owner, 0, [])
        payload = bytes(range(256))
        ask(owner, 'HOST 0 0 SEND ' + payload.hex())
        ask(owner, 'HOST 0 1 BREAKIN')
        settle(owner, 0)
        self.assertEqual([p for _, command, p in native.commands if not command], [payload])
        self.assertEqual(sum(p == b'%I' for _, _, p in native.commands), 1)
        with self.assertRaises(ValueError):
            ask(owner, 'HOST 0 2 OVER')
        with self.assertRaises(ValueError):
            ask(owner, 'TX 0 6')
        self.assertEqual(len(native.rx), 1)

    def test_received_ident_and_greeting_remain_mismatches(self):
        from signum.pair import byte_findings
        for got in (b'1N0CALL\rTEXT', b'GREETING\rTEXT', b'TEXTzz', b'TEXz', b'TEX'):
            result = byte_findings([[50, 'DATA:' + got.hex(), None]], b'TEXT')
            self.assertEqual(result[0]['kind'], 'byte-mismatch')
        self.assertEqual(byte_findings([[50, 'DATA:54455854', None]], b'TEXT'), [])

    def test_eight_cases_include_both_p2_callers(self):
        from signum.pair import CASES
        self.assertEqual(len(CASES), 8)
        for calling in ('signum', 'shrike'):
            self.assertIn(('shrike', 'pactor2', calling), CASES)

    def test_scenario_channels_are_valid_and_impair_only_the_caller(self):
        from signum.pair import channel_specs, SCENARIOS
        for calling in 'AB':
            for scenario in SCENARIOS:
                specs = channel_specs(calling, scenario)
                for direction, spec in specs.items():
                    spec.validate()
                    self.assertFalse(spec.noise_enabled)
                    self.assertEqual(bool(spec.blackouts), scenario == 'speed-down' and direction[0] == calling)
                    self.assertEqual(spec.model, 'awgn/1' if scenario == 'speed-down' else 'identity/1')

    def test_repeat_checks_retained_pcm_and_entire_receipt(self):
        from interop_kit import sha256
        from signum.pair import compare
        with tempfile.TemporaryDirectory() as tmp:
            roots = [Path(tmp) / name for name in ('a', 'b')]
            for root in roots:
                root.mkdir()
                (root / 'trace.json').write_text('{}')
                (root / 'A.f64le').write_bytes(bytes(8))
                receipt = dict(infrastructure_status='ok', findings=['expected'],
                               pcm_sha256={'A.f64le': sha256(root / 'A.f64le')},
                               trace_sha256=sha256(root / 'trace.json'))
                (root / 'receipt.json').write_text(json.dumps(receipt))
            self.assertTrue(compare(*roots)['identical'])
            (roots[1] / 'A.f64le').write_bytes(b'x' * 8)
            self.assertFalse(compare(*roots)['identical'])

    def test_hf_waits_until_fragment_end_even_with_five_sample_intervals(self):
        from hf.staged import PipeOwner
        class Kernel:
            def __init__(self):
                self.events, self.steps = [], []
                self.ahead = False, None, np.zeros(64, dtype=np.int16)
            def step(self, pcm):
                self.steps.append(pcm.copy())
            def __getattr__(self, name):
                return lambda *args, **kwargs: None
        kernel = Kernel()
        owner = PipeOwner(None, 'N0CALL', 'N1CALL', kernel=kernel)
        for i in range(76):
            owner.receive(np.zeros(5))
        self.assertEqual(owner.sample, 380)
        self.assertEqual(len(kernel.steps), 0)
        owner.receive(np.zeros(4))
        self.assertEqual(len(kernel.steps), 1)
        self.assertEqual(len(kernel.steps[0]), 64)

    def test_pins_and_standard_hf_selection(self):
        from signum.build import PIN, TAG
        from signum.paths import SHRIKE_PIN
        self.assertEqual((TAG, PIN), ('v2.1.0', '6a6f4fa77df1bcacc52806b36e48c52b9058c802'))
        self.assertEqual(SHRIKE_PIN, 'v0.10.3')
        from unittest.mock import patch
        from signum.cli import main
        from hf import paths as hf_paths
        from signum import hf_peer
        with patch('hf.paths.setup') as setup, patch('interop_kit.lower_priority'):
            self.assertEqual(main(['setup-hf', '/source']), 0)
        setup.assert_called_once_with(Path('/source'))
        with patch('hf.paths.validate') as validate, patch('hf.paths.selection', return_value={'build': 'shared'}):
            desc = hf_peer.descriptor()
            validate.assert_called_once_with()
            self.assertEqual(desc, hf_paths.descriptor(protocol='pactor1', surface='core-session'))
        self.assertEqual(desc['worker']['argv'][2], str(hf_paths.BINARY))
        self.assertEqual(desc['receipt_path'], str(hf_paths.RECEIPT))
        with patch('hf.paths.validate', side_effect=RuntimeError('stale hf build')):
            with self.assertRaisesRegex(RuntimeError, 'stale hf build'):
                hf_peer.descriptor()

    def test_missing_setup_is_infrastructure_evidence(self):
        from unittest.mock import patch
        from signum.pair import session, compare
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / name for name in ('a', 'b')]
            with patch('signum.paths.descriptor', side_effect=RuntimeError('setup absent')):
                receipts = [session(p, protocol='pactor2') for p in paths]
            for receipt in receipts:
                self.assertEqual(receipt['outcome'], 'infrastructure-error')
                self.assertEqual(receipt['findings'][0]['kind'], 'adapter-or-prerequisite-failure')
            self.assertFalse(compare(*paths)['identical'])

    @unittest.skipUnless(importlib.util.find_spec('greenlet'), 'install the signum extra for emission-boundary checks')
    def test_emission_starts_zero_argument_call_and_forwards_arguments(self):
        from signum.emission import Emissions
        def then(*args):
            self.fail('an immediate return must not suspend')
        emissions = Emissions(object, then)
        self.assertEqual(emissions.run(lambda: 7), 7)
        self.assertFalse(emissions.tasks)
        self.assertEqual(emissions.run(lambda a, *, b: a + b, 3, b=4), 7)
        self.assertFalse(emissions.tasks)
        with self.assertRaisesRegex(ValueError, 'startup failure'):
            emissions.run(lambda: (_ for _ in ()).throw(ValueError('startup failure')))
        self.assertFalse(emissions.tasks)

    @unittest.skipUnless(importlib.util.find_spec('greenlet'), 'install the signum extra for emission-boundary checks')
    def test_synchronous_emission_resumes_after_completion_and_propagates_failure(self):
        from signum.emission import Emissions
        class Completion:
            def __init__(self):
                self.callbacks = []
            def resolve(self, value=None, error=None):
                for callback, failed in self.callbacks:
                    (failed(error) if error else callback(value))
        def then(value, callback, failed):
            value.callbacks.append((callback, failed))
            return value
        emissions = Emissions(Completion, then)
        completion, seen = Completion(), []
        def native():
            seen.append('before')
            value = emissions.wait(completion)
            seen.append(('after', value))
            return 7
        emissions.run(native)
        self.assertEqual(seen, ['before'])
        completion.resolve('sent')
        self.assertEqual(seen, ['before', ('after', 'sent')])
        self.assertFalse(emissions.tasks)
        completion, seen = Completion(), []
        emissions.run(native)
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            completion.resolve(error=RuntimeError('cancelled'))
        self.assertEqual(seen, ['before'])
        self.assertFalse(emissions.tasks)


class Test_signum_throughput(unittest.TestCase):
    def setUp(self):
        from importlib import import_module
        from unittest.mock import patch
        loader = patch('sweep_backends.load_kit', side_effect=lambda name: import_module(name + '.paths'))
        loader.start()
        self.addCleanup(loader.stop)

    def descriptor(self, protocol):
        from unittest.mock import patch
        from signum.paths import descriptor
        with patch('signum.paths.validate'), patch('signum.paths.read_receipt', return_value={'build': 'fixture'}):
            return descriptor(protocol)

    def test_capability_and_common_endpoint(self):
        from sweep_backends import saturation_capability
        from throughput_runner import endpoint_class
        from signum.endpoint import Endpoint
        from throughput_plan import profile
        from throughput_workload import HIGH, CHUNK
        for protocol in ('pactor1', 'pactor2', 'pactor3'):
            desc = self.descriptor(protocol)
            cap = saturation_capability(protocol, 'signum', desc)
            self.assertEqual(cap['status'], 'ready')
            self.assertEqual(cap['semantics'], 'aggregate-host-pending-excludes-arq/1')
            self.assertGreaterEqual(cap['native_storage_bound'], HIGH)
            self.assertIs(endpoint_class(desc), Endpoint)
            self.assertEqual(desc['worker']['host_quantum'], 120)
            self.assertEqual(desc['surface'], 'jhost4-sample-seam')
        self.assertEqual((HIGH, CHUNK, profile('smoke')['feeder']), (16384, 256, 'saturation-feeder/2'))

    def test_settings_and_admission_bindings_separate_modes_and_builds(self):
        from signum.paths import setting
        from throughput_admission import binding, occupied_class, occupied_bandwidth
        settings = [setting(p, t) for p in ('pactor1', 'pactor2', 'pactor3') for t in (0, 4)]
        self.assertEqual(len({s['identity'] for s in settings}), 6)
        for protocol, width in (('pactor1', 500), ('pactor2', 500), ('pactor3', 2400)):
            desc = self.descriptor(protocol)
            self.assertEqual(desc['bandwidths_hz'], [width])
            self.assertEqual(desc['setting']['level'], int(protocol[-1]))
            self.assertEqual(desc['setting']['compression'], 'OFF')
            self.assertEqual(binding(desc, width, [])['setting_identity'], setting(protocol)['identity'])
            self.assertEqual(occupied_class(protocol, width, occupied_bandwidth([None, None])),
                             3000 if width == 2400 else 500)
        self.assertNotEqual(binding(self.descriptor('pactor1'), 500, []),
                            binding(self.descriptor('pactor2'), 500, []))
        with self.assertRaises(ValueError): setting('pactor4')
        with self.assertRaises(ValueError): setting('pactor1', 2)

    def test_platform_gate_precedes_setup_and_cached_build_validation(self):
        from unittest.mock import patch
        from signum.build import require_platform, build
        from signum.paths import setup, validate
        for system, machine in (('Darwin', 'arm64'), ('Linux', 'x86_64')):
            with patch('signum.build.platform.system', return_value=system), \
                 patch('signum.build.platform.machine', return_value=machine):
                for action in (require_platform, validate, lambda: setup('/unused'),
                               lambda: build('/unused', '/unused', 4)):
                    with self.assertRaisesRegex(RuntimeError, 'Linux ARM64'): action()
        for machine in ('aarch64', 'arm64'):
            with patch('signum.build.platform.system', return_value='Linux'), \
                 patch('signum.build.platform.machine', return_value=machine):
                require_platform()

    def test_missing_setup_and_unsupported_surface_are_not_silently_substituted(self):
        from unittest.mock import patch
        from sweep_backends import resolve
        with patch('signum.paths.validate', side_effect=RuntimeError('setup absent')):
            with self.assertRaisesRegex(RuntimeError, 'setup absent'):
                resolve('pactor1', 'signum', 'adapter-default')
        with self.assertRaises(ValueError): resolve('pactor2', 'signum', 'core-session')
        with self.assertRaises(ValueError): resolve('pactor1', 'signum', 'adapter-default', '/foreign.json')

    def test_three_self_pairs_select_one_identity_control_each(self):
        from argparse import Namespace
        from unittest.mock import patch
        from throughput import selections
        from throughput_plan import build_plans
        args = Namespace(setting=[], selection=None, pair=[f'{p}:signum:signum' for p in
                         ('pactor1', 'pactor2', 'pactor3')], bandwidth=[], plan='throughput-hf/1')
        selected = selections(args)
        self.assertEqual([s['bandwidths_hz'] for s in selected], [[500], [500], [2400]])
        with patch('signum.paths.validate'), patch('signum.paths.read_receipt', return_value={'build': 'fixture'}):
            bundle = build_plans('throughput-hf/1', selected, disk_budget=2_000_000_000,
                                 root_seed='0' * 32, full=True, smoke=True, smoke_cells=3)
        cells = [c for p in bundle['plans'] for c in p['cells']]
        self.assertEqual(len(cells), 3)
        self.assertEqual({c['protocol'] for c in cells}, {'pactor1', 'pactor2', 'pactor3'})
        self.assertEqual(len({c['resolved']['setting_identity'] for c in cells}), 3)
        for cell in cells:
            self.assertTrue(cell['self_control'])
            self.assertEqual(cell['capability']['status'], 'ready')
            self.assertEqual(cell['channel']['model'], 'identity/1')
            self.assertEqual(cell['resolved']['directions'], ['A->B'])
            self.assertTrue(cell['resolved']['comparison']['blocked_reasons'])
        self.assertFalse(bundle['eligible_groups'])

    def test_existing_pactor_cross_pairs_remain_available_without_p2_substitution(self):
        from unittest.mock import patch
        from interop_sweep import expand
        from sweep_backends import resolve
        with patch('signum.paths.validate'), patch('signum.paths.read_receipt', return_value={}), \
             patch('hf.paths.validate'), patch('hf.paths.selection', return_value={}), \
             patch('shrike.paths.validate'), patch('shrike.paths.selection', return_value={}):
            for protocol, peer, width in (('pactor1', 'hf', 500), ('pactor1', 'shrike', 500),
                                          ('pactor3', 'shrike', 2400)):
                plan = expand(dict(schema='hfinterop.sweep/1', protocol=protocol,
                    stations=['signum', peer], pairs=[['signum', peer]], callers=['A'],
                    bandwidths_hz=[width], bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                    root_seed_hex='0' * 32, realization_group='fixture', disk_budget_bytes=2_000_000_000,
                    channel=dict(conditions=[dict(model='identity/1', noise_enabled=False)])), operation='throughput')
                cell, = plan['cells']
                self.assertEqual(cell['capability']['status'], 'ready')
                self.assertFalse(cell['self_control'])
            for peer in ('hf', 'shrike'):
                self.assertEqual(resolve('pactor2', peer, 'adapter-default')['status'], 'not-applicable')

    def test_p2_admission_cli_accepts_measured_fixture_manifest(self):
        from unittest.mock import patch
        from throughput_admission import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / 'manifest.json'
            manifest.write_text(json.dumps(dict(modes=[], fixtures=[], feeder={}, controls_mapping={})))
            with patch('sweep_backends.resolve', return_value=self.descriptor('pactor2')):
                with patch('builtins.print'):
                    self.assertEqual(main(['--protocol', 'pactor2', '--kit', 'signum', '--bandwidth', '500',
                                           '--manifest', str(manifest), '--out', str(root / 'admission.json')]), 2)
            receipt = json.loads((root / 'admission.json').read_text())
            self.assertEqual(receipt['binding']['setting_identity'], self.descriptor('pactor2')['setting_identity'])

    @unittest.skipUnless(shutil.which('c++'), 'C++ compiler needed for the standalone queue observer')
    def test_original_byte_queue_without_native_build(self):
        code = r'''#include <cassert>
#include "signum/flow.hpp"
int main() {
    signum_bench::Queue q;
    q.accept("\x1c\x7e" "AB", true, 3, 0);
    q.frame(1);
    assert(q.pending() == 2 && q.arq() == 1 && q.accepted() == 3);
    q.frame(0);
    assert(q.arq() == 1);
    q.sync("\x7e" "AB", "", 0, true);
    assert(q.arq() == 1);
    q.sync("AB", "", 0, true);
    assert(q.arq() == 0 && q.pending() == 2);
    q.sync("\x1c" "Xpeer AB", "", 0, true);
    assert(q.pending() == 2);
    q.frame(8);
    assert(q.arq() == 1 && q.pending() == 1);
    q.sync("B", "", 0, true);
    assert(q.arq() == 0 && q.pending() == 1);
    q.sync("", "", 0, true);
    q.accept("X", false, 3, 2);
    assert(q.pending() == 3);
    q.sync("X\x1d" "X\x62", "\x1d" "X\x62", 0, false);
    q.frame(2);
    assert(q.arq() == 3 && q.pending() == 0);
    q.sync("X\x62", "", 0, false);
    q.frame(0);
    assert(q.arq() == 2);
    q.sync("", "", 0, false);
    q.accept("\x1d\x1c\x64", false, 4, 0);
    assert(q.pending() == 4);
    q.sync("", "", 0, false);
    q.accept("", false, 4, 4);
    q.sync(std::string(4, char(0x1d)), std::string(4, char(0x1d)), 0, false);
    assert(q.pending() == 4);
    q.frame(2);
    assert(q.arq() == 2);
    bool failed = false;
    try { q.sync("invalid", "", 0, false); }
    catch (const std::runtime_error &) { failed = true; }
    assert(failed);
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'queue.cpp'
            binary = Path(tmp) / 'queue-check'
            source.write_text(code)
            root = Path(__file__).resolve().parents[1]
            subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(root),
                            str(source), '-o', str(binary)], check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)

    @unittest.skipUnless(shutil.which('c++'), 'C++ compiler needed for the standalone record observer')
    def test_gqtor_records_release_originals_only_when_fully_acknowledged(self):
        code = r'''#include <cassert>
#include "signum/flow.hpp"
int main() {
    signum_bench::Queue q;
    q.accept("ABCD", false, 4, 0);
    signum_bench::Records r;
    assert(r.packed(4) == 4);
    r.pack(4, 10, q.take());
    assert(q.bytes().empty());
    r.retire(10, 10, 0);
    assert(r.pending() == 4 && r.arq() == 0);
    r.retire(10, 10, 6);
    assert(r.pending() == 0 && r.arq() == 4);
    r.pack(7, 15, 3);
    r.retire(15, 6, 1);
    assert(r.arq() == 4 && r.pending() == 3);
    r.retire(15, 5, 0);
    assert(r.arq() == 0 && r.pending() == 3);
    bool failed = false;
    try { r.retire(15, 6, 0); } catch (const std::runtime_error &) { failed = true; }
    assert(failed);
    r.restart(0, 0);
    assert(r.pending() == 0 && r.packed(5) == 5);
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'records.cpp'
            binary = Path(tmp) / 'records-check'
            source.write_text(code)
            root = Path(__file__).resolve().parents[1]
            subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(root),
                            str(source), '-o', str(binary)], check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)

    @unittest.skipUnless(shutil.which('c++'), 'C++ compiler needed for the standalone flow observer')
    def test_gqtor_upgrade_keeps_carried_originals_through_an_immediate_pack(self):
        # Only the station fields the observer reads; the native build links the real P2Station.
        station = r'''#pragma once
#include <cstdint>
#include <future>
#include <memory>
#include <string>
#include <vector>
namespace fmodem {
// Holds a trailing run of 'A' as Signum's encoder holds an unfinished run.
namespace text { struct RleCompressor {
    int count = 0;
    std::string feed(std::string s) { while (!s.empty() && s.back() == 'A') { s.pop_back(); ++count; } return s; }
    std::string flush() { std::string run(size_t(count), 'A'); count = 0; return run; }
}; }
struct P1Station {
    struct Seg { std::string bits; };
    struct Burst { std::vector<Seg> segs; };
    std::string txq_; uint64_t pending_data_ = 0; std::vector<Burst> bursts_;
    static std::string escape(const std::string &s) { return s; }
};
struct Stream { uint64_t in = 0, out = 0; uint64_t plain_in() const { return in; } uint64_t wire_out() const { return out; } };
struct Render { std::vector<float> audio, sy; std::future<void> fut; bool prog = false; };
struct P2Station {
    enum { ST_P1, ST_P3 } state_ = ST_P3;
    std::unique_ptr<P1Station> p1_;
    struct { std::string p3_greeting; } cfg_;
    std::string txq_, pending_data_, bk_tx_, greet_txt_, gqtor_plain_, gqtor_tx_pending_;
    text::RleCompressor rle_tx_;
    size_t greet_q_ = 0, p3_greet_off_ = 0, greet_used_ = 0, pending_used_ = 0, gqtor_sent_ = 0;
    bool gqtor_active_ = false;
    Stream gqtor_stx_;
    std::vector<Render> tx_;
    std::vector<int> premod_;
    size_t tx_unacked() const { return gqtor_active_ ? gqtor_sent_ : pending_used_; }
    size_t gqtor_framed() const { return gqtor_sent_; }
};
}
'''
        code = r'''#include <cassert>
#include <stdexcept>
#include "signum/native_flow.hpp"
using fmodem::P2Station;
static P2Station p3(signum_bench::Flow &flow, size_t in_flight, const std::string &text = "HELLOWORLD")
{
    P2Station s;
    fmodem::text::RleCompressor encoder;
    s.txq_ = encoder.feed(text);
    s.rle_tx_ = encoder;
    flow.accept(s, text, {});
    s.pending_used_ = in_flight;
    flow.observe(s);
    return s;
}
static void upgrade(P2Station &s, const std::string &carried)
{
    s.txq_.clear(); s.pending_used_ = 0; s.rle_tx_ = {}; s.gqtor_active_ = true; s.gqtor_plain_ = carried;
}
static bool has(const std::string &json, const std::string &field) { return json.find(field) != std::string::npos; }
static bool throws(signum_bench::Flow &flow, const P2Station &s)
{
    try { flow.observe(s); } catch (const std::runtime_error &) { return true; }
    return false;
}
int main() {
    {
        signum_bench::Flow flow;
        auto s = p3(flow, 5);
        assert(has(flow.json(s), "\"host_pending\":5,\"native_arq\":5,"));
        // The peer's S acknowledges HELLO; WORLD moves to GQTor, which packs and sends it in the same tick.
        upgrade(s, "");
        s.gqtor_stx_ = {5, 9}; s.gqtor_tx_pending_ = std::string(9, 'z'); s.gqtor_sent_ = 9;
        flow.observe(s);
        assert(has(flow.json(s), "\"host_pending\":0,\"native_arq\":5,"));
        s.gqtor_tx_pending_.clear(); s.gqtor_sent_ = 0;
        flow.observe(s);
        assert(has(flow.json(s), "\"host_pending\":0,\"native_arq\":0,"));
    }
    {
        signum_bench::Flow flow;
        auto s = p3(flow, 5);
        upgrade(s, "WORLD");
        flow.observe(s);
        assert(has(flow.json(s), "\"host_pending\":5,\"native_arq\":0,"));
        // Host text typed after the upgrade joins GQTor's queue behind the carried bytes, and both pack together.
        s.gqtor_plain_ += "MORE";
        flow.accept(s, "MORE", {});
        assert(has(flow.json(s), "\"host_pending\":9,\"native_arq\":0,"));
        s.gqtor_plain_.clear(); s.gqtor_stx_ = {9, 14}; s.gqtor_tx_pending_ = std::string(14, 'z'); s.gqtor_sent_ = 14;
        flow.observe(s);
        assert(has(flow.json(s), "\"host_pending\":0,\"native_arq\":9,"));
    }
    {
        signum_bench::Flow flow;
        auto s = p3(flow, 5, "HELLOWORLDAAA");
        assert(has(flow.json(s), "\"host_pending\":8,\"native_arq\":5,"));
        upgrade(s, "WORLDAAA");
        flow.observe(s);
        assert(has(flow.json(s), "\"host_pending\":8,\"native_arq\":0,"));
    }
    {
        signum_bench::Flow flow;
        auto s = p3(flow, 5);
        // P3 system text carries no host originals.
        s.txq_ = "HELLO\x1cXab WORLD";
        flow.observe(s);
        upgrade(s, "\x1cXab WORLD");
        flow.observe(s);
        assert(has(flow.json(s), "\"host_pending\":5,\"native_arq\":0,"));
    }
    {
        signum_bench::Flow flow;
        auto s = p3(flow, 5);
        upgrade(s, "");
        s.gqtor_stx_ = {3, 6};
        assert(throws(flow, s));
    }
    {
        signum_bench::Flow flow;
        auto s = p3(flow, 5);
        upgrade(s, "WORLD");
        s.gqtor_active_ = false;
        assert(throws(flow, s));
    }
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'signum').mkdir()
            (Path(tmp) / 'signum' / 'p2_station.hpp').write_text(station)
            source = Path(tmp) / 'flow.cpp'
            binary = Path(tmp) / 'flow-check'
            source.write_text(code)
            root = Path(__file__).resolve().parents[1]
            subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', tmp, '-I', str(root),
                            str(source), '-o', str(binary)], check=True, capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, text=True)

    def test_gqtor_owner_reports_the_native_link_mode_before_the_first_gqtor_burst_lands(self):
        from unittest.mock import patch
        from shrike.endpoint import Endpoint
        from signum.staged import PipeOwner
        from sweep_runner import ProcessEndpoint

        class Upgrade(Native):
            gqtor = False

            def request(self, text):
                if text == 'S':
                    # The panel lamp still shows P3 when the station engages GQTor.
                    return dict(super().request(text), state=2, level=3, gqtor=self.gqtor, lamp=dict(gqtor=0))
                return super().request(text)
        native = Upgrade(level=4)
        owner = PipeOwner(None, 'gqtor', 'N0CALL', 'N1CALL', native=native)
        self.assertEqual([c[2] for c in native.commands], [b'MOde 0', b'LIsten 0', b'GQTor 1'])
        native.rx = [0] * 24
        endpoint = Endpoint.__new__(Endpoint)
        endpoint.pactor_state, endpoint.delivered_levels, endpoint.link_spans = {}, set(), []
        events = []
        for gqtor, data in ((False, b'P3'), (True, b'LAST')):
            native.gqtor = gqtor
            native.queue.append((7, data))
            owner.service()
            events.append(owner.events)
            owner.events = []
        for at, batch in zip((24, 48), events):
            endpoint.now = at
            with patch.object(ProcessEndpoint, 'request', lambda self, *a, **k: setattr(self, 'response_events', batch)):
                endpoint.request('STAGE')
        self.assertEqual(endpoint.link_spans, [dict(sample=24, mode='PACTOR-3', bytes=2), dict(sample=48, mode='GQTor', bytes=4)])
        with self.assertRaisesRegex(ValueError, 'readback'):
            PipeOwner(None, 'gqtor', 'N0CALL', 'N1CALL', native=Native(level=3))

    def test_gqtor_owner_refuses_a_remembered_gqtor_peer(self):
        from unittest.mock import patch
        from signum.staged import PipeOwner
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SIGNUM_KEY_DIR=tmp):
            (Path(tmp) / 'gqtor-peers').write_text('N1CALL\n')
            with self.assertRaisesRegex(ValueError, 'direct GQTor call'):
                PipeOwner(None, 'gqtor', 'N0CALL', 'N1CALL', native=Native(level=4))
            PipeOwner(None, 'pactor3', 'N0CALL', 'N1CALL', native=Native(level=3))

    def test_demand_inventory_cannot_claim_missing_rounds_or_hide_excess_demand(self):
        from signum.fixtures import assess, expected_rows
        from throughput_demand import defect
        fields = ('mode', 'speed', 'long', 'turn', 'pattern', 'available')
        rows = [dict(zip(fields, key), flow=dict(native_arq=min(20000, key[-1]), admitted=key[-1]))
                for key in expected_rows(3)]
        capture = dict(schema='hfinterop.signum-round-demand/1', rows=rows)
        facts = assess(capture, 'pactor3')
        self.assertEqual(facts, dict(maximum_bytes=20000, high_matches_reference=False))
        self.assertEqual(defect([dict(feeder=dict(native_round_demand=facts))] * 2)[0], 'host-queue-demand-exceeded')
        with self.assertRaisesRegex(ValueError, 'inventory'):
            assess(capture | dict(rows=rows[:-1]), 'pactor3')

    def test_short_watchdog_is_scoped_to_signum_cells(self):
        from unittest.mock import patch
        from throughput_plan import build_plans, profile
        from hf.paths import descriptor as hf_descriptor
        desc = self.descriptor('pactor1')
        with patch('hf.paths.validate'), patch('hf.paths.selection', return_value={}):
            other = hf_descriptor()
        selections = [dict(protocol='pactor1', stations=['signum', 'hf'],
                           pairs=[['signum', 'signum'], ['signum', 'hf'], ['hf', 'hf']],
                           bandwidths_hz=[500])]
        with patch('sweep_backends.resolve', side_effect=lambda protocol, kit, *a, **kw:
                   desc if kit == 'signum' else other):
            bundle = build_plans('throughput-hf/1', selections, disk_budget=2_000_000_000,
                                 root_seed='0' * 32, full=True, smoke=True, smoke_cells=3)
        cells = [c for p in bundle['plans'] for c in p['cells']]
        self.assertEqual([c['resolved']['deadlines']['wall_seconds'] for c in cells], [18000, 18000, 180])
        for cell in cells:
            self.assertEqual(cell['resolved']['workload'], profile('smoke'))
            self.assertEqual(cell['resolved']['observation_samples'], 5760000)
            self.assertEqual(cell['resolved']['deadlines']['connect_seconds'], 30)
            self.assertEqual(cell['resolved']['deadlines']['cleanup_seconds'], 10)
        self.assertEqual(desc['worker']['environment'],
                         dict(SIGNUM_COMPUTE_THREADS='0', SIGNUM_WORKER_PRIO='0'))
        unavailable = build_plans('throughput-hf/1', [dict(protocol='pactor3', stations=['hf'],
            pairs=[['hf', 'hf']], bandwidths_hz=[2400])], disk_budget=1_000_000_000,
            root_seed='0' * 32, full=True, smoke=True, smoke_cells=1)['plans'][0]['cells'][0]
        self.assertEqual(unavailable['capability']['status'], 'not-applicable')
        self.assertEqual(unavailable['resolved']['deadlines']['wall_seconds'], 180)


    def test_common_pipe_transport_and_native_bridge_keep_bounded_framing(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from sweep_runner import ProcessEndpoint
        from signum.endpoint import Bridge
        endpoint = ProcessEndpoint.__new__(ProcessEndpoint)
        endpoint.timeout = 30
        events = b'STAGE-ACK 5 RX\n'
        pcm = np.asarray([.25], '<f8').tobytes()
        endpoint.process = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
            struct.pack('<I', len(events)) + events + pcm))
        deadlines = []
        def read(stream, count, deadline):
            deadlines.append(deadline)
            return stream.read(count)
        def write(stream, data, deadline):
            deadlines.append(deadline)
            stream.write(data)
        with patch('sweep_runner.time.monotonic', return_value=10), \
             patch('sweep_runner.read_exact', side_effect=read), patch('sweep_runner.write_all', side_effect=write):
            lines, got = endpoint.exchange('TX 5 1', None, 1)
        self.assertEqual(lines, ['STAGE-ACK 5 RX'])
        self.assertEqual(got, pcm)
        self.assertEqual(endpoint.process.stdin.getvalue(), b'TX 5 1\n')
        self.assertEqual(set(deadlines), {40})
        endpoint.process = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
            struct.pack('<I', 10) + b'{"tx":123}'))
        with patch('signum.endpoint.time.monotonic', return_value=10), \
             patch('signum.endpoint.read_exact', side_effect=read), patch('signum.endpoint.write_all', side_effect=write):
            self.assertEqual(Bridge(endpoint).request('T 0'), dict(tx=123))
        self.assertEqual(endpoint.process.stdin.getvalue(), b'T 0\n')
        self.assertEqual(set(deadlines), {40})

    def test_compact_journal_keeps_all_flow_changes_and_native_events(self):
        from signum.endpoint import Journal
        rows = []
        journal = Journal(rows.append)
        journal.event(dict(event='FLOWJSON {}', sample=0))
        journal.event(dict(event='ADMISSIONS []', sample=0))
        flow = dict(event='FLOW-OBSERVATION', host_pending=16384, native_arq=256,
                    native_free=48896, admitted=16640, encoded_storage=8192)
        journal.flow(flow | dict(sample=0))
        for at in range(5, 120, 5): journal.flow(flow | dict(sample=at))
        journal.event(dict(event='DATA:00ff', sample=120))
        journal.flow(flow | dict(sample=120, native_arq=128))
        journal.flow(dict(event='NATIVE-ADMISSION', sample=120, bytes=256, sequence=1, offset=0))
        journal.event(dict(event='HOST-ACK 120 1', sample=120))
        journal.flow(flow | dict(sample=125, native_arq=128))
        journal.flush()
        self.assertEqual([r['event'] for r in rows], ['FLOW-OBSERVATION', 'FLOW-UNCHANGED',
            'DATA:00ff', 'FLOW-OBSERVATION', 'NATIVE-ADMISSION', 'HOST-ACK 120 1', 'FLOW-UNCHANGED'])
        self.assertEqual(rows[1], dict(event='FLOW-UNCHANGED', first_sample=5, last_sample=115, sample=120, observations=23))
        self.assertEqual(rows[-1]['observations'], 1)

    def test_local_owner_matches_pipe_transport_pcm_events_and_deferred_admission(self):
        from unittest.mock import patch
        from signum.endpoint import Endpoint as LocalEndpoint, Journal
        from shrike.endpoint import Endpoint as PipeEndpoint
        from signum.staged import PipeOwner
        from sweep_runner import ProcessEndpoint
        class FlowNative(Native):
            def __init__(self):
                super().__init__()
                self.admitted = 0
                self.queue = [(3, b'*** CONNECTED to N1CALL'), (7, b'GREETING\r\x00\xff')]
            def request(self, text):
                if text == 'F':
                    return dict(host_pending=self.admitted, native_arq=0, admitted=self.admitted,
                                native_free=65536-self.admitted, encoded_storage=self.admitted)
                count = len(self.commands)
                result = super().request(text)
                if len(self.commands) > count and not self.commands[-1][1]:
                    self.admitted += len(self.commands[-1][2])
                return result
        results = []
        for cls in (LocalEndpoint, PipeEndpoint):
            native = FlowNative()
            owner = PipeOwner(None, 'pactor1', 'N0CALL', 'N1CALL', native=native)
            endpoint = cls.__new__(cls)
            endpoint.owner = owner
            endpoint.now = endpoint.sequence = endpoint.host_sequence = 0
            endpoint.response_events = []
            endpoint.got = bytearray()
            endpoint.connected_sample = endpoint.disconnected_sample = endpoint.connected_report = None
            endpoint.negotiated_bandwidth = endpoint.terminal_type = endpoint.first_delivery_sample = None
            endpoint.host_pipe = False
            endpoint.side, endpoint.call, endpoint.remote = 'A', 'N0CALL', 'N1CALL'
            endpoint.cell = dict(caller='A', bandwidth_hz=500, resolved=dict(workload={}))
            endpoint.descriptor = self.descriptor('pactor1')
            endpoint.pactor_state, endpoint.delivered_levels, endpoint.link_spans, endpoint.pending_admissions = {}, set(), [], []
            rows = []
            endpoint.emit = Journal(rows.append).event
            def wire(command, samples, reply_samples):
                events, pcm = owner.request(command, io.BytesIO(
                    b'' if samples is None else np.asarray(samples, '<f8').tobytes()))
                framed = io.BytesIO(struct.pack('<I', len(events)) + events + pcm)
                size, = struct.unpack('<I', framed.read(4))
                return framed.read(size).decode().splitlines(), framed.read(reply_samples * 8)
            if cls is PipeEndpoint: endpoint.exchange = wire
            pcm, admissions = [], []
            with patch.object(ProcessEndpoint, 'exchange', side_effect=AssertionError('outer worker pipe used')):
                for at in range(0, 241, 5):
                    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                        endpoint.stage(stage, at, np.zeros(5 if at else 0) if stage == 'RX' else None)
                    if at == 0: endpoint.command('CONNECT', 0)
                    endpoint.snapshot(at)
                    if at == 5:
                        offer = endpoint.offer(bytes(range(256)), 0, at)
                        self.assertTrue(offer['reserved'])
                        self.assertEqual(endpoint.snapshot(at)['host_reserved'], 256)
                    for stage in ('HOST', 'TIMERS'): endpoint.stage(stage, at)
                    endpoint.barrier(at)
                    admissions += endpoint.drain_admissions(at)
                    if at < 240: pcm.extend(endpoint.pull_tx(5, at))
            self.assertEqual(admissions, [dict(sample=120, sequence=1, bytes=256)])
            self.assertEqual(endpoint.got, b'GREETING\r\x00\xff')
            self.assertEqual(native.services, [24, 48])
            results.append((pcm, rows, native.rx, native.commands))
        self.assertEqual(results[0], results[1])

    def test_native_acknowledgement_without_admission_fails(self):
        from signum.staged import PipeOwner
        class Unadmitted(Native):
            def request(self, text):
                if text == 'F':
                    return dict(host_pending=0, native_arq=0, native_free=65536,
                                admitted=0, encoded_storage=0)
                return super().request(text)
        owner = PipeOwner(None, 'pactor1', 'N0CALL', 'N1CALL', native=Unadmitted())
        boundary(owner, 0, [])
        ask(owner, 'FLOWJSON 0')
        with self.assertRaisesRegex(ValueError, 'admission differs'):
            ask(owner, 'HOST 0 0 SEND 00ff')
        self.assertEqual([p for _, cmd, p in owner.native.commands if not cmd], [b'\x00\xff'])

    def test_flow_reservations_and_every_host_refill_use_shared_feeder(self):
        from signum.staged import PipeOwner
        from throughput_workload import Feeder, Payload, HIGH
        class FlowNative(Native):
            def __init__(self):
                super().__init__()
                self.pending = self.admitted = 0
            def request(self, text):
                if text == 'F':
                    return dict(host_pending=self.pending, native_arq=0, native_free=65536-self.pending,
                                admitted=self.admitted, encoded_storage=self.pending)
                before = len(self.commands)
                result = super().request(text)
                if len(self.commands) > before and not self.commands[-1][1]:
                    self.pending += len(self.commands[-1][2])
                    self.admitted += len(self.commands[-1][2])
                return result
        native = FlowNative()
        owner = PipeOwner(None, 'pactor1', 'N0CALL', 'N1CALL', native=native)
        boundary(owner, 0, [])
        class Endpoint:
            def __init__(self): self.sequence = 0
            def snapshot(self, at): return owner.flow()
            def offer(self, blob, offset, at):
                before = native.admitted
                ask(owner, f'HOST {at} {self.sequence} SEND {blob.hex()}')
                self.sequence += 1
                return dict(accepted=native.admitted-before, host_ack_sample=at, admission_sample=at)
        feeder = Feeder(Payload('A', 100000), Endpoint(), lambda row: None, native_bound=65536)
        feeder.stage(0, deadline=1000)
        self.assertEqual(native.pending, HIGH)
        self.assertEqual(b''.join(p for _, cmd, p in native.commands if not cmd), Payload('A', 100000).read(0, HIGH))
        native.pending -= 257
        feeder.stage(0, deadline=1000)
        self.assertEqual(native.pending, HIGH)
        self.assertEqual(feeder.offered, HIGH + 257)
        self.assertEqual(len(native.commands[-1][2]), 1)
        settle(owner, 0)
        ask(owner, 'TX 0 5')
        boundary(owner, 5, np.zeros(5))
        ask(owner, f'HOST 5 {owner.sequence} SEND 010203')
        self.assertEqual(owner.flow()['host_reserved'], 3)
        self.assertEqual(owner.flow()['host_pending'], HIGH + 3)
        self.assertEqual(owner.flow()['native_free'], 65536 - HIGH - 3)
        with self.assertRaisesRegex(ValueError, 'stale'):
            ask(owner, 'FLOWJSON 0')


@unittest.skipUnless(os.environ.get('HFINTEROP_SIGNUM_NATIVE') == '1',
                     'operator-only checks require the pinned Linux builds')
class Test_native_signum(unittest.TestCase):
    def test_compiled_bridge_settings_and_fifo_periods(self):
        from signum.paths import binary, validate
        from signum.staged import Native as Bridge, PipeOwner
        for threads in (4, 0):
            validate(threads)
            for level in (1, 2, 3):
                native = Bridge(str(binary(threads)), 'N0CALL', level)
                try:
                    owner = PipeOwner(None, f'pactor{level}', 'N0CALL', 'N1CALL', native=native)
                    boundary(owner, 0, [])
                    settle(owner, 0)
                    for at in range(0, 240, 5):
                        ask(owner, f'TX {at} 5')
                        boundary(owner, at + 5, np.zeros(5))
                        settle(owner, at + 5)
                    self.assertEqual(owner.generated, 49)
                    self.assertEqual(owner.reported['state'], 0)
                finally:
                    native.close()

    def test_p2_seam_preserves_native_render_and_completion_result(self):
        from shrike.paths import imports, PIN
        from signum.paths import SHRIKE_PIN
        self.assertEqual(PIN, SHRIKE_PIN)
        imports()
        from hfmodem.shrike import onair, spec
        from hfmodem.shrike.completion import Completion
        from signum.shrike_p2 import runtime
        cases = [('send_p2_cs', (i,)) for i in range(4)]
        cases += [(method, (level, bytes(range(256)), 0))
                  for method in ('send_p2_packet', 'send_p2_long_packet') for level in range(1, 5)]
        cases += [(method, (b'\x00\x0e\xaa\xff', 0))
                  for method in ('send_p2_breakin', 'send_p2_entry_packet')]
        for method, args in cases:
            with self.subTest(method=method, args=args[:1]):
                reference, staged = runtime('N0CALL'), runtime('N0CALL')
                reference.ptc.protocol = staged.ptc.protocol = spec.Protocol.PACTOR2
                captured = []
                def capture(audio, what, drive=None, lead_n=0, *, tail_n=0, **kwargs):
                    captured.append((reference.tx._keyed_audio(audio, drive, tail_n), what, lead_n))
                reference.tx._tx = capture
                wanted = getattr(onair.RadioTx, method)(reference.tx, *args)
                result = getattr(staged.tx, method)(*args)
                self.assertIsInstance(result, Completion)
                self.assertFalse(result.done)
                emission, done, what, *_ = staged._pending
                pcm, label, lead = captured.pop()
                np.testing.assert_array_equal(emission.pcm, pcm)
                self.assertEqual(what, label)
                self.assertEqual(staged.tx._p2_phase_lead - onair.P2_PHASE_DELAY_N, lead)
                self.assertEqual(emission.key_sample, 0)
                self.assertEqual(emission.start_sample, staged.settle)
                self.assertIsNotNone(staged.tx._p2_phase_lead)
                # Isolate the emission continuation from receiver/grid orchestration.
                done.resolve()
                done.check()
                self.assertEqual(result.result(), wanted)
                self.assertIsNone(staged.tx._p2_phase_lead)
                self.assertFalse(staged.tx.emissions.tasks)


if __name__ == '__main__':
    unittest.main()
