#!/bin/bash
set -euo pipefail
# SeBS runs this in /mnt/function after installing the target wheel.
if [[ "${TARGET_ARCHITECTURE:-x64}" == "arm64" ]]; then
  target_machine=aarch64
else
  target_machine=x86_64
fi
if [[ "$(uname -m)" != "$target_machine" ]]; then
  echo "YARA build-time compilation requires a native target builder." >&2
  exit 1
fi
PYTHONPATH="$1:$PWD" python3 build_rules.py "$PWD"
