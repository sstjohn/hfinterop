# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Execute each enabled native send_data round with HIGH and a 64 KiB reference."""
from throughput_workload import HIGH


def measure(ctx):
    from freedata_server.arq_session_iss import ARQSessionISS, ISS_State
    from freedata_server.arq_session import ARQSession
    rows=[]
    for speed in ARQSession.SPEED_LEVEL_DICT:
        cases=[]
        for available in (HIGH,65536):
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
        if any(c['actual_speed']!=speed for c in cases):raise ValueError('native round mode not exercised')
        if {k:v for k,v in cases[0].items() if k!='available'}!={k:v for k,v in cases[1].items() if k!='available'}:
            raise ValueError('host-queue-demand-exceeded: HIGH shortens native round')
        rows.append(dict(speed=speed,bounded=cases[0],reference=cases[1]))
    maximum=max(r['reference']['bytes'] for r in rows)
    if not 0<maximum<=HIGH:raise ValueError('host-queue-demand-exceeded')
    ctx.state_manager.setARQ(False)
    return dict(rows=rows,maximum_bytes=maximum,coverage='all-enabled-native-rounds/1',
                high=HIGH,reference=65536,high_shortens_rounds=False)
