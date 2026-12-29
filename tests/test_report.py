# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Reports consume synthetic saved evidence without running or repairing it."""
import csv
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import subprocess
import sys

import pytest

import interop_report as report


ROOT = Path(__file__).resolve().parents[1]


def save(root, name, value):
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(value), encoding='utf-8')
    return p


def bundle(root, version=1, rows=None, generation=0):
    save(root, 'throughput-plan.json', dict(schema=f'hfinterop.throughput-plan/{version}', runs=[], counts={'sessions': 1}, smoke=True))
    if rows is not None:
        directory = root / f'report-{generation:06d}'
        save(directory, 'throughput.json', dict(schema=f'hfinterop.throughput-report/{version}', table=rows,
                                               paired_differences=[], incompatible_comparisons=[]))
        (directory / 'observations.jsonl').write_text('')
    return root


def sweep(root, version=1):
    save(root, 'plan.json', dict(schema=f'hfinterop.expanded-sweep/{version}', cells=[dict(cell_id='c', protocol='vara', a='xara', b='kestrel')]))
    save(root, 'metadata.json', dict(schema=f'hfinterop.run/{version}', plan_sha256='saved-plan'))
    return root


def matrix(root, version=1):
    case = dict(a='xara', b='kestrel', kind='negative', component='whitener', bw=500)
    save(root, 'plan.json', [case, case | dict(caller='B')])
    save(root, 'result.json', dict(schema=f'hfinterop.matrix/{version}', cells=[case | dict(cell='cell-00000', status='fail', failed_stage='close')],
                                   counts={'fail': 1}, analyzers={}, subset_pass=False, scope_complete=False, complete_matrix_pass=False))
    return root


@pytest.mark.parametrize('version', [1, 2])
def test_supported_detection(tmp_path, version):
    assert report.detect(bundle(tmp_path / 'b', version)) == 'throughput'
    assert report.detect(bundle(tmp_path / 'r', version, []) / 'report-000000') == 'throughput-report'
    assert report.detect(sweep(tmp_path / 's', version)) == 'sweep'
    assert report.detect(matrix(tmp_path / 'm', version)) == 'matrix'
    p = sweep(tmp_path / 'tp', version)
    plan = json.loads((p / 'plan.json').read_text()) | dict(throughput={}, implementation=f'hfinterop-throughput/{version}')
    save(p, 'plan.json', plan)
    assert report.detect(p) == 'throughput-store'


@pytest.mark.parametrize('schema,kind', list(report.UNSUPPORTED.items()))
def test_unsupported_schemas(tmp_path, capsys, schema, kind):
    save(tmp_path, 'result.json', dict(schema=schema))
    assert report.main([str(tmp_path), '--out', str(tmp_path.parent / 'out.html')]) == 2
    assert kind in capsys.readouterr().err


@pytest.mark.parametrize('kind', ['pair', 'control', 'session', 'host'])
def test_unsupported_legacy_shapes(tmp_path, capsys, kind):
    save(tmp_path, 'result.json', dict(kind=kind, stations={}, cases=[], inventory=[]))
    assert report.detect(tmp_path) == 'unsupported: ' + kind
    assert report.main([str(tmp_path)]) == 2
    assert kind in capsys.readouterr().err


@pytest.mark.parametrize('name,value,kind', [
    ('result.json', dict(command='tables', schema_version=5, tables={}), 'tables'),
    ('result.json', dict(command='tables', schema_version=6, tables={}), 'tables'),
    ('comparison.json', dict(identical=False, failures=[], worker_statuses={}), 'speed equality diagnostic'),
    ('receipt.json', dict(schema='hfinterop.receipt/1'), 'receipt (unscored)'),
])
def test_other_unsupported_types(tmp_path, name, value, kind):
    save(tmp_path, name, value)
    assert report.detect(tmp_path) == 'unsupported: ' + kind
    with pytest.raises(report.Invalid, match='unsupported'):
        report.inputs([tmp_path])


@pytest.mark.parametrize('mutation', ['unknown', 'conflict', 'shape', 'unknown-version', 'legacy-shape'])
def test_invalid_detection(tmp_path, mutation):
    bundle(tmp_path)
    if mutation == 'unknown':
        save(tmp_path, 'result.json', {'schema': 'hfinterop.something/1'})
    elif mutation == 'conflict':
        save(tmp_path, 'result.json', {'schema': 'hfinterop.matrix/1', 'cells': [], 'analyzers': {}})
    elif mutation == 'shape':
        save(tmp_path, 'throughput-plan.json', {'schema': 'hfinterop.throughput-plan/1', 'runs': None})
    elif mutation == 'legacy-shape':
        save(tmp_path, 'result.json', {'kind': 'pair', 'stations': []})
    else:
        save(tmp_path, 'throughput-plan.json', {'schema': 'hfinterop.throughput-plan/99', 'runs': [], 'counts': {}})
    with pytest.raises(report.Invalid):
        report.inputs([tmp_path])


def test_collection_expands_sorted_one_level_and_keeps_argument_order(tmp_path):
    c = tmp_path / 'collection'
    bundle(c / 'zeta')
    bundle(c / 'alpha')
    (c / 'cache').mkdir()
    bundle(c / 'ignored' / 'grandchild')
    other = sweep(tmp_path / 'other')
    runs = report.inputs([other, c])
    assert [r.label for r in runs] == ['Run 1', 'alpha', 'zeta']
    assert len(runs) == 3
    text = report.render(runs)
    assert text.index('>Run 1</a>') < text.index('>alpha</a>') < text.index('>zeta</a>')
    save(c / 'bad', 'result.json', {'schema': 'hfinterop.defaults/1'})
    with pytest.raises(report.Invalid, match='unsupported: defaults'):
        report.inputs([c])


def test_latest_numeric_generation_including_incomplete(tmp_path):
    p = bundle(tmp_path / 'b', rows=[{'status': 'old'}], generation=9)
    save(p, 'incomplete-report-10.json', {'error': 'harness-error'})
    run = report.inputs([p])[0]
    assert run.data['generation'] == 10
    assert 'report' not in run.data
    assert 'old' not in report.render([run])
    assert 'incomplete' in report.render([run])
    assert 'harness-error' in report.render([run])
    bundle(p, rows=[{'status': 'latest-failure'}], generation=11)
    latest = report.inputs([p])[0]
    assert latest.data['generation'] == 11
    assert not latest.warnings and 'incomplete' not in latest.data
    assert not report.summary_rows([latest])[0]['_snapshot_incomplete']
    assert 'latest-failure' in report.render([latest])
    direct = report.inputs([p / 'report-000009'])[0]
    assert direct.data['report']['table'][0]['status'] == 'old'
    assert p in direct.protected


def test_incremental_bundle_uses_latest_aggregate_not_batch_or_old_failure(tmp_path):
    p = bundle(tmp_path / 'b', rows=[summary_row(rate=20)], generation=3)
    save(p, 'incomplete-report-000003.json', {'reason': 'reporting allowance'})
    bundle(p, rows=[summary_row(rate=40)], generation=4)
    save(p, 'report-000004/complete.json', {'schema': 'hfinterop.throughput-batch/1', 'batch_index': 3})
    for generation, rate in [(0, 80), (9, 90), (10, 100)]:
        directory = p / f'aggregate-{generation:06d}'
        save(directory, 'throughput.json', dict(schema='hfinterop.throughput-report/1', table=[summary_row(rate=rate)]))
        (directory / 'observations.jsonl').write_text('')
        if generation == 0:
            assert report.inputs([p])[0].data['snapshot'] == 'aggregate-000000'
    before = inventory(p)
    run = report.inputs([p])[0]
    assert run.data['snapshot'] == 'aggregate-000010'
    assert run.data['generation'] == 10
    assert run.data['report']['table'][0]['budget_goodput_bps'] == 100
    assert not run.warnings and 'incomplete' not in run.data
    assert not report.summary_rows([run])[0]['_snapshot_incomplete']
    direct = report.inputs([p / 'report-000004'])[0]
    assert direct.data['report']['table'][0]['budget_goodput_bps'] == 40
    assert inventory(p) == before
    save(p, 'incomplete-aggregate-000011.json', {'reason': 'interrupted'})
    latest = report.inputs([p])[0]
    assert latest.data['generation'] == 11 and 'report' not in latest.data
    assert latest.warnings and 'incomplete' in latest.data


