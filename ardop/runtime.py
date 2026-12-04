# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Identity of the provisioned interpreter and numeric runtime."""

import importlib.metadata
import json
from pathlib import Path
import sys
from interop_kit import sha256


def identity():
    lock = json.loads(Path(__file__).with_name("python-lock.json").read_text())
    versions = {n: importlib.metadata.version(n) for n in lock["packages"]}
    actual = dict(python=".".join(map(str, sys.version_info[:2])), **versions)
    expected = dict(python=lock["python"], **lock["packages"])
    mismatches = [
        f"{name}: expected {version}, detected {actual[name]}"
        for name, version in expected.items()
        if actual[name] != version
    ]
    if mismatches:
        raise RuntimeError(
            f"{sys.executable}: runtime differs from {Path(__file__).with_name('python-lock.json')}: {'; '.join(mismatches)}; install the locked Python and packages in the selected environment, then rerun setup and fidelity"
        )
    files = {str(Path(sys.executable).resolve()): sha256(sys.executable)}
    for name in versions:
        dist = importlib.metadata.distribution(name)
        for item in dist.files or ():
            path = Path(dist.locate_file(item)).resolve()
            if path.is_file() and path.suffix not in (".pyc", ".pyo"):
                files[str(path)] = sha256(path)
    return dict(python=sys.version, versions=versions, files=files)
