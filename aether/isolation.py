# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Observe kernel restrictions independently of native initialization."""
def probe():
    import ctypes as C
    import os
    from pathlib import Path
    libc=C.CDLL(None,use_errno=True);sockets=[]
    for family in (1,2,10):
        fd=libc.socket(family,1,0);sockets.append(dict(family=family,denied=fd<0,errno=C.get_errno()))
        if fd>=0:os.close(fd)
    fd=libc.open(b'/dev/zero',0);device=dict(denied=fd<0,errno=C.get_errno())
    if fd>=0:os.close(fd)
    descriptors=[]
    for p in Path('/proc/self/fd').iterdir():
        try:descriptors.append(dict(fd=int(p.name),target=os.readlink(p)))
        except OSError:pass
    return dict(sockets=sockets,device=device,descriptors=descriptors)
