# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from sweep_backends import resolve, saturation_capability


def check_exclusion(protocol, kit, reason):
    descriptor = resolve(protocol, kit, 'adapter-default')
    contract = saturation_capability(protocol, kit, descriptor)
    assert contract['status'] == 'not-applicable'
    assert contract['reason_code'] == reason
    assert contract['reason'] == descriptor['reason']
    assert saturation_capability(protocol, kit, {})['reason_code'] == reason


def test_kestrel_throughput_reason():
    check_exclusion('vara', 'kestrel', 'kestrel-synchronous-tx-clock')


def test_kestrel_plan_excludes_without_failed_cell(monkeypatch):
    from throughput_plan import build_plans
    import sweep_backends
    original = sweep_backends.resolve
    def resolve_test(protocol, kit, surface, receipt=None):
        if kit == 'kestrel':
            return original(protocol, kit, surface, receipt)
        return original('vara', 'kestrel', surface, receipt)
    monkeypatch.setattr(sweep_backends, 'resolve', resolve_test)
    result = build_plans('characterize-hf/1', [
        dict(protocol=p, stations=[k], pairs=[[k,k]], bandwidths_hz=[500])
        for p,k in [('vara','kestrel'), ('ardop1','ardopcf')]],
        disk_budget=5000000000, root_seed='0'*32, smoke=True, smoke_cells=2)
    for plan in result['plans']:
        for cell in plan['cells']:
            assert cell['capability']['status'] == 'not-applicable'
            assert cell['capability']['reason_code'] == 'kestrel-synchronous-tx-clock'
            assert all(c['reason_code'] == 'kestrel-synchronous-tx-clock'
                       for c in cell['resolved']['flow_contracts'])
