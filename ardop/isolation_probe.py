# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Refusal-path probe, run under the station's actual kernel policy."""
import errno
import json
import os
from pathlib import Path
import socket
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ardop.isolation import install_linux
install_linux()
results=[]
for family,endpoint in ((socket.AF_INET,('0.0.0.0',0)),(socket.AF_INET,('127.0.0.1',1)),
                        (socket.AF_INET6,('::',0)),(socket.AF_INET6,('::1',1))):
    sock=None
    try:
        sock=socket.socket(family,socket.SOCK_STREAM)
        if endpoint[1]==0:sock.bind(endpoint)
        else:sock.connect(endpoint)
        results.append(dict(operation='socket',endpoint=endpoint,denied=False))
    except OSError as e:results.append(dict(operation='socket',endpoint=endpoint,denied=e.errno in (errno.EPERM,errno.EACCES),errno=e.errno))
    finally:
        if sock:sock.close()
try:
    fd=os.open('/dev/tty',os.O_RDONLY|os.O_NONBLOCK)
    os.close(fd);results.append(dict(operation='device-open',denied=False))
except OSError as e:results.append(dict(operation='device-open',denied=e.errno in (errno.EPERM,errno.EACCES),errno=e.errno))
fd=int(sys.argv[1])
try:os.fstat(fd);results.append(dict(operation='inherited-descriptor',denied=False))
except OSError as e:results.append(dict(operation='inherited-descriptor',denied=e.errno==errno.EBADF,errno=e.errno))
print(json.dumps(results))
raise SystemExit(0 if all(r['denied'] for r in results) else 1)
