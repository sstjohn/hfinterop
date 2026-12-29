# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free staged contracts; never load or build upstream code."""
import json
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]


def test_aether_peer_free_pin_is_fail_closed():
    from aether.build import pin,require_pin
    p=pin()
    assert p['tag']=='v0.3.0-beta.24'
    assert p['commit']==p['requested_commit']=='f1ab937bb2ac8e2d41f19d13f979dbaf892494c9'
    assert p['archive_sha256']=='c0277a976733fb95836221192a6ec70ed4a276d085bc9ebf8e13308b3da53dae'
    assert p['inventory_sha256']=='2e94cf720ab2fa6069080be232e9fd5b084d7dd9fda6413bbec60fbc1276bd28'
    from single_impl.contracts import KITS
    assert KITS['aether']['protocol']=='aether/link-13' and p['tag'] in KITS['aether']['implementation']
    for name in ('aether/README.md','docs/KITS.md','docs/SINGLE-IMPLEMENTATION.md'):
        text=(ROOT/name).read_text()
        assert p['commit'] in text and 'beta.195' not in text
    audit=json.loads((ROOT/'aether/source-audit.json').read_text())
    assert audit['tag_commit']==audit['inspected_commit']==p['commit'] and audit['archive_sha256']==p['archive_sha256']
    assert audit['tracked_inventory_sha256']==p['inventory_sha256'] and p['commit'] in (ROOT/'aether/SOURCES.md').read_text()
    assert p['license']=='MIT OR Apache-2.0'
    assert '"aether-phy-fm", "aether-link", "aether-packet", "aether-chat"' in (ROOT/'aether/build.py').read_text()
    assert 'render(&b.frames, b.lead)' in (ROOT/'aether/bridge.rs').read_text()
    assert 'capabilities: a.capabilities(0)' in (ROOT/'aether/native.rs').read_text()
    require_pin(p)
    with pytest.raises(ValueError,match='unresolved'):require_pin(p|dict(commit=None))
    # An inspected checkout must never silently become the requested release.
    with pytest.raises(ValueError,match='requested release'):
        require_pin(p|dict(commit='80e09fd2864ee98b768576ace70f93e42f58363b',archive_sha256='a'*64,inventory_sha256='b'*64))
    with pytest.raises(ValueError,match='archive name'):require_pin(p|dict(archive='other.tar.gz'))
    with pytest.raises(ValueError,match='archive format'):require_pin(p|dict(archive_format='codeload'))


def test_aether_peer_free_shared_runner():
    from throughput_runner import endpoint_class
    from single_impl.contracts import KITS,applicability,capability
    from aether.qualification import descriptor
    from interop_kit import rig
    assert endpoint_class(dict(worker=dict(kind='aether-sample-ipc'))).__module__=='aether.endpoint'
    assert KITS['aether']['settings']==[500,2300]
    assert applicability('aether','aether')['interop_denominator']==0
    with pytest.raises(ValueError,match='cross-protocol'):applicability('aether','ion')
    assert capability('aether')['reason_code']=='native-qualification-required'
    d=descriptor(dict(python='/python',artifact='/artifact'))
    assert d['worker']['host_stage'] and d['rig']==rig('aether')
    assert d['worker']['clock_contract']=='staged-sample/1'


def test_aether_peer_free_sample_owner():
    bridge=(ROOT/'aether/bridge.rs').read_text()
    assert 'Instant' not in bridge and 'sleep(' not in bridge
    assert 'o.engine.on_tx_done(now,Some(now))' in bridge
    assert 'assert_eq!(o.offset,o.tx.len())' in bridge
    assert 'Listening::Transmitting' in bridge and 'o.air.take_block(samples,how,now)' in bridge
    assert 'o.engine.tick(now); o.drain(); o.start();' in bridge
    assert 'o.engine.hfinterop_at(at as f64/48000.0)' in bridge
    assert 'self.engine.next_deadline()' in bridge
    assert 'at==o.sample+o.pulled as u64' in bridge
    assert 'assert_eq!(step,o.stage+1)' in bridge
    assert 'o.engine.on_frame(&f,now)' in bridge and 'o.engine.on_preamble' in bridge
    assert 'not_before' in bridge and 'on_tx_dropped' in bridge and 'on_tx_delayed' in bridge
    native=(ROOT/'aether/native.rs').read_text()
    assert 'timing.tx_latency_s = 0.0' in native and 'turnaround_s: 0.0' in native
    for name in ('KEY_S','GUARD_S','SLACK_S','DECODE_BUDGET_S'):
        assert name not in native


