#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "${HFMODEM_INTEROP_PYTHON:-python3}" "$here/cli.py" "$@"
