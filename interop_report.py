# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Render saved run evidence as a self-contained, read-only HTML report."""
import argparse
import csv
from dataclasses import dataclass, field
import errno
import hashlib
import html
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import quote


class Invalid(ValueError):
    pass


VERSIONS = {
    'hfinterop.throughput-plan': (1, 2),
    'hfinterop.throughput-report': (1, 2),
    'hfinterop.expanded-sweep': (1, 2),
    'hfinterop.run': (1, 2),
    'hfinterop.matrix': (1, 2),
}
UNSUPPORTED = {
    'hfinterop.recovery/1': 'receipts', 'hfinterop.receipt/1': 'receipt (unscored)',
    'hfinterop.answer/1': 'answer (unscored)', 'hfinterop.defaults/1': 'defaults',
    'hfinterop.roundtrip/1': 'roundtrip', 'hfinterop.ardop-result/1': 'ARDOP pair',
    'hfinterop.ardop-matrix-result/1': 'ARDOP matrix',
    'hfinterop.single-self-pair/1': 'single implementation pair',
    'hfinterop.throughput-observation/1': 'speed timing observation',
    'hfinterop.throughput-observation/2': 'speed timing observation',
}
IDENTITY = 'protocol pair a b endpoint_a endpoint_b series surface surfaces caller direction setting_hz setting_identity bandwidth_hz bw channel snr_db offset_hz drift_hz_per_s propagation_id'.split()
SETTINGS = IDENTITY + 'occupied_bandwidth_hz occupied_bandwidth_with_margin_hz occupied_class_hz endpoint_occupied_bandwidth_hz bandwidth_basis endpoint_native_round_demand_bytes largest_native_round_demand_bytes shared_host_high_watermark shared_host_low_watermark_reference snr_reference_hz propagation_conditions'.split()
RESULTS = 'group_id budget_goodput_bps completion_goodput_bps interval95 n requested missing observation_seconds useful_bits connection delivery status objective_met workload_limited blocked_reasons categories infrastructure_categories cleanup_categories ceiling_bps shannon_capacity_bps shannon_snr_db shannon_status'.split()
CPU = 'cpu_seconds cpu_measured_count useful_bits_per_cpu_second endpoint_cpu_seconds endpoint_cpu_measured_count useful_bits_per_endpoint_cpu_second cpu_a_seconds cpu_b_seconds cpu_user_seconds cpu_system_seconds cpu_complete cpu_endpoint_complete cpu_scope cpu_reason cpu_unavailable_reason cpu_endpoint_unavailable_reason cpu_endpoints bench_cpu_seconds bench_cpu_reason'.split()
OBSERVATION = IDENTITY + CPU + 'schema cell_id attempt_id status error reason protocol_outcome infrastructure_status cleanup_status attempt_cleanup valid_protocol_observation connected connect_latency_samples termination termination_stage terminal_sample observation_samples useful_bits requested_level delivered_levels requested_level_eligible close close_status close_deadline_status lost_close close_event late_completion excluded_post_cutoff_delivery transfers coverage spectrum native_round_demand pair_kind interop interop_reason interop_reason_code interop_denominator self_control workload workload_limited comparison plan_sha256 simulator_validation_sha256'.split()
OBSERVATION_DETAIL = [k for k in OBSERVATION if k not in ('schema', 'plan_sha256', 'simulator_validation_sha256', 'spectrum', 'native_round_demand', 'comparison', 'workload', 'surfaces', 'protocol', 'a', 'b', 'setting_identity', 'bandwidth_hz', 'caller', 'cell_id', 'attempt_id')]

CASE = IDENTITY + 'cell cell_id kind component modulation level left right builtin unavailable levels requested_levels actual_tx_levels status reason error failed_stage ok acquisition application_bytes connection close_at_10_seconds close_seconds close_budget_seconds responsive_after_close live_processes endpoint_returncodes endpoint_workers worker exercised_differences selection result_sha256'.split()
ROOT = 'status reason error schema generation name smoke counts blocked_reasons eligible_groups timing_estimate sha256 plan_sha256 harness_sha256 harness provenance complete cancelled ok subset_pass scope_complete complete_matrix_pass analyzer_inventory analyzer_counts analyzers_pass live_processes interpretation independent_replicates repeated_cells exclusions requested started valid failed censored unsupported not_run not-run infrastructure_only cleanup attempts interrupted_attempts complete_matrix'.split()
CONDITION = 'protocol endpoint_a endpoint_b a b setting setting_identity bandwidth_hz series surface surfaces caller direction occupied_class_hz workload payload_sha256 clock observation_samples filter channel reverse_channel native_controls control_semantics timing calibration_policy propagation p4_cache audio_faults front_end close_event pair_kind interop interop_reason interop_reason_code interop_denominator self_control replicate scenario cell_id resolved'.split()
# Nested records are constrained too: logs, environment dumps and command lines
# are never publication fields, even when attached to an otherwise useful score.
NESTED = set(IDENTITY + SETTINGS + RESULTS + CPU + OBSERVATION + CASE + ROOT + CONDITION + '''
summary condition schema path source_sha256 build_sha256 revision commit version identity
source build hashes artifact_sha256 returncode returncodes timed_out timeout elapsed_seconds
elapsed_wall_seconds simulated_seconds status reason error errors assumptions assumption
required known observed total covered missing mismatches first_differences tables scores cells
receipt binding_ok outcomes outcome analyzer producer name analyzers binding agreement disagreement
unresolved agree disagree complete_key_pass observed_recovery_pass relation coverage required_coverage
known_coverage observed_coverage observed_required_coverage counts labels label worker workers
required_cells known_cells observed_cells required_pairs covered_cells covered_pairs first
index indices left right data control family donor expected actual value values shape dtype max_error max_abs_error
scope denominator numerator successes trials estimate interval95 lower upper method confidence
success failure censored not_run not-run not-applicable N/A pass fail harness-error invalid-channel
ok unknown interrupted delivery administrative-deadline insufficient evidence objective met
baseline comparison mismatches missing_pairs pairs difference mean median n requested status objective_met
rate_bps goodput_bps completion_conditioned_goodput_bps aggregate_budget_goodput_bps directions
connection_probability delivery_probability cleanup_statuses infrastructure_statuses protocol_outcomes
valid_protocol_observations infrastructure_only_failures valid_observations started_cells
budget_seconds observation_seconds useful_bits delivered_bytes late_bytes post_cutoff_bytes
late_delivery excluded_delivery cutoff_sample completion_sample deadline_sample completed closed
sample samples sample_rate_hz model noise_enabled snr_reference_hz phase0_rad receive_gain
root_seed_hex realization_group blackouts block_samples first_path_delay_samples headroom_profile
horizon_samples level_policy reverse_channel path_profile echo_spread_hz drift_ppm clock_settings
oscillator propagation_conditions impulsive interferers gamma emission_ms kind sir_db span_hz period_s
duty source_sha256 snr3000_minus_snr2500_db signal_passband_hz noise_enbw_hz
id coefficient_sha256 group_delay_samples padding_samples processing_latency_samples reference_bands_hz
reference_integrals_hz analytic_stopbands_hz taps profile compression registered busy busy_policy
host_chunk_bytes deadlines connect_seconds data_seconds close_seconds wall_seconds control_semantics
p4_cache available_speed_levels declared_speed_levels entries level size valid format seed calls
source_receipt source_identity build_identity implementation implementation_sha256 verified_commit source_pin adapter_inputs build_inputs native_sha256
payload_bits payload_bytes payload_sha256 target_bytes max_bytes limits flow pacing fidelity
pair_pass complete_matrix complete_key_pass observed_recovery_pass assumptions required observed known
match unqualified unavailable not-applicable not-run error_count mismatch_count agree_count disagree_count
unresolved_count rows observed_recovery complete_key score selection valid_isolation selections
bytes count seconds user_seconds system_seconds measured_count measured supported estimated_wall_seconds
workers sessions audio_bytes journal_bytes maximum_seconds minimum_disk_bytes counts
independent_replicates repeated_cells exclusions repeatability requested_setting actual_setting
A B A->B B->A delivery_before_cutoff late_completion excluded_post_cutoff_delivery
'''.split())
NESTED.update('''endpoint snapshot observed_complete nonunit_sides field recorded_value admission_stopped_sample request_sample queues_at_capture_end admitted confirmed encoded_storage host_pending host_reserved native_arq native_free queues_at_cutoff wait_end_sample queues_at_wait_end disconnected_samples terminal_types post_cutoff_delivery_bytes post_cutoff_delivery_excluded native_states cleanup_failures cleanup_unknown unexercised probability failure_per_attempt failure_per_established competing_events successful_transfer_latency_samples points median_samples median_unavailable_reason at_risk deliveries terminal_failures delivery_cumulative_incidence p90 p95 expected_bytes received_bytes unique_correct_bytes offered_sample first_accepted_sample last_accepted_sample first_delivery_sample admission_unavailable_reason time_to_deliver_samples time_to_deliver_unavailable_reason observed_until_sample observation_budget_samples mean_bps cpu_endpoints bench_cpu_seconds bench_cpu_reason first_mismatch first_entries observed_pairs comparable_entries required_cells observed_cells semantics binding_sha256 condition_groups filtering calibration bandwidth_policy channel_implementation latency path requested_delay_seconds delay_samples realized_delay_seconds physical_samples channel_total_samples total_including_adapter_samples oscillator_hz clock_a clock_b cpu_endpoints'''.split())
NESTED.update('''statistics thresholds ladder levels clusters delivered bracket_db estimates probability interval_db
design_effect design_effect_reason interval_shape excluded_db slope_likelihood_ratio extrapolated slope_per_db sequential design test declaration outcome fails_at conforms_at alpha beta max_n
log_upper log_lower conform_at_successes fail_at_successes operating conforms does_not_conform inconclusive expected_n
streams verdict successes fixed_sample p holm benjamini_hochberg holm_rejects benjamini_hochberg_rejects multiplicity
family'''.split())
# Bench-generated measurement records are published whole.
REALTIME = ['realtime', 'audio_faults', 'front_end']
FULL = set(REALTIME + ['faults', 'lost_close', 'close_event'])
NESTED.update(FULL)
MAPS = set('streams adapter_inputs build_inputs source_identity source_pin cpu_endpoints condition_groups harness provenance hashes tables scores cells outcomes analyzers counts labels directions categories infrastructure_categories cleanup_categories source build payload_sha256 reference_bands_hz reference_integrals_hz exercised_differences actual_tx_levels delivered_levels required_levels cpu_unavailable_reasons'.split())


def select(value, fields):
    return {k: value[k] for k in fields if k in value}


def project(value, mapping=False, full=False):
    if isinstance(value, dict):
        return {k: project(v, full or k in MAPS, full or k in FULL) for k, v in value.items()
                if (full or mapping or k in NESTED or k.endswith('_sha256'))
                and k not in ('command', 'command_line', 'argv', 'env', 'environment', 'log', 'stdout', 'stderr', 'source_receipts')}
    if isinstance(value, list):
        return [project(v, full=full) for v in value]
    return value


