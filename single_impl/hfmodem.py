# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""hfmodem's Mercury, Data2G, Aether HF and Ion HF implementations, selected through HFMODEM_TREE.

The release pin is a public hfmodem tag. HFMODEM_COMMIT selects a developer's own
commit at HFMODEM_TREE instead, and every receipt names which of the two ran."""
import argparse
import json
import math
import os
from pathlib import Path
import statistics
import struct
import subprocess
import sys
import tempfile

import interop_kit
from interop_kit import cache, git, rig, selected_commit, sha256, source_identity, write_receipt
from single_impl.contracts import HFMODEM, KITS, admission, capability

PIN = 'v0.10.3'
SOURCE_URL = 'https://github.com/sstjohn/hfmodem'
STATION = Path(__file__).with_name('hfmodem_station.py')
THROUGHPUT_CAPABILITY = dict(status='ready', semantics='aggregate-host-pending-excludes-arq/1',
                             native_storage_bound=65536, encoded_storage_bound=67108864)
TARGET_RMS = .12
DRIVE_POLICY = 'fixed-drive-active-rms-012/1'
# A clean self-pair contact per width, short enough for setup.
DRIVE_CONTACT = dict(scenario='smoke-bidi', channel=dict(models=['identity/1'], noise_enabled=False))
# What setup measures by launching the pipe; validate compares everything else with the checkout.
FLOW_PROBE = 'FLOW 0'
PROBED = ('staged_flow', 'flow_probe', 'calibration')
# Kits whose setup is measuring drive in this process; their receipts are not yet final.
MEASURING = set()
HOSTS = {'osprey': dict(kind='vara', section='protocols.mercury', host='mercury', cmd_port=8400, data_port=8401),
         'hobby': dict(kind='vara', section='protocols.data2g', host='vara', cmd_port=8300, data_port=8301,
                       bandwidths=['BW500', 'BW1200', 'BW2300']),
         'hfmodem-aether': dict(kind='vara', section='protocols.aether'),
         'hfmodem-ion': dict(kind='vara', section='protocols.ion')}
# Files a seam reads through an environment variable. The station gets the variable, which its
# environment would otherwise drop, and the receipt binds the file, so a changed file needs setup again.
SEAM_FILES = {'hfmodem-ion': ('KAHU_TABLES',)}


def published(tag=PIN):
    """The commit the public repository's tag names, or None while the tag is unpublished."""
    lines = subprocess.run(['git', 'ls-remote', '--tags', SOURCE_URL, f'refs/tags/{tag}', f'refs/tags/{tag}^{{}}'],
                           capture_output=True, text=True, timeout=60, check=True).stdout.splitlines()
    refs = {ref: commit for commit, ref in (line.split('\t') for line in lines)}
    return refs.get(f'refs/tags/{tag}^{{}}') or refs.get(f'refs/tags/{tag}')


def release_commit():
    if interop_kit.ROOT is None:
        raise RuntimeError(f'set HFMODEM_TREE to a clean hfmodem checkout of tag {PIN}')
    try:
        return git(interop_kit.ROOT, 'rev-parse', '--verify', f'refs/tags/{PIN}^{{commit}}')
    except subprocess.CalledProcessError as error:
        raise RuntimeError(f'selected hfmodem checkout lacks tag {PIN}') from error


def selection():
    """The release tag once it is public, or HFMODEM_COMMIT as a developer's own commit."""
    if 'HFMODEM_COMMIT' in os.environ:
        commit = selected_commit(release_commit)
        return dict(selection='own-commit', release=None, commit=commit, label=f'hfmodem own commit {commit}')
    public = published()
    if public is None:
        raise RuntimeError(f'hfmodem {PIN} is not published yet; to test a local commit, '
                           'set HFMODEM_TREE to a clean checkout and HFMODEM_COMMIT to its commit')
    commit = selected_commit(release_commit)
    if commit != public:
        raise RuntimeError(f'local tag {PIN} names {commit}; the published tag names {public}')
    return dict(selection='release', release=PIN, commit=commit, label=f'hfmodem {PIN} {commit}')


