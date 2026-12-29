<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Digital voice

`hfinterop voice` measures how well speech gets through the bench channel.
It synthesizes a known script, sends it through one side's transmitter, the
channel and the other side's receiver, puts the received speech through a
speech recognizer and scores the transcript against the script.

Each pair is `TX:RX`. The kit declares three endpoints:

| Endpoint | Transmits | Receives |
| --- | --- | --- |
| `freedv` | FreeDV 3.0.0 RADE V2 | FreeDV 3.0.0 RADE V2, with its text channel |
| `ssb` | SSB, unprocessed: speech through a 300 to 2,700 Hz filter, peaking at -1 dBFS | the channel's audio as heard |
| `ssb-processed` | SSB, processed: the same filter, then compression, clipping and a second filter | the channel's audio as heard |

## Components

Setup fetches every component into `~/.cache/hfinterop-voice`
(`HFINTEROP_VOICE_CACHE` moves it), checks each archive and model against
[pins.toml](../voice/pins.toml) and builds there. The kit ships none of them.

| Component | Pin | Licence |
| --- | --- | --- |
| [FreeDV](https://github.com/freedv/freedv-gui) | v3.0.0 `51370aba18c97afb8668b13dcf81c2fb7cc26045`, which builds the two below | LGPL-2.1; its audio pipeline steps BSD-2-Clause |
| [freedv-backend](https://github.com/freedv/freedv-backend) | v2.0.0 `43761e38920012c790c4941e39e1b0b2a2cefd59` | BSD-2-Clause |
| [rade_c](https://github.com/freedv/rade_c) and the RADE V2 model | v2.0.0 `9d7a950dd6139d3a054a57a98aa19fae52471f6c`; radae model `250725` epoch 200, frame sync `250725a_ml_sync`, weight files checked by SHA-256 | BSD-2-Clause |
| [Opus](https://opus-codec.org) | 1.6.1 | BSD-3-Clause |
| [whisper.cpp](https://github.com/ggml-org/whisper.cpp) | v1.9.6 `96ec4d9823e9d0211944172da35f9f29134af990` | MIT |
| Whisper `small.en`, as `ggml-small.en.bin` | Hugging Face `ggerganov/whisper.cpp` at `5359861c` | MIT |
| [Piper](https://github.com/OHF-Voice/piper1-gpl) | piper-tts 1.9.2 and onnxruntime 1.32.0, every wheel hash in [piper.lock](../voice/piper.lock) | GPL-3.0-or-later, with espeak-ng; onnxruntime MIT |
| Piper voice `en_US-libritts_r-medium` | Hugging Face `rhasspy/piper-voices` at `6992629d` | repository MIT; LibriTTS-R data CC BY 4.0; fine-tuned from the lessac voice, whose Blizzard 2013 data has its own licence |

The FreeDV endpoint is [freedv_voice.cpp](../voice/freedv_voice.cpp), linked
with freedv-backend's audio pipeline. It drives FreeDV's RADE V2 transmit and
receive steps in 20 ms blocks, as FreeDV's TX and RX threads do, with FreeDV's
text channel, and ends each over as releasing PTT does. The rest of FreeDV
(its interface, rig control and reporting) is not involved.

## Setup

Setup needs `cmake`, a C and C++ compiler, Python 3.13 and network access. It
builds with two jobs.

```sh
hfinterop voice setup            # freedv, whisper and piper
hfinterop voice setup freedv
```

Each component writes `setup.json` with its pins, build commands, tools and
the SHA-256 of every product. A run refuses a component whose products or pins
changed since.

## Run

```sh
hfinterop voice run --out /tmp/voice --sentences 5 --replicates 2 \
    --condition clean --condition awgn/1@10 --condition watterson-poor-midlat/1@10
hfinterop voice results /tmp/voice
```

`--pair TX:RX` picks pairs (default `freedv:freedv`, `ssb:ssb` and
`ssb-processed:ssb-processed`),
`--voice` the voices, `--sentences` the first part of the script and
`--replicates` the channel realizations per condition. A condition is `clean`,
the channel's filter without noise, or `MODEL@SNR` with `awgn/1` or a
Watterson preset from [CHANNELS.md](../CHANNELS.md). `clean` has neither noise
nor fading, so it runs once whatever `--replicates` says.

## Script

The script is a contact of eight overs, five sentences each: calls, signal
reports, names, places and short sentences. Callsigns are spoken in the
phonetic alphabet, with a pause between letters. They are a Q, a digit and two or three letters, drawn from a
fixed seed. The ITU Radio Regulations (Appendix 42) allocate no call sign
series beginning with Q, which is set aside for the Q code, so none can belong
to a station.

Piper reads every line in four LibriTTS-R voices (readers 3922, 6544, 6701
and 3274) with its sampling noise off, so each voice says each line the same
way every run. Each over is one WAV: its sentences with 0.6 s between them, at
16 kHz, peaking at -1 dBFS.

## Channel and levels

A transmitter's peak power follows its envelope, the magnitude of the
analytic signal of its audio, so levels are set and measured there. Each
transmitter's audio reaches the channel with its envelope at the same peak:
0.12 times the square root of 2, the peak of the channel's 0.12 RMS reference
sine, whose envelope is flat. The SNR of a condition is therefore that sine's
SNR in 2,500 Hz, and a transmitter with a higher peak-to-average ratio, such
as SSB voice, gets less average power. This is a peak-power SNR, not directly
comparable with the average-power SNRs elsewhere on the bench. Every trial
records its transmitter's audio RMS, envelope RMS and peak-to-average ratio
(envelope peak over envelope RMS, over the whole over at 48 kHz), and how many
of its samples reached full scale; the table gives the mean ratio per pair.

SSB, processed, raises average power at the same peak the way a speech
processor does. After the 300 to 2,700 Hz filter:

| Stage | Setting |
| --- | --- |
| Compressor | feed-forward peak follower, attack 1 ms, release 50 ms; above -30 dB re the speech's peak, 4:1 |
| Clipper | envelope limited 15 dB below the compressed envelope's peak, phase kept |
| Splatter filter | after each clip: 300 to 2,700 Hz, linear phase, 16 ms long |
| Passes | clip and filter three times |

Clipping the envelope rather than the waveform is what an RF clipper does:
a waveform clip leaves the Hilbert-shifted half of the signal uncontrolled,
and the envelope overshoots once filtered. Each filter puts back some of the
peaks its clip took off, which the next pass takes again. These are ordinary
voice-processor values, not fitted to any result. They are in
`[tx.processing]` of [ssb-processed.toml](../voice/ssb-processed.toml), which
the result's endpoint declarations carry, and the table lists them under the
rows.

The channel is the bench's `hfinterop.channel/1`. Each over has its own
realization group, `voice/VOICE/overN`, so every pair meets the same noise and
fading for the same voice, over, condition and replicate. Each over has 0.5 s
of silence before and after it.

## Scoring

Transcript and script are folded alike before scoring: numbers become single
digits, a callsign written as `Q3FBX`, `Q3 FBX` or `Q-3-F-B-X` becomes its
phonetics, and the
recognizer's spellings of phonetic words (`Gulf`, `Alpha`, `Juliet`) become
the phonetic alphabet's; contractions are spelled out. The score is the word error rate over the over, and
for each callsign, report, name and place whether every one of its words came
through with nothing inserted.

RADE V2 carries a text channel: one BPSK data symbol in each modem frame,
about 25 bit/s. FreeDV LDPC-codes the text and repeats it for as long as the
over lasts. The FreeDV transmitter sends the over's own callsign there. The
result counts the overs whose callsign was decoded, the time it took, and any
other text decoded. Time to sync is when the receiver first reports sync,
measured from the start of the signal at its input; the result counts the
overs that never synced. Receivers without a text channel or sync report show
`n/a` in those columns.

The first row of each result, `clean speech`, is the recognizer on the
synthesized speech before any transmitter: the floor no pair can go below.
Word error rate is pooled within each voice and replicate, and the result gives
its mean, standard deviation and range across them. Differences within that
spread are not differences between pairs. The `inserted` column counts the
recognizer's words beyond the script, per script word: on noise it can
transcribe more words than were sent, which takes word error rate past 1.

## Results

A run directory holds the WAV at each step, `trials.jsonl` with every trial
(transcript, score, levels, channel receipt, receiver events and file hashes)
and `result.json` with the setup receipts, endpoint declarations and their
hashes, script hash, channel settings and the summary.

## Another implementation

An endpoint is a TOML file passed with `--endpoint`:

```toml
schema = "hfinterop.voice-endpoint/1"
name = "caracara"
describes = "hfmodem caracara RADE V2"

[tx]
command = ["hfmodem", "caracara", "tx", "{speech}", "{modem}", "--callsign", "{callsign}"]
speech_rate = 16000

[rx]
command = ["hfmodem", "caracara", "rx", "{modem}", "{speech}", "--events", "{events}"]
modem_rate = 8000
output = "wav"
sync = true
text_channel = true
```

The transmitter reads 16-bit mono speech at `speech_rate` and writes mono
modem audio at any rate. The receiver reads 16-bit mono modem audio at
`modem_rate` and writes speech as WAV, or, with `output = "text"`, its own
transcript to `{text}`, which is then scored without the recognizer. It may
write `{events}` as JSON: `sync`, a list of `{"at_s", "in_sync"}` changes, and
`text`, a list of `{"at_s", "text"}` decodes, times from the start of its
input. `sync = true` and `text_channel = true` declare which it reports.
`{python}`, `{kit}`, `{cache}` and `{endpoint}`, the declaration's own path, are
also available. Then

```sh
hfinterop voice run --out /tmp/voice --endpoint caracara.toml \
    --pair freedv:freedv --pair caracara:freedv --pair freedv:caracara --pair caracara:caracara
```

| Exit | Meaning |
| --- | --- |
| 0 | The run finished. |
| 2 | Setup, usage or an endpoint failed. |
