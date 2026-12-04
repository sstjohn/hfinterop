# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""I/O-only extraction: preserve native parser, ARQ/carousel and PCM workers."""

def stage(source):
    p=source/'data_interfaces/tcp_interfaces.c';text=p.read_text()
    anchor='    if (pthread_create(&tid[0], NULL, arq_reactor_thread, (void *)&arq_tcp_base_port_cfg) != 0)'
    assert text.count(anchor)==1
    # No listener/reactor, broadcast socket, telemetry or decoded-frame cable.
    text=text.replace(anchor,'    return EXIT_SUCCESS; /* IPC owns host I/O; no sockets. */\n'+anchor)
    text += r'''
/* IPC transport over the exact native CR parser and native notification ring. */
void hfi_command(const uint8_t *p, size_t n) {
    static char line[TCP_BLOCK_SIZE + 1]; static int used;
    atomic_store(&host_holds_tnc, true);
    process_control_bytes(line, &used, p, (ssize_t)n);
}
ssize_t hfi_control_write(uint8_t *data, size_t len) {
    return tnc_txq && TNC_TXQ_PUT(tnc_txq,data,len)==0 ? (ssize_t)len : -1;
}
size_t hfi_events(uint8_t *out, size_t cap) {
    size_t n = size_buffer(tnc_txq); if (n > cap) n = cap;
    return n && read_buffer(tnc_txq,out,n)==0 ? n : 0;
}
'''
    p.write_text(text)
    p=source/'data_interfaces/net.c';net=p.read_text()
    anchor='ssize_t tcp_write(int port_type, uint8_t *buffer, size_t tx_size)\n{'
    assert net.count(anchor)==1
    net=net.replace(anchor,anchor+'\n    extern ssize_t hfi_control_write(uint8_t *, size_t);\n    if (port_type == CTL_TCP_PORT) return hfi_control_write(buffer, tx_size);')
    p.write_text(net)
    p=source/'datalink_arq/arq.c'
    text=p.read_text()+r'''
/* Observe host queue separately from native outstanding storage. No credit
 * inferred from BUFFER, provisional keepalives or harness delivery. */
void hfi_flow(uint64_t *out) {
    pthread_mutex_lock(&g_sess_lock);
    pthread_mutex_lock(&g_app_tx_mtx);
    out[0]=size_buffer(g_app_tx_buf);
    out[1]=circular_buf_free_size(g_app_tx_buf);
    out[2]=APP_TX_BUF_SIZE;
    pthread_mutex_unlock(&g_app_tx_mtx);
    out[3]=g_sess.tx_inflight_bytes;
    out[4]=g_sess.car_active;
    out[5]=atomic_load(&g_payload_sent);
    out[6]=atomic_load(&g_payload_written);
    pthread_mutex_unlock(&g_sess_lock);
}
'''
    # Use the existing session lock function names, checked at setup.
    assert 'g_sess_lock' in text
    p.write_text(text)
