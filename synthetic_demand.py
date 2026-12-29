# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Honest native round demand for a synthetic endpoint, re-derived from its capture as any kit's.

Its validator exists only while a test registers it, so synthetic evidence never verifies elsewhere."""
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import throughput_demand
from throughput_demand import COVERAGE, check, produced, write_capture

KIT = 'synthetic'


def assess(header, rows):
    return max((row['consumed'] for row in rows), default=None), []


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    return check(evidence, KIT, None, None, assess)


def evidence(directory, maximum=256):
    """Evidence whose capture holds one synthetic round of `maximum` bytes."""
    directory = Path(directory)
    for name in ('capture', 'replay'):
        write_capture(directory/f'synthetic-{maximum}-{name}.jsonl', dict(kit=KIT, implementation=None),
                      [dict(consumed=maximum)])
    return produced(KIT, directory/f'synthetic-{maximum}-capture.jsonl', directory/f'synthetic-{maximum}-replay.jsonl',
                    maximum, COVERAGE)


@contextmanager
def registered():
    """Endpoints whose worker kind is `synthetic` name this kit while the block runs."""
    with patch.dict(throughput_demand.VALIDATORS, {KIT: __name__}), \
            patch.dict(throughput_demand.WORKER_KITS, {KIT: KIT}):
        yield
