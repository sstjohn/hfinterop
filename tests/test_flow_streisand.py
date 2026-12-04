# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_xaranext import check_capability, check_pipe


def test_streisand_capability():
    check_capability('xara-streisand')


def test_streisand_native_flow():
    check_pipe('xara-streisand')
