# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Review regressions: executable native primitives, not replacement-text checks.

The first two compile the pinned native function with small I/O/FSM doubles.
The parser test uses Owner in a child process so a native abort is an assertion.
The opt-in worker test additionally exercises the real native TUNE lifecycle.
"""
from pathlib import Path
import os
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def function(text, signature):
    start = text.index(signature)
    brace = text.index('{', start)
    # These pinned functions have balanced braces even in their comments.
    depth = 1
    end = brace + 1
    while depth:
        depth += (text[end] == '{') - (text[end] == '}')
        end += 1
    return text[start:end]


def compile_probe(tmp_path, source, *, bridge=False, shared=False, includes=()):
    cc = shutil.which('cc')
    assert cc, 'C compiler required'
    path = tmp_path/'probe.c'
    path.write_text(source)
    output = tmp_path/('probe.dylib' if shared else 'probe')
    argv = [cc, '-D_GNU_SOURCE=1', '-D_DARWIN_C_SOURCE=1', '-std=c11',
            '-Wno-deprecated-declarations', '-O2', '-I'+str(ROOT/'mercury'),
            '-I'+str(tmp_path), *['-I'+str(p) for p in includes],
            str(ROOT/'mercury/sample_runtime.c'), str(path), '-pthread', '-lm']
    if bridge:
        argv += ['-include', str(ROOT/'mercury/sample_runtime.h'),
                 str(ROOT/'mercury/sample_bridge.c')]
    if shared:
        argv += ['-dynamiclib' if sys.platform == 'darwin' else '-shared', '-fPIC']
    subprocess.run(argv+['-o', str(output)], check=True, capture_output=True)
    return output


def execute(probe, *args):
    result = subprocess.run([str(probe), *args], capture_output=True, timeout=30)
    assert result.returncode == 0, f'native probe exit {result.returncode}: '+result.stderr.decode(errors='replace')
    return result.stdout


@pytest.fixture
def pinned():
    from single_impl.sources import fetch
    try:
        return fetch('mercury', offline=True)
    except RuntimeError as exc:
        if 'offline setup requires' not in str(exc):
            raise
        pytest.skip('pinned Mercury source not in the offline cache')


def test_fix1_event_housekeeping_runs_in_same_sample_timers(tmp_path, pinned):
    from mercury.staged_build import stage_sample
    for relative in ('data_interfaces/tcp_interfaces.c', 'data_interfaces/net.c',
                     'datalink_arq/arq.c', 'modem/modem.c'):
        target = tmp_path/relative
        target.parent.mkdir(exist_ok=True)
        shutil.copy2(pinned/relative, target)
    (tmp_path/'common').mkdir()
    stage_sample(tmp_path)
    loop = function((tmp_path/'datalink_arq/arq.c').read_text(),
                    'static void *arq_event_loop_worker(void *arg)')
    source = r'''
#include "sample_runtime.h"
#include <stdio.h>
#define HLOGI(...) ((void)0)
#define LOG_COMP 0
#define ARQ_EV_QUEUE_CAP 8
typedef struct { int id; } arq_event_t;
static struct { uint64_t deadline_ms; int deadline_event; } g_sess={10000,1};
static pthread_mutex_t g_sess_lock=PTHREAD_MUTEX_INITIALIZER, g_evq_lock=PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_evq_cond=PTHREAD_COND_INITIALIZER;
static int g_running=1, g_evq_count, events, housekeeping;
static uint64_t serviced=UINT64_MAX;
static uint64_t time_now_ms(void) { return hfi_runtime_sample()/48; }
static int arq_fsm_timeout_ms(void *s,uint64_t now) { (void)s;(void)now;return 500; }
static int evq_pop_locked(arq_event_t *e) { e->id=1; if(!g_evq_count)return 0;g_evq_count--;return 1; }
static int arq_fsm_dispatch_ends_listening(void *s,arq_event_t *e) { (void)s;(void)e;events++;return 0; }
static void count_listen_end(int n) { (void)n; }
static void call_progress(uint64_t now) { (void)now;housekeeping++;serviced=hfi_runtime_sample(); }
static void pending_hold(uint64_t n) {(void)n;}
static void abort_hold(uint64_t n) {(void)n;}
static void linger_hold(uint64_t n) {(void)n;}
static void rx_abort_tick(void) {}
static void arrival_hold(uint64_t n) {(void)n;}
'''+loop+r'''
int main(void) {
    pthread_t id; hfi_runtime_start(1700000000000ULL);
    pthread_create(&id,NULL,arq_event_loop_worker,NULL);
    hfi_runtime_stage(0,HFI_TIMERS);
    g_evq_count=1;pthread_cond_signal(&g_evq_cond);
    hfi_runtime_stage(48,HFI_RX);
    if(events!=1 || housekeeping) return 2;
    hfi_runtime_stage(48,HFI_HOST);
    if(housekeeping) return 3;
    hfi_runtime_stage(48,HFI_TIMERS);
    printf("%d %d %llu\n",events,housekeeping,(unsigned long long)serviced);
    return 0;
}
'''
    assert execute(compile_probe(tmp_path, source)) == b'1 1 48\n', 'same-sample housekeeping was skipped'


def bridge_headers(tmp_path):
    (tmp_path/'mercury_host.h').write_text('''
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
typedef struct { int (*key)(bool,void *); } mercury_host_radio_ops;
void mercury_host_set_radio(const mercury_host_radio_ops *);
void mercury_host_audio_exchange(const int16_t *,int16_t *,size_t);
''')
    (tmp_path/'virtual_clock.h').write_text('''
#include <stdint.h>
#define VIRTUAL_CLOCK_EPOCH_MS 1700000000000ULL
void virtual_clock_enable(uint64_t);
void virtual_clock_set(uint64_t);
''')
    (tmp_path/'ring_buffer_posix.h').write_text('''
#include <stddef.h>
extern void *capture_buffer;
size_t circular_buf_free_size(void *);
''')
    (tmp_path/'audioio.h').write_text('')


BRIDGE_STUBS = r'''
#include "sample_runtime.h"
#include "mercury_host.h"
#include <errno.h>
#include <string.h>
#include <stdio.h>
static int virtual_mode;
void *capture_buffer;
void virtual_clock_enable(uint64_t n) { (void)n;virtual_mode=1; }
void virtual_clock_set(uint64_t n) { (void)n; }
void mercury_host_set_radio(const mercury_host_radio_ops *p) { (void)p; }
void mercury_host_audio_exchange(const int16_t *r,int16_t *t,size_t n) { (void)r;if(t)memset(t,0,n*2); }
size_t circular_buf_free_size(void *p) { (void)p;return 1000000; }
int hfi_init(void) { return 0; }
int hfi_send(const uint8_t *p,size_t n) { (void)p;(void)n;return 0; }
extern int hfi_sample_init(void);
'''


@pytest.mark.parametrize("delay_ms", [0, 10])
def test_fix2_tx_delay_and_complete_keyed_window_match_native(tmp_path, pinned, delay_ms):
    bridge_headers(tmp_path)
    from mercury.staged_build import stage_sample
    staged = tmp_path/'staged'
    for relative in ('data_interfaces/tcp_interfaces.c', 'data_interfaces/net.c',
                     'datalink_arq/arq.c', 'modem/modem.c'):
        target = staged/relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pinned/relative, target)
    (staged/'common').mkdir()
    stage_sample(staged)
    modem = (staged/'modem/modem.c').read_text()
    key = function(modem, 'static void key_and_play(generic_modem_t *g_modem,')
    source = BRIDGE_STUBS+r'''
#include <stdatomic.h>
#include <math.h>
#include "tx_pacing.h"
#include "modem.h"
#define HLOGI(...) ((void)0)
#define TX_SPECTRUM_STEP_MS 50
#define FREEDV_FS_8000 8000
static _Atomic float g_tx_peak_dbfs;
static _Atomic(const char *) g_tx_cut_why;
static int mercury_stop;
static void *playback_buffer;
static size_t queued;
static uint64_t on, first_queue, first_output, last_output, off;
static uint64_t time_now_ms(void) { return hfi_runtime_sample()/48; }
static uint64_t hermes_uptime_ms(void) { return time_now_ms(); }
static int virtual_clock_enabled(void) { return virtual_mode; }
static int tx_cut_asked(void) { return 0; }
static int tx_cut_now(void) { return 0; }
static void ptt_on(void) { on=hfi_runtime_sample(); }
static void ptt_off(void) { off=hfi_runtime_sample(); }
static void arq_modem_ptt_on(int m,int n) { (void)m;(void)n; }
static void arq_modem_ptt_off(void) {}
static int modem_get_tx_delay_ms(void) { return TX_DELAY_MS; }
static void publish_tx_spectrum_at(int32_t *b,size_t n,size_t pos,int fs) {(void)b;(void)n;(void)pos;(void)fs;}
static void write_buffer(void *p,uint8_t *b,size_t n) {(void)p;(void)b;queued=n/4;first_queue=hfi_runtime_sample();}
static size_t size_buffer(void *p) {(void)p;return queued*4;}
void hfi_command(const uint8_t *p,size_t n) {(void)p;(void)n;}
'''+key+r'''
static void *tx_thread(void *arg) {
    (void)arg;generic_modem_t m={0};int32_t pcm[800]={0};
    key_and_play(&m,pcm,800,0);return NULL;
}
int main(int argc,char **argv) {
    (void)argv;
    if(argc==1) hfi_sample_init(); else hfi_runtime_start(1700000000000ULL);
    pthread_t id;pthread_create(&id,NULL,tx_thread,NULL);
    first_queue=first_output=last_output=off=UINT64_MAX;
    for(uint64_t at=0;at<48000;at+=6) {
        hfi_runtime_stage(at,HFI_TX_COMPLETE);hfi_runtime_stage(at,HFI_TIMERS);
        if(queued) {if(first_output==UINT64_MAX)first_output=at;queued--;last_output=at+6;}
        if(!hfi_runtime_live())break;
    }
    printf("%llu %llu %llu %llu %llu\n",(unsigned long long)on,
      (unsigned long long)first_queue,(unsigned long long)first_output,
      (unsigned long long)last_output,(unsigned long long)off);
    return 0;
}
'''
    # Only the two struct fields used by key_and_play; native tail constant.
    header = (pinned/'modem/modem.h').read_text()
    import re
    tail = re.search(r'^#define TAIL_TIME_US\s+(.+)$', header, re.M)
    assert tail
    (tmp_path/'modem.h').write_text('typedef struct {int mode,payload_bytes_per_modem_frame;} generic_modem_t;\n'
                                   '#define TAIL_TIME_US '+tail[1]+'\n')
    source = source.replace('TX_DELAY_MS', str(delay_ms))
    probe = compile_probe(tmp_path, source, bridge=True, includes=[pinned/'modem'])
    reference = execute(probe, 'ordinary-native-branch')
    candidate = execute(probe)
    assert candidate == reference, 'native TX delay / burst tail changed'
    on, queued, first, last, off = map(int, candidate.split())
    assert (on, queued, first, last) == (0, delay_ms*48, delay_ms*48, delay_ms*48+4800)
    assert off > last


def test_fix3_owner_parser_can_join_tuning_continuation(tmp_path):
    bridge_headers(tmp_path)
    source = BRIDGE_STUBS+r'''
static pthread_t tune;
static int stopped, finished;
static void *tune_thread(void *p) {(void)p;while(!stopped)usleep(1000);finished=1;return NULL;}
void hfi_command(const uint8_t *p,size_t n) {
    if(n==9 && !memcmp(p,"TUNE -10\r",9))pthread_create(&tune,NULL,tune_thread,NULL);
    if(n==9 && !memcmp(p,"TUNE OFF\r",9)) {stopped=1;pthread_join(tune,NULL);}
}
size_t hfi_events(void *p,size_t n) {(void)p;(void)n;return 0;}
size_t mercury_host_arq_read(void *p,size_t n) {(void)p;(void)n;return 0;}
void hfi_flow(uint64_t *p) {memset(p,0,7*sizeof(*p));}
void hfi_sample_flow(uint64_t *p) {memset(p,0,11*sizeof(*p));p[1]=p[7]=65536;}
int tuning_finished(void) {return finished;}
'''
    artifact = compile_probe(tmp_path, source, bridge=True, shared=True)
    driver = r'''
import sys
import numpy as np
from mercury.sample_owner import Owner
o=Owner(sys.argv[1], 'W9AAA', 500)
def step(at, command=None):
    for s in ('COMPLETE','TX-COMPLETE','RX'):
        o.stage(at,s,np.zeros(o.received_count) if s=='RX' else None)
    if command:o.queue('command',command)
    o.stage(at,'HOST');o.stage(at,'TIMERS')
step(0,b'TUNE -10\r')
o.pull(0,6);step(6,b'TUNE OFF\r')
for at in range(12,150,6):
    o.pull(at-6,6);step(at)
assert o.lib.tuning_finished()==1
assert not o.host
print('tune stopped')
'''
    result = subprocess.run([sys.executable, '-c', driver, str(artifact)],
                            env=os.environ | {'PYTHONPATH': str(ROOT)},
                            cwd=ROOT, capture_output=True, timeout=30)
    assert result.returncode == 0, 'native parser could not suspend: '+result.stderr.decode(errors='replace')
    assert result.stdout == b'tune stopped\n'


def test_fix4_joined_slots_reuse_with_stale_handles_and_creation_order(tmp_path):
    source = r'''
#include "sample_runtime.h"
#include <errno.h>
#include <stdio.h>
static int order[2], used;
static void *run(void *p) {if(used<2)order[used++]=(int)(uintptr_t)p;return p;}
int main(void) {
    pthread_t old, later, reused;void *value;
    hfi_runtime_start(1700000000000ULL);
    for(int i=0;i<200;i++) {
        pthread_create(&old,NULL,run,(void *)(uintptr_t)7);
        hfi_runtime_stage(0,HFI_TIMERS);
        if(pthread_join(old,&value) || value!=(void *)(uintptr_t)7)return 2;
    }
    pthread_create(&later,NULL,run,(void *)(uintptr_t)1);
    pthread_create(&reused,NULL,run,(void *)(uintptr_t)2);
    if(old==later || old==reused || pthread_join(old,NULL)!=EINVAL)return 3;
    /* Reuse the higher slot first, then the lower: dispatch must follow age. */
    hfi_runtime_stage(0,HFI_TIMERS);pthread_join(reused,NULL);
    pthread_t newest;used=0;
    pthread_create(&newest,NULL,run,(void *)(uintptr_t)3);
    pthread_join(later,NULL);
    pthread_create(&later,NULL,run,(void *)(uintptr_t)4);
    hfi_runtime_stage(0,HFI_TIMERS);
    if(used!=2 || order[0]!=3 || order[1]!=4)return 4;
    puts("reused");return 0;
}
'''
    assert execute(compile_probe(tmp_path, source)) == b'reused\n'


def test_fix5_static_and_dynamic_recursive_mutexes(tmp_path):
    source = r'''
#include "sample_runtime.h"
#include <stdio.h>
#if defined(PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP)
static pthread_mutex_t recursive=PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP;
#else
static pthread_mutex_t recursive=PTHREAD_RECURSIVE_MUTEX_INITIALIZER;
#endif
static int check(pthread_mutex_t *m) {
    if(pthread_mutex_lock(m) || pthread_mutex_trylock(m))return 1;
    if(pthread_mutex_lock(m))return 2;
    for(int i=0;i<3;i++)if(pthread_mutex_unlock(m))return 3;
    return pthread_mutex_destroy(m);
}
int main(void) {
    hfi_runtime_start(1700000000000ULL);
    if(check(&recursive))return 2;
    pthread_mutex_t dynamic;pthread_mutexattr_t a;
    pthread_mutexattr_init(&a);pthread_mutexattr_settype(&a,PTHREAD_MUTEX_RECURSIVE);
    pthread_mutex_init(&dynamic,&a);pthread_mutexattr_destroy(&a);
    if(check(&dynamic))return 3;
    puts("recursive");return 0;
}
'''
    assert execute(compile_probe(tmp_path, source)) == b'recursive\n'


@pytest.mark.skipif(not os.environ.get('HFINTEROP_TEST_MERCURY_STAGED'),
                    reason='fresh Linux ARM64 staged candidate required')
def test_sample_worker_tune_start_stop_and_monitor_cycles(tmp_path):
    from ardop.sources import environment
    from single_impl.ipc import Process
    from mercury.staged_build import validate_candidate
    base, candidate = validate_candidate()
    pipe = Process([base['python'], '-I', '-B', str(ROOT/'mercury/sample_worker.py'),
                    candidate['artifact'], 'W9AAA', '500'], tmp_path/'worker.log',
                   env=environment(tmp_path), cwd=tmp_path, timeout=60)
    import numpy as np
    try:
        ready, _ = pipe.read()
        assert ready['ready']
        at = count = 0
        ptt = []
        def boundary(command=None):
            for s in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                pipe.request(dict(op='stage',sample=at,stage=s,count=count if s=='RX' else 0),
                             np.zeros(count,dtype='<f8').tobytes() if s=='RX' else b'')
            if command:pipe.request(dict(op='host',kind='command',hex=command.hex()))
            for s in ('HOST','TIMERS'):
                events=pipe.request(dict(op='stage',sample=at,stage=s))[0]
                ptt.extend(e['native_tnc'] for e in events if e.get('native_tnc','').startswith('PTT '))
        boundary(b'TUNE -10\r')
        for command in [b'TUNE OFF\r']+[c for _ in range(10) for c in (b'MONITOR ON\r',b'MONITOR OFF\r')]:
            # Permit the native tail and asynchronous join to finish on samples.
            target=at+3*48000
            while at<target:
                barrier=pipe.request(dict(op='barrier'))[0]
                count=min(480,target-at,(barrier['next_sample'] or target)-at)
                pipe.request(dict(op='tx',sample=at,count=count),size=count*8)
                at+=count;boundary(command);command=None
            assert pipe.request(dict(op='barrier'))[0]['pending_host_bytes']==0
        final=pipe.request(dict(op='barrier'))[0]
        assert final['sample']==at and not final['host_continuation_pending']
        assert ptt[0]=='PTT ON' and ptt[-1]=='PTT OFF'
    finally:
        result=pipe.close()
        assert result['returncode']==0 and not result.get('live_processes') and not result.get('error')
