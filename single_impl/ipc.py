# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Private bounded pipe transport; every endpoint owns a process group."""
import json
import struct
from interop_ipc import OwnedPipes, read_exact, write_all

class Process(OwnedPipes):
    # Mercury's native active-session teardown has a 25-second air deadline.
    # Preserve native shutdown and group ownership before forced retirement.
    eof_grace = 30

    def read(self,size=0):
        n=struct.unpack('<I',read_exact(self.process.stdout,4,self.timeout))[0]
        if n>1048576:raise ValueError('oversize event frame')
        reply=json.loads(read_exact(self.process.stdout,n,self.timeout))
        return reply,read_exact(self.process.stdout,size,self.timeout) if size else b''
    def request(self,request,pcm=b'',size=0):
        write_all(self.process.stdin,json.dumps(request).encode()+b'\n'+pcm,self.timeout)
        return self.read(size)
