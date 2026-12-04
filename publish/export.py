# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Copy reviewed files into an empty public release tree.
Exclude development Git history."""
import argparse
from pathlib import Path
import shutil
import tomllib
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_denylist import check_tree, load_rules

ROOT = Path(__file__).resolve().parents[1]


def export(out, message=None):
    out = Path(out).resolve()
    load_rules(out)
    if message is None:
        version = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']
        message = f'hfinterop {version}\n'
    paths = tomllib.loads((ROOT / 'publish/manifest.toml').read_text())['files']
    if len(paths) != len(set(paths)):
        raise ValueError('duplicate manifest entry')
    for name in paths:
        path = Path(name)
        if path.is_absolute() or any(part in {'..', '.git', 'results'} for part in path.parts):
            raise ValueError(f'unsafe manifest entry: {name}')
        source = ROOT / path
        if source.resolve() != source or not source.is_file():
            raise ValueError(f'not a regular source file: {name}')
    out = Path(out).resolve()
    if out.exists() and any(p.name != '.git' for p in out.iterdir()):
        raise ValueError(f'export destination must be empty apart from .git: {out}')
    out.mkdir(parents=True, exist_ok=True)
    for name in paths:
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    check_tree(out, message)
    return paths


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--message-file', type=Path, help='Select a release message file. Default: hfinterop VERSION from package metadata.')
    args = parser.parse_args()
    try:
        paths = export(args.out, args.message_file.read_text() if args.message_file else None)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f'Exported {len(paths)} reviewed files to {args.out}')