def test_aether_peer_free_native_flow_storage():
    text=(ROOT/'aether/instrumentation.rs').read_text()
    assert 'self.tx_queue.len()' in text
    assert 'self.records.values().map(|r| r.body.len()).sum()' in text
    # Retained acknowledged records still occupy memory until native removal.
    assert 'filter(' not in text
    bridge=(ROOT/'aether/bridge.rs').read_text()
    assert 'host+n>16384 || host+held+n>65536' in bridge
    worker=(ROOT/'aether/worker.py').read_text()
    assert 'portable.limit_self(memory=2*1024**3' in worker and 'install_linux();audit()' in worker


def test_aether_peer_free_candidate_does_not_promote(monkeypatch,tmp_path):
    import collections
    import single_impl.sources as sources
    import aether.qualification as q
    from sweep_backends import resolve,saturation_capability
    from single_impl.contracts import KITS
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(q,'validate_base',lambda:collections.defaultdict(str,binding='candidate',native_heap_bound=1))
    d=resolve(KITS['aether']['protocol'],'aether','adapter-default')
    capability=saturation_capability(KITS['aether']['protocol'],'aether',d)
    assert (capability['status'],capability['reason_code'])==('not-applicable','native-qualification-required')


def test_aether_peer_free_stale_qualification_is_fatal(monkeypatch,tmp_path):
    import collections
    import aether.qualification as q
    import single_impl.sources as sources
    from sweep_backends import resolve,saturation_capability
    from single_impl.contracts import KITS
    (tmp_path/'aether').mkdir();(tmp_path/'aether/throughput-qualified.json').write_text('{}')
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(q,'validate_base',lambda:collections.defaultdict(str,binding='candidate',native_heap_bound=1))
    def stale():raise ValueError('stale evidence')
    monkeypatch.setattr(q,'validate',stale)
    d=resolve(KITS['aether']['protocol'],'aether','adapter-default')
    with pytest.raises(ValueError,match='stale evidence'):saturation_capability(KITS['aether']['protocol'],'aether',d)


def test_aether_peer_free_stage_and_barrier():
    import numpy as np
    from aether.endpoint import Endpoint
    calls=[]
    class Pipe:
        def request(self,req,pcm=b'',size=0):
            calls.append((req,pcm,size))
            return (dict(sample=480,next_sample=487) if req['op']=='barrier' else [], b'')
    ep=Endpoint.__new__(Endpoint);ep.pipe=Pipe();ep.events=lambda rows:None
    ep.stage('RX',480,np.arange(7)/100)
    assert calls[0][0]==dict(op='stage',stage='RX',sample=480,count=7)
    assert len(calls[0][1])==56
    ep.barrier(480);assert ep.next_event==487
    with pytest.raises(ValueError,match='stale'):ep.barrier(481)


def cited(text):
    """The `line `text`` citations of each SOURCES.md row, as (file, line, text)."""
    import re
    for row in text.splitlines():
        cells = row.split(' | ')
        if not row.startswith(('| `core/', '| `tools/')) or len(cells) < 2:
            continue
        path = cells[0].strip('| `').split(':')[0]
        for line, quoted in re.findall(r'(\d+) `([^`]+)`', cells[1]):
            yield path, int(line), quoted


