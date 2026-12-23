# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import json
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from ardop.audio import Convert, COEFFICIENTS
from ardop.contracts import BLOCK
from ardop.host import Commands, Data, PENDING_LIMIT, pending_charge
from ardop.limits import COMMAND_BYTES, DATA_BYTES, REQUEST_LINE_BYTES, RESPONSE_BYTES, PCM_BLOCK_BYTES, json_bytes
from ardop_admit.storage import budget
from ardop_admit.storage_probe import worker_classes
from test_ardop_storage_probe import waiting_worker


@pytest.fixture
def audit():
    return dict(components=[
        dict(owner='bridge coroutine stack', allocation_bytes=4194304,
             basis='bridge.c stack[4*1024*1024]'),
        dict(owner='bridge TX PCM', allocation_bytes=2880000,
             basis='bridge.c tx[12000*120]; SendtoCard and SoundFlush capacity checks'),
        dict(owner='bridge DMA and RX PCM', allocation_bytes=4800,
             basis='bridge.c dma[1200] and rx[1200]'),
        dict(owner='bridge events', allocation_bytes=262144,
             basis='bridge.c events[262144]; overflow abort'),
        dict(owner='bridge command', allocation_bytes=2080,
             basis='compiled bench_command_capacity()'),
        dict(owner='native host queue including retained ARQ prefix', allocation_bytes=100000,
             usable_bytes=99999, basis='ARDOPC.h DATABUFFERSIZE; ARDOPC.c bytDataToSend'),
        dict(owner='native encoded frame', allocation_bytes=1800,
             basis='ARDOPC.c bytEncodedBytes[1800]'),
    ])


@pytest.mark.parametrize('index,size', list(enumerate((4194304, 2880000, 4800, 262144, 2080, 100000, 1800))))
def test_native_terms_use_recorded_allocations(audit, index, size):
    term = budget(audit, command_capacity=audit['components'][4]['allocation_bytes'])['terms'][index]
    assert term['bytes'] == size
    assert term['enforced_by'] == audit['components'][index]['basis']


def test_budget_is_sum_of_named_limits(audit):
    result = budget(audit, command_capacity=audit['components'][4]['allocation_bytes'])
    assert result['fixed_copy_bound'] == sum(t['bytes'] for t in result['terms'])
    assert len({t['name'] for t in result['terms']}) == 14
    assert all(t['bytes'] > 0 and t['enforced_by'] for t in result['terms'])


@pytest.mark.parametrize('capacity', [2080, 4128])
def test_parser_budget_tracks_native_command_capacity(audit, capacity):
    audit['components'][4]['allocation_bytes'] = capacity
    result = budget(audit, command_capacity=capacity)
    term = next(t for t in result['terms'] if t['name'] == 'parser fragments')
    assert term['bytes'] == 2 * (capacity - 1 + DATA_BYTES + 2) + 2 * sys.getsizeof(bytearray())
    with pytest.raises(ValueError, match='native allocation inventory differs'):
        budget(audit, command_capacity=capacity + 1)


def native_station(monkeypatch, capacity):
    from ardop.native import ArdopB
    from unittest.mock import Mock
    lib = Mock(spec=['bench_init', 'bench_events', 'bench_clear', 'bench_host', 'bench_data',
                     'bench_rx', 'bench_complete', 'bench_timer', 'bench_tx', 'bench_due',
                     'bench_frame_type'] + (['bench_command_capacity'] if capacity is not None else []))
    lib.bench_init.return_value = 0
    if capacity is not None:
        lib.bench_command_capacity.return_value = capacity
    monkeypatch.setattr('ardop.native.C.CDLL', lambda path: lib)
    return ArdopB('stand-in')


