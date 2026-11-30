import json
from pathlib import Path
import struct
import tempfile
import unittest
from evan_cache import identity
from evan_shared_cache import SharedPassageCache, SharedCacheError
from evan_server import Worker, Job
from test_evan_streaming import FakeEngine


class Objects:
    def __init__(self): self.values, self.fail = {}, False
    def get(self, key): return self.values.get(key)
    def put_if_absent(self, key, payload):
        if self.fail: raise SharedCacheError('offline')
        return self.values.setdefault(key, payload)


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.objects = Path(self.tmp.name), Objects()
        self.profile = {'engine': 'native-v1', 'voice_hash': 'fixture'}
        self.key = identity('Public passage.', self.profile)
        self.metadata = dict(text='Public passage.', profile=self.profile, take=0,
                             sample_rate=24000, metrics={})
        self.pcm = struct.pack('<h', 2000)*7200
    def cache(self, name): return SharedPassageCache(self.root/name, self.objects)

    def test_new_worker_and_restart_reuse_identical_audio(self):
        first = self.cache('one').put(self.key, self.pcm, **self.metadata)
        second = self.cache('two').get(self.key)
        self.assertEqual(first[1].read_bytes(), second[1].read_bytes())
        self.assertEqual(self.cache('two').get(self.key)[0], second[0])
        self.assertEqual(len(self.objects.values), 1)

    def test_voice_version_and_take_do_not_share(self):
        self.cache('one').put(self.key, self.pcm, **self.metadata)
        self.assertIsNone(self.cache('two').get(identity('Public passage.', {'engine':'v2'})))
        self.assertIsNone(self.cache('two').get(identity('Public passage.', self.profile, 1)))

    def test_corruption_is_rejected_before_local_promotion(self):
        self.cache('one').put(self.key, self.pcm, **self.metadata)
        obj = json.loads(self.objects.values[self.key]); obj['receipt']['audio_sha256'] = '0'*64
        self.objects.values[self.key] = json.dumps(obj).encode()
        with self.assertRaises(SharedCacheError): self.cache('two').get(self.key)
        self.assertFalse(list((self.root/'two').glob('*/*.wav')))

    def test_failed_upload_is_recovered_without_generation(self):
        self.objects.fail = True
        with self.assertRaises(SharedCacheError): self.cache('one').put(self.key, self.pcm, **self.metadata)
        self.assertTrue(list((self.root/'one/pending').glob('*/*.wav')))
        self.objects.fail = False
        restarted = self.cache('one'); restarted.recover()
        self.assertIsNotNone(self.cache('two').get(self.key))
        self.assertFalse(list((self.root/'one/pending').glob('*/*.wav')))

    def test_concurrent_different_take_cannot_overwrite_or_misreport_hash(self):
        first = self.cache('one').put(self.key, self.pcm, **self.metadata)
        with self.assertRaises(SharedCacheError):
            self.cache('two').put(self.key, struct.pack('<h',3000)*7200, **self.metadata)
        self.assertEqual(self.cache('two').get(self.key)[0]['audio_sha256'], first[0]['audio_sha256'])

    def test_same_worker_recovers_pending_on_lookup(self):
        cache = self.cache('one'); self.objects.fail = True
        with self.assertRaises(SharedCacheError): cache.put(self.key, self.pcm, **self.metadata)
        self.objects.fail = False
        self.assertIsNotNone(cache.get(self.key))
        self.assertIsNotNone(self.cache('fresh').get(self.key))

    def test_two_workers_share_public_but_not_unlisted_text(self):
        def run(worker, text):
            job = Job([text]); worker.jobs.put(job)
            while True:
                row = job.events.get(timeout=5)
                if row['type'] in ('done','error'): return row
        engines = [FakeEngine(), FakeEngine()]
        workers = [Worker(lambda e=e:e, self.root/f'private{i}',
                   shared_cache=self.cache(str(i)), shared_texts={'Public passage.'})
                   for i,e in enumerate(engines)]
        for w in workers: self.assertTrue(w.ready.wait(2))
        self.assertEqual(run(workers[0], 'Public passage.')['cache_hits'], 0)
        self.assertEqual(run(workers[1], 'Public passage.')['cache_hits'], 1)
        self.assertEqual(engines[1].calls, 0)
        for w in workers: self.assertEqual(run(w, 'Private fixture.')['cache_hits'], 0)
        self.assertEqual(len(self.objects.values), 1)


if __name__ == '__main__': unittest.main()
