"""Private image bootstrap for paired CPU decoder tests; no model re-export."""
import hashlib,subprocess,urllib.request
from pathlib import Path
COMMIT='724e3281f143771565202464f027e79c4858682e'
CHECKS={'deploy/railway-evan-ggml/patch_engine.py': '709f08ed1e984135ea40abb656dc94587a22dea2cd120d0c03615a7d7b7acdec', 'deploy/railway-evan-ggml/patch_cpu_blas.py': '0125f5ee9e9ee1dbde45dd0d04c212f481f00a417d1e72af144bd6ce8f38ef68', 'deploy/railway-evan-ggml/benchmark.cpp': '4b349c23a8e3a1e493927ce6e3635e617b9bb5765d150bf58f5e4d781e998c9b', 'deploy/railway-evan-ggml/compare_cpu.py': 'f45bc4094bdb55eb4258a46bfe11768cd512525c1676d1ddc99a96cf704ac70c', 'Scripts/evan_cache.py': '5f2a0fed6141feda978d8ea14dcaa6f92dafdc69d3c76778ca0b91da04c5ae94', 'Scripts/evan_shared_cache.py': '9d29cea7051f9d3f7786b7f17893e7b4c352ed77c3402c989b59742a7b492848'}

for name,expected in CHECKS.items():
    payload=urllib.request.urlopen(f'https://raw.githubusercontent.com/halalchristiano/Choir/{COMMIT}/{name}',timeout=30).read()
    if hashlib.sha256(payload).hexdigest()!=expected:raise RuntimeError('Source checksum mismatch')
    (Path('/native')/Path(name).name).write_bytes(payload)
subprocess.run(['git','-C','/engine','restore','--source=134251fbf573036f4aebb0a2283a4fbfe7c31633','--',
    'src/qwen3_tts.h','src/qwen3_tts.cpp','src/audio_tokenizer_decoder.h',
    'src/audio_tokenizer_decoder.cpp','src/tts_transformer.h','CMakeLists.txt'],check=True)
subprocess.run(['python','/native/patch_engine.py'],check=True)
subprocess.run(['python','/native/patch_cpu_blas.py'],check=True)
subprocess.run(['apt-get','update','-qq'],check=True)
subprocess.run(['apt-get','install','-y','--no-install-recommends','libopenblas-dev=0.3.21+ds-4','pkg-config'],check=True)
subprocess.run(['cmake','-S','/engine/ggml','-B','/engine/ggml/build',
    '-DCMAKE_BUILD_TYPE=Release','-DGGML_NATIVE=OFF','-DGGML_METAL=OFF','-DGGML_CUDA=OFF',
    '-DGGML_BLAS=ON','-DGGML_BLAS_VENDOR=OpenBLAS','-DGGML_BUILD_TESTS=OFF','-DGGML_BUILD_EXAMPLES=OFF'],check=True)
subprocess.run(['cmake','--build','/engine/ggml/build','-j4'],check=True)
subprocess.run(['cmake','-S','/engine','-B','/engine/build','-DCMAKE_BUILD_TYPE=Release','-DQWEN3_TTS_COREML=OFF'],check=True)
subprocess.run(['cmake','--build','/engine/build','--target','evan-native-benchmark','-j4'],check=True)
subprocess.run(['python','-u','/native/compare_cpu.py'],check=True)
