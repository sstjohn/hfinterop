# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run host-interface robustness cases against one implementation.

Targets are a kit endpoint started through its own launch path, a command
that starts the implementation's own TCP host server, or host ports already
listening. Kit and launched targets start fresh for every case, so a case id
and root seed replay it exactly.

Each target has a seam: how host bytes reach the implementation. On a raw
stream every byte arrives as sent. Other seams frame the input themselves, so
the families that test framing do not run there."""
import argparse
from contextlib import ExitStack, contextmanager, redirect_stderr
import json
from pathlib import Path
import platform
import queue
import re
import secrets
import shlex
import socket
import subprocess
import sys
import threading
import time
import traceback

import host_fuzz as hf
from interop_kit import INTEROP, sha256
import portable

RATE, BLOCK = 48000, 480
VARA_KITS = ('kestrel', 'opennms', 'speedbird')
NO_HOST_SERVER = ('xara', 'xara-streisand', 'xaranext', 'verityrf')
SEAMS = {
    'raw-stream': 'host bytes reach the implementation as sent',
    'bench-framer': "the bench's ARDOP host framer splits the stream before the native parser",
    'line-per-write-adapter': 'the kit adapter writes each whole command line to the host server at once',
    'in-process-dispatch': 'each command line is dispatched in process, with no host socket',
}
FRAMED = ('split-write', 'pipelined', 'data-framing', 'interleave', 'missing-terminator')
WRITE_GAP = .02
SEND_TIMEOUT = 5


class Stalled(Exception):
    pass


def log_tail(path):
    try:
        return Path(path).read_text(errors='replace')[-4000:]
    except OSError:
        return ''


def raised(tail):
    """The final exception line of a Python traceback in a log, if the log ends with one."""
    if 'Traceback' not in tail:
        return None
    lines = [line for line in tail.splitlines() if line.strip()]
    return lines[-1] if lines and re.match(r'\w+(Error|Exception)\b', lines[-1]) else None


class Transport:
    """Host-side view of one endpoint: sends, received events and liveness."""
    process = None

    def __init__(self, iface, transcript):
        self.iface, self.transcript = iface, transcript
        self.events, self.closed, self.exit, self.phase = [], False, None, 'preamble'
        self.started = time.monotonic()

    def clock(self):
        return time.monotonic() - self.started

    def record(self, direction, port, payload):
        entry = dict(t=round(self.clock(), 4), phase=self.phase, dir=direction, port=port)
        if isinstance(payload, bytes):
            entry['hex'] = payload.hex()
        else:
            entry['text'] = payload
        self.transcript.append(entry)

    def received(self, port, payload):
        self.events.append((port, payload))
        self.record('rx', port, payload)

    def apply(self, op):
        if op['op'] == 'send':
            blob = bytes.fromhex(op['hex'])
            self.record('tx', op['port'], blob)
            self.send(op['port'], blob)
        elif op['op'] == 'pause':
            self.wait(op['seconds'])
        else:
            self.record('tx', op['port'], 'reconnect')
            self.reconnect(op['port'])

    def ended(self):
        return self.closed or self.exit is not None

    def preamble(self):
        for line in self.iface.preamble:
            self.apply(hf.send(self.iface.ports[0], line.encode() + b'\r'))

    def attribute(self):
        """Observation changes when an exit belongs to the bench rather than the implementation."""
        return {}


class Tcp(Transport):
    """Host ports on TCP. Command-port bytes are reported as CR-terminated lines.

    Writes leave at least WRITE_GAP between them, with Nagle off, so each
    write tends to arrive as its own segment; TCP gives no guarantee of it."""
    def __init__(self, iface, transcript, address, ports, process=None, ready=0):
        super().__init__(iface, transcript)
        self.address, self.ports, self.process = address, ports, process
        self.inbox, self.sockets, self.lines, self.generation = queue.Queue(), {}, {}, {}
        self.last_write = 0
        for port in ports:
            self.connect(port, ready)

    def connect(self, port, ready=0):
        self.generation[port] = generation = self.generation.get(port, -1) + 1
        self.lines[port] = b''
        deadline = time.monotonic() + ready
        while True:
            try:
                sock = socket.create_connection((self.address, self.ports[port]), timeout=SEND_TIMEOUT)
                break
            except OSError as error:
                self.poll_exit()
                if time.monotonic() >= deadline or self.exit is not None:
                    self.closed = True
                    self.record('event', port, f'connect failed: {error}')
                    return
                time.sleep(.05)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sockets[port] = sock

        def read():
            while True:
                try:
                    blob = sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    blob = b''
                self.inbox.put((port, generation, blob))
                if not blob:
                    return
        threading.Thread(target=read, daemon=True).start()

    def send(self, port, blob):
        if port not in self.sockets:
            self.closed = True
            return
        time.sleep(max(0, self.last_write + WRITE_GAP - time.monotonic()))
        try:
            self.sockets[port].sendall(blob)
        except socket.timeout as error:
            self.record('event', port, f'send did not complete within {SEND_TIMEOUT} s')
            raise Stalled('host port stopped reading') from error
        except OSError as error:
            self.closed = True
            self.record('event', port, f'send failed: {error}')
        self.last_write = time.monotonic()

    def reconnect(self, port):
        old = self.sockets.pop(port, None)
        if old is not None:
            old.close()
        self.connect(port)

    def wait(self, seconds, until=None):
        deadline = time.monotonic() + seconds
        while True:
            self.poll_exit()
            if until is not None and until():
                return
            left = deadline - time.monotonic()
            if left <= 0:
                return
            try:
                port, generation, blob = self.inbox.get(timeout=min(left, .05))
            except queue.Empty:
                continue
            if generation != self.generation[port]:
                continue
            if not blob:
                self.closed = True
                self.record('event', port, 'closed by endpoint')
            elif port == 'cmd':
                *lines, self.lines[port] = (self.lines[port] + blob).split(b'\r')
                for line in lines:
                    self.received(port, line.decode('latin-1'))
            else:
                self.received(port, blob)

    def poll_exit(self):
        if self.process is not None and self.exit is None and self.process.poll() is not None:
            self.exit = self.process.returncode
            self.record('event', 'process', f'exited {self.exit}')

    def close(self):
        for sock in self.sockets.values():
            sock.close()


class Stepped(Transport):
    """A kit endpoint on the bench's sample clock: waits advance simulated time."""
    at = 0

    def clock(self):
        return self.at / RATE

    def wait(self, seconds, until=None):
        end = self.at + max(BLOCK, int(seconds * RATE))
        while self.at < end and not self.ended():
            if until is not None and until():
                return
            self.step()

    def guarded(self, action):
        try:
            action()
        except TimeoutError as error:
            self.record('event', 'process', f'stalled: {error}')
            raise Stalled(str(error)) from error
        except (EOFError, BrokenPipeError, ConnectionResetError) as error:
            self.exit = self.process.wait(timeout=10)
            self.record('event', 'process', f'ended {self.exit}: {type(error).__name__}: {error}')
        except Exception as error:
            # An in-process endpoint raising is the implementation's own failure.
            if self.process is not None:
                raise
            self.exit = f'{type(error).__name__}: {error}'
            self.record('event', 'process', f'raised {self.exit}')