def test_saved_values_cpu_scope_failures_and_no_new_sample_counts(tmp_path):
    row = dict(protocol='vara', pair='xara / kestrel', status='insufficient evidence', n=1, requested=7, missing=6,
               budget_goodput_bps=0, completion_goodput_bps=None, interval95=[0, 123.456789],
               cpu_seconds=0, endpoint_cpu_seconds=None, cpu_measured_count=0,
               connection={'successes': 0, 'denominator': 1, 'probability': 0},
               condition={'workload': {'profile': 'smoke'}, 'p4_cache': [{'status': 'warm'}]},
               blocked_reasons=['invalid-channel', 'N/A', 'harness-error'])
    p = bundle(tmp_path / 'b', rows=[row, row])
    directory = p / 'report-000000'
    observation = dict(cell_id='c', attempt_id='retry-2', close_status='draining-at-cutoff', close_deadline_status='administrative-deadline',
                       close={'late_completion': True, 'excluded_post_cutoff_delivery': 17},
                       cpu_endpoints={'A': {'seconds': None, 'scope': 'endpoint process', 'reason': 'no receipt'}},
                       pair_kind='self-pair', interop=False, interop_denominator=False,
                       source_receipts=[{'source_identity': {'sha256': 'source-pin'}, 'native_sha256': 'build-pin', 'environment': 'hidden-environment', 'source_root': '/private/secret'}])
    (directory / 'observations.jsonl').write_text(json.dumps(observation) + '\n')
    text = report.render(report.inputs([p, p]))
    for value in ['123.456789', 'unavailable', 'invalid-channel', 'N/A', 'harness-error', 'warm', 'Smoke',
                  'draining-at-cutoff', 'administrative-deadline', 'late_completion', 'excluded_post_cutoff_delivery', '17', 'no receipt', 'interop_denominator']:
        assert value in text
    assert 'source-pin' in text and 'build-pin' in text
    assert 'hidden-environment' not in text and '/private/secret' not in text
    assert text.count('<td title="7">7</td>') == 4
    assert '<td title="0">0</td>' in text
    assert 'unavailable' in text


def test_sweep_exact_attempt_csv_missing_plan_rows_and_torn_history(tmp_path):
    p = sweep(tmp_path / 's')
    save(p, 'summary-9.json', {'schema': 'hfinterop.summary/1', 'requested': 9})
    save(p, 'summary-10.json', dict(schema='hfinterop.summary/1', requested=2, failed=1, cleanup_failures=1,
                                   condition_groups={'g': {'condition': {'caller': 'A'}, 'summary': {'delivery': {'denominator': 1, 'probability': 0}}}}))
    with (p / 'rows-10.csv').open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['cell_id', 'attempt_id', 'protocol_outcome']); w.writeheader(); w.writerow(dict(cell_id='other', attempt_id='a1', protocol_outcome='protocol-abort'))
    save(p, 'attempts/other/a1/result.json', dict(schema='hfinterop.observation/2', reason='selected-failure', cleanup_status='failed'))
    save(p, 'attempts/other/a2/result.json', dict(schema='hfinterop.observation/2', reason='unselected-success'))
    (p / 'index.jsonl').write_text('{torn')
    before = inventory(p)
    text = report.render(report.inputs([p]))
    assert inventory(p) == before
    assert 'selected-failure' in text and 'unselected-success' not in text
    assert 'no recorded result' in text and 'cleanup_failures' in text and 'probability' in text
    assert report.inputs([p])[0].data['generation'] == 10
    (p / 'rows-10.csv').unlink()
    run = report.inputs([p])[0]
    assert not run.data['rows']
    assert 'missing matching CSV' in report.render([run])


def test_matrix_analyzer_saved_verdicts_and_hash_binding(tmp_path):
    p = matrix(tmp_path / 'm')
    cell = {'selection': {'valid_isolation': False}, 'exercised_differences': {'7': ['changed']}, 'status': 'fail'}
    saved = save(p, 'cell-00000/result.json', cell)
    result = json.loads((p / 'result.json').read_text())
    result['cells'][0]['result_sha256'] = hashlib.sha256(saved.read_bytes()).hexdigest()
    result['analyzers'] = {'hfmodem': {'receipt': {'binding_ok': False}, 'outcomes': {'hfmodem': {'status': 'unresolved'}},
                                    'cells': {'whitener': {'tables': {'whitener': {'status': 'disagree', 'assumptions': ['declared-space'], 'mismatches': 2}},
                                                           'complete_key_pass': False, 'observed_recovery_pass': False}}}}
    save(p, 'result.json', result)
    text = report.render(report.inputs([p]))
    for value in ['unresolved', 'disagree', 'declared-space', 'complete_key_pass', 'observed_recovery_pass', 'binding_ok', 'changed', 'no recorded result']:
        assert value in text
    save(p, 'cell-00000/result.json', cell | {'reason': 'unbound-detail'})
    text = report.render(report.inputs([p]))
    assert 'result_sha256 mismatch' in text and 'unbound-detail' not in text


def test_readme_modem_order_and_roles(tmp_path):
    readme = (ROOT / 'README.md').read_text()
    assert readme.index('[Kestrel]') < readme.index('[Xara]')
    rows = [{'protocol': 'vara', 'pair': f'{kit} / kestrel', 'status': kit + '-marker', 'caller': 'B'} for kit in ['zulu', 'xara', 'kestrel', 'alpha', 'opennms']]
    p = bundle(tmp_path / 'b', rows=rows)
    text = report.render(report.inputs([p]))
    markers = [text.index(k + '-marker') for k in ['kestrel', 'opennms', 'xara', 'alpha', 'zulu']]
    assert markers == sorted(markers)
    assert text.index('xara / kestrel') > text.index('kestrel / kestrel')
    assert 'caller: B' in text


def inventory(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns) for p in root.rglob('*') if p.is_file()}


@pytest.mark.parametrize('target', ['inside', 'collection', 'symlink', 'parent-symlink', 'existing', 'evidence-alias'])
def test_output_refusal_and_read_only(tmp_path, target):
    p = bundle(tmp_path / 'collection' / 'b', rows=[])
    before = inventory(p.parent)
    runs = report.inputs([p.parent])
    destination = tmp_path / 'out.html'
    if target == 'inside':
        destination = p / 'new.html'
    elif target == 'collection':
        destination = p.parent / 'new.html'
    elif target == 'symlink':
        destination.symlink_to(p / 'throughput-plan.json')
    elif target == 'parent-symlink':
        link = tmp_path / 'alias'; link.symlink_to(p, target_is_directory=True); destination = link / 'out.html'
    elif target == 'evidence-alias':
        destination = p / 'throughput-plan.json'
    else:
        destination.write_text('existing')
    with pytest.raises(report.Invalid):
        report.write_report(destination, runs, force=target != 'existing')
    assert inventory(p.parent) == before


def test_direct_report_protects_containing_bundle_and_external_evidence_symlinks(tmp_path):
    p = bundle(tmp_path / 'b', rows=[])
    runs = report.inputs([p / 'report-000000'])
    with pytest.raises(report.Invalid):
        report.write_report(p / 'new.html', runs)
    outside = save(tmp_path, 'outside.json', {'status': 'secret'})
    (p / 'report-000000/observations.jsonl').unlink()
    (p / 'report-000000/observations.jsonl').symlink_to(outside)
    with pytest.raises(report.Invalid, match='escapes'):
        report.inputs([p])


def test_escaping_paths_nested_values_and_no_external_references(tmp_path):
    p = tmp_path / 'b'
    evil = '<script src="https://evil.invalid/steal">&</script><svg onload="alert(1)">'
    row = dict(protocol='vara', pair='xara / kestrel', status=evil,
               blocked_reasons=[f'{p}/nested/evidence.json', f'{Path.home()}/private/file', '/opt/other/private', 'C:\\private\\file', evil],
               condition={'p4_cache': [{'entries': [{'path': str(p / 'cache/key.json'), 'sha256': 'saved'}]}], 'command': 'DO NOT PUBLISH'})
    bundle(p, rows=[row])
    text = report.render(report.inputs([p]))
    assert '&lt;script' in text and '&amp;' in text
    assert '<script' not in text and 'http' not in text
    assert str(tmp_path) not in text and str(Path.home()) not in text and 'C:\\private' not in text
    assert 'nested/evidence.json' in text and 'cache/key.json' in text and '[absolute path]' in text
    assert 'DO NOT PUBLISH' not in text
    class Tags(HTMLParser):
        def handle_starttag(self, tag, attrs):
            assert tag not in ('script', 'iframe', 'link', 'img')
            assert not any(key.startswith('on') or key == 'src' for key, _ in attrs)
            for key, value in attrs:
                if key == 'href':
                    assert value.startswith('#')
    Tags().feed(text)


