# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Preloaded, unexercised Besra parent; one fresh fork per native run."""
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time
import traceback

CHECKS = ((480, True), (480, False), (476, True))


def validate_runs(case, runs):
    from ardop.round_demand import read_fingerprint
    if len(runs) != 3:
        raise ValueError('Besra missing neutrality/block run')
    observed, baseline, perturbed = runs
    if baseline != {k: observed[k] for k in ('pcm_hash', 'state_hash', 'tx_count')}:
        raise ValueError(f'observation changed native PCM/state: {case}')
    from ardop.demand_capture import interval
    for row in (observed, perturbed):
        if row['case'] != case:
            raise ValueError('executed Besra case differs')
        interval(row)
    if (read_fingerprint(observed) != read_fingerprint(perturbed) or
            any(observed[k] != perturbed[k] for k in
                ('consumed_original', 'triggered_consumed', 'pcm_hash', 'actual_mode',
                 'tx_count', 'final_state', 'final_ranges', 'retained'))):
        raise ValueError(f'native reads/demand/TX PCM changed with block size: {case}')
    return observed


def capture(argv, header, path):
    path = Path(path)
    manifest = path.with_suffix('.demand-input.json')
    raw = path.with_suffix('.demand-native.jsonl')
    stderr = path.with_suffix('.demand-stderr.log')
    with manifest.open('x') as output:
        json.dump(dict(setting_hz=header['setting_hz'], cases=header['matrix']['cases']), output)
    rows = []
    with path.open('x') as output:
        output.write(json.dumps(header, sort_keys=True)+'\n')
        output.flush()
        # Each child has its own 120-second deadline; allow a full matrix here.
        with raw.open('x') as native, stderr.open('x') as errors:
            result = subprocess.run([*argv, str(manifest)], stdout=native, stderr=errors,
                                    cwd=path.parent)
        with raw.open() as native:
            for index, line in enumerate(native):
                if index >= len(header['matrix']['cases']):
                    raise ValueError('extra native Besra case')
                row = validate_runs(header['matrix']['cases'][index], json.loads(line))
                rows.append(row)
                output.write(json.dumps(row, sort_keys=True)+'\n')
                output.flush()
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, result.args, stderr=stderr.read_text())
        if len(rows) != len(header['matrix']['cases']):
            raise ValueError('missing native Besra cases')
    return rows


def preload(root):
    """Import exactly the adapter's packages and entry points, without a station."""
    import importlib
    root = Path(root).resolve()
    names = ('hfmodem', 'hfhost', 'creance')
    sys.path[:0] = [str(root/'packages'/name) for name in names]
    for name in names:
        module = importlib.import_module(name)
        if not Path(module.__file__).resolve().is_relative_to(root/'packages'/name):
            raise RuntimeError(f'{name} imported outside pinned source')
    for name in ('ardop.besra', 'hfmodem.besra.arq.modem',
                 'hfmodem.besra.host.server', 'hfmodem.besra.radio'):
        importlib.import_module(name)


