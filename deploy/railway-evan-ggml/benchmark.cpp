#include "qwen3_tts.h"
#include "tts_transformer.h"
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <string>
using namespace qwen3_tts;
using Clock=std::chrono::steady_clock;
static double elapsed(Clock::time_point t){return std::chrono::duration<double>(Clock::now()-t).count();}
static std::vector<float> read(const char *name){
    FILE *f=fopen(name,"rb");if(!f)return {};
    fseek(f,0,SEEK_END);long size=ftell(f);rewind(f);
    if(size<=0||size%4){fclose(f);return {};}
    std::vector<float> v(size/4);if(fread(v.data(),4,v.size(),f)!=v.size())v.clear();fclose(f);return v;
}
static bool compare(const std::vector<float>&actual,const std::vector<float>&reference,const char *name){
    if(actual.size()<reference.size()||reference.empty())return false;
    size_t start=actual.size()-reference.size();double aa=0,bb=0,ab=0,error=0;
    for(size_t i=0;i<reference.size();i++){double a=actual[start+i],b=reference[i];if(!std::isfinite(a))return false;aa+=a*a;bb+=b*b;ab+=a*b;error+=(a-b)*(a-b);}
    double cosine=ab/std::sqrt(aa*bb),relative=std::sqrt(error/bb);
    printf("{\"stage\":\"native_parity\",\"tensor\":\"%s\",\"cosine\":%.9f,\"relative_l2\":%.9f}\n",name,cosine,relative);fflush(stdout);
    return cosine>.99&&relative<.15;
}
int main(){
    int threads=4;if(const char*v=getenv("EVAN_NATIVE_THREADS"))threads=atoi(v);
    auto x=read("/voice/native/prefill-input.f32");auto expected=read("/voice/native/prefill-hidden.f32");auto logits_ref=read("/voice/native/prefill-logits.f32");
    {
        TTSTransformer transformer;
        if(x.size()!=3072||!transformer.load_model("/voice/native/qwen3-tts-0.6b-q8_0.gguf"))return 2;
        transformer.set_n_threads(threads);if(!transformer.init_kv_cache(64))return 3;
        std::vector<float> hidden,logits;
        if(!transformer.forward_prefill(x.data(),3,0,hidden,&logits))return 4;
        if(!compare(hidden,expected,"hidden")||!compare(logits,logits_ref,"logits"))return 5;
    }
    Qwen3TTS tts;if(!tts.load_models("/voice/native")){fprintf(stderr,"%s\n",tts.get_error().c_str());return 6;}
    auto speaker=read("/voice/native/speaker.f32");if(speaker.size()!=1024)return 7;
    const char*texts[]={"Welcome to the listening studio.","Here is another reading, using the voice that is already loaded."};
    if(const char* text=getenv("EVAN_NATIVE_LONG_TEXT")){
        if(!*text)return 10;
        texts[1]=text;
    }
    for(int i=0;i<2;i++){
        tts_params params;params.n_threads=threads;params.max_audio_tokens=180;params.temperature=.7f;params.top_k=50;params.top_p=1.0f;params.print_progress=false;
        auto start=Clock::now();double first=-1;
        auto callback=[&](const float*samples,size_t count){
            for(size_t j=0;j<count;j++)if(!std::isfinite(samples[j]))return false;
            if(count&&first<0){first=elapsed(start);printf("{\"stage\":\"native_first_pcm\",\"case\":%d,\"seconds\":%.6f}\n",i,first);fflush(stdout);}return true;
        };
        auto result=tts.synthesize_with_embedding(texts[i],speaker.data(),speaker.size(),params,callback);
        double seconds=elapsed(start),duration=double(result.audio.size())/result.sample_rate;
        printf("{\"stage\":\"native_stage_timing\",\"case\":%d,\"threads\":%d,\"generation_including_decode_ms\":%lld,\"decode_ms\":%lld}\n",i,threads,(long long)result.t_generate_ms,(long long)result.t_decode_ms);fflush(stdout);
        if(!result.success||duration<.2||duration>=14.4){fprintf(stderr,"Native generation failed: %s\n",result.error_msg.c_str());return 8;}
        std::string path="/voice/native/sample-"+std::to_string(i)+".f32";
        FILE*f=fopen(path.c_str(),"wb");if(!f)return 9;fwrite(result.audio.data(),4,result.audio.size(),f);fclose(f);
        printf("{\"stage\":\"native_completed\",\"case\":%d,\"first_pcm_seconds\":%.6f,\"generation_seconds\":%.6f,\"audio_seconds\":%.6f,\"real_time_factor\":%.6f,\"threads\":%d,\"sample_rate\":%d}\n",i,first,seconds,duration,seconds/duration,threads,result.sample_rate);fflush(stdout);
    }
    return 0;
}
