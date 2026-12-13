# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Read-only application ownership at a parked native sample boundary."""
from throughput_workload import HIGH

FIELDS = ('ring_pending', 'ring_free', 'native_arq', 'bus_submitted',
          'admitted', 'framed', 'write_errors', 'application_capacity',
          'carousel_capacity', 'bus_payload_capacity', 'bridge_copy_capacity')


class Accounting:
    def __init__(self):
        self.previous = dict.fromkeys(('bus_submitted', 'admitted', 'framed', 'retired'), 0)

    def observe(self, values, *, sample, reserved=0, command_bytes=0):
        if len(values) != len(FIELDS):
            raise ValueError('native flow field inventory differs')
        row = dict(zip(FIELDS, values))
        if any(type(v) is not int or v < 0 for v in (*values, reserved, command_bytes)):
            raise ValueError('invalid native flow count')
        if row['write_errors']:
            raise ValueError('native payload ring write failed')
        bus = row['bus_submitted']-row['admitted']
        retired = row['admitted']-row['ring_pending']-row['native_arq']
        if (bus < 0 or retired < 0 or row['framed'] > row['admitted']
                or row['native_arq'] > row['framed']
                or row['ring_pending']+row['ring_free'] != row['application_capacity']):
            raise ValueError('inconsistent native flow conservation')
        current = {k: row[k] for k in ('bus_submitted', 'admitted', 'framed')} | dict(retired=retired)
        if any(current[k] < v for k, v in self.previous.items()):
            raise ValueError('native ownership counter moved backwards')
        pending = row['ring_pending']+bus+reserved
        if pending > HIGH:
            raise ValueError('aggregate host pending exceeds shared limit')
        self.previous = current
        return row | dict(sample=sample, host_pending=pending, host_reserved=reserved+bus,
                          native_free=min(HIGH-pending, max(0, row['ring_free']-bus-reserved)),
                          retired=retired, bus_pending=bus, python_reserved=reserved,
                          command_bytes=command_bytes, atomic_aggregate=True,
                          # Inventory only; temporary transport copies, encoded
                          # TX queues and PCM still need separate qualification.
                          observed_store_capacity_bytes=row['application_capacity']+row['carousel_capacity']+
                          row['bus_payload_capacity']+row['bridge_copy_capacity']+HIGH,
                          copy_accounting_complete=False,
                          throughput_eligible=False)


def stage_flow(source, replace_once):
    """Instrumentation only: record exact successful native ownership changes.

    This is installed solely in the cooperative candidate. No OS worker can
    mutate the observation. Native read-only getters must acquire their locks
    without parking; the observer never dispatches work to make a lock available.
    """
    path = source/'datalink_arq/arq.c'
    replace_once(path, '#define APP_TX_BUF_SIZE (64 * 1024)',
                 '#define APP_TX_BUF_SIZE (64 * 1024)\n'
                 'static uint64_t hfi_submitted, hfi_admitted, hfi_framed, hfi_write_errors;')
    replace_once(path, '        atomic_fetch_add(&g_payload_sent, 1);',
                 '        atomic_fetch_add(&g_payload_sent, 1);\n'
                 '        hfi_submitted += len;')
    replace_once(path, '        write_buffer(g_app_tx_buf, payload.data, payload.len);',
                 '        int hfi_rc = write_buffer(g_app_tx_buf, payload.data, payload.len);\n'
                 '        if (hfi_rc == 0) hfi_admitted += payload.len;\n'
                 '        else hfi_write_errors++;')
    replace_once(path, '    pthread_mutex_unlock(&g_app_tx_mtx);\n    return n;\n}\n\nstatic bool cb_crypto_negotiate',
                 '    if (n > 0) hfi_framed += (uint64_t)n;\n'
                 '    pthread_mutex_unlock(&g_app_tx_mtx);\n    return n;\n}\n\nstatic bool cb_crypto_negotiate')
    with path.open('a') as out:
        out.write(r'''
/* Frozen observation for the sample owner only. Never use the host BUFFER
 * display: stopped carousel blocks are still retained until native retirement. */
void hfi_sample_flow(uint64_t *out) {
    out[0] = size_buffer(g_app_tx_buf);
    out[1] = circular_buf_free_size(g_app_tx_buf);
    out[2] = g_sess.car_active && g_sess.car ? car_tx_inflight(g_sess.car) : 0;
    out[3] = hfi_submitted;
    out[4] = hfi_admitted;
    out[5] = hfi_framed;
    out[6] = hfi_write_errors;
    out[7] = APP_TX_BUF_SIZE;
    out[8] = sizeof(car_t);
    out[9] = ARQ_CH_CAP_TCP_PAYLOAD * sizeof(arq_bytes_msg_t);
    out[10] = sizeof(arq_bytes_msg_t);
}
''')