class Kit:
    def __init__(self, name):
        self.name, self.package = name, HFMODEM[name]
        self.receipt = cache(name) / 'build.json'

    def seam(self):
        return f'hfmodem.{self.package}.staged_pipe'

    def files(self):
        paths = {name: Path(os.environ[name]).expanduser().resolve()
                 for name in SEAM_FILES.get(self.name, ()) if name in os.environ}
        # A file gone since setup reads as a change, which validate reports as one.
        return {name: dict(path=str(path), sha256=sha256(path) if path.is_file() else None) for name, path in paths.items()}

    def current(self, chosen):
        root = interop_kit.ROOT
        files = self.files()
        path = f'packages/hfmodem/hfmodem/{self.package}/staged_pipe.py'
        # ls-tree prints nothing for a path the commit lacks and fails for anything else.
        listed = git(root, 'ls-tree', '--name-only', chosen['commit'], '--', path)
        return dict(schema='hfinterop.hfmodem-kit/1', kit=self.name, protocol=KITS[self.name]['protocol'],
                    source_url=SOURCE_URL, source_pin=chosen['release'], source_root=str(root), implementation=chosen,
                    source_identity=source_identity(root), staged_seam=self.seam() if listed else None,
                    host=HOSTS[self.name], rig=rig(self.name), python=sys.executable,
                    **({'seam_files': files} if files else {}))

    def worker(self, recorded):
        """The sweep worker: its argv carries the drive gains the station applies, so plans and
        revalidation cover them, and its environment is all the station gets."""
        calibration = recorded.get('calibration') or {}
        gains = (','.join(f'{width}={float(calibration["widths"][str(width)]["gain"])!r}' for width in KITS[self.name]['settings'])
                 if calibration.get('status') == 'measured' else 'native')
        chosen = recorded['implementation']
        environment = dict(HFMODEM_TREE=str(interop_kit.ROOT),
                           **({'HFMODEM_COMMIT': chosen['commit']} if chosen['selection'] == 'own-commit' else {}),
                           **{name: file['path'] for name, file in recorded.get('seam_files', {}).items()})
        # -B: no bytecode in the selected checkout, which must stay clean. -P -s: nothing from
        # the working directory or user site-packages shadows the checkout's modules.
        return dict(kind='staged-pipe', host_stage=True, clock_contract='staged-sample/1', flow=recorded['staged_flow'],
                    environment=environment, environment_only=True,
                    argv=[sys.executable, '-P', '-s', '-B', str(STATION), self.name, gains,
                          '{bandwidth_hz}', '{call}', '{remote}', '{registered}', '{compression}'])

    def station(self, worker, home, *arguments, **options):
        """Launch the worker as a sweep's endpoint does, with arguments in place of its station settings."""
        from sweep_runner import worker_environment
        for name in ('home', 'config', 'cache', 'scratch'):
            (Path(home)/name).mkdir(parents=True, exist_ok=True)
        argv = [*worker['argv'][:worker['argv'].index('{bandwidth_hz}')], *arguments]
        return subprocess.Popen(argv, env=worker_environment(worker, Path(home)), cwd=Path(home)/'scratch',
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)

    def probe(self, recorded):
        """Launch the pipe as sweeps do and ask it for FLOW once; throughput runs only on a parsable reply."""
        worker = self.worker(dict(recorded, staged_flow=False, calibration=None))
        with tempfile.TemporaryDirectory() as home:
            shown = self.station(worker, home, '--launchable', text=True)
            _, err = shown.communicate(timeout=120)
            if shown.returncode:
                raise RuntimeError(f'{self.name}: {self.seam()} has no main(argv) for hfmodem_station.py to run: '
                                   + (err.strip().splitlines() or ['no output'])[-1])
            process = self.station(worker, home, str(KITS[self.name]['settings'][0]), 'N0CALL', 'N1CALL', 'true', 'OFF')
            try:
                out, err = process.communicate(FLOW_PROBE.encode()+b'\n', timeout=120)
            except subprocess.TimeoutExpired:
                process.kill()
                out, err = process.communicate()
        size = struct.unpack('<I', out[:4])[0] if len(out) >= 4 else None
        reply = out[4:4+size].decode('utf-8', 'replace').splitlines() if size is not None and len(out) >= 4+size else None
        flows = [line.split() for line in reply or () if line.startswith('FLOW ')]
        parsed = (len(flows) == 1 and len(flows[0]) == 7 and flows[0][1] == '0'
                  and all(field.lstrip('-').isdigit() for field in flows[0][1:]))
        return dict(staged_flow=parsed, flow_probe=dict(request=FLOW_PROBE, reply=reply,
                                                        stderr=None if parsed else err.decode('utf-8', 'replace')[-2000:]))

    def throughput(self, recorded):
        if recorded['staged_seam'] and recorded['staged_flow']:
            return dict(eligible=True, status='ready', reason_codes=[], surface=KITS[self.name]['surface'])
        return dict(admission(self.name), reason_codes=['staged-seam-required' if not recorded['staged_seam']
                                                         else 'native-flow-unavailable'])

    def drive(self):
        """One fixed gain per width: TARGET_RMS over the median native
        active RMS of the bursts in a clean self-pair contact."""
        from interop_sweep import expand
        from sweep_runner import execute
        widths = {}
        MEASURING.add(self.name)
        try:
            for width in KITS[self.name]['settings']:
                plan = expand(dict(schema='hfinterop.sweep/1', protocol=KITS[self.name]['protocol'], stations=[self.name],
                                   pairs='all-unordered-plus-self', callers=['A'], bandwidths_hz=[width],
                                   bandwidth_policy='forced-both', scenarios=[DRIVE_CONTACT['scenario']],
                                   root_seed_hex='0'*32, replicates=1, realization_group='hfmodem-drive/1',
                                   disk_budget_bytes=2_000_000_000, retention='all-audio',
                                   channel=DRIVE_CONTACT['channel']))
                cell, = plan['cells']
                with tempfile.TemporaryDirectory() as directory:
                    row = execute(cell, Path(directory), None)
                widths[str(width)] = self.gain(width, row)
        finally:
            MEASURING.discard(self.name)
        return dict(policy=DRIVE_POLICY, status='measured', target_rms=TARGET_RMS, active_mask='sample != 0',
                    contact=DRIVE_CONTACT, widths=widths)

    def gain(self, width, row):
        """The width's calibration entry from its drive contact, or a refusal. The contact runs at
        native level, so native PCM at full scale clips in the channel; that alone still sets a gain."""
        bursts = [dict(endpoint=side, **{k: burst[k] for k in ('start_sample', 'samples', 'native_peak', 'native_active_rms')})
                  for side, levels in row.get('transmit_levels', {}).items() for burst in levels if burst['native_active_rms']]
        clipped = {direction: {stage: level['clipping_count'] for stage, level in channel['levels'].items()}
                   for direction, channel in row.get('channels', {}).items()}
        nonfinite = sum(level['nonfinite_count'] for channel in row.get('channels', {}).values()
                        for level in channel['levels'].values())
        full_scale = [burst for burst in bursts if burst['native_peak'] >= 1]
        status = row['infrastructure_status']
        from interop_ipc import worker_ok
        # A clipping verdict replaces whatever status the row had, so the outcome is checked too.
        unfinished = ('it ended in ' + str(row['termination']) if row['termination'] != 'delivery'
                      else f'cleanup {row["cleanup_status"]}' if row['cleanup_status'] != 'ok'
                      else 'a worker exited or cleaned up badly' if not all(map(worker_ok, row['workers'].values()))
                      else None)
        native_clipping = (status == 'invalid-channel' and row.get('reason') == 'clipping or nonfinite samples'
                           and not nonfinite and full_scale and any(c['tx'] for c in clipped.values()))
        problem = ('it did not connect' if not row['connected'] else 'it keyed no bursts' if not bursts
                   else unfinished if unfinished else None if status == 'ok' or native_clipping
                   else f'{status}: {row.get("reason") or row["termination"]}')
        if problem:
            raise RuntimeError(f'{self.name}: the {width} Hz drive contact sets no gain; {problem}')
        median = statistics.median(b['native_active_rms'] for b in bursts)
        return dict(bursts=bursts, native_active_rms_median=median, gain=TARGET_RMS/median,
                    contact=dict(connected=row['connected'], termination=row['termination'], infrastructure_status=status,
                                 clipping_counts=clipped, native_full_scale_bursts=full_scale))

    def setup(self):
        chosen = selection()
        value = self.current(chosen)
        for name, file in value.get('seam_files', {}).items():
            if file['sha256'] is None:
                raise RuntimeError(f'{self.name}: {name} names no file: {file["path"]}')
        value.update(self.probe(value) if value['staged_seam'] else dict(staged_flow=False, flow_probe=None),
                     calibration=dict(policy=DRIVE_POLICY, status='measuring') if value['staged_seam'] else None)
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        write_receipt(self.receipt, value)
        if value['staged_seam']:
            value['calibration'] = self.drive()
            write_receipt(self.receipt, value)
        return value

    def validate(self):
        if interop_kit.ROOT is None:
            raise RuntimeError(f'{self.name}: set HFMODEM_TREE, and HFMODEM_COMMIT for an own commit, as at setup')
        try:
            recorded = json.loads(self.receipt.read_text())
        except (OSError, ValueError) as error:
            raise RuntimeError(f'{self.name}: run hfinterop --kit {self.name} setup') from error
        chosen = recorded.get('implementation')
        if not isinstance(chosen, dict) or chosen.get('selection') not in ('release', 'own-commit') or not chosen.get('commit'):
            raise RuntimeError(f'{self.name}: the setup receipt names no hfmodem selection; rerun hfinterop --kit {self.name} setup')
        commit = selected_commit(lambda: chosen.get('commit') or release_commit())
        if chosen.get('selection') == 'own-commit' and os.environ.get('HFMODEM_COMMIT') != commit:
            raise RuntimeError(f'{self.name}: setup selected own commit {commit}; set HFMODEM_COMMIT to it or rerun setup')
        if chosen.get('selection') == 'release' and 'HFMODEM_COMMIT' in os.environ:
            raise RuntimeError(f'{self.name}: setup selected {PIN}; unset HFMODEM_COMMIT or rerun setup')
        if chosen.get('selection') == 'release' and release_commit() != commit:
            raise RuntimeError(f'{self.name}: setup selected {PIN} at {commit}; the checkout\'s tag names another commit')
        if self.current(chosen) != {k: v for k, v in recorded.items() if k not in PROBED}:
            raise RuntimeError(f'{self.name}: hfmodem source or environment changed since setup; rerun setup')
        if recorded['staged_seam'] and self.name not in MEASURING and not self.measured(recorded.get('calibration')):
            raise RuntimeError(f'{self.name}: setup did not finish measuring the drive; rerun setup')
        return recorded

    def measured(self, calibration):
        """A finished drive measurement under this policy, with a finite positive gain for each width."""
        try:
            gains = [float(calibration['widths'][str(width)]['gain']) for width in KITS[self.name]['settings']]
        except (KeyError, TypeError, ValueError):
            return False
        return (calibration.get('policy') == DRIVE_POLICY and calibration.get('status') == 'measured'
                and sorted(calibration['widths']) == sorted(map(str, KITS[self.name]['settings']))
                and all(math.isfinite(gain) and gain > 0 for gain in gains))

    def selection(self):
        return interop_kit.selection(self.receipt)

    def descriptor(self, surface='adapter-default', receipt=None):
        if surface not in ('adapter-default', KITS[self.name]['surface']):
            raise ValueError(f'{self.name} exposes the core-session surface only')
        if receipt:
            raise ValueError(f'{self.name} requires local setup')
        recorded = self.validate()
        cap = capability(self.name)
        ready = recorded['staged_seam'] is not None
        return dict(status='ready' if ready else 'not-applicable', reason=None if ready else cap['reason'],
                    reason_code=None if ready else cap['reason_code'], surface=KITS[self.name]['surface'],
                    bandwidths_hz=KITS[self.name]['settings'], source_receipt=recorded, receipt_path=str(self.receipt),
                    explicit_receipt=False, implementation=recorded['implementation'],
                    calibration=recorded['calibration'],
                    worker=self.worker(recorded) if ready else None,
                    python=sys.executable)


