# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import ast
from pathlib import Path
import pytest


def test_freedata_complete_keydown_receipts_exist():
    assert (Path(__file__).resolve().parents[1]/'freedata/tx.py').is_file(), 'FreeDATA complete-keydown receipts missing'


def test_common_runner_selects_freedata_sample_endpoint():
    from throughput_runner import endpoint_class
    selected=endpoint_class(dict(worker=dict(kind='freedata-sample-ipc')))
    assert selected.__module__=='freedata.endpoint', 'FreeDATA common sample endpoint missing'


@pytest.fixture
def native_source():
    from single_impl.sources import cache,pins,fetch
    archive=cache()/'archives'/f"freedata-{pins()['freedata']['commit']}.tar.gz"
    if not (cache()/'sources/freedata').exists() and not archive.exists():
        pytest.skip('offline pinned FreeDATA fixture absent on this host')
    return fetch('freedata',offline=True)/'freedata_server'


def test_pinned_native_round_inventory(native_source):
    tree=ast.parse((native_source/'arq_session.py').read_text())
    assignments=[n for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(
        isinstance(t,ast.Attribute) and t.attr=='frames_per_burst' for t in n.targets)]
    assert len(assignments)==1 and ast.literal_eval(assignments[0].value)==1
    assert 'range(0, self.frames_per_burst)' in (native_source/'arq_session_iss.py').read_text()


def test_pinned_native_admission_retirement_and_backoff(native_source):
    command=(native_source/'command_arq_raw.py').read_text()
    assert command.index('threading.Event().wait(random_delay)')<command.index('register_arq_iss_session(iss)')
    assert 'np.random.randint(0, 6)' in command
    source=(native_source/'arq_session_iss.py').read_text()
    assert 'self.ctx.state_manager.remove_arq_iss_session(self.id)' in source
    assert 'self.ctx.rf_modem.transmit(mode, 1, 1, frame)' in (native_source/'arq_session.py').read_text()


