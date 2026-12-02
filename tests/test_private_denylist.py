# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Private denylist gates use only neutral temporary rules."""
from pathlib import Path
import os
import runpy
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / 'publish/private_denylist.py'
api = runpy.run_path(str(CHECK))


@pytest.fixture
def tree(tmp_path, monkeypatch):
    denylist = tmp_path / 'denylist'
    denylist.write_text('neutral[-_ ]token\n')
    monkeypatch.setenv('HF_EXPORT_DENYLIST', str(denylist))
    out = tmp_path / 'tree'
    out.mkdir()
    (out / 'clean.txt').write_text('ordinary content\n')
    return out


@pytest.mark.parametrize('contents', [None, '', '\n# comment only\n', '[', '.*'])
def test_rules_fail_closed(tree, contents):
    denylist = Path(os.environ['HF_EXPORT_DENYLIST'])
    if contents is None:
        denylist.unlink()
    else:
        denylist.write_text(contents)
    with pytest.raises(ValueError, match='private denylist'):
        api['check_tree'](tree, 'release 1')


def test_rules_must_remain_external(tree, monkeypatch):
    denylist = tree / 'rules'
    denylist.write_text('neutral-token\n')
    monkeypatch.setenv('HF_EXPORT_DENYLIST', str(denylist))
    with pytest.raises(ValueError, match='outside'):
        api['check_tree'](tree, 'release 1')


@pytest.mark.parametrize('location', ['file', 'path', 'directory', 'message', 'binary',
                                     'utf16', 'zip-content', 'zip-path', 'symlink'])
