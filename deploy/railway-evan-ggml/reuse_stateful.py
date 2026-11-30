"""Hash-pinned stateful decoder probe in the original private model image."""
import hashlib,subprocess,urllib.request
from pathlib import Path
COMMIT='fd205c46a0f5ae85421a627e27a92919258d369d'
CHECKS={'deploy/railway-evan-ggml/patch_engine.py': '709f08ed1e984135ea40abb656dc94587a22dea2cd120d0c03615a7d7b7acdec', 'deploy/railway-evan-ggml/patch_stateful.py': '402cf40be2a73e08a538f24eb808ed3ba56b0589825c3da74c749081d3a85487', 'deploy/railway-evan-ggml/stateful_decoder.cpp': 'f1becd687e28fa8b5af8117923144a9c65ef32432c26229e7e8f81d56a9beccb', 'deploy/railway-evan-ggml/benchmark.cpp': '4b349c23a8e3a1e493927ce6e3635e617b9bb5765d150bf58f5e4d781e998c9b', 'deploy/railway-evan-ggml/compare_stateful.py': '5d4f26bc879125f470ef6c1f5452a7f3c97612a61f17d9b4af84a99938e9aed5', 'Scripts/evan_cache.py': '5f2a0fed6141feda978d8ea14dcaa6f92dafdc69d3c76778ca0b91da04c5ae94', 'Scripts/evan_shared_cache.py': '9d29cea7051f9d3f7786b7f17893e7b4c352ed77c3402c989b59742a7b492848'}

for name,expected in CHECKS.items():
    payload=urllib.request.urlopen(f'https://raw.githubusercontent.com/halalchristiano/Choir/{COMMIT}/{name}',timeout=30).read()
    if hashlib.sha256(payload).hexdigest()!=expected:raise RuntimeError('Source checksum mismatch')
    (Path('/native')/Path(name).name).write_bytes(payload)
subprocess.run(['git','-C','/engine','restore','--source=134251fbf573036f4aebb0a2283a4fbfe7c31633','--',
    'src/qwen3_tts.h','src/qwen3_tts.cpp','src/audio_tokenizer_decoder.h',
    'src/audio_tokenizer_decoder.cpp','src/tts_transformer.h','CMakeLists.txt'],check=True)
subprocess.run(['python','/native/patch_engine.py'],check=True)
subprocess.run(['python','/native/patch_stateful.py'],check=True)
subprocess.run(['cmake','-S','/engine','-B','/engine/build','-DCMAKE_BUILD_TYPE=Release','-DQWEN3_TTS_COREML=OFF'],check=True)
subprocess.run(['cmake','--build','/engine/build','--target','evan-native-benchmark','-j4'],check=True)
subprocess.run(['python','-u','/native/compare_stateful.py'],check=True)
