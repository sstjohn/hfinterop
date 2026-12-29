# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Keep each kit's bare-name imports apart in one pytest session.

The root and tests/ are importable by plain name, as the checks expect. A kit
imports its helpers by bare name (checks, paths, prepare, run) from its own
directory, as `hfinterop --kit NAME selftest` does in a fresh interpreter.
Here each kit's checks see only that kit's bare-name modules and sys.path.
"""
import functools
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parent
real = functools.cache(os.path.realpath)
KITS = frozenset(real(p.parent) for p in ROOT.glob('*/checks.py') if not (p.parent / '__init__.py').exists())
saved = {}
active = None
# `python -m pytest` run from the checkout's parent puts that directory on sys.path.
sys.path[:] = [entry for entry in sys.path if real(entry) != str(ROOT.parent)]


def kit_of(path):
    parent = real(os.path.dirname(path))
    return parent if parent in KITS else None


def home(module):
    origin = getattr(module, '__file__', None)
    return origin and real(os.path.dirname(origin))


def local(name, module):
    # Bare-name imports only; load_kit's uniquely named copies are shared on purpose.
    origin = getattr(module, '__file__', None)
    return origin is not None and name == Path(origin).stem and home(module) in KITS


def enter(kit):
    global active
    if kit == active:
        return
    modules = {name: module for name, module in sys.modules.items() if local(name, module)}
    saved[active] = sys.path[:], modules
    for name in modules:
        del sys.modules[name]
    path, modules = saved.get(kit) or ([kit, *saved[None][0]], {})
    sys.path[:] = path
    sys.modules.update(modules)
    active = kit


def pytest_collectstart(collector):
    if isinstance(collector, pytest.Module):
        enter(kit_of(collector.path))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    enter(kit_of(item.path))
    visible = {real(entry) for entry in sys.path if entry}
    stray = sorted(name for name, module in sys.modules.items() if local(name, module) and home(module) not in visible)
    assert not stray, f'{item.nodeid} sees kit modules from outside its sys.path: {stray}'

