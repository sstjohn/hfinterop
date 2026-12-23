# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Source routing and fail-closed artifact equality, without native processes."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from speed_check import MODULES, Sources, sources
from signum.speed_check import compare


class CheckerTests(unittest.TestCase):
    def test_reference_routes_every_speed_pass_module(self):
        finder = Sources(Path('/retained'))
        for name in MODULES:
            for prefix in ('', 'hfinterop.'):
                spec = finder.find_spec(prefix+name)
                self.assertEqual(spec.origin, str(Path('/retained')/(name.replace('.', '/')+'.py')))

    def test_adapter_import_routes_under_isolation(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory/'channel_filters.py').write_text('marker = "retained-source"\n')
            adapter = directory/'adapter with spaces.py'
            adapter.write_text('import sys\nsys.path.insert(0, '+repr(str(ROOT))+')\n'
                               'import channel_filters\nprint(channel_filters.marker, repr(sys.argv[1:]))\n')
            result = subprocess.run([sys.executable, '-I', '-B', ROOT/'speed_check.py', '--adapter',
                                     '--source', directory, '--', adapter, 'argument with spaces'],
                                    capture_output=True, text=True, check=True, timeout=30)
            self.assertEqual(result.stdout, "retained-source ['argument with spaces']\n")

    def test_python_child_routing_preserves_flags_and_arguments(self):
        calls = []
        def launch(argv, *args, **kwargs):
            calls.append((argv, args, kwargs))
        with patch('subprocess.Popen', launch), sources(Path('/retained source')):
            subprocess.Popen([sys.executable, '-I', '-B', str(ROOT/'ardop/worker.py'), 'x y'], cwd='/tmp')
            subprocess.Popen(['/bin/echo', str(ROOT/'ardop/worker.py')])
            subprocess.Popen(['/usr/bin/sandbox-exec', '-f', '/tmp/policy with spaces.sb',
                              sys.executable, '-I', '-B', str(ROOT/'ardop/worker.py'), 'x y'])
        argv, args, kwargs = calls[0]
        self.assertEqual(argv[:3], [sys.executable, '-I', '-B'])
        self.assertEqual(argv[3:], [str(ROOT/'speed_check.py'), '--adapter', '--source',
                                   '/retained source', '--', str(ROOT/'ardop/worker.py'), 'x y'])
        self.assertEqual(kwargs, dict(cwd='/tmp'))
        self.assertEqual(calls[1][0], ['/bin/echo', str(ROOT/'ardop/worker.py')])
        self.assertEqual(calls[2][0], ['/usr/bin/sandbox-exec', '-f', '/tmp/policy with spaces.sb'] + argv)

    def test_equality_rejects_pcm_receipt_and_failed_verdict(self):
        with tempfile.TemporaryDirectory() as temporary:
            roots = [Path(temporary)/label for label in ('old', 'new')]
            row = dict(infrastructure_status='ok', valid_protocol_observation=True,
                       elapsed_wall_seconds=1., artifacts={'tx-a.f64le': 'same'}, receipt={'count': 2})
            for root in roots:
                root.mkdir()
                (root/'tx-a.f64le').write_bytes(b'pcm')
                (root/'observation.json').write_text(json.dumps(row))
            self.assertTrue(compare(*roots)['identical'])
            (roots[1]/'tx-a.f64le').write_bytes(b'bad')
            self.assertFalse(compare(*roots)['identical'])
            (roots[1]/'tx-a.f64le').write_bytes(b'pcm')
            for change in (dict(receipt={'count': 3}), dict(infrastructure_status='failed'),
                           dict(valid_protocol_observation=False)):
                (roots[1]/'observation.json').write_text(json.dumps(row|change))
                self.assertFalse(compare(*roots)['identical'])

    def test_sandbox_policy_compares_without_its_run_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            roots = [Path(temporary)/label for label in ('old', 'new')]
            for root, digest in zip(roots, ('h1', 'h2')):
                (root/'A').mkdir(parents=True)
                (root/'A'/'station.sb').write_text(f'(allow file-write* (subpath "{root.resolve()}/A"))\n')
                (root/'observation.json').write_text(json.dumps(dict(
                    infrastructure_status='ok', valid_protocol_observation=True,
                    artifacts={'A/station.sb': digest})))
            self.assertTrue(compare(*roots)['identical'])
            (roots[1]/'A'/'station.sb').write_text('(allow default)\n')
            self.assertFalse(compare(*roots)['identical'])


if __name__ == '__main__':
    unittest.main()
