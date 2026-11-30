import json
from pathlib import Path
import shutil
import sqlite3
import struct
import tempfile
import unittest

from evan_cache import PassageCache, identity
from evan_library_cache import LibraryPassageCache, LibraryCacheError
from evan_server import Worker, Job
from test_evan_streaming import FakeEngine


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.library = LibraryPassageCache(self.root/'library')
        self.engine = FakeEngine()
        self.key = identity('Evan reads.', self.engine.profile)
        self.found = PassageCache(self.root/'source').put(self.key,
            struct.pack('<h',2000)*7200, text='Evan reads.', profile=self.engine.profile,
            take=0, sample_rate=24000, metrics={})

    def publish_fixture(self, found=None):
        row, path = found or self.found
        obj = self.library.root/'objects'/row['audio_sha256'][:2]/path.name
        obj.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, obj)
        with sqlite3.connect(self.library.root/'library.sqlite3') as db:
            db.execute('CREATE TABLE IF NOT EXISTS recordings(hash TEXT PRIMARY KEY,object_path TEXT,bytes INTEGER,seconds REAL)')
            db.execute('CREATE TABLE IF NOT EXISTS compatible_passages(key TEXT PRIMARY KEY,hash TEXT,receipt TEXT)')
            db.execute('INSERT OR REPLACE INTO recordings VALUES (?,?,?,?)',
                       (row['audio_sha256'], str(obj), obj.stat().st_size, .3))
            db.execute('INSERT OR REPLACE INTO compatible_passages VALUES (?,?,?)',
                       (row['key'],row['audio_sha256'],json.dumps(row)))
        return obj

    @staticmethod
    def run_job(worker, text):
        assert worker.ready.wait(2)
        job = Job([text]); worker.jobs.put(job)
        while True:
            event = job.events.get(timeout=5)
            if event['type'] in ('done','error'):
                return event

    def test_library_hit_avoids_inference_only_for_exact_profile_and_take(self):
        self.publish_fixture()
        worker = Worker(lambda:self.engine, self.root/'empty', library=self.library)
        result = self.run_job(worker, 'Evan reads.')
        self.assertEqual(result['type'], 'done')
        self.assertEqual(result['cache_hits'], 1)
        self.assertEqual(self.engine.calls, 0)
        self.assertIsNone(self.library.get(identity('Evan reads.', {'voice':'changed'})))
        self.assertIsNone(self.library.get(identity('Evan reads.', self.engine.profile, 1)))

    def test_new_generation_is_queued_durably_and_cache_hit_recovers_queue(self):
        worker = Worker(lambda:self.engine, self.root/'cache', library=self.library)
        self.assertEqual(self.run_job(worker, 'A new reading.')['type'], 'done')
        key = identity('A new reading.', self.engine.profile)
        queued = PassageCache(self.library.incoming).get(key)
        self.assertIsNotNone(queued)
        expected = queued[0]['audio_sha256']
        # Simulate an absent queue after cached generation; another request must
        # enqueue the saved take without running the engine again.
        queued[1].unlink(); queued[1].with_suffix('.json').unlink()
        self.assertEqual(self.run_job(worker, 'A new reading.')['cache_hits'], 1)
        self.assertEqual(self.engine.calls, 1)
        shutil.rmtree(self.root/'cache')
        self.assertEqual(PassageCache(self.library.incoming).get(key)[0]['audio_sha256'], expected)

    def test_corrupt_or_conflicting_audio_is_never_reused_or_overwritten(self):
        obj = self.publish_fixture()
        obj.write_bytes(b'corrupt')
        with self.assertRaises(LibraryCacheError): self.library.get(self.key)
        self.library.enqueue(self.found)
        other = PassageCache(self.root/'other').put(self.key, struct.pack('<h',3000)*7200,
            text='Evan reads.', profile=self.engine.profile, take=0, sample_rate=24000, metrics={})
        with self.assertRaises(LibraryCacheError): self.library.enqueue(other)
        self.assertEqual(PassageCache(self.library.incoming).get(self.key)[0]['audio_sha256'],
                         self.found[0]['audio_sha256'])

    def test_interrupted_queue_never_overwrites_different_pcm(self):
        self.library.enqueue(self.found)
        audio, receipt = PassageCache(self.library.incoming).paths(self.key)
        receipt.unlink()
        self.library.enqueue(self.found)  # Complete same-take orphan safely.
        receipt.unlink()
        audio.write_bytes(b'different incomplete bytes')
        with self.assertRaises(LibraryCacheError): self.library.enqueue(self.found)
        self.assertEqual(audio.read_bytes(), b'different incomplete bytes')

    def test_archive_only_or_revoked_entries_cannot_bypass_compatibility(self):
        self.library.enqueue(self.found)
        self.assertIsNone(self.library.get(self.key))
        self.publish_fixture()
        with sqlite3.connect(self.library.root/'library.sqlite3') as db:
            db.execute('DELETE FROM compatible_passages WHERE key=?', (self.key,))
        self.assertIsNone(self.library.get(self.key))


if __name__ == '__main__':
    unittest.main()
