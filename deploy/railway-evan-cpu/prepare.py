"""Prepare a private Railway upload directory; never puts voice weights in Git."""
import argparse
import hashlib
from pathlib import Path
import shutil

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--voice-root',type=Path,required=True)
p.add_argument('--output',type=Path,required=True)
a=p.parse_args()
repo=Path(__file__).resolve().parents[2]
out=a.output.resolve()
if out==repo or repo in out.parents:
    p.error('Use a private output directory outside the repository')
if out.exists():p.error('Choose a new output directory')
source=a.voice_root/'voice-run-02'
if hashlib.sha256((source/'best.safetensors').read_bytes()).hexdigest()!='96e1746c34d634a4cc2a60a90cd91697de67aa846029af2823867480037c969b':
    p.error('Saved Evan adapter identity mismatch')
(out/'Scripts').mkdir(parents=True,mode=0o700)
(out/'voice').mkdir(mode=0o700)
for name in ('benchmark_evan_cpu.py','voice_finetune_mlx.py','evan_cache.py','evan_cpu_transformer.py'):
    shutil.copyfile(repo/'Scripts'/name,out/'Scripts'/name)
for name in ('best.safetensors','speaker.safetensors'):
    shutil.copyfile(source/name,out/'voice'/name)
shutil.copyfile(Path(__file__).with_name('Dockerfile'),out/'Dockerfile')
(out/'.dockerignore').write_text('**/__pycache__\n.git\n')
print('Prepared private upload context:',out)