class VaraStation(Stepped):
    """A VARA kit station as the bench opens it for sessions, with silence on its audio input."""
    PORT_CLOSED = ('command port closed', 'data port closed', 'host port closed')

    def __init__(self, iface, transcript, label, directory, resources):
        super().__init__(iface, transcript)
        import numpy as np
        from types import SimpleNamespace
        from interop_pair import station
        kit, opened = station(label)
        self.silence, self.log = np.zeros(BLOCK), directory / 'endpoint.log'
        args = SimpleNamespace(registered=False, compression='OFF')
        trace = lambda event: self.record('event', 'trace', event)
        self.endpoint = opened.open(args, 2300, trace, 'N0CALL', 'N1CALL', self.log, resources)
        self.process = getattr(self.endpoint, 'process', None)
        resources.enter_context(self.endpoint.driving())
        self.seen, self.got = len(self.endpoint.messages), len(self.endpoint.got)
        self.collect()

    @staticmethod
    def unexpressible(op):
        if op['op'] == 'reconnect':
            return 'the kit adapter is the only client of its host server'
        if op['op'] != 'send' or op['port'] == 'data':
            return None
        blob = bytes.fromhex(op['hex'])
        if not blob.endswith(b'\r'):
            return 'the kit seam carries whole CR-terminated command lines'
        for line in blob[:-1].split(b'\r'):
            if any(b < 32 or b > 126 for b in line):
                return 'the kit seam carries printable ASCII command lines'
            first = line.split(b' ', 1)[0]
            if line.startswith(b'SEND ') or (first.isdigit() and b' ' in line):
                return 'the kit seam reads this line as its own request'
        return None

    def preamble(self):
        pass

    def attribute(self):
        if self.process is None or not isinstance(self.exit, int) or self.exit < 0:
            return {}
        tail = log_tail(self.log)
        stopped = re.findall(r'^kestrel-[\w-]+: (.*)$', tail, re.M)
        if stopped and self.exit == 2:
            if stopped[-1] in self.PORT_CLOSED:
                # The adapter saw the implementation's host server close the port.
                return dict(closed=True, exit=None)
            return dict(reason=f'the kit adapter stopped: {stopped[-1]}')
        if line := raised(tail):
            return dict(error=f'kit adapter: {line}')
        return {}

    def collect(self):
        for line in self.endpoint.messages[self.seen:]:
            self.received('cmd', line)
        if len(self.endpoint.got) > self.got:
            self.received('data', bytes(self.endpoint.got[self.got:]))
        self.seen, self.got = len(self.endpoint.messages), len(self.endpoint.got)

    def send(self, port, blob):
        if port == 'data':
            self.guarded(lambda: self.endpoint.command('SEND ' + blob.hex()))
        else:
            for line in blob[:-1].split(b'\r'):
                self.guarded(lambda: self.endpoint.command(line.decode('ascii')))
                if self.ended():
                    break
        self.collect()

    def step(self):
        self.guarded(lambda: self.endpoint.exchange(self.silence, self.at))
        self.at += BLOCK
        self.collect()


