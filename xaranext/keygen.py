# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Create a named keying with the pinned upstream xara-keygen."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

import paths as p


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', required=True)
    args = parser.parse_args(argv)
    p.validate()
    name = p.check_name(args.name)
    destination = p.CACHE / 'keyings' / p.PIN / name
    if destination.exists():
        raise RuntimeError('keying already exists; choose a fresh name')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='keygen-', dir=destination.parent) as tmp:
        staging = Path(tmp) / 'keying'
        generated = staging / 'generated'
        subprocess.run([p.selection()['keygen_path'], '--name', name, '--out', str(generated)],
                       check=True, timeout=120, capture_output=True)
        subprocess.run([str(p.PROBE), 'verify-keying', name, str(generated / 'hf_keying')],
                       check=True, timeout=120, capture_output=True)
        p.validate()
        files = {f.relative_to(generated).as_posix(): p.sha256(f)
                 for f in sorted(generated.rglob('*')) if f.is_file()}
        record = dict(name=name, generator=1, source_pin=p.PIN, files=files,
                      keygen_sha256=p.selection()['keygen_sha256'])
        (staging / 'receipt.json').write_text(json.dumps(record, indent=2) + '\n')
        staging.rename(destination)
    print(f'Ready: named keying {name} at {destination}')
    return 0
