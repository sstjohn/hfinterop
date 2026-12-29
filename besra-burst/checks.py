# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free checks of this kit's entry."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
HERE = Path(__file__).resolve().parent
KIT = HERE.name


def test_peer_free_kit_is_a_burst_kit_pinned_with_besra_to_one_tag():
    from ardop.contracts import BURST_KITS, PREPARED, capabilities, local_kits
    from ardop.sources import pins
    assert KIT in BURST_KITS and KIT in PREPARED
    assert pins()[KIT] == pins()['besra']
    assert pins()[KIT]['tag'] == 'v0.10.3' and pins()[KIT]['commit'] is None and local_kits()[KIT]['build'] == 'besra'
    assert capabilities()[KIT]['burst_widths'] == [500, 1000, 2000, 2400]


def test_peer_free_station_commands_turn_burst_off_each_way():
    from ardop.burst import station_commands, switches
    assert switches(KIT) == ('forced', 'host', 'start')
    assert 'BESRABURST TRUE' in station_commands(KIT, 'N0AAA', 500)
    assert 'BESRABURST FALSE' in station_commands(KIT, 'N0AAA', 500, off='host')
    assert not any(c.startswith('BESRABURST') for c in station_commands(KIT, 'N0AAA', 500, off='start'))
