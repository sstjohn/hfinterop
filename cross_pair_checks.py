# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Protocol identity, pairing and hfmodem kit selection; peer-free, with fictional implementations."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent
HFMODEM_KITS = ('osprey', 'hobby', 'hfmodem-aether', 'hfmodem-ion')


def test_peer_free_identity_is_the_declared_protocol_version():
    from single_impl.contracts import KITS, implementations
    assert KITS['mercury']['protocol'] == 'mercury/1.9.28-rev0'
    assert KITS['data2g']['protocol'] == 'data2g/1.0'
    assert KITS['aether']['protocol'] == 'aether/link-13'
    assert implementations('mercury/1.9.28-rev0') == ('mercury', 'osprey')
    assert implementations('data2g/1.0') == ('data2g', 'hobby')
    assert implementations('aether/link-13') == ('aether', 'hfmodem-aether')
    assert implementations(KITS['ion']['protocol']) == ('ion', 'hfmodem-ion')
    assert not any(KITS[kit]['implementation'].split()[-1] in KITS[kit]['protocol'] for kit in ('mercury', 'data2g', 'aether'))


def test_peer_free_implementation_pins_stay_beside_the_identity():
    from single_impl.contracts import KITS
    from single_impl.sources import pins
    mercury = pins()['mercury']
    data2g = json.loads((ROOT/'data2g/pin.json').read_text())
    aether = json.loads((ROOT/'aether/pin.json').read_text())
    assert KITS['mercury']['implementation'] == f"Mercury {mercury['release']} {mercury['commit']}"
    assert KITS['data2g']['implementation'] == f"Data2G {data2g['release']} {data2g['commit']}"
    assert KITS['aether']['implementation'] == f"Aether HF {aether['tag']} {aether['commit']}"
    assert all(KITS[kit]['implementation'] == 'hfmodem, as selected at setup' for kit in HFMODEM_KITS)


@pytest.fixture
def fictional(monkeypatch):
    """peer-a and peer-b speak example/1; peer-c speaks example/2."""
    from single_impl import contracts
    for kit, protocol in (('peer-a', 'example/1'), ('peer-b', 'example/1'), ('peer-c', 'example/2')):
        monkeypatch.setitem(contracts.KITS, kit, dict(contracts.KITS['osprey'], protocol=protocol,
                                                      implementation=f'{kit} 1.0', settings=[500, 2300]))
        monkeypatch.setitem(contracts.HFMODEM, kit, 'example')
    return contracts


def test_peer_free_same_version_pairs_as_a_mixed_pair(fictional):
    assert fictional.applicability('peer-a', 'peer-b') == dict(
        pair_kind='mixed', interop='exercised', interop_reason_code=None, interop_denominator=1)
    assert fictional.applicability('mercury', 'osprey')['pair_kind'] == 'mixed'
    assert fictional.applicability('peer-a', 'peer-a') == dict(
        pair_kind='self', interop='not-applicable', interop_reason_code='no-second-implementation', interop_denominator=0)


def test_peer_free_different_version_is_refused(fictional):
    with pytest.raises(fictional.Refused, match='example version differs: the plan speaks 1; peer-c speaks 2') as refused:
        fictional.applicability('peer-a', 'peer-c')
    assert refused.value.reason_code == 'version-differs'


@pytest.mark.parametrize('a, b', [('mercury', 'hobby'), ('osprey', 'data2g'), ('aether', 'freedata'), ('peer-a', 'hfmodem-aether')])
def test_peer_free_different_protocol_is_refused(fictional, a, b):
    with pytest.raises(fictional.Refused, match='cross-protocol pair') as refused:
        fictional.applicability(a, b)
    assert refused.value.reason_code == 'protocol-differs' and ', not ' not in str(refused.value)


def test_peer_free_resolve_refuses_a_kit_of_another_protocol(fictional):
    from sweep_backends import resolve
    with pytest.raises(fictional.Refused, match='the plan speaks data2g/1.0; osprey speaks mercury/1.9.28-rev0'):
        resolve('data2g/1.0', 'osprey', 'adapter-default')
    with pytest.raises(fictional.Refused, match='mercury version differs: the plan speaks 1.9.27-rev1; mercury speaks 1.9.28-rev0'):
        resolve('mercury/1.9.27-rev1', 'mercury', 'adapter-default')


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE', str(tmp_path/'cache'))
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    # A loaded kit module keeps the receipt path of the cache it was loaded under.
    for kit in HFMODEM_KITS:
        monkeypatch.delitem(sys.modules, f'{kit}_paths', raising=False)
    return tmp_path/'cache'


@pytest.mark.parametrize('kit', HFMODEM_KITS)
def test_peer_free_setup_refuses_before_the_tag_is_published(cache, monkeypatch, kit):
    from single_impl import hfmodem
    monkeypatch.setattr(hfmodem, 'published', lambda tag=hfmodem.PIN: None)
    with pytest.raises(RuntimeError, match='v0.10.3 is not published yet'):
        hfmodem.Kit(kit).setup()
    assert not (cache/kit).exists()


@pytest.fixture
def release(cache, monkeypatch):
    """A checkout whose local tag names commit a…a; the public tag is set per check."""
    import interop_kit
    from single_impl import hfmodem
    monkeypatch.setattr(interop_kit, 'ROOT', Path('/tree'))
    monkeypatch.setattr(interop_kit, 'git', lambda root, *args: 'a'*40 if args[:1] == ('rev-parse',) else '')
    monkeypatch.setattr(hfmodem, 'git', interop_kit.git)
    return hfmodem


def test_peer_free_published_tag_must_match_the_local_tag(release, monkeypatch):
    monkeypatch.setattr(release, 'published', lambda tag=release.PIN: 'b'*40)
    with pytest.raises(RuntimeError, match='the published tag names '+'b'*40):
        release.selection()


def test_peer_free_release_label_names_tag_and_commit(release, monkeypatch):
    monkeypatch.setattr(release, 'published', lambda tag=release.PIN: 'a'*40)
    assert release.selection() == dict(selection='release', release='v0.10.3', commit='a'*40,
                                       label='hfmodem v0.10.3 '+'a'*40)


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A one-commit hfmodem checkout with no release tag; seam() adds a kit's staged pipe."""
    import interop_kit
    root = tmp_path/'hfmodem'
    for name in ('hfmodem', 'hfhost', 'creance'):
        package = root/'packages'/name
        (package/name).mkdir(parents=True)
        (package/'pyproject.toml').write_text(f'[project]\nname = "{name}"\nversion = "0.10.0.dev0"\n')
        (package/name/'__init__.py').write_text('__version__ = "0.10.0.dev0"\n')
    git(tmp_path, 'init', '-q', str(root))
    for key, value in (('user.name', 'example'), ('user.email', 'example@example.invalid')):
        git(root, 'config', key, value)
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'example')
    monkeypatch.setattr(interop_kit, 'ROOT', root)
    return root