def test_matches_block_every_export_surface(tree, location):
    message = 'release 1'
    token = 'NeUtRaL_ToKeN'
    if location == 'file':
        (tree / 'clean.txt').write_text(token)
    elif location == 'path':
        (tree / token).write_text('ordinary')
    elif location == 'directory':
        (tree / token).mkdir()
    elif location == 'message':
        message += '\n' + token
    elif location == 'binary':
        (tree / 'data.bin').write_bytes(b'\xff\0' + token.encode() + b'\0\xfe')
    elif location == 'utf16':
        (tree / 'data.bin').write_bytes(token.encode('utf-16-le'))
    elif location.startswith('zip-'):
        with zipfile.ZipFile(tree / 'data.zip', 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(token if location == 'zip-path' else 'data',
                             token if location == 'zip-content' else 'ordinary')
    else:
        (tree / 'link').symlink_to(token)
    with pytest.raises(ValueError, match='private denylist match'):
        api['check_tree'](tree, message)


def test_clean_tree_and_root_git_metadata(tree):
    (tree / '.git').mkdir()
    (tree / '.git' / 'config').write_text('neutral-token')
    api['check_tree'](tree, 'release 1')


def git(tree, *args):
    return subprocess.check_output(['git', '-C', str(tree), *args], stderr=subprocess.STDOUT)


def test_commit_checks_staged_bytes_and_exact_message(tree, tmp_path):
    git(tree, 'init', '-q')
    git(tree, 'config', 'user.name', 'Test Operator')
    git(tree, 'config', 'user.email', 'test@example.invalid')
    git(tree, 'config', 'commit.gpgsign', 'false')
    git(tree, 'config', 'core.hooksPath', str(tmp_path / 'no-hooks'))
    (tree / 'clean.txt').write_text('NEUTRAL token')
    git(tree, 'add', 'clean.txt')
    (tree / 'clean.txt').write_text('ordinary')
    message = tmp_path / 'message'
    message.write_text('release 1\n')
    with pytest.raises(SystemExit) as error:
        api['main'](['--tree', str(tree), '--message-file', str(message), '--commit'])
    assert error.value.code == 1
    assert subprocess.run(['git', '-C', str(tree), 'rev-parse', '--verify', 'HEAD'],
                          capture_output=True).returncode != 0
    git(tree, 'add', 'clean.txt')
    message.write_text('release 1\n\nNeutral-Token\n')
    with pytest.raises(SystemExit):
        api['main'](['--tree', str(tree), '--message-file', str(message), '--commit'])
    assert subprocess.run(['git', '-C', str(tree), 'rev-parse', '--verify', 'HEAD'],
                          capture_output=True).returncode != 0
    message.write_text('release 1\n\nReviewed snapshot.\n')
    assert api['main'](['--tree', str(tree), '--message-file', str(message), '--commit']) == 0
    assert git(tree, 'log', '-1', '--format=%B').decode().rstrip() == message.read_text().rstrip()


def test_export_integration_blocks_tree_and_message(tree, tmp_path, monkeypatch):
    exporter_path = ROOT / 'publish/export.py'
    if not exporter_path.exists():
        pytest.skip('covered by the build integration test')
    exporter = runpy.run_path(str(exporter_path))['export']
    source = tmp_path / 'source'
    (source / 'publish').mkdir(parents=True)
    (source / 'publish/manifest.toml').write_text('files = ["clean.txt"]\n')
    (source / 'clean.txt').write_text('neutral-token')
    monkeypatch.setitem(exporter.__globals__, 'ROOT', source)
    with pytest.raises(ValueError, match='private denylist match'):
        exporter(tmp_path / 'out', 'release 1')
    (source / 'clean.txt').write_text('ordinary')
    with pytest.raises(ValueError, match='release commit message'):
        exporter(tmp_path / 'out2', 'Neutral Token')


@pytest.mark.parametrize('text', [
    'preneutral-token', 'neutral-tokenpost', 'neutral-token7',
    '7neutral-token', '_neutral-token', 'neutral-token_',
    'éneutral-token', 'neutral-tokené',
    'A' * 128 + 'neutral-token' + 'F' * 128,
])
def test_identifier_substrings_do_not_match(tree, text):
    (tree / 'clean.txt').write_text(text)
    api['check_tree'](tree, text)


@pytest.mark.parametrize('text', [
    'NeUtRaL-ToKeN', '.neutral-token.', '-neutral-token-',
    ' neutral token ', 'neutral_token', 'before\nneutral-token\nafter',
    'A' * 128 + ' neutral-token ' + 'F' * 128,
])
def test_whole_words_match_even_beside_encoded_runs(tree, text):
    (tree / 'clean.txt').write_text(text)
    with pytest.raises(ValueError, match='private denylist match'):
        api['check_tree'](tree, 'release 1')


def test_boundaries_cover_every_regex_alternative(tree):
    Path(os.environ['HF_EXPORT_DENYLIST']).write_text('dummy|sample\n')
    (tree / 'clean.txt').write_text('dummy_suffix prefix_sample 7dummy sample9')
    api['check_tree'](tree, 'release 1')
    (tree / 'clean.txt').write_text('DuMmY.sample')
    hits = list(api['tree_findings'](tree, 'release 1'))
    assert hits == [f"{tree}/clean.txt:1: 'DuMmY'", f"{tree}/clean.txt:1: 'sample'"]


def test_all_matches_include_paths_and_verbatim_text(tree):
    (tree / 'clean.txt').write_text('NeUtRaL_ToKeN\nneutral token\n')
    (tree / 'other.txt').write_text('neutral-token')
    hits = list(api['tree_findings'](tree, 'release 1'))
    assert hits == [f"{tree}/clean.txt:1: 'NeUtRaL_ToKeN'",
                    f"{tree}/clean.txt:2: 'neutral token'",
                    f"{tree}/other.txt:1: 'neutral-token'"]


def test_commit_cannot_check_only_a_subdirectory(tree):
    git(tree, 'init', '-q')
    subdir = tree / 'subdir'
    subdir.mkdir()
    with pytest.raises(ValueError, match='repository root'):
        api['check_index'](subdir, 'release 1')


@pytest.mark.parametrize('hook', ['pre-commit', 'prepare-commit-msg', 'commit-msg',
                                  'reference-transaction'])
@pytest.mark.parametrize('with_parent', [False, True])
def test_commit_ignores_mutating_hooks(tree, tmp_path, hook, with_parent):
    git(tree, 'init', '-q')
    git(tree, 'config', 'user.name', 'Test Operator')
    git(tree, 'config', 'user.email', 'test@example.invalid')
    git(tree, 'config', 'commit.gpgsign', 'false')
    git(tree, 'config', 'core.hooksPath', str(tmp_path / 'no-hooks'))
    git(tree, 'add', 'clean.txt')
    parent = None
    if with_parent:
        git(tree, 'commit', '-qm', 'initial snapshot')
        parent = git(tree, 'rev-parse', 'HEAD').strip()
        (tree / 'clean.txt').write_text('reviewed content\n')
        git(tree, 'add', 'clean.txt')
    checked_tree = git(tree, 'write-tree').strip()
    hooks = tmp_path / 'hooks'
    hooks.mkdir()
    git(tree, 'config', 'core.hooksPath', str(hooks))
    injection = ('printf "neutral-token\\n" > injected.txt\ngit add injected.txt\n'
                 if hook in ('pre-commit', 'reference-transaction') else 'printf "neutral-token\\n" >> "$1"\n')
    script = hooks / hook
    script.write_text('#!/bin/sh\n' + injection + 'touch hook-ran\n')
    script.chmod(0o755)
    message = tmp_path / 'message'
    message.write_bytes(b'release 1\n\nReviewed snapshot.\n')
    assert api['main'](['--tree', str(tree), '--message-file', str(message), '--commit']) == 0
    raw = git(tree, 'cat-file', 'commit', 'HEAD')
    headers, actual_message = raw.split(b'\n\n', 1)
    assert headers.splitlines()[0] == b'tree ' + checked_tree
    assert actual_message == message.read_bytes()
    assert [line for line in headers.splitlines() if line.startswith(b'parent ')] == (
        [b'parent ' + parent] if parent else [])
    assert not (tree / 'hook-ran').exists()
    assert not (tree / 'injected.txt').exists()


@pytest.fixture
def staged_tree(tree, tmp_path):
    git(tree, 'init', '-q')
    git(tree, 'config', 'user.name', 'Test Operator')
    git(tree, 'config', 'user.email', 'test@example.invalid')
    git(tree, 'config', 'commit.gpgsign', 'false')
    git(tree, 'config', 'core.hooksPath', str(tmp_path / 'no-hooks'))
    git(tree, 'add', 'clean.txt')
    return tree


@pytest.mark.parametrize('message', [b'release 1', b'release 1\r\n\r\nbody\r\n',
                                    b'\nrelease 1\n\n', 'release café\n'.encode()])
def test_commit_preserves_message_bytes(staged_tree, tmp_path, message):
    path = tmp_path / 'message'
    path.write_bytes(message)
    assert api['main'](['--tree', str(staged_tree), '--message-file', str(path), '--commit']) == 0
    assert git(staged_tree, 'cat-file', 'commit', 'HEAD').split(b'\n\n', 1)[1] == message


def test_commit_uses_tree_object_despite_index_and_message_file_changes(staged_tree, tmp_path,
                                                                     monkeypatch):
    message = tmp_path / 'message'
    checked_message = b'release 1\n'
    message.write_bytes(checked_message)
    checked_tree = git(staged_tree, 'write-tree').strip()
    namespace = api['main'].__globals__
    original = namespace['git_output']
    scanned = []

    def race(tree, *args, **kwargs):
        if args[0] == 'ls-tree':
            scanned.append(args[-1].encode())
            (tree / 'clean.txt').write_text('neutral-token')
            git(tree, 'add', 'clean.txt')
            message.write_bytes(b'neutral-token')
        return original(tree, *args, **kwargs)

    monkeypatch.setitem(namespace, 'git_output', race)
    assert api['main'](['--tree', str(staged_tree), '--message-file', str(message), '--commit']) == 0
    headers, actual_message = git(staged_tree, 'cat-file', 'commit', 'HEAD').split(b'\n\n', 1)
    assert scanned == [checked_tree]
    assert headers.splitlines()[0] == b'tree ' + checked_tree
    assert actual_message == checked_message
    assert git(staged_tree, 'write-tree').strip() != checked_tree


@pytest.mark.parametrize('mismatch', ['tree', 'message', 'read-error'])
@pytest.mark.parametrize('state', ['unborn', 'branch', 'detached'])
def test_verification_failure_rolls_back_ref(staged_tree, monkeypatch, mismatch, state):
    parent = None
    if state != 'unborn':
        git(staged_tree, 'commit', '-qm', 'initial snapshot')
        parent = git(staged_tree, 'rev-parse', 'HEAD').strip()
        if state == 'detached':
            git(staged_tree, 'checkout', '--detach', '-q')
    # mktree takes stdin, unlike the small git test helper.
    empty_tree = subprocess.check_output(['git', '-C', str(staged_tree), 'mktree'],
                                         input=b'').strip().decode()
    namespace = api['main'].__globals__
    original = namespace['git_output']
    created = []

    def corrupt(tree, *args, **kwargs):
        if args[0] == 'commit-tree':
            if mismatch == 'tree':
                args = (args[0], empty_tree, *args[2:])
            elif mismatch == 'message':
                kwargs['input'] = b'neutral-token\n'
            result = original(tree, *args, **kwargs)
            created.append(result.strip())
            return result
        if args[:2] == ('cat-file', 'commit'):
            # Verification must run after publication, so its failure exercises rollback.
            assert git(tree, 'rev-parse', 'HEAD').strip() == created[0]
            if mismatch == 'read-error':
                raise OSError('simulated object read failure')
        return original(tree, *args, **kwargs)

    monkeypatch.setitem(namespace, 'git_output', corrupt)
    with pytest.raises((ValueError, OSError), match='differs|read failure'):
        api['commit_checked'](staged_tree, b'release 1\n')
    if parent is None:
        assert subprocess.run(['git', '-C', str(staged_tree), 'rev-parse', '--verify', 'HEAD'],
                              capture_output=True).returncode != 0
    else:
        assert git(staged_tree, 'rev-parse', 'HEAD').strip() == parent


def test_concurrent_ref_change_is_not_overwritten(staged_tree, monkeypatch):
    git(staged_tree, 'commit', '-qm', 'initial snapshot')
    namespace = api['main'].__globals__
    original = namespace['git_output']
    concurrent = []

    def race(tree, *args, **kwargs):
        if args[0] == 'commit-tree':
            other = original(tree, *args, input=b'concurrent commit\n').strip().decode()
            git(tree, 'update-ref', 'HEAD', other)
            concurrent.append(other.encode())
        return original(tree, *args, **kwargs)

    monkeypatch.setitem(namespace, 'git_output', race)
    with pytest.raises(subprocess.CalledProcessError):
        api['commit_checked'](staged_tree, b'release 1\n')
    assert git(staged_tree, 'rev-parse', 'HEAD').strip() == concurrent[0]


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-16-le', 'utf-16-be'])
@pytest.mark.parametrize('offset', [0, 1])
@pytest.mark.parametrize('bom', [False, True])
def test_binary_encodings_preserve_case_and_word_boundaries(tree, encoding, offset, bom):
    rules = api['load_rules'](tree)
    marker = {'utf-8': b'\xef\xbb\xbf', 'utf-16-le': b'\xff\xfe',
              'utf-16-be': b'\xfe\xff'}[encoding] if bom else b''
    def payload(text):
        # NUL padding keeps adjacent Unicode letters intact in both endian views.
        return b'\xff' * offset + marker + b'\0\0' + text.encode(encoding) + b'\0\0\xff'
    # Case folding and word boundaries apply in every encoded view.
    for text in ('neutral-token', 'NeUtRaL-ToKeN'):
        assert list(api['blob_findings'](payload(text), 'binary', rules))
    for text in ('prefixneutral-token', 'neutral-token_suffix',
                 'éneutral-token', 'neutral-tokené'):
        assert not list(api['blob_findings'](payload(text), 'binary', rules))


@pytest.mark.parametrize('encoding', ['utf-16-le', 'utf-16-be'])
@pytest.mark.parametrize('offset', [0, 1])
@pytest.mark.parametrize('bom', [False, True])
@pytest.mark.parametrize('surface', ['export', 'zip', 'commit', 'staged-commit'])
def test_embedded_utf16_blocks_export_and_commit(staged_tree, encoding, offset, bom, surface):
    marker = (b'\xff\xfe' if encoding == 'utf-16-le' else b'\xfe\xff') if bom else b''
    # Includes the reviewer's exact odd-offset payload and its BOM variant.
    payload = b'\xff' * offset + marker + 'neutral-token'.encode(encoding) + b'\xff'
    path = staged_tree / 'clean.txt'
    if surface == 'zip':
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('payload.bin', payload)
    else:
        path.write_bytes(payload)
    git(staged_tree, 'add', 'clean.txt')
    if surface == 'staged-commit':
        path.write_text('ordinary content')
    with pytest.raises(ValueError, match='private denylist match'):
        if surface in ('export', 'zip'):
            api['check_tree'](staged_tree, 'release 1')
        else:
            api['commit_checked'](staged_tree, b'release 1\n')
    assert subprocess.run(['git', '-C', str(staged_tree), 'rev-parse', '--verify', 'HEAD'],
                          capture_output=True).returncode != 0


@pytest.mark.parametrize('incoming_override', [False, True])
def test_module_builder_installs_neutral_rules_without_private_config(tmp_path, incoming_override):
    # A fresh process exercises actual pytest fixture ordering, with neither a
    # default private configuration nor a usable incoming override.
    home = tmp_path / 'empty-home'
    home.mkdir()
    env = dict(os.environ, HOME=str(home))
    env.pop('HF_EXPORT_DENYLIST', None)
    if incoming_override:
        env['HF_EXPORT_DENYLIST'] = str(tmp_path / 'nonexistent-denylist')
    result = subprocess.run(
        [sys.executable, '-m', 'pytest', '-q',
         'tests/test_export.py::test_module_export_uses_neutral_rules',
         '--basetemp', str(tmp_path / 'child-pytest')],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
