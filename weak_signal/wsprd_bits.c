/* SPDX-License-Identifier: AGPL-3.0-only */
/* SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) */
#include <stdio.h>
#include <stdlib.h>

int unpk_(signed char *message, char *hashes, char *locators, char *text, char *callsign);

int weak_signal_unpk(signed char *message, char *hashes, char *locators, char *text, char *callsign)
{
    int hidden = unpk_(message, hashes, locators, text, callsign);
    FILE *out = fopen(getenv("WEAK_SIGNAL_BITS"), "a");
    if (!out)
        abort();
    for (int i = 0; i < 7; i++)
        fprintf(out, "%02x", (unsigned char)message[i]);
    fprintf(out, " %d %s\n", hidden, text);
    fclose(out);
    return hidden;
}