def module_fingerprint():
    """Hash Besra globals/class data and refuse warmed caches or live resources.

    Includes FRAMES, ladders, GF tables, waveform templates and every imported
    Besra module's data. Code/type metadata and logging wiring are not data.
    The only non-Besra DSP table used by this fixture is core.cwid's Morse table.
    """
    import __future__
    import dataclasses
    from enum import Enum
    import hashlib
    import functools
    import inspect
    import logging
    import types
    import numpy as np

    def value(obj):
        if isinstance(obj, Enum):
            return [type(obj).__name__, value(obj.value)]
        if obj is None or isinstance(obj, (str, int, float, bool)):
            return obj
        if isinstance(obj, np.generic):
            return value(obj.item())
        if isinstance(obj, np.ndarray):
            if obj.dtype.hasobject:
                raise TypeError('object array in Besra module state')
            return [obj.dtype.str, list(obj.shape), hashlib.sha256(obj.tobytes()).hexdigest()]
        if isinstance(obj, (bytes, bytearray)):
            return {'bytes': bytes(obj).hex()}
        if isinstance(obj, dict):
            return sorted([[value(k), value(v)] for k, v in obj.items()], key=lambda x: json.dumps(x[0]))
        if isinstance(obj, (tuple, list)):
            return [value(v) for v in obj]
        if isinstance(obj, (set, frozenset)):
            return sorted([value(v) for v in obj], key=json.dumps)
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
            return {f.name: value(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
        if isinstance(obj, functools.partial):
            return dict(function=value(obj.func), args=value(obj.args), keywords=value(obj.keywords))
        if hasattr(obj, 'cache_info'):
            info = obj.cache_info()
            if info.hits or info.misses or info.currsize:
                raise ValueError('Besra parent cache was exercised')
            return {'empty_cache': list(info)}
        if isinstance(obj, type):
            if issubclass(obj, Enum):
                return {name: value(member) for name, member in obj.__members__.items()}
            if obj.__module__.startswith('hfmodem.besra'):
                return attributes(vars(obj))
            return '<imported type>'
        if inspect.isfunction(obj):
            if not obj.__module__.startswith(('hfmodem.besra', 'hfmodem.core.cwid')):
                return '<imported function>'
            # Function attributes/defaults can themselves carry mutable state.
            return dict(attributes=attributes(vars(obj)), defaults=value(obj.__defaults__),
                        kwdefaults=value(obj.__kwdefaults__))
        if isinstance(obj, (types.ModuleType, __future__._Feature, property,
                            staticmethod, classmethod, types.MemberDescriptorType,
                            types.GetSetDescriptorType)):
            return '<code metadata>'
        if isinstance(obj, logging.Logger):
            if obj.handlers:
                raise ValueError('Besra parent has open logging handlers')
            return '<logger>'
        if getattr(obj, '__module__', '') == 'typing':
            return '<type annotation>'
        if type(obj).__name__ == '_ArrayFunctionDispatcher' and type(obj).__module__.startswith('numpy'):
            return '<numpy dispatcher>'
        if inspect.isbuiltin(obj):
            return '<builtin>'
        # In particular, never inherit an open file, RNG instance, or hidden cache.
        raise TypeError('unreviewed Besra module state: '+str(type(obj)))

    def attributes(namespace):
        return {k: value(v) for k, v in sorted(namespace.items()) if not k.startswith('__') and k != '_abc_impl'}

    state = {name: attributes(vars(module)) for name, module in sorted(sys.modules.copy().items())
             if name == 'hfmodem.besra' or name.startswith('hfmodem.besra.') or name == 'hfmodem.core.cwid'}
    # Native recording hooks must have no live recording/file state in the parent.
    recording = sys.modules.get('hfmodem.core.recording')
    if recording is not None and recording._OPEN:
        raise ValueError('Besra parent has open native recordings')
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def fork_runs(jobs, execute, fingerprint, expected, timeout=120):
    """Run at most two jobs with pipes drained concurrently; always reap children."""
    import threading
    if len(jobs) > 2:
        raise ValueError('at most two Besra children')
    if threading.active_count() != 1:
        raise RuntimeError('Besra fork parent must be single-threaded')
    children = {}
    results = [None]*len(jobs)
    with selectors.DefaultSelector() as selector:
        try:
            for index, job in enumerate(jobs):
                if fingerprint() != expected:
                    raise ValueError('Besra parent module state changed')
                read_fd, write_fd = os.pipe()
                try:
                    pid = os.fork()
                except BaseException:
                    os.close(read_fd)
                    os.close(write_fd)
                    raise
                if pid == 0:
                    try:
                        # No inherited manifest, capture files, or sibling pipes.
                        close_inherited_fds(write_fd)
                        with open(os.devnull, 'r+b', buffering=0) as null:
                            os.dup2(null.fileno(), 0)
                            os.dup2(null.fileno(), 1)
                        if fingerprint() != expected:
                            raise ValueError('Besra child module state differs before run')
                        # Native audited DSP/session code uses neither global RNG;
                        # initialize private state so no inherited stream can matter.
                        import random
                        import numpy as np
                        random.seed(0)
                        np.random.seed(0)
                        message = {'result': execute(job)}
                    except BaseException:
                        message = {'error': traceback.format_exc()}
                    try:
                        with os.fdopen(write_fd, 'w') as pipe:
                            json.dump(message, pipe, sort_keys=True)
                    except BaseException:
                        os._exit(1)
                    os._exit(0)
                os.close(write_fd)
                children[pid] = dict(fd=read_fd, index=index, data=bytearray(),
                                     deadline=time.monotonic()+timeout, eof=False)
                os.set_blocking(read_fd, False)
                selector.register(read_fd, selectors.EVENT_READ, pid)
            while children:
                remaining = min(c['deadline'] for c in children.values())-time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Besra child exceeded per-run deadline')
                for key, _ in selector.select(min(remaining, .1)):
                    child = children[key.data]
                    chunk = os.read(key.fd, 65536)
                    if chunk:
                        child['data'].extend(chunk)
                    else:
                        selector.unregister(key.fd)
                        os.close(key.fd)
                        child['eof'] = True
                for pid, child in list(children.items()):
                    if not child['eof']:
                        continue
                    reaped, status = os.waitpid(pid, os.WNOHANG)
                    if not reaped:
                        continue
                    del children[pid]
                    if os.waitstatus_to_exitcode(status):
                        raise RuntimeError(f'Besra child failed with status {status}')
                    message = json.loads(child['data'])
                    if 'error' in message:
                        raise RuntimeError('Besra child failed:\n'+message['error'])
                    results[child['index']] = message['result']
        finally:
            for pid, child in children.items():
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)
                if not child['eof']:
                    selector.unregister(child['fd'])
                    os.close(child['fd'])
    if fingerprint() != expected:
        raise ValueError('Besra parent module state changed after children')
    return results


def close_inherited_fds(result_fd):
    """Close actual descriptors, avoiding a million close syscalls on macOS."""
    import errno
    try:
        descriptors = list(map(int, os.listdir('/dev/fd')))
    except FileNotFoundError:
        import resource
        limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
        if limit == resource.RLIM_INFINITY:
            limit = os.sysconf('SC_OPEN_MAX')
        os.closerange(3, result_fd)
        os.closerange(result_fd+1, limit)
        return
    for fd in descriptors:
        if fd > 2 and fd != result_fd:
            try:
                os.close(fd)
            except OSError as exc:
                # listdir's own directory descriptor has already been closed.
                if exc.errno != errno.EBADF:
                    raise


def serve(root, manifest, run):
    from ardop.besra_demand_support import source_audit, audit_complete, inventory, declaration
    root = Path(root).resolve()
    request = json.loads(Path(manifest).read_text())
    if not audit_complete(source_audit(root)):
        raise ValueError('native Besra source audit is incomplete')
    setting, cases = request['setting_hz'], request['cases']
    declared = declaration(inventory(root, setting))['cases']
    if any(case not in declared for case in cases):
        raise ValueError('requested Besra case is not declared')
    preload(root)
    pristine = module_fingerprint()
    def execute(job):
        case, block, recording = job
        return run(root, setting, case, block, recording)
    for offset in range(0, len(cases), 2):
        pair = cases[offset:offset+2]
        triples = [[] for _ in pair]
        for block, recording in CHECKS:
            jobs = [(case, block, recording) for case in pair]
            for triple, result in zip(triples, fork_runs(jobs, execute, module_fingerprint, pristine)):
                triple.append(result)
        for triple in triples:
            print(json.dumps(triple, sort_keys=True), flush=True)