def pipe(flow=True, tail='', bursts=(), timer=None, pieces=False, answers=None, idle=0., back_to_back=None,
         stray=False, dies_at=None):
    """A kit pipe module as the station runs it: main(argv), speaking staged-sample/1 on stdin and stdout.

    With flow it answers FLOW as hfmodem's shared staged core does. Each burst, a list of
    samples, is keyed at the first TIMERS stage after the previous one ends, or with
    back_to_back at the sample the previous one ends, in the same reply as its PTT OFF, or
    with back_to_back 'rekey' by a PTT ON alone.
    Outside bursts the pipe sends idle. A timer falls that many samples into each burst,
    so the barrier stops short of the burst's end. With pieces, each reply is written and
    flushed a few bytes at a time; with stray, main first writes to fd 1 directly.

    answers names a mailbox directory the two ends of a contact share: a call connects at
    once (the caller on CONNECT, the other end at its first TIMERS stage after the bench's
    one-second warm-up), SEND data reaches the other end at its next TIMERS stage, and
    DISCONNECT closes both, one contact per width. The process exits with status 3 at the first stage at dies_at."""
    return """import argparse, os, struct, sys
from pathlib import Path

FLOW = %r
BURSTS = %r
TIMER = %r
PIECES = %r
ANSWERS = %r
IDLE = %r
BACK_TO_BACK = %r
STRAY = %r
DIES_AT = %r


def main(argv):
    if STRAY:
        os.write(1, b'stray bytes on fd 1\\n')
    parser = argparse.ArgumentParser()
    for name in ('bandwidth', 'call', 'remote', 'registered', 'compression'):
        parser.add_argument(name)
    args = parser.parse_args(argv)
    keyed, queue, connected, closed, heard = None, list(BURSTS), False, False, 0
    report = f'CONNECTED N0CALL N1CALL {args.bandwidth}'
    box = Path(ANSWERS)/args.bandwidth if ANSWERS else None
    if box:
        box.mkdir(parents=True, exist_ok=True)
    def key(at):
        burst = queue.pop(0)
        return (at, at+len(burst), burst)
    while line := sys.stdin.buffer.readline(1 << 20):
        fields, events, pcm = line.decode().split(), [], b''
        if fields[0] == 'STAGE':
            at, stage, count = int(fields[1]), fields[2], int(fields[3])
            if DIES_AT is not None and at >= DIES_AT:
                os._exit(3)
            sys.stdin.buffer.read(8*count) if count else None
            if stage == 'TX-COMPLETE' and keyed and keyed[1] == at:
                keyed = None
                if not (BACK_TO_BACK == 'rekey' and queue):
                    events.append('PTT OFF')
                if BACK_TO_BACK and queue:
                    keyed = key(at)
                    events.append('PTT ON')
            if box and stage == 'TIMERS':
                if not connected and args.call == 'N1CALL' and at >= 48000:
                    connected = True
                    events.append(report)
                incoming = box/args.remote
                data = incoming.read_bytes()[heard:] if incoming.exists() else b''
                if data:
                    heard += len(data)
                    events.append('DATA:' + data.hex())
                if (box/'closed').exists() and not closed:
                    closed = True
                    events.append('DISCONNECTED')
            if stage == 'TIMERS' and not keyed and queue:
                keyed = key(at)
                events.append('PTT ON')
            events.append(f'STAGE-ACK {at} {stage}')
        elif fields[0] == 'BARRIER':
            at = int(fields[1])
            due = [t for t in (keyed[0]+TIMER if keyed and TIMER else None, keyed[1] if keyed else None) if t is not None and t > at]
            events.append(f'BARRIER-ACK {at} {min(due) if due else "none"}')
        elif fields[0] == 'TX':
            at, count = int(fields[1]), int(fields[2])
            samples = [keyed[2][i-keyed[0]] if keyed and keyed[0] <= i < keyed[1] else IDLE for i in range(at, at+count)]
            pcm = struct.pack('<%%dd' %% count, *samples)
        elif fields[0] == 'HOST':
            command = fields[3:]
            if box and command == ['CONNECT'] and not connected:
                connected = True
                events.append(report)
            if box and command[:1] == ['SEND']:
                with (box/args.call).open('ab') as outgoing:
                    outgoing.write(bytes.fromhex(command[1]))
            if box and command == ['DISCONNECT']:
                (box/'closed').touch()
            events.append(f'HOST-ACK {fields[1]} {fields[2]}')
        elif fields[0] == 'FLOW' and FLOW:
            events.append('FLOW ' + fields[1] + ' 0 0 0 0 0')
        else:
            raise ValueError('unknown staged pipe request')
        text = ''.join(e + '\\n' for e in events).encode()
        reply = struct.pack('<I', len(text)) + text + pcm
        for at in range(0, len(reply), 3 if PIECES else len(reply) or 1):
            sys.stdout.buffer.write(reply[at:at+3] if PIECES else reply)
            sys.stdout.buffer.flush()
    return 0
""" % (flow, [list(b) for b in bursts], timer, pieces, answers and str(answers), idle, back_to_back, stray, dies_at) + tail


def measured(kit):
    """Setup's drive measurement, for checks about something else."""
    from single_impl.contracts import KITS
    return dict(policy='fixed-drive-active-rms-012/1', status='measured',
                widths={str(width): dict(gain=1.) for width in KITS[kit.name]['settings']})


def seam(root, package, text):
    """Commit a staged pipe for one hfmodem package and select that commit as the developer's own."""
    path = root/'packages/hfmodem/hfmodem'/package/'staged_pipe.py'
    path.parent.mkdir(exist_ok=True)
    (path.parent/'__init__.py').touch()
    path.write_text(text)
    git(root, 'add', '.')
    git(root, 'commit', '-qm', f'{package} pipe')
    return git(root, 'rev-parse', 'HEAD')


def test_peer_free_own_commit_is_selected_and_labelled(cache, tree, monkeypatch):
    from modem_report import pin
    from single_impl import hfmodem
    monkeypatch.setattr(hfmodem, 'published', lambda tag=hfmodem.PIN: 'a'*40)
    with pytest.raises(RuntimeError, match='lacks tag v0.10.3'):
        hfmodem.Kit('hobby').setup()
    monkeypatch.setattr(hfmodem, 'published', lambda tag=hfmodem.PIN: pytest.fail('own commit consults the release'))
    commit = git(tree, 'rev-parse', 'HEAD')
    monkeypatch.setenv('HFMODEM_COMMIT', commit)
    kit = hfmodem.Kit('hobby')
    receipt = kit.setup()
    assert receipt['implementation'] == dict(selection='own-commit', release=None, commit=commit,
                                             label=f'hfmodem own commit {commit}')
    assert receipt['source_pin'] is None and 'v0.10.3' not in json.dumps(pin(receipt))
    assert pin(receipt)['label'] == f'hfmodem own commit {commit}' and pin(receipt)['commit'] == commit
    assert receipt['protocol'] == 'data2g/1.0' and receipt['host']['cmd_port'] == 8300
    absent = kit.descriptor()
    assert absent['status'] == 'not-applicable' and absent['reason_code'] == 'staged-seam-required'
    assert absent['implementation']['selection'] == 'own-commit'
    monkeypatch.delenv('HFMODEM_COMMIT')
    with pytest.raises(RuntimeError, match='setup selected own commit'):
        kit.validate()


