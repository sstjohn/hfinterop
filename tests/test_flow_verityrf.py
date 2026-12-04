# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_kestrel import check_exclusion


def test_verityrf_throughput_reason():
    check_exclusion('vara', 'verityrf', 'verityrf-blocking-listen')