class ArdopWorker(Stepped):
    """An ARDOP kit worker as ARDOP pairs start it, alone on a silent channel."""
    FRAMER = ('command too long', 'invalid command character', 'device/configuration command forbidden',
              'invalid data length')

    def __init__(self, iface, transcript, kit, directory, resources):
        super().__init__(iface, transcript)
        import numpy as np
        from ardop.pair import Endpoint
        from ardop.sources import validate
        self.np = np
        self.endpoint = Endpoint(validate(kit), 'A', directory)
        self.process = self.endpoint.process.p
        resources.callback(self.endpoint.process.close)
        self.log, self.seen = directory / 'A' / 'worker.log', 0

    @staticmethod
    def unexpressible(op, streams):
        if op['op'] == 'reconnect':
            return 'TCP transport is not part of the native parser entry point'
        if op['op'] != 'send':
            return None
        from ardop.host import Commands, Data
        from ardop.isolation import forbidden_command
        blob = bytes.fromhex(op['hex'])
        try:
            if op['port'] == 'cmd':
                for command in streams.setdefault('cmd', Commands()).feed(blob):
                    if forbidden_command(command):
                        return 'the ARDOP worker refuses device and configuration commands'
            else:
                streams.setdefault('data', Data('to-modem')).feed(blob)
        except ValueError as error:
            return f'the ARDOP worker framer refuses it: {error}'
        return None

    def attribute(self):
        if not isinstance(self.exit, int) or self.exit < 0:
            return {}
        tail = log_tail(self.log)
        if framer := next((m for m in self.FRAMER if m in tail), None):
            return dict(reason=f'the ARDOP worker framer refuses it: {framer}')
        line = raised(tail)
        if line and line.startswith(('ValueError', 'RuntimeError', 'AssertionError')):
            return dict(error=f'ARDOP worker: {line}')
        return {}

    def collect(self):
        for event in self.endpoint.events[self.seen:]:
            message = event['message']
            if message.startswith('CMD '):
                self.received('cmd', message[4:])
            elif message.startswith('DATA '):
                _, tag, blob = (message.split(' ', 2) + [''])[:3]
                self.received('data', tag.encode() + bytes.fromhex(blob))
            else:
                self.record('event', 'trace', message)
        self.seen = len(self.endpoint.events)

    def preamble(self):
        for line in self.iface.preamble:
            self.record('tx', 'cmd', self.iface.line(line))
            self.endpoint.offer('command', self.iface.line(line), 0)
        self.guarded(lambda: self.endpoint.barrier(0, self.np.array([])))
        self.collect()

    def send(self, port, blob):
        self.endpoint.offer('command' if port == 'cmd' else 'data', blob, self.at + BLOCK)
        self.step()

    def step(self):
        def advance():
            self.endpoint.output(BLOCK)
            self.at += BLOCK
            self.endpoint.barrier(self.at, self.np.zeros(BLOCK))
        self.guarded(advance)
        self.collect()


