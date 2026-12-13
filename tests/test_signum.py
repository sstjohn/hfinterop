# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free seam tests also run with unittest, without repository fixtures."""
import io
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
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

    def test_eight_cases_include_both_p2_callers_and_follow_side_swaps(self):
        from signum.pair import CASES, expected_findings
        self.assertEqual(len(CASES), 8)
        for calling in ('signum', 'shrike'):
            self.assertIn(('shrike', 'pactor2', calling), CASES)
            for sides in (dict(A='signum', B='shrike'), dict(A='shrike', B='signum')):
                finding, = expected_findings('shrike', 'pactor2', calling, sides)
                self.assertEqual(sides[finding['caller_side']], calling)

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
        self.assertEqual(SHRIKE_PIN, '7c48240ab695638db949e4e065a517be85b948ab')
        from unittest.mock import patch
        from signum.cli import main
        from hf import paths as hf_paths
        from signum import hf_peer
        with patch('hf.paths.setup') as setup, patch('os.setpriority'), patch('os.getpriority', return_value=19):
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

    def test_missing_setup_is_infrastructure_evidence_not_expected_p2(self):
        from unittest.mock import patch
        from signum.pair import session, compare
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / name for name in ('a', 'b')]
            with patch('signum.paths.descriptor', side_effect=RuntimeError('setup absent')):
                receipts = [session(p, protocol='pactor2') for p in paths]
            for receipt in receipts:
                self.assertEqual(receipt['outcome'], 'infrastructure-error')
                self.assertEqual(receipt['findings'][0]['expected_context'], [])
                self.assertTrue(receipt['expected_findings'])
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
