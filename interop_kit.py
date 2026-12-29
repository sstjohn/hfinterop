# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Provide shared paths, source identity and command dispatch for kit commands.

This module uses only the standard library.
Setup runs before session dependencies are installed."""
import ast
import hashlib
import importlib
import importlib.util
import importlib.metadata
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

INTEROP = Path(__file__).resolve().parent
# Preserve prepared-cache namespaces in a full hfmodem tree. Independent kits
# use their own installation directory, without borrowing an enclosing checkout.
REPOSITORY = (INTEROP.parents[1]
              if INTEROP.name == 'interop' and INTEROP.parent.name == 'tools'
              and (INTEROP.parents[1] / 'packages/hfmodem/pyproject.toml').is_file()
              else INTEROP)
CAPS = ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
        'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS')
# Windows priority classes as nice values; the idle class stands for nice 19.
NICENESS = {0x40: 19, 0x4000: 10, 0x20: 0, 0x8000: -5, 0x80: -10, 0x100: -20}


def windows_kernel():
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetPriorityClass.argtypes = kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    return kernel, ctypes.get_last_error


def niceness(pid=0):
    if os.name != 'nt':
        return os.getpriority(os.PRIO_PROCESS, pid)
    kernel, error = windows_kernel()
    handle = kernel.OpenProcess(0x1000, False, pid) if pid else kernel.GetCurrentProcess()
    try:
        value = kernel.GetPriorityClass(handle)
    finally:
        if pid:
            kernel.CloseHandle(handle)
    if not value:
        raise OSError(error(), f'priority class of process {pid}')
    return NICENESS[value]


def lower_priority():
    """Nice 19, or on Windows the idle class, which children inherit.

    Never ask to raise priority: an unprivileged process already at 20 may not return to 19."""
    if os.name != 'nt':
        os.setpriority(os.PRIO_PROCESS, 0, max(19, os.getpriority(os.PRIO_PROCESS, 0)))
        return
    kernel, error = windows_kernel()
    if not kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x40):
        raise OSError(error(), 'cannot set the idle priority class')


def rig(kit):
    """Configurable rig delays in ms, with fixed native timing listed separately."""
    fixed = {
        'data2g': (('advertised t_turn', 1000, 'protocol-turnaround'),
                   ('implemented reply wait: t_turn + REPLY_START_S', 3500, 'protocol-reply-window'),
                   ('synchronous audio block pipeline', 10, 'adapter-pipeline'),
                   ('8/48 kHz FIR per direction', 4, 'adapter-conversion')),
        'aether': (('DECODE_BUDGET_S', 300, 'protocol-decode-budget'),
                   ('KEY_S', 350, 'protocol-key-budget'),
                   ('GUARD_S', 50, 'protocol-guard'),
                   ('SLACK_S', 350, 'protocol-slot-slack')),
        'ardopcf': (('TXTAIL', 20, 'rig-tail'),),
        'mercury': (('TX_HEAD_SILENCE_MS', 100, 'rig-settle'),
                    ('TX_TAIL_SILENCE_MS', 200, 'uncertain-classification'),
                    ('TAIL_TIME_US', 100, 'rig-tail'),
                    ('pattern TX wait', 10, 'rig-settle')),
        'verityrf': (('OWN_LEAD', 50, 'uncertain-classification'),
                     ('OWN_GUARD', 1500, 'uncertain-classification')),
        # hfkernel's PACTOR timing is compiled in; the keyed TX delay is set to 0.
        'hf': (('l1_get_current_time lead', 20, 'protocol-timing'),
               ('first call after current time', 200, 'protocol-timing'),
               ('answer after call end', 10, 'protocol-timing')),
    }
    return dict(settle_ms=0, tail_ms=0, recovery_ms=0,
                fixed=[dict(name=name, ms=ms, classification=classification)
                       for name, ms, classification in fixed.get(kit, ())])


def configured_path(variable, default):
    return Path(os.environ.get(variable, default)).expanduser().resolve()


def default_cache(kit, root):
    requested = os.environ.get('XDG_CACHE_HOME')
    base = Path(requested).expanduser() if requested else Path.home() / '.cache'
    if not base.is_absolute():
        base = Path.home() / '.cache'
    namespace = hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]
    return base / 'hfmodem' / f'{kit}-interop' / namespace


# Installed packages are the default in both the independent and in-tree kits.
_source = os.environ.get('HFMODEM_TREE') or os.environ.get('HFMODEM_INTEROP_ROOT')
ROOT = Path(_source).expanduser().resolve() if _source else None


def cache(kit):
    """HFMODEM_INTEROP_CACHE selects a parent directory; each kit uses its own subdirectory."""
    override = os.environ.get('HFMODEM_INTEROP_CACHE')
    return Path(override).expanduser().resolve() / kit if override else default_cache(kit, ROOT or REPOSITORY)


def selection(receipt):
    try:
        value = json.loads(Path(receipt).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_receipt(receipt, value):
    temporary = Path(receipt).with_suffix('.json.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(receipt)


def git(path, *args):
    return subprocess.check_output(['git', '-C', str(path), *args], text=True).strip()


def selected_commit(release):
    """The clean hfmodem commit at HFMODEM_TREE: HFMODEM_COMMIT when set, else release()."""
    expected = os.environ['HFMODEM_COMMIT'] if 'HFMODEM_COMMIT' in os.environ else release()
    if not re.fullmatch('[0-9a-f]{40}', expected):
        raise RuntimeError('HFMODEM_COMMIT must be a full lowercase commit hash')
    if ROOT is None or git(ROOT, 'rev-parse', 'HEAD') != expected:
        raise RuntimeError('explicit HFMODEM_TREE must match HFMODEM_COMMIT or the release pin')
    paths = ('packages/hfmodem', 'packages/hfhost', 'packages/creance',
             'crates', 'Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml')
    if git(ROOT, 'status', '--porcelain', '--untracked-files=no', '--', *paths):
        raise RuntimeError('selected hfmodem runtime/build sources are dirty')
    untracked = git(ROOT, 'ls-files', '--others', '--exclude-standard', '-z', '--', *paths)
    for path in filter(None, untracked.split('\0')):
        extension = (path.startswith('packages/hfmodem/hfmodem/') and
                     Path(path).suffix in ('.so', '.pyd'))
        target = re.match(r'packages/hfmodem/native/(?:[^/]+/)?target/', path)
        if not (extension or target):
            raise RuntimeError('selected hfmodem runtime/build sources are dirty')
    return expected


def sha256(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block := stream.read(1024*1024):
            value.update(block)
    return value.hexdigest()


def settled_identity(path):
    """A file's identity, or None while a same-tick rewrite could still leave it unchanged."""
    s = os.stat(path)
    if time.time_ns() - s.st_ctime_ns < 2*10**9:
        return None
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def verify_evidence(receipt, record):
    """Hash a qualification's evidence once per receipt, not once per plan expansion or cell.

    A file keeps its verification only while its inode, size, mtime and ctime
    all hold, so any rewrite after verification is hashed again."""
    known = json.loads(Path(record).read_text()) if Path(record).exists() else {}
    known = known.get('files', {}) if known.get('receipt') == receipt['sha256'] else {}
    seen = {}
    for artifact in receipt['evidence']:
        identity = settled_identity(artifact['path'])
        if (identity is None or known.get(artifact['path']) != identity) and sha256(artifact['path']) != artifact['sha256']:
            raise ValueError(f'qualification evidence differs: {artifact["path"]}')
        if identity is not None:
            seen[artifact['path']] = identity
    if seen != known:
        write_receipt(record, dict(receipt=receipt['sha256'], files=seen))


