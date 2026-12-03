"""Mandatory capture, offline replay and bounded low-priority lookahead."""
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

from evan_client import prefetch
from evan_cache import identity
from evan_library_cache import LibraryPassageCache
from evan_library_outbox import DurableLibraryOutbox
from evan_server import Worker, Job, handler
from test_evan_streaming import FakeEngine


def collect(worker, texts):
    job = Job(texts)
    worker.jobs.put(job)
    events = []
    while True:
        event = job.events.get(timeout=5)
        events.append(event)
        if event['type'] in ('done', 'error'):
            return events


class CapturePrefetchTests(unittest.TestCase):
    def test_production_capture_is_required(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(ValueError, 'durable library outbox'):
                Worker(FakeEngine, temp, require_capture=True)
            result = subprocess.run([sys.executable, str(Path(__file__).with_name('evan_server.py')),
                '--voice-root', temp, '--cache', temp], env=dict(os.environ, CHOIR_EVAN_LIBRARY=''),
                capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('capture cannot be disabled', result.stderr)
            self.assertNotIn('EVAN_STAGE', result.stdout)

    def test_offline_archive_preserves_and_replays_completed_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            outbox = DurableLibraryOutbox(root/'ssd', root/'offline', retry_seconds=.02)
            engine = FakeEngine()
            engine.last_metrics = {'generator_seconds': .1}
            worker = Worker(lambda:engine, root/'cache', outbox=outbox, require_capture=True)
            try:
                self.assertTrue(worker.ready.wait(2))
                first = collect(worker, ['Ferenc reads a short passage.'])
                self.assertEqual(first[-1]['type'], 'done')
                self.assertEqual(outbox.status()['pending'], 1)
                self.assertFalse((root/'offline').exists())
                # Remove ordinary cache to prove outbox capture survives separately.
                for path in (root/'cache').rglob('*'):
                    if path.is_file(): path.unlink()
                second = collect(worker, ['Ferenc reads a short passage.'])
                self.assertEqual(engine.calls, 1)
                self.assertEqual(second[-1]['cache_hits'], 1)
                segment = next(e for e in second if e['type']=='segment')
                self.assertNotIn('engine', segment['metrics'])
                self.assertIn('library_spool_seconds', segment['metrics'])
            finally:
                outbox.close()

    def test_prefetch_saves_audio_and_following_speech_reuses_it(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); archive=root/'archive'; archive.mkdir()
            outbox = DurableLibraryOutbox(root/'ssd', archive)
            engine = FakeEngine()
            worker = Worker(lambda:engine, root/'cache', outbox=outbox, require_capture=True)
            try:
                self.assertTrue(worker.ready.wait(2))
                worker.prefetch_jobs.put(Job(['Next sentence.', 'Then this sentence.'], prefetch=True))
                worker.prefetch_jobs.join()
                self.assertEqual(worker.last_prefetch['status'], 'complete')
                result = collect(worker, ['Next sentence.', 'Then this sentence.'])
                self.assertEqual(engine.calls, 2)
                self.assertEqual(result[-1]['cache_hits'], 2)
                self.assertEqual(outbox.status()['pending']+outbox.status()['delivered_retained'], 2)
            finally:
                outbox.close()

    def test_interactive_request_preempts_unfinished_prefetch(self):
        begun, release = threading.Event(), threading.Event()
        class Controlled(FakeEngine):
            def chunks(self, text, seed):
                if text=='Background.':
                    begun.set(); release.wait(3)
                yield from super().chunks(text, seed)
        with tempfile.TemporaryDirectory() as temp:
            engine=Controlled();worker=Worker(lambda:engine, temp)
            self.assertTrue(worker.ready.wait(2))
            worker.prefetch_jobs.put(Job(['Background.'], prefetch=True))
            self.assertTrue(begun.wait(2))
            job=Job(['Listen now.']); worker.jobs.put(job); release.set()
            while job.events.get(timeout=3)['type']!='done': pass
            worker.prefetch_jobs.join()
            self.assertEqual(worker.last_prefetch['status'], 'preempted')
            self.assertIsNone(worker.cache.get(identity('Background.',engine.profile,0)))

    def test_prefetch_http_auth_bounds_and_health(self):
        with tempfile.TemporaryDirectory() as temp:
            worker=Worker(FakeEngine,temp);self.assertTrue(worker.ready.wait(2))
            server=ThreadingHTTPServer(('127.0.0.1',0),handler(worker,'secret'))
            threading.Thread(target=server.serve_forever,daemon=True).start()
            url=f'http://127.0.0.1:{server.server_port}'
            def request(body, token='secret'):
                return urllib.request.urlopen(urllib.request.Request(url+'/v1/prefetch',
                    data=json.dumps(body).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+token}),timeout=3)
            try:
                with self.assertRaises(urllib.error.HTTPError) as ctx:request({'text':'One.'},'wrong')
                self.assertEqual(ctx.exception.code,401)
                with self.assertRaises(urllib.error.HTTPError) as ctx:request({'segments':['One.','Two.','Three.']})
                self.assertEqual(ctx.exception.code,400)
                with request({'segments':['One.','Two.']}) as response:
                    self.assertEqual(response.status,202)
                    self.assertTrue(json.load(response)['queued'])
                worker.prefetch_jobs.join()
                self.assertTrue(prefetch(url, {'segments':['One.']}, 'secret')['queued'])
                worker.prefetch_jobs.join()
                with urllib.request.urlopen(urllib.request.Request(url+'/health',headers={'Authorization':'Bearer secret'})) as response:
                    health=json.load(response)
                self.assertEqual(health['last_prefetch']['status'],'complete')
                self.assertEqual(health['lookahead_chunks'],32)
            finally:
                server.shutdown();server.server_close()

    def test_existing_long_recording_remains_playable(self):
        with tempfile.TemporaryDirectory() as temp:
            engine=FakeEngine();worker=Worker(lambda:engine,temp)
            self.assertTrue(worker.ready.wait(2))
            key=identity('Existing long passage.',engine.profile,0)
            worker.cache.put(key,struct.pack('<h',2000)*24000*121,
                text='Existing long passage.',profile=engine.profile,take=0,
                sample_rate=24000,metrics={})
            result=collect(worker,['Existing long passage.'])
            self.assertEqual(result[-1]['type'],'done')
            self.assertEqual(result[-1]['cache_hits'],1)
            self.assertEqual(result[-1]['audio_seconds'],121)
            self.assertEqual(engine.calls,0)

    def test_read_only_bridge_can_wait_for_archive_without_creating_it(self):
        with tempfile.TemporaryDirectory() as temp:
            archive=Path(temp)/'missing'
            bridge=LibraryPassageCache(archive,create_incoming=False)
            self.assertIsNone(bridge.get('0'*64))
            self.assertFalse(archive.exists())

if __name__=='__main__':unittest.main()
