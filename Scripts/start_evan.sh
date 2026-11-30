#!/bin/bash
# Keep the real voice resident; use a persistent terminal or a service manager.
set -euo pipefail
voice_root="${CHOIR_VOICE_ROOT:?Set CHOIR_VOICE_ROOT to the directory containing voice-run-02 and cache}"
cache_root="${CHOIR_EVAN_CACHE:?Set CHOIR_EVAN_CACHE to a writable audio archive directory}"
script_dir="$(cd "$(dirname "$0")" && pwd)"
python_bin="${CHOIR_PYTHON:-$voice_root/venv/bin/python}"
if [[ -n "${CHOIR_RUNTIME_OVERLAY:-}" ]]; then
  export PYTHONPATH="$CHOIR_RUNTIME_OVERLAY${PYTHONPATH:+:$PYTHONPATH}"
fi
if [[ -n "${CHOIR_HOT_CACHE:-}" ]]; then
  set -- --hot-cache "$CHOIR_HOT_CACHE" --hot-cache-mb "${CHOIR_HOT_CACHE_MB:-128}" "$@"
fi
if [[ -n "${CHOIR_EVAN_LIBRARY:-}" ]]; then
  set -- --library "$CHOIR_EVAN_LIBRARY" "$@"
fi
set -- --voice-root "$voice_root" --cache "$cache_root" "$@"
export HF_HUB_OFFLINE=1
export TOKENIZERS_PARALLELISM=false
if [[ -n "${CHOIR_ISOLATED_RUNTIME:-}" ]]; then
  exec env PYTHONPATH= "$python_bin" -S -u "$script_dir/run_evan_isolated.py" --runtime "$CHOIR_ISOLATED_RUNTIME" "$@"
fi
exec "$python_bin" -u "$script_dir/evan_server.py" "$@"
