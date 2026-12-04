# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Private one-cell process entry, with fixed CPU/thread policy before imports."""
import os
import sys
from pathlib import Path


def main():
    from interop_kit import CAPS
    for cap in (*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS'):os.environ[cap]='1'
    priority = os.getpriority(os.PRIO_PROCESS, 0)
    if priority < 19:
        os.nice(19-priority)
    import json
    from interop_ipc import cancellation
    from interop_sweep import exclusive_json
    from sweep_runner import execute
    control=Path(sys.argv[1]);request=json.loads((control/'input.json').read_text())
    with cancellation():
        execute(request['cell'],Path(request['directory']),request['validation'],
                finalize=lambda row:exclusive_json(control/'output.json',row))


if __name__=='__main__':main()
