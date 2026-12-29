# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Host-fuzz generation, replay and classification against scripted endpoints; no modem runs."""
import json
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import time
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import host_fuzz as hf
import host_fuzz_run as hr
from signum.host import crc, frame

FAKE = Path(__file__).resolve().parent / 'host_fuzz_fake.py'


def launcher(**script):
    def launch(directory):
        with (directory / 'fake.log').open('wb') as log:
            process = subprocess.Popen([sys.executable, '-I', str(FAKE), json.dumps(script)],
                                       stdout=subprocess.PIPE, stderr=log)
        with process.stdout:
            _, cmd, data = process.stdout.readline().split()
        return process, '127.0.0.1', dict(cmd=int(cmd), data=int(data)), 0
    return launch


def template(**script):
    return shlex.join([sys.executable, '-I', str(FAKE), json.dumps(script), '{port}'])


def line_case(interface, ops, family='crafted', requirement=None):
    iface = hf.INTERFACES[interface]
    ops = iface.close(ops)
    return hf.Case(f'{interface}-9999-{family}', interface, family, 0, ops, iface.probe(ops), requirement)


@pytest.mark.parametrize('interface', sorted(hf.INTERFACES))
def test_generation_is_deterministic_and_replays_by_id(interface):
    first = [c.json() for c in hf.cases(interface, 1234, 60)]
    assert first == [c.json() for c in hf.cases(interface, 1234, 60)]
    assert first != [c.json() for c in hf.cases(interface, 1235, 60)]
    assert {c['family'] for c in first} == set(hf.INTERFACES[interface].families)
    for row in first[::7]:
        assert hf.replay(row['id'], 1234).json() == row
        assert hf.Case.load(json.loads(json.dumps(row))).json() == row
    assert hf.cases(interface, 1234, 5, start=40)[0].json() == first[40]


def test_replay_rejects_mismatched_and_malformed_ids():
    case = hf.generate('vara', 5, 3)
    with pytest.raises(ValueError, match='names family'):
        hf.replay(case.id.replace(case.family, 'unknown-verb' if case.family != 'unknown-verb' else 'split-write'), 5)
    with pytest.raises(ValueError, match='not a host-fuzz case id'):
        hf.replay('vara-3', 5)


def test_cases_avoid_device_commands_and_the_probe_verb():
    from ardop.isolation import forbidden_command
    for interface in ('vara', 'ardop'):
        for case in hf.cases(interface, 99, 160):
            lines = [l.decode('latin-1') for l in hf.cmd_lines(case.ops)]
            assert not any(l.strip().upper().split(' ')[0] == 'VERSION' for l in lines)
            assert interface == 'vara' or not any(map(forbidden_command, lines))
            stream = b''.join(bytes.fromhex(o['hex']) for o in case.ops if o['op'] == 'send' and o['port'] == 'cmd')
            assert not stream or stream.endswith(b'\r')
            for op in case.ops:
                assert op['op'] != 'send' or len(op['hex']) <= 2 * (hf.CHUNK + 1)
            if case.family == 'case-and-space' and case.note in ('double', 'tab'):
                assert b'  ' in stream or b'\t' in stream


def test_requirements_cite_their_source():
    found = [c.requirement for i in hf.INTERFACES for c in hf.cases(i, 3, 80) if c.requirement]
    assert found and all(r.source.startswith(hf.WL2K) for r in found)


def test_calls_are_detected_per_interface():
    assert line_case('vara', [hf.send('cmd', b'CONNECT N0CALL N1CALL\r')]).calls
    assert line_case('ardop', [hf.send('cmd', b'arqcall N1CALL 5\r')]).calls
    assert not line_case('ardop', [hf.send('cmd', b'ARQCALL\r')]).calls
    ptc = hf.INTERFACES['ptc']
    assert ptc.calls([hf.send('host', frame(4, 1, 0, b'C N1CALL'))])
    assert not ptc.calls([hf.send('host', frame(4, 0, 0, b'C N1CALL'))])


@pytest.mark.parametrize('actions, outcome, conforms', [
    ({}, 'refused', True),
    ({'ZXFOO': 'ok'}, 'accepted', False),
    ({'ZXFOO': 'ignore'}, 'ignored', False),
    ({'ZXFOO': 'hang'}, 'hung', False),
    ({'ZXFOO': 'crash'}, 'crashed', False),
    ({'ZXFOO': 'close'}, 'closed', False),
    ({'ZXFOO': 'break'}, 'wrong-state', False),
])
def test_classifier_against_scripted_tcp_endpoint(tmp_path, actions, outcome, conforms):
    case = line_case('ardop', [hf.send('cmd', b'ZXFOO\r')], 'unknown-verb', hf.Ardop.unknown)
    target = hr.TcpTarget('ardop', launch=launcher(refusal='FAULT', actions=actions))
    row = hr.run_case(case, target, tmp_path / 'case', .3)
    assert (row['outcome'], row['conforms']) == (outcome, conforms)
    transcript = [json.loads(l) for l in (tmp_path / 'case' / 'transcript.jsonl').read_text().splitlines()]
    assert {'preamble', 'case'} <= {e['phase'] for e in transcript}
    assert any(e['dir'] == 'tx' and e['phase'] == 'case' and e['hex'] == b'ZXFOO\r'.hex() for e in transcript)


