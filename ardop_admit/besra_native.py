# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fresh pinned-source diagnostics, without installed-worker qualification."""
from pathlib import Path
import subprocess
import sys


def run(root, script, *args):
    # Pytest and other callers may already own a different hfmodem import graph.
    return subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).resolve()),
                           str(Path(root).resolve()), str(Path(script).resolve()), *map(str, args)],
                          capture_output=True, text=True, timeout=300)


def main():
    import runpy
    root, script, *args = sys.argv[1:]
    # Select sources before diagnostic imports can reach an installed package.
    sys.path[:0] = ([str(Path(root)/'packages'/name) for name in ('hfmodem', 'hfhost', 'creance')]
                    + [str(Path(__file__).resolve().parents[1]), str(Path(script).parent)])
    sys.argv = [script, *args]
    runpy.run_path(script, run_name='__main__')


if __name__ == '__main__':
    main()
