# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Occupied-bandwidth class ceilings by protocol and setting.

Standard library only: the report reads them without the bench's numerical dependencies."""
from single_impl.contracts import KITS as SINGLE

CLASSES={('pactor1',500):500,('pactor2',500):500,('pactor3',2400):3000,('pactor4',2400):3000,('ardop1',200):200,('ardop1',500):500,('vara',500):500,
         ('ardop1',1000):1000,('ardop1',2000):3000,('vara',2300):3000,('vara',2750):3000,
         **{(SINGLE[kit]['protocol'],setting):ceiling for kit,rows in (
            ('mercury',((500,500),(2300,3000),(2750,3000))),
            ('data2g',((500,500),(1200,1200),(2300,3000))),
            ('aether',((500,500),(2300,3000)))) for setting,ceiling in rows}}