def test_peer_free_capabilities_follow_the_selection(cache, tree, monkeypatch, capsys):
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    monkeypatch.setattr(hfmodem.Kit, 'drive', measured)
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['osprey'], pipe()))
    hfmodem.Kit('osprey').setup()
    assert hfmodem.main('osprey', ['capabilities']) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown['implementation'] == 'hfmodem own commit '+os.environ['HFMODEM_COMMIT']
    assert shown['seam'] == f"hfmodem.{HFMODEM['osprey']}.staged_pipe" and shown['throughput']['eligible']
    assert (shown['clock']['status'], shown['clock']['reason_code'], shown['clock']['reason']) == ('ready', None, None)
    assert shown['clock']['clock_contract'] == 'staged-sample/1'
    monkeypatch.setitem(HFMODEM, 'osprey', 'absent')
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, 'example', pipe()))
    hfmodem.Kit('osprey').setup()
    assert hfmodem.main('osprey', ['capabilities']) == 0
    clock = json.loads(capsys.readouterr().out)['clock']
    assert (clock['status'], clock['reason_code']) == ('not-applicable', 'staged-seam-required')


def test_peer_free_seam_files_reach_the_station_and_bind_the_receipt(cache, tree, monkeypatch, tmp_path):
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    tables = tmp_path/'tables.json'
    tables.write_text('{}')
    monkeypatch.setattr(hfmodem.Kit, 'drive', measured)
    monkeypatch.setenv('KAHU_TABLES', str(tables))
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hfmodem-ion'],
                                              "import os\nopen(os.environ['KAHU_TABLES']).close()\n" + pipe()))
    kit = hfmodem.Kit('hfmodem-ion')
    recorded = kit.setup()
    assert recorded['staged_flow'] and recorded['seam_files']['KAHU_TABLES']['path'] == str(tables.resolve())
    assert kit.worker(recorded)['environment']['KAHU_TABLES'] == str(tables.resolve())
    tables.write_text('{"changed": true}')
    with pytest.raises(RuntimeError, match='changed since setup'):
        kit.validate()
    tables.unlink()
    with pytest.raises(RuntimeError, match='changed since setup'):
        kit.validate()
    with pytest.raises(RuntimeError, match='KAHU_TABLES names no file'):
        kit.setup()


def test_peer_free_preflight_without_a_tree_refuses_plainly(cache, monkeypatch, capsys):
    import interop_kit
    from single_impl import hfmodem
    monkeypatch.setattr(interop_kit, 'ROOT', None)
    assert hfmodem.main('hobby', ['preflight']) == 2
    assert capsys.readouterr().err.strip() == 'hobby: set HFMODEM_TREE, and HFMODEM_COMMIT for an own commit, as at setup'


def test_peer_free_throughput_needs_a_pipe_that_answers_flow(cache, tree, monkeypatch):
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    from sweep_backends import saturation_capability
    monkeypatch.setattr(hfmodem.Kit, 'drive', measured)
    kit = hfmodem.Kit('hobby')
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hobby'], pipe(flow=False)))
    recorded = kit.setup()
    assert recorded['flow_probe']['request'] == 'FLOW 0' and recorded['flow_probe']['reply'] is None
    assert 'unknown staged pipe request' in recorded['flow_probe']['stderr']
    ready = kit.descriptor()
    assert ready['status'] == 'ready' and recorded['staged_seam'] == f"hfmodem.{HFMODEM['hobby']}.staged_pipe"
    assert ready['worker']['argv'][1:] == ['-P', '-s', '-B', str(ROOT/'single_impl/hfmodem_station.py'), 'hobby', '500=1.0,1200=1.0,2300=1.0',
                                           '{bandwidth_hz}', '{call}', '{remote}', '{registered}', '{compression}']
    assert saturation_capability('data2g/1.0', 'hobby', ready)['reason_code'] == 'native-flow-unavailable'
    assert kit.throughput(recorded)['reason_codes'] == ['native-flow-unavailable']
    # The text names FLOW, but this pipe never answers it.
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hobby'], pipe(flow=False, tail="# 'FLOW'\ndef flow(self):\n    pass\n")))
    assert not kit.setup()['staged_flow']
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hobby'], pipe()))
    recorded = kit.setup()
    assert recorded['flow_probe']['reply'] == ['FLOW 0 0 0 0 0 0']
    contract = saturation_capability('data2g/1.0', 'hobby', kit.descriptor())
    assert contract['status'] == 'ready' and contract['semantics'] == 'aggregate-host-pending-excludes-arq/1'
    assert kit.throughput(recorded)['eligible']


def launch(tmp_path, commit, gains=None, *arguments, kit='osprey'):
    """A station launched as sweeps launch it, from the worker a receipt with these drive gains gives.

    gains maps widths to gains, missing ones 1; None is setup's native drive; a str replaces the argv table."""
    from single_impl import hfmodem
    from single_impl.contracts import KITS
    calibration = None if gains is None or isinstance(gains, str) else dict(
        policy=hfmodem.DRIVE_POLICY, status='measured',
        widths={str(w): dict(gain=gains.get(str(w), 1.)) for w in KITS[kit]['settings']})
    worker = hfmodem.Kit(kit).worker(dict(implementation=dict(selection='own-commit', commit=commit),
                                          staged_flow=True, calibration=calibration))
    if isinstance(gains, str):
        worker['argv'][worker['argv'].index('native')] = gains
    return hfmodem.Kit(kit).station(worker, tmp_path/'station', *(arguments or ('500', 'N0CALL', 'N1CALL', 'true', 'OFF')))


def test_peer_free_station_runs_the_selected_commits_pipe(tree, tmp_path, monkeypatch):
    from single_impl.contracts import HFMODEM
    commit = seam(tree, HFMODEM['hobby'], 'import os, sys\n\n\ndef main(argv):\n'
                  '    print(__file__, *argv, *sorted(k for k in os.environ if k.startswith("HFMODEM_")), file=sys.stderr)\n'
                  '    return 3\n')
    monkeypatch.setenv('HFMODEM_EXAMPLE', 'not for the station')
    run = launch(tmp_path, commit, kit='hobby')
    _, err = run.communicate(timeout=60)
    assert run.returncode == 3, err
    origin, *argv = err.decode().split()
    assert Path(origin).is_relative_to(tree)
    assert argv == ['500', 'N0CALL', 'N1CALL', 'true', 'OFF', 'HFMODEM_COMMIT', 'HFMODEM_TREE']
    refused = launch(tmp_path, 'f'*40, kit='hobby')
    _, err = refused.communicate(timeout=60)
    assert refused.returncode != 0 and 'must match HFMODEM_COMMIT' in err.decode()


def plan(**changes):
    value = dict(schema='hfinterop.sweep/1', protocol='example/1', stations=['peer-a', 'peer-b'],
                 pairs=[['peer-a', 'peer-b']], callers=['A'], bandwidths_hz=[500],
                 bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                 root_seed_hex='00000000000000000000000020261224', replicates=1,
                 realization_group='fixture/1', disk_budget_bytes=1000000000,
                 channel=dict(models=['identity/1'], noise_enabled=False))
    return value | changes


@pytest.fixture
def stations(fictional, cache, tree, monkeypatch):
    """The fictional kits as hfmodem kits of one own commit, behind the real Kit setup, validate and descriptor."""
    from single_impl import hfmodem
    for kit in ('peer-a', 'peer-b', 'peer-c'):
        monkeypatch.setitem(hfmodem.HOSTS, kit, dict(kind='vara'))
        monkeypatch.setitem(sys.modules, f'{kit}_paths', hfmodem.Kit(kit))
    def select(text):
        monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, 'example', text))
        for kit in ('peer-a', 'peer-b', 'peer-c'):
            hfmodem.Kit(kit).setup()
    # Setup's FLOW probe launches a station process, which cannot see these fictional kits.
    monkeypatch.setattr(hfmodem.Kit, 'probe', lambda self, recorded: dict(staged_flow=False, flow_probe=None))
    monkeypatch.setattr(hfmodem.Kit, 'drive', measured)
    select(pipe(flow=False))
    return select


