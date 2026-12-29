# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Host feeding for each kind of station."""
BURST = 'ardop-burst'
WINDOW = 65536
OFFER = 2048
QUEUE = 49152
DEFAULT_CALL = 'BURSTCALL'
UNCONFIRMED = 'unconfirmed-window/1'
FIXED_DRIVE = ('fixed-tx-peak-', 'native-amplitude/')


def feeding(protocol, kit, descriptor):
    from sweep_backends import saturation_capability
    if protocol == BURST and (descriptor.get('worker') or {}).get('kind') == 'ardop-pipe':
        return dict(status='ready', semantics=UNCONFIRMED, native_storage_bound=WINDOW)
    return saturation_capability(protocol, kit, descriptor)


def endpoint_for(cell, descriptor):
    if cell['protocol'] == BURST:
        from sweep_runner import ArdopEndpoint
        return ArdopEndpoint
    from throughput_runner import endpoint_class
    return endpoint_class(descriptor)


def fixed_drive(descriptor):
    return str((descriptor.get('calibration') or {}).get('policy', '')).startswith(FIXED_DRIVE)


class WindowFeeder:
    unaccepted, reserved_bytes, queued_bytes = b'', 0, 0

    def __init__(self, payload, endpoint, emit, *, native_bound=WINDOW):
        self.payload, self.endpoint, self.window = payload, endpoint, native_bound
        self.offered = self.largest = 0
        self.first_admission = self.last_admission = None
        self.pending = 0
        self.endpoint.native.buffer = None

    def outstanding(self):
        native = self.endpoint.native
        if native.buffer is not None:
            self.pending, native.buffer = native.buffer, None
        return self.pending

    def stage(self, at, *, deadline):
        if at >= deadline:
            return
        room = self.window-self.outstanding()
        while room > 0 and self.offered < self.payload.size:
            blob = self.payload.read(self.offered, min(OFFER, room, self.payload.size-self.offered))
            self.endpoint.command('SEND '+blob.hex(), at)
            self.offered += len(blob)
            self.pending += len(blob)
            room -= len(blob)
            self.first_admission = at if self.first_admission is None else self.first_admission
            self.last_admission = at
        self.largest = max(self.largest, self.pending)

    def settle(self, at):
        pass

    def receipt(self):
        return dict(policy=UNCONFIRMED, offered=self.offered, window=self.window, largest_unconfirmed=self.largest,
                    first_admission_sample=self.first_admission, last_admission_sample=self.last_admission)


def feeder(cell, payload, endpoint, emit, native_bound):
    if cell['protocol'] == BURST:
        return WindowFeeder(payload, endpoint, emit)
    from throughput_workload import Feeder
    return Feeder(payload, endpoint, emit, native_bound=native_bound, high=min(QUEUE, native_bound))