@pytest.mark.parametrize('capacity', [2080, 4128])
@pytest.mark.parametrize('fragmented', [False, True])
def test_worker_command_limit_matches_bridge(monkeypatch, capacity, fragmented):
    station = native_station(monkeypatch, capacity)
    worker = worker_classes()(station, 'ardopcf')
    assert worker.cmd.limit == capacity - 1
    wire = b'A' * (capacity - 1)
    chunks = [bytes([c]) for c in wire] if fragmented else [wire]
    for seq, chunk in enumerate(chunks):
        worker.host([dict(at=0, seq=seq, kind='command', hex=chunk.hex())], [])
    with pytest.raises(ValueError, match='^command too long$'):
        worker.host([dict(at=0, seq=len(chunks), kind='command', hex=b'B'.hex())], [])
    assert worker.cmd.buffer == wire
    station.lib.bench_host.assert_not_called()
    worker.host([dict(at=0, seq=len(chunks)+1, kind='command', hex='0d')], [])
    station.lib.bench_host.assert_called_once_with(wire, 0)


@pytest.mark.parametrize('kit', ['m0lte', 'besra', 'ardopb'])
def test_other_kits_keep_command_limit(monkeypatch, kit):
    station = native_station(monkeypatch, None) if kit == 'ardopb' else SimpleNamespace()
    worker = worker_classes()(station, kit)
    assert worker.cmd.limit == COMMAND_BYTES
    assert worker.cmd.feed(b'A' * COMMAND_BYTES + b'\r') == ['A' * COMMAND_BYTES]
    with pytest.raises(ValueError, match='^command too long$'):
        worker.cmd.feed(b'A' * (COMMAND_BYTES + 1))


@pytest.mark.parametrize('name,size', [('4PSK.2000.100.E', 512), ('16QAM.2000.100.E', 1024)])
@pytest.mark.parametrize('fragmented', [False, True])
def test_worker_2000hz_maximum_txframe(monkeypatch, name, size, fragmented):
    from throughput_fixtures import payload
    station = native_station(monkeypatch, 2080)
    worker = worker_classes()(station, 'ardopcf')
    command = f'TXFRAME {name} {payload(0, size).hex()} 0xFF'
    wire = (command + '\r').encode('ascii')
    assert COMMAND_BYTES < len(command) <= worker.cmd.limit
    chunks = [wire[i:i+7] for i in range(0, len(wire), 7)] if fragmented else [wire]
    journal = []
    for seq, chunk in enumerate(chunks):
        worker.host([dict(at=0, seq=seq, kind='command', hex=chunk.hex())], journal)
    station.lib.bench_host.assert_called_once_with(command.encode('ascii'), 0)
    assert [r['command'] for r in journal] == [command]
    assert not worker.cmd.buffer and not worker.pending


def test_parser_fragment_limits_at_boundary():
    cmd = Commands()
    cmd.feed(b'A' * COMMAND_BYTES)
    with pytest.raises(ValueError, match='^command too long$'):
        cmd.feed(b'B')
    assert cmd.feed(b'\r') == ['A' * COMMAND_BYTES]
    data = Data('to-modem')
    assert data.feed(b'\xff\xff' + b'x' * (DATA_BYTES - 1)) == []
    assert len(data.buffer) == DATA_BYTES + 1
    assert data.feed(b'x') == [(None, b'x' * DATA_BYTES)]
    assert not data.buffer


