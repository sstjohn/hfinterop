# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Passive Besra adapter using pinned hfmodem, hfhost and creance sources."""
import importlib
import inspect
from pathlib import Path
import sys
import numpy as np
from ardop.audio import pcm16
from ardop.besra_bounds import Playback, Events


def assert_burst_off(modem):
    # Classic ARQ evidence requires every optional burst hook to remain off.
    if (getattr(modem, 'burst', False) or getattr(modem, '_burst', None) is not None
            or getattr(getattr(modem, '_session', None), 'burst', None) is not None
            or getattr(modem, 'burst_peer_signal', None) is not None):
        raise ValueError('Besra native burst must remain off')


class Besra:
    surface='native-host-parser'
    def __init__(self, root):
        root=Path(root).resolve()
        names=('hfmodem','hfhost','creance')
        sys.path[:0]=[str(root/'packages'/name) for name in names]
        for name in names:
            source=root/'packages'/name
            if not (source/name/'__init__.py').is_file(): raise RuntimeError(f'Missing pinned runtime package: {source/name/"__init__.py"}; rerun hfinterop --kit ardop setup besra')
            module=importlib.import_module(name)
            if not Path(module.__file__).resolve().is_relative_to(source): raise RuntimeError(f'{name} imported from outside the selected source directory {source}: {module.__file__}; use a fresh worker and rerun setup')
        from hfmodem.besra.arq.modem import BesraModem
        from hfmodem.besra.host.server import HostServer
        self.options=self.modem_options()
        self.modem=BesraModem(threaded=False,**self.options)
        if not self.options.get('burst'): assert_burst_off(self.modem)
        self.host_parser=HostServer(self.modem,quiet=True)
        self.lines=Events(); self.at=0; self.clips=0; self.tx=Playback();self.levels=None;self.ft=0
        from hfmodem.besra.frame.frame import FRAMES
        by_name={f.name:f.type for f in FRAMES.values()}
        original_emit=self.modem._emit_samples
        def observed_emit(samples,*,label='',**details):
            self.ft=by_name.get(label,0x30)
            # ACK/NAK labels omit the quality bits needed for a full type byte.
            # Record the native family label.
            self.lines.append('TXFAMILY '+label)
            return original_emit(samples,label=label,**details)
        self.modem._emit_samples=observed_emit
        self.host_parser._send_cmd=lambda text:self.lines.append('CMD '+text)
        self.host_parser._send_data=lambda tag,data:self.lines.append('DATA '+tag+' '+data.hex())
        self.modem.audio_out=self.emit
        self.modem.start(self.host_parser,threaded=False)
        if not self.options.get('burst'): assert_burst_off(self.modem)
        from hfmodem.besra.radio import RollingDecoder
        self.receiver=RollingDecoder(self.modem._demod,
            lambda pos,frame:self.modem.receive_frames([frame]),resample=False)
        self.admitted=0
    def modem_options(self):
        """BesraModem arguments, asked for once the selected packages import."""
        # hfmodem 0.9.2 and later start Burst on; this kit runs classic ARQ only.
        from hfmodem.besra.arq.modem import BesraModem
        return dict(burst=False) if 'burst' in inspect.signature(BesraModem).parameters else {}
    def emit(self, samples):
        from ardop.levels import gain_for
        self.tx.check(len(samples))
        gain=gain_for(self.levels,self.ft) if self.levels else 1
        self.tx.enqueue(self.at,gain*np.asarray(samples,dtype=float)/32768)
    def next_event(self): return self.tx.next_completion
    def events(self): lines,self.lines=self.lines,Events();return lines
    def fixture(self, frame, blob):
        from hfmodem.besra.frame.frame import FRAMES
        if frame not in FRAMES or len(blob) > FRAMES[frame].net_payload:
            raise ValueError('invalid Besra fixture')
        self.modem.send(frame, blob, 0x42)
    def host(self, command, at): self.at=at;self.host_parser._dispatch(command)
    def data(self, data, at):
        self.at=at
        session=self.modem._session
        before=session.accepted_total if session is not None else 0
        self.modem.transmit(data)
        if session is not None:self.admitted+=session.accepted_total-before
    def flow(self):
        session=self.modem._session
        total=len(session._outbound) if session is not None else 0
        arq=min(total,session._in_process) if session is not None else 0
        ready=(session is not None and self.modem._codec_online
               and not session._close_requested and not session._disc_repeating)
        free=max(0,session.host_buffer_limit-total) if ready else 0
        return dict(host_pending=total-arq,native_arq=arq,native_free=free,
                    admitted=self.admitted,
                    encoded_storage=sum(x.nbytes for _,_,x,_ in self.tx.frames))
    def complete(self, at):
        self.at=at
        # Passive native receive/host verbs consult the last supplied clock.
        # Set that clock without expiring timers before RX/host admission.
        self.modem._clock=at/48000
        if self.modem._session is not None:self.modem._session._now=at/48000
        self.tx.complete(at)
    def rx(self, samples, at):
        self.at=at
        # Use the pinned radio receiver's bounded, overlapping windows and
        # position/verdict deduplication. Noise must not defer decoder admission.
        quantized,clips=pcm16(samples);self.clips+=clips
        self.receiver.push(quantized)
        self.receiver.pump()
    def timer(self, at):
        self.at=at
        # Native duration-based session timers remain held through queued TX.
        if self.tx.frames or self.tx.pending:return
        self.modem.tick(at/48000)
    def output(self,n): return self.tx.consume(self.at,n*4)
