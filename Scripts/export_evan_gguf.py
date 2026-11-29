"""Export the pinned saved Evan weights to a private native CPU benchmark artifact."""
import hashlib
import json
from pathlib import Path
import sys
import numpy as np
import mlx.core as mx
import mlx.nn as nn
import torch
import gguf
from mlx_audio.tts.utils import load_model
from voice_finetune_mlx import add_lora, LoRALinear
from evan_cache import file_digest

sys.path.insert(0,'/engine/scripts')
from convert_tts_to_gguf import Qwen3TTSConverter
from convert_tokenizer_to_gguf import Qwen3TTSTokenizerConverter

ROOT=Path('/voice');OUT=ROOT/'native';OUT.mkdir(exist_ok=True)
ADAPTER='96e1746c34d634a4cc2a60a90cd91697de67aa846029af2823867480037c969b'
assert file_digest(ROOT/'best.safetensors')==ADAPTER
assert file_digest(ROOT/'speaker.safetensors')=='556c811f70bc383da932d5feede396bff2d8ceccb220b15400c2b4a4041ca67c'
mx.set_default_device(mx.cpu)
compile_fn=mx.compile;mx.compile=lambda f=None,**kwargs:f if f is not None else lambda x:x
try: model=load_model(str(ROOT/'model'),lazy=True)
finally: mx.compile=compile_fn
add_lora(model,8,12);model.load_weights(str(ROOT/'best.safetensors'),strict=False)
speaker=np.array(mx.load(str(ROOT/'speaker.safetensors'))['embedding'].astype(mx.float32)).reshape(-1)
speaker.astype('<f4').tofile(OUT/'speaker.f32')


def floating(value):
    if isinstance(value,mx.array):return value.astype(mx.float32) if mx.issubdtype(value.dtype,mx.floating) else value
    if isinstance(value,dict):
        for key,child in list(value.items()):value[key]=floating(child)
    elif isinstance(value,list):
        for i,child in enumerate(value):value[i]=floating(child)
    return value
floating(model)

def dequant(source):
    return mx.dequantize(source.weight,source.scales,source.get('biases'),group_size=source.group_size,
                        bits=source.bits,mode=source.mode).astype(mx.float32)


def weights(node,path):
    if isinstance(node,LoRALinear):
        w=dequant(node.base) if isinstance(node.base,nn.QuantizedLinear) else node.base.weight.astype(mx.float32)
        merged=w+(node.lora_a.astype(mx.float32)@node.lora_b.astype(mx.float32)).T*node.scale
        x=mx.ones((1,w.shape[1]),dtype=mx.float32)*.01
        ref=node(x);actual=x@merged.T
        if 'bias' in node.base: actual+=node.base.bias
        mx.eval(ref,actual)
        rel=float(mx.linalg.norm(ref-actual)/mx.maximum(mx.linalg.norm(ref),1e-9))
        if rel>.002:raise RuntimeError(f'LoRA merge parity failed {path}: {rel}')
        yield path+'.weight',merged
        if 'bias' in node.base:yield path+'.bias',node.base.bias
        return
    if isinstance(node,(nn.QuantizedLinear,nn.QuantizedEmbedding)):
        yield path+'.weight',dequant(node)
        if 'bias' in node:yield path+'.bias',node.bias
        return
    if isinstance(node,(nn.Conv1d,nn.ConvTranspose1d)):
        axes=(2,0,1) if isinstance(node,nn.ConvTranspose1d) else (0,2,1)
        yield path+'.weight',mx.transpose(node.weight,axes)
        if 'bias' in node:yield path+'.bias',node.bias
        return
    if isinstance(node,mx.array):
        yield path,node
    elif isinstance(node,dict):
        for key,value in node.items():
            if not key.startswith('_'):yield from weights(value,path+'.'+key)
    elif isinstance(node,list):
        for index,value in enumerate(node):yield from weights(value,path+'.'+str(index))


def export(converter,items,arch,path,tokenizer=False):
    writer=gguf.GGUFWriter(path=None,arch=arch,use_temp_file=True)
    converter._add_metadata(writer)
    if tokenizer:converter._add_tokenizer(writer)
    count=0;errors=[]
    for name,value in items:
        name=name.replace('.codebook.embed.weight','._codebook.embedding_sum')
        mapped=converter._map_tensor_name(name)
        if mapped is None:raise RuntimeError('Unmapped saved tensor: '+name)
        arr=np.array(value.astype(mx.float32))
        data,dtype=converter._convert_dtype(torch.from_numpy(arr),mapped)
        if dtype==gguf.GGMLQuantizationType.Q8_0:
            restored=gguf.quants.dequantize(data,dtype).reshape(arr.shape)
            rel=float(np.linalg.norm(arr-restored)/max(np.linalg.norm(arr),1e-9))
            if rel>.02:raise RuntimeError(f'GGUF weight drift {name}: {rel}')
            errors.append(rel)
        writer.add_tensor(mapped,data,raw_dtype=dtype);count+=1
    writer.write_header_to_file(path=path);writer.write_kv_data_to_file();writer.write_tensors_to_file();writer.close()
    print(json.dumps(dict(stage='native_export',file=path.name,tensors=count,sha256=file_digest(path),max_q8_weight_error=max(errors,default=0))),flush=True)

export(Qwen3TTSConverter(ROOT/'model',OUT/'qwen3-tts-0.6b-q8_0.gguf','q8_0'),
       weights(model.talker,'talker'),'qwen3-tts',OUT/'qwen3-tts-0.6b-q8_0.gguf',True)
export(Qwen3TTSTokenizerConverter(ROOT/'model/speech_tokenizer',OUT/'qwen3-tts-tokenizer-f16.gguf','f16'),
       weights(model.speech_tokenizer.decoder,'decoder'),'qwen3-tts-tokenizer',OUT/'qwen3-tts-tokenizer-f16.gguf')
# CPU reference uses float32 parameters, matching the validated CPU baseline.
floating(model.talker)
x=mx.array(np.random.default_rng(20261129).normal(0,.1,(1,3,1024)).astype(np.float32))
cache=model.talker.make_cache();logits,hidden=model.talker(x,cache=cache);mx.eval(logits,hidden)
np.array(x).astype('<f4').tofile(OUT/'prefill-input.f32')
np.array(hidden)[0,-1].astype('<f4').tofile(OUT/'prefill-hidden.f32')
np.array(logits)[0,-1].astype('<f4').tofile(OUT/'prefill-logits.f32')
(OUT/'manifest.json').write_text(json.dumps(dict(adapter_sha256=ADAPTER,speaker_sha256=file_digest(ROOT/'speaker.safetensors'),engine_commit='134251fbf573036f4aebb0a2283a4fbfe7c31633',exporter_sha256=file_digest(__file__)),indent=2))
print(json.dumps(dict(stage='native_export_complete')),flush=True)
