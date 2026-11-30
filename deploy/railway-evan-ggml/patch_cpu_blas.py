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
# GGML's convolution puts F16 weights on the RHS; BLAS only accepts an F32
# RHS. Widen the already-rounded weights (lossless) while retaining the same
# F16 im2col activation rounding and layout as the reference convolution.
p=root/'src/audio_tokenizer_decoder.cpp';s=p.read_text()
needle='static struct ggml_tensor * conv_transpose_1d'
assert s.count(needle)==1
helper='''static struct ggml_tensor * evan_conv_1d(struct ggml_context * ctx,
    struct ggml_tensor * w, struct ggml_tensor * x, int stride, int padding, int dilation) {
    if (get_env_i32("EVAN_DECODER_BLAS_CONV", 0) != 1 || w->type != GGML_TYPE_F16)
        return ggml_conv_1d(ctx, w, x, stride, padding, dilation);
    // CPU im2col requires the original F16 kernel. Widen only the RHS of
    // the following matrix multiplication, after im2col has been constructed.
    auto * columns = ggml_im2col(ctx, w, x, stride, 0, padding, 0,
                                dilation, 0, false, GGML_TYPE_F16);
    auto * weights = ggml_cast(ctx, ggml_reshape_2d(ctx, w, w->ne[0]*w->ne[1], w->ne[2]), GGML_TYPE_F32);
    auto * result = ggml_mul_mat(ctx,
        ggml_reshape_2d(ctx, columns, columns->ne[0], columns->ne[2]*columns->ne[1]), weights);
    return ggml_reshape_3d(ctx, result, columns->ne[1], w->ne[2], columns->ne[2]);
}

'''
# Replace existing decoder call sites, then insert the wrapper (no recursion).
s=s.replace('ggml_conv_1d(', 'evan_conv_1d(')
s=s.replace(needle,helper+needle)
p.write_text(s)
p=root/'CMakeLists.txt';s=p.read_text()
p.write_text(s+'''
target_link_directories(audio_tokenizer_decoder PUBLIC ${GGML_BUILD_DIR}/src/ggml-blas)
target_link_libraries(audio_tokenizer_decoder PUBLIC ggml-blas)
''')