@dataclass
class Run:
    root: Path
    kind: str
    label: str = ''
    data: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    protected: list = field(default_factory=list)

    def path(self, relative):
        p = self.root / relative
        if not p.resolve().is_relative_to(self.root):
            raise Invalid('evidence path escapes input root')
        return p

    def read(self, relative, required=True):
        p = self.path(relative)
        if not p.exists() and not required:
            return None
        try:
            return json.loads(p.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            self.warnings.append(f'{relative}: unreadable or missing evidence ({type(exc).__name__})')
            return None


def detect(root):
    try:
        is_directory = stat.S_ISDIR(root.stat().st_mode)
    except FileNotFoundError:
        is_directory = False
    if not is_directory:
        raise Invalid('input is not a directory')
    probe = Run(root, '')
    found = []
    unreadable = []
    for name in ('throughput-plan.json', 'throughput.json', 'plan.json', 'metadata.json',
                 'result.json', 'receipt.json', 'answer.json', 'comparison.json', 'row.json'):
        if not probe.path(name).exists():
            continue
        try:
            value = json.loads(probe.path(name).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            if name in ('throughput-plan.json', 'throughput.json', 'plan.json', 'result.json'):
                unreadable.append(name)
            continue
        if not isinstance(value, dict):
            if name == 'plan.json' and isinstance(value, list) and all(isinstance(c, dict) and {'a', 'b', 'kind', 'component', 'bw'} <= c.keys() for c in value) and value:
                found.append('matrix')
            continue
        schema = value.get('schema')
        if schema:
            base, _, version = str(schema).rpartition('/')
            if base in VERSIONS:
                if not version.isdigit() or int(version) not in VERSIONS[base]:
                    raise Invalid(f'unknown schema version: {schema}')
                kind = {'hfinterop.throughput-plan': 'throughput', 'hfinterop.throughput-report': 'throughput-report',
                        'hfinterop.expanded-sweep': 'sweep', 'hfinterop.run': 'sweep', 'hfinterop.matrix': 'matrix'}[base]
                shapes = {'hfinterop.throughput-plan': {'runs': list, 'counts': dict},
                          'hfinterop.throughput-report': {'table': list},
                          'hfinterop.expanded-sweep': {'cells': list},
                          'hfinterop.matrix': {'cells': list, 'analyzers': dict}}
                for key, typ in shapes.get(base, {}).items():
                    if not isinstance(value.get(key), typ):
                        raise Invalid(f'{name}: invalid {key} shape')
                if base == 'hfinterop.expanded-sweep' and ('throughput' in value or str(value.get('implementation', '')).startswith('hfinterop-throughput/')):
                    kind = 'throughput-store'
                found.append(kind)
            elif schema in UNSUPPORTED:
                if name not in ('receipt.json', 'answer.json'):
                    found.append('unsupported: ' + UNSUPPORTED[schema])
                elif not any(probe.path(n).exists() for n in ('result.json', 'throughput-plan.json')):
                    found.append('unsupported: ' + UNSUPPORTED[schema])
            else:
                raise Invalid(f'unknown schema: {schema}')
        elif value.get('command') == 'tables' and value.get('schema_version') in (5, 6) and isinstance(value.get('tables'), dict):
            found.append('unsupported: tables')
        elif value.get('command') == 'tables':
            raise Invalid('unknown tables schema version or shape')
        elif value.get('kind') in ('pair', 'control', 'session', 'host'):
            kind = value['kind']
            required = ('cases', 'inventory') if kind == 'host' else ('stations', 'cases', 'inventory')
            if not all(isinstance(value.get(k), (dict, list)) for k in required):
                raise Invalid(f'invalid {kind} shape')
            found.append('unsupported: ' + kind)
        elif name == 'comparison.json' and isinstance(value.get('identical'), bool) and isinstance(value.get('failures'), list) and isinstance(value.get('worker_statuses'), (list, dict)):
            found.append('unsupported: speed equality diagnostic')
    kinds = set(found)
    if 'throughput-store' in kinds:
        kinds.discard('sweep')
    if len(kinds) > 1:
        raise Invalid('conflicting input types: ' + ', '.join(sorted(kinds)))
    if not kinds and unreadable:
        raise Invalid(', '.join(unreadable) + ': unreadable detection evidence')
    return next(iter(kinds), None)


def inputs(paths):
    runs = []
    for i, raw in enumerate(paths, 1):
        try:
            root = Path(raw).expanduser().resolve()
            kind = detect(root)
        except OSError as exc:
            if exc.errno == errno.ENAMETOOLONG:
                raise Invalid('RUN argument is too long; pass directories as separate arguments or use @FILE with one argument per line') from exc
            raise
        candidates = [(root, kind, f'Run {i}')] if kind else []
        if not kind:
            for child in sorted(root.iterdir(), key=lambda p: p.name):
                if child.is_dir():
                    if not child.resolve().is_relative_to(root):
                        raise Invalid('collection child escapes input root')
                    child_kind = detect(child.resolve())
                    if child_kind:
                        candidates.append((child.resolve(), child_kind, child.name))
        if not candidates:
            raise Invalid('no recognized run schema')
        for path, kind, label in candidates:
            if kind.startswith('unsupported:'):
                raise Invalid(kind)
            run = Run(path, kind, label, protected=[root, path])
            if kind == 'throughput-report' and (path.parent / 'throughput-plan.json').exists():
                run.protected.append(path.parent.resolve())
            load(run)
            runs.append(run)
    return runs


def generations(run, pattern):
    matches = []
    for p in run.root.iterdir():
        m = re.fullmatch(pattern, p.name)
        if m:
            matches.append((int(m[1]), p.name))
    return sorted(matches)


def object_read(run, name, required=True, schema=None):
    value = run.read(name, required)
    if value is not None and not isinstance(value, dict):
        run.warnings.append(f'{name}: expected an object')
        return {}
    value = value or {}
    if schema and value and value.get('schema') not in schema:
        raise Invalid(f'{name}: unsupported schema {value.get("schema")}')
    return value


def records(run, name):
    p = run.path(name)
    try:
        lines = p.read_text(encoding='utf-8').splitlines()
        rows = [json.loads(line) for line in lines]
        if not all(isinstance(row, dict) for row in rows):
            raise ValueError('expected objects')
        return rows
    except (OSError, ValueError):
        run.warnings.append(f'{name}: unreadable or missing evidence; no records displayed')
        return []


def load(run):
    d = run.data
    if run.kind.startswith('throughput'):
        d['plan'] = object_read(run, 'throughput-plan.json', run.kind == 'throughput',
                                [f'hfinterop.throughput-plan/{v}' for v in (1, 2)])
        if run.kind == 'throughput-report' and (run.root.parent / 'throughput-plan.json').exists():
            parent = Run(run.root.parent, 'throughput')
            d['plan'] = object_read(parent, 'throughput-plan.json')
            run.warnings.extend(parent.warnings)
        if run.kind == 'throughput-store':
            d['plan'] = object_read(run, 'plan.json')
        snapshot = '.' if run.kind == 'throughput-report' else None
        if snapshot is None:
            # Incremental batch reports cannot stand in for campaign-wide evidence.
            prefix = 'aggregate' if generations(run, r'(?:aggregate-|incomplete-aggregate-)(\d+)(?:\.json)?') else 'report'
            gens = generations(run, rf'(?:{prefix}-|incomplete-{prefix}-)(\d+)(?:\.json)?')
            if gens:
                generation = gens[-1][0]
                d['generation'] = generation
                incomplete = next((name for n, name in gens if n == generation and name.startswith('incomplete-')), None)
                if incomplete:
                    run.warnings.append(f'{incomplete}: latest generation incomplete')
                    d['incomplete'] = object_read(run, incomplete)
                snapshot = next((name for n, name in gens if n == generation and name.startswith(prefix + '-')), None)
        if snapshot:
            d['snapshot'] = snapshot
            d['report'] = object_read(run, str(Path(snapshot) / 'throughput.json'), schema=[f'hfinterop.throughput-report/{v}' for v in (1, 2)])
            if not isinstance(d['report'].get('table'), list):
                run.warnings.append('throughput.json: table missing or invalid')
                d['report']['table'] = []
            d['observations'] = records(run, str(Path(snapshot) / 'observations.jsonl'))
        else:
            run.warnings.append('Partial / plan-only: no saved throughput report for latest generation')
        inventory = []
        for item in d['plan'].get('runs', []):
            if not isinstance(item, dict) or not isinstance(item.get('path'), str):
                raise Invalid('invalid throughput run pointer')
            plan_run = parent if run.kind == 'throughput-report' and (run.root.parent / 'throughput-plan.json').exists() else run
            child = plan_run.path(item['path'])
            child_plan = object_read(plan_run, str(child.relative_to(plan_run.root) / 'plan.json'))
            inventory.extend(child_plan.get('cells', []))
        d['inventory'] = inventory or d['plan'].get('cells', [])
        repeat = object_read(run, 'repeatability.json', False)
        if repeat:
            d['repeatability'] = repeat
    elif run.kind == 'sweep':
        d['plan'] = object_read(run, 'plan.json')
        d['metadata'] = object_read(run, 'metadata.json', False, [f'hfinterop.run/{v}' for v in (1, 2)])
        gens = generations(run, r'summary-(\d+)\.json')
        d['rows'] = []
        if gens:
            d['generation'], summary = gens[-1]
            d['summary'] = object_read(run, summary, schema=['hfinterop.summary/1'])
            suffix = summary.removeprefix('summary-').removesuffix('.json')
            name = f'rows-{suffix}.csv'
            try:
                with run.path(name).open(encoding='utf-8', newline='') as f:
                    reader = csv.DictReader(f, strict=True)
                    rows = list(reader)
                    if not reader.fieldnames or 'cell_id' not in reader.fieldnames or any(None in row or None in row.values() for row in rows):
                        raise ValueError('invalid CSV row')
                    d['rows'] = rows
            except (OSError, ValueError, csv.Error):
                run.warnings.append(f'{name}: unreadable or missing matching CSV')
            for row in d['rows']:
                if row.get('attempt_id'):
                    relative = f'attempts/{row["cell_id"]}/{row["attempt_id"]}/result.json'
                    row['recorded_attempt'] = object_read(run, relative, schema=['hfinterop.observation/1', 'hfinterop.observation/2'])
        else:
            run.warnings.append('Partial / plan-only: no saved sweep export')
        recorded = {r['cell_id'] for r in d['rows']}
        d['missing'] = [c for c in d['plan'].get('cells', []) if c.get('cell_id') not in recorded]
        if d['missing']:
            run.warnings.append(f'{len(d["missing"])} planned cells: no recorded result')
    else:
        d['result'] = object_read(run, 'result.json')
        plan = run.read('plan.json')
        d['plan'] = plan if isinstance(plan, list) else []
        if plan is not None and not isinstance(plan, list):
            run.warnings.append('plan.json: expected a case list')
        d['cells'] = []
        root_cells = d['result'].get('cells', [])
        for index, case in enumerate(d['plan']):
            name = f'cell-{index:05d}'
            summary = next((c for c in root_cells if c.get('cell') == name), {})
            saved = object_read(run, f'{name}/result.json', False)
            if summary.get('result_sha256') and saved:
                digest = hashlib.sha256(run.path(f'{name}/result.json').read_bytes()).hexdigest()
                if digest != summary['result_sha256']:
                    run.warnings.append(f'{name}: result_sha256 mismatch; details unavailable')
                    saved = {}
            if not summary:
                run.warnings.append(f'{name}: no recorded root result')
            d['cells'].append(dict(case=case, summary=summary, details=saved))
        used = {f'cell-{i:05d}' for i in range(len(d['plan']))}
        d['cells'].extend(dict(case={}, summary=c, details={}) for c in root_cells if c.get('cell') not in used)


ABSOLUTE = re.compile(r'(?:[A-Za-z]:[\\/]|\\\\|/)[^\s<>\x00"\'`,;{}\[\]()]+')
URL = re.compile(r'\b(?:https?|ftp|file)://[^\s<>"\']+', re.I)


def neutral(text, roots):
    text = URL.sub('[external reference]', str(text))
    def replace(match):
        path = match[0]
        if path.startswith('/'):
            for root in sorted(roots, key=lambda p: len(str(p)), reverse=True):
                prefix = str(root).rstrip('/') + '/'
                if path.startswith(prefix):
                    return path[len(prefix):]
        return '[absolute path]'
    # A slash inside a schema, ratio or relative artifact name is not a path.
    return re.sub(r'(?<![\w./\\])' + ABSOLUTE.pattern, replace, text)


def esc(value, roots):
    return html.escape(neutral(value, roots), quote=True)


def number(value, key=''):
    if value == 0:
        return '0'
    if 'probability' in key or key in ('lower', 'upper'):
        return format(value, '.3g')
    if 'cpu' in key and 'seconds' in key or key in ('user_seconds', 'system_seconds'):
        return format(value, ',.2f')
    if key.endswith('_bps'):
        return format(value, ',.1f')
    return format(value, ',') if isinstance(value, int) else format(value, ',.6g')


def display(value, roots, key=''):
    if value is None:
        return 'unavailable'
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return number(value, key)
    if isinstance(value, float):
        return esc(number(value, key), roots) if number(value, key) == str(value) else f'<span title="{esc(value, roots)}">{number(value, key)}</span>'
    if isinstance(value, dict):
        if not value:
            return '—'
        if {'successes', 'denominator', 'probability'} <= value.keys():
            result = f'{display(value["successes"], roots)}/{display(value["denominator"], roots)}'
            if value.get('interval95') is not None:
                result += ' (95%: ' + display(value['interval95'], roots, 'probability_interval') + ')'
            return result + '; p=' + display(value['probability'], roots, 'probability')
        return '; '.join(esc(k, roots) + ' ' + display(v, roots, k) for k, v in value.items())
    if isinstance(value, list):
        if not value:
            return '—'
        separator = '–' if ('interval' in key and len(value) == 2) else ', '
        return separator.join(display(v, roots, 'probability' if key == 'probability_interval' else key) for v in value)
    return esc(value, roots)


LABELS = {'budget_goodput_bps': 'Budget (bit/s)', 'completion_goodput_bps': 'Completion (bit/s)',
          'interval95': '95% interval (bit/s)', 'snr_db': 'SNR (dB)', 'setting_hz': 'Setting (Hz)',
          'setting_identity': 'Setting / speed', 'cpu_seconds': 'CPU (s)',
          'endpoint_cpu_seconds': 'Endpoint CPU (s)'}


def field_table(title, rows, fields, roots, lead, required=(), table_id=None):
    fields = [k for k in fields if k in required or any(k in row for row in rows)]
    if not rows:
        return f'<h3>{title}</h3><p>{lead}</p><p>No recorded rows.</p>'
    constants = [k for k in fields if k in IDENTITY + ['pair', 'protocol'] and all(row.get(k) == rows[0].get(k) for row in rows)]
    scope = ' · '.join(esc(LABELS.get(k, k.replace('_', ' ')), roots) + ': ' + display(rows[0].get(k), roots, k) for k in constants)
    fields = [k for k in fields if k not in constants]
    head = ''.join(f'<th scope="col">{esc(LABELS.get(k, k.replace("_", " ").capitalize()), roots)}</th>' for k in fields)
    def cell(row, k):
        saved = row.get(k)
        if k.endswith('_json') and isinstance(saved, str):
            try:
                saved = json.loads(saved)
            except ValueError:
                saved = 'unreadable structured value'
        value = project(saved, k in MAPS)
        title = f' title="{esc(json.dumps(value, allow_nan=False), roots)}"' if isinstance(value, (int, float)) and not isinstance(value, bool) else ''
        if k == 'group_id' and isinstance(value, str):
            title = f' title="{esc(value, roots)}"'
            value = value[:12] + ('…' if len(value) > 12 else '')
        if k == 'run':
            title = f' title="{esc(row.get("run_full", saved), roots)}"'
        return f'<td{title}>' + (number(value, k) if isinstance(value, (int, float)) and not isinstance(value, bool) else display(value, roots, k)) + '</td>'
    body = ''.join(('<tr id="' + esc(row['_evidence'], roots) + '">' if '_evidence' in row else '<tr>') +
                   ''.join(cell(row, k) for k in fields) + '</tr>' for row in rows)
    anchor = f' id="{table_id}"' if table_id else ''
    return f'<h3{anchor}>{title}</h3><p>{lead}</p><p class="scope">{scope}</p><div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def structured(value, roots):
    if isinstance(value, dict):
        return '<dl>' + ''.join(f'<dt>{esc(k, roots)}</dt><dd>{structured(v, roots) if isinstance(v, dict) else display(v, roots, k)}</dd>' for k, v in value.items()) + '</dl>'
    return display(value, roots)



MODEMS = ('ardopb', 'ardopcf', 'besra', 'm0lte', 'freedata', 'ion', 'hfmodem-ion', 'data2g', 'hobby', 'aether', 'hfmodem-aether', 'mercury', 'osprey', 'hf', 'shrike', 'signum', 'kestrel', 'opennms', 'speedbird', 'vara-by-ear', 'verityrf', 'xara', 'xara-streisand', 'xaranext')


def sortable(value):
    try:
        return (0, float(value))
    except (TypeError, ValueError):
        return (1, str(value))


def order(row):
    def modem(value):
        name = str(value).strip().lower()
        name = {'m0lte.ardop': 'm0lte', 'ion hf': 'ion', 'aether hf': 'aether', 'opennmsmodem': 'opennms'}.get(name, name)
        return (MODEMS.index(name) if name in MODEMS else len(MODEMS), name)
    row = result_row(row)
    condition = row.get('condition', {})
    pair = row.get('pair', '')
    a = row.get('a', condition.get('endpoint_a', condition.get('a', pair.split('/')[0].strip())))
    b = row.get('b', condition.get('endpoint_b', condition.get('b', pair.split('/')[-1].strip())))
    return (str(row.get('protocol', '')), modem(a), modem(b),
            *(sortable(row.get(k)) for k in ('setting_hz', 'setting_identity', 'channel', 'snr_db', 'direction', 'caller')))


def result_row(row):
    result = dict(row)
    condition = row.get('condition', {})
    for k in IDENTITY:
        if k not in result and k in condition and not isinstance(condition[k], dict):
            result[k] = condition[k]
    if 'setting_hz' not in result:
        result['setting_hz'] = condition.get('setting', row.get('bandwidth_hz', row.get('bw')))
    return result


RESULT_ID = ['protocol', 'pair', 'setting_hz', 'setting_identity', 'channel', 'snr_db', 'direction', 'caller']
RESULT_FIELDS = RESULT_ID + ['group_id', 'budget_goodput_bps', 'completion_goodput_bps', 'interval95', 'n', 'requested', 'missing', 'status']


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def short_labels(names):
    if len(names) < 2:
        return dict(zip(names, names))
    # Generated zero-padded seed labels retain their distinguishing eight-digit tail.
    trimmed = [re.sub(r'^s0{8,}(?=\d{8}[-_./])', '', n) for n in names]
    if len(set(trimmed)) != len(set(names)):
        trimmed = names
    prefix = os.path.commonprefix(trimmed)
    suffix = os.path.commonprefix([n[::-1] for n in trimmed])[::-1]
    starts = [i+1 for i, c in enumerate(prefix) if c in '-_./'][::-1] + [0]
    ends = [len(suffix)-i for i, c in enumerate(suffix) if c in '-_./'] + [0]
    for start in starts:
        for end in ends:
            labels = {n: v[start:len(v)-end if end else None] for n, v in zip(names, trimmed)}
            if all(v and not v.isdecimal() for v in labels.values()):
                return labels
    return dict(zip(names, names))


def row_label(row):
    r = result_row(row)
    pair = r.get('pair', f"{r.get('a', 'unavailable')} / {r.get('b', 'unavailable')}")
    return ' · '.join('clean' if v is None else str(v) for v in [r.get('run', ''), r.get('protocol', ''), pair,
                         r.get('setting_hz', ''), r.get('setting_identity', ''),
                         r.get('channel', ''), r.get('snr_db', 'clean'), r.get('direction', ''), r.get('caller', '')] if v != '')


def chart_rows(rows):
    return sorted((result_row(r) for r in rows), key=lambda r: (order(r), str(r.get('run', ''))))


def chart_labels(rows, roots):
    fields = ['run'] + RESULT_ID
    constants = [k for k in RESULT_ID if rows and all(k in r and r[k] == rows[0].get(k) for r in rows)
                 and rows[0].get(k) != '']
    scope = ' · '.join(f'{LABELS.get(k, k.replace("_", " "))}: {"clean" if rows[0][k] is None else rows[0][k]}' for k in constants)
    labels = []
    for r in rows:
        parts = []
        for k in fields:
            if k in constants or k not in r or r[k] == '':
                continue
            value = r[k]
            if k == 'protocol' and re.search(r'(?<![a-z0-9])' + re.escape(str(value)) + r'(?![a-z0-9])', str(r.get('run', '')), re.I):
                continue
            parts.append(('clean' if value is None else str(value)) + (' dB' if k == 'snr_db' and value is not None else ''))
        full = dict(r, run=r.get('run_full', r.get('run', '')))
        labels.append('<span title="' + esc(row_label(full), roots) + '">' + esc(' · '.join(parts) or 'Saved result', roots) + '</span>')
    return ('<p class="scope">' + esc(scope, roots) + '</p>' if scope else ''), labels


def marker(shape, x, y):
    if shape == 0:
        return f'<circle cx="{x:.2f}" cy="{y:.2f}" r="4"/>'
    if shape == 1:
        return f'<rect x="{x-4:.2f}" y="{y-4:.2f}" width="8" height="8"/>'
    return f'<path d="M{x:.2f},{y-5:.2f}l5,9h-10Z"/>'


def goodput_dots(rows, roots, smoke, maximum, table_id):
    def x(value):
        return 16 + 368 * max(0, min(maximum, value)) / maximum
    valid = [r['budget_goodput_bps'] for r in rows if finite(r.get('budget_goodput_bps'))]
    spread = max(1, max(valid)-min(valid))
    output = ['<figure class="goodput-dots"><figcaption>Saved budget goodput</figcaption><p>Dots show saved budget goodput in protocol and implementation order on a shared axis; whiskers show saved 95% intervals, with wide intervals faint and clipped with arrow caps. No pooled estimates are drawn.' + (' Smoke runs included.' if smoke else '') + '</p>']
    rows = chart_rows(rows)
    scope, labels = chart_labels(rows, roots)
    output.append(scope)
    ticks = ''.join(f'<path class="grid" d="M{x(maximum*i/4):.2f} 0V28"/>' for i in range(5))
    for r, display in zip(rows, labels):
        value, interval = r.get('budget_goodput_bps'), r.get('interval95')
        tip = esc(row_label(r) + '; saved goodput ' + str(value) + '; interval95 ' + str(interval), roots)
        output.append('<div class="dot-row">' + display + '<svg viewBox="0 0 400 28" role="img" aria-label="' + tip + '">' + ticks)
        if finite(value):
            if isinstance(interval, list) and len(interval) == 2 and all(finite(v) for v in interval):
                low, high = map(x, interval)
                output.append(f'<path class="errorbar" opacity="{0.18 if interval[1]-interval[0] > spread else 0.6}" d="M{low:.2f},14H{high:.2f} M{low:.2f},10v8 M{high:.2f},10v8"/>')
                if interval[1] > maximum:
                    output.append('<path class="interval-cap" opacity=".35" d="M379,10l5,4l-5,4"/>')
                if interval[0] < 0:
                    output.append('<path class="interval-cap" opacity=".35" d="M21,10l-5,4l5,4"/>')
            output.append(f'<g class="s0"><g class="marker">{marker(0, x(value), 14)}</g><circle class="hit" tabindex="0" cx="{x(value):.2f}" cy="14" r="12"><title>{tip}</title></circle></g>')
        else:
            output.append('<text x="24" y="19">unavailable</text>')
        output.append('</svg></div>')
    output.append('<div class="dot-row"><span></span><svg viewBox="0 0 400 60"><path class="axis" d="M16 0H384"/>')
    for i in range(5):
        value = maximum*i/4
        output.append(f'<text x="{x(value):.2f}" y="20" text-anchor="middle">{value:,.0f}</text>')
    output.append(f'<text x="200" y="48" text-anchor="middle">Budget goodput (bit/s)</text></svg></div><a href="#{table_id}">Table view</a></figure>')
    return ''.join(output)


def channel_panels(rows):
    panels = {}
    for original in rows:
        r = result_row(original)
        key = tuple(str(r.get(k, 'unavailable')) for k in ('protocol', 'pair', 'setting_hz', 'setting_identity', 'channel'))
        condition = json.loads(json.dumps(r.get('condition', {})))
        for k in ('direction', 'payload_sha256', 'p4_cache'):
            condition.pop(k, None)
        for k in ('channel', 'reverse_channel'):
            if isinstance(condition.get(k), dict):
                for field in ('snr_db', 'direction', 'seed', 'root_seed_hex', 'realization_group'):
                    condition[k].pop(field, None)
        key += (json.dumps(condition, sort_keys=True),)
        panels.setdefault(key, []).append(r)
    return panels


def charts(rows, roots, smoke, table_id='results'):
    panels = channel_panels(rows)
    valid = [r for rr in panels.values() for r in rr if finite(r.get('budget_goodput_bps'))]
    if not valid:
        return ''
    # Interval widths do not set the scale: n=1 smoke bounds can hide all marks.
    peak = max([1] + [r['budget_goodput_bps'] for r in valid])
    step = 10 ** math.floor(math.log10(peak))
    ymax = math.ceil(peak / step) * step
    if not any(len({r['snr_db'] for r in values if finite(r.get('snr_db'))}) >= 3 for values in panels.values()):
        return goodput_dots([r for values in panels.values() for r in values], roots, smoke, ymax, table_id)
    directions = sorted({str(r.get('direction', 'unavailable')) for rr in panels.values() for r in rr})
    output = ['<p>Saved budget goodput by channel and direction uses one shared scale; wide saved 95% intervals are faint and clipped with arrow caps, repeat marks are offset horizontally, missing values leave gaps, and no pooled estimates are drawn.' + (' Smoke runs included.' if smoke else '') + '</p><div class="panels">']
    for key, values in panels.items():
        # Additional direction facets preserve the three-color all-pairs cap.
        for first in range(0, len(directions), 3):
            ds = directions[first:first+3]
            vv = [r for r in values if str(r.get('direction', 'unavailable')) in ds]
            if not vv:
                continue
            xs = sorted({r['snr_db'] for r in vv if finite(r.get('snr_db'))})
            lo, hi = (min(xs), max(xs)) if xs else (0, 1)
            def x(v):
                return 70 + (300 * (v-lo)/(hi-lo) if hi != lo else 150) if finite(v) else 220
            def y(v):
                return 220 - 160 * max(0, min(ymax, v)) / ymax
            title = ' · '.join(k for k in key[:5] if k != 'unavailable')
            output.append('<figure><figcaption>' + esc(title, roots) + '</figcaption><svg viewBox="0 0 500 275" role="img" aria-label="Saved budget goodput versus SNR"><text x="70" y="24">Budget goodput (bit/s)</text>')
            for i in range(5):
                v = ymax*i/4
                output.append(f'<path class="grid" d="M70 {y(v):.2f}H380"/><text x="60" y="{y(v)+4:.2f}" text-anchor="end">{v:,.0f}</text>')
            for v in xs:
                output.append(f'<text x="{x(v):.2f}" y="242" text-anchor="middle">{v:g}</text>')
            if not xs:
                output.append('<text x="220" y="242" text-anchor="middle">clean / identity</text>')
            output.append('<path class="axis" d="M70 60V220H380"/><text x="220" y="268" text-anchor="middle">SNR (dB)</text>')
            panel_data = [r['budget_goodput_bps'] for r in vv if finite(r.get('budget_goodput_bps'))]
            panel_range = max(1, max(panel_data, default=1)-min(panel_data, default=0))
            labels = []
            for di, d in enumerate(ds):
                rr = sorted([r for r in vv if str(r.get('direction', 'unavailable')) == d], key=lambda r: (sortable(r.get('snr_db')), str(r.get('run', ''))))
                by_x = {}
                for r in rr:
                    by_x.setdefault(r.get('snr_db'), []).append(r)
                # Connect replicate lanes separately, without averaging duplicate SNRs.
                for lane in range(max(map(len, by_x.values()), default=0)):
                    segment = []
                    def flush():
                        if len(segment) > 1:
                            output.append(f'<polyline class="trend s{di}" points="' + ' '.join(segment) + '"/>')
                    for snr in xs or [None]:
                        group = by_x.get(snr, [])
                        if lane >= len(group) or not finite(group[lane].get('budget_goodput_bps')):
                            flush(); segment = []; continue
                        r = group[lane]
                        xx = x(snr) + (lane-(len(group)-1)/2)*10
                        yy = y(r['budget_goodput_bps'])
                        segment.append(f'{xx:.2f},{yy:.2f}')
                    flush()
                for snr, group in by_x.items():
                    for lane, r in enumerate(group):
                        if not finite(r.get('budget_goodput_bps')):
                            continue
                        xx = x(snr) + (lane-(len(group)-1)/2)*10
                        yy = y(r['budget_goodput_bps'])
                        interval = r.get('interval95')
                        tip = esc(str(r.get('run', '')) + '; ' + d + '; SNR ' + str(snr) + '; saved goodput ' + str(r['budget_goodput_bps']) + '; interval95 ' + str(interval), roots)
                        if isinstance(interval, list) and len(interval) == 2 and all(finite(v) for v in interval):
                            wide = interval[1]-interval[0] > panel_range
                            output.append(f'<path class="errorbar" opacity="{0.18 if wide else 0.6}" d="M{xx:.2f},{y(interval[0]):.2f}V{y(interval[1]):.2f} M{xx-4:.2f},{y(interval[0]):.2f}h8 M{xx-4:.2f},{y(interval[1]):.2f}h8"/>')
                            if interval[1] > ymax:
                                output.append(f'<path class="interval-cap" opacity=".35" d="M{xx-4:.2f},65l4,-5l4,5"/>')
                        output.append(f'<g class="s{di}"><g class="marker">{marker(di, xx, yy)}</g><circle class="hit" tabindex="0" cx="{xx:.2f}" cy="{yy:.2f}" r="12"><title>{tip}</title></circle></g>')
                ends = [r for r in rr if finite(r.get('budget_goodput_bps'))]
                if ends:
                    end = ends[-1]
                    group = by_x[end.get('snr_db')]
                    end_x = x(end.get('snr_db')) + (group.index(end)-(len(group)-1)/2)*10
                    labels.append((y(end['budget_goodput_bps']), d, end_x, di))
            previous = 45
            for index, (yy, d, xx, di) in enumerate(sorted(labels)):
                ly = min(215-(len(labels)-index-1)*18, max(60, yy, previous+18))
                previous = ly
                output.append(f'<path class="leader" d="M{xx+6:.2f},{yy:.2f}L400,{ly:.2f}"/><text x="405" y="{ly+4:.2f}">{esc(d, roots)}</text>')
            output.append('</svg><p class="legend">' + ' · '.join(f'<span class="key s{di}">{("●", "■", "▲")[di]}</span> {esc(d, roots)}' for di,d in enumerate(ds)) + f'</p><a href="#{table_id}">Table view</a></figure>')
    return ''.join(output) + '</div>'


def cpu_charts(rows, roots, table_id):
    output = []
    for field, label in [('useful_bits_per_endpoint_cpu_second', 'endpoint CPU'), ('useful_bits_per_cpu_second', 'total CPU')]:
        values = [r for r in rows if not finite(r.get('useful_bits_per_endpoint_cpu_second')) and field in r] if field == 'useful_bits_per_cpu_second' else rows
        if not any(finite(r.get(field)) for r in values):
            if field == 'useful_bits_per_endpoint_cpu_second':
                output.append('<p>Endpoint CPU efficiency unavailable: no saved endpoint CPU rates.</p>')
            continue
        values = chart_rows(values)
        scope, labels = chart_labels(values, roots)
        maximum = max([1] + [r[field] for r in values if finite(r.get(field))])
        output.append(f'<figure class="cpu-chart"><figcaption>CPU efficiency — {label}</figcaption><p>Bars show saved useful bits per {label} second, in protocol and implementation order.</p>{scope}')
        for r, display in zip(values, labels):
            value = r.get(field)
            tip = esc(row_label(r) + '; ' + field + ' ' + str(value), roots)
            output.append('<div class="dot-row cpu-row">' + display + '<svg viewBox="0 0 500 34" role="img">')
            if finite(value):
                width = 350*max(0,value)/maximum
                output.append(f'<rect class="cpu-bar s0" x="8" y="9" width="{width:.2f}" height="16" rx="4"/><text x="{18+width:.2f}" y="22">{number(value)}</text><rect class="hit" tabindex="0" x="4" y="5" width="{max(24,width+8):.2f}" height="24"><title>{tip}</title></rect>')
            else:
                output.append('<text x="8" y="22">unavailable</text>')
            output.append('</svg></div>')
        output.append(f'<p>Useful bits / {label} second</p><a href="#{table_id}">Table view</a></figure>')
    return ''.join(output)


def status_role(name):
    if name in ('ok', 'pass', 'delivered', 'success', 'complete'):
        return 'good', '✓'
    if any(k in name for k in ('crash', 'error', 'fail')):
        return 'critical', '×'
    if any(k in name for k in ('timeout', 'deadline', 'disconnect')):
        return 'warning', '!'
    return 'neutral', '○'


def outcome_stack(counts, categories, roots):
    if counts is None:
        return '<span class="outcome-cell">unavailable</span>'
    denominator = sum(counts.values())
    output = ['<span class="outcome-cell"><svg viewBox="0 0 400 28">']
    offset = 0
    for i, c in enumerate(categories):
        n = counts.get(c, 0)
        if not n or not denominator:
            continue
        role, icon = status_role(c)
        tip = esc(f'{c}: {n}/{denominator}', roots)
        width = 400*n/denominator
        output.append(f'<rect class="segment {role} texture-{i%8}" tabindex="0" x="{offset:.2f}" y="10" width="{max(0,width-2):.2f}" height="8" rx="2"><title>{tip}</title></rect>')
        offset += width
    output.append(f'</svg><span>n={number(denominator)}</span></span>')
    return ''.join(output)


def saved_counts(row, field):
    value = row.get(field)
    return value if isinstance(value, dict) and value and all(finite(v) and v >= 0 for v in value.values()) else None


def outcome_rows(rows, planned):
    result = list(rows)
    for cell in planned:
        r = result_row(cell)
        resolved = cell.get('resolved', {})
        channel = cell.get('channel')
        if isinstance(channel, dict):
            clean = channel.get('noise_enabled') is False
            r['channel'] = 'identity' if channel.get('model') == 'identity/1' else 'filtered-clean' if clean else channel.get('model')
            r['snr_db'] = None if clean else channel.get('snr_db')
        if 'pair' not in r and 'a' in r and 'b' in r:
            r['pair'] = str(r['a']) + ' / ' + str(r['b'])
        directions = resolved.get('directions', [r.get('direction')])
        for direction in directions:
            point = select(r, RESULT_ID + ['run', 'outcome_table'])
            point['_planned_missing'] = True
            if direction is not None:
                point['direction'] = direction
            keys = [k for k in RESULT_ID + ['run'] if k in point]
            if any(all(result_row(saved).get(k) == point[k] for k in keys) for saved in result):
                continue
            # Retain the saved panel's remaining identity when only its SNR is absent.
            neighbor = next((saved for saved in rows if all(result_row(saved).get(k) == point[k] for k in keys if k != 'snr_db')), {})
            result.append({k: v for k, v in neighbor.items() if k in RESULT_ID or k in ('condition', 'run', 'outcome_table')} | point)
    return result


def outcome_snr_grid(rows, measures, roots):
    columns = sorted({r['snr_db'] for r in rows if finite(r.get('snr_db'))})
    columns += sorted({str(r['snr_db']) for r in rows if r.get('snr_db') is not None and not finite(r.get('snr_db'))})
    if any(r.get('snr_db') is None for r in rows):
        columns.append(None)
    groups = []
    for values in channel_panels(rows).values():
        for direction in sorted({str(r.get('direction', 'unavailable')) for r in values}):
            groups.append([r for r in values if str(r.get('direction', 'unavailable')) == direction])
    identities = [{k: v for k, v in group[0].items() if k in RESULT_ID and k != 'snr_db'} for group in groups]
    scope, labels = chart_labels(identities, roots)
    output = ['<p>Squares show separate saved runs by channel, direction and SNR; stacks split each run’s recorded counts. Clean controls occupy the rightmost column. Each measure has its own denominator.</p>' + scope]
    for name, field in measures:
        categories = sorted({c for r in rows for c, n in (saved_counts(r, field) or {}).items() if n > 0})
        symbols = {}
        used = {}
        for c in categories:
            icon = status_role(c)[1]
            used[icon] = used.get(icon, 0) + 1
            symbols[c] = icon + (str(used[icon]) if used[icon] > 1 else '')
        totals = {c: sum((saved_counts(r, field) or {}).get(c, 0) for r in rows) for c in categories}
        output.append('<h4>' + name + '</h4><div class="legend">')
        for c in categories:
            role, _ = status_role(c)
            output.append(f'<span><svg class="status-key" viewBox="0 0 20 20"><rect class="{role}" x="2" y="2" width="16" height="16"/></svg> {symbols[c]} ' + esc(c, roots) + ' (' + number(totals[c]) + ')</span> ')
        missing_count = 0
        unavailable_count = 0
        missing_legend = len(output)
        output.append('<span><svg class="status-key" viewBox="0 0 20 20"><rect class="no-result" x="2" y="2" width="16" height="16"/></svg> ∅ no recorded result</span></div><div class="scroll"><table class="snr-outcomes"><thead><tr><th scope="col">Channel · direction</th>')
        output.extend('<th scope="col">' + ('Clean' if snr is None else esc(str(snr) + ' dB', roots)) + '</th>' for snr in columns)
        output.append('</tr></thead><tbody>')
        for group, identity, label in zip(groups, identities, labels):
            output.append('<tr><th scope="row">' + label + '</th>')
            for snr in columns:
                point = [r for r in group if (r.get('snr_db') if finite(r.get('snr_db')) or r.get('snr_db') is None else str(r['snr_db'])) == snr]
                if not point:
                    output.append('<td></td>')
                    continue
                output.append('<td><div class="run-squares">')
                for r in point:
                    counts = saved_counts(r, field)
                    n = sum(counts.values()) if counts else 0
                    tip = ' · '.join(str(r.get(k, 'unavailable')) for k in ('run', 'channel', 'direction', 'snr_db')) + '; ' + ('; '.join(f'{c}: {v}' for c, v in counts.items()) if counts else 'no recorded result' if r.get('_planned_missing') else 'unavailable') + f'; n={n}'
                    tip = esc(tip, roots)
                    width = 48 if n > 1 else 24
                    mark = [f'<svg class="run-square" width="{width}" height="24" tabindex="0"><title>{tip}</title>']
                    if not n:
                        if r.get('_planned_missing'):
                            missing_count += 1
                        else:
                            unavailable_count += 1
                        mark.append(f'<rect class="no-result" x="2" y="2" width="{width-4}" height="20"/><text x="{width/2}" y="17" text-anchor="middle">∅</text>')
                    else:
                        offset = 2
                        for c in categories:
                            count = counts.get(c, 0)
                            if not count:
                                continue
                            w = (width-4)*count/n
                            role, _ = status_role(c)
                            mark.append(f'<rect class="{role}" x="{offset:.2f}" y="2" width="{max(0,w-2):.2f}" height="20"/>')
                            if w >= 12:
                                mark.append(f'<text class="on-{role}" x="{offset+(w-2)/2:.2f}" y="17" text-anchor="middle">{symbols[c]}</text>')
                            offset += w
                    mark.append('</svg>')
                    square = ''.join(mark)
                    if r.get('outcome_table'):
                        square = '<a href="#' + esc(r['outcome_table'], roots) + '">' + square + '</a>'
                    output.append(square)
                output.append('</div></td>')
            output.append('</tr>')
        output.append('</tbody></table></div>')
        if unavailable_count:
            output.append(f'<p>Unavailable outcomes ({unavailable_count}): saved rows without counts for this measure.</p>')
        if missing_count:
            output[missing_legend] = output[missing_legend].replace('no recorded result</span>', f'no recorded result ({missing_count})</span>')
        else:
            output[missing_legend] = output[missing_legend][output[missing_legend].index('</div>'):]
    return ''.join(output)


def outcome_chart(rows, roots, table_id, attempts=False, planned=()):
    rows = outcome_rows(rows, planned)
    if attempts:
        grouped = {}
        for original in rows:
            r = result_row(original)
            pair = str(r.get('pair', f"{r.get('a', 'unavailable')} / {r.get('b', 'unavailable')}"))
            name = str(r.get('status') or 'unavailable')
            counts = grouped.setdefault(pair, {})
            counts[name] = counts.get(name, 0) + 1
        rows = [dict(pair=pair, categories=counts) for pair, counts in grouped.items()]
        labels = [esc(r['pair'], roots) for r in rows]
        scope = ''
        measures = [('Status', 'categories')]
    else:
        source_rows = [result_row(r) for r in rows]
        rows = chart_rows(source_rows)
        scope, labels = chart_labels(rows, roots)
        measures = [('Protocol', 'categories'), ('Infrastructure', 'infrastructure_categories'), ('Cleanup', 'cleanup_categories')]
    if not any(saved_counts(r, f) is not None for r in rows for _, f in measures):
        return '<p>Outcome chart unavailable: no saved outcome counts or attempt statuses.</p>'
    output = ['<section class="outcome-chart"><h3>Outcome breakdown</h3>']
    active = []
    for name, field in measures:
        values = [saved_counts(r, field) for r in rows]
        single = [{c for c, n in v.items() if n > 0} if v else set() for v in values]
        if not attempts and single and len(single[0]) == 1 and all(v == single[0] for v in single):
            output.append('<p>' + esc(f'{name}: {next(iter(single[0]))} in all {len(rows)} rows.', roots) + '</p>')
        else:
            active.append((name, field))
    if active and not attempts and len(rows) > 24 and len({r['snr_db'] for r in rows if finite(r.get('snr_db'))}) > 1:
        output.append(outcome_snr_grid(source_rows, active, roots))
    elif active:
        categories = sorted({c for r in rows for _, field in active for c in (saved_counts(r, field) or {})})
        output.append('<p>Each row is a saved result; each measure uses its own denominator.</p>' + scope + '<label><input type="checkbox" class="texture-toggle"> Show textures</label><div class="outcome-viz"><div class="legend">' + ' · '.join(f'<svg class="status-key" viewBox="0 0 20 16"><rect class="segment {status_role(c)[0]} texture-{i%8}" x="2" y="2" width="16" height="12"/></svg> '+status_role(c)[1]+' '+esc(c, roots) for i,c in enumerate(categories)) + '</div>')
        output.append(f'<div class="outcome-grid" style="--measures:{len(active)}"><div class="outcome-header"><span>Result</span>' + ''.join('<span>'+name+'</span>' for name, _ in active) + '</div>')
        for r, display in zip(rows, labels):
            if r.get('outcome_table'):
                display = '<a href="#' + esc(r['outcome_table'], roots) + '">' + display + '</a>'
            output.append('<div class="outcome-row">' + display + ''.join(outcome_stack(saved_counts(r, field), categories, roots) for _, field in active) + '</div>')
        output.append('</div><p>0% — 100% of recorded counts; empty denominators have no bar.</p></div>')
    output.append(f'<a href="#{table_id}">Table view</a></section>')
    return ''.join(output)


CSS = '''
:root{color-scheme:light; font-family:system-ui,sans-serif;color:#18252e;background:#f5f6f7}
body{max-width:100rem;margin:auto;padding:2rem}h1,h2,h3{line-height:1.2}h2{border-top:2px solid #607580;padding-top:1.5rem;margin-top:3rem}p,li{max-width:85ch;line-height:1.5}a{color:#215b78}.banner{border-left:5px solid #9d5419;background:#fff0df;padding:1rem}.scope{color:#405565}.scroll{overflow:auto;margin:1rem 0}table{border-collapse:collapse;background:white;font-size:.85rem}th,td{padding:.6rem;border:1px solid #bac5cb;text-align:left;vertical-align:top}th{background:#e6edf1}pre{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;max-width:70ch;min-width:5ch}td pre{max-height:24rem;overflow:auto}details{background:#fff;border:1px solid #bac5cb;padding:.7rem;margin:.6rem 0}summary{cursor:pointer;font-weight:600}details>pre{margin-top:.8rem}figure{display:block;max-width:70rem;margin:1rem 1rem 1rem 0;background:white;padding:1rem}figcaption{font-size:.9rem;line-height:1.4}svg{width:100%;height:auto;fill:#18252e}svg text{fill:#18252e;font-size:12px}
dl{display:grid;grid-template-columns:minmax(9rem,15rem) minmax(0,1fr);gap:.35rem 1rem;font-size:.85rem}dt{font-weight:600;overflow-wrap:anywhere}dd{margin:0;overflow-wrap:anywhere}dd dl{margin:0}td{max-width:24rem;overflow-wrap:anywhere}th{white-space:normal}td span{white-space:nowrap}.axis,.errorbar{stroke:#18252e;fill:none;stroke-width:1.5}.grid{stroke:#d9dfe2;fill:none}.marker{font-size:16px;dominant-baseline:central}.legend{columns:2;font-size:.8rem;padding-left:1.5rem}.legend li{break-inside:avoid;margin:.3rem 0}.run>summary{font-size:1.1rem}.run section h2{margin-top:1rem}.evidence{font-size:.85rem;line-height:1.6;overflow-wrap:anywhere}.run{margin:1rem 0}nav ol{columns:2}
@page{size:landscape;margin:12mm}
@media print{body{padding:0;background:white;font-size:10pt}.scroll{overflow:visible}table{font-size:7pt;width:100%;table-layout:fixed}td,th{padding:.2rem}td pre{max-height:none;overflow:visible;min-width:0}details{break-inside:avoid}details>pre{display:block}figure{break-inside:avoid}a{color:inherit}thead{display:table-header-group}}
'''
CSS += """
:root{--surface:#ffffff;--plane:#f9f9f9;--ink:#191919;--muted:#666666;--grid:#e7e7e7;--axis:#c2c2c2;--s0:#257de0;--s1:#f47230;--s2:#00b894;color:var(--ink);background:var(--plane)}
body{max-width:88rem}figure,details,table{background:var(--surface)}svg,svg text{fill:var(--ink)}a{color:var(--ink)}.scope{color:var(--muted)}th{background:var(--plane)}th,td,details{border-color:var(--axis)}
.panels{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}.panels figure{margin:0;padding:.8rem;min-width:0}.panels .legend{columns:auto;margin:.2rem 0;font-size:.8rem}figcaption{font-weight:600;overflow-wrap:anywhere}
.dot-row{display:grid;grid-template-columns:minmax(18rem,1fr) minmax(20rem,1fr);gap:1rem;align-items:center;font-size:.75rem;overflow-wrap:anywhere;break-inside:avoid}.dot-row svg{display:block;width:100%}.goodput-dots{overflow-x:auto}
.s0{--series:var(--s0)}.s1{--series:var(--s1)}.s2{--series:var(--s2)}.marker{fill:var(--series);stroke:var(--surface);stroke-width:2}.key{color:var(--series)}.cpu-bar{fill:var(--series)}.trend{fill:none;stroke:var(--series);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}.errorbar,.interval-cap{stroke:var(--muted);fill:none;stroke-width:1}.grid{stroke:var(--grid);stroke-width:1}.axis,.leader{stroke:var(--axis);fill:none;stroke-width:1}.hit{fill:transparent;stroke:none;pointer-events:all}.hit:focus{outline:2px solid var(--ink)}
.segment{stroke:transparent;stroke-width:8;pointer-events:all}.segment:focus{stroke:var(--ink);stroke-width:1}.good{fill:#0aac23}.critical{fill:#dc3c3d}.warning{fill:#fbb315}.neutral{fill:var(--muted)}.outcome-grid{overflow-x:auto}.outcome-row,.outcome-header{display:grid;grid-template-columns:minmax(18rem,1.5fr) repeat(var(--measures),minmax(10rem,1fr));align-items:center;gap:1rem;font-size:.75rem;min-height:2rem;overflow-wrap:anywhere}.outcome-header{font-weight:600;border-bottom:1px solid var(--axis)}.outcome-cell{display:flex;align-items:center;gap:.4rem;min-width:0}.outcome-cell>span{white-space:nowrap;font-variant-numeric:tabular-nums}.status-key{width:16px;height:16px;vertical-align:middle}.outcome-row svg{display:block;flex:1;min-width:0;height:28px}.pattern-defs{position:absolute;width:0;height:0}.texture-toggle:checked~.outcome-viz .segment{fill:var(--texture)}.texture-0{--texture:url(#texture-0)}.texture-1{--texture:url(#texture-1)}.texture-2{--texture:url(#texture-2)}.texture-3{--texture:url(#texture-3)}.texture-4{--texture:url(#texture-4)}.texture-5{--texture:url(#texture-5)}.texture-6{--texture:url(#texture-6)}.texture-7{--texture:url(#texture-7)}
.snr-outcomes{width:100%;font-size:.75rem}.snr-outcomes th{white-space:nowrap}.snr-outcomes td{min-width:3rem}.run-squares{display:flex;flex-wrap:wrap;gap:2px;max-width:10rem}.run-square{width:24px;height:24px;flex:none;display:block}.run-square[width="48"]{width:48px}.run-square text{font-size:13px}.run-square .on-good,.run-square .on-critical{fill:#fff}.run-square .on-warning{fill:#0b0b0b}.no-result{fill:url(#no-result)}.outcome-chart .legend>span{display:inline-block;margin:.2rem .6rem .2rem 0}.cpu-chart{overflow-x:auto}
.outcome-chart:has(.texture-toggle:checked) .segment{fill:var(--texture)}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--surface:#191919;--plane:#0b0b0b;--ink:#efefef;--muted:#9c9c9c;--grid:#303030;--axis:#474747;--s0:#338ced;--s1:#e76624;--s2:#00a888}.banner{background:#302419;color:var(--ink)}}
@media(max-width:800px){.panels{grid-template-columns:1fr}.outcome-row,.outcome-header{min-width:calc(18rem + var(--measures)*11rem)}body{padding:1rem}}
@media print,(forced-colors:active){.segment{fill:var(--texture)}:root{--surface:#fff;--plane:#fff;--ink:#191919;--muted:#666;--grid:#e7e7e7;--axis:#c2c2c2}details{content-visibility:visible}figure{break-inside:avoid}.outcome-row{break-inside:avoid}}
"""



def render(runs):
    roots = [r.root for r in runs]
    sections = []
    repeated, shared = {}, {}
    def count(value):
        if isinstance(value, (dict, list)):
            token = json.dumps(value, sort_keys=True, ensure_ascii=False)
            if len(token) > 80:
                repeated[token] = repeated.get(token, 0) + 1
            for v in (value.values() if isinstance(value, dict) else value):
                count(v)
    for run in runs:
        for row in run.data.get('report', {}).get('table', []):
            count(project(select(result_row(row), [k for k in SETTINGS if k not in RESULT_ID] + ['condition'])))
        for row in run.data.get('observations', []):
            count(project(select(row, OBSERVATION_DETAIL + REALTIME)))
            for endpoint, receipt in zip(('A', 'B'), row.get('source_receipts', [])):
                if isinstance(receipt, dict):
                    count(project(dict(endpoint=endpoint) | select(receipt, ['schema', 'source_identity', 'source_pin', 'verified_commit', 'native_sha256', 'adapter_inputs', 'build_inputs'])))
    def compact(value, key='', reuse=True, depth=0):
        if isinstance(value, (dict, list)):
            token = json.dumps(value, sort_keys=True, ensure_ascii=False)
            if reuse and repeated.get(token, 0) > 1:
                if token not in shared:
                    anchor = len(shared) + 1
                    shared[token] = (anchor, '')
                    shared[token] = (anchor, compact(value, key, False, depth))
                anchor = shared[token][0]
                return f'<a href="#evidence-{anchor}">Recorded {esc(key or "evidence", roots)} {anchor}</a>'
        if isinstance(value, dict):
            if depth:
                return '; '.join(esc(k, roots) + ' ' + compact(v, k, depth=depth+1) for k, v in value.items()) or '—'
            return '<div class="evidence">' + '; '.join(f'{esc(k, roots)}: {compact(v, k, depth=depth+1)}' for k, v in value.items()) + '</div>'
        if isinstance(value, list) and any(isinstance(v, (dict, list)) for v in value):
            return ' / '.join(compact(v, key, depth=depth+1) for v in value)
        return display(value, roots, key)
    def evidence(title, value, roots, opened=False):
        return f'<details{" open" if opened else ""}><summary>{esc(title, roots)}</summary>{structured(project(value), roots) if title.startswith('Scope') else compact(project(value))}</details>'
    throughput = [r for r in runs if r.kind.startswith('throughput')]
    collection = len(throughput) > 1
    overview = ''
    labels = short_labels([r.label for r in throughput])
    if collection:
        combined = sorted([dict(result_row(row), run=labels[run.label], run_full=run.label, row=j, outcome_table=f'outcomes-{runs.index(run)+1}') for run in throughput for j, row in enumerate(sorted(run.data.get('report', {}).get('table', []), key=order), 1)], key=lambda r: (*(sortable(r.get(k)) for k in ('channel', 'direction', 'snr_db')), str(r.get('run', '')), order(r)))
        overview = '<section id="overview"><h2>Collection overview</h2><p>Each row and chart point is a saved run estimate. Run denominators remain separate.</p>'
        warnings = [f'{r.label}: {w}' for r in throughput for w in r.warnings]
        if warnings:
            overview += '<div class="banner">Partial / missing evidence<ul>' + ''.join('<li>' + esc(w, roots) + '</li>' for w in warnings) + '</ul></div>'
        if any(r.data.get('plan', {}).get('smoke') for r in throughput):
            overview += '<p class="banner">Smoke runs included: saved labels do not establish comparison eligibility.</p>'
        overview += charts(combined, roots, any(r.data.get('plan', {}).get('smoke') for r in throughput), 'combined-results')
        overview += outcome_chart(combined, roots, 'combined-results', planned=[dict(cell, run=labels[run.label], outcome_table=f'outcomes-{runs.index(run)+1}') for run in throughput for cell in run.data.get('inventory', [])])
        overview += cpu_charts(combined, roots, 'combined-cpu')
        linked = [dict(row, _evidence=row['outcome_table'].replace('outcomes-', 'results-') + f'-row-{row["row"]}') for row in combined]
        overview += field_table('Combined results', linked, ['run', 'row'] + RESULT_FIELDS, roots, 'Saved estimates and denominators across all throughput runs.', ['run', 'row'] + RESULT_FIELDS, table_id='combined-results')
        if any(k in r for r in combined for k in CPU[:6]):
            overview += field_table('Combined CPU', combined, ['run'] + RESULT_ID + CPU[:6], roots, 'Saved rates; endpoint and total CPU remain separate measures.', table_id='combined-cpu')
        overview += '</section>'
    for i, run in enumerate(runs, 1):
        d = run.data
        label = labels.get(run.label, run.label)
        result_id, cpu_id, outcome_id = f'results-{i}', f'cpu-{i}', f'outcomes-{i}'
        content = [f'<section id="run-{i}"><h2>{esc(label, roots)}</h2><p class="scope">{esc(run.kind, roots)}. Saved evidence only; run denominators remain separate.</p>']
        if run.warnings:
            content.append('<div class="banner"><strong>Partial / missing evidence</strong><ul>' + ''.join(f'<li>{esc(w, roots)}</li>' for w in run.warnings) + '</ul></div>')
        if run.kind.startswith('throughput'):
            plan, report = d.get('plan', {}), d.get('report', {})
            content.append(evidence('Scope, generation and source identities', select(plan, ROOT) | select(report, ROOT) | select(d, ['generation', 'snapshot']), roots))
            identities = []
            for observation in d.get('observations', []):
                for endpoint, receipt in zip(('A', 'B'), observation.get('source_receipts', [])):
                    if isinstance(receipt, dict):
                        identity = dict(endpoint=endpoint) | select(receipt, ['schema', 'source_identity', 'source_pin', 'verified_commit', 'native_sha256', 'adapter_inputs', 'build_inputs'])
                        if identity and identity not in identities:
                            identities.append(identity)
            content.append(evidence('Recorded source and build identities by endpoint', identities, roots))
            if d.get('incomplete'):
                content.append(evidence('Latest incomplete export', select(d['incomplete'], ROOT), roots))
            if plan.get('smoke'):
                content.append('<p class="banner">Smoke: saved labels do not establish comparison eligibility.</p>')
            rows = sorted([result_row(row) for row in report.get('table', [])], key=order)
            indexed = [dict(row=j, **row) for j, row in enumerate(rows, 1)]
            identity = ['row']
            if not collection:
                content.append(charts(rows, roots, plan.get('smoke'), result_id))
                content.append(outcome_chart(rows, roots, outcome_id, planned=d.get('inventory', [])))
                content.append(cpu_charts(rows, roots, cpu_id))
                content.append(field_table('Results', [dict(row, _evidence=f'{result_id}-row-{row["row"]}') for row in indexed], ['row'] + RESULT_FIELDS, roots, 'Saved estimates and denominators; exact values are available in cell titles.', RESULT_FIELDS, table_id=result_id))
            content.append(field_table('Outcomes and exclusions', indexed, identity + ['connection', 'delivery', 'objective_met', 'workload_limited', 'blocked_reasons', 'categories', 'infrastructure_categories', 'cleanup_categories'], roots, 'Saved successes, failures, exclusions and their denominators.', table_id=outcome_id))
            content.append(field_table('Observation budget and references', indexed, identity + ['observation_seconds', 'useful_bits', 'ceiling_bps', 'shannon_capacity_bps', 'shannon_snr_db', 'shannon_status'], roots, 'Shannon values are ideal AWGN references, separate from measured goodput and rate ceilings.'))
            if any(k in row for row in rows for k in CPU[:6]):
                content.append(field_table('CPU', indexed, identity + CPU[:6], roots, 'Saved CPU measurements; unavailable fields are not zeros.', CPU[:6], table_id=cpu_id))
            else:
                content.append('<h3>CPU</h3><p>unavailable: no saved CPU measurements.</p>')
            content.append('<h3>Coverage and settings</h3><p>Recorded settings and comparison conditions, referenced by results row.</p>')
            for j, row in enumerate(rows, 1):
                content.append(evidence(f'Row {j}: settings and conditions', select(row, [k for k in SETTINGS if k not in RESULT_ID] + ['condition']), roots))
            for key in ('paired_differences', 'incompatible_comparisons'):
                groups = {row['group_id']: row for row in rows if row.get('group_id')}
                rr = [dict(record, **{field: row_label(groups[record[field]]) + ' [' + str(record[field]) + ']'
                                     for field in ('baseline', 'comparison') if record.get(field) in groups})
                      for record in report.get(key, [])]
                fields = list(dict.fromkeys(k for r in rr for k in r if k in NESTED))
                content.append(field_table(key.replace('_', ' ').capitalize(), rr, fields, roots, 'Recorded within this report; no new comparisons.'))
            content.append('<h3>Observation details</h3><p>Saved protocol, infrastructure, delivery and close evidence.</p>')
            for row in sorted(d.get('observations', []), key=order):
                content.append(evidence(f'{row.get("cell_id", "observation")} / {row.get("attempt_id", "unavailable")}', select(row, OBSERVATION_DETAIL), roots))
            if not report:
                for cell in sorted(d.get('inventory', []), key=order):
                    content.append(evidence('Planned cell: no recorded result', select(cell, CONDITION), roots))
            if d.get('repeatability'):
                content.append(evidence('Repeatability limitations', select(d['repeatability'], ROOT), roots))
        elif run.kind == 'sweep':
            content.append(evidence('Scope, generation and identities', select(d.get('plan', {}), ROOT) | select(d.get('metadata', {}), ROOT) | select(d, ['generation']), roots))
            summary = d.get('summary', {})
            content.append(evidence('Saved accounting; matrix-wide rates are not pooled inference',
                                    {k: v for k, v in summary.items() if k != 'statistics'}, roots))
            if summary.get('statistics'):
                content.append(evidence('Supplementary statistics; no count or verdict depends on them', summary['statistics'], roots))
            for key, group in d.get('summary', {}).get('condition_groups', {}).items():
                content.append(evidence('Condition group ' + key, group, roots))
            rows = sorted(d['rows'], key=order)
            outcomes = [dict(result_row(row), categories={row['protocol_outcome']: 1} if row.get('protocol_outcome') else {},
                             infrastructure_categories={row['infrastructure_status']: 1} if row.get('infrastructure_status') else {},
                             cleanup_categories={row['cleanup_status']: 1} if row.get('cleanup_status') else {}) for row in rows]
            content.append(outcome_chart(outcomes, roots, outcome_id))
            content.append(field_table('Recorded rows', rows, OBSERVATION + ['transfers_json', 'propagation_conditions_json'], roots, 'Every row from the matching saved CSV.', table_id=outcome_id))
            for row in rows:
                if 'recorded_attempt' in row:
                    content.append(evidence('Exact recorded attempt ' + row.get('attempt_id', ''), select(row['recorded_attempt'], OBSERVATION + REALTIME), roots))
            for cell in sorted(d['missing'], key=order):
                content.append(evidence('Planned cell: no recorded result', select(cell, CONDITION), roots))
        else:
            content.append(evidence('Scope, source identities and saved flags', select(d['result'], ROOT), roots))
            rows = [cell['case'] | cell['summary'] for cell in d['cells']]
            for row in rows:
                if 'status' not in row:
                    row['status'] = 'no recorded result'
            content.append(outcome_chart(rows, roots, outcome_id, attempts=True))
            content.append(field_table('Cases', sorted(rows, key=order), CASE, roots, 'Every planned case; saved verdicts and fixed A/B roles.', table_id=outcome_id))
            for cell in d['cells']:
                content.append(evidence('Cell evidence ' + str(cell['summary'].get('cell', 'unavailable')), select(cell['case'] | cell['details'], CASE), roots))
            content.append('<h3>Analyzers</h3><p>Saved binding, coverage, assumptions and disagreement diagnostics.</p>')
            for name, analyzer in d['result'].get('analyzers', {}).items():
                content.append(evidence(name, select(analyzer, ['schema', 'receipt', 'cells', 'outcomes', 'ok', 'status', 'error', 'assumptions', 'complete_key_pass', 'observed_recovery_pass']), roots))
        content.append('</section>')
        if collection and run.kind.startswith('throughput'):
            content = [f'<details class="run" id="run-{i}"><summary title="{esc(run.label, roots)}">{esc(label, roots)} — {len(d.get("report", {}).get("table", []))} saved rows</summary>' + ''.join(content).replace(f' id="run-{i}"', '') + '</details>']
        sections.append(''.join(content))
    contents = ''.join(f'<li><a href="#run-{i}">{esc(r.label, roots)}</a></li>' for i, r in enumerate(runs, 1))
    appendix = '<section><h2>Shared recorded evidence</h2><p>Repeated settings and evidence are shown once. References retain their original run scope.</p>' + ''.join(f'<details id="evidence-{n}"><summary>Recorded evidence {n}</summary>{body}</details>' for n, body in shared.values()) + '</section>' if shared else ''
    patterns = '<pattern id="no-result" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill="var(--surface)"/><path d="M0 0V6" stroke="var(--axis)" stroke-width="1"/></pattern>' + ''.join(f'<pattern id="texture-{i}" width="{5+i*3}" height="{5+i*3}" patternUnits="userSpaceOnUse" patternTransform="rotate({45 if i%2==0 else 135})"><rect width="100%" height="100%" fill="var(--surface)"/><path d="M0 0V30" stroke="var(--ink)" stroke-width="2"/></pattern>' for i in range(8))
    return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Run evidence report</title><style>{CSS}</style></head><body><svg class="pattern-defs" aria-hidden="true"><defs>{patterns}</defs></svg><h1>Run evidence report</h1><p>Saved evidence, without recomputed metrics or verdicts. Null means unavailable; zero remains zero. Self-pair delivery does not establish interoperability. Retries do not add independent replicates.</p><nav aria-label="Contents"><ol>{contents}</ol></nav>{overview}{"".join(sections)}{appendix}</body></html>'


# operator-conditions/1 is an exact partition of the frozen /1 stochastic grid.
CONDITION_CLASSES = ('Good', 'Mid: noise', 'Bad: noise', 'Mid: multipath',
                     'Bad: multipath', 'Mid: flutter', 'Bad: flutter')
CONDITION_CELLS = (
    {(m, s) for m in ('awgn', 'watterson-good') for s in (20, 25, 30)},
    {('awgn', s) for s in (10, 15)}, {('awgn', s) for s in (0, 5)},
    {('watterson-good', s) for s in (10, 15)} |
    {('watterson-moderate', s) for s in (10, 15, 20, 25, 30)},
    {(m, s) for m in ('watterson-good', 'watterson-moderate') for s in (0, 5)} |
    {(m, s) for m in ('watterson-poor-midlat', 'watterson-poor-f520') for s in range(0, 31, 5)},
    {('watterson-flutter', s) for s in (20, 25, 30)},
    {('watterson-flutter', s) for s in (0, 5, 10, 15)},
)


def summary_cell(row):
    c = row.get('condition', {})
    channel = c.get('channel', {})
    channel = channel if isinstance(channel, dict) else {}
    model = channel.get('model', row.get('channel', ''))
    # /2 policies, noise-off controls and extensions never enter this taxonomy.
    if channel.get('schema', 'hfinterop.channel/1') != 'hfinterop.channel/1':
        return None
    if channel.get('noise_enabled') is False:
        return None
    if channel.get('snr_reference_hz', row.get('snr_reference_hz', 2500)) != 2500:
        return None
    if any(channel.get(k) for k in ('offset_hz', 'drift_hz_per_s', 'blackouts', 'impulsive', 'interferers')):
        return None
    # A throughput contract carries realtime at its top level, a sweep cell under resolved.
    realtime = c.get('realtime') or (c.get('resolved') or {}).get('realtime') or {}
    if c.get('audio_faults') or c.get('front_end') or c.get('close_event') or realtime.get('paced'):
        return None
    if '/' in str(model) and not str(model).endswith('/1'):
        return None
    return (str(model).removesuffix('/1'), row.get('snr_db', channel.get('snr_db')))


def summary_class(row):
    cell = summary_cell(row)
    return next((i for i, cells in enumerate(CONDITION_CELLS) if cell in cells), None)


def summary_option(row):
    c = row.get('condition', {})
    return (str(row.get('protocol', 'unknown')), str(row.get('pair') or
            (str(c.get('endpoint_a', c.get('a', 'unknown'))) + ' / ' +
             str(c.get('endpoint_b', c.get('b', 'unknown'))))),
            str(row.get('setting_hz', 'unknown')), str(row.get('setting_identity', '')))


def summary_band(row):
    return row.get('occupied_class_hz', row.get('condition', {}).get('occupied_class_hz'))


def saved_interval(value):
    return (isinstance(value, list) and len(value) == 2 and
            all(finite(x) and not isinstance(x, bool) for x in value) and value[0] <= value[1])


PRECISION_REASONS = {'goodput precision objective not met',
                     'probability precision objective not met',
                     'paired precision objective not met'}


def summary_status(row):
    reasons = row.get('blocked_reasons', [])
    return (isinstance(reasons, list) and not any(r not in PRECISION_REASONS for r in reasons) and
            (row.get('status') == 'objective met' or
             (row.get('status') == 'insufficient evidence' and bool(reasons))))


def summary_name(row):
    protocol, pair, setting, _ = summary_option(row)
    protocol = re.sub(r'^pactor(\d)$', r'PACTOR-\1', protocol)
    if protocol == 'ardop':
        protocol = 'ARDOP'
    endpoints = list(dict.fromkeys(p.strip() for p in pair.split('/')))
    return protocol + ' / ' + '–'.join(endpoints)


def summary_gate(row):
    c = row.get('condition', {})
    w = c.get('workload', {})
    if row.get('_snapshot_incomplete'):
        return 'B', 'blocked-or-missing: incomplete or unreadable input snapshot'
    if row.get('_smoke') or w.get('profile') == 'smoke' or not finite(row.get('n')) or row['n'] <= 1:
        return 'S', 'smoke-or-single-seed'
    if (not summary_status(row) or row.get('missing') != 0 or row.get('requested') != row['n']):
        return 'B', 'blocked-or-missing: status/objective/coverage'
    if any(count for field in ('infrastructure_categories', 'cleanup_categories')
           for status, count in row.get(field, {}).items() if status != 'ok'):
        return 'B', 'blocked-or-missing: infrastructure or teardown failures'
    widths = row.get('endpoint_occupied_bandwidth_hz')
    width = row.get('occupied_bandwidth_hz')
    margin = row.get('occupied_bandwidth_with_margin_hz')
    if (not finite(width) or width <= 0 or not finite(margin) or
            not math.isclose(margin, width + 2, abs_tol=1e-9) or
            not finite(summary_band(row)) or margin > summary_band(row) or
            not row.get('bandwidth_basis') or
            not isinstance(widths, list) or len(widths) != 2 or not all(finite(x) and x > 0 for x in widths) or
            not math.isclose(max(widths), width, abs_tol=1e-9)):
        return 'B', 'blocked-or-missing: occupied width evidence'
    required = ('workload', 'channel', 'reverse_channel', 'surfaces', 'native_controls',
                'control_semantics', 'calibration_policy', 'filter', 'clock', 'timing',
                'payload_sha256', 'observation_samples', 'caller', 'direction')
    if any(k not in c for k in required):
        return 'B', 'blocked-or-missing: comparison contract'
    endpoints = [x.strip().lower() for x in summary_option(row)[1].split('/')]
    if c.get('series', row.get('series')) != 'self-pair' or len(set(endpoints)) != 1:
        return 'B', 'blocked-or-missing: self-pair scope'
    if not saved_interval(row.get('interval95')):
        return 'B', 'blocked-or-missing: interval unavailable'
    return 'U', ('precision target unmet; saved intervals usable' if row.get('objective_met') is not True
                 or row.get('blocked_reasons') else 'admitted')


def summary_compatible(a, b):
    if a['_run'] == b['_run']:
        for pair in a['_report'].get('incompatible_comparisons', []):
            if {pair.get('baseline'), pair.get('comparison')} == {a.get('group_id'), b.get('group_id')}:
                return False
    # Mirror the saved comparison contract axes, without importing a bench runner.
    axes = {'protocol', 'endpoint_a', 'endpoint_b', 'setting', 'setting_identity'}
    if a.get('protocol') != b.get('protocol'):
        axes.add('p4_cache')
    return ({k: v for k, v in a.get('condition', {}).items() if k not in axes} ==
            {k: v for k, v in b.get('condition', {}).items() if k not in axes})


def summary_above(a, b, purpose):
    if not summary_compatible(a, b):
        return False
    if purpose == 'Bulk transfer':
        if a['interval95'][0] > b['interval95'][1]:
            return True
        if a['_run'] == b['_run']:
            for p in a['_report'].get('paired_differences', []):
                if (not summary_status(p) or p.get('missing_pairs') != 0 or
                        not finite(p.get('n')) or p['n'] <= 1 or not saved_interval(p.get('interval95'))):
                    continue
                if p.get('baseline') == b.get('group_id') and p.get('comparison') == a.get('group_id'):
                    if p['interval95'][0] > 0:
                        return True
                if p.get('baseline') == a.get('group_id') and p.get('comparison') == b.get('group_id'):
                    if p['interval95'][1] < 0:
                        return True
        return False
    # Saved finite-message delivery separation plus demonstrated absence of a
    # connection disadvantage. Overlapping connection intervals are unresolved.
    return (a['delivery']['interval95'][0] > b['delivery']['interval95'][1] and
            a['connection']['interval95'][0] >= b['connection']['interval95'][1])


def summary_finite(row):
    w = row.get('condition', {}).get('workload', {})
    return w.get('profile') == 'finite-message/1' or w.get('policy') == 'finite-message/1'


def summary_decision(rows, index, band, purpose):
    rr = [r for r in rows if summary_class(r) == index and summary_band(r) == band]
    eligible = [r for r in rr if summary_gate(r)[0] == 'U']
    admitted_cells = {summary_cell(r) for r in eligible}
    coverage = f'{len(admitted_cells)} of {len(CONDITION_CELLS[index])} class cells admitted'
    result = dict(text='no clear difference', code='U', coverage=coverage,
                  reason='unresolved saved intervals', rows=[r['_id'] for r in rr], options=[])
    if not rr:
        return result | dict(text='not measured', code='B', reason='no class cells in inputs')
    if purpose == 'Short messages / keyboard':
        return result | dict(code='B', reason='descriptive latency only; no saved latency confidence intervals')
    if purpose == 'Must get through' and not all(summary_finite(r) for r in rr):
        return result | dict(code='B', reason='finite-message delivery unavailable; saturation delivery is not short-message reliability')
    if purpose == 'Must get through':
        for r in rr:
            if any(not isinstance(r.get(k), dict) or not saved_interval(r[k].get('interval95'))
                   for k in ('connection', 'delivery')):
                return result | dict(code='B', reason='saved connection/delivery interval unavailable')
    # Non-admitted rows stay visible as diagnostics and never enter the comparison.
    if not eligible:
        code = 'S' if any(summary_gate(r)[0] == 'S' for r in rr) else 'B'
        return result | dict(code=code, reason='; '.join(sorted({summary_gate(r)[1] for r in rr})))
    def stratum(r):
        return (summary_cell(r), r.get('caller'), r.get('direction'))
    options = list(dict.fromkeys(summary_option(r) for r in eligible))
    result['options'] = [next(r['_key'] for r in eligible if summary_option(r) == o) for o in options]
    if len(options) == 1:
        complete = (admitted_cells == CONDITION_CELLS[index] and
                    {stratum(r) for r in eligible} == {stratum(r) for r in rr})
        return result | dict(text=result['options'][0] + ' only admitted option', code='U' if complete else 'R',
                             reason='no measured advantage; ' + ('complete class coverage' if complete else
                                    'partial class coverage; excluded cells cannot support a class recommendation'))
    # Every admitted option must cover the union of displayed cell/caller/direction
    # strata. Repeated files are separate saved rows, never pooled independent n.
    strata = {stratum(r) for r in rr}
    by = {o: {s: [r for r in eligible if summary_option(r) == o and stratum(r) == s]
              for s in strata} for o in options}
    if any(not records for group in by.values() for records in group.values()):
        return result | dict(code='B', reason='missing admitted coverage in displayed cell/caller/direction strata')
    if admitted_cells != CONDITION_CELLS[index]:
        return result | dict(code='R', reason='representative-only: incomplete class grid')
    def dominates(a, b):
        return all(summary_above(x, y, purpose) for s in strata for x in by[a][s] for y in by[b][s])
    # Minimal undominated set is named only when all its members separate from
    # every outsider throughout the class. No outsider means no leading set.
    top = [a for a in options if not any(dominates(b, a) for b in options if b != a)]
    outsiders = [a for a in options if a not in top]
    if top and outsiders and all(dominates(a, b) for a in top for b in outsiders):
        names = ', '.join(next(r['_key'] for r in eligible if summary_option(r) == a) for a in top)
        return result | dict(text=('leader ' if len(top) == 1 else 'leading set ') + names, code='D', leaders=top,
                             reason='separated throughout complete scope' + ('; differences within set unresolved' if len(top) > 1 else ''))
    return result | dict(reason='overlap, incompatible contracts or differently separated options; overlap is not equivalence')


def summary_rows(runs):
    rows = []
    for i, run in enumerate(runs, 1):
        d = run.data
        for j, original in enumerate(sorted(d.get('report', {}).get('table', []), key=order), 1):
            r = result_row(original)
            c = r.get('condition', {})
            r.update(_run=i, _source=run.label, _id=f'saved-{i}-{j}', _evidence=f'results-{i}-row-{j}', _report=d['report'],
                     _smoke=d.get('plan', {}).get('smoke', False),
                     _snapshot_incomplete=bool(run.warnings or 'incomplete' in d))
            for k in SETTINGS:
                if k not in r and k in c:
                    r[k] = c[k]
            rows.append(r)
    rows.sort(key=order)
    names = {}
    for r in rows:
        names.setdefault(summary_name(r), set()).add(summary_option(r))
    for r in rows:
        name = summary_name(r)
        o = summary_option(r)
        r['_key'] = name if len(names[name]) == 1 else f'{name} {o[2]} Hz ({o[3]})'
    return rows


def summary_graphic(rows, roots, metric, full_report='report.html'):
    """Full-extent dot+interval facets; each saved record has its own link."""
    present = [i for i in range(7) if any(summary_class(r) == i for r in rows)]
    bands = sorted({summary_band(r) for r in rows if finite(summary_band(r))})
    if metric != 'goodput':
        bands = [None]
    title = 'Budget goodput · bit/s' if metric == 'goodput' else 'Robustness · probability 0–1'
    out = [f'<figure class="summary-chart"><figcaption>{title}</figcaption>']
    if not present:
        return ''.join(out) + '<p>No mapped stochastic cells; diagnostic controls are in the evidence table.</p></figure>'
    for bi, band in enumerate(bands):
        rr = [r for r in rows if (band is None or summary_band(r) == band) and summary_class(r) is not None]
        if not rr:
            continue
        keys = list(dict.fromkeys(r['_key'] for r in rr))
        width, label, step = 740, 152, 22
        cw = (width-label)/len(present)
        header = 44 if bi == 0 else 18
        height = header + step*len(keys)
        # Full saved endpoints determine goodput axis; never clip uncertainty.
        values = [v for r in rr for v in ([r.get('budget_goodput_bps')] +
                  (r['interval95'] if saved_interval(r.get('interval95')) else [])) if finite(v)]
        low, high = (min([0]+values), max([1]+values)) if metric == 'goodput' else (0, 1)
        out.append(f'<svg role="img" aria-label="{title}, occupied class {band} Hz" viewBox="0 0 {width} {height}">')
        out.append('<text x="0" y="12">' + (f'≤{band:g} Hz' if band is not None else 'All measured widths') + '</text>')
        for col, ci in enumerate(present):
            left = label + cw*col
            words = CONDITION_CLASSES[ci].split(': ')
            if bi == 0:
                out.append(f'<text aria-label="{esc(CONDITION_CLASSES[ci], roots)}" x="{left+cw/2:.2f}" y="12" text-anchor="middle">' +
                           ''.join(f'<tspan x="{left+cw/2:.2f}" dy="{0 if j == 0 else 13}">{esc(word, roots)}</tspan>' for j, word in enumerate(words)) + '</text>')
            out.append(f'<text x="{left+8:.2f}" y="{header-5}">{low:g}</text><text x="{left+cw-8:.2f}" y="{header-5}" text-anchor="end">{high:.3g}</text>')
            for tick in (0, .5, 1):
                xx = left+8+(cw-16)*tick
                out.append(f'<path class="grid" d="M{xx:.2f},{header-2}V{height}"/>')
            for ki, key in enumerate(keys):
                records = [r for r in rr if r['_key'] == key and summary_class(r) == ci]
                y = header+10+ki*step
                if col == 0:
                    out.append(f'<text x="0" y="{y+4}">{esc(key, roots)}</text>')
                if not records:
                    out.append(f'<text x="{left+cw/2:.2f}" y="{y+4}" text-anchor="middle">∅</text>')
                for ri, r in enumerate(records):
                    measures = [('goodput', r.get('budget_goodput_bps'), r.get('interval95'))] if metric == 'goodput' else [
                        ('connection', r.get('connection', {}).get('probability'), r.get('connection', {}).get('interval95')),
                        ('finite delivery', r.get('delivery', {}).get('probability'), r.get('delivery', {}).get('interval95'))
                        if summary_finite(r) else ('finite delivery unavailable', None, None)]
                    for mi, (name, value, interval) in enumerate(measures):
                        yy = y + (ri-(len(records)-1)/2)*min(2, 10/max(1,len(records))) + (mi*9-4 if metric != 'goodput' else 0)
                        admitted = summary_gate(r)[0] == 'U'
                        tip = esc(f"{r['_key']} · {r['_source']} · {row_label(r)} · {name}: {value}; interval95: {interval}; " +
                                  f'n={r.get("n")}, requested={r.get("requested")}; ' +
                                  ('interval unavailable; ' if not saved_interval(interval) else '') + summary_gate(r)[1], roots)
                        out.append(f'<a href="{esc(full_report, roots)}#{r["_evidence"]}" tabindex="0" aria-label="{tip}"><title>{tip}</title>')
                        def x(v):
                            return left+8+(cw-16)*(v-low)/(high-low)
                        if admitted and saved_interval(interval):
                            out.append(f'<path class="errorbar" d="M{x(interval[0]):.2f},{yy:.2f}H{x(interval[1]):.2f}"/>')
                        if admitted and finite(value):
                            xx = x(value)
                            shape = 'diamond' if mi == 1 or r.get('direction') == 'B->A' else 'circle'
                            if shape == 'circle':
                                out.append(f'<circle class="summary-mark" cx="{xx:.2f}" cy="{yy:.2f}" r="4"/>')
                            else:
                                out.append(f'<path class="summary-mark" d="M{xx:.2f},{yy-5:.2f}l5,5l-5,5l-5,-5Z"/>')
                            out.append(f'<rect class="hit" x="{xx-12:.2f}" y="{yy-12:.2f}" width="24" height="24"/>')
                        else:
                            out.append(f'<text x="{left+cw/2:.2f}" y="{yy+4:.2f}" text-anchor="middle">∅</text>')
                        out.append('</a>')
        out.append('</svg>')
    out.append('</figure>')
    return ''.join(out)


SUMMARY_CSS = '''
:root{color-scheme:light dark;--paper:#fff;--ink:#191919;--muted:#666;--grid:#e7e7e7;--mark:#257de0}
*{box-sizing:border-box}body{margin:0 auto;padding:16px;max-width:1000px;background:var(--paper);color:var(--ink);font:12px/1.15 system-ui,sans-serif}a{color:inherit}h1{font-size:20px;margin:0 0 4px}h2{font-size:14px;margin:7px 0 3px}p{margin:4px 0}table{border-collapse:collapse;width:100%;table-layout:fixed}th,td{border:1px solid var(--grid);padding:2px 4px;text-align:left;vertical-align:top;overflow-wrap:anywhere}th{font-weight:600}.matrix th:first-child{width:19%}.matrix td{line-height:1.12}.counts thead tr:first-child th:first-child{width:17%}.counts td{text-align:center}figure{margin:3px 0}figcaption{font-weight:700}svg{display:block;width:100%;height:auto}svg text{fill:var(--ink);font:12px system-ui,sans-serif}.grid{fill:none;stroke:var(--grid);stroke-width:1}.errorbar{stroke:var(--muted);stroke-width:1;fill:none}.summary-mark{fill:var(--mark);stroke:var(--paper);stroke-width:2}.hit{fill:transparent}a:focus{outline:2px solid var(--ink)}.errors{font-weight:700}
@media(prefers-color-scheme:dark){:root{--paper:#191919;--ink:#efefef;--muted:#9c9c9c;--grid:#303030;--mark:#338ced}}
@page{size:Letter portrait;margin:0.4in}
@media print{:root{color-scheme:light;--paper:#fff;--ink:#191919;--muted:#555;--grid:#ccc;--mark:#222}body{padding:0;max-width:none;font-size:9pt;line-height:1.08}h1{font-size:15pt}h2{font-size:10pt;margin-top:5px}p{margin:3px 0}th,td{padding:1px 3px}.matrix td{line-height:1.08}.counts th,.counts td{padding:1px 2px}.summary-chart,table{break-inside:avoid}figure{margin:2px 0}a{text-decoration:none}}
@media(forced-colors:active){.summary-mark{fill:CanvasText;stroke:Canvas}.errorbar{stroke:CanvasText}}
'''



def summary_exclusions(runs):
    counts = {}
    for run in runs:
        for obs in run.data.get('observations', []):
            row = result_row(obs)
            ci = summary_class(row)
            if ci is None:
                continue
            key = (summary_option(row), ci)
            entry = counts.setdefault(key, dict(sessions=0, invalid=0, crash=0, teardown=0, other=0))
            entry['sessions'] += 1
            infra, cleanup = obs.get('infrastructure_status'), obs.get('cleanup_status')
            flags = dict(invalid=infra == 'invalid-channel', crash=infra == 'adapter-crash',
                         teardown=infra == 'teardown-failure' or cleanup not in (None, 'ok'))
            for name, failed in flags.items():
                entry[name] += int(failed)
            if not any(flags.values()) and (infra != 'ok' or cleanup != 'ok' or
                    obs.get('valid_protocol_observation') is not True or obs.get('requested_level_eligible') is False):
                entry['other'] += 1
    return counts


def summary_range(values):
    values = [v for v in values if finite(v)]
    if not values:
        return 'unavailable'
    low, high = min(values), max(values)
    def rounded(value):
        places = max(0, 2 - math.floor(math.log10(abs(value)))) if value else 0
        text = f'{value:,.{places}f}'
        return text.rstrip('0').rstrip('.') if places else text
    return rounded(low) if low == high else rounded(low) + '–' + rounded(high)


def summary_choice(rows, decision, purpose, roots, href):
    rr = [r for r in rows if r['_id'] in decision['rows']]
    eligible = [r for r in rr if summary_gate(r)[0] == 'U']
    title = decision['text'].removesuffix(' only admitted option')
    if rr and not eligible and purpose == 'Bulk transfer':
        title = 'no admitted estimate'
    out = ['<strong>' + esc(title, roots) + '</strong>']
    if eligible and decision['options']:
        rates = []
        for name in dict.fromkeys(r['_key'] for r in eligible):
            records = [r for r in eligible if r['_key'] == name]
            rate = (summary_range(r.get('budget_goodput_bps') for r in records) + ' bit/s' if purpose == 'Bulk transfer' else
                    summary_range(100*r['delivery']['probability'] for r in records
                                  if finite(r.get('delivery', {}).get('probability'))) + '% delivery')
            count = len({summary_cell(r) for r in records})
            total = len(CONDITION_CELLS[summary_class(records[0])])
            label = ('' if len(decision['options']) == 1 else name + ': ') + rate
            if len(decision['options']) == 1:
                label += '; only admitted option'
            if count != total:
                label += f'; {count} of {total} cells admitted'
            rates.append(f'<a href="{href}#{records[0]["_evidence"]}">{esc(label, roots)}</a>')
        out.append('<br>' + '; '.join(rates))
    if decision['code'] == 'D':
        out.append('<br>Separated saved 95% intervals.')
        if purpose == 'Bulk transfer':
            winners = [r for r in eligible if summary_option(r) in decision['leaders']]
            rivals = [r for r in eligible if r not in winners]
            gaps = [a['budget_goodput_bps'] - b['budget_goodput_bps'] for a in winners for b in rivals
                    if (summary_cell(a), a.get('caller'), a.get('direction')) ==
                       (summary_cell(b), b.get('caller'), b.get('direction')) and
                    finite(a.get('budget_goodput_bps')) and finite(b.get('budget_goodput_bps'))]
            if gaps:
                out.append('<br>Observed advantage: ' + summary_range(gaps) + ' bit/s over the other admitted options.')
    elif decision['options'] and len(decision['options']) == 1:
        if decision['code'] == 'R':
            out.append('<br>Partial coverage; no class recommendation.')
    elif eligible and purpose == 'Bulk transfer':
        reason = ('Incomplete admitted coverage.' if decision['code'] in ('R', 'B') else
                  '95% bounds overlap, contracts differ or separation varies by cell.')
        out.append('<br>' + reason)
    elif rr and purpose == 'Bulk transfer':
        out.append('<br>Failure / admission gaps; see exclusions.')
    if rr:
        out[0] = f'<a href="{href}#{rr[0]["_evidence"]}" title="{esc(decision["reason"], roots)}">{out[0]}</a>'
    return ''.join(out)


def summary_report_href(filename):
    if (not filename or filename in ('.', '..') or any(c in filename for c in '/\\:\r\n') or
            Path(filename).is_absolute()):
        raise Invalid('--full-report must be a relative sibling file name')
    return quote(filename, safe='-._~')


def render_summary(runs, full_report='report.html'):
    roots = [r.root for r in runs]
    href = summary_report_href(full_report)
    rows = summary_rows(runs)
    bands = sorted({summary_band(r) for r in rows if finite(summary_band(r))}) or [500, 3000]
    out = ['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Summary by purpose and condition · HF evidence</title><style>', SUMMARY_CSS,
           '</style><body><main class="summary-page"><h1>Summary by purpose and condition</h1>',
           '<p>Self-pairs · synthetic conditions · comparisons within occupied-bandwidth class.</p>',
           '<h2>Bulk transfer · option, measured rate and confidence</h2>']
    warnings = [f'{r.label}: {w}' for r in runs for w in r.warnings]
    if warnings:
        out.append('<p class="errors">Partial / input warnings: ' + esc('; '.join(warnings), roots) + '</p>')
    out.append('<table class="matrix"><thead><tr><th>Condition class</th>' +
               ''.join(f'<th>≤{b:g} Hz occupied</th>' for b in bands) + '</tr></thead><tbody>')
    for ci, name in enumerate(CONDITION_CLASSES):
        out.append('<tr><th scope="row">' + esc(name, roots) + '</th>')
        for band in bands:
            decision = summary_decision(rows, ci, band, 'Bulk transfer')
            out.append('<td>' + summary_choice(rows, decision, 'Bulk transfer', roots, href) + '</td>')
        out.append('</tr>')
    out.append('</tbody></table>')
    finite_rows = [r for r in rows if summary_class(r) is not None and summary_finite(r)]
    if finite_rows:
        out.append('<h2>Must get through · finite-message delivery</h2><table class="matrix"><tr><th>Condition class</th>' +
                   ''.join(f'<th>≤{b:g} Hz occupied</th>' for b in bands) + '</tr>')
        for ci, name in enumerate(CONDITION_CLASSES):
            out.append('<tr><th>' + esc(name, roots) + '</th>')
            for band in bands:
                decision = summary_decision(rows, ci, band, 'Must get through')
                out.append('<td>' + summary_choice(rows, decision, 'Must get through', roots, href) + '</td>')
            out.append('</tr>')
        out.append('</table>')
    else:
        out.append('<p><strong>Must get through · all classes:</strong> no recommendation; finite-message delivery unavailable. Saturation completion does not measure short-message reliability.</p>')
    out.append('<p><strong>Short messages / keyboard · all classes:</strong> no recommendation; no saved latency confidence intervals. Connection alone does not establish message delivery.</p>')
    out.append('<p>Rates are the range of saved cell estimates, not a pooled class rate. Each plotted line is its saved pointwise 95% interval; overlap does not establish equivalence.</p>')
    out.append(summary_graphic(rows, roots, 'goodput', href))
    out.append(summary_graphic(rows, roots, 'robustness', href))
    out.append('<p>Admitted rows only; ∅ excluded/unavailable. Goodput: ● A→B, ◆ B→A. Robustness: ● connection, ◆ finite delivery. Exact values and n in linked rows.</p>')
    options = list(dict.fromkeys(summary_option(r) for r in rows))
    keyrows = [next(r for r in rows if summary_option(r) == o) for o in options]
    counts = summary_exclusions(runs)
    out.append('<h2>Excluded sessions by kit and condition</h2><table class="counts"><thead><tr><th rowspan="2">Condition</th>')
    for r in keyrows:
        out.append('<th colspan="4">' + esc(r['_key'], roots) + '</th>')
    out.append('</tr><tr>' + '<th>Invalid</th><th>Crash</th><th>Teardown</th><th>Other</th>' * len(options) + '</tr></thead><tbody>')
    for ci, name in enumerate(CONDITION_CLASSES):
        out.append('<tr><th scope="row">' + esc(name, roots) + '</th>')
        for option in options:
            entry = counts.get((option, ci))
            rr = [r for r in rows if summary_option(r) == option and summary_class(r) == ci]
            requested = sum(r.get('requested', 0) for r in rr)
            for cause in ('invalid', 'crash', 'teardown', 'other'):
                value = str(entry[cause]) if entry else '—'
                tip = f'{entry["sessions"] if entry else 0} saved observations; {requested} requested sessions'
                if entry and entry['sessions'] != requested:
                    value += '*'
                out.append(f'<td title="{esc(tip, roots)}">{value}</td>')
        out.append('</tr>')
    out.append('</tbody></table><p>Invalid = invalid-channel; crash = adapter-crash; teardown = infrastructure or cleanup failure (once per session). Causes may overlap. Other = remaining invalid/level failures; — unavailable; * incomplete observation coverage. Controls excluded.</p>')
    keys = []
    for r in keyrows:
        o = summary_option(r)
        diagnostic = all(summary_gate(x)[0] != 'U' for x in rows if summary_option(x) == o)
        keys.append(r['_key'] + f' {o[2]} Hz' + (' (diagnostic: no admitted stochastic rows)' if diagnostic else ''))
    profiles = sorted({str(r.get('condition', {}).get('workload', {}).get('profile', 'unavailable')) + ' / ' +
                       str(r.get('condition', {}).get('workload', {}).get('observation_seconds', 'unavailable')) + ' s per session'
                       for r in rows})
    strata = sorted({str(r.get('caller', '?')) + ' / ' + str(r.get('direction', '?')) for r in rows})
    out.append('<p>Tested: ' + esc('; '.join(keys) or 'no saved throughput rows', roots) + '. ' +
               esc('; '.join(profiles), roots) + '. Caller / direction: ' + esc('; '.join(strata), roots) + '.</p>')
    stochastic = [r for r in rows if summary_class(r) is not None]
    precision = sum(bool(set(r.get('blocked_reasons', [])) & PRECISION_REASONS) for r in stochastic)
    if precision:
        n = summary_range(r.get('n') for r in stochastic if summary_gate(r)[0] == 'U')
        out.append(f'<p>Precision target unmet in {precision} stochastic rows; saved intervals remain usable (admitted n={n} independent seeds per cell). Failure-contaminated rows stay excluded.</p>')
    out.append('<p>Leader rule: admitted non-smoke n&gt;1, complete coverage, matching contracts, saved interval separation from every other eligible option in every class cell and caller/direction. Singleton means no comparison. Pointwise bounds give no simultaneous class-wide guarantee.</p>')
    names = set()
    for r in rows:
        aliases = {'m0lte.ardop': 'm0lte', 'ion hf': 'ion', 'aether hf': 'aether', 'opennmsmodem': 'opennms'}
        names.update(aliases.get(x.strip().lower(), x.strip().lower()) for x in summary_option(r)[1].split('/'))
    absent = [m for m in MODEMS if m not in names]
    from occupied_classes import CLASSES
    missing_bands = sorted(set(CLASSES.values()) - set(bands))
    out.append('<p>Not measured in this run: ' + esc(', '.join(absent), roots) +
               ('. Unmeasured occupied classes: ' + ', '.join(f'≤{b} Hz' for b in missing_bands) if missing_bands else '') +
               f'. <a href="{href}">Full report: exact cells, intervals, contracts, exclusions and source/build identities</a>. Mapping: operator-conditions/1.</p>')
    return ''.join(out) + '</main></body></html>'


def write_report(destination, runs, force=False, summary=False, full_report=None):
    destination = Path(destination).expanduser().absolute()
    protected = [p for run in runs for p in run.protected]
    for path in (destination, destination.resolve(), destination.parent.resolve()):
        if any(path.is_relative_to(p) for p in protected):
            raise Invalid('output is inside an input or containing throughput bundle')
    if destination.is_symlink():
        raise Invalid('output is a symlink')
    if destination.exists() and (not force or not destination.is_file()):
        raise Invalid('output exists; use --force for an existing report file')
    sibling = full_report or ('report-' + destination.name[len('summary-'):] if destination.name.startswith('summary-') else 'report.html')
    if summary and Path(sibling).name == destination.name:
        raise Invalid('full report link must differ from summary output')
    document = render_summary(runs, sibling) if summary else render(runs)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=destination.parent,
                                         prefix='.interop-report-', suffix='.tmp', delete=False) as f:
            temp = Path(f.name)
            if any(temp.resolve().is_relative_to(p) for p in protected):
                raise Invalid('temporary output is inside an input')
            f.write(document)
        os.replace(temp, destination)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, fromfile_prefix_chars='@')
    parser.add_argument('runs', nargs='+', metavar='RUN', type=Path,
                        help='run directories, or @FILE with one argument per line')
    parser.add_argument('--out', type=Path, default=Path('report.html'))
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--summary', action='store_true', help='one-page operator evidence projection')
    parser.add_argument('--full-report', help='relative sibling evidence file name (default: report-… for summary-…, otherwise report.html)')
    args = parser.parse_args(argv)
    try:
        runs = inputs(args.runs)
        write_report(args.out, runs, args.force, args.summary, args.full_report)
    except (Invalid, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        print('report: ' + neutral(str(exc), [Path(p).absolute() for p in args.runs]), file=sys.stderr)
        return 2
    print('Report written.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
