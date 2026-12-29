# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native component experiments; partial reader coverage never admits a kit."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from ardop.contracts import BANDWIDTHS, KITS
from ardop.demand_capture import SCHEMA, assess, cases, identity
from ardop.demand_inventory import inventory
from ardop.demand_audit import audit_complete, source_audit
from ardop.demand_matrix import declaration
from interop_kit import sha256
from interop_sweep import exclusive_json
from throughput_workload import HIGH

HERE = Path(__file__).resolve().parent
REFERENCES = dict(ardopcf=65536, besra=65535, m0lte=65535)
GAPS = {
    'ardopcf': [],
    'ardopb': [],
    'besra': [],
    'm0lte': [],
}


def ardopb_native_capacity(source):
    """Read the pinned HOST queue declaration and its link capacity wiring."""
    root = Path(source)/'shell'
    header = (root/'runtime.h').read_text()
    runtime = (root/'runtime.c').read_text()
    declarations = re.findall(r'\buint8_t\s+tx_queue\s*\[\s*(\d+)\s*\]\s*;', header)
    if len(declarations) != 1 or int(declarations[0]) <= 0:
        raise ValueError('native tx_queue declaration differs')
    if (len(re.findall(r'\brt->link\.tx_data\s*=\s*rt->tx_queue\s*;', runtime)) != 1 or
            len(re.findall(r'\brt->link\.tx_cap\s*=\s*sizeof\s*\(\s*rt->tx_queue\s*\)\s*;', runtime)) != 1):
        raise ValueError('native tx_cap wiring differs')
    return int(declarations[0])


def command(argv, log, **kwargs):
    with Path(log).open('xb') as output:
        subprocess.run(list(map(str, argv)), stdout=output, stderr=subprocess.STDOUT,
                       check=True, timeout=300, **kwargs)


