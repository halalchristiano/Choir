"""Private image bootstrap for paired CPU decoder tests; no model re-export."""
import hashlib,subprocess,urllib.request
from pathlib import Path
COMMIT='a36c30eae268722dee1d879cad83e854ff98d731'
CHECKS={'deploy/railway-evan-ggml/patch_engine.py': '709f08ed1e984135ea40abb656dc94587a22dea2cd120d0c03615a7d7b7acdec', 'deploy/railway-evan-ggml/patch_cpu_blas.py': '35a43d80fe1a6706ee3a2fc41bed363eb12302bcf709ecd0757b0ab84684e6da', 'deploy/railway-evan-ggml/benchmark.cpp': '4b349c23a8e3a1e493927ce6e3635e617b9bb5765d150bf58f5e4d781e998c9b', 'deploy/railway-evan-ggml/compare_cpu.py': '7a0a05a4864d08f371fa40c307282161d73462e0af3c0b5fd2e2b673c18484be', 'Scripts/evan_cache.py': '5f2a0fed6141feda978d8ea14dcaa6f92dafdc69d3c76778ca0b91da04c5ae94', 'Scripts/evan_shared_cache.py': '65d22bcfc0f68f9a71c730f79e78f7287ae2bb60f4a7e96b9436bd36cb0fcac8'}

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
