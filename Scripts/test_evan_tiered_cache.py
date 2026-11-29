from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from evan_cache import identity
from evan_tiered_cache import TieredPassageCache, CacheSpaceError

PROFILE = {'voice': 'explicit-test-fixture'}
PCM = b'\x11\x01'*20000


def put(cache, text):
    key = identity(text, PROFILE)
    return key, cache.put(key, PCM, text=text, profile=PROFILE, take=0,
                          sample_rate=24000, metrics={'seconds': len(PCM)/48000})


class TieredCacheTests(unittest.TestCase):
    def test_slow_archive_does_not_block_completed_local_audio(self):
        with tempfile.TemporaryDirectory() as d:
            c = TieredPassageCache(Path(d)/'archive', Path(d)/'hot', reserve=0)
            gate = threading.Event(); entered = threading.Event()
            original = c.archive.put
            def delayed(*args, **kwargs):
                entered.set(); gate.wait(5)
                return original(*args, **kwargs)
            try:
                with patch.object(c.archive, 'put', side_effect=delayed):
                    key, completed = put(c, 'A first passage.')
                    self.assertTrue(entered.wait(1))
                    self.assertEqual(c.get(key)[0]['audio_sha256'], completed[0]['audio_sha256'])
                    self.assertEqual(c.status()['pending'], 1)
                    gate.set()
                    self.assertTrue(c.wait_for_archive())
                self.assertEqual(c.archive.get(key)[0]['audio_sha256'], completed[0]['audio_sha256'])
            finally:
                gate.set(); c.close()

    def test_eviction_requires_verified_archive_and_promotes_identical_audio(self):
        with tempfile.TemporaryDirectory() as d:
            c = TieredPassageCache(Path(d)/'archive', Path(d)/'hot', maximum=100000, reserve=0)
            try:
                key, first = put(c, 'One.')
                self.assertTrue(c.wait_for_archive())
                put(c, 'Two.'); self.assertTrue(c.wait_for_archive())
                put(c, 'Three.'); self.assertTrue(c.wait_for_archive())
                self.assertIsNone(c.hot.get(key))
                restored = c.get(key)
                self.assertEqual(restored[0]['audio_sha256'], first[0]['audio_sha256'])
                self.assertLessEqual(c.status()['hot_bytes'], 100000)
            finally:
                c.close()

    def test_failed_archive_keeps_local_copy_and_resumes_after_restart(self):
        with tempfile.TemporaryDirectory() as d:
            archive, hot = Path(d)/'archive', Path(d)/'hot'
            c = TieredPassageCache(archive, hot, maximum=80000, reserve=0)
            try:
                with patch.object(c.archive, 'put', side_effect=OSError('archive unavailable')):
                    key, completed = put(c, 'Preserve this recording.')
                    self.assertFalse(c.wait_for_archive())
                    self.assertIn('archive unavailable', c.status()['archive_error'])
                    with self.assertRaises(CacheSpaceError): put(c, 'Do not evict the unsaved copy.')
                    self.assertIsNotNone(c.hot.get(key))
            finally:
                c.close()
            recovered = TieredPassageCache(archive, hot, maximum=80000, reserve=0)
            try:
                self.assertTrue(recovered.wait_for_archive())
                self.assertEqual(recovered.archive.get(key)[0]['audio_sha256'], completed[0]['audio_sha256'])
            finally:
                recovered.close()