def test_replies_to_other_commands_do_not_count():
    case = line_case('vara', [hf.send('cmd', b'ZXFOO\r')])
    obs = dict(replies=[('cmd', 'CONNECTED N1CALL N0CALL 2300'), ('cmd', 'MYCALL N0CALL')],
               probe_answered=True, probe_ok=True)
    assert hf.classify(case, obs)[0] == 'ignored'
    assert hf.classify(case, dict(obs, replies=[('cmd', 'WRONG')]))[0] == 'refused'


def test_split_write_partial_line_and_reconnects_reach_the_endpoint(tmp_path):
    target = hr.TcpTarget('ardop', launch=launcher(refusal='FAULT'))
    split = line_case('ardop', [hf.send('cmd', b'LIS'), hf.pause(.05), hf.send('cmd', b'TEN TRUE\r')], 'split-write',
                      hf.FRAMING)
    assert hr.run_case(split, target, tmp_path / 'split', .3)['conforms'] is True
    partial = line_case('ardop', [hf.send('cmd', b'LISTEN TRUE')])
    assert partial.ops[-1]['hex'] == b'\r'.hex() and partial.probe == [hf.send('cmd', b'VERSION\r')]
    assert hr.run_case(partial, target, tmp_path / 'partial', .3)['observed']['probe_ok']
    again = line_case('ardop', [hf.reconnect('cmd'), hf.reconnect('data'), hf.reconnect('cmd')])
    assert hr.run_case(again, target, tmp_path / 'again', .3)['outcome'] == 'ignored'


def test_tcp_targets_hold_calls_back_unless_allowed(tmp_path):
    case = line_case('vara', [hf.send('cmd', b'CONNECT N0CALL N1CALL\r')])
    held = hr.run_case(case, hr.TcpTarget('vara', launch=launcher()), tmp_path / 'a', .2)
    assert held['outcome'] == 'not-run' and 'allow-calls' in held['observed']['reason']
    allowed = hr.TcpTarget('vara', launch=launcher(), allow_calls=True)
    assert hr.run_case(case, allowed, tmp_path / 'b', .2)['outcome'] == 'accepted'


@pytest.mark.parametrize('interface, refusal', [('vara', 'WRONG'), ('ardop', 'FAULT')])
def test_generated_run_publishes_every_case(tmp_path, interface, refusal):
    selected = hf.cases(interface, 7, len(hf.INTERFACES[interface].families))
    result = hr.run(hr.TcpTarget(interface, launch=launcher(refusal=refusal), allow_calls=True), selected,
                    tmp_path / 'out', root=7, bound=.2)
    assert [c['id'] for c in result['cases']] == [c.id for c in selected]
    assert set(result['counts']) <= set(hf.OUTCOMES) and 'harness-error' not in result['counts']
    assert result['seam']['name'] == 'raw-stream' and result['faults'] == dict(crashed=0, hung=0)
    assert result['requirements']['checked'] >= 2
    # The scripted endpoint answers every recognised verb OK, whatever its argument.
    assert result['requirements']['unmet'] == [c.id for c in selected if c.family == 'invalid-argument'
                                               and c.requirement is not None]
    for case in selected:
        stored = json.loads((tmp_path / 'out' / 'cases' / case.id / 'case.json').read_text())
        assert stored['ops'] == case.ops
    summary = (tmp_path / 'out' / 'summary.txt').read_text()
    assert summary.startswith('Seam: raw-stream') and 'Replay one case with --seed 7' in summary


def test_launch_gives_a_fresh_process_and_crashes_exit_3(tmp_path):
    out = tmp_path / 'out'
    argv = ['host', '--launch', template(actions={'MYCALL': 'crash'}), '--interface', 'vara',
            '--seed', '4', '--count', '2', '--bound', '.2', '--out', str(out)]
    assert hr.main(argv) == 3
    result = json.loads((out / 'result.json').read_text())
    assert result['faults']['crashed'] == 2 and result['target']['kind'] == 'launch'
    case = sorted((out / 'cases').iterdir())[0] / 'case.json'
    again = tmp_path / 'again'
    assert hr.main(['host', '--launch', template(), '--interface', 'vara', '--replay', str(case),
                    '--bound', '.2', '--out', str(again)]) == 0
    assert json.loads((again / 'result.json').read_text())['cases'][0]['id'] == json.loads(case.read_text())['id']


