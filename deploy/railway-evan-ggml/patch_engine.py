"""Narrow adapter patch on an immutable upstream commit: streaming with saved embedding."""
from pathlib import Path
root=Path('/engine')
p=root/'src/qwen3_tts.h';s=p.read_text();old='const float * embedding, int32_t embedding_size,\n                                          const tts_params & params = tts_params());'
assert s.count(old)==1
p.write_text(s.replace(old,'const float * embedding, int32_t embedding_size,\n                                          const tts_params & params = tts_params(),\n                                          const StreamingAudioCallback & on_audio = nullptr);'))
p=root/'src/qwen3_tts.cpp';s=p.read_text();old='const float * embedding, int32_t embedding_size,\n                                                const tts_params & params) {'
assert s.count(old)==1
s=s.replace(old,'const float * embedding, int32_t embedding_size,\n                                                const tts_params & params, const StreamingAudioCallback & on_audio) {')
old='return synthesize_internal(text, embedding, params, result);';assert s.count(old)==1
p.write_text(s.replace(old,'return synthesize_internal(text, embedding, params, result, "", on_audio ? &on_audio : nullptr);'))
p=root/'CMakeLists.txt';s=p.read_text().replace('-march=native','-march=x86-64-v3')
p.write_text(s+'\nadd_executable(evan-native-benchmark /native/benchmark.cpp)\ntarget_link_libraries(evan-native-benchmark PRIVATE qwen3_tts)\n')
