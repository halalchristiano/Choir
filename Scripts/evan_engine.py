"""Real saved Evan voice, loaded once; incremental Qwen PCM, not mock speech."""
import importlib.metadata
import json
from pathlib import Path
import time

from evan_cache import file_digest
from evan_model_hashes import ModelHashes

ADAPTER_SHA = '96e1746c34d634a4cc2a60a90cd91697de67aa846029af2823867480037c969b'


class EvanEngine:
    def __init__(self, root, interval=0.64):
        print('EVAN_STAGE importing-runtime', flush=True)
        import mlx.core as mx
        import mlx.nn as nn
        from mlx_audio.tts.utils import load_model
        from voice_finetune_mlx import add_lora
        print('EVAN_STAGE runtime-imported', flush=True)
        self.mx = mx
        self.interval = interval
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
            model = load_model(str(snapshot), lazy=True)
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
            pcm_gain=0.85)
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
        import numpy as np
        self.mx.random.seed(seed)
        tokens = 0
        generator = self.model.generate(text=text, voice='choirreading', lang_code='english',
            stream=True, streaming_interval=self.interval, split_pattern=r'(?!)',
            max_tokens=900, temperature=0.7, top_p=0.9, top_k=50,
            repetition_penalty=1.05, verbose=False)
        try:
            for result in generator:
                if result.sample_rate != self.sample_rate:
                    raise ValueError('Sample rate changed during generation')
                self.mx.eval(result.audio)
                audio = np.asarray(result.audio).reshape(-1)
                if not np.isfinite(audio).all():
                    raise ValueError('Non-finite audio')
                tokens += result.token_count
                if tokens >= 900:
                    raise RuntimeError('Generation limit reached; incomplete passage not cached')
                if audio.size:
                    # Fixed gain: never normalize separate streaming chunks differently.
                    yield np.rint(np.clip(audio * 0.85, -1, 1)*32767).astype('<i2').tobytes()
        finally:
            generator.close()
            self.model.speech_tokenizer.decoder.reset_streaming_state()
            self.mx.clear_cache()
