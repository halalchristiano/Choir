"""Inference-only PyTorch CPU transformer port for the pinned MLX Qwen3 TTS model.

Imports the loaded, dequantized saved weights, including Evan's LoRA. MLX retains
text preparation, sampling and streaming codec orchestration. No stock model is
substituted. Installation requires numerical prefill/decode parity first.
"""
import gc
import time
import numpy as np
import mlx.core as mx
import mlx.nn as mn
import torch
from torch import nn
from torch.nn import functional as F


def tensor(value):
    return torch.from_numpy(np.array(value.astype(mx.float32)))


def linear(source):
    if hasattr(source, 'lora_a'):
        result = linear(source.base)
        result.weight.data += (tensor(source.lora_a) @ tensor(source.lora_b)).T * source.scale
        return result
    weight = source.weight
    if isinstance(source, mn.QuantizedLinear):
        weight = mx.dequantize(weight, source.scales, source.get('biases'),
                              group_size=source.group_size, bits=source.bits, mode=source.mode)
    weight = tensor(weight)
    result = nn.Linear(weight.shape[1], weight.shape[0], bias='bias' in source, device='meta')
    result.weight = nn.Parameter(weight, requires_grad=False)
    if 'bias' in source:
        result.bias = nn.Parameter(tensor(source.bias), requires_grad=False)
    return result


class Norm(nn.Module):
    def __init__(self, source):
        super().__init__()
        self.register_buffer('weight', tensor(source.weight))
        self.eps = source.eps

    def forward(self, x):
        return F.rms_norm(x, (x.shape[-1],), self.weight, self.eps)


def rotate(x):
    a, b = x.chunk(2, dim=-1)
    return torch.cat((-b, a), dim=-1)


class Block(nn.Module):
    def __init__(self, source):
        super().__init__()
        attn = source.self_attn
        self.heads, self.kv_heads, self.dim = attn.num_heads, attn.num_kv_heads, attn.head_dim
        for name in ('q_proj', 'k_proj', 'v_proj', 'o_proj'):
            setattr(self, name, linear(getattr(attn, name)))
        self.q_norm, self.k_norm = Norm(attn.q_norm), Norm(attn.k_norm)
        self.input_norm = Norm(source.input_layernorm)
        self.post_norm = Norm(source.post_attention_layernorm)
        for name in ('gate_proj', 'up_proj', 'down_proj'):
            setattr(self, name, linear(getattr(source.mlp, name)))

    def forward(self, x, cos, sin, mask, cache):
        residual = x
        x = self.input_norm(x)
        batch, length, _ = x.shape
        q = self.q_norm(self.q_proj(x).view(batch, length, self.heads, self.dim)).transpose(1, 2)
        k = self.k_norm(self.k_proj(x).view(batch, length, self.kv_heads, self.dim)).transpose(1, 2)
        v = self.v_proj(x).view(batch, length, self.kv_heads, self.dim).transpose(1, 2)
        q, k = q*cos + rotate(q)*sin, k*cos + rotate(k)*sin
        if cache is not None:
            if cache.keys is not None:
                k = torch.cat((cache.keys, k), dim=2)
                v = torch.cat((cache.values, v), dim=2)
            cache.keys, cache.values = k, v
            cache.offset += length
        # Explicit GQA replication uses the CPU SDPA implementation on all pinned versions.
        groups = self.heads // self.kv_heads
        if groups != 1:
            k, v = k.repeat_interleave(groups, dim=1), v.repeat_interleave(groups, dim=1)
        y = F.scaled_dot_product_attention(q, k, v, attn_mask=mask, dropout_p=0.0)
        x = residual + self.o_proj(y.transpose(1, 2).reshape(batch, length, -1))
        y = self.post_norm(x)
        return x + self.down_proj(F.silu(self.gate_proj(y))*self.up_proj(y))


class Transformer(nn.Module):
    def __init__(self, source):
        super().__init__()
        self.layers = nn.ModuleList([Block(layer) for layer in source.layers])
        self.norm = Norm(source.norm)
        # Keep only positional embedding helper, not the full original weight graph.
        self.rotary = source.rotary_emb
        self.compute_dtype = torch.float32
        self.elapsed_seconds = 0.0
        self.calls = 0

    @torch.inference_mode()
    def run(self, inputs_embeds, position_ids=None, mask=None, cache=None, attention_mask=None):
        tick = time.perf_counter()
        batch, length, _ = inputs_embeds.shape
        offset = cache[0].offset if cache and cache[0] is not None else 0
        if position_ids is None:
            if attention_mask is not None:
                position_ids = mx.maximum(mx.cumsum(attention_mask, axis=-1)-1, 0)[:, -length:]
            else:
                position_ids = mx.broadcast_to(mx.arange(offset, offset+length)[None, :], (batch, length))
        cos, sin = self.rotary(inputs_embeds, position_ids)
        cos, sin = tensor(cos).unsqueeze(1).to(self.compute_dtype), tensor(sin).unsqueeze(1).to(self.compute_dtype)
        x = tensor(inputs_embeds).to(self.compute_dtype)
        if mask is not None:
            mask = tensor(mask)
        else:
            if length > 1:
                query = torch.arange(offset, offset+length)[:, None]
                key = torch.arange(offset+length)[None, :]
                mask = torch.zeros((length, offset+length)).masked_fill(key > query, float('-inf'))
            if attention_mask is not None:
                padding = (1-tensor(attention_mask)[:, None, None, :]) * -1e9
                mask = padding if mask is None else mask+padding
        if mask is not None: mask = mask.to(self.compute_dtype)
        for index, layer in enumerate(self.layers):
            x = layer(x, cos, sin, mask, cache[index] if cache else None)
        result = mx.array(self.norm(x).float().numpy()).astype(inputs_embeds.dtype)
        self.elapsed_seconds += time.perf_counter()-tick
        self.calls += 1
        return result