def git_metadata(root):
    """Return Git identity only for this exact tree.
    Exclude enclosing checkouts."""
    try:
        top = subprocess.check_output(['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
                                      text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    if Path(top).resolve() != Path(root).resolve():
        return None
    return {'commit': git(root, 'rev-parse', 'HEAD'),
            'tracked_changes': git(root, 'diff', 'HEAD', '--name-only'),
            'status': git(root, 'status', '--porcelain')}


def source_identity(root):
    """Hash runtime packages and their metadata.
    The hash does not cover a whole release archive."""
    if root is None:
        return installed_identity()
    root = Path(root)
    versions, files = {}, {}
    for name in ('hfmodem', 'hfhost', 'creance'):
        project = root / 'packages' / name
        metadata = project / 'pyproject.toml'
        try:
            versions[name] = tomllib.loads(metadata.read_text())['project']['version']
            if not isinstance(versions[name], str):
                raise ValueError('package version must be a string')
            module = ast.parse((project / name / '__init__.py').read_text())
            declared = [ast.literal_eval(node.value) for node in module.body
                        if isinstance(node, ast.Assign) and any(
                            isinstance(target, ast.Name) and target.id == '__version__'
                            for target in node.targets)]
        except (OSError, ValueError, KeyError, SyntaxError) as error:
            raise RuntimeError(f'missing or invalid source package metadata: {metadata}') from error
        if declared != [versions[name]]:
            raise RuntimeError(f'{name} runtime version disagrees with source package metadata')
        files[metadata.relative_to(root).as_posix()] = sha256(metadata)
        for directory, subdirs, names in os.walk(project / name):
            subdirs[:] = sorted(d for d in subdirs if d not in ('tests', '__pycache__', '.pytest_cache'))
            for filename in sorted(names):
                path = Path(directory) / filename
                if path.is_file() and path.suffix not in ('.pyc', '.pyo'):
                    files[path.relative_to(root).as_posix()] = sha256(path)
    if len(set(versions.values())) != 1:
        raise RuntimeError(f'source package versions disagree: {versions}')
    content = {'package_versions': versions, 'files': files}
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(content, schema_version=1, sha256=digest,
                scope='three runtime package trees and their pyproject.toml files; '
                      'excludes tests, __pycache__, .pytest_cache, pyc and pyo')


def installed_identity():
    """Bind evidence to installed runtimes, including editable installations."""
    versions, files, origins, installs = {}, {}, {}, {}
    for name in ('hfmodem', 'hfhost', 'creance'):
        module = importlib.import_module(name)
        distribution = importlib.metadata.distribution(name)
        versions[name] = distribution.version
        if module.__version__ != distribution.version:
            raise RuntimeError(f'{name} runtime version disagrees with installed package metadata')
        origin = Path(module.__file__).resolve().parent
        origins[name] = str(origin)
        direct = distribution.read_text('direct_url.json')
        installs[name] = json.loads(direct) if direct else None
        for directory, subdirs, names in os.walk(origin):
            subdirs[:] = sorted(d for d in subdirs if d not in ('tests', '__pycache__', '.pytest_cache'))
            for filename in sorted(names):
                path = Path(directory) / filename
                if path.is_file() and path.suffix not in ('.pyc', '.pyo'):
                    files[f'{name}/{path.relative_to(origin).as_posix()}'] = sha256(path)
    if len(set(versions.values())) != 1:
        raise RuntimeError(f'installed package versions disagree: {versions}')
    content = {'package_versions': versions, 'files': files}
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(content, schema_version=1, sha256=digest, package_origins=origins,
                direct_urls=installs, scope='installed runtime package trees; excludes tests and Python caches')


def kestrel_provenance(root=ROOT):
    metadata = git_metadata(root) if root is not None else None
    return {'rig': rig('kestrel'), 'kestrel_source_root': str(root) if root is not None else None,
            'kestrel_source_kind': ('installed' if root is None else
                                    'git-checkout' if metadata is not None else 'archive'),
            'kestrel_commit': metadata['commit'] if metadata is not None else None,
            'kestrel_tracked_changes': metadata['tracked_changes'] if metadata is not None else None,
            'kestrel_status': metadata['status'] if metadata is not None else None,
            'kestrel_source_identity': source_identity(root)}


def validate_kestrel_imports():
    packages = ('hfmodem', 'hfhost', 'creance')
    if ROOT is None:
        for name in packages:
            importlib.import_module(name)
        return
    sources = [ROOT / 'packages' / name for name in packages]
    for name, source in zip(packages, sources):
        if not (source / name / '__init__.py').is_file():
            raise RuntimeError(f'selected Kestrel root {ROOT} is missing packages/{name}; '
                               'refusing an editable-install fallback')
    sys.path[:0] = list(map(str, sources))
    for name, source in zip(packages, sources):
        module = importlib.import_module(name)
        if not Path(module.__file__).resolve().is_relative_to(source.resolve()):
            raise RuntimeError(f'{name} was already imported outside selected Kestrel root {ROOT}; '
                               'start a fresh interpreter with HFMODEM_TREE set')


def load_kit(name):
    """Load a kit's pins, receipt and station launcher under a separate module name."""
    module = sys.modules.get(f'{name}_paths')
    if module is None:
        spec = importlib.util.spec_from_file_location(f'{name}_paths', INTEROP / name / 'paths.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


def command_line(doc, here, kinds):
    """Run setup, selftest or a case command.
    Request nice 19 and set six thread caps to 1."""
    if len(sys.argv) < 2 or sys.argv[1] in ('-h', '--help'):
        print(doc)
        print('Prepare each implementation with hfinterop --kit KIT setup. Use selftest -k peer_free without setup.')
        print('Use hfinterop --kit KIT COMMAND --help for options. Default builds and tests do not run these commands.')
        return 0 if len(sys.argv) > 1 else 2
    if sys.argv[1] == 'report':
        from interop_report import main
        return main(sys.argv[2:])
    for name in CAPS:
        os.environ[name] = '1'
    try:
        lower_priority()
    except OSError as error:
        print(f'warning: unable to set nice 19: {error}', file=sys.stderr)
    kind = sys.argv[1]
    try:
        if kind == 'ardop':
            from ardop.cli import main
            return main(sys.argv[2:])
        if kind == 'channel-validate':
            from channel_validation import main
            return main()
        if kind == 'channel-sound':
            from channel_sounding import main
            return main()
        if kind == 'winlink':
            from winlink.cli import main
            return main(sys.argv[2:])
        if kind == 'fuzz' and Path(here) == INTEROP:
            from host_fuzz_run import main
            return main(sys.argv[2:])
        if kind == 'weak-signal':
            from weak_signal.cli import main
            return main(sys.argv[2:])
        if kind == 'voice':
            from voice.cli import main
            return main(sys.argv[2:])
        if kind == 'emissions':
            from emissions import main
            return main(sys.argv[2:])
        if kind == 'audio-mer':
            from audio_mer import main
            return main(sys.argv[2:])
        if kind == 'channel-access' and Path(here) == INTEROP:
            from channel_access import main
            return main(sys.argv[2:])
        if kind == 'contact-steps' and Path(here) == INTEROP:
            from contact_steps import main
            return main(sys.argv[2:])
        if kind == 'multi-station' and Path(here) == INTEROP:
            from multi_station import main
            return main(sys.argv[2:])
        if kind == 'monitor' and Path(here) == INTEROP:
            from monitor_conformance import main
            return main(sys.argv[2:])
        if kind == 'modem-report' and Path(here) == INTEROP:
            from modem_report import main
            return main(sys.argv[2:])
        if kind == 'throughput':
            from throughput import main
            return main()
        if kind == 'sweep':
            from interop_sweep import main
            return main()
        if kind == 'channel-selftest':
            import pytest
            return pytest.main(['--noconftest', '-p', 'no:cacheprovider',
                                str(INTEROP / 'channel_checks.py'), str(INTEROP / 'propagation_checks.py'), str(INTEROP / 'sweep_checks.py'),
                                '-k', 'peer_free', *sys.argv[2:]])
        if kind == 'defaults':
            from interop_defaults import main
            return main()
        if kind == 'roundtrip':
            from interop_roundtrip import main
            return main()
        if kind == 'receipts':
            from interop_receipts import main
            return main()
        if kind == 'matrix-v02':
            from interop_matrix import main
            return main()
        if kind == 'tables' and (Path(here) == INTEROP or Path(here).name == 'vara-by-ear'):
            from interop_tables import main
            return main()
        if kind == 'pair':
            from interop_pair import main
            default = Path(here).name
            return main(default_a=default if default in ('kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand', 'xaranext', 'verityrf') else None)
        if kind == 'setup' and Path(here) != INTEROP:
            import prepare
            return prepare.main(sys.argv[2:])
        if kind == 'selftest':
            import pytest
            # The repository suite's conftest forbids native launches; these selftests exist to make them.
            checks = [] if Path(here) == INTEROP else [str(Path(here) / 'checks.py')]
            if Path(here) == INTEROP:
                checks.extend(str(INTEROP / name) for name in ('receipt_checks.py', 'matrix_checks.py', 'roundtrip_checks.py', 'channel_checks.py', 'propagation_checks.py', 'sweep_checks.py', 'throughput_checks.py', 'verdict_checks.py', 'emissions_checks.py', 'audio_mer_checks.py', 'channel_access_checks.py', 'contact_steps_checks.py', 'multi_station_checks.py', 'monitor_conformance_checks.py', 'modem_report_checks.py', 'realtime_checks.py', 'phy_checks.py', 'cross_pair_checks.py'))
            if Path(here) == INTEROP:
                checks.extend(str(INTEROP / name) for name in ('winlink/checks.py', 'weak_signal/checks.py'))
            if Path(here) == INTEROP or Path(here).name == 'vara-by-ear':
                checks.append(str(INTEROP / 'tables_checks.py'))
            return pytest.main(['--noconftest', '-p', 'no:cacheprovider', *checks,
                                str(INTEROP / 'interop_checks.py'), *sys.argv[2:]])
        if kind not in kinds:
            print(f'unknown command: {kind}', file=sys.stderr)
            return 2
        import run
        return run.main()
    except (RuntimeError, ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    except ModuleNotFoundError as error:
        print(f'Missing Python dependency: {error.name}. Install the applicable dependencies '
              'in the active environment. Selftests require python -m pip install \'hfinterop[test]\'.', file=sys.stderr)
        return 2
