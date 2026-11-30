"""Optional decoder-only OpenBLAS scheduler; talker sampling remains unchanged."""
from pathlib import Path
root=Path('/engine')
p=root/'src/audio_tokenizer_decoder.h';s=p.read_text()
needle='    ggml_backend_t backend_cpu = nullptr;';assert s.count(needle)==1
p.write_text(s.replace(needle,needle+'\n    ggml_backend_t backend_blas = nullptr;'))
p=root/'src/audio_tokenizer_decoder.cpp';s=p.read_text()
s=s.replace('#include "ggml-cpu.h"','#include "ggml-cpu.h"\n#include "ggml-blas.h"')
needle='    if(n_threads <= 0) return;';assert s.count(needle)==1
s=s.replace(needle,needle+'\n    if(state_.backend_blas) ggml_backend_blas_set_n_threads(state_.backend_blas,n_threads);')
needle='    if (state_.backend) {\n        release_preferred_backend(state_.backend);';assert s.count(needle)==1
s=s.replace(needle,'    if (state_.backend_blas) {\n        ggml_backend_free(state_.backend_blas);\n        state_.backend_blas = nullptr;\n    }\n'+needle)
needle='    std::vector<ggml_backend_t> backends;';assert s.count(needle)==1
s=s.replace(needle,needle+'''
    if (get_env_i32("EVAN_DECODER_BLAS", 0) == 1) {
        if (!device || ggml_backend_dev_type(device) != GGML_BACKEND_DEVICE_TYPE_CPU) {
            error_msg_ = "Decoder BLAS probe requires CPU backend";
            return false;
        }
        state_.backend_blas = ggml_backend_blas_init();
        if (!state_.backend_blas) { error_msg_ = "BLAS initialization failed"; return false; }
        backends.push_back(state_.backend_blas);
        fprintf(stderr, "  Decoder OpenBLAS enabled\\n");
    }
''')
p.write_text(s)
p=root/'CMakeLists.txt';s=p.read_text()
p.write_text(s+'''
target_link_directories(audio_tokenizer_decoder PUBLIC ${GGML_BUILD_DIR}/src/ggml-blas)
target_link_libraries(audio_tokenizer_decoder PUBLIC ggml-blas)
''')