def test_peer_free_station_answers_flow(tree, tmp_path):
    import struct
    from single_impl.contracts import HFMODEM
    for stray in (False, True):
        out, err = launch(tmp_path, seam(tree, HFMODEM['osprey'], pipe(stray=stray))).communicate(b'FLOW 0\n', timeout=60)
        size, = struct.unpack('<I', out[:4])
        assert out[4:] == b'FLOW 0 0 0 0 0 0\n' and size == len(out)-4, err
    assert b'stray bytes on fd 1' in err


def test_peer_free_setup_refuses_a_pipe_the_station_cannot_launch(cache, tree, monkeypatch):
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hobby'], 'def main(argv, owner):\n    return 0\n'))
    with pytest.raises(RuntimeError, match='has no main.argv. for hfmodem_station.py to run'):
        hfmodem.Kit('hobby').setup()


def test_peer_free_git_failure_is_not_an_absent_seam(cache, tree, monkeypatch):
    from single_impl import hfmodem
    with pytest.raises(subprocess.CalledProcessError):
        hfmodem.Kit('hobby').current(dict(selection='own-commit', release=None, commit='f'*40, label='x'))


def test_peer_free_receipt_without_a_selection_is_refused_plainly(cache, tree, monkeypatch):
    from single_impl import hfmodem
    monkeypatch.setenv('HFMODEM_COMMIT', git(tree, 'rev-parse', 'HEAD'))
    kit = hfmodem.Kit('hobby')
    recorded = kit.setup()
    del recorded['implementation']
    kit.receipt.write_text(json.dumps(recorded))
    with pytest.raises(RuntimeError, match='the setup receipt names no hfmodem selection'):
        kit.validate()


def staged(station, until, at=0, send_at=None):
    """Drive a station as the bench does, block by block; its events and TX PCM. send_at: a HOST SEND's block."""
    import struct
    import numpy as np
    events, pcm, end = [], [], None
    def ask(line):
        station.stdin.write(line.encode()+b'\n')
        station.stdin.flush()
        head = station.stdout.read(4)
        assert len(head) == 4, station.stderr.read().decode()
        size, = struct.unpack('<I', head)
        got = station.stdout.read(size).decode().splitlines()
        events.extend(got)
        return got
    while at < until:
        for stage in ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS'):
            ask(f'STAGE {at} {stage} 0')
            if stage == 'HOST' and at == send_at:
                ask(f'HOST {at} 0 SEND 00')
        ack, = (e.split()[2] for e in ask(f'BARRIER {at}') if e.startswith('BARRIER-ACK '))
        count = 480 if ack == 'none' else min(480, int(ack)-at)
        ask(f'TX {at} {count}')
        pcm.append(np.frombuffer(station.stdout.read(8*count), '<f8'))
        at += count
    station.stdin.close()
    rest = station.stdout.read()
    while rest:
        size, = struct.unpack('<I', rest[:4])
        events.extend(rest[4:4+size].decode().splitlines())
        rest = rest[4+size:]
    assert station.wait(60) == 0, station.stderr.read()
    return events, np.concatenate(pcm)


def test_peer_free_bursts_go_out_at_the_receipts_fixed_drive(tree, tmp_path):
    import numpy as np
    from single_impl.contracts import HFMODEM
    from sweep_runner import transmit_findings, transmit_level
    tone = np.sin(2*np.pi*np.arange(1200)/48)
    hot, hotter, over = np.r_[np.zeros(96), .5*tone], .6*tone, 1.2*tone
    gain = .12/(.55/np.sqrt(2))
    commit = seam(tree, HFMODEM['osprey'], pipe(bursts=(hot.tolist(), hotter.tolist(), over.tolist())))
    events, pcm = staged(launch(tmp_path, commit, {'500': gain}), 7200)
    levels = [transmit_level(e) for e in events if e.startswith('TX-LEVEL ')]
    assert [e.split()[0] for e in events if e.startswith(('PTT ', 'TX-LEVEL '))] == ['PTT', 'PTT', 'TX-LEVEL']*3
    first, second, third = levels
    assert (first['start_sample'], first['samples']) == (0, len(hot)) and second['samples'] == len(hotter)
    assert first['native_peak'] == pytest.approx(.5) and first['native_active_rms'] == pytest.approx(.5/np.sqrt(2), rel=1e-3)
    assert all(level['gain'] == gain for level in levels)
    assert first['levelled_active_rms'] == pytest.approx(.12*.5/.55, rel=1e-3)
    assert second['levelled_active_rms'] == pytest.approx(.12*.6/.55, rel=1e-3)
    for level in levels:
        burst = pcm[level['start_sample']:level['start_sample']+level['samples']]
        assert np.sqrt(np.mean(burst[burst != 0]**2)) == pytest.approx(level['levelled_active_rms'])
    assert np.max(np.abs(pcm)) == pytest.approx(1.2*gain, rel=1e-3) and not pcm[:96].any()
    assert transmit_findings(dict(A=levels)) == [dict(finding='native-pcm-at-or-above-full-scale', endpoint='A', **third)]


def test_peer_free_a_timer_inside_a_burst_leaves_the_drive_fixed(tree, tmp_path):
    import numpy as np
    from single_impl.contracts import HFMODEM
    from sweep_runner import transmit_level
    burst = np.r_[.05*np.ones(240), .5*np.ones(960)]
    commit = seam(tree, HFMODEM['osprey'], pipe(bursts=(burst.tolist(),), timer=240))
    events, pcm = staged(launch(tmp_path, commit, {'500': .3}), 1920)
    np.testing.assert_allclose(pcm[:1200], .3*burst)
    level, = (transmit_level(e) for e in events if e.startswith('TX-LEVEL '))
    assert (level['samples'], level['gain']) == (1200, .3)


def test_peer_free_replies_written_in_pieces_are_forwarded_whole(tree, tmp_path):
    import numpy as np
    from single_impl.contracts import HFMODEM
    burst = .5*np.ones(700)
    commit = seam(tree, HFMODEM['osprey'], pipe(bursts=(burst.tolist(),), pieces=True))
    events, pcm = staged(launch(tmp_path, commit, {'500': .2}), 1440)
    np.testing.assert_allclose(pcm[:700], .1)
    assert not pcm[700:].any()
    assert sum(e.startswith('TX-LEVEL ') for e in events) == 1


@pytest.mark.parametrize('back_to_back', [True, 'rekey'])
def test_peer_free_bursts_back_to_back_and_one_open_at_the_end_are_each_levelled(tree, tmp_path, back_to_back):
    import numpy as np
    from single_impl.contracts import HFMODEM
    from sweep_runner import transmit_level
    first, second, third = .5*np.ones(480), .25*np.ones(960), .4*np.ones(4800)
    commit = seam(tree, HFMODEM['osprey'], pipe(bursts=(first.tolist(), second.tolist(), third.tolist()), back_to_back=back_to_back))
    events, pcm = staged(launch(tmp_path, commit, {'500': .2}), 2400)
    lines = [e for e in events if e.startswith(('PTT ', 'TX-LEVEL '))]
    keyed = ['PTT ON', 'PTT OFF', 'TX-LEVEL'] if back_to_back is True else ['PTT ON', 'TX-LEVEL']
    assert [e.split()[0]+(' '+e.split()[1] if e.startswith('PTT') else '') for e in lines] == keyed*2+['PTT ON', 'TX-LEVEL']
    levels = [transmit_level(e) for e in lines if e.startswith('TX-LEVEL ')]
    assert [(l['start_sample'], l['samples'], l['native_peak']) for l in levels] == [
        (0, 480, .5), (480, 960, .25), (1440, 960, .4)]
    np.testing.assert_allclose(pcm, .2*np.r_[first, second, third[:960]])


