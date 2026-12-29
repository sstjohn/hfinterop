# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Synthesize a job's lines with Piper; runs in the Piper environment setup prepares.

The job is JSON: model, config, threads, noise_scale, noise_w_scale and lines,
each with speaker, text and out. Each line becomes 16-bit mono WAV at the voice's rate.
"""
import json
import sys
import wave

import onnxruntime
from piper_tts import PiperConfig, PiperVoice, SynthesisConfig


def main(path):
    job = json.loads(open(path).read())
    options = onnxruntime.SessionOptions()
    # One thread per op and a fixed graph keep the samples the same from run to run.
    options.intra_op_num_threads = options.inter_op_num_threads = job['threads']
    options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
    session = onnxruntime.InferenceSession(job['model'], sess_options=options, providers=['CPUExecutionProvider'])
    voice = PiperVoice(session=session, config=PiperConfig.from_dict(json.loads(open(job['config']).read())))
    for line in job['lines']:
        config = SynthesisConfig(speaker_id=line['speaker'], noise_scale=job['noise_scale'],
                                 noise_w_scale=job['noise_w_scale'], normalize_audio=False)
        with wave.open(line['out'], 'wb') as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(voice.config.sample_rate)
            for chunk in voice.synthesize(line['text'], config):
                out.writeframes(chunk.audio_int16_bytes)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1]))
