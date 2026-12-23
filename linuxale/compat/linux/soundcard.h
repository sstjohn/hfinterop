/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Lets LinuxALE compile without OSS headers. The kit only decodes files. */
#ifndef HFINTEROP_SOUNDCARD_H
#define HFINTEROP_SOUNDCARD_H
#define AFMT_U8 0x08
#define AFMT_S16_LE 0x10
#define SNDCTL_DSP_SPEED 0UL
#define SNDCTL_DSP_STEREO 0UL
#define SNDCTL_DSP_SETFMT 0UL
#endif
