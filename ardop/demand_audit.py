# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned ardopcf queue-reference review; changes require a new source review."""
import hashlib
import json
import re
from pathlib import Path

ALLOWLIST = Path(__file__).with_name('ardopcf')/'demand_allowlist.json'
REFERENCE = re.compile(rb'\b(?:bytDataToSend|bytDataToSendLength)\b')


def pinned_audit():
    return json.loads(ALLOWLIST.read_text())


def source_audit(root):
    """Scan all C sources/headers, including comments and shadowed parameters.

    No unknown occurrence is silently classified. Whole-file hashes also pin
    surrounding control flow (notably the FECSend guard on FEC data readers).
    Line hashes include whitespace, excluding only the line ending.
    """
    root = Path(root)
    expected = pinned_audit()
    references = []
    for path in sorted(root.rglob('*')):
        if path.is_symlink():
            raise ValueError('symlink in ardopcf source audit')
        if not path.is_file() or path.suffix.lower() not in ('.c', '.h'):
            continue
        for number, line in enumerate(path.read_bytes().splitlines(), 1):
            if REFERENCE.search(line):
                references.append(dict(file=path.relative_to(root).as_posix(), line=number,
                                       sha256=hashlib.sha256(line).hexdigest()))
    approved = [{k: r[k] for k in ('file', 'line', 'sha256')}
                for r in expected['references']]
    files = {name: hashlib.sha256((root/name).read_bytes()).hexdigest()
             for name in expected['files']}
    complete = references == approved and files == expected['files']
    return dict(schema=expected['schema'], complete=complete, files=files,
                references=references)


def audit_complete(audit):
    expected = pinned_audit()
    return audit == dict(schema=expected['schema'], complete=True, files=expected['files'],
                         references=[{k: r[k] for k in ('file', 'line', 'sha256')}
                                     for r in expected['references']])
