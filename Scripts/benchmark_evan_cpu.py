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
    if os.environ.get('EVAN_CPU_TORCH_CONV')=='1':
        import torch
        import torch.nn.functional as F
        torch.set_num_threads(8)
        torch.set_num_interop_threads(1)
        torch.set_grad_enabled(False)
        conv_dtype=torch.bfloat16 if os.environ.get('EVAN_CPU_CONV_BF16')=='1' else torch.float32
        originals={nn.Conv1d:nn.Conv1d.__call__,nn.ConvTranspose1d:nn.ConvTranspose1d.__call__}
        tensors={}
        def torch_conv(layer,x):
            transpose=isinstance(layer,nn.ConvTranspose1d)
            if id(layer) not in tensors:
                axes=(2,0,1) if transpose else (0,2,1)
                weight=torch.from_numpy(np.array(layer.weight.astype(mx.float32))).permute(*axes).contiguous()
                bias=torch.from_numpy(np.array(layer.bias.astype(mx.float32))) if 'bias' in layer else None
                tensors[id(layer)]=(layer,weight.to(conv_dtype),bias.to(conv_dtype) if bias is not None else None)
            _,weight,bias=tensors[id(layer)]
            inp=torch.from_numpy(np.array(x.astype(mx.float32))).permute(0,2,1).contiguous().to(conv_dtype)
            if transpose:
                out=F.conv_transpose1d(inp,weight,bias,stride=layer.stride,padding=layer.padding,
                    output_padding=layer.output_padding,dilation=layer.dilation)
            else:
                out=F.conv1d(inp,weight,bias,stride=layer.stride,padding=layer.padding,
                    dilation=layer.dilation,groups=layer.groups)
            return mx.array(out.permute(0,2,1).contiguous().float().numpy()).astype(x.dtype)
        # Verify layouts, bias, grouping, dilation and transpose against native MLX.
        for layer in (nn.Conv1d(4,6,3,padding=2,dilation=2),
                      nn.Conv1d(4,4,3,groups=4,stride=2),
                      nn.ConvTranspose1d(4,6,4,stride=2,padding=1,output_padding=1)):
            x=mx.random.normal((1,16,4))
            expected_audio=originals[type(layer)](layer,x)
            actual_audio=torch_conv(layer,x)
            mx.eval(expected_audio,actual_audio)
            relative=float(mx.linalg.norm(expected_audio-actual_audio)/mx.maximum(mx.linalg.norm(expected_audio),1e-9))
            tolerance=.01 if conv_dtype==torch.bfloat16 else 1e-5
            if relative>tolerance:
                raise RuntimeError('CPU convolution layout equivalence failed')
        tensors.clear()
        nn.Conv1d.__call__=torch_conv
        nn.ConvTranspose1d.__call__=torch_conv
        emit('torch_convolution_verified',version=torch.__version__,threads=torch.get_num_threads(),dtype=str(conv_dtype),relative_l2_limit=tolerance)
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
    if os.environ.get('EVAN_CPU_TRANSFORMER')=='1':
        from evan_cpu_transformer import install
        install(model,emit,threads=int(os.environ.get('EVAN_CPU_THREADS','4')),
                int8=os.environ.get('EVAN_CPU_INT8')=='1',bf16=os.environ.get('EVAN_CPU_BF16')=='1',int8_code=os.environ.get('EVAN_CPU_INT8_CODE')=='1')
    if os.environ.get('EVAN_CPU_HEADS')=='1':
        from evan_cpu_transformer import install_heads
        install_heads(model,emit)
    profile = dict(engine='evan-linux-cpu-probe-v1', device='cpu',
        execution=dict(disable_compile=os.environ.get('MLX_DISABLE_COMPILE'),eager=os.environ.get('EVAN_CPU_EAGER'),float32=os.environ.get('EVAN_CPU_FLOAT32'),dense=os.environ.get('EVAN_CPU_DENSE'),torch_conv=os.environ.get('EVAN_CPU_TORCH_CONV'),transformer=os.environ.get('EVAN_CPU_TRANSFORMER'),threads=os.environ.get('EVAN_CPU_THREADS'),int8=os.environ.get('EVAN_CPU_INT8'),bf16=os.environ.get('EVAN_CPU_BF16'),heads=os.environ.get('EVAN_CPU_HEADS'),conv_bf16=os.environ.get('EVAN_CPU_CONV_BF16'),int8_code=os.environ.get('EVAN_CPU_INT8_CODE')), adapter_sha256=expected,
        speaker_sha256=file_digest(root/'speaker.safetensors'), base_model=MODEL, base_revision=MODEL_REVISION,
        runtime={p:importlib.metadata.version(p) for p in ('mlx','mlx-audio','numpy','transformers','tokenizers')},
        implementation_sha256=file_digest(__file__),
        transformer_sha256=file_digest(Path(__file__).with_name('evan_cpu_transformer.py')),
        torch_version=importlib.metadata.version('torch'),
        sampling=dict(temperature=.7,top_p=.9,top_k=50,repetition_penalty=1.05,max_tokens=900,interval=.64,gain=.85,seed=20261129))
    decoder=model.speech_tokenizer.decoder
    decode_step=decoder.streaming_step
    def measured_decode(codes):
        tick=time.monotonic()
        result=decode_step(codes);mx.eval(result)
        emit('decoder_timing',seconds=time.monotonic()-tick)
        return result
    decoder.streaming_step=measured_decode
    cache = PassageCache(root/'probe-cache', durable=True)
    emit('loaded', seconds=time.monotonic()-started, profile=profile)
    cases = ['Welcome to the listening studio.',
             'Here is another reading, using the voice that is already loaded.']
    runs = []
    for text in cases:
        key = identity(text, profile)
        mx.random.seed(20261129)
        pcm = bytearray(); first = None; tokens = 0; chunks = []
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
                        chunks.append(dict(ready_seconds=time.monotonic()-tick,audio_seconds=audio.size/model.sample_rate))
                        pcm.extend(np.rint(np.clip(audio*.85,-1,1)*32767).astype('<i2').tobytes())
            finally:
                generator.close()
                model.speech_tokenizer.decoder.reset_streaming_state()
        elapsed=time.monotonic()-tick; seconds=len(pcm)/2/model.sample_rate
        if seconds<.2 or np.sqrt(np.mean(np.frombuffer(pcm,dtype='<i2').astype(float)**2))/32768<.002:
            raise RuntimeError('Implausibly short or silent generation')
        metrics=dict(text=text,first_pcm_seconds=first,generation_seconds=elapsed,
            audio_seconds=seconds,real_time_factor=elapsed/seconds,chunks=chunks,review_status='unreviewed')
        saved=cache.put(key,pcm,text=text,profile=profile,take=0,sample_rate=model.sample_rate,metrics=metrics)
        replay=time.monotonic();found=cache.get(key)
        assert found and found[0]['audio_sha256']==saved[0]['audio_sha256']
        metrics.update(cache_read_seconds=time.monotonic()-replay,audio_sha256=saved[0]['audio_sha256'])
        runs.append(metrics);emit('completed_passage',**metrics)
        if os.environ.get('EVAN_CPU_EXPORT_SAMPLE')=='1':
            import base64
            encoded=base64.b64encode(pcm).decode('ascii')
            for index,start in enumerate(range(0,len(encoded),16000)):
                emit('sample_pcm',key=key,index=index,sample_rate=model.sample_rate,
                     data=encoded[start:start+16000])
    if os.environ.get('EVAN_CPU_TRANSFORMER')=='1':
        for name, stack in [('talker',model.talker.model),('code_predictor',model.talker.code_predictor.model)]:
            emit('transformer_timing',model=name,seconds=stack._engine.elapsed_seconds,calls=stack._engine.calls)
    emit('probe_complete',runs=runs,total_seconds=time.monotonic()-started,
         note='Actual CPU synthesis; cache measurement is a disk lookup, not HTTP or audible playback. No voice-quality approval.')


if __name__=='__main__':
    try: main()
    except Exception as exc:
        emit('probe_failed',error_type=type(exc).__name__,error=str(exc))
        raise
