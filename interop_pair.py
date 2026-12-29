# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Test two open VARA implementations with generated PCM.

A pass shows agreement for the tested cases.
Prepare each implementation with its kit's setup command."""
from types import SimpleNamespace

import interop_sessions as s
from interop_kit import load_kit, sha256

LABELS = ('kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand', 'xaranext', 'verityrf')
HOSTS = ('kestrel', 'speedbird', 'opennms')


class Xara(s.Pipe):
    """Expose the Xara station API through the kit adapter.
    The adapter has no host server or host checks."""
    host_interface = False

    def __init__(self, probe, args, bw, trace, call, remote, log, extra=()):
        super().__init__([probe, 'station', bw, call, remote, str(args.registered).lower(), args.compression, *extra], log)
        self.trace = trace
        self.connection_calls, self.connection_bw = (call, remote), int(bw)

    def event(self, event):
        if not event or event.startswith('STATE:'):
            return
        self.messages.append(event)
        self.trace(event)
        if event.startswith('DATA:'):
            self.got.extend(bytes.fromhex(event[5:]))

    def connected(self):
        return super().connected()

    def disconnected(self):
        return 'Host(Disconnected)' in self.messages or 'DISCONNECTED' in self.messages

    def command(self, line):
        self.request(line)


def opennms():
    kit = load_kit('opennms')
    return kit, s.peer_station('opennmsmodem', 'opennms', kit)


def xara(label='xara'):
    kit = load_kit(label)

    def open_station(args, bw, trace, call, remote, log, resources):
        extra = ()
        if label == 'xaranext' and getattr(args, 'xaranext_keying', None):
            directory, _ = kit.keying(args.xaranext_keying)
            extra = (args.xaranext_keying, str(directory))
        with s.defer_termination():
            station = Xara(kit.PROBE, args, bw, trace, call, remote, log, extra)
            resources.callback(station.close)
        return station
    if label in ('xara-streisand', 'xaranext', 'verityrf'):
        return kit, s.Station(label, label, open_station)
    files = ('run.py', 'paths.py', 'cli.py', 'prepare.py', 'check.sh', 'build.rs', 'Cargo.toml.in',
             'Cargo.lock', 'src/main.rs')
    identity = SimpleNamespace(
        KIT='xara', HERE=kit.HERE, HARNESS_FILES=files, validate=kit.validate_probe,
        provenance=lambda: dict(kit.selection(), probe_sha256=sha256(kit.PROBE)))
    return identity, s.Station('Xara', 'xara', open_station)


def station(label):
    """Resolve only the selected kit.
    Loading does not fetch or build an implementation."""
    if label == 'kestrel':
        return load_kit('kestrel'), s.KESTREL
    if label in ('xara', 'xara-streisand', 'xaranext', 'verityrf'):
        return xara(label)
    if label == 'speedbird':
        kit = load_kit(label)
        return kit, s.peer_station('SPEEDBIRD', label, kit, env=kit.station_env, timeout=600)
    return opennms()


def parse_args(argv=None, default_a=None):
    kinds = {'pair': (*LABELS, 'a', 'b')}
    p = s.parser(__doc__, kinds, kinds['pair'])
    p.add_argument('--a', choices=LABELS, default=default_a, help='Select station A.')
    p.add_argument('--b', '--with', dest='b', choices=LABELS, help='Select station B.')
    p.add_argument('--xaranext-keying', metavar='NAME', help='Select a prepared XaraNext named keying. Default: built-in HF.')
    args = s.checked(p, kinds, argv)
    if args.xaranext_keying and 'xaranext' not in (args.a, args.b):
        p.error('--xaranext-keying requires a XaraNext station')
    if not args.a or not args.b:
        p.error('pair needs --a and --b (per-kit entries default --a to their kit)')
    callers = (args.a, args.b) if args.a != args.b else ('a', 'b')
    if args.caller and not set(args.caller) <= set(callers):
        p.error(f'pair callers are {" and ".join(callers)}')
    return args


def host_args(doc, label, argv=None):
    """Parse a host-server kit's control and host commands.
    host compares the kit's host server with each --with station."""
    kinds = {'control': ('a', 'b'), 'host': ()}
    p = s.parser(doc, kinds, ('a', 'b'))
    p.add_argument('--with', dest='partners', action='append', choices=[h for h in HOSTS if h != label],
                   help='Add a station whose host server replies are compared. Repeat for more.')
    args = s.checked(p, kinds, argv)
    if (args.kind == 'host') != bool(args.partners):
        p.error('host needs --with; control takes none (use pair for two kits)')
    args.partners = list(dict.fromkeys(args.partners or ()))
    return args


def main(argv=None, default_a=None):
    args = parse_args(argv, default_a)
    selected = [station(label) for label in (args.a, args.b)]
    if args.xaranext_keying:
        kit = next(kit for kit, _ in selected if kit.KIT == 'xaranext')
        kit.validate()
        _, keying = kit.keying(args.xaranext_keying)
    s.start(args, [kit for kit, _ in selected if kit is not None])
    if args.xaranext_keying:
        args.provenance['peers']['xaranext'].update(profile='named-hf', keying=keying)
    return 0 if s.session_cases(args, 'pair', *(peer for _, peer in selected)) else 1