def build_probe(kit, descriptor, out):
    raw = descriptor['source_receipt']
    source = Path(raw['source_copy'])
    if kit == 'besra':
        argv = [sys.executable, '-I', '-B', str(HERE/'besra_demand.py'), str(source)]
        return argv, dict(kind='python', runtime=raw['runtime'], toolchain=raw['toolchain'])
    compiler = raw['toolchain']['path']
    if kit == 'm0lte':
        for name, checksum in raw['artifacts'].items():
            if sha256(name) != checksum:
                raise ValueError('M0LTE descriptor build artifact differs: '+name)
        from xml.sax.saxutils import quoteattr, escape
        target = raw['toolchain']['framework']
        exclusive_json(out/'global.json', {'sdk': {'version': raw['toolchain']['sdk'], 'rollForward': 'disable'}})
        references = ''.join(f'<Reference Include={quoteattr(Path(p).stem)}><HintPath>{escape(p)}</HintPath></Reference>'
                             for p in raw['artifacts'] if p.endswith('.dll'))
        project = out/'Demand.csproj'
        project.write_text(f'<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
                           f'<TargetFramework>{target}</TargetFramework><ImplicitUsings>enable</ImplicitUsings>'
                           '<Nullable>enable</Nullable><EnableDefaultCompileItems>false</EnableDefaultCompileItems>'
                           '<NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup>'
                           f'<Compile Include={quoteattr(str(HERE/"m0lte/Demand.cs"))}/>{references}</ItemGroup></Project>')
        (out/'empty-feed').mkdir()
        environment = dict(os.environ, DOTNET_CLI_HOME=str(out/'dotnet-home'),
                           NUGET_PACKAGES=str(out/'nuget'), DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1')
        command([compiler, 'restore', project, '--source', out/'empty-feed'], out/'restore.log', cwd=out, env=environment)
        command([compiler, 'build', project, '--no-restore', '--disable-build-servers',
                 '-p:UseSharedCompilation=false', '-m:1', '-o', out/'bin'], out/'build.log', cwd=out, env=environment)
        executable = out/'bin/Demand.dll'
        artifacts = {str(p.resolve()): sha256(p) for p in (out/'bin').iterdir() if p.is_file()}
        return [compiler, str(executable)], dict(kind='managed', artifacts=artifacts, toolchain=raw['toolchain'])
    if sha256(compiler) != raw['toolchain']['sha256']:
        raise ValueError('selected native compiler changed')
    fixture = HERE/kit/'demand.c'
    if kit == 'ardopcf':
        names = 'ARDOPC ARDOPCommon ardopSampleArrays BusyDetect FEC FFT HostInterface Locator Modulate Packed6 RXO sdft SoundInput StationId txframe wav noise'.split()
        sources = [source/'src/common'/f'{n}.c' for n in names]
        sources += [source/'lib/rockliff/rrs.c', HERE/kit/'platform.c', HERE/kit/'display.c']
        flags = ['-std=gnu11', '-Wno-deprecated-declarations', '-Wno-pointer-sign',
                 '-Wno-incompatible-pointer-types', '-I'+str(source/'src'), '-I'+str(source/'lib')]
        from ardop.ardopcf_limits import payload_limit
        flags.append(f'-DBENCH_MAX_PAYLOAD={payload_limit(source)}')
    else:
        sources = [p for p in sorted((source/'core').glob('*/*.c')) if p != source/'core/link/link.c']
        sources += [source/'shell'/f'{n}.c' for n in ('host', 'telemetry', 'build')]
        sources.append(HERE/kit/'no_capture.c')
        flags = ['-std=c11', '-I'+str(source), '-I'+str(source/'core')]
    executable = out/'native-demand'
    argv = [compiler, '-O2', *flags, str(fixture), *map(str, sources), '-lm', '-o', str(executable)]
    command(argv, out/'build.log')
    return [str(executable)], dict(kind='c', argv=argv, compiler_sha256=sha256(compiler),
                                  artifacts={str(executable): sha256(executable)}, toolchain=raw['toolchain'])


def execute_case(argv, setting, mode, available, pattern, block, recording, *, directory, case=None):
    arguments = [setting, mode, available, pattern, block, int(recording)]
    if case is not None:
        arguments += [case['entry'], int(case['from_mode'], 16) if case['from_mode'] else -1,
                      int(case['window'] == 'partial')]
    result = subprocess.run([*argv, *map(str, arguments)],
                            capture_output=True, text=True, check=True, timeout=120,
                            cwd=directory)
    return json.loads(result.stdout)


def two_cases(execute, cases):
    """Bound both active work and buffered rows; publish in declared order."""
    pending = iter(cases)
    with ThreadPoolExecutor(max_workers=2) as pool:
        while pair := list(islice(pending, 2)):
            yield from pool.map(execute, pair)


def capture(argv, header, path):
    if header['provenance']['kit'] == 'm0lte':
        from ardop.m0lte_demand_capture import capture as capture_m0lte
        return capture_m0lte(argv, header, path)
    if header['provenance']['kit'] == 'besra':
        return capture_besra(argv, header, path)
    if header['provenance']['kit'] == 'ardopcf':
        return capture_ardopcf(argv, header, path)
    modes = {m['id']: m for m in header['modes']}
    rows = []
    with Path(path).open('x') as output:
        output.write(json.dumps(header, sort_keys=True)+'\n')
        work = [(case, bound) for case in cases(header['provenance']['kit'], header['modes'],
                                               header['reference_bytes'])
                if case['state'] == 'fresh' for bound in (HIGH, header['reference_bytes'])]
        def execute(item):
            case, bound = item
            available = bound if case['window'] == 'full' else 1
            args = (argv, header['setting_hz'], modes[case['mode']]['native_type'], available, case['pattern'])
            observed = execute_case(*args, 120, True, directory=Path(path).parent)
            baseline = execute_case(*args, 120, False, directory=Path(path).parent)
            perturbed = execute_case(*args, 127, True, directory=Path(path).parent)
            fingerprint = lambda row: {k: v for k, v in row.items() if k != 'events'}
            if fingerprint(observed) != fingerprint(baseline) or observed != perturbed:
                raise ValueError('native output/state or PCM block replay differs')
            return dict(observed, case=case, queue_bound=bound, available=available)

        for row in two_cases(execute, work):
            output.write(json.dumps(row, sort_keys=True)+'\n')
            output.flush()
            rows.append(row)
    return rows


def read_fingerprint(row):
    return [{k: v for k, v in e.items() if k not in ('at', 'stage')}
            for e in row['events'] if e['event'] == 'read']


def capture_ardopcf(argv, header, path):
    rows = []
    with Path(path).open('x') as output:
        output.write(json.dumps(header, sort_keys=True)+'\n')
        def execute(case):
            args = (argv, header['setting_hz'], int(case['mode'], 16),
                    case['bound'], case['pattern'])
            runs = [execute_case(*args, block, recording, directory=Path(path).parent, case=case)
                    for block, recording in ((120, True), (120, False), (127, True))]
            observed, baseline, perturbed = runs
            fingerprint = lambda row: {k: v for k, v in row.items() if k != 'events'}
            if fingerprint(observed) != fingerprint(baseline):
                raise ValueError(f'observation changed native PCM/state: {case}')
            for row in (observed, perturbed):
                row['case'] = case
                from ardop.demand_capture import interval
                interval(row)
            if (read_fingerprint(observed) != read_fingerprint(perturbed) or
                    any(observed[k] != perturbed[k] for k in
                        ('consumed_original', 'triggered_consumed', 'pcm_hash', 'actual_mode', 'tx_count'))):
                raise ValueError(f'native reads/demand/TX PCM changed with block size: {case}')
            return observed

        for observed in two_cases(execute, header['matrix']['cases']):
            output.write(json.dumps(observed, sort_keys=True)+'\n')
            output.flush()
            rows.append(observed)
    return rows


def capture_besra(argv, header, path):
    from ardop.besra_demand_capture import capture as capture_forked
    return capture_forked(argv, header, path)


def probe(kit, setting, directory):
    from sweep_backends import resolve
    out = Path(directory).resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = dict(schema='hfinterop.ardop-round-demand/1', protocol='ardop1', kit=kit,
                  setting_hz=setting, high=HIGH, reference_bytes=REFERENCES.get(kit),
                  coverage='incomplete', maximum_bytes=None, reason_code='native-round-demand-unverified')
    header = dict(schema=SCHEMA)
    try:
        descriptor = resolve('ardop1', kit, 'native-host-parser')
        if descriptor.get('status') != 'ready':
            raise ValueError(descriptor.get('reason') or 'endpoint is not ready')
        if kit == 'ardopb':
            capacity = ardopb_native_capacity(descriptor['source_receipt']['source_copy'])
            result['native_capacity'] = capacity
            result['provenance'] = identity(descriptor, setting, kit)
            if capacity <= HIGH:
                relation = 'equals' if capacity == HIGH else 'is below'
                result['gaps'] = [
                    f'pinned ardopb shell/runtime.h:110 tx_queue capacity {capacity} {relation} HIGH '
                    f'({HIGH}); shell/runtime.c:282-283 wires tx_queue to link.tx_cap, so no larger '
                    'reference queue is admissible and a full HIGH queue leaves no free native HOST space'
                ]
                exclusive_json(out/'round-demand.json', result)
                return result
            result['reference_bytes'] = max(HIGH+1, capacity-1)
        if kit in ('ardopcf', 'besra', 'm0lte'):
            audit_source, complete_audit = source_audit, audit_complete
            if kit == 'besra':
                from ardop.besra_demand_support import source_audit as audit_source, audit_complete as complete_audit
            if kit == 'm0lte':
                from ardop.m0lte_demand_support import source_audit as audit_source, audit_complete as complete_audit
                from ardop.m0lte_capacity import declaration as capacity_declaration
                capacity = capacity_declaration()
                result.update(native_capacity=capacity['native_capacity'], bench_capacity=capacity['bench_capacity'],
                              capacity_enforced_by=capacity['enforced_by'])
                header['capacity'] = capacity
            header['source_audit'] = audit_source(descriptor['source_receipt']['source_copy'])
            if not complete_audit(header['source_audit']):
                raise ValueError('native queue reference audit is incomplete; review the pinned allowlist')
        modes = inventory(kit, setting, descriptor['source_receipt']['source_copy'])
        argv, build = build_probe(kit, descriptor, out)
        header.update(provenance=identity(descriptor, setting, kit),
                      modes=modes, controls=[dict(mode=m['id'], consumed_original=0)
                                             for m in modes if m['kind'] == 'control'],
                      reference_bytes=result['reference_bytes'], setting_hz=setting,
                      build=build, gaps=list(GAPS[kit]))
        if kit == 'ardopcf':
            header['matrix'] = declaration(kit, modes, REFERENCES[kit])
            header['control_inventory_source'] = (
                'pinned ARDOPC.c FrameInfo/encoders, ARDOPC.h frame types and txframe.c/ARQ.c dispatch; '
                'all quality codes and connection bandwidth variants at every setting')
        if kit == 'besra':
            header['matrix'] = declaration(kit, modes, REFERENCES[kit])
            header['control_inventory_source'] = (
                'pinned Besra frame/frame.py catalog intersected with arq/session.py and arq/modem.py TX; '
                'all ACK/NAK qualities, ConReq/ConACK widths; excludes ConRejBusy/Ping/PingAck')
        if kit == 'm0lte':
            header['matrix'] = declaration(kit, modes, REFERENCES[kit])
            header['control_inventory_source'] = (
                'pinned ArdopFrameInfo/ArdopFrameCodec intersected with ArdopArqEngine TX producers; '
                'all 85 control types, including every ACK/NAK quality and connection bandwidth')
        if not header['controls']:
            header['gaps'].append('complete native control inventory is not yet established')
        first = capture(argv, header, out/'first.jsonl')
        capture(argv, header, out/'second.jsonl')
        result.update(assess(header, first))
        result.update(capture=dict(path=str(out/'first.jsonl'), sha256=sha256(out/'first.jsonl')),
                      replay=dict(path=str(out/'second.jsonl'), sha256=sha256(out/'second.jsonl')))
        if result['capture']['sha256'] != result['replay']['sha256']:
            result.update(coverage='incomplete', reason_code='native-round-demand-unverified')
            result['gaps'].append('native capture replay differs')
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        result['coverage'] = 'incomplete'
        if result.get('reason_code') is None:
            result['reason_code'] = 'native-round-demand-unverified'
        result['error'] = f'{type(exc).__name__}: {exc}'
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            result['native_stderr'] = exc.stderr
        # Preserve a partial journal for diagnosis without promoting its maximum.
        for name in ('first', 'second'):
            path = out/f'{name}.jsonl'
            if not path.exists():
                path.write_text(json.dumps(dict(header, error=result['error']), sort_keys=True)+'\n')
    exclusive_json(out/'round-demand.json', result)
    return result


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--protocol', choices=('ardop1',), required=True)
    parser.add_argument('--kit', choices=KITS, required=True)
    parser.add_argument('--bandwidth', choices=BANDWIDTHS, type=int, action='append', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    if len(set(args.bandwidth)) != len(args.bandwidth):
        parser.error('duplicate bandwidth')
    args.out.mkdir(parents=True, exist_ok=False)
    failed = False
    for setting in args.bandwidth:
        result = probe(args.kit, setting, args.out/f'ardop1-{args.kit}-{setting}')
        failed |= result['reason_code'] is not None
        print(json.dumps({k: result[k] for k in ('protocol', 'kit', 'setting_hz', 'coverage',
                                                'maximum_bytes', 'reason_code')}), flush=True)
        for row in result.get('review_differences', ()):
            print(json.dumps(dict(kit=args.kit, setting_hz=setting, **row)), flush=True)
    return 2 if failed else 0
