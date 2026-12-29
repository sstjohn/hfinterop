<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Pinned upstream seams

All paths and line numbers below refer to Data2G **v1.0.0-beta4**, commit
`ed910284f53592f286f74bbf2b9516fc6ce95e19`. Both built source copies remain
unchanged. These are entry points and definitions used directly by the adapter,
its native probes, reference driver or source-contract checks; implementation
internals remain covered by the complete pinned inventory.

| Upstream file:line | Reliance |
| --- | --- |
| `LICENSE:1`, `LICENSE_exception:1` | Artistic-2.0 and interface permission text retained in source copies. |
| `native/CMakeLists.txt:26`, `:34`, `:43`, `:108`, `:118`, `:219` | CMake/C++20 requirements, core target, system zlib and optional device dependencies. |
| `native/core/generated/config.hpp:13`, `:106` | HF sample rate and compiled OFDM inventory. |
| `native/core/arq/engine.hpp:159`, `:160`, `:165`, `:173`, `:174` | Synchronous configuration, zero PTT delay, whole-burst TX, unlimited DD budget. |
| `native/core/arq/engine.hpp:259`, `:275`, `:304`, `:306` | Complete block step, native TX notifications, sample clock and host command timestamp seam. |
| `native/core/arq/engine.cpp:344`, `:384` | Seeded engine and session RNGs, native GearPolicy and advertised 1 s turnaround. |
| `native/core/arq/engine.cpp:776`, `:908`, `:917`, `:1060` | Synchronous receiver/session processing, block-end event time and native TX completion. |
| `native/core/arq/engine.cpp:1560`, `:1588` | Null DD budget bypasses elapsed-time gating; DEBUG decode durations are excluded from INFO journals. |
| `native/core/arq/engine.cpp:586`, `:597`, `:624`, `:1861` | Open ID/CQ controls, native identification and complete keydown rendering. |
| `native/core/host/host.hpp:76`, `:80`, `:87`, `:88`, `:98` | Device-free Host, command/data input, step notifications and zero BUFFER credit. |
| `native/core/host/host.cpp:458`, `:469`, `:487`, `:560` | Native admission, aggregate queue projection, delivery and plain BUFFER accounting. |
| `native/core/arq/session.hpp:33`, `:97`, `:103`, `:190` | Actual reply-start extension, session constructor turnaround and aggregate ownership. |
| `native/core/arq/session.cpp:158`, `:186`, `:261`, `:411` | Host writes, native polling, reply timers and host-byte queue counts. |
| `native/core/arq/link.hpp:80`, `:197`, `:207`, `:240`, `:373` | Fixture policy seam, host-byte projection, native Station construction and writes. |
| `native/core/arq/link.cpp:54`, `:64`, `:108`, `:374` | Record framing, ACK retirement, codeword ownership and complete native round construction. |
| `native/core/arq/modes.hpp:37`, `:41` | Native cap codes and enabled-mode selection. |
| `native/core/arq/modes.cpp:83`, `:109`, `:115`, `:117`, `:121`, `:125`, `:170` | Mode inventory, durations, payload/control capacity, control limits, RV cycle and allowed ladder. |
| `native/core/arq/policy.hpp:25`, `:61`, `:74`, `native/core/arq/policy.cpp:100`, `:574` | Every size hint and duplication choice, the robust connect, fast and wide modes; native adaptive live policy. |
| `native/core/arq/burst.hpp:44`, `:50`, `:66` | Native slots, masks, RVs, cap and nod wire objects; whether an OFDM burst carries the universal front. |
| `native/core/arq/phy.hpp:76`, `:82`, `native/core/arq/phy.cpp:163`, `:248` | Native waveform renderer and full-scale output, including nods. |
| `native/core/arq/frames.hpp:182`, `:184` | Native CQ and ID payload constructors. |
| `native/core/arq/nod.hpp:19`, `:34` | Complete meaning inventory and keyed direction/sequence family. |
| `native/core/arq/tx_buffer.hpp:28`, `:29`, `:30` | Complete keydown size, readiness and immutable PCM view. |
| `native/core/util/pool.hpp:18`, `native/core/util/pool.cpp:163` | One native arithmetic thread; no asynchronous decoder work escapes a step. |
| `tests/test_engine.py:21`, `:39` | Two-engine PCM-only connect/exchange/disconnect reference pattern. |
| `data2g/config.py:51`, `data2g/arq/engine.py:1`, `data2g/arq/session.py:52` | Python package's clock and its reply-start constant. |
| `docs/arq.md:744`, `:748` | Advertised turnaround and documented reply-window description. |

The pinned document says `t_turn + 1 s`. The pinned C++ and Python implementations
both use `t_turn + REPLY_START_S`, with `REPLY_START_S=2.5 s`. The kit retains
the implementation, including its native reply-hold and disconnect extensions.
The documentation-only value is separately classified in the rig record.

The feeder demand uses `tx.queued().first` in **host bytes**. `tx.unsent()`
counts framed stream bytes, including the record length octets, and cannot
serve as host credit or application demand. Compression remains disabled in
both the adapter and every native reference/probe process.

The conservative per-mode rate ceiling doubles the greater of native data and
control payload capacity per shortest codeword duration. This allows the final
inline codeword while omitting all header, control, turnaround and retry costs;
it is an admission bound derived from source geometry.
