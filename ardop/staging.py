# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Checked, narrow platform/scheduling edits in disposable source copies."""
from pathlib import Path


def replace(path, old, new):
    text=path.read_text()
    if text.count(old)!=1: raise RuntimeError(f'patch anchor differs: {path.name}: {old!r}')
    path.write_text(text.replace(old,new))


def m0lte(source):
    path=Path(source)/'src/M0LTE.Ardop/Host/ArdopHostTnc.cs'
    replace(path,'System.Threading.Channels.Channel.CreateUnbounded<TxItem>()', 'System.Threading.Channels.Channel.CreateUnbounded<TxItem>(new UnboundedChannelOptions { AllowSynchronousContinuations = true, SingleReader = true, SingleWriter = true })')
    replace(path,'_txWorker = Task.Run(TransmitWorkerAsync);','_txWorker = TransmitWorkerAsync();')
    replace(path,'public Func<short[], Task>? Transmitter { get; set; }',
            'public Func<short[], Task>? Transmitter { get; set; }\n    public Action<byte>? BenchFrame { get; set; }\n    public Func<int, CancellationToken, Task> BenchDelay { get; set; } = Task.Delay;')
    replace(path,'await transmitter(audio).ConfigureAwait(false);',
            'BenchFrame?.Invoke((item.EngineRequest?.EncodedFrame ?? item.EncodedFrame)?[0] ?? 0);\n                await transmitter(audio).ConfigureAwait(false);')
    replace(path,'await Task.Delay((int)Math.Min(wait, 30_000), _stopping.Token)',
                 'await BenchDelay((int)Math.Min(wait, 30_000), _stopping.Token)')
    # Count native queued/current frame storage without changing queue ownership.
    replace(path, 'private readonly Channel<TxItem> _txQueue',
            'public long BenchStorage { get; private set; }\n    private bool BenchQueue(TxItem item) {\n        long size = (item.Audio?.LongLength ?? 0)*2 + (item.EngineRequest?.EncodedFrame.LongLength ?? item.EncodedFrame?.LongLength ?? 0);\n        BenchStorage += size;\n        if (BenchStorage > 67108864) throw new InvalidOperationException("native encoded storage bound");\n        bool accepted = _txQueue.Writer.TryWrite(item);\n        if (!accepted) BenchStorage -= size;\n        return accepted;\n    }\n    private readonly Channel<TxItem> _txQueue')
    text=path.read_text()
    # Leave the helper's own write intact; replace only native TxItem producers.
    if text.count('_txQueue.Writer.TryWrite(new TxItem(') != 3:
        raise RuntimeError('native transmit producer inventory differs')
    path.write_text(text.replace('_txQueue.Writer.TryWrite(new TxItem(', 'BenchQueue(new TxItem('))
    replace(path, 'item.Done?.TrySetResult();',
            'BenchStorage -= (item.Audio?.LongLength ?? 0)*2 + (item.EngineRequest?.EncodedFrame.LongLength ?? item.EncodedFrame?.LongLength ?? 0);\n            item.Done?.TrySetResult();')
    # All continuations in this host object must return to the barrier-owned context.
    text=path.read_text();count=text.count('.ConfigureAwait(false)')
    if count!=10: raise RuntimeError(f'async continuation inventory differs: {count}')
    path.write_text(text.replace('.ConfigureAwait(false)',''))

    engine=Path(source)/'src/M0LTE.Ardop/Arq/ArdopArqEngine.cs'
    replace(engine, 'private byte[]? _lastTx;',
            'private byte[]? _lastTx;\n    public long BenchRetainedBytes => _lastTx?.LongLength ?? 0;')
