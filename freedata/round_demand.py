# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Execute each enabled native send_data round with HIGH and a 64 KiB reference."""
from throughput_demand import REFERENCE, check
from throughput_workload import HIGH

KIT = 'freedata'


def measure(ctx):
    from freedata_server.arq_session_iss import ARQSessionISS, ISS_State
    from freedata_server.arq_session import ARQSession
    inventory = [dict(speed=speed, mode=str(level['mode'].value)) for speed, level in ARQSession.SPEED_LEVEL_DICT.items()]
    rows=[]
    for speed in ARQSession.SPEED_LEVEL_DICT:
        cases=[]
        for available in (HIGH,REFERENCE):
            session=ARQSessionISS(ctx,'N1CALL-0',bytes((i*37+13)%256 for i in range(available)),0)
            session.id=1
            # This fixture represents an established session. Native statistics
            # divide by its age; do not invent wall time at the sample-zero probe.
            session.session_started-=1
            session.state=ISS_State.INFO_SENT
            captures=[]
            def launch(frames,*args,**kwargs):captures.extend(bytes(f) for f in frames)
            session.launch_twr=launch
            session.send_data(dict(speed_level=speed,flag=dict(ABORT=False,FINAL=False,CHECKSUM=False)))
            if session.frames_per_burst!=1:raise ValueError('native round inventory changed')
            cases.append(dict(available=available,requested_speed=speed,actual_speed=session.speed_level,
                bytes=session.expected_byte_offset,frames=[f.hex() for f in captures]))
        rows.append(dict(speed=speed,mode=str(ARQSession.SPEED_LEVEL_DICT[speed]['mode'].value),
                         bounded=cases[0],reference=cases[1]))
    ctx.state_manager.setARQ(False)
    return dict(inventory=inventory,rows=rows)


def assess(header, rows):
    """The rows' maximum, and their errors against the native speed-level inventory."""
    inventory = {level['speed']: level['mode'] for level in header['inventory']}
    if len(inventory) != len(header['inventory']) or not inventory:
        raise ValueError('missing or duplicate native speed levels')
    errors = []
    if sorted(row['speed'] for row in rows) != sorted(inventory):
        errors.append('native rounds differ from the native speed levels')
    for row in rows:
        bounded, reference = row['bounded'], row['reference']
        if (row['mode'] != inventory.get(row['speed']) or (bounded['available'], reference['available']) != (HIGH, REFERENCE)
                or any(case['requested_speed'] != row['speed'] or type(case['bytes']) is not int or case['bytes'] <= 0
                       for case in (bounded, reference))):
            errors.append('invalid native round accounting')
        if row['speed'] != reference['actual_speed'] or row['speed'] != bounded['actual_speed']:
            errors.append('native round mode not exercised')
        if {k: v for k, v in bounded.items() if k != 'available'} != {k: v for k, v in reference.items() if k != 'available'}:
            errors.append('host-queue-round-shortened')
    maximum = max((row['reference']['bytes'] for row in rows), default=None)
    if (maximum or 0) > HIGH:
        errors.append('host-queue-demand-exceeded')
    return maximum, errors


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    def uncovered(header, rows):
        found = {row['mode'] for row in rows}
        return [m['id'] for m in modes or () if m['kind'] == 'data' and m['id'] not in found]
    return check(evidence, KIT, descriptor, lambda d: d['source_receipt']['binding'], assess, uncovered)
