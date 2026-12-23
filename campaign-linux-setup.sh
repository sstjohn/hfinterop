#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
# Debian 13 ARM64: clean checkout, new state directory; sudo only for OS packages.
set -euo pipefail
[[ $(uname -s) == Linux && $(uname -m) == aarch64 ]] || {
  echo 'The admitted ARDOP targets require Linux ARM64.' >&2; exit 2;
}
apt=(apt-get)
if [[ $EUID != 0 ]]; then apt=(sudo apt-get); fi
[[ $# == 1 ]] || { echo 'usage: bash campaign-linux-setup.sh STATE_DIRECTORY' >&2; exit 2; }
bench=$(cd -- "$(dirname -- "$0")" && pwd -P)
mkdir -- "$1"
state=$(cd -- "$1" && pwd -P)
export DEBIAN_FRONTEND=noninteractive
"${apt[@]}" update
"${apt[@]}" install -y --no-install-recommends \
  ca-certificates git curl build-essential clang pkg-config rustc cargo \
  python3.13 python3.13-venv python3.13-dev libffi-dev libssl-dev \
  libportaudio2 libicu76 zlib1g
python3.13 -m venv "$state/venv"
python="$state/venv/bin/python"
export HFMODEM_TREE="$state/hfmodem"
export HFMODEM_INTEROP_CACHE="$state/cache" HFMODEM_C2_CACHE="$state/c2"
export HFINTEROP_DOTNET="$state/dotnet/dotnet" MPLCONFIGDIR="$state/mpl"
export HFMODEM_INTEROP_PYTHON="$python" PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export NUMBA_NUM_THREADS=1 RAYON_NUM_THREADS=1

git init "$HFMODEM_TREE"
git -C "$HFMODEM_TREE" remote add origin https://github.com/sstjohn/hfmodem
# Shrike resolves its release tag in this checkout at setup and at run time.
git -C "$HFMODEM_TREE" fetch --depth 1 origin tag v0.9.1
git -C "$HFMODEM_TREE" checkout --detach v0.9.1
[[ $(git -C "$HFMODEM_TREE" rev-parse 'HEAD^{commit}') == 6ac520fa77b3c79ee071fe0a5d78a8ee177afd54 ]]
"$python" -m pip install 'setuptools>=77' 'setuptools-rust>=1.9' wheel
"$python" -m pip install -e "$HFMODEM_TREE/packages/hfhost" \
  -e "$HFMODEM_TREE/packages/creance" -e "$HFMODEM_TREE/packages/hfmodem" \
  -e "$bench[test]"

# The managed SDK archive and every ARDOP source and package are pinned by digest.
"$python" - "$bench" "$state" <<'PY'
import hashlib, json, pathlib, subprocess, sys, urllib.request
bench, state = map(pathlib.Path, sys.argv[1:])
pin = json.loads((bench / 'ardop/sdk.json').read_text())['archives']['linux-arm64']
archive = state / 'dotnet.tar.gz'
with urllib.request.urlopen(pin['url'], timeout=120) as source, archive.open('wb') as target:
    import shutil
    shutil.copyfileobj(source, target)
if hashlib.sha512(archive.read_bytes()).hexdigest() != pin['sha512']:
    raise SystemExit('SDK archive digest differs')
(state / 'dotnet').mkdir()
subprocess.run(['tar', '-xzf', str(archive), '-C', str(state / 'dotnet')], check=True)
archive.unlink()
PY
cd -- "$bench"
"$python" shrike/cli.py setup
hf_pin=$("$python" -c 'from hf.build import COMMIT; print(COMMIT)')
git init "$state/hf"
git -C "$state/hf" remote add origin https://github.com/DavidGriffith/hf
git -C "$state/hf" fetch --depth 1 origin "$hf_pin"
git -C "$state/hf" checkout --detach FETCH_HEAD
"$python" hf/cli.py setup "$state/hf"
# Besra's v0.9.2 pin has no demand review.
for kit in ardopcf m0lte; do
  "$python" ardop/cli.py setup "$kit"
done

# Persist the exact environment because source/build receipts bind runtime paths.
{
  for name in HFMODEM_TREE HFMODEM_INTEROP_CACHE HFMODEM_C2_CACHE \
    HFINTEROP_DOTNET HFMODEM_INTEROP_PYTHON MPLCONFIGDIR PYTHONDONTWRITEBYTECODE \
    OMP_NUM_THREADS OPENBLAS_NUM_THREADS MKL_NUM_THREADS NUMBA_NUM_THREADS RAYON_NUM_THREADS; do
    printf 'export %s=%q\n' "$name" "${!name}"
  done
} > "$state/environment.sh"
echo "Builds prepared. Source $state/environment.sh; qualify on this instance before freezing a campaign."
