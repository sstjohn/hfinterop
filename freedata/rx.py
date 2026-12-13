# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Block-scoped PHY observation for the isolated receive fidelity probe.

Run the upstream decoder function unchanged on owned continuations. Only its
threading binding is substituted; RF reblocking, DSP, codec2 and queue emission
remain native. This is a probe seam, not the paced ARQ endpoint's clock policy.
"""
from types import FunctionType
from freedata.sample_runtime import Runtime


class BlockDecoder:
    def __init__(self, native):
        from freedata_server import codec2
        self.codec2 = codec2
        self.rf = rf = native.ctx.rf_modem
        demod = rf.demodulator
        native.dispatcher.stop()
        demod.shutdown_flag.set()
        native.dispatcher_thread.join(5)
        threads = [row['decoding_thread'] for row in demod.MODE_DICT.values()]
        for thread in threads: thread.join(5)
        if native.dispatcher_thread.is_alive() or any(t.is_alive() for t in threads):
            raise TimeoutError('native receive threads survived probe shutdown')
        while not rf.data_queue_received.empty(): rf.data_queue_received.get_nowait()
        demod.shutdown_flag.clear()
        self.runtime = Runtime(native.seed)
        self.frames = []
        self.end_sample = 0
        method = demod.demodulate_audio.__func__
        decode = FunctionType(method.__code__, method.__globals__ | {'threading': self.runtime.threading},
                              method.__name__, method.__defaults__, method.__closure__)
        try:
            for mode in demod.MODE_DICT:
                self.runtime.threading.Thread(target=decode,args=(demod,mode),daemon=True).start()
            self.runtime.run_ready(0)
        except BaseException:
            self.runtime.close()
            raise
        self.dsp = rf.run_rx_audio_dsp
        rf.run_rx_audio_dsp = self.block

    def begin(self):
        if len(self.rf.rx_audio_carry_48k): raise ValueError('probe begins inside an RX DSP block')
        self.frames = []
        self.end_sample = 0

    def block(self, pcm):
        if len(pcm) != self.rf.RX_DSP_BLOCK_48K: raise ValueError('short native RX DSP block')
        self.dsp(pcm)
        self.end_sample += len(pcm)
        frames = []
        modes = self.rf.demodulator.MODE_DICT.values()
        for _ in range(10000):
            # nin changes inside the native decoder; MODE_DICT['nin'] is only
            # its initial value. Never advance the input with decodable backlog.
            if not any(row['audio_buffer'].nbuffer >= self.codec2.api.freedv_nin(row['instance'])
                       for row in modes): break
            self.runtime.run_ready(self.runtime.sample + 480)
            while not self.rf.data_queue_received.empty():
                item = self.rf.data_queue_received.get_nowait()
                # Snapshot before another decoder turn reuses bytes_out.
                frames.append(dict(block_end_sample=self.end_sample,mode=item['mode_name'],
                    hex=item['payload'].raw[:item['bytes_per_frame']].hex()))
        else: raise RuntimeError('native RX decoder failed to drain a DSP block')
        # WHY: FreeDATA 2b3f037 demodulator.py:116-124,157-215 uses independent
        # per-mode threads, so modem.py:567-577 buffer-fill order is not report
        # order. Canonicalize only this DSP block across modes; stable sorting
        # preserves each mode's FIFO and block_end_sample preserves block order.
        self.frames.extend(sorted(frames,key=lambda row: row['mode']))

    def close(self):
        self.runtime.close()
        self.rf.run_rx_audio_dsp = self.dsp
