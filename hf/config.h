/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
/* Stands in for autoconf's config.h: configure insists on GTK, which a
   headless hfkernel never links. Values are what configure finds on
   Debian, minus ALSA and real-time scheduling. */
#define PACKAGE_VERSION "0.8"
#define HAVE_BITTYPES 1
#define HAVE_SYS_TIME_H 1
#define TIME_WITH_SYS_TIME 1

/* main.c and msg.c each honour a different one of these. */
#define DISABLE_REALTIME 1
#define NOREALTIME 1