class CPUTransformerBridge(mn.Module):
    """Instance-scoped adapter; does not alter upstream model classes globally."""
    def __init__(self, source, engine):
        super().__init__()
        for key, value in source.items():
            if key not in ('layers', 'norm'):
                self[key] = value
        self.layers = [mn.Module() for _ in engine.layers]
        self._engine = engine

    def __call__(self, inputs_embeds, position_ids=None, mask=None, cache=None, attention_mask=None):
        return self._engine.run(inputs_embeds, position_ids, mask, cache, attention_mask)

    def make_cache(self):
        from mlx_audio.lm.models.cache import KVCache
        return [KVCache() for _ in self.layers]


def install(model, emit, threads=4, int8=False, bf16=False, int8_code=False):
    """Port both transformer stacks; refuse installation if float32 parity fails."""
    torch.set_num_threads(threads)
    torch.set_grad_enabled(False)
    emit('cpu_runtime',capability=torch.backends.cpu.get_cpu_capability(),
         quantized_engines=torch.backends.quantized.supported_engines,threads=threads)
    for name, source in [('talker', model.talker.model), ('code_predictor', model.talker.code_predictor.model)]:
        engine = Transformer(source).eval()
        original = type(source).__call__
        reference_cache, actual_cache = source.make_cache(), source.make_cache()
        errors = []; examples = []
        # Independent prefill and two cached decoding steps; exercise actual adapted weights.
        rng = np.random.default_rng(20261129)
        for length in (3, 1, 1):
            x = mx.array(rng.normal(0, .1, (1, length, source.config.hidden_size)).astype(np.float32))
            expected = original(source, x, cache=reference_cache)
            actual = engine.run(x, cache=actual_cache)
            mx.eval(expected, actual)
            a, b = np.asarray(expected), np.asarray(actual)
            examples.append((x, a.copy()))
            relative = float(np.linalg.norm(a-b) / max(np.linalg.norm(a), 1e-9))
            cosine = float(np.sum(a*b) / max(np.linalg.norm(a)*np.linalg.norm(b), 1e-9))
            errors.append(dict(length=length,relative_l2=relative,cosine=cosine,max_abs=float(np.max(np.abs(a-b)))))
            if relative > .002 or cosine < .99999:
                raise RuntimeError(f'{name} CPU transformer parity failed: {errors[-1]}')
        emit('transformer_parity_passed',model=name,steps=errors)
        del reference_cache, actual_cache
        use_int8 = int8 or (int8_code and name=='code_predictor')
        if use_int8 or bf16:
            if use_int8:
                engine = torch.ao.quantization.quantize_dynamic(engine,
                {nn.Linear:torch.ao.quantization.per_channel_dynamic_qconfig}, dtype=torch.qint8, inplace=True)
            else:
                engine = engine.to(torch.bfloat16)
                engine.compute_dtype = torch.bfloat16
            quant_cache = source.make_cache()
            quant_errors = []
            for x, reference in examples:
                actual = np.asarray(engine.run(x, cache=quant_cache))
                relative = float(np.linalg.norm(reference-actual)/max(np.linalg.norm(reference),1e-9))
                cosine = float(np.sum(reference*actual)/max(np.linalg.norm(reference)*np.linalg.norm(actual),1e-9))
                quant_errors.append(dict(relative_l2=relative,cosine=cosine))
                if not np.isfinite(actual).all() or cosine < .98 or relative > .2:
                    raise RuntimeError(f'{name} reduced-precision numerical drift too large: {quant_errors[-1]}')
            emit('precision_drift_checked',model=name,int8=use_int8,bf16=bf16 and not use_int8,steps=quant_errors,note='Numerical screen only; listening review required')
            del quant_cache
        engine.elapsed_seconds=0.0;engine.calls=0
        bridge = CPUTransformerBridge(source, engine)
        if name == 'talker':
            model.talker.model = bridge
        else:
            model.talker.code_predictor.model = bridge
        gc.collect()
        emit('transformer_installed',model=name,layers=len(engine.layers),threads=threads,int8=use_int8,bf16=bf16 and not use_int8)


class CPULinearBridge(mn.Module):
    def __init__(self, source):
        super().__init__()
        self._linear = linear(source).eval()
        self.elapsed_seconds = 0.0
        self.calls = 0

    @torch.inference_mode()
    def __call__(self, x):
        tick = time.perf_counter()
        y = mx.array(self._linear(tensor(x)).numpy()).astype(x.dtype)
        self.elapsed_seconds += time.perf_counter()-tick
        self.calls += 1
        return y


def install_heads(model, emit):
    sources = [('codec',model.talker.codec_head)] + [
        (f'code_{i}',head) for i,head in enumerate(model.talker.code_predictor.lm_head)]
    bridges = []
    for name, source in sources:
        bridge = CPULinearBridge(source)
        dims = bridge._linear.weight.shape[1]
        x = mx.array(np.random.default_rng(42).normal(0,.1,(1,2,dims)).astype(np.float32))
        expected, actual = source(x), bridge(x)
        mx.eval(expected,actual)
        a,b = np.asarray(expected),np.asarray(actual)
        relative = float(np.linalg.norm(a-b)/max(np.linalg.norm(a),1e-9))
        if relative > .002:
            raise RuntimeError(f'{name} output head parity failed: {relative}')
        bridge.elapsed_seconds=0.0;bridge.calls=0
        bridges.append(bridge)
    model.talker.codec_head=bridges[0]
    model.talker.code_predictor.lm_head=bridges[1:]
    emit('output_heads_parity_passed',heads=len(bridges))