@pytest.mark.parametrize('mode_order', [('SIGNALLING','DATA_OFDM_200'), ('DATA_OFDM_200','SIGNALLING')])
def test_native_receive_order_is_scoped_to_dsp_blocks(native_source,monkeypatch,mode_order):
    """Execute pinned decoder/reblocking/callback code with a tiny codec2 API.

    No shared library or Docker: changing nin, repeated frames and reused output
    buffers exercise the native loop while both actual input entry paths run.
    """
    import ctypes
    import queue
    import sys
    import threading
    from types import ModuleType, SimpleNamespace as NS
    import numpy as np
    from freedata.native import Native
    from freedata.rx import BlockDecoder
    from single_impl.fidelity import receive_equal

    def method(file,cls,name,namespace):
        tree=ast.parse((native_source/file).read_text())
        owner=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==cls)
        node=next(n for n in owner.body if isinstance(n,ast.FunctionDef) and n.name==name)
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(native_source/file),'exec'),namespace)
        return namespace[name]

    def rawdatarx(instance,out,audio):
        instance.calls+=1
        # Multiple different frames from the same mode reuse one ctypes buffer.
        out.raw=(instance.name[0]+str(instance.calls)).encode()
        instance.nin=(3,1,10)[min(instance.calls-1,2)]
        return 2

    codec=NS(api=NS(freedv_rawdatarx=rawdatarx,freedv_nin=lambda i:i.nin,
                   freedv_get_rx_status=lambda i:0))
    package=ModuleType('freedata_server');package.codec2=codec
    monkeypatch.setitem(sys.modules,'freedata_server',package)
    decode=method('demodulator.py','Demodulator','demodulate_audio',dict(codec2=codec,threading=threading))
    reblock=method('modem.py','RF','process_rx_audio_block',dict(np=np))
    callback=method('modem.py','RF','sd_input_audio_callback',dict(np=np,queue=queue))
    warnings=[]

    class Buffer:
        def __init__(self): self.nbuffer=0;self.buffer=np.zeros(32,dtype=np.int16)
        def pop(self,n):
            self.nbuffer-=n
            assert self.nbuffer>=0

    class Demod:
        demodulate_audio=decode
        def __init__(self,ctx):
            self.ctx=ctx;self.stream=NS(active=True);self.shutdown_flag=threading.Event()
            self.MODE_DICT={name:dict(name=name,instance=NS(name=name,nin=2,calls=0),
                audio_buffer=Buffer(),nin=2,bytes_per_frame=2,bytes_out=ctypes.create_string_buffer(2),
                state_buffer=[],decoding_thread=NS(join=self.join,is_alive=lambda:False)) for name in mode_order}
            self.log=NS(debug=lambda *a,**k:None,warning=lambda *a,**k:warnings.append(k))
            self.is_codec2_traffic_counter=0
        def join(self,timeout): assert self.shutdown_flag.is_set()
        def calculate_snr(self,i): return 0
        def get_scatter(self,i): pass
        def get_frequency_offset(self,i): return 0

    class RF:
        RX_DSP_BLOCK_48K=4800
        process_rx_audio_block=reblock
        sd_input_audio_callback=callback
        def __init__(self):
            self.rx_audio_carry_48k=np.empty(0,dtype=np.int16)
            self.rx_audio_in_queue=queue.Queue();self.data_queue_received=queue.Queue()
            self.ctx=NS(TESTMODE=False,state_manager=NS(isTransmitting=lambda:False,
                set_channel_busy_condition_codec2=lambda flag:None))
            for name in ('modem_fft','state_queue','audio_rx_queue'): setattr(self.ctx,name,queue.Queue())
            self.ctx.rf_modem=self;self.demodulator=Demod(self.ctx)
        def run_rx_audio_dsp(self,pcm):
            for row in self.demodulator.MODE_DICT.values(): row['audio_buffer'].nbuffer+=3
        def sd_output_audio_callback(self,out,*args): out[:]=0

    rows=[]
    for reference in (False,True):
        rf=RF();stopped=[]
        def joined(timeout): assert stopped
        native=NS(ctx=rf.ctx,seed=934,dispatcher=NS(stop=lambda:stopped.append(True)),
            dispatcher_thread=NS(join=joined,is_alive=lambda:False),tx=np.empty(0,dtype='<i2'),
            sample=0,poll=lambda:[])
        decoder=BlockDecoder(native)
        try:
            decoder.begin()
            for _ in range(3):
                if reference:
                    chunk=np.zeros(4800,dtype='<i2')
                    rf.sd_input_audio_callback(chunk,len(chunk),None,None)
                    rf.process_rx_audio_block(rf.rx_audio_in_queue.get_nowait())
                else:
                    for _ in range(10): Native.step(native,np.zeros(480))
            rows.append(dict(mode='data_ofdm_200',case='burst',frames=decoder.frames))
            assert not rf.data_queue_received.qsize() and not len(rf.rx_audio_carry_48k)
            assert [(f['block_end_sample'],f['mode'],f['hex']) for f in decoder.frames]==[
                (4800,'DATA_OFDM_200',b'D1'.hex()),(4800,'SIGNALLING',b'S1'.hex()),
                (9600,'DATA_OFDM_200',b'D2'.hex()),(9600,'DATA_OFDM_200',b'D3'.hex()),
                (9600,'SIGNALLING',b'S2'.hex()),(9600,'SIGNALLING',b'S3'.hex())]
        finally: decoder.close()
        assert all(not t.real.is_alive() for t in decoder.runtime.threads)
    assert not warnings and receive_equal(rows[:1],rows[1:])


def test_receive_comparison_keeps_cross_block_order_positions_and_duplicates():
    from single_impl.fidelity import receive_equal
    frames=[dict(block_end_sample=4800,mode='SIGNALLING',hex='aa'),
            dict(block_end_sample=9600,mode='DATA_OFDM_200',hex='aa'),
            dict(block_end_sample=9600,mode='DATA_OFDM_200',hex='aa')]
    row=dict(mode='data_ofdm_200',case='burst',frames=frames)
    assert receive_equal([row],[row])
    assert not receive_equal([row],[dict(row,frames=frames[::-1])])
    assert not receive_equal([row],[dict(row,frames=frames[:2])])
    assert not receive_equal([row],[dict(row,frames=[dict(f,block_end_sample=14400) for f in frames])])


