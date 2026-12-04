# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Passive Besra adapter using pinned hfmodem, hfhost and creance sources."""
import importlib
from pathlib import Path
import sys
import numpy as np
from ardop.audio import pcm16
from ardop.clock import TransmitQueue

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
        self.modem=BesraModem(threaded=False)
        self.host_parser=HostServer(self.modem,quiet=True)
        self.lines=[]; self.at=0; self.clips=0; self.tx=TransmitQueue();self.levels=None;self.ft=0
        from hfmodem.besra.frame.frame import FRAMES
        by_name={f.name:f.type for f in FRAMES.values()}
        original_emit=self.modem._emit_samples
        def observed_emit(samples,*,label=''):
            self.ft=by_name.get(label,0x30)
            # ACK/NAK labels omit the quality bits needed for a full type byte.
            # Record the native family label.
            self.lines.append('TXFAMILY '+label)
            return original_emit(samples,label=label)
        self.modem._emit_samples=observed_emit
        self.host_parser._send_cmd=lambda text:self.lines.append('CMD '+text)
        self.host_parser._send_data=lambda tag,data:self.lines.append('DATA '+tag+' '+data.hex())
        self.modem.audio_out=self.emit
        self.modem.start(self.host_parser,threaded=False)
        self.capture=[];self.silence=0;self.admitted=0
    def emit(self, samples):
        from ardop.levels import gain_for
        gain=gain_for(self.levels,self.ft) if self.levels else 1
        self.tx.enqueue(self.at,gain*np.asarray(samples,dtype=float)/32768)
    def next_event(self): return self.tx.next_completion
    def events(self): lines,self.lines=self.lines,[];return lines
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
        # receive_audio is a finite-capture API. Detect burst boundaries solely
        # from received PCM; never consult the sending endpoint's frame events.
        quantized,clips=pcm16(samples);self.clips+=clips
        active=np.any(np.abs(quantized.astype(np.int32))>2)
        if active or self.capture:
            self.capture.append(quantized);self.silence=0 if active else self.silence+len(samples)
            if sum(map(len,self.capture))>12000*120: raise RuntimeError('native capture exceeds bound')
            if self.silence>=1200:
                burst=np.concatenate(self.capture);self.capture=[];self.silence=0
                self.modem.receive_audio(burst)
    def timer(self, at):
        self.at=at
        # Native duration-based session timers remain held through queued TX.
        if self.tx.frames or self.tx.pending:return
        self.modem.tick(at/48000)
    def output(self,n): return self.tx.consume(self.at,n*4)
