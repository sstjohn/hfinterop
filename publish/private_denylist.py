# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Check private denylist rules before export or commit.
Block the operation if a check fails."""
from __future__ import annotations

import argparse
import io
import os
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def load_rules(tree: Path) -> list[re.Pattern[str]]:
    path = Path(os.environ.get('HF_EXPORT_DENYLIST',
                               '~/.config/hfmodem/export-denylist')).expanduser().resolve()
    if any(path.is_relative_to(root.resolve()) for root in (ROOT, tree)):
        raise ValueError('private denylist must be outside the source and export repositories')
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeError):
        raise ValueError('private denylist is missing or unreadable') from None
    rules = []
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        try:
            rule = re.compile(line, re.IGNORECASE)
        except re.error:
            raise ValueError(f'invalid private denylist rule at line {number}') from None
        if rule.search(''):
            raise ValueError(f'empty-match private denylist rule at line {number}')
        # Bound the entire expression, including all alternation branches.
        # Letters, digits and underscore are word characters; punctuation separates.
        # Keep scanning encoded data: skipping a line could hide adjacent prose.
        try:
            rule = re.compile(r'(?<!\w)(?:' + line + r')(?!\w)', re.IGNORECASE)
        except re.error:
            raise ValueError(f'invalid private denylist rule at line {number}') from None
        rules.append(rule)
    if not rules:
        raise ValueError('private denylist is empty')
    return rules


def text_findings(text: str, label: str, rules: list[re.Pattern[str]]):
    """Report matched text and locations.
    Keep private rules out of the report."""
    seen = set()
    for rule in rules:
        for match in rule.finditer(text):
            key = (match.start(), match.end())
            if key in seen:
                continue
            seen.add(key)
            line = text.count('\n', 0, match.start()) + 1
            yield f'{label}:{line}: {match.group()!r}'


def blob_findings(data: bytes, label: str, rules: list[re.Pattern[str]]):
    # UTF-8 includes ASCII and finds text at any byte offset. UTF-16 code
    # units can start at either parity inside binary data, with or without a
    # BOM. Decode each view once for all rules; replacement preserves boundaries
    # around malformed bytes rather than joining text across them.
    view = memoryview(data)
    yield from text_findings(str(view, 'utf-8', errors='replace'), label, rules)
    for encoding in ('utf-16-le', 'utf-16-be'):
        for offset in (0, 1):
            suffix = f' ({encoding}, byte alignment {offset})'
            # A memoryview avoids copying the entire blob for the odd alignment.
            yield from text_findings(str(view[offset:], encoding, errors='replace'),
                                     label + suffix, rules)
    stream = io.BytesIO(data)
    if zipfile.is_zipfile(stream):
        try:
            with zipfile.ZipFile(stream) as archive:
                for member in archive.infolist():
                    member_label = f'{label}!{member.filename}'
                    yield from text_findings(member.filename, f'{member_label}: member path', rules)
                    yield from blob_findings(archive.read(member), member_label, rules)
        except (OSError, RuntimeError, zipfile.BadZipFile, NotImplementedError):
            raise ValueError(f'unreadable export archive: {label}') from None


def tree_findings(tree: Path, message: str):
    tree = Path(tree).resolve()
    rules = load_rules(tree)
    if not tree.is_dir():
        raise ValueError('export tree is missing')
    yield from text_findings(message, 'release commit message', rules)
    def unreadable(error):
        raise error
    for directory, dirs, files in os.walk(tree, followlinks=False, onerror=unreadable):
        if Path(directory) == tree:
            dirs[:] = [name for name in dirs if name != '.git']
            files = [name for name in files if name != '.git']
        dirs.sort()
        for name in sorted(dirs + files):
            path = Path(directory) / name
            rel = path.relative_to(tree).as_posix()
            yield from text_findings(rel, f'export path {path}', rules)
            if path.is_symlink():
                reject_findings(text_findings(os.readlink(path), f'link target {path}', rules))
                raise ValueError(f'export symlink is not supported: {rel}')
            if name in files:
                if not path.is_file():
                    raise ValueError(f'export entry is not a regular file: {rel}')
                yield from blob_findings(path.read_bytes(), str(path), rules)


def reject_findings(findings) -> None:
    hits = list(findings)
    if hits:
        raise ValueError('private denylist match:\n' + '\n'.join(hits))


def check_tree(tree: Path, message: str) -> None:
    reject_findings(tree_findings(tree, message))


def git_command(tree: Path, *args) -> list[str]:
    # update-ref can run reference-transaction hooks too. Disable all hooks for
    # the entire plumbing path, and inspect real objects rather than replacements.
    return ['git', '--no-replace-objects', '-c', f'core.hooksPath={os.devnull}',
            '-c', 'commit.gpgSign=false', '-C', str(tree), *args]


def git_output(tree: Path, *args, **kwargs) -> bytes:
    return subprocess.check_output(git_command(tree, *args), **kwargs)


def check_index(tree: Path, message: bytes | str) -> str:
    """Freeze the index.
    Scan the immutable tree selected for commit."""
    tree = Path(tree).resolve()
    top = os.fsdecode(git_output(tree, 'rev-parse', '--show-toplevel')).strip()
    if Path(top).resolve() != tree:
        raise ValueError('release tree must be the repository root')
    oid = git_output(tree, 'write-tree').strip().decode('ascii')
    rules = load_rules(tree)
    if isinstance(message, str):
        message = message.encode('utf-8')
    reject_findings(blob_findings(message, 'release commit message', rules))
    entries = git_output(tree, 'ls-tree', '-r', '-t', '-z', oid)
    if not entries:
        raise ValueError('release index is empty')
    for entry in entries.split(b'\0'):
        if not entry:
            continue
        metadata, name = entry.split(b'\t', 1)
        mode, kind, blob = metadata.split()
        rel = os.fsdecode(name)
        reject_findings(text_findings(rel, f'staged path {rel}', rules))
        if mode == b'040000' and kind == b'tree':
            continue
        if mode not in (b'100644', b'100755') or kind != b'blob':
            raise ValueError(f'unsupported staged entry: {rel}')
        data = git_output(tree, 'cat-file', 'blob', blob.decode('ascii'))
        reject_findings(blob_findings(data, rel, rules))
    return oid


def commit_checked(tree: Path, message: bytes) -> str:
    """Commit only the scanned tree and message.
    Restore the previous ref if verification fails."""
    tree = Path(tree).resolve()
    # Capture the expected ref before scanning so a concurrent commit fails CAS.
    symbolic = subprocess.run(git_command(tree, 'symbolic-ref', '-q', 'HEAD'),
                              capture_output=True, check=False)
    if symbolic.returncode not in (0, 1):
        symbolic.check_returncode()
    ref = symbolic.stdout.strip().decode('utf-8') if symbolic.returncode == 0 else 'HEAD'
    previous = subprocess.run(git_command(tree, 'rev-parse', '--verify', '--quiet', ref),
                              capture_output=True, check=False)
    if previous.returncode not in (0, 1):
        previous.check_returncode()
    parent = previous.stdout.strip().decode('ascii') if previous.returncode == 0 else None
    if parent is None and ref == 'HEAD':
        raise ValueError('release HEAD is invalid')
    check_tree(tree, message.decode('utf-8'))
    scanned = check_index(tree, message)
    args = ['commit-tree', scanned]
    if parent is not None:
        args.extend(['-p', parent])
    commit = git_output(tree, *args, '-F', '-', input=message).strip().decode('ascii')
    git_output(tree, 'update-ref', '--no-deref', ref, commit, parent or '0' * len(scanned))
    try:
        raw = git_output(tree, 'cat-file', 'commit', commit)
        headers, separator, actual_message = raw.partition(b'\n\n')
        if (not separator or headers.split(b'\n', 1)[0] != b'tree ' + scanned.encode('ascii')
                or actual_message != message):
            raise ValueError('created release commit differs from scanned tree or message')
    except (ValueError, OSError, subprocess.CalledProcessError):
        # Compare-and-swap rollback must never overwrite another writer's ref.
        if parent is None:
            git_output(tree, 'update-ref', '--no-deref', '-d', ref, commit)
        else:
            git_output(tree, 'update-ref', '--no-deref', ref, parent, commit)
        raise
    return commit


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tree', required=True, type=Path)
    parser.add_argument('--message-file', required=True, type=Path)
    parser.add_argument('--commit', action='store_true',
                        help='Commit the checked immutable tree and message with hooks disabled.')
    args = parser.parse_args(argv)
    try:
        message = args.message_file.read_bytes()
        if args.commit:
            commit_checked(args.tree, message)
        else:
            check_tree(args.tree, message.decode('utf-8'))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')
    print('Private denylist check passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