def test_calibration_preserves_complete_keydown_length_and_silence():
    import numpy as np
    from freedata.tx import calibrate
    from throughput_admission import burst_measurement
    x=np.rint(10000*np.sin(2*np.pi*np.arange(48000)*1500/48000)).astype('<i2')
    x=np.pad(x,(2400,2400));y=calibrate(x)
    assert len(x)==len(y) and not y[:2400].any() and not y[-2400:].any()
    assert abs(burst_measurement(y.astype(float)/32768)['level_db'])<=.1


@pytest.fixture
def native_tx(native_source,monkeypatch):
    """Pinned modulator/RF/audio code with a stateful codec API, no shared lib."""
    import ctypes
    from enum import Enum
    import sys
    from types import ModuleType, SimpleNamespace as NS
    import numpy as np

    def definition(file,name,namespace,owner=None):
        nodes=ast.parse((native_source/file).read_text()).body
        if owner:nodes=next(n for n in nodes if isinstance(n,ast.ClassDef) and n.name==owner).body
        node=next(n for n in nodes if isinstance(n,(ast.ClassDef,ast.FunctionDef)) and n.name==name)
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(native_source/file),'exec'),namespace)
        return namespace[name]

    namespace=dict(Enum=Enum)
    for name in ('FREEDV_MODE','FREEDV_MODE_USED_SLOTS'):definition('codec2.py',name,namespace)
    instances=[]
    def opened(mode):
        instance=NS(mode=mode,calls=0,closed=False);instances.append(instance)
        return instance
    def closed(instance):
        assert not instance.closed
        instance.closed=True
    def emit(count,instance,out,*args):
        assert not instance.closed
        instance.calls+=1
        # Like the OFDM BPF, output depends on every preceding TX API call.
        x=(np.arange(count)+instance.mode%100+instance.calls*100).astype('<i2')
        x[::2]*=-1
        ctypes.memmove(out,x.tobytes(),x.nbytes)

    class Resampler:
        def __init__(self):self.calls=0
        def resample8_to_48(self,x):
            result=np.repeat(x,6)+self.calls
            self.calls+=1
            return result.astype('<i2')

    codec=NS(**{k:namespace[k] for k in ('FREEDV_MODE','FREEDV_MODE_USED_SLOTS')},
        open_instance=opened,resampler=Resampler,api=NS(FREEDV_FS_8000=8000,
            freedv_close=closed,freedv_get_bits_per_modem_frame=lambda i:32,
            freedv_gen_crc16=lambda data,n:sum(data)&65535,
            freedv_get_n_tx_preamble_modem_samples=lambda i:4,
            freedv_get_n_tx_modem_samples=lambda i:6,
            freedv_get_n_tx_postamble_modem_samples=lambda i:4,
            freedv_rawdatapreambletx=lambda *args:emit(4,*args),
            freedv_rawdatatx=lambda *args:emit(6,*args),
            freedv_rawdatapostambletx=lambda *args:emit(4,*args)))
    audio=NS(**{name:definition('audio.py',name,dict(np=np))
        for name in ('normalize_audio','set_audio_volume')})
    package=ModuleType('freedata_server');package.codec2=codec;package.audio=audio
    monkeypatch.setitem(sys.modules,'freedata_server',package)
    tree=ast.parse((native_source/'arq_session.py').read_text())
    session_class=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='ARQSession')
    speeds=next(n.value for n in session_class.body if isinstance(n,ast.Assign) and any(
        isinstance(t,ast.Name) and t.id=='SPEED_LEVEL_DICT' for t in n.targets))
    session=ModuleType('freedata_server.arq_session')
    session.ARQSession=NS(SPEED_LEVEL_DICT=eval(compile(ast.Expression(speeds),'inventory','eval'),vars(codec)))
    monkeypatch.setitem(sys.modules,session.__name__,session)
    log=NS(debug=lambda *args,**kwargs:None)
    Modulator=definition('modulator.py','Modulator',dict(codec2=codec,ctypes=ctypes,
        structlog=NS(get_logger=lambda *args:log)))
    faults={}
    def volume(x,level):
        y=audio.set_audio_volume(x,level)
        if faults.get('pipeline'):y[1]+=1
        return y
    transmit=definition('modem.py','transmit',dict(np=np,time=NS(time=lambda:0),
        audio=NS(normalize_audio=audio.normalize_audio,set_audio_volume=volume)),owner='RF')
    class RF:
        pass
    RF.transmit=transmit
    flags=[]
    ctx=NS(TESTMODE=False,config_manager=NS(config=dict(MODEM=dict(tx_delay=0),
        AUDIO=dict(tx_auto_audio_level=False),EXP=dict(enable_vhf=False))),
        state_manager=NS(setTransmitting=flags.append,waitForTransmission=lambda:None))
    rf=RF();ctx.rf_modem=rf;rf.ctx=ctx;rf.log=log;rf.tx_audio_level=-6
    rf.modulator=Modulator(ctx);native_instances=list(instances)
    rf.resampler=Resampler();rf.resampler.calls=99
    rf.demodulator=NS(reset_data_sync=lambda:None)
    calls=[];render=rf.modulator.create_burst
    def marked(*args):
        calls.append(args)
        pcm=render(*args)
        if faults.get('renderer'):
            x=np.frombuffer(pcm,'<i2').copy();x[1]+=1;pcm=x.tobytes()
        return pcm
    def enqueue(x):raise AssertionError('fixture reached playback/calibration wrapper')
    rf.modulator.create_burst=marked;rf.enqueue_audio_out=enqueue
    return NS(ctx=ctx,instances=instances,native_instances=native_instances,calls=calls,
        flags=flags,faults=faults,render=marked,enqueue=enqueue,resampler=rf.resampler)


