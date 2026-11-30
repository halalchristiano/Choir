"""Incremental pre-transformer state plus bounded convolution warmup."""
from pathlib import Path
root=Path('/engine');p=root/'src/audio_tokenizer_decoder.h';s=p.read_text()
needle='    // Build computation graph for decoding';assert s.count(needle)==1
s=s.replace(needle,'''    int stream_phase_ = 0, stream_past_ = 0, stream_trim_ = 0;
    std::vector<float> stream_k_[8], stream_v_[8], stream_latents_;
    bool decode_stateful(const int32_t * codes, int32_t start, int32_t end, std::vector<float> & out);
'''+needle)
s=s.replace('struct ggml_tensor * positions);','struct ggml_tensor * positions, int layer_index);')
p.write_text(s)
# Diagnostic speech-code receipts prove all decoder variants receive identical
# generated codes. Files stay in the private test image, never in Git/logs.
p=root/'src/qwen3_tts.cpp';s=p.read_text()
needle='        // flush the tail';assert s.count(needle)==1
s=s.replace(needle,'''
        if (const char * path=getenv("EVAN_PROBE_CODES_PATH")) {
            FILE * f=fopen(path,"wb");
            if (!f) { result.error_msg="Cannot save probe codes";return result; }
            size_t n=fwrite(speech_codes.data(),sizeof(int32_t),speech_codes.size(),f);fclose(f);
            if (n!=speech_codes.size()) { result.error_msg="Incomplete probe codes";return result; }
        }
'''+needle)
p.write_text(s)
p=Path('/native/benchmark.cpp');s=p.read_text()
needle='        auto start=Clock::now();double first=-1;';assert s.count(needle)==1
s=s.replace(needle,'''        std::string code_path="/voice/native/sample-"+std::to_string(i)+".codes";
        setenv("EVAN_PROBE_CODES_PATH",code_path.c_str(),1);
'''+needle)
p.write_text(s)
p=root/'src/audio_tokenizer_decoder.cpp';s=p.read_text()
needle='struct ggml_tensor * positions) {';assert s.count(needle)==1
s=s.replace(needle,'struct ggml_tensor * positions, int layer_index) {')
needle='    struct ggml_tensor * Q = ggml_permute(ctx, Qcur, 0, 2, 1, 3);';assert s.count(needle)==1
s=s.replace(needle,'''
    if (stream_phase_ == 1) {
        Kcur=ggml_cont(ctx,Kcur);Vcur=ggml_cont(ctx,Vcur);
        char name[40];
        if (stream_past_) {
            auto * previous_k=ggml_new_tensor_3d(ctx,GGML_TYPE_F32,head_dim,n_heads,stream_past_);
            auto * previous_v=ggml_new_tensor_3d(ctx,GGML_TYPE_F32,head_dim,n_heads,stream_past_);
            snprintf(name,sizeof(name),"stream_k_in_%d",layer_index);ggml_set_name(previous_k,name);ggml_set_input(previous_k);
            snprintf(name,sizeof(name),"stream_v_in_%d",layer_index);ggml_set_name(previous_v,name);ggml_set_input(previous_v);
            Kcur=ggml_concat(ctx,previous_k,Kcur,2);Vcur=ggml_concat(ctx,previous_v,Vcur,2);
        }
        snprintf(name,sizeof(name),"stream_k_out_%d",layer_index);ggml_set_name(Kcur,name);ggml_set_output(Kcur);
        snprintf(name,sizeof(name),"stream_v_out_%d",layer_index);ggml_set_name(Vcur,name);ggml_set_output(Vcur);
    }
'''+needle)
s=s.replace('ggml_diag_mask_inf(ctx, KQ, 0)','ggml_diag_mask_inf(ctx, KQ, stream_phase_ == 1 ? stream_past_ : 0)')
s=s.replace('model_.pre_tfm_layers[i], n_frames, positions);','model_.pre_tfm_layers[i], n_frames, positions, i);')
needle='    static const char * cb_names[16] = {';assert s.count(needle)==1
s=s.replace(needle,'''    struct ggml_tensor * cur = nullptr;
    if (stream_phase_ == 2) {
        cur=ggml_new_tensor_2d(ctx0,GGML_TYPE_F32,cfg.latent_dim,n_frames);
        ggml_set_name(cur,"stream_latent_in");ggml_set_input(cur);
    } else {
'''+needle)
needle='struct ggml_tensor * cur = ggml_conv_1d(ctx0, model_.pre_conv_w';assert s.count(needle)==1
s=s.replace(needle,'cur = ggml_conv_1d(ctx0, model_.pre_conv_w')
needle='     ggml_set_name(cur, "pre_conv_output");';assert s.count(needle)==1
s=s.replace(needle,needle+'''
     if (stream_phase_ == 1 && stream_trim_) {
         n_frames-=stream_trim_;
         cur=ggml_cont(ctx0,ggml_view_3d(ctx0,cur,n_frames,cfg.latent_dim,1,
             cur->nb[1],cur->nb[2],stream_trim_*cur->nb[0]));
     }
''')
needle='     ggml_set_name(cur, "pre_tfm_output");';assert s.count(needle)==1
s=s.replace(needle,needle+'''
     if (stream_phase_ == 1) {
         ggml_set_name(cur,"stream_latent");ggml_set_output(cur);
         ggml_build_forward_expand(gf,cur);ggml_free(ctx0);return gf;
     }
    }
''')
needle='    // NOTE: the window is decoded in ONE decode_single pass';assert s.count(needle)==1
s=s.replace(needle,'''    if (get_env_i32("EVAN_DECODER_STATEFUL",0)==1) {
        return decode_stateful(codes,start_frame,end_frame,out_new);
    }
'''+needle)
needle='} // namespace qwen3_tts';assert s.count(needle)==1
s=s.replace(needle,Path('/native/stateful_decoder.cpp').read_text()+'\n'+needle)
p.write_text(s)
