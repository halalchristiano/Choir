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


class LegacyQueueTests(unittest.TestCase):
    def test_original_metadata_and_distinct_provenance_survive_without_modern_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = LibraryPassageCache(root/'library')
            profile = {'fixture': True}
            key = identity('An old take.', profile)
            row, source = PassageCache(root/'source').put(key, struct.pack('<h', 1000)*7200,
                text='An old take.', profile=profile, take=0, sample_rate=24000, metrics={})
            legacy = dict(text='An old take.', generation_text='An old take.',
                audio_sha256=row['audio_sha256'], mode='fine_tuned', seed=42,
                sample_rate=24000, review_status='unreviewed', original_extra={'kept': True})
            library.enqueue_legacy(legacy, source)
            library.enqueue_legacy(legacy, source)
            receipts = list((library.incoming/'legacy').rglob('*.json'))
            self.assertEqual(len(receipts), 1)
            self.assertEqual(json.loads(receipts[0].read_text()), legacy)
            self.assertNotIn('key', json.loads(receipts[0].read_text()))
            self.assertNotIn('profile', json.loads(receipts[0].read_text()))
            alternative = dict(legacy, source='another provenance')
            library.enqueue_legacy(alternative, source)
            self.assertEqual(len(list((library.incoming/'legacy').rglob('*.json'))), 2)
            shutil.rmtree(root/'source')
            self.assertEqual(receipts[0].with_suffix('.wav').stat().st_size, 14444)
            self.assertIsNone(library.get(key))

    def test_legacy_timing_report_keeps_raw_bytes_and_rejects_other_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = LibraryPassageCache(root/'library')
            profile = {'fixture': True}
            key = identity('An old take.', profile)
            row, source = PassageCache(root/'source').put(key, struct.pack('<h',1000)*7200,
                text='An old take.', profile=profile, take=0, sample_rate=24000, metrics={})
            legacy = {'text':'An old take.', 'audio_sha256':row['audio_sha256'], 'sample_rate':24000}
            check = source.with_suffix('.check.json')
            check.write_text(json.dumps({'sha256':'0'*64,'word_times':[]}))
            library.enqueue_legacy(legacy, source)
            self.assertEqual(list(library.incoming.rglob('*.check.json')), [])
            raw = ('{\n  "sha256": "'+row['audio_sha256']+'",\n  "word_times": []\n}\n').encode()
            check.write_bytes(raw)
            library.enqueue_legacy(legacy, source)  # Timings may arrive after audio.
            staged = list(library.incoming.rglob('*.check.json'))
            self.assertEqual(len(staged), 1)
            self.assertEqual(staged[0].read_bytes(), raw)
            check.write_text(json.dumps({'sha256':row['audio_sha256'],'word_times':[], 'later':True}))
            library.enqueue_legacy(legacy, source)
            self.assertEqual(staged[0].read_bytes(), raw)  # Never overwrite evidence.
            library.enqueue((row, source))
            modern = library.incoming/key[:2]/(key+'.check.json')
            self.assertEqual(modern.read_bytes(), check.read_bytes())

    def test_legacy_mismatch_cannot_queue(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = LibraryPassageCache(root/'library')
            path = root/'wrong.wav'; path.write_bytes(b'wrong')
            with self.assertRaises(LibraryCacheError):
                library.enqueue_legacy({'audio_sha256':'0'*64}, path)
            self.assertEqual(list(library.incoming.rglob('*.json')), [])

    def test_batch_existing_take_hook_archives_without_model_loading(self):
        # Execute the real CLI function with only its dependency-free preparation
        # helpers. A completed-only job must return before any inference call.
        import argparse
        import ast
        import hashlib
        import os
        import sys
        from unittest.mock import patch
        from types import SimpleNamespace
        source = Path(__file__).with_name('synthesize_bible_audio.py').read_text()
        tree = ast.parse(source)
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('sha','main','run')]
        namespace = dict(argparse=argparse, hashlib=hashlib, json=json, os=os, Path=Path,
                         ADAPTER_SHA='fixture-adapter', mx=SimpleNamespace(set_cache_limit=lambda _: None),
                         words=lambda text: text.split())
        exec(compile(ast.Module(body=functions, type_ignores=[]), '<batch-cli>', 'exec'), namespace)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            passages = root/'gospels-v1/chapters/mark-1/passages'
            passages.mkdir(parents=True)
            (root/'gospels-v1/source.json').write_text(json.dumps({'chapters':[
                {'book':'Mark','chapter':1,'id':'mark-1','chunks':[{'index':1,'text':'Existing take.'}]}]}))
            key = identity('Existing take.', {'fixture': True})
            row, audio = PassageCache(root/'fixture').put(key, struct.pack('<h',1000)*7200,
                text='Existing take.', profile={'fixture':True}, take=0, sample_rate=24000, metrics={})
            target = passages/'001.wav'; shutil.copyfile(audio,target)
            legacy = dict(text='Existing take.', audio_sha256=row['audio_sha256'], sample_rate=24000,
                signature=hashlib.sha256(b'fixture-adapter\nExisting take.').hexdigest())
            target.with_suffix('.json').write_text(json.dumps(legacy))
            from evan_library_outbox import DurableLibraryOutbox
            def isolated_outbox(*args, **kwargs):
                return DurableLibraryOutbox(*args, reserve_bytes=0, **kwargs)
            (root/'library').mkdir()
            with patch.object(sys,'argv',['batch',str(root),'--library',str(root/'library'),
                                         '--outbox',str(root/'outbox')]), \
                    patch('evan_library_outbox.DurableLibraryOutbox', side_effect=isolated_outbox):
                namespace['main']()
            receipts=list((root/'outbox/jobs').rglob('audio.json'))
            self.assertEqual(len(receipts),1)
            self.assertEqual(json.loads(receipts[0].read_text()),legacy)

    def test_batch_missing_capture_is_rejected_before_run(self):
        import argparse
        import ast
        import os
        import sys
        from unittest.mock import patch
        source = Path(__file__).with_name('synthesize_bible_audio.py').read_text()
        main = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        called = []
        namespace = dict(argparse=argparse, os=os, Path=Path, run=lambda *_: called.append(True))
        exec(compile(ast.Module(body=[main],type_ignores=[]),'<batch-cli>','exec'),namespace)
        with patch('evan_library_cache.default_library', return_value=None), \
                patch.object(sys,'argv',['batch','/unused']), \
                patch('sys.stderr'):
            with self.assertRaises(SystemExit) as result:
                namespace['main']()
            self.assertEqual(result.exception.code, 2)
        self.assertEqual(called, [])

    def test_batch_success_drains_with_retries_and_failure_preserves_pending(self):
        import argparse
        import ast
        import contextlib
        import io
        import os
        import sys
        from unittest.mock import patch
        source = Path(__file__).with_name('synthesize_bible_audio.py').read_text()
        main = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        namespace = dict(argparse=argparse, os=os, Path=Path, json=json, run=lambda *_: None)
        exec(compile(ast.Module(body=[main], type_ignores=[]), '<batch-cli>', 'exec'), namespace)
        class Outbox:
            def __init__(self): self.waits, self.closed, self.pending = [], False, 1
            def wait_for_archive(self, timeout):
                self.waits.append(timeout)
                if len(self.waits) == 3:
                    self.pending = 0
                    return True
                return False
            def status(self): return {'pending':self.pending}
            def close(self): self.closed = True
        success = Outbox()
        output = io.StringIO()
        with patch.object(sys,'argv',['batch','/unused','--library','/unused-library','--outbox','/unused-spool']), \
                patch('evan_library_outbox.DurableLibraryOutbox', return_value=success), \
                contextlib.redirect_stdout(output):
            namespace['main']()
        self.assertEqual(success.waits, [30,30,30])
        self.assertTrue(success.closed)
        self.assertEqual([json.loads(line)['stage'] for line in output.getvalue().splitlines()],
                         ['awaiting-library-archive','awaiting-library-archive','library-archive-delivered'])
        failed = Outbox()
        def fail(*_): raise RuntimeError('generation failed')
        namespace['run'] = fail
        output = io.StringIO()
        with patch.object(sys,'argv',['batch','/unused','--library','/unused-library','--outbox','/unused-spool']), \
                patch('evan_library_outbox.DurableLibraryOutbox', return_value=failed), \
                contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(RuntimeError, 'generation failed'):
                namespace['main']()
        self.assertEqual(failed.waits, [])
        self.assertTrue(failed.closed)
        self.assertEqual(failed.pending, 1)
        self.assertEqual(json.loads(output.getvalue())['stage'], 'failed-with-durable-outbox')


class LibraryDefaultTests(unittest.TestCase):
    def test_only_existing_installation_is_selected_without_configuration(self):
        import os
        from unittest.mock import patch
        from evan_library_cache import default_library
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(Path, 'is_dir', return_value=False):
                self.assertIsNone(default_library())
            with patch.object(Path, 'is_dir', return_value=True):
                self.assertEqual(default_library(), '/Volumes/UnitarianArchive/Evan-Audio-Library')
        with patch.dict(os.environ, {'CHOIR_EVAN_LIBRARY': '/explicit/library'}):
            self.assertEqual(default_library(), '/explicit/library')
        with patch.dict(os.environ, {'CHOIR_EVAN_LIBRARY': ''}):
            self.assertIsNone(default_library())


if __name__ == '__main__':
    unittest.main()