@pytest.mark.parametrize('normalize',[False,True])
def test_tx_fixtures_compare_the_same_stateful_native_transmission(native_tx,tmp_path,normalize):
    from freedata.tx import fixtures
    n=native_tx;rf=n.ctx.rf_modem
    n.ctx.config_manager.config['AUDIO']['tx_auto_audio_level']=normalize
    row=fixtures(n.ctx,tmp_path/'captures')
    assert len(row['modes'])==6 and len(row['bursts'])==18 and len(n.calls)==18
    assert all(b['native_renderer_equal'] for b in row['bursts'])
    # Reference codec instances must survive all four data seeds, then close.
    refs=n.instances[len(n.native_instances):]
    assert len(refs)==6 and [i.calls for i in refs]==[3,3,12,12,12,12]
    assert all(i.closed for i in refs) and not any(i.closed for i in n.native_instances)
    assert rf.modulator.create_burst is n.render and rf.enqueue_audio_out is n.enqueue
    assert rf.resampler is n.resampler and n.resampler.calls==99 and n.flags[-1] is False


@pytest.mark.parametrize('fault,stage',[('renderer','native renderer'),('pipeline','RF pipeline')])
def test_tx_fixtures_reject_one_sample_error_and_restore_hooks(native_tx,tmp_path,fault,stage):
    from freedata.tx import fixtures
    n=native_tx;rf=n.ctx.rf_modem;n.faults[fault]=True
    with pytest.raises(ValueError) as error:fixtures(n.ctx,tmp_path/'captures')
    message=str(error.value)
    assert f'independent {stage} PCM differs' in message
    for field in ('mode=signalling(19)','seed=0','actual_length=','expected_length=',
                  'first_differing_index=','actual=','expected='):assert field in message
    assert rf.modulator.create_burst is n.render and rf.enqueue_audio_out is n.enqueue
    assert rf.resampler is n.resampler and n.flags[-1] is False
    assert n.instances[-1].closed


@pytest.mark.parametrize('actual,expected,index,a,e',[
    ([4,8],[4,9],1,8,9),([4],[4,9],1,'<end>',9),([4,8],[4],1,8,'<end>'),
    ([],[4],0,'<end>',4)])