def test_peer_free_pcm_before_the_first_burst_is_driven_too(tree, tmp_path):
    import numpy as np
    from single_impl.contracts import HFMODEM
    commit = seam(tree, HFMODEM['osprey'], pipe(idle=.01))
    _, pcm = staged(launch(tmp_path, commit, {'500': .5}), 960)
    np.testing.assert_allclose(pcm, .005)
    _, pcm = staged(launch(tmp_path, commit), 960)
    np.testing.assert_allclose(pcm, .01)


def test_peer_free_station_refuses_text_stdout_and_a_short_rx(tree, tmp_path):
    from single_impl.contracts import HFMODEM
    commit = seam(tree, HFMODEM['osprey'], 'def main(argv):\n    print("ready")\n    return 0\n')
    run = launch(tmp_path, commit, {})
    _, err = run.communicate(timeout=60)
    assert run.returncode == 2 and 'the pipe wrote text to stdout' in err.decode()
    run = launch(tmp_path, seam(tree, HFMODEM['osprey'], pipe()), {})
    _, err = run.communicate(b'STAGE 0 RX 10\n'+bytes(40), timeout=60)
    assert run.returncode == 2 and 'stdin ended inside the RX PCM of STAGE 0 RX 10' in err.decode()


def test_peer_free_station_needs_a_drive_gain_for_its_width(tree, tmp_path):
    import numpy as np
    from single_impl.contracts import HFMODEM
    commit = seam(tree, HFMODEM['osprey'], pipe(bursts=(np.ones(10).tolist(),)))
    run = launch(tmp_path, commit, '2300=1.0')
    _, err = run.communicate(timeout=60)
    assert run.returncode == 2 and 'no fixed drive gain for 500 Hz in 2300=1.0' in err.decode()


def test_peer_free_effective_snr_follows_the_level_sent():
    from sweep_runner import effective_snr
    cell = dict(channel=dict(snr_db=20, noise_enabled=True), reverse_channel=dict(snr_db=10, noise_enabled=True))
    levels = effective_snr(dict(A=[dict(levelled_active_rms=.24)], B=[dict(levelled_active_rms=.12)]), cell)
    assert levels['A'][0]['effective_snr_db'] == pytest.approx(20+6.0206, abs=1e-3)
    assert levels['B'][0]['effective_snr_db'] == 10
    behind = dict(cell, front_end=dict(model='example'))
    assert effective_snr(dict(A=[dict(levelled_active_rms=.24)]), behind)['A'][0]['effective_snr_db'] is None
    quiet = dict(channel=dict(snr_db=20, noise_enabled=False), reverse_channel=None)
    assert effective_snr(dict(A=[dict(levelled_active_rms=.3)]), quiet)['A'][0]['effective_snr_db'] is None


def contact(status='ok', reason=None, connected=True, peak=.9, clipped=0, nonfinite=0, keyed=True):
    """A drive contact's row, as execute returns it, with the fields the gain reads."""
    level = lambda clip: dict(clipping_count=clip, nonfinite_count=nonfinite)
    burst = dict(start_sample=0, samples=4800, native_peak=peak, native_active_rms=.4, gain=1., levelled_active_rms=.4)
    return dict(infrastructure_status=status, reason=reason, connected=connected, termination='delivery',
                cleanup_status='ok', workers=dict(A=dict(returncode=0), B=dict(returncode=0)),
                transmit_levels=dict(A=[burst, dict(burst, native_peak=.5, native_active_rms=.3)]) if keyed else {},
                channels={d: dict(levels=dict(tx=level(clipped), signal=level(clipped), noise=level(0), output=level(clipped),
                                              rx=level(clipped))) for d in ('A->B', 'B->A')})


def test_peer_free_drive_gain_comes_from_a_clean_or_natively_clipped_contact():
    from single_impl import hfmodem
    kit = hfmodem.Kit('osprey')
    clean = kit.gain(500, contact())
    assert clean['gain'] == pytest.approx(.12/.35) and clean['contact']['infrastructure_status'] == 'ok'
    assert clean['contact']['native_full_scale_bursts'] == []
    clipped = kit.gain(2300, contact('invalid-channel', 'clipping or nonfinite samples', peak=1.155, clipped=7))
    assert clipped['gain'] == pytest.approx(.12/.35)
    assert clipped['contact']['infrastructure_status'] == 'invalid-channel'
    assert clipped['contact']['clipping_counts']['A->B'] == dict(tx=7, signal=7, noise=0, output=7, rx=7)
    assert [b['native_peak'] for b in clipped['contact']['native_full_scale_bursts']] == [1.155]


@pytest.mark.parametrize('row, problem', [
    (contact(connected=False), 'it did not connect'),
    (contact(keyed=False), 'it keyed no bursts'),
    (contact('station-fault', 'adapter exited'), 'station-fault: adapter exited'),
    (contact('harness-defect', 'missing native round demand capture'), 'harness-defect: missing native round demand capture'),
    (contact('timeout', 'cell wall watchdog'), 'timeout: cell wall watchdog'),
    (contact('invalid-channel', 'barrier left work due at the current sample'), 'invalid-channel: barrier left work'),
    (contact('invalid-channel', 'clipping or nonfinite samples', clipped=3), 'invalid-channel: clipping'),
    (contact('invalid-channel', 'clipping or nonfinite samples', peak=1.2, clipped=3, nonfinite=1), 'invalid-channel: clipping'),
])
def test_peer_free_drive_contact_that_sets_no_gain_is_refused(row, problem):
    from single_impl import hfmodem
    with pytest.raises(RuntimeError, match=f'osprey: the 500 Hz drive contact sets no gain; {problem}'):
        hfmodem.Kit('osprey').gain(500, row)


def test_peer_free_setup_fixes_the_drive_from_a_clean_contact(cache, tree, monkeypatch):
    import numpy as np
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    tone = np.sin(2*np.pi*np.arange(4800)/48)
    bursts = [a*tone for a in (.3, .5, .9)]
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hfmodem-aether'],
                                              pipe(bursts=[b.tolist() for b in bursts], answers=tree.parent/'box')))
    kit = hfmodem.Kit('hfmodem-aether')
    calibration = kit.setup()['calibration']
    assert {w['contact']['termination'] for w in calibration['widths'].values()} == {'delivery'}
    assert (calibration['policy'], calibration['status'], calibration['target_rms']) == ('fixed-drive-active-rms-012/1', 'measured', .12)
    assert set(calibration['widths']) == {'500', '2300'}
    for width in calibration['widths'].values():
        measured = [b['native_active_rms'] for b in width['bursts']]
        assert measured and width['native_active_rms_median'] == pytest.approx(np.median(measured))
        assert width['gain'] == pytest.approx(.12/width['native_active_rms_median'])
    described = kit.descriptor()
    assert described['calibration'] == calibration
    gains = ','.join(f"{w}={calibration['widths'][w]['gain']!r}" for w in ('500', '2300'))
    assert described['worker']['argv'][1:4] == ['-P', '-s', '-B'] and described['worker']['argv'][6] == gains
    assert described['worker']['environment'] == dict(HFMODEM_TREE=str(tree), HFMODEM_COMMIT=os.environ['HFMODEM_COMMIT'])
    recorded = json.loads(kit.receipt.read_text())
    recorded['calibration'] = dict(policy='fixed-drive-active-rms-012/1', status='measuring')
    kit.receipt.write_text(json.dumps(recorded))
    with pytest.raises(RuntimeError, match='setup did not finish measuring the drive'):
        kit.validate()


