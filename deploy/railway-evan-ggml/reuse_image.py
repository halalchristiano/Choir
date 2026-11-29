"""Reuse the verified native model image; apply only hash-verified benchmark sources."""
import hashlib
import os
from pathlib import Path
import subprocess
import urllib.request
COMMIT='fa571b2'
CHECKS={'patch_engine.py': '709f08ed1e984135ea40abb656dc94587a22dea2cd120d0c03615a7d7b7acdec', 'benchmark.cpp': 'f80b19d07ef88c859a0f45e58fbc9f88b26f4afe2fea76aecbccbc31a2036cc7', 'run.py': '2a4d8d311518d27cd6dbf7ea2a4e55d61fc64324e65561c61f0c8ce883eeb768'}
for name,expected in CHECKS.items():
    url=f'https://raw.githubusercontent.com/halalchristiano/Choir/{COMMIT}/deploy/railway-evan-ggml/{name}'
    payload=urllib.request.urlopen(url,timeout=30).read()
    if hashlib.sha256(payload).hexdigest()!=expected:raise RuntimeError('Benchmark source hash mismatch')
    (Path('/native')/name).write_bytes(payload)
# Restore only known benchmark-patched files in this private disposable image.
subprocess.run(['git','-C','/engine','restore','--source=134251fbf573036f4aebb0a2283a4fbfe7c31633','--',
    'src/qwen3_tts.h','src/qwen3_tts.cpp','src/audio_tokenizer_decoder.h',
    'src/audio_tokenizer_decoder.cpp','src/tts_transformer.h','CMakeLists.txt'],check=True)
subprocess.run(['python','/native/patch_engine.py'],check=True)
if os.environ.get('EVAN_NATIVE_HOST_TUNE') == '1':
    # Diagnostic only: compile on the same host that executes the benchmark.
    # Never redistribute this host-specific binary as a portable image.
    for line in Path('/proc/cpuinfo').read_text().splitlines():
        if line.startswith(('model name', 'flags')):
            print(line, flush=True)
        if not line.strip():
            break
    subprocess.run(['cmake','-S','/engine/ggml','-B','/engine/ggml/build',
                    '-DCMAKE_BUILD_TYPE=Release','-DGGML_NATIVE=ON',
                    '-DGGML_METAL=OFF','-DGGML_CUDA=OFF',
                    '-DGGML_BUILD_TESTS=OFF','-DGGML_BUILD_EXAMPLES=OFF'],check=True)
    subprocess.run(['cmake','--build','/engine/ggml/build','-j4'],check=True)
subprocess.run(['cmake','-S','/engine','-B','/engine/build','-DCMAKE_BUILD_TYPE=Release','-DQWEN3_TTS_COREML=OFF'],check=True)
subprocess.run(['cmake','--build','/engine/build','--target','evan-native-benchmark','-j4'],check=True)
subprocess.run(['python','-u','/native/run.py'],check=True)