def test_connect_refuses_an_unreachable_port():
    port = hr.free_ports(2)
    with pytest.raises(RuntimeError, match='cannot reach'):
        hr.TcpTarget('vara', '127.0.0.1', dict(cmd=port, data=port + 1)).validate()


def ptc_reply(code, text=b''):
    body = bytes((4, code)) + (text + b'\0' if code in (1, 2, 3) else b'')
    body += struct.pack('<H', crc(body))
    return b'\xaa\xaa' + body.replace(b'\xaa', b'\xaa\x00')


def test_ptc_classification_reads_frame_codes():
    ptc = hf.INTERFACES['ptc']
    case = hf.generate('ptc', 3, ptc.families.index('unknown-verb'))
    probe = dict(probe_answered=True, probe_ok=True)
    stream = ptc_reply(2, b'INVALID COMMAND') + ptc_reply(0)
    assert hf.classify(case, dict(probe, replies=[('host', stream[:5]), ('host', stream[5:])])) == ('refused', None)
    assert hf.classify(case, dict(probe, replies=[('host', ptc_reply(1, b'OK'))]))[0] == 'accepted'
    assert hf.classify(case, dict(probe, replies=[('host', b'\xaa\xaa\xaa\x55')]))[0] == 'refused'
    assert hf.classify(case, dict(probe, replies=[]))[0] == 'ignored'
    assert ptc.probe_ok([('host', ptc_reply(0))]) and not ptc.probe_ok([('host', b'\xaa\xaa\xaa\x55')])
    bad = bytes.fromhex(hf.generate('ptc', 3, ptc.families.index('bad-crc')).ops[0]['hex'])
    assert ptc.parse(bad) is None and bad.startswith(frame(4, 1, 0, b'G')[:2])
    repeat = hf.generate('ptc', 3, ptc.families.index('repeated-toggle'))
    sent = len(repeat.ops)
    assert hf.classify(repeat, dict(probe, replies=[('host', ptc_reply(0))] * sent)) == ('accepted', True)
    differ = [('host', ptc_reply(0))] * (sent - 1) + [('host', ptc_reply(1, b'X'))]
    assert hf.classify(repeat, dict(probe, replies=differ)) == ('accepted', False)


class FakeNative:
    hang = False

    def __init__(self, binary, call, level):
        self.process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])

    def request(self, text):
        if FakeNative.hang and text != 'H ' + b'JHOST4\r'.hex():
            time.sleep(5)
        return dict(host=ptc_reply(0).hex())


@pytest.mark.parametrize('hang, outcome', [(False, 'accepted'), (True, 'hung')])
def test_jhost_seam_transport_reports_a_stalled_request(tmp_path, monkeypatch, hang, outcome):
    paths = types.SimpleNamespace(validate=lambda: None, binary=lambda: 'signum-seam', receipt=lambda: tmp_path / 'r')
    monkeypatch.setitem(sys.modules, 'signum.paths', paths)
    monkeypatch.setitem(sys.modules, 'signum.staged', types.SimpleNamespace(Native=FakeNative))
    monkeypatch.setattr(sys.modules['signum'], 'paths', paths, raising=False)
    monkeypatch.setattr(FakeNative, 'hang', hang)
    monkeypatch.setattr(hr.JhostSeam.__init__, '__defaults__', (1,))
    case = hf.generate('ptc', 11, hf.INTERFACES['ptc'].families.index('noise'))
    row = hr.run_case(case, hr.KitTarget('signum'), tmp_path / 'case', 1)
    assert row['outcome'] == outcome


class FakeStation:
    """A VARA kit endpoint stand-in that raises on one command, like an in-process implementation fault."""
    def __init__(self):
        self.messages, self.got = [], bytearray()

    def driving(self):
        from contextlib import nullcontext
        return nullcontext()

    def command(self, line):
        if line == 'ZXBOOM':
            raise IndexError('parser fault')
        if line.startswith('SEND '):
            return
        self.messages.append('VERSION fake' if line == 'VERSION' else 'WRONG' if line.startswith('ZX') else 'OK')

    def exchange(self, heard, at):
        return heard


@pytest.mark.parametrize('line, outcome', [(b'ZXFOO\r', 'refused'), (b'ZXBOOM\r', 'crashed')])
def test_vara_station_transport_drives_the_kit_seam(tmp_path, monkeypatch, line, outcome):
    opened = types.SimpleNamespace(open=lambda *args: FakeStation())
    monkeypatch.setitem(sys.modules, 'interop_pair', types.SimpleNamespace(station=lambda label: (None, opened)))
    case = line_case('vara', [hf.send('cmd', line), hf.send('data', b'\x00\xff')], 'unknown-verb')
    row = hr.run_case(case, hr.KitTarget('kestrel'), tmp_path / 'case', .05)
    assert row['outcome'] == outcome