class JhostSeam(Transport):
    """The signum JHOST4 seam as its sessions start it; host bytes go through its H request.

    The seam answers each request at once and the native core is not ticked,
    so pauses and the bound do not advance its time."""
    def __init__(self, iface, transcript, protocol, directory, resources, timeout=30):
        super().__init__(iface, transcript)
        from signum import paths
        from signum.staged import Native
        paths.validate()
        self.timeout = timeout
        with (directory / 'native.log').open('wb') as log, redirect_stderr(log):
            self.native = Native(paths.binary(), 'N0CALL', int(protocol[-1]))
        self.process = self.native.process
        resources.callback(self.retire)

    @staticmethod
    def unexpressible(op):
        if op['op'] == 'reconnect':
            return 'the seam is one serial stream with no host connection to reopen'
        return None

    def retire(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()

    def send(self, port, blob):
        box = {}

        def request():
            try:
                box['reply'] = self.native.request('H ' + blob.hex())
            except BaseException as error:
                box['error'] = error
        worker = threading.Thread(target=request, daemon=True)
        worker.start()
        worker.join(self.timeout)
        if worker.is_alive():
            self.record('event', 'process', f'no reply within {self.timeout} s')
            self.retire()
            raise Stalled('seam request stalled')
        error = box.get('error')
        if isinstance(error, (EOFError, BrokenPipeError, ConnectionResetError)):
            self.exit = self.process.wait(timeout=10)
            self.record('event', 'process', f'ended {self.exit}: {type(error).__name__}: {error}')
        elif error is not None:
            raise error
        elif box['reply'].get('host'):
            self.received('host', bytes.fromhex(box['reply']['host']))

    def wait(self, seconds, until=None):
        pass


class KitTarget:
    def __init__(self, kit, protocol='pactor1'):
        self.kit, self.protocol = kit, protocol
        if kit in VARA_KITS:
            self.interface = 'vara'
            self.seam = 'in-process-dispatch' if kit == 'kestrel' else 'line-per-write-adapter'
        elif kit == 'signum':
            self.interface, self.seam = 'ptc', 'raw-stream'
        elif kit in NO_HOST_SERVER:
            raise ValueError(f'{kit} has no host server in its kit')
        else:
            from ardop.contracts import capabilities
            if kit not in capabilities():
                raise ValueError(f'unknown kit: {kit}')
            self.interface, self.seam = 'ardop', 'bench-framer'

    def validate(self):
        if self.interface == 'vara':
            from interop_pair import station
            kit, _ = station(self.kit)
            kit.validate()
            return dict(kind='kit', kit=self.kit, provenance=kit.provenance())
        if self.interface == 'ptc':
            from signum import paths
            from interop_kit import selection
            paths.validate()
            return dict(kind='kit', kit=self.kit, protocol=self.protocol,
                        receipt=selection(paths.receipt()))
        from ardop.sources import validate
        return dict(kind='kit', kit=self.kit, receipt=validate(self.kit))

    def unexpressible(self, case):
        if self.seam != 'raw-stream' and case.family in FRAMED:
            return f'the {self.seam} seam performs this framing itself'
        streams = {}
        for op in case.ops + case.probe:
            reason = (ArdopWorker.unexpressible(op, streams) if self.interface == 'ardop' else
                      VaraStation.unexpressible(op) if self.interface == 'vara' else
                      JhostSeam.unexpressible(op))
            if reason:
                return reason
        return None

    @contextmanager
    def open(self, directory, transcript):
        iface = hf.INTERFACES[self.interface]
        with ExitStack() as resources:
            if self.interface == 'vara':
                yield VaraStation(iface, transcript, self.kit, directory, resources)
            elif self.interface == 'ardop':
                yield ArdopWorker(iface, transcript, self.kit, directory, resources)
            else:
                yield JhostSeam(iface, transcript, self.protocol, directory, resources)


def free_ports(count):
    """A run of `count` consecutive free loopback ports: host servers put data on port + 1."""
    for _ in range(200):
        base = secrets.randbelow(40000) + 20000
        held = []
        try:
            for port in range(base, base + count):
                sock = socket.socket()
                held.append(sock)
                sock.bind(('127.0.0.1', port))
            return base
        except OSError:
            continue
        finally:
            for sock in held:
                sock.close()
    raise RuntimeError('no free loopback ports')


def launcher(template, interface, ready=30):
    """Start `template` per case with {port} and {data_port} filled in, logging to endpoint.log."""
    def launch(directory):
        port = free_ports(1 if interface == 'ptc' else 2)
        argv = [word.replace('{port}', str(port)).replace('{data_port}', str(port + 1))
                for word in shlex.split(template)]
        with (directory / 'endpoint.log').open('wb') as log:
            process = portable.spawn(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        ports = dict(host=port) if interface == 'ptc' else dict(cmd=port, data=port + 1)
        return process, '127.0.0.1', ports, ready
    return launch


class TcpTarget:
    """Host ports on TCP. `launch(directory)` starts an endpoint per case and returns
    (process, address, ports, seconds to wait for its ports); otherwise every case
    reconnects to one running endpoint."""
    seam = 'raw-stream'

    def __init__(self, interface, address=None, ports=None, launch=None, allow_calls=False, command=None):
        self.interface, self.address, self.ports, self.launch = interface, address, ports, launch
        self.allow_calls, self.command = allow_calls, command

    def validate(self):
        if self.launch is None:
            for port in self.ports.values():
                try:
                    socket.create_connection((self.address, port), timeout=SEND_TIMEOUT).close()
                except OSError as error:
                    raise RuntimeError(f'cannot reach host port {self.address}:{port}: {error}') from error
        return dict(kind='launch' if self.launch else 'tcp', address=self.address, ports=self.ports,
                    command=self.command)

    def unexpressible(self, case):
        if case.calls and not self.allow_calls:
            return 'it calls a station; --allow-calls permits it on an instance with no rig'
        return None

    @contextmanager
    def open(self, directory, transcript):
        iface = hf.INTERFACES[self.interface]
        process, address, ports, ready = (self.launch(directory) if self.launch
                                          else (None, self.address, self.ports, 0))
        transport = None
        try:
            transport = Tcp(iface, transcript, address, ports, process, ready)
            yield transport
        finally:
            if transport is not None:
                transport.close()
            if process is not None:
                if process.poll() is None:
                    try:
                        # A launched command owns its session; take any helpers it started with it.
                        portable.signal_group(process.pid, portable.SIGKILL)
                    except ProcessLookupError:
                        process.kill()
                process.wait()


def run_case(case, target, directory, bound):
    directory.mkdir(parents=True)
    iface = hf.INTERFACES[case.interface]
    transcript, obs = [], dict(replies=[], closed=False, exit=None)
    reason = target.unexpressible(case)
    if reason:
        obs['reason'] = reason
    else:
        try:
            with target.open(directory, transcript) as t:
                t.preamble()
                t.wait(bound)
                t.phase, mark = 'case', len(t.events)
                for op in case.ops:
                    t.apply(op)
                    if t.ended():
                        break
                if not t.ended():
                    t.wait(bound)
                obs['replies'] = t.events[mark:]
                if not t.ended():
                    t.phase, mark = 'probe', len(t.events)
                    for op in case.probe:
                        t.apply(op)
                    t.wait(bound, until=lambda: iface.probe_ok(t.events[mark:]))
                    found = t.events[mark:]
                    obs.update(probe_answered=bool(iface.replies(found)), probe_ok=iface.probe_ok(found))
                obs.update(closed=t.closed, exit=t.exit)
                obs.update(t.attribute() if t.exit is not None else {})
        except Stalled:
            obs['stalled'] = True
        except Exception as error:
            obs['error'] = f'{type(error).__name__}: {error}'
            transcript.append(dict(dir='event', port='harness', text=traceback.format_exc()))
    outcome, conforms = hf.classify(case, obs)
    row = dict(case.json(), outcome=outcome, conforms=conforms,
               observed=dict(replies=len(obs['replies']), closed=obs['closed'], exit=obs['exit'],
                             probe_answered=obs.get('probe_answered'), probe_ok=obs.get('probe_ok'),
                             reason=obs.get('reason'), error=obs.get('error')))
    with (directory / 'transcript.jsonl').open('w') as stream:
        stream.writelines(json.dumps(entry) + '\n' for entry in transcript)
    (directory / 'case.json').write_text(json.dumps(row, indent=2) + '\n')
    return row


def run(target, selected, out, *, root, bound):
    target_record = target.validate()
    out.mkdir(parents=True)
    rows = []
    for case in selected:
        rows.append(run_case(case, target, out / 'cases' / case.id, bound))
        print(f'{case.id}: {rows[-1]["outcome"]}', flush=True)
    counts = {o: n for o in hf.OUTCOMES if (n := sum(r['outcome'] == o for r in rows))}
    unmet = [r['id'] for r in rows if r['conforms'] is False]
    faults = {o: counts.get(o, 0) for o in ('crashed', 'hung')}
    result = dict(schema='hfinterop.host-fuzz/2', interface=target.interface, target=target_record,
                  seam=dict(name=target.seam, meaning=SEAMS[target.seam]),
                  ptc_channel=hf.INTERFACES['ptc'].channel if target.interface == 'ptc' else None,
                  root_seed=root, bound_seconds=bound, counts=counts, faults=faults,
                  requirements=dict(checked=sum(r['conforms'] is not None for r in rows), unmet=unmet),
                  cases=[{k: r[k] for k in ('id', 'family', 'note', 'outcome', 'conforms')} for r in rows],
                  harness=dict(sha256={name: sha256(INTEROP / name) for name in ('host_fuzz.py', 'host_fuzz_run.py')},
                               argv=sys.argv, platform=platform.platform(), python=sys.version),
                  ok=not unmet and 'harness-error' not in counts and not any(faults.values()))
    (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    width = max([len(r['id']) for r in rows] + [2])
    lines = [f'Seam: {target.seam} ({SEAMS[target.seam]}).', '']
    lines += [f'{r["id"]:<{width}}  {r["outcome"]:<13}  '
              f'{ {True: "meets", False: "differs", None: "-"}[r["conforms"]]:<7}  {r["note"]}'.rstrip()
              for r in rows]
    lines += ['', 'Requirement column: the written interface description, where it states the effect.',
              f'Root seed {root}. Replay one case with --seed {root} --case ID.']
    (out / 'summary.txt').write_text('\n'.join(lines) + '\n')
    return result


def parse_args(argv):
    p = argparse.ArgumentParser(prog='hfinterop fuzz', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('kind', choices=['host'])
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument('--kit', help=f'Start this kit endpoint per case: {", ".join(VARA_KITS)}, signum, '
                                     'or an ARDOP kit name.')
    where.add_argument('--launch', metavar='COMMAND',
                       help='Start COMMAND per case; {port} and {data_port} are replaced with free loopback ports.')
    where.add_argument('--connect', metavar='HOST:PORT[:DATAPORT]',
                       help='Use host ports already listening on TCP. DATAPORT defaults to PORT+1.')
    p.add_argument('--interface', choices=sorted(hf.INTERFACES), help='Required with --launch and --connect.')
    p.add_argument('--allow-calls', action='store_true',
                   help='Run cases that call a station on a TCP target. Use only an instance with no rig.')
    p.add_argument('--protocol', choices=['pactor1', 'pactor2', 'pactor3'], default='pactor1',
                   help='signum level. Default: pactor1.')
    p.add_argument('--channel', type=int, default=hf.Ptc.channel,
                   help=f'PTC host-mode channel the cases address. Default: {hf.Ptc.channel}, as signum sessions use.')
    p.add_argument('--seed', type=int, help='Root seed. Default: a fresh seed, recorded in result.json.')
    p.add_argument('--count', type=int, help='Cases to generate. Default: two of each family.')
    p.add_argument('--start', type=int, default=0, help='First case index. Default: 0.')
    p.add_argument('--case', action='append', metavar='ID', help='Replay these case ids; needs --seed.')
    p.add_argument('--replay', type=Path, action='append', metavar='CASE_JSON',
                   help="Replay a recorded case.json exactly as stored.")
    p.add_argument('--bound', type=float, default=2.0,
                   help='Seconds to wait for a response, simulated for stepped kits. Default: 2.')
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args(argv)
    if not args.kit and not args.interface:
        p.error('--launch and --connect need --interface')
    if args.kit and args.interface:
        p.error('--kit selects its interface')
    if args.case and args.seed is None:
        p.error('--case needs the --seed it was generated from')
    if args.case and args.replay:
        p.error('choose --case or --replay')
    if not 0 < args.bound <= 600 or (args.count is not None and args.count < 1) or args.start < 0:
        p.error('--bound must be 0 to 600 s, --count positive and --start non-negative')
    if not 0 <= args.channel <= 255:
        p.error('--channel must be 0 to 255')
    args.out = args.out.expanduser().resolve()
    if args.out.exists():
        p.error('--out must be a fresh directory')
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    hf.INTERFACES['ptc'].channel = args.channel
    if args.kit:
        target = KitTarget(args.kit, args.protocol)
    elif args.launch:
        target = TcpTarget(args.interface, launch=launcher(args.launch, args.interface),
                           allow_calls=args.allow_calls, command=args.launch)
    else:
        host, port, *data = args.connect.split(':')
        port = int(port)
        ports = dict(host=port) if args.interface == 'ptc' else dict(cmd=port, data=int(data[0]) if data else port + 1)
        target = TcpTarget(args.interface, host, ports, allow_calls=args.allow_calls)
    root = secrets.randbits(63) if args.seed is None else args.seed
    iface = hf.INTERFACES[target.interface]
    if args.replay:
        selected = [hf.Case.load(json.loads(path.read_text())) for path in args.replay]
    elif args.case:
        selected = [hf.replay(case_id, root) for case_id in args.case]
    else:
        selected = hf.cases(target.interface, root, args.count or 2 * len(iface.families), args.start)
    if any(case.interface != target.interface for case in selected):
        raise ValueError(f'cases must be for the {target.interface} interface')
    result = run(target, selected, args.out, root=root, bound=args.bound)
    print(f'{sum(result["counts"].values())} cases; ' + ', '.join(f'{k} {v}' for k, v in result['counts'].items())
          + f'; requirements differing: {len(result["requirements"]["unmet"])}', flush=True)
    if any(result['faults'].values()):
        return 3
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