def main(name, argv=None):
    os.environ.update(dict.fromkeys(interop_kit.CAPS, '1'))
    interop_kit.lower_priority()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['selftest']:
        import pytest
        return pytest.main(['--noconftest', '-p', 'no:cacheprovider',
                            str(interop_kit.INTEROP / 'cross_pair_checks.py'), *argv[1:]])
    p = argparse.ArgumentParser(description=f'{name}: hfmodem {KITS[name]["protocol"]} implementation')
    sub = p.add_subparsers(dest='command', required=True)
    for command in ('setup', 'preflight', 'capabilities', 'selftest'):
        sub.add_parser(command)
    args = p.parse_args(argv)
    kit = Kit(name)
    try:
        if args.command == 'setup':
            value = kit.setup()
            print(f'Ready: {name} at {value["implementation"]["label"]}'
                  + ('' if value['staged_seam'] else f'; sweeps need {kit.seam()}'))
        elif args.command == 'preflight':
            value = kit.validate()
            print(json.dumps(dict(kit=name, implementation=value['implementation'], staged_seam=value['staged_seam'],
                                  staged_flow=value['staged_flow'])))
        else:
            value = dict(KITS[name], host=HOSTS[name], seam=kit.seam(), clock=capability(name), throughput=admission(name))
            if interop_kit.ROOT is not None and kit.receipt.is_file():
                recorded, described = kit.validate(), kit.descriptor()
                value.update(implementation=recorded['implementation']['label'], throughput=kit.throughput(recorded),
                             clock=dict(value['clock'], status=described['status'], reason=described['reason'],
                                        reason_code=described['reason_code'],
                                        clock_contract=(described['worker'] or value['clock'])['clock_contract']))
            print(json.dumps(value, indent=2))
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0
