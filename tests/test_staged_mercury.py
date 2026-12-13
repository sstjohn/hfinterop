# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Mercury owner bounds plus native primitives; replay ends at application delivery."""
from pathlib import Path
import os
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_mercury_has_sample_owned_continuations():
    # Keep the red failure an assertion, rather than a missing import/compiler.
    assert (ROOT/'mercury/sample_runtime.c').is_file(), 'Mercury sample-owned continuation runtime missing'


def test_sample_runtime_deadlines_conditions_and_frozen_observation(tmp_path):
    from mercury.staged_build import runtime_probe
    probe = runtime_probe(tmp_path)
    a = subprocess.check_output([str(probe)], timeout=20)
    b = subprocess.check_output([str(probe)], timeout=20)
    assert a == b == b'sample-runtime: PASS\n'


@pytest.mark.skipif(not os.environ.get('HFINTEROP_TEST_MERCURY_STAGED'),
                    reason='explicit fresh Linux ARM64 staged candidate required')
def test_native_staged_replay_twice(tmp_path):
    from mercury.replay import replay
    first = replay(tmp_path/'first')
    second = replay(tmp_path/'second', reverse=True, fragmented=True)
    assert first == second
    assert first['connected'] == [True, True]
    assert first['received'] == [bytes(reversed(range(256))).hex(), bytes(range(256)).hex()]


class FakeNative:
    def __init__(self):
        self.sample = 0
        self.calls = []

    def hfi_sample_stage(self, at, phase):
        self.sample = at
        self.calls.append(('stage', at, phase))

    def hfi_runtime_sample(self): return self.sample
    def hfi_runtime_next(self): return self.sample+48
    def hfi_runtime_live(self): return 1
    def hfi_sample_push(self, pointer, count): self.calls.append(('push', count))
    def hfi_sample_pull(self, pointer, count): self.calls.append(('pull', count))
    def hfi_command(self, data, count): self.calls.append(('command', data))
    def hfi_sample_host(self, kind, data, count):
        self.calls.append(('command' if kind == 0 else 'send', data))
        return 0
    def hfi_sample_host_result(self, result, error): return 1
    def hfi_sample_flow(self, values):
        values[1] = values[7] = 65536


@pytest.fixture
def owner():
    from mercury.sample_owner import Owner
    from single_impl.audio import Convert
    obj = Owner.__new__(Owner)
    from mercury.flow import Accounting
    obj.lib = FakeNative()
    obj.accounting = Accounting()
    obj.sample = obj.end = 0
    obj.phase = -1
    obj.frozen = False
    obj.host = []
    obj.host_pending = False
    obj.received_count = 0
    obj.up, obj.down = Convert(), Convert()
    obj.poll = lambda: []
    return obj


def boundary(owner, at, rx):
    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS'):
        owner.stage(at, stage, rx if stage == 'RX' else None)


def test_owner_frozen_tx_does_not_run_native_and_observation_is_read_only(owner):
    import numpy as np
    boundary(owner, 0, np.empty(0))
    calls = list(owner.lib.calls)
    first = owner.barrier()
    assert owner.barrier() == first and owner.lib.calls == calls
    assert len(owner.pull(0, 48)) == 48
    assert owner.lib.calls == calls+[('pull', 8)]
    with pytest.raises(ValueError, match='frozen TX'):
        owner.pull(0, 48)
    boundary(owner, 48, np.zeros(48))
    assert owner.lib.calls[-4:] == [('push', 8), ('stage', 48, 2), ('stage', 48, 3), ('stage', 48, 4)]


def test_owner_rejects_skipped_deadline_and_wrong_rx_partition_before_native_work(owner):
    import numpy as np
    boundary(owner, 0, np.empty(0))
    calls = list(owner.lib.calls)
    with pytest.raises(ValueError, match='deadline'):
        owner.pull(0, 54)
    assert owner.lib.calls == calls
    owner.pull(0, 48)
    with pytest.raises(ValueError, match='out-of-order'):
        owner.stage(54, 'COMPLETE')
    owner.stage(48, 'COMPLETE'); owner.stage(48, 'TX-COMPLETE')
    calls = list(owner.lib.calls)
    with pytest.raises(ValueError, match='RX partition'):
        owner.stage(48, 'RX', np.zeros(42))
    assert owner.lib.calls == calls
    owner.stage(48, 'RX', np.zeros(48))


def test_host_commands_are_deferred_until_host_and_bounded(owner):
    import numpy as np
    owner.stage(0, 'COMPLETE'); owner.stage(0, 'TX-COMPLETE'); owner.stage(0, 'RX', np.empty(0))
    calls = list(owner.lib.calls)
    owner.queue('command', b'LISTEN ON\r')
    assert owner.lib.calls == calls
    owner.stage(0, 'HOST')
    assert owner.lib.calls[-2:] == [('command', b'LISTEN ON\r'), ('stage', 0, 3)]
    with pytest.raises(ValueError, match='between RX and HOST'):
        owner.queue('command', b'LISTEN OFF\r')


def test_inline_host_offers_fill_before_timers_and_report_native_admission(owner):
    import numpy as np
    from throughput_workload import HIGH
    class AdmittingNative(FakeNative):
        admitted = 0
        def hfi_sample_host(self, kind, data, count):
            if kind: self.admitted += count
            return super().hfi_sample_host(kind, data, count)
        def hfi_sample_flow(self, values):
            values[0] = values[3] = values[4] = self.admitted
            values[1] = 65536-self.admitted
            values[7] = 65536
    owner.lib = AdmittingNative()
    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
        owner.stage(0, stage, np.empty(0) if stage == 'RX' else None)
    for _ in range(HIGH//256):
        reply, events = owner.offer(bytes(256), 0)
        assert reply == dict(accepted=256, host_ack_sample=0, admission_sample=0)
        assert events[0]['host_offer']['native_admitted'] is True
    assert owner.flow()['host_pending'] == HIGH
    assert owner.offer(b'x', 0)[0]['accepted'] == 0
    assert not any(call == ('stage', 0, 4) for call in owner.lib.calls)
    owner.stage(0, 'HOST'); owner.stage(0, 'TIMERS')
    with pytest.raises(ValueError, match='outside HOST'):
        owner.offer(b'x', 0)


def test_source_patch_requires_exact_timer_dispatch_anchors(tmp_path):
    from mercury.staged_build import replace_once
    source = tmp_path/'arq.c'
    source.write_text('before\nanchor\nafter\n')
    replace_once(source, 'anchor', 'timer-stage')
    assert source.read_text() == 'before\ntimer-stage\nafter\n'
    for text in ('missing', 'anchor\nanchor'):
        source.write_text(text)
        with pytest.raises(RuntimeError, match='anchor differs'):
            replace_once(source, 'anchor', 'timer-stage')
        assert source.read_text() == text
