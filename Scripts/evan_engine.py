"""Real saved Evan voice, loaded once; incremental Qwen PCM, not mock speech."""
import ast
import importlib.metadata
import inspect
import os
import textwrap
import json
from pathlib import Path
import time
import types

from evan_cache import file_digest
from evan_model_hashes import ModelHashes

ADAPTER_SHA = '96e1746c34d634a4cc2a60a90cd91697de67aa846029af2823867480037c969b'


def ends_with_allocator_clear(method):
    """Conservative proof for the installed generator, not a version guess.

    MLX Audio 0.6.1 Qwen base generate ends with mx.clear_cache(). Only normal
    exhaustion reaches that statement; cancellation/error still needs our clear.
    Unknown/wrapped implementations retain the original cleanup behavior.
    """
    try:
        node = ast.parse(textwrap.dedent(inspect.getsource(method))).body[0]
        call = node.body[-1].value
        return (isinstance(node.body[-1], ast.Expr) and isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute) and call.func.attr == 'clear_cache'
                and isinstance(call.func.value, ast.Name) and call.func.value.id == 'mx'
                and not call.args and not call.keywords)
    except (OSError, TypeError, AttributeError, IndexError, SyntaxError):
        return False


class StatefulDecoderCompileProxy:
    """Hook-local MLX view: retain the decoder's stateful streaming methods."""
    def __init__(self, mx, decoder_class):
        self.mx, self.decoder_class = mx, decoder_class

    def __getattr__(self, name):
        return getattr(self.mx, name)

    def compile(self, function=None, *args, **kwargs):
        if isinstance(function, self.decoder_class):
            if not callable(getattr(function, 'streaming_step', None)) or not callable(
                    getattr(function, 'reset_streaming_state', None)):
                raise RuntimeError('Decoder does not expose the required stateful stream API')
            return function
        return self.mx.compile(function, *args, **kwargs)


def call_streaming_post_load(hook, model_class, model, path, mx, decoder_class):
    """Run unchanged installed hook code with function-local compile handling.

    MLX Audio 0.6.1 wraps the whole decoder module in mx.compile, hiding
    streaming_step/reset_streaming_state. Its streaming generator requires those
    methods. Retain that exact weighted module; no global monkeypatch or change
    to installed source, quantization, decoder arithmetic or voice weights.
    """
    globals_copy = dict(hook.__globals__)
    globals_copy['mx'] = StatefulDecoderCompileProxy(mx, decoder_class)
    local_hook = types.FunctionType(hook.__code__, globals_copy, hook.__name__,
                                    hook.__defaults__, hook.__closure__)
    local_hook.__kwdefaults__ = hook.__kwdefaults__
    result = local_hook(model_class, model, path)
    decoder = result.speech_tokenizer.decoder
    if not isinstance(decoder, decoder_class) or not callable(getattr(decoder, 'streaming_step', None)):
        raise RuntimeError('Loaded decoder does not retain its streaming API')
    return result


def load_streaming_model(snapshot, mx):
    # Same installed loader primitives/order as mlx_audio.utils.load_model:
    # config -> sanitize weights -> configured quantization -> strict weights
    # -> eval mode -> post-load hook. Only the hook's whole-module compile differs.
    from mlx_audio.utils import load_config, load_weights, apply_quantization
    from mlx_audio.tts.models.qwen3_tts.qwen3_tts import Model, ModelConfig
    from mlx_audio.tts.models.qwen3_tts.speech_tokenizer import Qwen3TTSSpeechTokenizerDecoder
    snapshot = Path(snapshot)
    config = load_config(snapshot)
    if config.get('model_type') != 'qwen3_tts':
        raise ValueError('Saved Evan loader requires the pinned Qwen3 TTS model')
    config['model_path'] = str(snapshot)
    model = Model(ModelConfig.from_dict(config))
    weights = load_weights(snapshot)
    if hasattr(model, 'sanitize'):
        weights = model.sanitize(weights)
    apply_quantization(model, config, weights, getattr(model, 'model_quant_predicate', None))
    model.load_weights(list(weights.items()), strict=True)
    model.eval()
    return call_streaming_post_load(Model.post_load_hook.__func__, Model, model, snapshot,
                                    mx, Qwen3TTSSpeechTokenizerDecoder)


