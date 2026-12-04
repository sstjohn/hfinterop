# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Check the actual public tree, including links and held-back kit references."""
from pathlib import Path
import re
import runpy
import subprocess
import tomllib
import uuid
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='session', autouse=True)
def private_denylist(tmp_path_factory):
    # Session scope precedes every module-scoped builder fixture.
    denylist = tmp_path_factory.mktemp('neutral-rules') / 'denylist'
    denylist.write_text(f'neutral-{uuid.uuid4().hex}\n')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('HF_EXPORT_DENYLIST', str(denylist))
        yield denylist


def problems(tree, excluded):
    errors = []
    for path in tree.rglob('*'):
        if not path.is_file():
            continue
        text = path.read_text()
        for name in excluded:
            if name.casefold() in text.casefold() or name in path.relative_to(tree).parts:
                errors.append(f'{path}: excluded reference {name}')
        if path.suffix != '.md':
            continue
        for link in re.findall(r'\[[^\]]*\]\(([^\s)]+)\)', text):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = (path.parent / unquote(url.path)).resolve() if url.path else path
            if not target.is_relative_to(tree.resolve()) or not target.exists():
                errors.append(f'{path}: dangling link {link}')
            elif url.fragment and target.suffix == '.md':
                headings = re.findall(r'^#+\s+(.+)$', target.read_text(), re.MULTILINE)
                anchors = {re.sub(r'[^\w\- ]', '', h.lower()).replace(' ', '-') for h in headings}
                if unquote(url.fragment) not in anchors:
                    errors.append(f'{path}: dangling anchor {link}')
    return errors


@pytest.fixture(scope='module')
def published(tmp_path_factory, private_denylist):
    export = runpy.run_path(str(ROOT / 'publish/export.py'))['export']
    tree = tmp_path_factory.mktemp('published')
    return tree, export(tree)


def test_module_export_uses_neutral_rules(published):
    tree, paths = published
    assert 'pyproject.toml' in paths
    assert (tree / 'pyproject.toml').is_file()


def test_export_has_no_dangling_links_or_excluded_references(published):
    export = runpy.run_path(str(ROOT / 'publish/export.py'))['export']
    tree, paths = published
    assert set(paths) == {p.relative_to(tree).as_posix() for p in tree.rglob('*') if p.is_file()}
    allowed_dirs = {'.github', 'ardop', 'kestrel', 'opennms', 'xara', 'speedbird', 'xara-streisand', 'xaranext', 'verityrf', 'vara-by-ear', 'tests', 'publish'}
    assert {Path(p).parts[0] for p in paths if '/' in p} == allowed_dirs
    tracked = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files'], text=True).splitlines()
    excluded = {Path(p).parts[0] for p in tracked if '/' in p} - allowed_dirs
    assert not problems(tree, excluded)
    with pytest.raises(ValueError, match='must be empty'):
        export(tree)


def test_export_reference_check_catches_links_and_plain_text(tmp_path):
    (tmp_path / 'README.md').write_text('[missing](missing.md)\n[anchor](#absent)\nPrivate-Kit\n')
    errors = problems(tmp_path, {'private-kit'})
    assert len(errors) == 3


def test_export_manifest_covers_every_public_source():
    paths = set(tomllib.loads((ROOT / 'publish/manifest.toml').read_text())['files'])
    tracked = set(subprocess.check_output(['git', '-C', str(ROOT), 'ls-files'], text=True).splitlines())
    public_dirs = {Path(p).parts[0] for p in paths if '/' in p}
    assert {p for p in tracked if '/' not in p or Path(p).parts[0] in public_dirs} == paths


def test_export_excludes_result_reports(published):
    _, paths = published
    assert not any(Path(name).name == 'PHASE2.md' or
                   Path(name).name.upper() == 'VALIDATION.MD' for name in paths)
    assert not any('results' in Path(name).parts for name in paths)


def test_channel_docs_describe_generic_bench_contract():
    text = (ROOT / 'CHANNELS.md').read_text().casefold()
    # Station names belong in the factual interface-capability selector only.
    text = '\n'.join(line for line in text.splitlines()
                     if not line.startswith(('| `vara` |', '| `ardop1` |')))
    for name in ('kestrel', 'verityrf', 'speedbird', 'opennms', 'xara'):
        assert name not in text


def test_export_refuses_results_even_if_added_to_manifest(tmp_path, monkeypatch, private_denylist):
    api = runpy.run_path(str(ROOT / 'publish/export.py'))
    export = api['export']
    tree = tmp_path/'source'
    (tree/'publish').mkdir(parents=True)
    (tree/'results').mkdir()
    (tree/'results'/'evidence.json').write_text('{}')
    (tree/'publish'/'manifest.toml').write_text('files = ["results/evidence.json"]')
    monkeypatch.setitem(export.__globals__, 'ROOT', tree)
    with pytest.raises(ValueError, match='unsafe manifest entry'):
        export(tmp_path/'out', message='test')
