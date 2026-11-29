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
# The upstream pipeline parses n_threads but did not apply it to either CPU backend.
p=root/'src/audio_tokenizer_decoder.h';s=p.read_text();needle='    ~AudioTokenizerDecoder();';assert s.count(needle)==1
p.write_text(s.replace(needle,needle+'\n    void set_n_threads(int32_t n_threads);'))
p=root/'src/audio_tokenizer_decoder.cpp';s=p.read_text();needle='namespace qwen3_tts {';assert s.count(needle)==1
setter='''
void AudioTokenizerDecoder::set_n_threads(int32_t n_threads) {
    if(n_threads <= 0) return;
    if(state_.backend_cpu) ggml_backend_cpu_set_n_threads(state_.backend_cpu,n_threads);
    if(state_.backend) {
        auto device=ggml_backend_get_device(state_.backend);
        if(device && ggml_backend_dev_type(device)==GGML_BACKEND_DEVICE_TYPE_CPU)
            ggml_backend_cpu_set_n_threads(state_.backend,n_threads);
    }
}
'''
p.write_text(s.replace(needle,needle+setter))
p=root/'src/qwen3_tts.cpp';s=p.read_text();needle='    int64_t t_total_start = get_time_ms();';assert needle in s
p.write_text(s.replace(needle,needle+'\n    transformer_.set_n_threads(params.n_threads);\n    audio_decoder_.set_n_threads(params.n_threads);',1))
p=root/'src/tts_transformer.h';s=p.read_text();needle='std::mt19937 rng_{std::random_device{}()};';assert s.count(needle)==1
p.write_text(s.replace(needle,'std::mt19937 rng_{20261129};'))
