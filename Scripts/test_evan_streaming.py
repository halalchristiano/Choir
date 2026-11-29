"""Protocol, cache, interruption and backpressure tests without a GPU."""
import json
from pathlib import Path
import queue
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from evan_cache import PassageCache, identity
from evan_client import render
from evan_server import Job, Worker, handler, split_text


class FakeEngine:
    sample_rate = 24000
    profile = {'test': True, 'voice': 'fixture-not-Evan'}
    load_seconds = 0
    calls = 0

    def chunks(self, text, seed):
        self.calls += 1
        for _ in range(3):
            yield struct.pack('<h', 2000) * 2400


class StreamingTests(unittest.TestCase):
    def test_split_keeps_every_word_and_punctuation(self):
        text = 'One God.\nTwo sentences! '+('A long phrase with punctuation, ' * 30)+'End.'
        chunks = split_text(text)
        self.assertEqual(' '.join(text.split()), ' '.join(' '.join(chunks).split()))
        self.assertTrue(all(len(x) <= 320 for x in chunks))
        with self.assertRaises(ValueError):
            split_text('x'*400)

    def test_cache_bound_to_voice_text_and_take_and_detects_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            c = PassageCache(d)
            profile = {'voice': 'one'}
            key = identity('One.', profile)
            row, path = c.put(key, b'\x01\x02'*5000, text='One.', profile=profile,
                             take=0, sample_rate=24000, metrics={})
            self.assertIsNotNone(c.get(key))
            self.assertIsNone(c.get(identity('One.', {'voice': 'two'})))
            self.assertIsNone(c.get(identity('One.', profile, 1)))
            path.write_bytes(b'corrupt')
            self.assertIsNone(c.get(key))
            with self.assertRaises(ValueError):
                c.paths('../../bad')

    def test_second_request_reuses_audio_and_changes_only_missed_sentence(self):
        with tempfile.TemporaryDirectory() as d:
            engine = FakeEngine()
            worker = Worker(lambda: engine, d)
            self.assertTrue(worker.ready.wait(2))
            def run(texts):
                j = Job(texts)
                worker.jobs.put(j)
                result = []
                while True:
                    event = j.events.get(timeout=3)
                    result.append(event)
                    if event['type'] in ('done', 'error'):
                        return result
            first = run(['One.', 'Two.'])
            second = run(['One.', 'Three.'])
            self.assertEqual(engine.calls, 3)
            self.assertEqual(second[-1]['cache_hits'], 1)
            segments = [e for e in second if e['type'] == 'segment']
            self.assertEqual([e['cached'] for e in segments], [True, False])
            self.assertEqual(first[-1]['review_status'], 'unreviewed')

    def test_cancellation_does_not_cache_partial_audio_or_block_next_job(self):
        class Slow(FakeEngine):
            def chunks(self, text, seed):
                for _ in range(100):
                    time.sleep(.005)
                    yield struct.pack('<h', 2000) * 2400
        with tempfile.TemporaryDirectory() as d:
            worker = Worker(Slow, d)
            self.assertTrue(worker.ready.wait(2))
            job = Job(['Cancel me.'])
            worker.jobs.put(job)
            while job.events.get(timeout=3)['type'] != 'audio':
                pass
            job.cancelled.set()
            worker.jobs.join()
            self.assertFalse(list(Path(d).rglob('*.json')))

    def test_backpressure_is_bounded_and_cancellable(self):
        j = Job(['One.'])
        for _ in range(8):
            j.emit({'type': 'audio'})
        result = []
        def emit():
            try:
                j.emit({'type': 'audio'})
            except InterruptedError:
                result.append('cancelled')
        t = threading.Thread(target=emit)
        t.start()
        time.sleep(.05)
        self.assertTrue(t.is_alive())
        self.assertEqual(j.events.qsize(), 8)
        j.cancelled.set()
        t.join(1)
        self.assertEqual(result, ['cancelled'])

    def test_http_to_atomic_wav_and_auth(self):
        with tempfile.TemporaryDirectory() as d:
            worker = Worker(FakeEngine, Path(d)/'cache')
            self.assertTrue(worker.ready.wait(2))
            server = ThreadingHTTPServer(('127.0.0.1', 0), handler(worker, 'test-secret'))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            url = f'http://127.0.0.1:{server.server_port}'
            try:
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(url+'/health')
                self.assertEqual(ctx.exception.code, 401)
                r = render(url, {'segments': ['One.']}, Path(d)/'out.wav', 'test-secret')
                self.assertEqual(r['segments'][0]['audio_sha256'], r['audio_sha256'])
                self.assertEqual(r['review_status'], 'unreviewed')
                with self.assertRaises(FileExistsError):
                    render(url, {'text': 'One.'}, Path(d)/'out.wav', 'test-secret')
                r2 = render(url, {'segments': ['One.']}, Path(d)/'replay.wav', 'test-secret')
                self.assertEqual(r2['metrics']['cache_hits'], 1)
                self.assertEqual(r['audio_sha256'], r2['audio_sha256'])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == '__main__':
    unittest.main()