def test_peer_free_a_drive_contact_that_crashed_after_clipping_sets_no_gain(cache, tree, monkeypatch):
    import numpy as np
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    hot = 1.2*np.sin(2*np.pi*np.arange(4800)/48)
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['hfmodem-aether'],
                                              pipe(bursts=[hot.tolist()], answers=tree.parent/'box', dies_at=72000)))
    with pytest.raises(RuntimeError, match='hfmodem-aether: the 500 Hz drive contact sets no gain; it ended in '):
        hfmodem.Kit('hfmodem-aether').setup()


@pytest.mark.parametrize('change, refusal', [
    (lambda c: c.update(policy='per-burst-active-rms-012/1'), 'setup did not finish measuring the drive'),
    (lambda c: c['widths'].pop('2300'), 'setup did not finish measuring the drive'),
    (lambda c: c['widths']['500'].update(gain=float('inf')), 'setup did not finish measuring the drive'),
    (lambda c: c['widths']['500'].update(gain=0.), 'setup did not finish measuring the drive'),
])
def test_peer_free_validate_needs_a_whole_drive_measurement(cache, tree, monkeypatch, change, refusal):
    from single_impl import hfmodem
    from single_impl.contracts import HFMODEM
    monkeypatch.setattr(hfmodem.Kit, 'drive', measured)
    monkeypatch.setenv('HFMODEM_COMMIT', seam(tree, HFMODEM['osprey'], pipe()))
    kit = hfmodem.Kit('osprey')
    recorded = kit.setup()
    change(recorded['calibration'])
    kit.receipt.write_text(json.dumps(recorded))
    with pytest.raises(RuntimeError, match=refusal):
        kit.validate()


def test_peer_free_validate_refuses_a_release_tag_moved_since_setup(cache, tree, monkeypatch):
    from single_impl import hfmodem
    head = git(tree, 'rev-parse', 'HEAD')
    git(tree, 'tag', 'v0.10.3')
    monkeypatch.setattr(hfmodem, 'published', lambda tag=hfmodem.PIN: head)
    kit = hfmodem.Kit('hobby')
    assert kit.setup()['implementation']['selection'] == 'release'
    kit.validate()
    moved = git(tree, 'commit-tree', '-p', head, '-m', 'example', f'{head}^{{tree}}')
    git(tree, 'tag', '-f', 'v0.10.3', moved)
    with pytest.raises(RuntimeError, match="setup selected v0.10.3 at .*; the checkout's tag names another commit"):
        kit.validate()


def test_peer_free_revalidate_covers_the_applied_drive(stations, cache):
    from interop_sweep import expand
    from sweep_backends import revalidate
    cell, = expand(plan())['cells']
    assert all('500=1.0' in e['worker']['argv'][6] for e in cell['resolved']['endpoints'])
    receipt = cache/'peer-a'/'build.json'
    recorded = json.loads(receipt.read_text())
    recorded['calibration']['widths']['500']['gain'] = 2.
    receipt.write_text(json.dumps(recorded))
    with pytest.raises(ValueError, match='changed since plan expansion'):
        revalidate(cell)


def test_peer_free_fixture_cross_pair_runs_through_revalidate(stations):
    from interop_sweep import expand
    from sweep_backends import revalidate
    cell, = expand(plan())['cells']
    assert (cell['a'], cell['b'], cell['pair_kind'], cell['interop']) == ('peer-a', 'peer-b', 'mixed', 'exercised')
    assert cell['capability']['status'] == 'ready' and cell['capability']['reason_code'] is None
    commit = os.environ['HFMODEM_COMMIT']
    assert [e['implementation']['label'] for e in cell['resolved']['endpoints']] == [f'hfmodem own commit {commit}']*2
    revalidate(cell)
    stations(pipe(flow=False, tail='# another commit\n'))
    with pytest.raises(ValueError, match='changed since plan expansion'):
        revalidate(cell)


def test_peer_free_mixed_cell_names_the_endpoint_that_blocks(stations, tmp_path, monkeypatch):
    from interop_sweep import expand
    from single_impl import hfmodem
    monkeypatch.setitem(hfmodem.HFMODEM, 'peer-b', 'absent')
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE', str(tmp_path/'elsewhere'))
    for kit in ('peer-a', 'peer-b'):
        monkeypatch.setitem(sys.modules, f'{kit}_paths', hfmodem.Kit(kit))
        hfmodem.Kit(kit).setup()
    cell, = expand(plan())['cells']
    assert cell['capability']['status'] == 'not-applicable'
    assert cell['capability']['endpoint'] == 'peer-b' and cell['capability']['reason_code'] == 'staged-seam-required'
    reason = cell['capability']['reason']
    assert reason.startswith('peer-b: Sweeps need hfmodem.absent.staged_pipe')
    assert reason.endswith('; adapter lacks staged sample barriers; paced STEP is excluded from deterministic sweeps')
    assert reason.count('Sweeps need') == 1
    assert cell['resolved']['clock'] == 'staged-sample/1'


def test_peer_free_unready_cell_without_a_blocking_endpoint_has_a_code(stations, monkeypatch):
    from interop_sweep import expand
    from single_impl import hfmodem
    described = hfmodem.Kit.descriptor
    monkeypatch.setattr(hfmodem.Kit, 'descriptor', lambda self, *a: dict(
        described(self, *a), bandwidths_hz=[2300] if self.name == 'peer-b' else [500, 2300]))
    cell, = expand(plan())['cells']
    assert cell['capability'] == dict(status='not-applicable', reason='requested bandwidth unavailable at an endpoint',
                                      reason_code='bandwidth-unavailable')


def test_peer_free_fixture_plan_refuses_another_version(stations):
    from interop_sweep import expand
    from single_impl.contracts import Refused
    with pytest.raises(Refused, match='example version differs: the plan speaks 1; peer-c speaks 2'):
        expand(plan(stations=['peer-a', 'peer-c'], pairs=[['peer-a', 'peer-c']]))


def test_peer_free_report_families_group_implementations():
    from modem_report import families
    families.cache_clear()
    found = families()
    assert found['mercury/1.9.28-rev0'] == ('mercury', 'osprey')
    assert found['data2g/1.0'] == ('data2g', 'hobby')
    assert found['aether/link-13'] == ('aether', 'hfmodem-aether')
    assert found['ion/hf/f063c1b64881f3649b461c533176a9c30ed0794e'] == ('ion', 'hfmodem-ion')