def test_pending_charges_large_integer_owners_before_append():
    worker = waiting_worker()
    item = dict(submitted_at=0, seq=10**4000, kind='data', blob=b'')
    charge = pending_charge(item)
    for _ in range(PENDING_LIMIT // charge):
        worker.enqueue(item.copy())
    previous = worker.pending_bytes
    with pytest.raises(RuntimeError, match='pending native host admission exceeds bound'):
        worker.enqueue(item)
    assert worker.pending_bytes == previous <= PENDING_LIMIT


@pytest.mark.parametrize('limit,error', [(REQUEST_LINE_BYTES - 1, 'oversized request'),
                                       (RESPONSE_BYTES, 'oversized station response')])
def test_wire_limit_before_serialization_growth(limit, error):
    text = 'a' * (limit - 2)
    assert json_bytes(text, limit, error) == json.dumps(text).encode()
    for value in (text + 'a', [''] * limit, {'x': '\u0000' * limit}, 'x' * (8 * limit)):
        with pytest.raises(ValueError, match='^' + error + '$'):
            json_bytes(value, limit, error)


def test_bounded_json_preserves_wire_encoding():
    value = {'x': ['\u2603', '\u0000', 1, -12, 1.5, None, True], 'empty': {}}
    assert json_bytes(value, REQUEST_LINE_BYTES, 'oversized request') == json.dumps(value, separators=(',', ':')).encode()


def test_pcm_block_limit_precedes_native_and_converter():
    worker = waiting_worker()
    assert worker.input_size(dict(op='barrier', at=BLOCK, n=BLOCK)) * 8 == PCM_BLOCK_BYTES
    with pytest.raises(ValueError, match='^invalid interval$'):
        worker.input_size(dict(op='barrier', at=BLOCK + 4, n=BLOCK + 4))
    converter = Convert(BLOCK)
    for method, samples, error in [('up', np.zeros(BLOCK // 4 + 1), 'invalid pull'),
                                    ('down', np.zeros(BLOCK + 1), 'invalid input')]:
        with pytest.raises(ValueError, match='^' + error + '$'):
            getattr(converter, method)(samples)
        assert not converter.state.any()


def test_converter_state_does_not_retain_convolution_backing():
    worker = waiting_worker()
    for converter, method, n in [(worker.up, 'up', BLOCK // 4), (worker.down, 'down', BLOCK)]:
        for _ in range(3):
            getattr(converter, method)(np.ones(n))
            assert converter.state.base is None
            assert converter.state.nbytes == (len(COEFFICIENTS) - 1) * 8
            assert converter.max_block == BLOCK


def test_level_configuration_limit_precedes_native_calls(tmp_path):
    from ardop_admit.storage_audit import observe
    path = tmp_path/'levels.json'
    path.write_bytes(b' ' * (RESPONSE_BYTES * 2))
    result = observe(b'', path)
    assert result['error'] == 'oversized station response'
    assert result['native_calls'] == result['raw_bytes_before_rejection'] == 0


@pytest.mark.parametrize('message,pcm,size,error', [
    ({'op': 'barrier'}, b'x' * (PCM_BLOCK_BYTES + 1), 0, 'invalid interval'),
    ({'op': 'stage'}, b'x' * (PCM_BLOCK_BYTES + 1), 0, 'invalid input'),
    ({'op': 'pull'}, b'', PCM_BLOCK_BYTES + 1, 'invalid pull'),
    ({'op': 'host', 'host': 'x' * REQUEST_LINE_BYTES}, b'', 0, 'oversized request'),
])
def test_parent_limits_reject_before_pipe_write(message, pcm, size, error):
    from ardop.ipc import Process
    parent = Process.__new__(Process)
    parent.timeout, parent.request_limit = 1, REQUEST_LINE_BYTES
    parent.cleanup_status, parent.cleanup_result = 'ok', {}
    closed = []
    parent.close = lambda: closed.append(True)
    with pytest.raises(ValueError, match='^' + error + '$'):
        parent.request(message, pcm, size)
    assert closed == [True]


def test_response_header_limit_precedes_body_read(monkeypatch):
    import struct
    from types import SimpleNamespace
    from ardop import ipc
    parent = ipc.Process.__new__(ipc.Process)
    parent.timeout, parent.request_limit, parent.write_chunk = 1, REQUEST_LINE_BYTES, None
    parent.cleanup_status, parent.cleanup_result = 'ok', {}
    parent.p = SimpleNamespace(stdin=SimpleNamespace(fileno=lambda: 0))
    parent.close = lambda: None
    reads = []
    def read(n, deadline):
        reads.append(n)
        assert n == 4
        return struct.pack('<I', RESPONSE_BYTES + 1)
    parent.read = read
    monkeypatch.setattr(ipc.select, 'select', lambda *args: ([], [True], []))
    monkeypatch.setattr(ipc.os, 'write', lambda fd, data: len(data))
    with pytest.raises(ValueError, match='^oversized station response$'):
        parent.request(dict(op='flow', at=0))
    assert reads == [4]
