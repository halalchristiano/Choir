import json
from pathlib import Path
import shutil
import struct
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from evan_cache import PassageCache, identity
from evan_library_cache import LibraryCacheError
from evan_library_outbox import DurableLibraryOutbox, OutboxSpaceError, deliver_job


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.archive = self.root/'archive'
        self.archive.mkdir()
        self.boxes = []
        self.addCleanup(self.close_boxes)

    def close_boxes(self):
        for box in reversed(self.boxes):
            box.close()

    def box(self, **kwargs):
        box = DurableLibraryOutbox(self.root/'ssd', self.archive, reserve_bytes=0,
            retry_seconds=.03, **kwargs)
        self.boxes.append(box)
        return box

    def take(self, text='An existing take.', value=2000):
        profile = {'voice':'fixture', 'version':1}
        key = identity(text, profile)
        return PassageCache(self.root/('source-'+str(value))).put(key, struct.pack('<h',value)*7200,
            text=text, profile=profile, take=0, sample_rate=24000, metrics={})

    @staticmethod
    def wait_error(box):
        deadline = time.monotonic()+2
        while time.monotonic() < deadline:
            if box.status()['archive_error']:
                return
            time.sleep(.01)
        raise AssertionError('No visible archive error')

    def test_slow_archive_does_not_block_completion_and_spool_survives_source_eviction(self):
        entered, release = threading.Event(), threading.Event()
        def delayed(directory, archive):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('test archive unavailable')
            deliver_job(directory, archive)
        box = self.box(deliver=delayed)
        row, source = self.take()
        box.enqueue((row, source))  # Returns while delivery is deliberately blocked.
        self.assertTrue(entered.wait(1))
        self.assertEqual(box.status()['pending'], 1)
        self.assertFalse(box.wait_for_archive(.02))
        shutil.rmtree(source.parent.parent)
        found = box.get(row['key'])
        self.assertEqual(found[0]['audio_sha256'], row['audio_sha256'])
        self.assertTrue(found[1].exists())
        release.set()
        self.assertTrue(box.wait_for_archive(2))
        self.assertTrue(found[1].exists())  # Delivery cannot invalidate a playback lease.
        box.release(row['key'])
        self.assertEqual(box.status()['delivered_retained'], 1)
        self.assertEqual(box.status()['accepted_this_run'], 1)

    def test_offline_archive_retries_without_restart_or_phantom_directory(self):
        self.archive.rmdir()
        box = self.box(delivery_timeout=2)
        row, source = self.take()
        box.enqueue((row, source))
        self.wait_error(box)
        self.assertFalse(self.archive.exists())
        self.assertEqual(box.status()['pending'], 1)
        self.archive.mkdir()
        self.assertTrue(box.wait_for_archive(5))
        self.assertIsNone(box.status()['archive_error'])
        self.assertEqual(box.status()['delivered_this_run'], 1)

    def test_restart_recovers_pending_without_source_and_preserves_alignment(self):
        def offline(*_): raise OSError('offline')
        row, source = self.take()
        raw = json.dumps({'sha256':row['audio_sha256'], 'word_times':[{'word':'An','start':0,'end':.1}]}, indent=3).encode()
        source.with_suffix('.check.json').write_bytes(raw)
        first = self.box(deliver=offline)
        first.enqueue((row, source))
        self.wait_error(first)
        self.assertTrue(first.close())
        shutil.rmtree(source.parent.parent)
        second = self.box()
        self.assertTrue(second.wait_for_archive(5))
        reports = list(self.archive.rglob('*.check.json'))
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0].read_bytes(), raw)
        self.assertEqual(second.get(row['key'])[0], row)
        second.release(row['key'])

    def test_full_spool_refuses_new_completion_but_never_evicts_pending(self):
        def offline(*_): raise OSError('offline')
        box = self.box(maximum_bytes=20000, deliver=offline)
        first = self.take('First.')
        second = self.take('Second.')
        box.enqueue(first)
        with self.assertRaises(OutboxSpaceError): box.enqueue(second)
        self.assertTrue(box.status()['storage_error'])
        self.assertEqual(box.status()['pending'], 1)
        self.assertIsNotNone(box.get(first[0]['key']))
        box.release(first[0]['key'])
        self.assertIsNone(box.get(second[0]['key']))

    def test_only_delivered_unpinned_entries_can_be_evicted(self):
        box = self.box(maximum_bytes=20000)
        first, second = self.take('First.'), self.take('Second.')
        box.enqueue(first)
        self.assertTrue(box.wait_for_archive(5))
        leased = box.get(first[0]['key'])
        with self.assertRaises(OutboxSpaceError): box.enqueue(second)
        self.assertTrue(leased[1].exists())
        box.release(first[0]['key'])
        box.enqueue(second)
        self.assertIsNone(box.get(first[0]['key']))
        self.assertTrue(box.wait_for_archive(5))

    def test_legacy_metadata_versions_and_new_timing_remain_distinct(self):
        box = self.box()
        row, source = self.take()
        legacy = {'text':row['text'], 'audio_sha256':row['audio_sha256'], 'seed':42,
                  'sample_rate':24000, 'mode':'fine_tuned', 'review_status':'unreviewed'}
        box.enqueue_legacy(legacy, source)
        self.assertTrue(box.wait_for_archive(5))
        raw = json.dumps({'sha256':row['audio_sha256'],'word_times':[]}, indent=2).encode()
        source.with_suffix('.check.json').write_bytes(raw)
        box.enqueue_legacy(legacy, source)
        self.assertTrue(box.wait_for_archive(5))
        self.assertEqual(box.status()['delivered_retained'], 2)
        receipts = [p for p in self.archive.rglob('*.json') if not p.name.endswith('.check.json')]
        self.assertEqual(len(receipts), 2)
        self.assertTrue(all(json.loads(p.read_bytes()) == legacy for p in receipts))
        self.assertEqual(list(self.archive.rglob('*.check.json'))[0].read_bytes(), raw)
        self.assertIsNone(box.get(row['key']))

    def test_exclusive_lock_conflict_and_corruption_fail_closed(self):
        def offline(*_): raise OSError('offline')
        box = self.box(deliver=offline)
        with self.assertRaisesRegex(LibraryCacheError, 'Another worker'):
            self.box(deliver=offline)
        row, source = self.take()
        box.enqueue((row, source))
        with self.assertRaisesRegex(LibraryCacheError, 'Conflicting'):
            box.enqueue(self.take(value=3000))
        found = box.get(row['key']); box.release(row['key'])
        found[1].write_bytes(b'corrupt')
        with self.assertRaises(LibraryCacheError): box.get(row['key'])
        self.assertEqual(box.status()['pending'], 1)

    def test_capacity_preflight_stops_caller_before_generation(self):
        def offline(*_): raise OSError('offline')
        box = self.box(maximum_bytes=20000, deliver=offline)
        box.enqueue(self.take())
        generated = []
        def synthesize():
            box.ensure_capacity(15000)
            generated.append('must not run')
        with self.assertRaises(OutboxSpaceError): synthesize()
        self.assertEqual(generated, [])
        self.assertEqual(box.status()['pending'], 1)
        with self.assertRaises(ValueError): box.ensure_capacity(-1)
        with self.assertRaises(ValueError): box.ensure_capacity(True)

    def test_stalled_delivery_child_is_bounded_and_keeps_pending_audio(self):
        import subprocess
        import sys
        real_popen = subprocess.Popen
        children = []
        def stalled(*args, **kwargs):
            child = real_popen([sys.executable, '-c', 'import time; time.sleep(10)'], **kwargs)
            children.append(child)
            return child
        with patch('evan_library_outbox.subprocess.Popen', side_effect=stalled):
            box = self.box(delivery_timeout=.05)
            row, source = self.take()
            box.enqueue((row, source))
            self.wait_error(box)
            self.assertIn('timed out', box.status()['archive_error'])
            self.assertEqual(box.status()['pending'], 1)
            self.assertIsNotNone(box.get(row['key']))
            box.release(row['key'])
            self.assertTrue(box.close())
        self.assertTrue(children)
        self.assertTrue(all(child.poll() is not None for child in children))

    def test_disk_reserve_blocks_before_copy(self):
        box = self.box()
        with patch('evan_library_outbox.shutil.disk_usage', return_value=shutil._ntuple_diskusage(100,90,10)):
            with self.assertRaises(OutboxSpaceError): box.enqueue(self.take())
        self.assertEqual(box.status()['accepted_this_run'], 0)
        self.assertEqual(box.status()['spool_bytes'], 0)


if __name__ == '__main__':
    unittest.main()