class Grid:
    """A fixture endpoint that only resolves its own sample quantum, like a native 8 kHz seam.

    It refuses any interval that is off its grid or crosses its pending event, as a
    staged pipe does, keys a new level at each of its events and decodes a byte at each RX."""
    descriptor = {'worker': {}}

    def __init__(self, quantum, events, code):
        self.sample_quantum, self.events, self.code = quantum, events, code
        self.now = self.frozen = 0
        self.next_event = self.first_delivery_sample = None
        self.heard, self.commands, self.staged, self.decoded = [], [], [], []
        self.got = bytearray()

    def level(self, at):
        return self.code+sum(e <= at for e in self.events)

    def pull_tx(self, count, at):
        assert at == self.now == self.frozen and at % self.sample_quantum == count % self.sample_quantum == 0
        assert self.next_event is None or at+count <= self.next_event, 'TX interval crosses a pending native event'
        self.frozen = at+count
        return np.full(count, float(self.level(at)))

    def stage(self, stage, at, samples=None):
        assert at % self.sample_quantum == 0
        if stage == 'COMPLETE':
            assert at == self.frozen
            self.start, self.now = self.now, at
            self.staged.append(at)
        if stage == 'RX':
            assert len(samples) == at-self.start
            self.heard.append(samples)
            if len(samples):
                self.got.append(len(self.decoded) % 256)
                self.decoded.append(at)

    def command(self, command, at):
        assert at == self.now
        self.commands.append(at)

    def barrier(self, at):
        self.next_event = min((e for e in self.events if e > at), default=None)


def swap():
    idle = SimpleNamespace(spec=SimpleNamespace(blackouts=[]))
    return SimpleNamespace(advance=lambda a, b: (b.copy(), a.copy()), ab=idle, ba=idle)


