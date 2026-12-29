# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from pathlib import Path
import json


def test_ion_sample_bridge_exists():
    assert (Path(__file__).resolve().parents[1]/'ion/bridge.rs').is_file(), 'Ion sample bridge missing'


def test_ion_separate_flow_probe_exists():
    assert (Path(__file__).resolve().parents[1]/'ion/instrumentation.rs').is_file(), 'Ion native queue instrumentation missing'


def test_ion_pin_and_candidate_cannot_imply_qualification():
    from ion.build import pin
    p=pin()
    assert p['tag']=='v0.1.0-beta.1' and p['commit']=='f063c1b64881f3649b461c533176a9c30ed0794e'
    assert len(p['archive_sha256'])==len(p['inventory_sha256'])==64
    source=(Path(__file__).resolve().parents[1]/'ion/build.py').read_text()
    assert 'qualified=False' in source


def test_ion_instrumentation_preserves_native_pending_components():
    source=(Path(__file__).resolve().parents[1]/'ion/instrumentation.rs').read_text()
    assert 'self.out.len() + self.unsent.iter().map(Vec::len).sum::<usize>()' in source
    assert '(host, self.pending() - host)' in source
    assert 's.data_burst()' in source and 's.hfinterop_start_option(100.0, opt)' in source
