"""Prepare private native-engine build context; never commit voice/model artifacts."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--voice-root',type=Path,required=True)
p.add_argument('--output',type=Path,required=True)
a=p.parse_args();here=Path(__file__).resolve().parent;repo=here.parents[1]
subprocess.run([sys.executable,str(here.parent/'railway-evan-cpu/prepare.py'),
                '--voice-root',str(a.voice_root),'--output',str(a.output)],check=True)
shutil.copy2(repo/'Scripts/export_evan_gguf.py',a.output/'Scripts/export_evan_gguf.py')
shutil.copy2(repo/'Scripts/evan_shared_cache.py',a.output/'Scripts/evan_shared_cache.py')
shutil.copytree(here,a.output/'native',ignore=shutil.ignore_patterns('__pycache__'))
shutil.copy2(here/'Dockerfile',a.output/'Dockerfile')