@pytest.mark.parametrize('quanta', [(1, 6), (6, 1), (5, 6)])
def test_peer_free_mixed_quanta_keep_each_endpoint_on_its_grid_and_deliver_every_sample(quanta):
    from sweep_runner import SampleClock
    a, b = quanta
    grid = lambda q, samples: sorted({(s//q+1)*q for s in samples})
    ends = dict(A=Grid(a, grid(a, [0, 1, 2, 6, 1002, 1003, 1008, 2399, 2400, 4790]), 100),
                B=Grid(b, grid(b, [4, 11, 1001, 1004, 2397, 4779]), 200))
    clock = SampleClock(ends, swap())
    returned = []
    while clock.now < 4800:
        clock.step(4800)
        returned.append(clock.now)
        for side in ends:
            clock.command(side, 'PING', clock.now)
    clock.finish()
    lcm = math.lcm(a, b)
    assert clock.now == 4800 and clock.quantum == lcm
    assert all(t % lcm == 0 and t in ends['A'].staged and t in ends['B'].staged for t in returned)
    for side, peer in (('A', 'B'), ('B', 'A')):
        assert ends[side].commands == returned
        heard = np.concatenate(ends[side].heard)
        assert np.array_equal(heard, [ends[peer].level(t) for t in range(4800)])


@pytest.mark.parametrize('quanta, terminal, common', [((1, 6), 1003, 1008), ((5, 6), 1005, 1020)])
def test_peer_free_mixed_quanta_hold_a_terminal_until_every_endpoint_is_staged(quanta, terminal, common):
    from sweep_runner import SampleClock, ProtocolEnd
    ends = dict(A=Grid(quanta[0], [terminal], 100), B=Grid(quanta[1], [], 200))
    checked, hooks = [], []
    def check():
        checked.append(clock.now)
        if ends['A'].now == terminal:
            raise ProtocolEnd('protocol-abort', clock.now, 'delivery-A->B')
    clock = SampleClock(ends, swap(), check=check, before_endpoint_host=lambda e, at: hooks.append(at),
                        after_round=lambda e, at: hooks.append(at))
    with pytest.raises(ProtocolEnd) as caught:
        while True:
            clock.step(4800)
    assert caught.value.sample == terminal and clock.now == common
    assert ends['A'].now == ends['B'].now == common
    assert max(checked) == terminal and max(hooks) < terminal
    assert ends['B'].decoded[-1] > terminal
    for end in ends.values():
        assert len(end.got) == sum(at <= terminal for at in end.decoded)
    for side in ends:
        clock.command(side, 'DISCONNECT', clock.now)
    clock.finish()
    assert ends['A'].commands == ends['B'].commands == [common]


@pytest.mark.parametrize('quanta', [(1, 1), (1, 6)])
def test_peer_free_a_terminal_during_a_pull_resumes_the_pulled_interval(quanta):
    from sweep_runner import SampleClock, ProtocolEnd
    ends = dict(A=Grid(quanta[0], [600], 100), B=Grid(quanta[1], [], 200))
    pull = ends['A'].pull_tx
    def pull_tx(count, at):
        armed.append(at == 480)
        return pull(count, at)
    ends['A'].pull_tx, armed = pull_tx, []
    def check():
        if armed and armed.pop():
            raise ProtocolEnd('protocol-abort', clock.now, 'delivery-A->B')
    clock = SampleClock(ends, swap(), check=check)
    clock.step(480)
    with pytest.raises(ProtocolEnd) as caught:
        clock.step(960)
    assert caught.value.sample == clock.now == 480
    with pytest.raises(ValueError, match='inside a frozen TX interval'):
        clock.command('B', 'PING', 480+clock.quantum)
    clock.step(clock.now+clock.quantum)
    assert clock.now == ends['A'].now == ends['B'].now == 600
    clock.step(clock.now+clock.quantum)
    assert clock.now == 600+clock.quantum


@pytest.mark.parametrize('quanta', [(1, 1), (1, 6)])
def test_peer_free_a_terminal_that_leaves_a_continuation_ends_the_step(quanta):
    from sweep_runner import SampleClock, ProtocolEnd
    class Continuing(Grid):
        descriptor = {'worker': {'same_sample_rounds': True}}
        continued = False
        def stage(self, stage, at, samples=None):
            super().stage(stage, at, samples)
            armed.append(stage == 'TIMERS' and at == 1003 and not self.continued)
        def barrier(self, at):
            super().barrier(at)
            if at == 1003 and not self.continued:
                self.continued, self.next_event = True, at
    ends = dict(A=Continuing(quanta[0], [1003], 100), B=Grid(quanta[1], [], 200))
    armed = []
    def check():
        if armed and armed.pop():
            raise ProtocolEnd('protocol-abort', clock.now, 'delivery-A->B')
    clock = SampleClock(ends, swap(), check=check)
    with pytest.raises(ProtocolEnd) as caught:
        while True:
            clock.step(4800)
    assert caught.value.sample == 1003


@pytest.mark.parametrize('quanta', [(1, 1), (1, 6)])
@pytest.mark.parametrize('error', [-1, 1])
def test_peer_free_a_pull_of_the_wrong_length_is_refused(quanta, error):
    from sweep_runner import SampleClock
    ends = dict(A=Grid(quanta[0], [1003], 100), B=Grid(quanta[1], [], 200))
    pull = ends['A'].pull_tx
    ends['A'].pull_tx = lambda count, at: pull(count, at)[:count+error] if error < 0 else np.append(pull(count, at), 0.)
    clock = SampleClock(ends, swap())
    with pytest.raises(ValueError, match='TX pull returned'):
        clock.step(4800)


def test_peer_free_mixed_quanta_admit_host_input_only_where_each_endpoint_is_staged():
    from sweep_runner import SampleClock
    ends = dict(A=Grid(1, [], 100), B=Grid(6, [], 200))
    clock = SampleClock(ends, swap())
    while clock.now < 996:
        clock.step(996)
    clock.command('A', 'PING', 1003)
    clock.step(4800)
    assert clock.now == 1008
    assert ends['A'].commands == [1003] and 1003 in ends['A'].staged and 1003 not in ends['B'].staged


def test_peer_free_shared_host_hooks_run_only_where_every_endpoint_is_staged():
    from sweep_runner import SampleClock
    ends = dict(A=Grid(1, [1003, 1005], 100), B=Grid(6, [], 200))
    clock = SampleClock(ends, swap())
    shared = []
    clock.before_host = lambda: shared.append(('before', clock.now))
    clock.after_host = lambda: shared.append(('after', clock.now))
    while clock.now < 996:
        clock.step(996)
    clock.step(4800)
    clock.finish()
    assert shared[-2:] == [('before', 1008), ('after', 1008)]
    assert all(at % 6 == 0 for _, at in shared)


def test_peer_free_mixed_quanta_need_one_bus_clock_and_a_dividing_quantum():
    from sweep_runner import SampleClock
    class Clocked(Grid):
        def bind_sample_clock(self, clock): pass
    station = SimpleNamespace(spec=SimpleNamespace(blackouts=[]), clock_enabled=True, clock_a=None, clock_b=None)
    with pytest.raises(ValueError, match='station clocks need one sample quantum'):
        SampleClock(dict(A=Clocked(1, [], 100), B=Clocked(6, [], 200)), SimpleNamespace(ab=station, ba=station))
    with pytest.raises(ValueError, match='sample quanta must divide the channel block'):
        SampleClock(dict(A=Grid(1, [], 100), B=Grid(7, [], 200)), swap())


def test_peer_free_a_held_terminal_ends_the_sweep_observation_at_its_sample(monkeypatch, tmp_path):
    import json
    import sweep_runner as runner
    from interop_sweep import expand
    from sweep_checks import plan
    class Endpoint(Grid):
        def __init__(self, descriptor, cell, side, root, emit):
            super().__init__(1 if side == 'A' else 6, [], 0)
            self.side, self.process = side, SimpleNamespace(returncode=0)
            self.cleanup_result, self.cleanup_status = dict(error=None, live_processes=0), 'ok'
            self.connected_sample = self.disconnected_sample = self.terminal_type = None
            self.sending = None
            peers[side] = self
        def level(self, at):
            return 0
        def command(self, command, at):
            super().command(command, at)
            if command == 'CONNECT':
                for peer in peers.values(): peer.connected_sample = at
            elif command.startswith('SEND '):
                self.sending, self.events = at, [at+3]
        def stage(self, stage, at, samples=None):
            if stage == 'RX' and self.side == 'B' and peers['A'].sending is not None and at > peers['A'].sending:
                self.got.extend(expected[len(self.got):len(self.got)+1])
                self.decoded.append(at)
            if stage == 'COMPLETE':
                self.start, self.now = self.now, at
                if self.side == 'A' and self.sending is not None and at == self.sending+3:
                    self.terminal_type = 'protocol-abort'
        def close(self): pass
    peers = {}
    cell = expand(plan())['cells'][0]
    cell['protocol'] = 'vara'
    for endpoint in cell['resolved']['endpoints']:
        endpoint['worker']['clock_contract'] = 'staged-sample/1'
    expected = runner.payload('A', cell['resolved']['scenario']['lengths'][0], 0)
    monkeypatch.setattr(runner, 'ProcessEndpoint', Endpoint)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    row = runner.execute(cell, tmp_path, 'test')
    sent = peers['A'].sending
    assert row['infrastructure_status'] == 'ok' and row['valid_protocol_observation'], row.get('reason')
    assert row['termination'] == 'protocol-abort' and row['terminal_sample'] == sent+3
    assert peers['B'].decoded and min(peers['B'].decoded) > sent+3
    transfer, = row['transfers']
    assert transfer['observed_until_sample'] == sent+3 and transfer['received_bytes'] == 0
    end = json.loads((tmp_path/'events.jsonl').read_text().splitlines()[-1])
    assert end['event'] == 'OBSERVATION-END' and end['sample'] == sent+3


def test_peer_free_a_held_terminal_ends_the_throughput_observation_at_its_sample(monkeypatch, tmp_path):
    import json
    import sweep_backends
    import throughput_runner as runner
    import synthetic_demand
    from throughput_plan import build_plans
    class Endpoint(Grid):
        def __init__(self, descriptor, cell, side, root, emit):
            super().__init__(1 if side == 'A' else 6, [], 0)
            self.side, self.connected_sample, self.disconnected_sample = side, None, None
            self.terminal_type, self.cleanup_status, self.admitted = None, 'ok', 0
            peers[side] = self
        def command(self, command, at):
            super().command(command, at)
            if command == 'CONNECT':
                for peer in peers.values(): peer.connected_sample = at
                peers['A'].events = [at+480*3+3]
        def stage(self, stage, at, samples=None):
            super().stage(stage, at, samples)
            self.got.clear()
            if stage == 'COMPLETE' and self.side == 'A' and at in self.events:
                self.terminal_type = 'link-failure'
        def level(self, at):
            return 0
        def snapshot(self, at):
            return dict(sample=at, host_pending=0, native_arq=0, native_free=16384, admitted=self.admitted)
        def offer(self, blob, offset, at):
            self.admitted += len(blob)
            return dict(accepted=len(blob), host_ack_sample=at, admission_sample=at)
        def close(self): pass
    peers = {}
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *a, **k: dict(
        status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500], source_receipt={}, calibration={},
        worker={'kind': 'synthetic', 'clock_contract': 'staged-sample/1'}))
    selection = [dict(protocol=p, stations=[p], pairs=[[p, p]], bandwidths_hz=[500]) for p in ('vara', 'ardop1')]
    cell = build_plans('characterize-hf/1', selection, disk_budget=70000000000, root_seed='0'*32,
                       smoke=True, smoke_cells=1)['plans'][0]['cells'][0]
    cell['caller'], cell['resolved']['directions'] = 'A', ['A->B']
    cell['resolved']['throughput_admissions'] = [dict(feeder=dict(native_round_demand=synthetic_demand.evidence(tmp_path)))]*2
    cell['resolved']['observation_samples'], cell['resolved']['capture_samples'] = 2*48000, 3*48000
    cell['resolved']['deadlines'].update(connect_seconds=.5, close_seconds=.1)
    cell['resolved']['workload'] = cell['resolved']['workload']|dict(post_close_seconds=.1)
    monkeypatch.setattr(runner, 'endpoint_class', lambda d: Endpoint)
    monkeypatch.setattr(runner, 'revalidate', lambda c: None)
    with synthetic_demand.registered():
        row = runner.observe(cell, tmp_path, 'fixture')
    terminal, = peers['A'].events
    assert row['infrastructure_status'] == 'ok' and row['valid_protocol_observation'], row.get('reason')
    assert terminal % 6 and row['termination'] == 'link-failure' and row['terminal_sample'] == terminal, row.get('reason')
    assert row['transfers'][0]['observed_until_sample'] == terminal
    events = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text().splitlines()]
    assert [e['sample'] for e in events if e.get('event') == 'OBSERVATION-END'] == [terminal]
