#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
set -euo pipefail
here=$(cd -P -- "$(dirname -- "$0")" && pwd -P)
exec "${HFMODEM_INTEROP_PYTHON:-python3}" "$here/cli.py" "$@"
