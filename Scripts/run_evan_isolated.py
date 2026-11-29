#!/usr/bin/env python3
"""Start the MLX worker from a supplied isolated dependency directory.

Invoke with Python -S. The directory must contain the MLX/tokenizer dependencies
and their distribution metadata, but no torch. Existing native libraries can
be symlinked instead of copied. This does not modify the source environment.
"""
import argparse
import importlib.util
from pathlib import Path
import runpy
import sys

if not sys.flags.no_site:
    raise SystemExit('Use python -S to keep unrelated site-packages out of this worker')
p = argparse.ArgumentParser(description=__doc__, add_help=False)
p.add_argument('--runtime', required=True, type=Path)
a, remaining = p.parse_known_args()
runtime = a.runtime.resolve()
if not runtime.is_dir(): raise SystemExit('Runtime directory does not exist')
sys.path.insert(0, str(runtime))
if importlib.util.find_spec('torch') is not None:
    raise SystemExit('The isolated MLX runtime must not expose torch')
sys.argv = [str(Path(__file__).with_name('evan_server.py')), *remaining]
runpy.run_path(sys.argv[0], run_name='__main__')
