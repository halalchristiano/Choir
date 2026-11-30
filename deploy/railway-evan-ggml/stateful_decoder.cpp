// Added to the pinned decoder implementation by patch_stateful.py.
// Each new codec frame crosses the causal pre-transformer only once.
bool AudioTokenizerDecoder::decode_stateful(const int32_t * codes, int32_t start,
                                           int32_t end, std::vector<float> & out) {
    const auto & cfg = model_.config;
    if (start == 0) {
        stream_past_ = 0;
        stream_latents_.clear();
        for (int i=0;i<8;i++) { stream_k_[i].clear(); stream_v_[i].clear(); }
    }
    if (start != stream_past_ || end <= start || end > 4096) {
        error_msg_ = "Invalid stateful decoder sequence";
        return false;
    }
    const int count = end-start;
    const int trim = std::min(start, 2); // pre-convolution's exact causal history
    stream_trim_ = trim;
    stream_phase_ = 1;
    auto * graph = build_graph(count+trim);
    if (!ggml_backend_sched_alloc_graph(state_.sched, graph)) {
        stream_phase_=0; error_msg_="Stateful front allocation failed"; return false;
    }
    std::vector<int32_t> input(count+trim);
    for (int cb=0;cb<16;cb++) {
        for (int f=0;f<count+trim;f++) input[f]=codes[(start-trim+f)*16+cb];
        char name[40];snprintf(name,sizeof(name),"codes_cb%d",cb);
        auto * tensor=ggml_graph_get_tensor(graph,name);
        if (!tensor) { ggml_backend_sched_reset(state_.sched);stream_phase_=0;return false; }
        ggml_backend_tensor_set(tensor,input.data(),0,input.size()*sizeof(int32_t));
    }
    std::vector<int32_t> positions(count);
    for (int i=0;i<count;i++) positions[i]=start+i;
    ggml_backend_tensor_set(ggml_graph_get_tensor(graph,"positions"),positions.data(),0,count*sizeof(int32_t));
    if (start) for (int i=0;i<cfg.n_pre_tfm_layers;i++) {
        char name[40];snprintf(name,sizeof(name),"stream_k_in_%d",i);
        ggml_backend_tensor_set(ggml_graph_get_tensor(graph,name),stream_k_[i].data(),0,stream_k_[i].size()*sizeof(float));
        snprintf(name,sizeof(name),"stream_v_in_%d",i);
        ggml_backend_tensor_set(ggml_graph_get_tensor(graph,name),stream_v_[i].data(),0,stream_v_[i].size()*sizeof(float));
    }
    if (ggml_backend_sched_graph_compute(state_.sched,graph)!=GGML_STATUS_SUCCESS) {
        ggml_backend_sched_reset(state_.sched);stream_phase_=0;error_msg_="Stateful front compute failed";return false;
    }
    const size_t offset=stream_latents_.size();
    stream_latents_.resize(offset+size_t(count)*cfg.latent_dim);
    ggml_backend_tensor_get(ggml_graph_get_tensor(graph,"stream_latent"),stream_latents_.data()+offset,0,
                            size_t(count)*cfg.latent_dim*sizeof(float));
    for (int i=0;i<cfg.n_pre_tfm_layers;i++) {
        stream_k_[i].resize(size_t(end)*cfg.latent_dim);
        stream_v_[i].resize(size_t(end)*cfg.latent_dim);
        char name[40];snprintf(name,sizeof(name),"stream_k_out_%d",i);
        ggml_backend_tensor_get(ggml_graph_get_tensor(graph,name),stream_k_[i].data(),0,stream_k_[i].size()*sizeof(float));
        snprintf(name,sizeof(name),"stream_v_out_%d",i);
        ggml_backend_tensor_get(ggml_graph_get_tensor(graph,name),stream_v_[i].data(),0,stream_v_[i].size()*sizeof(float));
    }
    ggml_backend_sched_reset(state_.sched);
    stream_past_=end;
    // Transformer context is now retained exactly; only finite convolution
    // history needs replay. Never silently use this path without parity checks.
    const int context=std::min(start,get_env_i32("EVAN_DECODER_CONV_CONTEXT",12));
    stream_phase_=2;
    graph=build_graph(count+context);
    if (!ggml_backend_sched_alloc_graph(state_.sched,graph)) {
        stream_phase_=0;error_msg_="Stateful suffix allocation failed";return false;
    }
    ggml_backend_tensor_set(ggml_graph_get_tensor(graph,"stream_latent_in"),
        stream_latents_.data()+size_t(start-context)*cfg.latent_dim,0,
        size_t(count+context)*cfg.latent_dim*sizeof(float));
    if (ggml_backend_sched_graph_compute(state_.sched,graph)!=GGML_STATUS_SUCCESS) {
        ggml_backend_sched_reset(state_.sched);stream_phase_=0;error_msg_="Stateful suffix compute failed";return false;
    }
    auto * audio=ggml_graph_get_tensor(graph,"audio");
    const int64_t drop=output_samples_for_frames(context);
    if (audio->ne[0]<=drop) { ggml_backend_sched_reset(state_.sched);stream_phase_=0;return false; }
    const size_t before=out.size();out.resize(before+audio->ne[0]-drop);
    ggml_backend_tensor_get(audio,out.data()+before,drop*sizeof(float),(audio->ne[0]-drop)*sizeof(float));
    ggml_backend_sched_reset(state_.sched);stream_phase_=0;
    return true;
}