# The lib.rs rows cite lines in prose; these are the tokens on those lines.
LIB_CITATIONS = [('core/aether-link/src/lib.rs', 15, 'pub mod datagram;'), ('core/aether-link/src/lib.rs', 17, 'pub mod frames;'),
                 ('core/aether-link/src/lib.rs', 18, 'pub mod granted;'), ('core/aether-link/src/lib.rs', 19, 'pub mod phy;'),
                 ('core/aether-link/src/lib.rs', 23, 'pub use frames::{'), ('core/aether-link/src/lib.rs', 29, 'pub use granted::{'),
                 ('core/aether-link/src/lib.rs', 33, 'pub use phy::{'), ('core/aetherd/src/lib.rs', 14, 'pub mod air;'),
                 ('core/aetherd/src/lib.rs', 63, 'pub use ptt::{'), ('core/aetherd/src/lib.rs', 64, 'NullPtt,'),
                 ('core/aetherd/src/lib.rs', 66, 'pub use station::{PhyFrame, Station, StationConfig,')]


def cited_line_errors(root, citations):
    """Citations whose token is not on the cited line as a whole token."""
    import re
    def edge(c):
        return r'\b' if c.isalnum() or c == '_' else ''
    errors = []
    for path, line, text in citations:
        lines = (root/path).read_text().splitlines()
        pattern = edge(text[0])+re.escape(text)+edge(text[-1])
        if not (0 < line <= len(lines) and re.search(pattern, lines[line-1])):
            errors.append((path, line, text))
    return errors


def audited_hash_errors(root, audit):
    from interop_kit import sha256
    return [path for path, seam in audit['seams'].items() if sha256(root/path) != seam['release_sha256']]


def test_peer_free_citation_matching_is_exact(tmp_path):
    (tmp_path/'core/aetherd/src').mkdir(parents=True)
    lines = ['']*70
    lines[13], lines[62], lines[63], lines[65] = 'pub mod airline;', 'pub use ptt::{', '    Ptt, NullPttish,', 'pub use station::{Station};'
    (tmp_path/'core/aetherd/src/lib.rs').write_text('\n'.join(lines))
    cases = [c for c in LIB_CITATIONS if c[0] == 'core/aetherd/src/lib.rs']
    assert cited_line_errors(tmp_path, cases) == [c for c in cases if c[1] != 63]
    (tmp_path/'tools').mkdir()
    (tmp_path/'tools/channel_server.py').write_text('changed\n')
    audit = dict(seams={'tools/channel_server.py': dict(release_sha256='0'*64)})
    assert audited_hash_errors(tmp_path, audit) == ['tools/channel_server.py']


def test_aether_cited_lines_match_the_cached_release_tree():
    from single_impl.sources import cache
    root = cache()/'sources/aether'
    if not root.is_dir():
        pytest.skip(f'needs the extracted release tree at {root}; run hfinterop --kit aether setup')
    citations = [*cited((ROOT/'aether/SOURCES.md').read_text()), *LIB_CITATIONS]
    assert cited_line_errors(root, citations) == []
    assert audited_hash_errors(root, json.loads((ROOT/'aether/source-audit.json').read_text())) == []


def test_aether_cached_archive_and_tree_match_the_pin():
    from aether.build import pin
    from interop_kit import sha256
    from single_impl.sources import cache, digest, inventory
    p = pin()
    archive, root = cache()/'archives'/p['archive'], cache()/'sources/aether'
    if not archive.is_file() and not root.is_dir():
        pytest.skip(f'needs {archive} or {root}')
    if archive.is_file():
        assert sha256(archive) == p['archive_sha256']
    if root.is_dir():
        assert digest(inventory(root)) == p['inventory_sha256']


def test_aether_docs_and_audit_describe_only_the_pin():
    texts = [(ROOT/name).read_text() for name in ('aether/README.md', 'aether/SOURCES.md', 'aether/source-audit.json')]
    for text in texts:
        assert '3f80381e4bf185c76938efe3ca9ad4985005e5fb' not in text and 'beta.195' not in text
        assert 'previous' not in text and 'This is source verification' not in text
    assert 'were checked against' not in texts[1] and 'not the staged transport' not in texts[1]


def test_aether_paced_pair_uses_the_staged_runner(tmp_path):
    from single_impl.pair import run
    with pytest.raises(ValueError, match='aether uses the staged common throughput runner'):
        run('aether', 500, tmp_path/'out')
