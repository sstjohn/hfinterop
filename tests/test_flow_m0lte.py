# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_kestrel import check_exclusion


def test_m0lte_throughput_reason():
    check_exclusion('ardop1', 'm0lte', 'm0lte-combined-native-barrier')