def test_tx_pcm_diagnostic_reports_values_and_length_mismatches(actual,expected,index,a,e):
    from types import SimpleNamespace as NS
    import numpy as np
    from freedata.tx import _require_pcm_equal
    with pytest.raises(ValueError) as error:
        _require_pcm_equal('RF pipeline',NS(name='test',value=10),3,
            np.array(actual,dtype='<i2'),np.array(expected,dtype='<i2'))
    assert str(error.value)==('independent RF pipeline PCM differs: mode=test(10) '
        f'seed=3 actual_length={len(actual)} expected_length={len(expected)} '
        f'first_differing_index={index} actual={a} expected={e}')


def test_missing_freedata_qualification_cannot_promote(monkeypatch,tmp_path):
    import freedata.qualification as q
    monkeypatch.setattr(q,'cache',lambda:tmp_path)
    monkeypatch.setattr(q,'validate_base',lambda kit:{})
    with pytest.raises((OSError,ValueError,KeyError)):q.validate()


@pytest.mark.parametrize('first_backoff', [0, 9600])
def test_replay_reserves_partial_objects_behind_native_ownership(monkeypatch,tmp_path,first_backoff):
    """Zero first backoff must still exercise delayed subsequent admissions."""
    import freedata.probes as probes
    from freedata.flow import ObjectQueue
    from throughput_workload import HIGH
    pipes={};offered=[]

    class Pipe:
        def __init__(self,side):
            self.side=side;self.sample=0;self.active=None;self.ready=None
            self.queue=ObjectQueue(object_size=HIGH);self.admissions=[];self.events=[]
            self.draining=False

        def request(self,req,pcm=b'',size=0):
            op=req['op']
            if op=='control':
                if req['command']=='DRAIN':self.draining=True
                return {},b''
            if op=='offer':
                assert req['sample']==self.sample
                data=bytes.fromhex(req['hex'])
                offered.append((self.sample,len(data),self.active is not None))
                n=self.queue.offer(data)
                return dict(reserved=bool(n),accepted=0),b''
            if op=='stage':
                self.sample=req['sample']
                if req['stage']=='TIMERS' and self.side=='A':
                    if self.active is not None and self.sample>=self.active[2]:
                        token,data,_=self.active
                        self.queue.release(token);self.active=None
                        self.events.append(dict(event='OBJECT-RETIRED',sample=self.sample))
                        pipes['B'].events.append(dict(data_hex=data.hex(),sample=self.sample))
                    if self.active is None:
                        item=self.queue.next_object(flush=True)
                        if item is not None:
                            if self.ready is None:
                                self.ready=self.sample+(first_backoff if not self.queue.snapshot()['admitted'] else 0)
                            if self.sample>=self.ready:
                                token,data=item;self.ready=None
                                self.queue.admit(token);self.queue.frame(token)
                                self.active=(token,data,self.sample+2400)
                                self.admissions.append(dict(sample=self.sample,bytes=len(data)))
                rows,self.events=self.events,[]
                return rows,b''
            if op=='flow':
                state=self.queue.snapshot()
                return state|dict(drained=self.draining and not state['storage_bytes']),b''
            if op=='admissions':
                rows,self.admissions=self.admissions,[]
                return rows,b''
            if op=='barrier':return dict(next_sample=self.sample+480),b''
            if op=='tx':return {},bytes(size)
            raise AssertionError(op)

        def close(self):return dict(error=None,live_processes=0,returncode=0)

    def worker(base,root,side,bw,**kwargs):
        root.mkdir();pipes[side]=Pipe(side);return pipes[side]
    monkeypatch.setattr(probes,'worker',worker)
    row=probes.replay_once(dict(binding='synthetic'),tmp_path/'replay',250,False)
    assert [n for _,n,_ in offered]==[256,7,256]
    assert [held for _,_,held in offered]==[False,True,True]
    assert row['admissions'][0]['sample']==48000+first_backoff
    assert all(a['sample']>o['sample'] for a,o in zip(row['admissions'][1:],row['offers'][1:]))
    assert row['bytes']==519 and row['retirements']==3


def test_freedata_tx_worker_module_imports_without_scipy():
    import subprocess,sys
    code="import sys;sys.modules['scipy']=None\nimport freedata.tx"
    subprocess.run([sys.executable,'-c',code],check=True,cwd=Path(__file__).resolve().parents[1])
