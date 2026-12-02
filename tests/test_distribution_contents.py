# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from pathlib import Path
import subprocess
import tarfile
import zipfile


def test_distributions_ship_exact_kit_sources_without_peers():
    kits = ('kestrel', 'opennms', 'xara', 'speedbird', 'xara-streisand')
    expected = set(subprocess.check_output(
        ['git', 'ls-files', '--', *kits], text=True).splitlines())
    assert expected
    with zipfile.ZipFile(next(Path('dist').glob('*.whl'))) as archive:
        wheel = {name.removeprefix('hfinterop/') for name in archive.namelist()
                 if name.startswith('hfinterop/')}
    with tarfile.open(next(Path('dist').glob('*.tar.gz')), 'r:gz') as archive:
        sdist = {member.name.split('/', 1)[1] for member in archive.getmembers()
                 if member.isfile() and '/' in member.name}
    allowed = set(kits) | {'tests', 'publish', '.github', 'hfinterop.egg-info'}
    for contents in (wheel, sdist):
        assert all('/' not in name or name.split('/')[0] in allowed for name in contents)
        actual = {name for name in contents if name.split('/')[0] in kits}
        assert actual == expected
        assert not any(part in {'peers', '.venv', 'target', '__pycache__', '.git'}
                       for name in contents for part in Path(name).parts)