def test_cli_stdlib_only_help_default_force_and_partial_exit(tmp_path):
    p = bundle(tmp_path / 'b')
    command = [sys.executable, '-S', str(ROOT / 'cli.py'), 'report']
    help_run = subprocess.run(command + ['--help'], capture_output=True, text=True)
    assert help_run.returncode == 0 and '--out' in help_run.stdout
    before = inventory(p)
    result = subprocess.run(command + [str(p)], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    out = tmp_path / 'report.html'
    assert 'Partial /' in out.read_text()
    assert inventory(p) == before
    assert subprocess.run(command + [str(p)], cwd=tmp_path, capture_output=True).returncode == 2
    assert subprocess.run(command + [str(p), '--force'], cwd=tmp_path, capture_output=True).returncode == 0
    assert not list(tmp_path.glob('.interop-report-*'))
    assert 'report' in (ROOT / 'console.py').read_text()


@pytest.mark.parametrize('argument_file', [False, True])
def test_cli_many_inputs_preserves_separate_paths(tmp_path, argument_file):
    paths = [bundle(tmp_path / f'run {i:03d}', rows=[summary_row()]) for i in range(92)]
    args = list(map(str, paths))
    if argument_file:
        manifest = tmp_path / 'inputs.txt'
        manifest.write_text('\n'.join(args) + '\n')
        args = ['@' + str(manifest)]
    before = [inventory(p) for p in paths]
    out = tmp_path / 'summary-many.html'
    out.write_text('replace me')
    result = subprocess.run([sys.executable, '-S', str(ROOT / 'cli.py'), 'report', *args,
                             '--summary', '--out', str(out), '--force'], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    text = out.read_text()
    for i in range(1, 93):
        assert f'report-many.html#results-{i}-row-1' in text
    assert [inventory(p) for p in paths] == before
    assert not list(tmp_path.glob('.interop-report-*'))


@pytest.mark.parametrize('packed', [False, True])
def test_cli_overlong_single_argument_explains_argument_list(tmp_path, capsys, packed):
    raw = '\n'.join(str(tmp_path / f'run-{i:03d}') for i in range(92)) if packed else str(tmp_path / ('x' * 5000))
    assert report.main([raw]) == 2
    assert 'separate arguments or use @FILE' in capsys.readouterr().err


def test_torn_jsonl_is_not_silently_truncated(tmp_path):
    p = bundle(tmp_path / 'b', rows=[])
    (p / 'report-000000/observations.jsonl').write_text('{"reason":"good-prefix"}\n{"torn"')
    before = inventory(p)
    run = report.inputs([p])[0]
    assert not run.data['observations']
    assert 'unreadable' in report.render([run]) and 'good-prefix' not in report.render([run])
    assert inventory(p) == before


def test_facets_do_not_merge_directions_propagation_or_clean_controls(tmp_path):
    rows = []
    for direction in ['A->B', 'B->A']:
        for snr in [None, 0, 5, 10]:
            for delay in [1, 2]:
                rows.append(dict(protocol='vara', pair='xara / kestrel', budget_goodput_bps=123.4, interval95=[100, 150], snr_db=snr, direction=direction,
                                 channel='clean' if snr is None else 'awgn', condition={'direction': direction, 'channel': {'snr_db': snr, 'noise_enabled': snr is not None},
                                                                                                   'propagation': {'delay_samples': delay}}))
    p = bundle(tmp_path / 'b', rows=rows)
    text = report.render(report.inputs([p]))
    assert text.count('<figure>') == 4
    assert text.count('class="legend"') >= 4
    assert text.count('class="marker"') == 16
    assert text.count('class="errorbar"') == 16


class ReportHTML(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.visible = []
        self.tables = []
        self.cells = []
        self.current_table = None
        self.current_cell = None
        self.details = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'table':
            self.current_table = []
            self.tables.append(self.current_table)
        if tag in ('td', 'th'):
            self.current_cell = [tag, attrs, '']
            self.current_table.append(self.current_cell)
            self.cells.append(self.current_cell)
        if tag == 'details':
            self.details.append(attrs)

    def handle_endtag(self, tag):
        if tag in ('td', 'th'):
            self.current_cell = None
        if tag == 'table':
            self.current_table = None

    def handle_data(self, data):
        self.visible.append(data)
        if self.current_cell is not None:
            self.current_cell[2] += data


def test_display_formats_saved_values_and_structured_cells(tmp_path):
    row = dict(protocol='vara', pair='xara / kestrel', budget_goodput_bps=1234.56789,
               completion_goodput_bps=None, cpu_seconds=12.345678, useful_bits=1234567,
               interval95=[0, 200], n=0, requested=1, missing=0,
               connection=dict(successes=1, denominator=1, probability=1, interval95=[0.025, 1]),
               delivery=dict(successes=1, denominator=3, probability=0.333333333333),
               categories={'administrative-deadline': 1}, blocked_reasons=[])
    parsed = ReportHTML(report.render(report.inputs([bundle(tmp_path / 'b', rows=[row])])))
    cells = [(attrs.get('title'), text) for tag, attrs, text in parsed.cells if tag == 'td']
    assert ('1234.56789', '1,234.6') in cells
    assert ('12.345678', '12.35') in cells
    assert ('1234567', '1,234,567') in cells
    assert ('0', '0') in cells
    visible = ''.join(parsed.visible)
    for expected in ['1/1 (95%: 0.025–1)', 'p=0.333', 'administrative-deadline 1', '0–200', 'unavailable', '—']:
        assert expected in visible
    assert 'null (unavailable)' not in visible
    assert '{' not in ''.join(text for _, text in cells)
    assert '<pre>' not in report.render(report.inputs([tmp_path / 'b']))
    assert all('open' not in attrs for attrs in parsed.details)


def test_collection_has_one_overview_chart_and_results_table(tmp_path):
    row = dict(protocol='vara', pair='xara / kestrel', setting_hz=500, setting_identity='saved-speed',
               caller='B', direction='B->A', channel='awgn', snr_db=5,
               budget_goodput_bps=120.123456, interval95=[100, 140], n=1, requested=1, missing=0)
    one = bundle(tmp_path / 'collection' / 'one', rows=[row])
    two = bundle(tmp_path / 'collection' / 'two', rows=[row | dict(budget_goodput_bps=80.98765)])
    before = inventory(tmp_path / 'collection')
    text = report.render(report.inputs([one.parent]))
    parsed = ReportHTML(text)
    results = [table for table in parsed.tables if any(cell[2] == 'Budget (bit/s)' for cell in table)]
    assert len(results) == 1
    headers = [cell[2] for cell in results[0] if cell[0] == 'th']
    assert 'Run' in headers
    assert 'Protocol' not in headers
    for scope in ['protocol: vara', 'pair: xara / kestrel', 'direction: B-&gt;A', 'channel: awgn', 'Setting (Hz): 500', 'Setting / speed: saved-speed', 'caller: B']:
        assert scope in text
    assert [cell[2] for cell in results[0] if cell[1].get('title') == '1'] == ['1'] * 6
    assert text.count('class="goodput-dots"') == 1
    assert text.count('class="marker"') == 2
    assert text.count('class="errorbar"') == 2
    assert text.index('Collection overview') < text.index('Combined results') < text.index('class="run"')
    run_details = [attrs for attrs in parsed.details if attrs.get('class') == 'run']
    assert len(run_details) == 2 and all('open' not in attrs for attrs in run_details)
    assert inventory(one.parent) == before


def test_result_order_uses_saved_condition_fallbacks_and_numeric_settings():
    rows = [dict(protocol='vara', pair='xara / kestrel', condition=dict(setting=setting, channel='awgn',
            direction=direction, caller='B'), snr_db=snr) for setting, snr, direction in
            [(1000, 0, 'A->B'), (500, 10, 'A->B'), (500, 2, 'B->A'), (500, 2, 'A->B')]]
    ordered = [report.result_row(row) for row in sorted(rows, key=report.order)]
    assert [(r['setting_hz'], r['snr_db'], r['direction']) for r in ordered] == [
        (500, 2, 'A->B'), (500, 2, 'B->A'), (500, 10, 'A->B'), (1000, 0, 'A->B')]
    assert all(r['caller'] == 'B' and r['channel'] == 'awgn' for r in ordered)


def test_repeated_conditions_are_referenced_once_without_losing_evidence(tmp_path):
    repeated = {'entries': [dict(level=i, sha256=f'saved-hash-{i:04d}', valid=True) for i in range(150)]}
    row = dict(protocol='vara', pair='xara / kestrel', condition={'p4_cache': [repeated]}, budget_goodput_bps=1)
    p = bundle(tmp_path / 'b', rows=[row] * 20)
    text = report.render(report.inputs([p]))
    assert text.count('saved-hash-0149') == 1
    assert 'href="#evidence-' in text and 'Shared recorded evidence' in text
    assert len(text.encode()) < 100000
    assert 'Recorded settings</h3>' not in text


def test_chart_keeps_missing_values_separate_from_zero():
    rows = [dict(protocol='vara', pair='xara / kestrel', snr_db=i, budget_goodput_bps=value,
                 interval95=[0, 10] if value is not None else None) for i, value in enumerate([0, None, 5])]
    chart = report.charts(rows, [], False)
    assert chart.count('class="marker"') == 2
    assert chart.count('class="errorbar"') == 2
    assert 'Budget goodput (bit/s)' in chart and 'SNR (dB)' in chart
    assert 'no pooled estimates' in chart and 'class="legend"' in chart
    assert 'nan' not in chart and 'inf' not in chart


def test_saved_json_csv_cells_render_as_structured_text():
    table = report.field_table('Rows', [{'transfers_json': '{"status":"failed","useful_bits":0}',
                                      'propagation_conditions_json': '[broken'}],
                               ['transfers_json', 'propagation_conditions_json'], [], 'Saved fields.')
    visible = ''.join(ReportHTML(table).visible)
    assert 'status failed' in visible and 'useful_bits 0' in visible
    assert 'unreadable structured value' in visible
    assert '{' not in visible and '[broken' not in visible


def test_cpu_charts_use_saved_rates_and_separate_measures():
    rows = [dict(protocol='vara', pair='xara / kestrel', useful_bits=999999, cpu_seconds=2,
                 useful_bits_per_endpoint_cpu_second=17.123456789),
            dict(protocol='ardop', pair='ardopb / ardopcf', useful_bits_per_cpu_second=31),
            dict(protocol='vara', pair='missing / missing', useful_bits_per_endpoint_cpu_second=None)]
    chart = report.cpu_charts(rows, [], 'cpu-table')
    assert 'CPU efficiency — endpoint CPU' in chart and 'CPU efficiency — total CPU' in chart
    assert '17.123456789' in chart and '999999' not in chart
    assert chart.count('class="cpu-bar s0"') == 2
    assert 'unavailable' in chart and 'href="#cpu-table"' in chart
    assert 'missing / missing' in chart
    assert '<script' not in chart


def test_outcomes_preserve_saved_categories_and_independent_denominators():
    chart = report.outcome_chart([dict(categories={'delivered': 2, 'disconnect': 1},
                                      infrastructure_categories={'harness-error': 5},
                                      cleanup_categories={'unavailable': 1}),
                                  dict(categories={'other': 1}, infrastructure_categories={'ok': 1},
                                       cleanup_categories={'ok': 1})], [], 'outcome-table')
    assert 'delivered: 2/3' in chart and 'disconnect: 1/3' in chart
    assert 'harness-error: 5/5' in chart and 'unavailable: 1/1' in chart
    assert 'n=3' in chart and 'n=5' in chart and 'n=1' in chart
    assert 'width="264.67"' in chart
    assert 'Show textures' in chart and '<title>' in chart
    assert 'href="#outcome-table"' in chart
    assert '<script' not in chart


def test_goodput_panels_replicates_gaps_and_clipped_bounds():
    rows = [dict(protocol='vara', pair='xara / kestrel', channel='awgn', direction=d,
                 run=run, snr_db=snr, budget_goodput_bps=value, interval95=[0, 5513])
            for d in ['A->B', 'B->A'] for run in ['seed-a', 'seed-b']
            for snr, value in [(0, 5), (5, None), (10, 10), (15, 15)]]
    rows += [dict(rows[0], channel='identity', snr_db=None)]
    chart = report.charts(rows, [], True, 'goodput-table')
    assert chart.count('<figure>') == 2
    assert chart.count('class="marker"') == 13
    assert chart.count('class="trend') == 4
    assert 'class="interval-cap"' in chart and 'opacity="0.18"' in chart
    assert 'saved goodput 5' in chart and '5513' in chart and 'Smoke' in chart
    assert 'r="12"' in chart and 'class="s1"' in chart
    assert 'href="#goodput-table"' in chart


def test_scope_hoisting_short_names_and_combined_sort(tmp_path):
    rows = [dict(protocol='vara', pair='xara / kestrel', channel=channel, direction='A->B',
                 snr_db=snr, budget_goodput_bps=1) for channel, snr in [('z', 2), ('a', 10), ('a', 2)]]
    parent = tmp_path / 'collection'
    for date in ['20261215', '20261216']:
        bundle(parent / ('s000000000000000000000000'+date+'-snr0'), rows=rows)
    text = report.render(report.inputs([parent]))
    parsed = ReportHTML(text)
    results = parsed.tables[0]
    assert 'Protocol' not in [v for tag, attrs, v in results if tag == 'th']
    assert 'protocol: vara' in text and 'pair: xara / kestrel' in text
    assert 'title="s00000000000000000000000020261215-snr0"' in text
    assert '>20261215-snr0</td>' in text
    assert text.index('title="2">2</td>') < text.index('title="10">10</td>')
    assert 'prefers-color-scheme:dark' in text
    assert '(forced-colors:active)' in text and '@media print' in text
    assert '<script' not in text


def test_matrix_and_sweep_status_charts_have_table_views(tmp_path):
    text = report.render(report.inputs([matrix(tmp_path / 'matrix')]))
    assert 'Outcome breakdown' in text and 'fail: 1/2' in text
    assert 'no recorded result: 1/2' in text and 'href="#outcomes-1"' in text
    p = sweep(tmp_path / 'sweep')
    save(p, 'summary-0.json', dict(schema='hfinterop.summary/1'))
    (p / 'rows-0.csv').write_text('cell_id,attempt_id,a,b,protocol_outcome,infrastructure_status,cleanup_status\nc,,xara,kestrel,delivery,ok,ok\n')
    chart = report.render(report.inputs([p]))
    assert 'Protocol: delivery in all 1 rows.' in chart
    assert 'Infrastructure: ok in all 1 rows.' in chart
    assert 'Cleanup: ok in all 1 rows.' in chart
    assert 'href="#outcomes-1"' in chart
    assert 'unavailable' in report.outcome_chart([], [], 'empty', attempts=True)


def test_sweep_statistics_render_apart_from_the_accounting(tmp_path):
    p = sweep(tmp_path / 'sweep')
    fit = dict(status='separated', bracket_db=[5, 10], design_effect=1.5, command_line='never shown')
    save(p, 'summary-0.json', dict(schema='hfinterop.summary/1', valid=1, statistics=dict(
        scope='supplementary', thresholds=[fit], sequential=dict(streams={'d1': dict(verdict='conforms', n=4)}))))
    (p / 'rows-0.csv').write_text('cell_id,attempt_id,a,b,protocol_outcome,infrastructure_status,cleanup_status\nc,,xara,kestrel,delivery,ok,ok\n')
    text = report.render(report.inputs([p]))
    accounting, statistics = text.split('Supplementary statistics; no count or verdict depends on them')
    assert 'bracket_db' not in accounting and 'bracket_db' in statistics
    assert 'conforms' in statistics and 'd1' in statistics and 'never shown' not in text


@pytest.mark.parametrize('names, expected', [
    (['tp-pactor1', 'tp-pactor1-f3c1613'], ['pactor1', 'pactor1-f3c1613']),
    (['tp-pactor1', 'tp-pactor2'], ['pactor1', 'pactor2']),
    (['tp-1', 'tp-2'], ['tp-1', 'tp-2']),
    (['prefix_alpha_done', 'prefix_beta_done'], ['alpha', 'beta']),
    (['tp/pactor1.end', 'tp/pactor2.end'], ['pactor1', 'pactor2']),
    (['prefix1tail', 'prefix2tail'], ['prefix1tail', 'prefix2tail']),
])
def test_short_labels_trim_only_separator_boundaries(names, expected):
    assert list(report.short_labels(names).values()) == expected


def test_sparse_snr_uses_one_dot_plot_and_preserves_rows():
    rows = [dict(protocol=protocol, pair='xara / kestrel', channel=channel, direction='A->B',
                 setting_hz=500, run=run, snr_db=snr, budget_goodput_bps=value, interval95=[-10, 5513])
            for protocol in ['vara', 'ardop'] for channel in ['awgn', 'identity']
            for run, snr, value in [('seed-a', 0, 0), ('seed-b', 5, None), ('seed-c', 5, 5)]]
    chart = report.charts(rows, [], True, 'saved-results')
    assert chart.count('class="goodput-dots"') == 1
    assert chart.count('class="marker"') == 8
    assert chart.count('class="errorbar"') == 8
    assert chart.count('>unavailable</text>') == 4
    assert 'class="trend' not in chart and 'SNR (dB)' not in chart
    assert '5513' in chart and 'opacity="0.18"' in chart
    assert chart.index('ardop') < chart.index('vara')
    assert 'seed-a' in chart and 'seed-b' in chart and 'seed-c' in chart
    assert 'href="#saved-results"' in chart and 'Smoke' in chart


def test_overview_and_single_run_chart_order_and_outcome_links(tmp_path):
    row = dict(protocol='vara', pair='xara / kestrel', channel='awgn', snr_db=0,
               budget_goodput_bps=12, interval95=[10, 14], useful_bits_per_endpoint_cpu_second=17,
               categories={'delivered': 2, 'disconnect': 1}, infrastructure_categories={'harness-error': 5},
               cleanup_categories={'unavailable': 1})
    parent = tmp_path / 'collection'
    one = bundle(parent / 'tp-pactor1', rows=[row])
    bundle(parent / 'tp-pactor1-f3c1613', rows=[row])
    text = report.render(report.inputs([parent]))
    overview = text[text.index('<section id="overview">'):text.index('<details class="run"')]
    assert overview.index('class="goodput-dots"') < overview.index('Outcome breakdown') < overview.index('CPU efficiency') < overview.index('Combined results</h3>')
    assert text.count('class="outcome-chart"') == 1
    assert overview.count('class="outcome-row"') == 2
    assert '>pactor1</span></a>' in overview and '>pactor1-f3c1613</span></a>' in overview
    assert 'Row 1 · protocol' not in overview
    assert 'href="#outcomes-1"' in overview and 'href="#outcomes-2"' in overview
    assert 'delivered: 2/3' in overview and 'Infrastructure: harness-error in all 2 rows.' in overview
    single = report.render(report.inputs([one]))
    assert single.index('class="goodput-dots"') < single.index('Outcome breakdown') < single.index('CPU efficiency') < single.index('Results</h3>')
    assert '<details class="outcome-chart"' not in single


def test_outcome_grid_matches_dot_labels_and_order():
    rows = [dict(run=run, run_full='tp-' + run, protocol=protocol, pair='shrike / shrike',
                 channel=channel, snr_db=snr, direction='A->B', setting_hz=500,
                 budget_goodput_bps=12, categories={'delivered': 2, 'timeout': 1},
                 infrastructure_categories={'ok': 1}, cleanup_categories={'ok': 2})
            for run, protocol, channel, snr in [('vara-seed', 'vara', 'awgn', 5),
                                              ('ardop-seed', 'ardop', 'identity', None),
                                              ('vara-seed', 'vara', 'awgn', 0)]]
    dots = report.charts(rows, [], False)
    outcomes = report.outcome_chart(rows, [], 'saved')
    import re
    dot_labels = re.findall(r'<div class="dot-row">(<span title=".*?</span>)', dots)
    outcome_labels = re.findall(r'<div class="outcome-row">(<span title=".*?</span>)', outcomes)
    assert dot_labels == outcome_labels and len(dot_labels) == 3
    assert 'shrike / shrike' not in ''.join(re.findall(r'>([^<]*)</span>', ''.join(dot_labels)))
    assert 'tp-ardop-seed' in dot_labels[0] and '>ardop-seed · identity · clean</span>' in dot_labels[0]
    assert '>vara-seed · awgn · 0 dB</span>' in dot_labels[1]
    assert 'pair: shrike / shrike' in dots and 'pair: shrike / shrike' in outcomes
    assert 'Infrastructure: ok in all 3 rows.' in outcomes
    assert 'Cleanup: ok in all 3 rows.' in outcomes
    assert '--measures:1' in outcomes and '<span>Protocol</span>' in outcomes
    assert outcomes.count('class="outcome-cell"') == 3


def test_all_uniform_outcomes_are_sentences_even_with_different_counts():
    rows = [dict(categories={'delivered': n, 'timeout': 0}, infrastructure_categories={'ok': n},
                 cleanup_categories={'ok': n}) for n in [1, 5, 8]]
    chart = report.outcome_chart(rows, [], 'saved')
    assert 'Protocol: delivered in all 3 rows.' in chart
    assert 'Infrastructure: ok in all 3 rows.' in chart
    assert 'Cleanup: ok in all 3 rows.' in chart
    assert '<svg' not in chart and 'outcome-grid' not in chart and 'Show textures' not in chart
    assert 'href="#saved"' in chart


@pytest.mark.parametrize('missing', [None, {}, {'ok': 0}, {'ok': -1}])
def test_missing_empty_or_invalid_outcomes_prevent_uniform_collapse(missing):
    rows = [dict(categories={'ok': 1}), dict(categories=missing)]
    chart = report.outcome_chart(rows, [], 'saved')
    assert 'Protocol: ok in all' not in chart
    assert chart.count('class="outcome-row"') == 2
    assert 'n=1' in chart
    assert ('n=0' if missing == {'ok': 0} else 'unavailable') in chart


def test_three_measure_grid_keeps_independent_counts_and_escapes_identity():
    rows = [dict(run='<unsafe>', channel='awgn', snr_db=snr, categories={'delivered': 2, 'timeout': 1},
                 infrastructure_categories=infra, cleanup_categories=cleanup)
            for snr, infra, cleanup in [(0, {'ok': 5}, {'ok': 1}),
                                        (5, {'harness-error': 2}, {'timeout': 4})]]
    chart = report.outcome_chart(rows, [], 'saved')
    assert '--measures:3' in chart and chart.count('class="outcome-cell"') == 6
    assert '<span>Protocol</span><span>Infrastructure</span><span>Cleanup</span>' in chart
    assert all(f'n={n}' in chart for n in [1, 2, 3, 4, 5])
    assert '<unsafe>' not in chart and '&lt;unsafe&gt;' in chart
    assert '<script' not in chart


def test_protocol_is_suppressed_only_when_run_names_it():
    _, labels = report.chart_labels([dict(run='vara-seed', protocol='vara'),
                                     dict(run='invariable', protocol='vara'),
                                     dict(run='seed', protocol='ardop')], [])
    assert '>vara-seed</span>' in labels[0]
    assert '>invariable · vara</span>' in labels[1]
    assert '>seed · ardop</span>' in labels[2]


def test_large_snr_outcome_grid_preserves_runs_counts_missing_and_order():
    rows = [dict(run=run, run_full='full-' + run, protocol='vara', pair='xara / kestrel',
                 channel=channel, direction=direction, snr_db=snr,
                 categories={'delivered': 1} if snr == 10 else {'timeout': 1},
                 infrastructure_categories={'ok': 1}, cleanup_categories={'ok': 1})
            for channel in ['awgn', 'identity'] for direction in ['A->B', 'B->A']
            for snr in [10, 0, 5, None] for run in ['seed-a', 'seed-b']]
    rows[0]['categories'] = {'delivered': 2, 'odd<category>': 1}
    rows[1]['categories'] = None
    chart = report.outcome_chart(rows, [], 'saved')
    assert 'class="snr-outcomes"' in chart and 'class="outcome-row"' not in chart
    assert chart.count('<th scope="row">') == 4
    assert chart.index('>0 dB</th>') < chart.index('>5 dB</th>') < chart.index('>10 dB</th>') < chart.index('>Clean</th>')
    assert chart.count('class="run-square"') == 32
    assert 'delivered: 2; odd&lt;category&gt;: 1; n=3' in chart
    assert 'width="48"' in chart and 'unavailable' in chart
    assert 'class="neutral"' in chart and '∅' in chart
    assert 'Unavailable outcomes (1)' in chart
    assert 'full-seed' not in chart and 'seed-a' in chart
    assert 'Infrastructure: ok in all 32 rows.' in chart
    assert '<h4>Infrastructure</h4>' not in chart
    assert 'delivered (8)' in chart and 'timeout (24)' in chart
    assert 'pair: xara / kestrel' in chart and 'href="#saved"' in chart
    assert '<script' not in chart


def test_snr_grid_marks_absent_run_and_keeps_multiple_measures_separate():
    rows = [dict(run=run, channel=channel, direction='A->B', snr_db=snr,
                 categories={'delivered' if snr else 'timeout': 1},
                 infrastructure_categories={'ok' if snr else 'error': 5})
            for channel in ['awgn', 'fading', 'flutter', 'poor'] for snr in [0, 5, 10, 15]
            for run in ['a', 'b']]
    planned = [dict(r) for r in rows]
    rows.pop(0)
    chart = report.outcome_chart(rows, [], 'saved', planned=planned)
    assert chart.count('class="snr-outcomes"') == 3  # missing cleanup remains explicit
    assert 'a · awgn · A-&gt;B · 0; no recorded result; n=0' in chart
    assert 'error: 5; n=5' in chart
    assert chart.count('class="run-square"') == 96


def test_cpu_labels_share_dot_hoisting_and_short_tooltips():
    rows = [dict(run=run, run_full='full-' + run, protocol=protocol, pair='same / same',
                 channel='awgn', snr_db=0, direction='A->B',
                 useful_bits_per_endpoint_cpu_second=10)
            for run, protocol in [('vara-seed', 'vara'), ('ardop-seed', 'ardop')]]
    chart = report.cpu_charts(rows, [], 'cpu')
    parsed = ReportHTML(chart)
    import re
    visible = ''.join(ReportHTML(re.sub(r'<title>.*?</title>', '', chart)).visible)
    assert 'pair: same / same' in visible
    assert 'vara-seed · vara' not in visible and 'ardop-seed · ardop' not in visible
    assert 'full-vara-seed' not in visible
    assert '<title>vara-seed · vara' in chart
    assert 'title="full-vara-seed' in chart


def test_generated_zero_padded_seed_labels_shorten_across_snr():
    names = ['s000000000000000000000000' + date + '-snr' + snr
             for date in ['20261215', '20261216'] for snr in ['0', '10']]
    assert list(report.short_labels(names).values()) == ['20261215-snr0', '20261215-snr10', '20261216-snr0', '20261216-snr10']


def test_snr_grid_matches_goodput_panel_order_and_threshold():
    rows = [dict(run=run, protocol=protocol, channel=channel, snr_db=snr,
                 direction='A->B', budget_goodput_bps=1, categories={'timeout' if snr else 'delivered': 1},
                 infrastructure_categories={'ok': 1}, cleanup_categories={'ok': 1})
            for protocol, channel in [('vara', 'z-channel'), ('ardop', 'a-channel')]
            for snr in [0, 5, 10, 15] for run in ['a', 'b', 'c', 'd']]
    chart = report.outcome_chart(rows, [], 'saved')
    goodput = report.charts(rows, [], False)
    assert goodput.index('z-channel') < goodput.index('a-channel')
    assert chart.index('>vara · z-channel</span>') < chart.index('>ardop · a-channel</span>')
    assert 'class="snr-outcomes"' not in report.outcome_chart(rows[:24], [], 'saved')
    flat = [dict(r, snr_db=0) for r in rows]
    assert 'class="snr-outcomes"' not in report.outcome_chart(flat, [], 'saved')


@pytest.mark.parametrize('path', ['/home/alice/private/source.c', r'\\server\private\source.c', r'C:\private\source.c'])
@pytest.mark.parametrize('wrapper', ['<{}>', '"{}"', "'{}'", '({})', 'path={}'])
def test_review_paths_redacted_at_text_boundaries(tmp_path, path, wrapper):
    p = bundle(tmp_path / 'paths', rows=[dict(status='cannot open ' + wrapper.format(path), blocked_reasons=[path])])
    text = report.render(report.inputs([p]))
    assert path not in text and 'source.c' not in text
    assert '[absolute path]' in text
    assert report.neutral('<' + str(p / 'local/file.c') + '>', [p]) == '<local/file.c>'
    assert report.neutral('hfinterop.summary/1 cache/key.json 1/2', [p]) == 'hfinterop.summary/1 cache/key.json 1/2'


@pytest.mark.parametrize('with_plan', [False, True])
def test_review_grid_holes_are_blank_and_planned_missing_is_marked(tmp_path, with_plan):
    rows = [dict(protocol='vara', pair='xara / kestrel', channel='awgn' if snr < 13 else 'fading',
                 direction='A->B', snr_db=snr, categories={'delivered' if snr % 2 else 'timeout': 1},
                 infrastructure_categories={'ok': 1}, cleanup_categories={'ok': 1}) for snr in range(26)]
    p = bundle(tmp_path / 'grid', rows=rows)
    if with_plan:
        save(p, 'throughput-plan.json', dict(schema='hfinterop.throughput-plan/1', runs=[], counts={}, cells=[{k:v for k,v in r.items() if k in report.RESULT_ID} for r in rows]))
    text = report.render(report.inputs([p]))
    assert text.count('class="run-square"') == 26
    assert 'no recorded result (' not in text
    assert text.count('<td></td>') == 26
    if with_plan:
        rows.pop(0)
        save(p, 'report-000000/throughput.json', dict(schema='hfinterop.throughput-report/1', table=rows))
        text = report.render(report.inputs([p]))
        assert text.count('class="run-square"') == 78
        assert 'no recorded result (1)' in text
        assert 'Infrastructure: ok in all' not in text


def test_review_matrix_case_identity_in_table_and_details(tmp_path):
    p = tmp_path / 'matrix'
    base = dict(a='kestrel', b='kestrel', kind='positive', component='all', bw=500, caller='a',
                left=dict(data='key-A', control='key-A', family='none', donor='key-B'),
                right=dict(data='key-A', control='key-A', family='none', donor='key-B'))
    cases = [dict(base, modulation='FSK', level=1), dict(base, modulation='PSK', level=2)]
    save(p, 'plan.json', cases)
    save(p, 'result.json', dict(schema='hfinterop.matrix/1', analyzers={}, cells=[dict(cell=f'cell-{i:05d}', status=status) for i,status in enumerate(['pass', 'fail'])]))
    text = report.render(report.inputs([p]))
    table = text[text.index('<h3 id="outcomes-1">Cases'):text.index('Cell evidence')]
    details = text[text.index('Cell evidence'):]
    for part in (table, details):
        assert all(value in part for value in ('FSK', 'PSK', 'key-A', 'key-B', 'family', 'control', 'data'))
    assert '<th scope="col">Level</th>' in table
    assert '<td title="1">1</td>' in table and '<td title="2">2</td>' in table


@pytest.mark.parametrize('suffix', ['', '-long-digest'])
def test_review_comparison_references_resolve_to_displayed_rows(tmp_path, suffix):
    rows = [dict(group_id=group, protocol='vara', pair=pair, budget_goodput_bps=rate,
                 setting_hz=500, channel='awgn', direction='A->B', snr_db=10)
            for group,pair,rate in [('group-A' + suffix, 'xara / kestrel', 10), ('group-B' + suffix, 'kestrel / kestrel', 20)]]
    p = bundle(tmp_path / 'comparisons', rows=rows)
    saved = json.loads((p / 'report-000000/throughput.json').read_text())
    saved.update(paired_differences=[dict(baseline=rows[0]['group_id'], comparison=rows[1]['group_id'], mean_bps=10)],
                 incompatible_comparisons=[dict(baseline=rows[0]['group_id'], comparison=rows[1]['group_id'], mismatches=['setting'])])
    save(p, 'report-000000/throughput.json', saved)
    text = report.render(report.inputs([p]))
    assert '<th scope="col">Group id</th>' in text
    for row in rows:
        short = row['group_id'][:12] + ('…' if suffix else '')
        assert f'<td title="{row["group_id"]}">{short}</td>' in text
        assert text.count(report.esc(report.row_label(row), []) + ' [' + row['group_id'] + ']') == 2


def test_plan_cells_from_child_store_and_snapshot_keep_clean_and_direction_identity(tmp_path):
    rows = [dict(protocol='vara', pair='xara / kestrel', setting_hz=500, setting_identity='fixed',
                 channel='awgn/1', direction='A->B', caller='A', snr_db=snr,
                 categories={'delivery' if snr % 2 else 'timeout': 1},
                 infrastructure_categories={'ok': 1}, cleanup_categories={'ok': 1}) for snr in range(26)]
    p = bundle(tmp_path / 'plan', rows=rows[1:])
    cells = [dict(protocol='vara', a='xara', b='kestrel', bandwidth_hz=500, caller='A',
                  channel=dict(model='awgn/1', noise_enabled=True, snr_db=snr),
                  resolved=dict(directions=['A->B'])) for snr in range(26)]
    cells.append(dict(cells[0], channel=dict(model='identity/1', noise_enabled=False, snr_db=20)))
    save(p, 'throughput-plan.json', dict(schema='hfinterop.throughput-plan/1', counts={}, runs=[dict(path='store')]))
    save(p, 'store/plan.json', dict(schema='hfinterop.expanded-sweep/1', cells=cells))
    for source in (p, p / 'report-000000'):
        runs = report.inputs([source])
        assert len(runs[0].data['inventory']) == 27
        chart_rows = report.outcome_rows(rows[1:], runs[0].data['inventory'])
        missing = [row for row in chart_rows if row.get('_planned_missing')]
        assert len(missing) == 2
        assert missing[0]['snr_db'] == 0 and missing[0]['setting_identity'] == 'fixed'
        assert missing[1]['channel'] == 'identity' and missing[1]['snr_db'] is None
        text = report.render(runs)
        assert text.count('class="run-square"') == 81
        assert 'no recorded result (2)' in text


def summary_row(option='ardopcf', snr=10, rate=100, interval=None, **changes):
    """A complete saved comparison contract, with no synthetic statistics."""
    condition = dict(protocol='ardop', endpoint_a=option, endpoint_b=option,
                     setting=500, setting_identity='fixed', series='self-pair',
                     caller='A', direction='A->B', occupied_class_hz=500,
                     workload=dict(profile='characterization', observation_seconds=120),
                     channel=dict(model='awgn/1', noise_enabled=True, snr_db=snr,
                                  schema='hfinterop.channel/1', snr_reference_hz=2500),
                     reverse_channel=None, surfaces=['native', 'native'], native_controls={},
                     control_semantics=[], calibration_policy='fixed', filter={}, clock='samples',
                     timing={}, payload_sha256={'A': ['saved']}, observation_samples=5760000)
    row = dict(protocol='ardop', pair=f'{option} / {option}', setting_hz=500,
               channel='awgn', snr_db=snr, caller='A', direction='A->B',
               occupied_class_hz=500, occupied_bandwidth_hz=400,
               endpoint_occupied_bandwidth_hz=[400, 400], bandwidth_basis='fixtures/1',
               occupied_bandwidth_with_margin_hz=402, n=30, requested=30, missing=0,
               status='objective met', objective_met=True, blocked_reasons=[],
               budget_goodput_bps=rate, interval95=interval or [rate-5, rate+5],
               group_id=f'{option}-{snr}', condition=condition)
    return row | changes


def summary_fixture(tmp_path, rows, *, smoke=False, pairs=(), incompatible=()):
    p = bundle(tmp_path / 'summary', rows=rows)
    save(p, 'throughput-plan.json', dict(schema='hfinterop.throughput-plan/1', runs=[], counts={}, smoke=smoke))
    save(p, 'report-000000/throughput.json', dict(schema='hfinterop.throughput-report/1', table=rows,
                                               paired_differences=list(pairs), incompatible_comparisons=list(incompatible)))
    return report.inputs([p])


def test_summary_taxonomy_exact_partition_and_controls():
    all_cells = set().union(*report.CONDITION_CELLS)
    assert len(all_cells) == sum(map(len, report.CONDITION_CELLS)) == 42
    assert list(map(len, report.CONDITION_CELLS)) == [6, 2, 2, 7, 18, 3, 4]
    for ci, cells in enumerate(report.CONDITION_CELLS):
        for model, snr in cells:
            r = summary_row(snr=snr)
            r['condition']['channel']['model'] = model + '/1'
            assert report.summary_class(r) == ci
    for model in ('identity/1', 'awgn/1'):
        r = summary_row(snr=30)
        r['condition']['channel'].update(model=model, noise_enabled=False)
        assert report.summary_class(r) is None
    for change in ({'schema': 'hfinterop.channel/2'}, {'offset_hz': 2},
                   {'drift_hz_per_s': 1}, {'blackouts': [1]}, {'snr_reference_hz': 3000}):
        r = summary_row()
        r['condition']['channel'].update(change)
        assert report.summary_class(r) is None


def test_summary_separated_overlap_missing_and_different_winners(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    runs = summary_fixture(tmp_path, rows)
    rr = report.summary_rows(runs)
    d = report.summary_decision(rr, 1, 500, 'Bulk transfer')
    assert d['text'] == 'leader ARDOP / ardopcf' and d['code'] == 'D' and d['coverage'] == '2 of 2 class cells admitted'
    assert report.summary_decision(rr, 0, 500, 'Bulk transfer')['text'] == 'not measured'
    rr[0]['interval95'] = [0, 150]
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'no clear difference'
    rr = report.summary_rows(runs)
    rr = [r for r in rr if r['snr_db'] == 10]
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['code'] == 'R'
    rr = report.summary_rows(runs)
    rr = [r for r in rr if not (r['pair'].startswith('besra') and r['snr_db'] == 15)]
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['code'] == 'B'
    rr = report.summary_rows(runs)
    for r in rr:
        if r['snr_db'] == 15:
            r['interval95'] = [0, 5] if r['pair'].startswith('ardopcf') else [80, 90]
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'no clear difference'


@pytest.mark.parametrize('change', [dict(n=1), dict(missing=1), dict(infrastructure_categories={'adapter-crash': 1}),
                                   dict(status='insufficient evidence'), dict(blocked_reasons=['admission']),
                                   dict(occupied_bandwidth_hz=None), dict(endpoint_occupied_bandwidth_hz=None),
                                   dict(bandwidth_basis=None), dict(interval95=None)])
def test_summary_no_leader_on_nonadmitted_rows(tmp_path, change):
    rows = [summary_row(o, s, v, **change) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'no clear difference'
    assert 'diagnostic:' in report.render_summary(summary_fixture(tmp_path, rows))


def test_summary_smoke_singleton_incompatible_and_contracts(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    runs = summary_fixture(tmp_path, rows, smoke=True)
    d = report.summary_decision(report.summary_rows(runs), 1, 500, 'Bulk transfer')
    assert d['code'] == 'S' and d['text'] == 'no clear difference'
    runs = summary_fixture(tmp_path, rows[:1])
    assert report.summary_decision(report.summary_rows(runs), 1, 500, 'Bulk transfer')['text'] == 'ARDOP / ardopcf only admitted option'
    runs = summary_fixture(tmp_path, rows, incompatible=[dict(baseline='ardopcf-10', comparison='besra-10', mismatches=['surfaces'])])
    assert report.summary_decision(report.summary_rows(runs), 1, 500, 'Bulk transfer')['text'] == 'no clear difference'
    rows[-1]['condition']['surfaces'] = ['JHOST4', 'JHOST4']
    assert report.summary_decision(report.summary_rows(summary_fixture(tmp_path, rows)), 1, 500, 'Bulk transfer')['text'] == 'no clear difference'


@pytest.mark.parametrize('reverse', [False, True])
def test_summary_paired_sign_and_saved_gates(tmp_path, reverse):
    rows = [summary_row(o, s, v, interval95=[0, 200]) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    pairs = [dict(baseline=f'{"ardopcf" if reverse else "besra"}-{s}',
                  comparison=f'{"besra" if reverse else "ardopcf"}-{s}',
                  interval95=[-60, -40] if reverse else [40, 60],
                  status='objective met', objective_met=True, n=30, requested=30, missing_pairs=0, blocked_reasons=[])
             for s in (10, 15)]
    rr = report.summary_rows(summary_fixture(tmp_path, rows, pairs=pairs))
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'leader ARDOP / ardopcf'
    pairs[0]['interval95'] = [-1, 1]
    rr = report.summary_rows(summary_fixture(tmp_path, rows, pairs=pairs))
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'no clear difference'
    pairs[0]['interval95'] = [-60, -40] if reverse else [40, 60]
    pairs[0]['blocked_reasons'] = ['missing admissible pairs']
    rr = report.summary_rows(summary_fixture(tmp_path, rows, pairs=pairs))
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'no clear difference'


def test_summary_leading_set(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 100), ('m0lte', 10)]]
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    d = report.summary_decision(rr, 1, 500, 'Bulk transfer')
    assert d['text'] == 'leading set ARDOP / ardopcf, ARDOP / besra' and 'within set unresolved' in d['reason']


def test_summary_finite_delivery_connection_and_latency_gate(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    assert 'finite-message delivery unavailable' in report.summary_decision(rr, 1, 500, 'Must get through')['reason']
    for r in rows:
        r['condition']['workload']['profile'] = 'finite-message/1'
        r['delivery'] = dict(probability=.9, successes=27, denominator=30, interval95=[.85, .95] if r['pair'].startswith('ardopcf') else [.2, .3])
        r['connection'] = dict(probability=1, successes=30, denominator=30, interval95=[1, 1])
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    assert report.summary_decision(rr, 1, 500, 'Must get through')['text'] == 'leader ARDOP / ardopcf'
    rows[0]['connection']['interval95'] = [.8, 1]
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    assert report.summary_decision(rr, 1, 500, 'Must get through')['text'] == 'no clear difference'
    assert report.summary_decision(rr, 1, 500, 'Short messages / keyboard')['code'] == 'B'


def test_summary_html_safety_values_all_cells_inventory_and_atomic_output(tmp_path):
    rows = [summary_row(snr=s, rate=0, interval95=[0, 12345.6789],
                        blocked_reasons=['<script> /home/private/secret.c']) for s in (10, 15)]
    runs = summary_fixture(tmp_path, rows)
    before = {p: p.read_bytes() for p in runs[0].root.rglob('*') if p.is_file()}
    text = report.render_summary(runs)
    assert '<script' not in text and 'secret.c' not in text and 'blocked_reasons' not in text
    assert '12345.6789' in text and 'results-1-row-1' in text and 'results-1-row-2' in text
    assert text.count('Not measured in this run:') == 1
    absent = text.split('Not measured in this run:')[1].split('</p>')[0]
    assert 'ardopcf' not in absent and absent.index('ardopb') < absent.index('besra') < absent.index('m0lte')
    assert '≤200 Hz' in text and '≤1000 Hz' in text and '≤3000 Hz' in text
    assert text.count('<circle class="summary-mark"') == 0
    assert 'interval unavailable' in text and 'finite-message delivery unavailable' in text
    import re
    ids = re.findall(r' id="([^"]+)"', text)
    targets = re.findall(r' href="#([^"]+)"', text)
    assert len(ids) == len(set(ids))
    assert set(targets) <= set(ids)
    out = tmp_path / 'summary.html'
    report.write_report(out, runs, summary=True)
    assert out.read_text() == text
    assert report.main(['--summary', str(runs[0].root), '--out', str(out), '--force']) == 0
    with pytest.raises(report.Invalid, match='inside an input'):
        report.write_report(runs[0].root / 'out.html', runs, summary=True)
    assert before == {p: p.read_bytes() for p in runs[0].root.rglob('*') if p.is_file()}


def test_summary_never_pools_files_or_ignores_caller_holes(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    runs = summary_fixture(tmp_path, rows)
    extra = summary_row('ardopcf', 10, 100)
    extra['caller'] = 'B'
    extra['condition']['caller'] = 'B'
    runs = summary_fixture(tmp_path, rows + [extra])
    d = report.summary_decision(report.summary_rows(runs), 1, 500, 'Bulk transfer')
    assert d['code'] == 'B' and 'coverage' in d['reason']
    for row in rows:
        row.update(n=1, requested=1)
    runs = summary_fixture(tmp_path, rows)
    other = bundle(tmp_path / 'other', rows=rows)
    runs += report.inputs([other])
    rr = report.summary_rows(runs)
    assert len(rr) == 8 and all(r['n'] == 1 for r in rr)
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'no clear difference'


def test_summary_incomplete_input_blocks_projection_and_descriptive_saved_timestamps(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    runs = summary_fixture(tmp_path, rows)
    run = runs[0]
    obs = dict(cell_id='timestamp', connect_latency_samples=96000,
               transfers=[dict(offered_sample=48000, first_delivery_sample=72000, time_to_deliver_samples=144000)])
    (run.root / 'report-000000/observations.jsonl').write_text(json.dumps(obs) + '\n')
    text = report.render_summary(report.inputs([run.root]))
    assert 'timestamp' not in text and 'first_byte_seconds' not in text
    assert 'report.html#results-1-row-' in text and '<details' not in text
    incomplete = bundle(tmp_path / 'incomplete')
    runs += report.inputs([incomplete])
    assert report.summary_decision(report.summary_rows(runs), 1, 500, 'Bulk transfer')['code'] == 'D'
    assert all(not r['_snapshot_incomplete'] for r in report.summary_rows(runs))
    text = report.render_summary(runs)
    assert 'Partial / input warnings' in text and 'plan-only' in text


def test_summary_snapshot_warnings_are_scoped_to_their_run(tmp_path):
    complete = summary_fixture(tmp_path / 'complete', [summary_row()])[0]
    broken = summary_fixture(tmp_path / 'broken', [summary_row('besra')])[0]
    (broken.root / 'report-000000/observations.jsonl').write_text('{torn')
    runs = report.inputs([complete.root, broken.root])
    rows = report.summary_rows(runs)
    assert {r['_run']: report.summary_gate(r)[0] for r in rows} == {1: 'U', 2: 'B'}
    assert not runs[0].warnings and runs[1].warnings


def test_summary_chart_covers_every_supplied_class_cell_and_exact_row_links(tmp_path):
    rows = []
    for cells in report.CONDITION_CELLS:
        for model, snr in sorted(cells):
            r = summary_row(snr=snr)
            r['channel'] = model
            r['condition']['channel']['model'] = model + '/1'
            rows.append(r)
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    chart = report.summary_graphic(rr, [], 'goodput')
    assert chart.count('<circle class="summary-mark"') == 42
    for r in rr:
        assert f'href="report.html#{r["_evidence"]}"' in chart
    for name in report.CONDITION_CLASSES:
        assert report.esc(name, []) in chart


@pytest.mark.parametrize('paired', [False, True])
def test_summary_precision_shortfall_preserves_separated_evidence(tmp_path, paired):
    rows = [summary_row(o, s, v, status='insufficient evidence', objective_met=False,
                        blocked_reasons=['goodput precision objective not met', 'probability precision objective not met'],
                        interval95=[0, 200] if paired else [v-5, v+5])
            for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    pairs = [dict(baseline=f'besra-{s}', comparison=f'ardopcf-{s}', n=30, missing_pairs=0,
                  status='insufficient evidence', objective_met=False, interval95=[40, 60],
                  blocked_reasons=['paired precision objective not met']) for s in (10, 15)] if paired else []
    runs = summary_fixture(tmp_path, rows, pairs=pairs)
    rr = report.summary_rows(runs)
    assert report.summary_decision(rr, 1, 500, 'Bulk transfer')['text'] == 'leader ARDOP / ardopcf'
    text = report.render_summary(runs)
    assert 'Precision target unmet in 4 stochastic rows' in text
    assert 'Observed advantage: 50 bit/s over the other admitted options.' in text
    assert '<h1>Summary by purpose and condition</h1>' in text
    assert 'diagnostic:' not in text
    rows[0]['blocked_reasons'].append('infrastructure_status=invalid-channel')
    assert report.summary_decision(report.summary_rows(summary_fixture(tmp_path, rows, pairs=pairs)), 1, 500, 'Bulk transfer')['code'] != 'D'


def test_summary_partial_singleton_does_not_claim_complete_coverage(tmp_path):
    rows = [summary_row(snr=10), summary_row(snr=15, blocked_reasons=['infrastructure_status=invalid-channel'])]
    rr = report.summary_rows(summary_fixture(tmp_path, rows))
    decision = report.summary_decision(rr, 1, 500, 'Bulk transfer')
    assert decision['coverage'] == '1 of 2 class cells admitted'
    assert decision['code'] == 'R' and 'partial class coverage' in decision['reason']
    assert 'Partial coverage; no class recommendation.' in report.render_summary(summary_fixture(tmp_path, rows))


def test_summary_exclusion_counts_union_and_protocol_failures(tmp_path):
    rows = [summary_row(snr=10, requested=5)]
    runs = summary_fixture(tmp_path, rows)
    template = dict(condition=rows[0]['condition'], protocol='ardop', setting_identity='fixed',
                    infrastructure_status='ok', cleanup_status='ok', valid_protocol_observation=True,
                    requested_level_eligible=True)
    observations = [template | change for change in (
        dict(infrastructure_status='invalid-channel', valid_protocol_observation=False),
        dict(infrastructure_status='adapter-crash', cleanup_status='teardown-failure'),
        dict(infrastructure_status='teardown-failure', cleanup_status='teardown-failure'),
        dict(requested_level_eligible=False),
        dict(protocol_outcome='connection-failure'))]
    runs[0].data['observations'] = observations
    count = report.summary_exclusions(runs)[(report.summary_option(report.summary_rows(runs)[0]), 1)]
    assert count == dict(sessions=5, invalid=1, crash=1, teardown=2, other=1)
    assert 'Causes may overlap' in report.render_summary(runs)
    assert 'Controls excluded' in report.render_summary(runs)


@pytest.mark.parametrize('collection', [False, True])
def test_summary_links_resolve_to_exact_full_report_rows(tmp_path, collection):
    rows = [summary_row('besra', 15, 50), summary_row('ardopcf', 10, 100)]
    runs = summary_fixture(tmp_path, rows)
    if collection:
        runs += summary_fixture(tmp_path / 'second', list(reversed(rows)))
    full = report.render(runs)
    summary = report.render_summary(runs, 'evidence & results.html')
    import re
    ids = re.findall(r' id="([^"]+)"', full)
    assert len(ids) == len(set(ids))
    targets = re.findall(r'href="evidence%20%26%20results.html#([^"]+)"', summary)
    assert targets and set(targets) <= set(ids)
    for row in report.summary_rows(runs):
        contents = full.split(f'id="{row["_evidence"]}"')[1].split('</tr>')[0]
        assert row['group_id'] in contents
    assert '<details' not in summary and '<pre' not in summary
    assert '&#x27;text&#x27;' not in summary and 'K1' not in summary


@pytest.mark.parametrize('filename', ['https://example.com/a', '../full.html', '/tmp/full.html', 'javascript:alert(1)', 'a\\b.html'])
def test_summary_full_report_rejects_non_sibling_links(tmp_path, filename):
    with pytest.raises(report.Invalid, match='relative sibling'):
        report.render_summary(summary_fixture(tmp_path, [summary_row()]), filename)


def test_summary_default_and_explicit_sibling_links(tmp_path):
    runs = summary_fixture(tmp_path, [summary_row()])
    out = tmp_path / 'summary-campaign.html'
    report.write_report(out, runs, summary=True)
    assert 'href="report-campaign.html' in out.read_text()
    assert report.main([str(runs[0].root), '--summary', '--out', str(out), '--force', '--full-report', 'full.html']) == 0
    assert 'href="full.html' in out.read_text()
    with pytest.raises(report.Invalid, match='differ'):
        report.write_report(out, runs, force=True, summary=True, full_report=out.name)


def test_summary_size_independent_of_observation_evidence_volume(tmp_path):
    rows = [summary_row()]
    runs = summary_fixture(tmp_path, rows)
    run = runs[0]
    obs = dict(protocol='ardop', condition=rows[0]['condition'], infrastructure_status='ok',
               cleanup_status='ok', valid_protocol_observation=True, source_receipts=[dict(evidence='x' * 100000)])
    run.data['observations'] = [obs] * 2772
    text = report.render_summary(runs)
    assert len(text.encode()) < 100000
    assert 'xxxx' not in text and '<pre' not in text and '<details' not in text


def test_summary_taxonomy_leaves_out_faulted_and_paced_rows(monkeypatch):
    import sweep_backends
    from interop_sweep import expand
    from throughput_plan import build_plans
    from throughput_report import summarize
    dropout = [dict(kind='dropout', seam='rx-a', at_seconds=1, ms=20)]
    spec = dict(schema='hfinterop.sweep/1', protocol='bench-fixture', stations=['tone'], pairs='all-unordered-plus-self',
                callers=['A'], bandwidths_hz=[500], bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                root_seed_hex='00000000000000000000000020261203', replicates=1, realization_group='fixture/1',
                disk_budget_bytes=10**9)
    def swept(faults=None, realtime=None):
        channel = dict(models=['watterson-moderate/1'], snr_db=[10], **({'faults': faults} if faults else {}))
        cell = expand(spec | dict(channel=channel) | ({'realtime': realtime} if realtime else {}))['cells'][0]
        return report.summary_cell(dict(condition=cell, snr_db=10.))
    assert swept() == swept(realtime=dict(block_ms=20)) == ('watterson-moderate', 10.)
    assert swept(faults=dropout) is swept(realtime=dict(block_ms=20, paced=True)) is None
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *a, **k: dict(status='ready', reason=None, surface='native-host-parser',
        bandwidths_hz=[500], source_receipt={}, calibration={}, worker={'kind': 'synthetic', 'clock_contract': 'staged-sample/1'}))
    selection = [dict(protocol=p, stations=[p], pairs=[[p, p]], bandwidths_hz=[500]) for p in ('vara', 'ardop1')]
    def measured(**extra):
        cells = build_plans('characterize-hf/1', selection, disk_budget=70000000000, root_seed='0'*32, smoke=True,
                            smoke_cells=24, **extra)['plans'][0]['cells']
        cell = next(c for c in cells if c['channel']['model'] == 'watterson-good/1')
        [row] = summarize([dict(condition=cell, valid_protocol_observation=False, infrastructure_status='not-run')])['table']
        return report.summary_cell(report.result_row(row))
    assert measured() == measured(realtime=dict(block_ms=20)) == ('watterson-good', 10.)
    assert measured(faults=dropout) is measured(realtime=dict(block_ms=20, paced=True)) is None


def test_summary_taxonomy_leaves_out_front_end_rows():
    from interop_sweep import expand
    spec = dict(schema='hfinterop.sweep/1', protocol='bench-fixture', stations=['tone'], pairs='all-unordered-plus-self',
                callers=['A'], bandwidths_hz=[500], bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                root_seed_hex='00000000000000000000000020261203', replicates=1, realization_group='fixture/1',
                disk_budget_bytes=10**9)
    def swept(front_end=None):
        channel = dict(models=['watterson-moderate/1'], snr_db=[10], **({'front_end': front_end} if front_end else {}))
        cell = expand(spec | dict(channel=channel))['cells'][0]
        return report.summary_cell(dict(condition=cell, snr_db=10.))
    assert swept() == swept(dict(A='ideal/1')) == ('watterson-moderate', 10.)
    assert swept(dict(A='data-wide/1')) is None


def test_summary_lists_every_unmeasured_occupied_class(tmp_path):
    rows = [summary_row(o, s, v) for s in (10, 15) for o, v in [('ardopcf', 100), ('besra', 50)]]
    text = report.render_summary(summary_fixture(tmp_path, rows))
    assert 'Unmeasured occupied classes: ≤200 Hz, ≤1000 Hz, ≤1200 Hz, ≤3000 Hz' in text
