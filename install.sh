#!/usr/bin/env bash
# Install into the vLLM interpreter and initialize this container's baseline.
set -eu
python_bin=${PYTHON:-python3}
if [ "$#" -eq 0 ]; then
    tmp=$(mktemp -d)
    trap 'rm -f -- "$wheel"; rmdir -- "$tmp"' EXIT
    wheel="$tmp/benchvision_dump-0.6.12-py3-none-any.whl"
    curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' \
        "https://github.com/coder-fny/benchvision-dump/releases/download/v0.6.12/${wheel##*/}?sha256=de385a8353cf" -o "$wheel"
    "$python_bin" - "$wheel" <<'PYTHON'
import hashlib, pathlib, sys
expected = "de385a8353cfbaa38e938c331bb693b3c5fc32d0c02c53d5801c87a2c174f200"
if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() != expected:
    sys.exit("BenchVision wheel SHA-256 mismatch. Installation stopped.")
PYTHON
else
    wheel=$1
    shift
fi
if [ "$#" -eq 0 ]; then
    "$python_bin" -m pip install --no-deps --no-cache-dir --force-reinstall "$wheel"
    "$python_bin" -m benchvision_dump.cli status
elif [ "$#" -eq 2 ] && [ "$1" = --target ]; then
    "$python_bin" -m pip install --no-index --no-deps --no-cache-dir --target "$2" "$wheel"
    PYTHONPATH="$2${PYTHONPATH:+:$PYTHONPATH}" "$python_bin" -m benchvision_dump.cli status
else
    echo 'Usage: bash install.sh WHEEL_OR_URL [--target DIRECTORY]' >&2
    exit 2
fi
