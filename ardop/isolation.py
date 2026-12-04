# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Worker isolation policy: device and network access are denied."""
import ctypes as C
import errno
import json
import os
from pathlib import Path
import platform as platform_module
import sys

FORBIDDEN={'CAPTURE','PLAYBACK','LOGDIR','CAT','PTT','RADIOCTRL','RADIOCOMMAND',
           'INPUTNOISE','CLOSE','DEBUGLOG','LOGLEVEL','CONSOLELOG'}

def forbidden_command(command):
    words=command.upper().split()
    return bool(words) and (words[0] in FORBIDDEN or words[0] in ('FECSEND','FECMODE') or (words[0]=='PROTOCOLMODE' and len(words)>1 and words[1]!='ARQ'))


def wrap(argv,scratch,*,platform=None):
    platform=platform or sys.platform
    if platform=='darwin':
        path=Path(scratch)/'station.sb'
        # Libraries and pinned sources are readable. File output is confined to
        # the fresh station directory. All network and device I/O is denied.
        policy='(version 1)\n(allow default)\n(deny network*)\n(deny file-write*)\n'
        policy+=f'(allow file-write* (subpath {json.dumps(str(Path(scratch).resolve()))}))\n'
        policy+='(deny file-read* file-write* (subpath "/dev"))\n'
        policy+='(allow file-read* file-write* (literal "/dev/null"))\n'
        policy+='(allow file-read* (literal "/dev/urandom") (literal "/dev/random"))\n'
        path.write_text(policy)
        return ['/usr/bin/sandbox-exec','-f',str(path),*argv]
    if platform=='linux':return argv  # The worker installs the kernel filters below before native loading.
    raise RuntimeError('unsupported isolation platform')


def install_linux():
    """Deny all socket creation with seccomp; deny device opens with Landlock.

    Landlock grants ordinary filesystem reads and scratch writes while excluding
    device trees. Existing private-pipe descriptors remain usable. Missing kernel
    support is a startup error, never a permissive fallback.
    """
    if sys.platform!='linux':return
    libc=C.CDLL(None,use_errno=True)
    def check(n,what):
        if n<0:raise OSError(C.get_errno(),what)
        return n
    machine=platform_module.machine()
    numbers={'aarch64':(198,435),'x86_64':(41,435)}
    if machine not in numbers:raise RuntimeError('seccomp architecture not declared')
    socket_nr,_=numbers[machine]
    class Filter(C.Structure):_fields_=[('code',C.c_ushort),('jt',C.c_ubyte),('jf',C.c_ubyte),('k',C.c_uint)]
    class Program(C.Structure):_fields_=[('len',C.c_ushort),('filter',C.POINTER(Filter))]
    # Validate architecture before interpreting syscall numbers.
    arch=0xc00000b7 if machine=='aarch64' else 0xc000003e
    filters=(Filter*7)(Filter(0x20,0,0,4),Filter(0x15,1,0,arch),Filter(0x06,0,0,0x80000000),
        Filter(0x20,0,0,0),Filter(0x15,0,1,socket_nr),Filter(0x06,0,0,0x00050000|errno.EPERM),Filter(0x06,0,0,0x7fff0000))
    check(libc.prctl(38,1,0,0,0),'no_new_privs')
    prog=Program(7,filters);check(libc.prctl(22,2,C.byref(prog),0,0),'seccomp')
    # Landlock read-file access is permitted under every top-level directory
    # except /dev. Within /dev only the non-device service files below are allowed.
    class Ruleset(C.Structure):_fields_=[('handled_access_fs',C.c_uint64)]
    class Beneath(C.Structure):_pack_=1;_fields_=[('allowed_access',C.c_uint64),('parent_fd',C.c_int32)]
    access=4|2  # READ_FILE | WRITE_FILE. No station owns a device descriptor.
    rule=Ruleset(access)
    fd=check(libc.syscall(444,C.byref(rule),C.sizeof(rule),0),'landlock_create_ruleset')
    try:
        paths=[p for p in Path('/').iterdir() if p.name!='dev']
        paths += [Path.cwd(),Path('/dev/null'),Path('/dev/urandom'),Path('/dev/random')]
        for path in paths:
            # Follow top-level symlinks to their actual read-only system paths.
            try:child=os.open(path,os.O_PATH|os.O_CLOEXEC)
            except OSError:continue
            try:
                allowed=access if path in (Path.cwd(),Path('/dev/null')) else 4
                attr=Beneath(allowed,child);check(libc.syscall(445,fd,1,C.byref(attr),0),'landlock_add_rule')
            finally:os.close(child)
        check(libc.syscall(446,fd,0),'landlock_restrict_self')
    finally:os.close(fd)


def audit():
    """Observe and refuse Python-side device/config/network escape requests."""
    def hook(event,args):
        if event.startswith('socket.') or event in ('os.system','os.posix_spawn'):
            raise PermissionError('station network/process service forbidden')
        if event=='open' and isinstance(args[0],(str,bytes)):
            path=Path(os.fsdecode(args[0])).resolve()
            if path.is_relative_to('/dev') and str(path) not in ('/dev/null','/dev/random','/dev/urandom'):
                raise PermissionError('station device open forbidden')
    sys.addaudithook(hook)
