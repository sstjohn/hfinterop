/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include <stdio.h>
#include <stdlib.h>

int __real_ftx_message_decode(const unsigned char *message, void *hashes, char *text);

int __wrap_ftx_message_decode(const unsigned char *message, void *hashes, char *text)
{
    int status = __real_ftx_message_decode(message, hashes, text);
    FILE *out = fopen(getenv("WEAK_SIGNAL_BITS"), "a");
    if (!out)
        abort();
    for (int i = 0; i < 10; i++)
        fprintf(out, "%02x", message[i]);
    fprintf(out, " %d\n", status);
    fclose(out);
    return status;
}
