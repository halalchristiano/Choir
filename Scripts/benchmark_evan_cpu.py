"""Bounded real-voice CPU compatibility probe; never substitutes another voice."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import time


def emit(stage, **values):
    print(json.dumps(dict(stage=stage, **values)), flush=True)


def main():
    import faulthandler
    faulthandler.enable()
    faulthandler.dump_traceback_later(60, repeat=True)
    started = time.monotonic()
    import mlx.core as mx
    import mlx.nn as nn
    import numpy as np
    mx.set_default_device(mx.cpu)
    # Isolate native CPU kernels before evaluating the complete speech graph.
    for dtype in (mx.float16, mx.float32):
        emit('kernel_start', kernel='quantized_matmul', dtype=str(dtype))
        x=mx.ones((1,1024),dtype=dtype)
        w=mx.ones((2048,1024),dtype=dtype)
        q,scales,biases=mx.quantize(w,group_size=64,bits=8)
        mx.eval(mx.quantized_matmul(x,q,scales,biases,transpose=True,group_size=64,bits=8))
        emit('kernel_passed', kernel='quantized_matmul', dtype=str(dtype))
        emit('kernel_start', kernel='attention', dtype=str(dtype))
        a=mx.ones((1,8,16,128),dtype=dtype)
        mx.eval(mx.fast.scaled_dot_product_attention(a,a,a,scale=128**-.5))
        emit('kernel_passed', kernel='attention', dtype=str(dtype))
    if os.environ.get('EVAN_CPU_EAGER')=='1':
        original=nn.QuantizedLinear.__call__
        count=[0]
        def eager(layer,x):
            count[0]+=1
            if count[0]<=12 or count[0]%500==0:emit('linear_start',index=count[0],shape=list(x.shape))
            y=original(layer,x);mx.eval(y)
            if count[0]<=12 or count[0]%500==0:emit('linear_passed',index=count[0])
            return y
        nn.QuantizedLinear.__call__=eager
    from mlx_audio.tts.utils import load_model
    from voice_finetune_mlx import add_lora, MODEL, MODEL_REVISION
    from evan_cache import PassageCache, identity, file_digest
    root = Path(os.environ.get('EVAN_PROBE_ROOT', '/voice'))
    adapter = root/'best.safetensors'
    expected = '96e1746c34d634a4cc2a60a90cd91697de67aa846029af2823867480037c969b'
    if file_digest(adapter) != expected:
        raise RuntimeError('Saved Evan adapter identity mismatch')
    emit('loading', platform=platform.platform(), cpu_count=os.cpu_count(), device=str(mx.default_device()))
    with mx.stream(mx.cpu):
        compile_fn=mx.compile
        if os.environ.get('MLX_DISABLE_COMPILE')=='1':
            mx.compile=lambda fun=None, **kwargs: fun if fun is not None else (lambda f:f)
        try:
            model = load_model(str(root/'model'), lazy=True)
        finally:
            mx.compile=compile_fn
        add_lora(model, rank=8, layers=12)
        model.load_weights(str(adapter), strict=False)
        speaker = mx.load(str(root/'speaker.safetensors'))['embedding']
        embedding = model.talker.get_input_embeddings()
        if isinstance(embedding, nn.QuantizedEmbedding):
            raise RuntimeError('Unexpected quantized speaker embedding')
        weights = embedding.weight
        weights[3000] = speaker.reshape(-1).astype(weights.dtype)
        embedding.weight = weights
        model.config.talker_config.spk_id = {'choirreading': 3000}
        model.supported_speakers = ['choirreading']
        if os.environ.get('EVAN_CPU_FLOAT32')=='1':
            # Walk actual storage: compiled callable attributes are not parameter trees.
            def convert(value):
                if isinstance(value, mx.array):
                    return value.astype(mx.float32) if mx.issubdtype(value.dtype,mx.floating) else value
                if isinstance(value, dict):
                    for key, child in list(value.items()): value[key] = convert(child)
                elif isinstance(value, list):
                    for index, child in enumerate(value): value[index] = convert(child)
                elif isinstance(value, tuple):
                    return tuple(convert(child) for child in value)
                return value
            convert(model)
            emit('precision', floating_parameters='float32', quantized_weights='unchanged')
        if os.environ.get('EVAN_CPU_DENSE')=='1':
            converted=[0]
            def dense(value):
                if isinstance(value, nn.QuantizedLinear):
                    weight=mx.dequantize(value.weight,value.scales,value.get('biases'),
                        group_size=value.group_size,bits=value.bits,mode=value.mode).astype(mx.float32)
                    mx.eval(weight)
                    layer=nn.Linear.__new__(nn.Linear)
                    nn.Module.__init__(layer)
                    layer.weight=weight
                    if 'bias' in value: layer.bias=value.bias.astype(mx.float32)
                    converted[0]+=1
                    return layer
                if isinstance(value, dict):
                    for key, child in list(value.items()): value[key]=dense(child)
                elif isinstance(value, list):
                    for index, child in enumerate(value): value[index]=dense(child)
                return value
            dense(model)
            emit('dense_weights',layers=converted[0],source='dequantized saved 8-bit weights')
        model.eval()
        mx.eval(model.parameters())
    profile = dict(engine='evan-linux-cpu-probe-v1', device='cpu',
        execution=dict(disable_compile=os.environ.get('MLX_DISABLE_COMPILE'),eager=os.environ.get('EVAN_CPU_EAGER'),float32=os.environ.get('EVAN_CPU_FLOAT32'),dense=os.environ.get('EVAN_CPU_DENSE')), adapter_sha256=expected,
        speaker_sha256=file_digest(root/'speaker.safetensors'), base_model=MODEL, base_revision=MODEL_REVISION,
        runtime={p:importlib.metadata.version(p) for p in ('mlx','mlx-audio','numpy','transformers','tokenizers')},
        implementation_sha256=file_digest(__file__),
        sampling=dict(temperature=.7,top_p=.9,top_k=50,repetition_penalty=1.05,max_tokens=900,interval=.64,gain=.85))
    cache = PassageCache(root/'probe-cache', durable=True)
    emit('loaded', seconds=time.monotonic()-started, profile=profile)
    cases = ['Welcome to the listening studio.',
             'Here is another reading, using the voice that is already loaded.']
    runs = []
    for text in cases:
        key = identity(text, profile)
        mx.random.seed(int(key[:8],16))
        pcm = bytearray(); first = None; tokens = 0
        emit('generating', text=text)
        tick = time.monotonic()
        with mx.stream(mx.cpu):
            generator = model.generate(text=text,voice='choirreading',lang_code='english',stream=True,
                streaming_interval=.64,split_pattern=r'(?!)',max_tokens=900,temperature=.7,
                top_p=.9,top_k=50,repetition_penalty=1.05,verbose=False)
            try:
                for result in generator:
                    mx.eval(result.audio)
                    audio = np.asarray(result.audio).reshape(-1)
                    if not np.isfinite(audio).all() or result.sample_rate != model.sample_rate:
                        raise RuntimeError('Invalid generated audio')
                    tokens += result.token_count
                    if tokens >= 900: raise RuntimeError('Incomplete generation at token limit')
                    if audio.size:
                        if first is None:
                            first=time.monotonic()-tick
                            emit('first_pcm', text=text, seconds=first)
                        pcm.extend(np.rint(np.clip(audio*.85,-1,1)*32767).astype('<i2').tobytes())
            finally:
                generator.close()
                model.speech_tokenizer.decoder.reset_streaming_state()
        elapsed=time.monotonic()-tick; seconds=len(pcm)/2/model.sample_rate
        if seconds<.2 or np.sqrt(np.mean(np.frombuffer(pcm,dtype='<i2').astype(float)**2))/32768<.002:
            raise RuntimeError('Implausibly short or silent generation')
        metrics=dict(text=text,first_pcm_seconds=first,generation_seconds=elapsed,
            audio_seconds=seconds,real_time_factor=elapsed/seconds,review_status='unreviewed')
        saved=cache.put(key,pcm,text=text,profile=profile,take=0,sample_rate=model.sample_rate,metrics=metrics)
        replay=time.monotonic();found=cache.get(key)
        assert found and found[0]['audio_sha256']==saved[0]['audio_sha256']
        metrics.update(cache_read_seconds=time.monotonic()-replay,audio_sha256=saved[0]['audio_sha256'])
        runs.append(metrics);emit('completed_passage',**metrics)
    emit('probe_complete',runs=runs,total_seconds=time.monotonic()-started,
         note='Actual CPU synthesis; cache measurement is a disk lookup, not HTTP or audible playback. No voice-quality approval.')


if __name__=='__main__':
    try: main()
    except Exception as exc:
        emit('probe_failed',error_type=type(exc).__name__,error=str(exc))
        raise
