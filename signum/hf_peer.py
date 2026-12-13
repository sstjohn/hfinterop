# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Use the hf kit's build selection and staged PACTOR endpoint."""
from hf import paths


def setup(source):
    return paths.setup(source)


def descriptor():
    return paths.descriptor(protocol='pactor1', surface='core-session')