class EvanEngine:
    def __init__(self, root, interval=0.64, profile_decoder=None):
        print('EVAN_STAGE importing-runtime', flush=True)
        import mlx.core as mx
        import mlx.nn as nn
        from voice_finetune_mlx import add_lora
        print('EVAN_STAGE runtime-imported', flush=True)
        self.mx = mx
        self.interval = interval
        self.profile_decoder = (os.environ.get('CHOIR_EVAN_PROFILE_DECODER') == '1'
                                if profile_decoder is None else bool(profile_decoder))
        self.last_metrics = None
        self._generating = False
        root = Path(root)
        run = root / 'voice-run-02'
        config = json.loads((run / 'config.json').read_text())
        if file_digest(run/'best.safetensors') != ADAPTER_SHA:
            raise ValueError('Evan adapter differs from the approved voice identity')
        snapshot = root/'cache/huggingface/hub'/('models--'+config['base_model'].replace('/', '--'))/'snapshots'/config['base_revision']
        started = time.monotonic()
        mx.set_cache_limit(512 * 1024 * 1024)
        # CPU materialization avoids long Metal startup command timeouts on HDD.
        with mx.stream(mx.cpu):
            print('EVAN_STAGE loading-model', flush=True)
            model = load_streaming_model(snapshot, mx)
            add_lora(model, config['rank'], config['layers'])
            model.load_weights(str(run/'best.safetensors'), strict=False)
            speaker = mx.load(str(run/'speaker.safetensors'))['embedding']
            embedding = model.talker.get_input_embeddings()
            if isinstance(embedding, nn.QuantizedEmbedding):
                raise ValueError('Unexpected quantized speaker embedding')
            weights = embedding.weight
            weights[3000] = speaker.reshape(-1).astype(weights.dtype)
            embedding.weight = weights
            model.config.talker_config.spk_id = {'choirreading': 3000}
            model.supported_speakers = ['choirreading']
            model.eval()
            mx.eval(model.talker.parameters())
        if model.speech_tokenizer is None:
            raise RuntimeError('Speech tokenizer did not load')
        self.model = model
        self._upstream_clears_allocator = (
            getattr(model.config, 'tts_model_type', 'base') == 'base'
            and model.__class__.__module__.endswith('.qwen3_tts.qwen3_tts')
            and ends_with_allocator_clear(model.generate))
        self.sample_rate = model.sample_rate
        self.load_seconds = time.monotonic() - started
        hashes = ModelHashes(root/'evan-model-hashes.json')
        self.profile = dict(engine='evan-stream-v1', adapter_sha256=ADAPTER_SHA,
            speaker_sha256=file_digest(run/'speaker.safetensors'),
            base_model=config['base_model'], base_revision=config['base_revision'],
            # Bind the actual installed runtime and decoder, not just its label.
            model_files={str(p.relative_to(snapshot)): hashes.digest(p)
                         for p in sorted(snapshot.rglob('*'))
                         if p.is_file() and p.suffix in ('.safetensors', '.json')},
            runtime={p: importlib.metadata.version(p) for p in ('mlx', 'mlx-audio', 'transformers', 'tokenizers')},
            implementation_sha256=file_digest(__file__),
            interval=interval, temperature=0.7, top_p=0.9, top_k=50,
            repetition_penalty=1.05, max_tokens=900, sample_rate=self.sample_rate,
            pcm_gain=0.85, decoder_profiling=self.profile_decoder,
            decoder_loader='stateful-module-hook-local-v1')
        hashes.save()
        print('EVAN_STAGE warming-gpu', flush=True)
        # Pay first-kernel compilation before admitting a listener. This is an
        # incomplete internal warm-up, never a completed user recording.
        warm = self.chunks('Evan is ready to read.', 0)
        try:
            next(warm)
        finally:
            warm.close()
        print(f'EVAN_READY model_load_seconds={self.load_seconds:.3f}', flush=True)

    def chunks(self, text, seed):
        if self._generating:
            raise RuntimeError('EvanEngine has one model owner; concurrent generation is unsupported')
        self._generating = True
        self.last_metrics = None
        started = time.monotonic()
        metrics = dict(generator_seconds=0.0, pcm_seconds=0.0, consumer_wait_seconds=0.0,
                       decoder_seconds=0.0 if self.profile_decoder else None,
                       decoder_calls=0, close_seconds=0.0, reset_seconds=0.0,
                       allocator_clear_seconds=0.0, first_pcm_seconds=None,
                       chunks=0, samples=0, tokens=0, completed=False,
                       decoder_profiling=self.profile_decoder,
                       skipped_redundant_allocator_clear=False)
        generator = None
        original_decoder = None
        decoder_had_override = False
        decoder = self.model.speech_tokenizer.decoder
        try:
            import numpy as np
            self.mx.random.seed(seed)
            if self.profile_decoder:
                original_decoder = decoder.streaming_step
                decoder_had_override = "streaming_step" in vars(decoder)
                def timed_decoder(*args, **kwargs):
                    tick = time.monotonic()
                    try:
                        value = original_decoder(*args, **kwargs)
                        # Opt-in diagnostic synchronization attributes queued decoder
                        # work here; this changes scheduling, not model precision.
                        self.mx.eval(value)
                        return value
                    finally:
                        metrics['decoder_seconds'] += time.monotonic()-tick
                        metrics['decoder_calls'] += 1
                decoder.streaming_step = timed_decoder
            generator = self.model.generate(text=text, voice='choirreading', lang_code='english',
                stream=True, streaming_interval=self.interval, split_pattern=r'(?!)',
                max_tokens=900, temperature=0.7, top_p=0.9, top_k=50,
                repetition_penalty=1.05, verbose=False)
            metrics['setup_seconds'] = time.monotonic()-started
            while True:
                tick = time.monotonic()
                try:
                    result = next(generator)
                except StopIteration:
                    metrics['completed'] = True
                    break
                finally:
                    metrics['generator_seconds'] += time.monotonic()-tick
                tick = time.monotonic()
                try:
                    if result.sample_rate != self.sample_rate:
                        raise ValueError('Sample rate changed during generation')
                    self.mx.eval(result.audio)
                    audio = np.asarray(result.audio).reshape(-1)
                    if not np.isfinite(audio).all():
                        raise ValueError('Non-finite audio')
                    metrics['tokens'] += result.token_count
                    if metrics['tokens'] >= 900:
                        raise RuntimeError('Generation limit reached; incomplete passage not cached')
                    block = (np.rint(np.clip(audio * 0.85, -1, 1)*32767)
                             .astype('<i2').tobytes()) if audio.size else None
                finally:
                    metrics['pcm_seconds'] += time.monotonic()-tick
                if block:
                    metrics['samples'] += len(block)//2
                    metrics['chunks'] += 1
                    if metrics['first_pcm_seconds'] is None:
                        metrics['first_pcm_seconds'] = time.monotonic()-started
                    tick = time.monotonic()
                    try:
                        yield block
                    finally:
                        # Includes caller scheduling/output backpressure while the
                        # generator is suspended; it is not model computation.
                        metrics['consumer_wait_seconds'] += time.monotonic()-tick
        finally:
            try:
                tick = time.monotonic()
                try:
                    if generator is not None:
                        generator.close()
                finally:
                    metrics['close_seconds'] = time.monotonic()-tick
                    if original_decoder is not None:
                        if decoder_had_override:
                            decoder.streaming_step = original_decoder
                        else:
                            delattr(decoder, "streaming_step")
                    tick = time.monotonic()
                    try:
                        decoder.reset_streaming_state()
                    finally:
                        metrics['reset_seconds'] = time.monotonic()-tick
                        if metrics['completed'] and self._upstream_clears_allocator:
                            metrics['skipped_redundant_allocator_clear'] = True
                        else:
                            tick = time.monotonic()
                            try:
                                self.mx.clear_cache()
                            finally:
                                metrics['allocator_clear_seconds'] = time.monotonic()-tick
            finally:
                metrics['elapsed_seconds'] = time.monotonic()-started
                metrics['audio_seconds'] = metrics['samples']/self.sample_rate
                metrics['compute_seconds'] = (metrics['generator_seconds']+metrics['pcm_seconds']
                    +metrics['close_seconds']+metrics['reset_seconds']+metrics['allocator_clear_seconds'])
                metrics['compute_real_time_factor'] = (metrics['compute_seconds']/metrics['audio_seconds']
                    if metrics['audio_seconds'] else None)
                if self.profile_decoder:
                    metrics['non_decoder_generator_seconds'] = max(
                        0.0, metrics['generator_seconds']-metrics['decoder_seconds'])
                self.last_metrics = metrics
                self._generating = False
