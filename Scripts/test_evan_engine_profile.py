import struct
import sys
import types
import unittest
from unittest.mock import patch

from evan_engine import EvanEngine, ends_with_allocator_clear, call_streaming_post_load


def trailing_clear():
    yield None
    mx.clear_cache()


def non_trailing_clear():
    mx.clear_cache()
    yield None


def loader_hook(cls, model, path):
    model.speech_tokenizer.decoder = mx.compile(model.speech_tokenizer.decoder)
    model.other_compiled = mx.compile(lambda value: value)
    return model


class Array:
    def __init__(self, values):
        self.values = list(values)
        self.size = len(self.values)

    def reshape(self, _):
        return self

    def __mul__(self, scale):
        return Array(v*scale for v in self.values)

    def astype(self, _):
        return self

    def tobytes(self):
        return struct.pack('<'+'h'*len(self.values), *(int(v) for v in self.values))


class Clock:
    value = 0.0

    def tick(self, seconds):
        self.value += seconds

    def monotonic(self):
        return self.value


class ProfileTests(unittest.TestCase):
    def fixture(self, *, upstream=True, profiling=True, invalid=False):
        clock = Clock()
        mx = types.SimpleNamespace(clears=0, random=types.SimpleNamespace(seed=lambda _: None))
        mx.eval = lambda _: clock.tick(.1)
        def clear():
            mx.clears += 1
            clock.tick(.4)
        mx.clear_cache = clear
        class Decoder:
            resets = 0
            def streaming_step(self):
                clock.tick(1)
                return Array([.1]*10)
            def reset_streaming_state(self):
                self.resets += 1
                clock.tick(.2)
        decoder = Decoder()
        class Model:
            speech_tokenizer = types.SimpleNamespace(decoder=decoder)
            def generate(self, **_):
                for index in range(2):
                    clock.tick(2)
                    audio = decoder.streaming_step()
                    yield types.SimpleNamespace(audio=audio, sample_rate=100 if not invalid else 50,
                                                token_count=1)
                if upstream:
                    mx.clear_cache()
        engine = EvanEngine.__new__(EvanEngine)
        engine.mx = mx
        engine.model = Model()
        engine.sample_rate = 100
        engine.interval = .64
        engine.profile_decoder = profiling
        engine._upstream_clears_allocator = upstream
        engine._generating = False
        engine.last_metrics = None
        np = types.SimpleNamespace(asarray=lambda value: value,
            isfinite=lambda value: types.SimpleNamespace(all=lambda: True),
            clip=lambda value, low, high: Array(min(high, max(low, v)) for v in value.values),
            rint=lambda value: Array(round(v) for v in value.values))
        return engine, clock, mx, decoder, np

    def test_loader_preserves_weighted_decoder_without_global_patch(self):
        class Decoder:
            weights = [1, 2, 3]
            def streaming_step(self):
                return self.weights
            def reset_streaming_state(self):
                pass
        decoder = Decoder()
        model = types.SimpleNamespace(speech_tokenizer=types.SimpleNamespace(decoder=decoder))
        compiled = []
        def compile_function(function, *args, **kwargs):
            compiled.append(function)
            return function
        mx = types.SimpleNamespace(compile=compile_function)
        result = call_streaming_post_load(loader_hook, object, model, 'fixture', mx, Decoder)
        self.assertIs(result.speech_tokenizer.decoder, decoder)
        self.assertEqual(result.speech_tokenizer.decoder.streaming_step(), [1, 2, 3])
        self.assertEqual(len(compiled), 1)  # Unrelated function compilation still delegates.
        self.assertIs(mx.compile, compile_function)
        self.assertNotIn('mx', loader_hook.__globals__)

    def test_verified_source_shape(self):
        self.assertTrue(ends_with_allocator_clear(trailing_clear))
        self.assertFalse(ends_with_allocator_clear(non_trailing_clear))
        self.assertFalse(ends_with_allocator_clear(len))

    def test_model_decoder_and_consumer_time_are_separate(self):
        engine, clock, mx, decoder, np = self.fixture()
        original = decoder.streaming_step
        with patch.dict(sys.modules, {'numpy': np}), patch('evan_engine.time.monotonic', clock.monotonic):
            chunks = engine.chunks('Neutral fixture.', 1)
            first = next(chunks)
            clock.tick(5)  # A slow consumer is not slower inference.
            second = next(chunks)
            with self.assertRaises(StopIteration):
                next(chunks)
        self.assertEqual(first, second)
        m = engine.last_metrics
        self.assertAlmostEqual(m['consumer_wait_seconds'], 5)
        self.assertAlmostEqual(m['decoder_seconds'], 2.2)
        self.assertAlmostEqual(m['generator_seconds'], 6.6)
        self.assertAlmostEqual(m['pcm_seconds'], .2)
        self.assertEqual(m['decoder_calls'], 2)
        self.assertTrue(m['completed'])
        self.assertTrue(m['skipped_redundant_allocator_clear'])
        self.assertEqual(mx.clears, 1)
        self.assertEqual(decoder.streaming_step, original)
        self.assertFalse(engine._generating)

    def test_cancel_still_clears_and_resets(self):
        engine, clock, mx, decoder, np = self.fixture()
        with patch.dict(sys.modules, {'numpy': np}), patch('evan_engine.time.monotonic', clock.monotonic):
            chunks = engine.chunks('Neutral fixture.', 1)
            next(chunks)
            chunks.close()
        self.assertFalse(engine.last_metrics['completed'])
        self.assertEqual(mx.clears, 1)
        self.assertEqual(decoder.resets, 1)
        self.assertFalse(engine.last_metrics['skipped_redundant_allocator_clear'])

    def test_unknown_upstream_keeps_cleanup_and_errors_reset_metrics(self):
        engine, clock, mx, decoder, np = self.fixture(upstream=False, profiling=False)
        with patch.dict(sys.modules, {'numpy': np}), patch('evan_engine.time.monotonic', clock.monotonic):
            list(engine.chunks('Neutral fixture.', 1))
        self.assertEqual(mx.clears, 1)
        self.assertIsNone(engine.last_metrics['decoder_seconds'])
        bad, clock, mx, decoder, np = self.fixture(invalid=True)
        with patch.dict(sys.modules, {'numpy': np}), patch('evan_engine.time.monotonic', clock.monotonic):
            with self.assertRaisesRegex(ValueError, 'Sample rate'):
                list(bad.chunks('Neutral fixture.', 1))
        self.assertFalse(bad.last_metrics['completed'])
        self.assertEqual(bad.last_metrics['chunks'], 0)
        self.assertEqual(mx.clears, 1)


if __name__ == '__main__':
    unittest.main()