def stub(kind, exit, log, text):
    log.write_text(text)
    transport = object.__new__(kind)
    transport.exit, transport.log, transport.process = exit, log, object()
    return transport


def test_adapter_and_worker_exits_are_attributed_from_their_logs(tmp_path):
    log = tmp_path / 'endpoint.log'
    assert stub(hr.VaraStation, 2, log, 'x\nkestrel-opennms-probe: host port closed\n').attribute() == \
        dict(closed=True, exit=None)
    drain = stub(hr.VaraStation, 2, log, 'kestrel-opennms-probe: host port does not drain\n').attribute()
    assert drain == dict(reason='the kit adapter stopped: host port does not drain')
    settle = stub(hr.VaraStation, 2, log, 'kestrel-speedbird-adapter: host server did not take the command\n')
    assert 'did not take' in settle.attribute()['reason']
    traced = stub(hr.VaraStation, 1, log, 'Traceback (most recent call last):\n  x\nAssertionError: stale\n')
    assert 'AssertionError' in traced.attribute()['error']
    assert stub(hr.VaraStation, -11, log, 'kestrel-opennms-probe: host port closed\n').attribute() == {}
    assert stub(hr.VaraStation, 2, log, 'native diagnostics only\n').attribute() == {}
    framer = stub(hr.ArdopWorker, 1, log, 'Traceback\nValueError: command too long\n')
    assert 'command too long' in framer.attribute()['reason']
    stage = stub(hr.ArdopWorker, 1, log, 'Traceback (x)\nValueError: host outside admission stage\n')
    assert 'stage' in stage.attribute()['error']
    assert stub(hr.ArdopWorker, -6, log, 'Traceback\nValueError: anything\n').attribute() == {}


def test_kit_seams_withhold_framing_families_and_cases_they_cannot_carry():
    vara, kestrel, ardop, ptc = (hr.KitTarget(k) for k in ('opennms', 'kestrel', 'ardopcf', 'signum'))
    assert (vara.seam, kestrel.seam, ardop.seam, ptc.seam) == (
        'line-per-write-adapter', 'in-process-dispatch', 'bench-framer', 'raw-stream')
    for target, interface in ((vara, 'vara'), (kestrel, 'vara'), (ardop, 'ardop')):
        families = hf.INTERFACES[interface].families
        for family in set(hr.FRAMED) & set(families):
            case = hf.generate(interface, 2, families.index(family))
            assert 'performs this framing' in target.unexpressible(case)
    assert ptc.unexpressible(hf.generate('ptc', 2, hf.INTERFACES['ptc'].families.index('split-write'))) is None
    assert 'printable' in vara.unexpressible(line_case('vara', [hf.send('cmd', b'VER\x01SION\r')]))
    assert 'only client' in vara.unexpressible(line_case('vara', [hf.reconnect('cmd')]))
    assert vara.unexpressible(line_case('vara', [hf.send('cmd', b'ZXFOO\r'), hf.send('data', b'\0')])) is None
    assert 'framer' in ardop.unexpressible(line_case('ardop', [hf.send('cmd', b'VER\x01SION\r')]))
    assert 'device' in ardop.unexpressible(line_case('ardop', [hf.send('cmd', b'PTT TRUE\r')]))
    assert ardop.unexpressible(line_case('ardop', [hf.send('cmd', b'ZXFOO\r')])) is None
    assert 'serial stream' in ptc.unexpressible(hf.generate('ptc', 1, hf.INTERFACES['ptc'].families.index('rapid-reconnect')))
    for kit, message in (('xara', 'no host server'), ('nosuch', 'unknown kit')):
        with pytest.raises(ValueError, match=message):
            hr.KitTarget(kit)


def test_command_line_refuses_incomplete_selections(tmp_path):
    for argv in (['host', '--connect', '127.0.0.1:1', '--out', str(tmp_path / 'a')],
                 ['host', '--launch', 'x {port}', '--out', str(tmp_path / 'a')],
                 ['host', '--kit', 'opennms', '--interface', 'vara', '--out', str(tmp_path / 'b')],
                 ['host', '--kit', 'opennms', '--case', 'vara-0001-unknown-verb', '--out', str(tmp_path / 'c')],
                 ['host', '--kit', 'signum', '--channel', '256', '--out', str(tmp_path / 'd')]):
        with pytest.raises(SystemExit):
            hr.parse_args(argv)
