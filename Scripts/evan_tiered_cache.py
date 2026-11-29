"""Bounded SSD working cache with asynchronous, verified archive copies.

Completed audio is saved locally before it is returned. Only archive-verified
entries may be evicted. Unfinished archive copies resume on the next startup.
"""
from collections import OrderedDict
from pathlib import Path
import queue
import shutil
import threading
import time
import wave
from evan_cache import PassageCache


class CacheSpaceError(RuntimeError):
    pass


class TieredPassageCache:
    def __init__(self, archive, hot, maximum=128*1024*1024, reserve=256*1024*1024):
        if Path(archive).resolve() == Path(hot).resolve():
            raise ValueError('Fast cache and archive must be separate directories')
        self.archive, self.hot = PassageCache(archive, durable=True), PassageCache(hot, durable=True)
        self.maximum, self.reserve = maximum, reserve
        self._condition = threading.Condition(threading.RLock())
        self._sizes = OrderedDict()
        self._archived, self._pending = set(), set()
        self._errors = {}
        self._known_archive = None
        self._queue = queue.Queue()
        for path in sorted(self.hot.root.glob('*/*.wav'), key=lambda p: p.name):
            if len(path.stem) == 64 and all(c in '0123456789abcdef' for c in path.stem):
                self._remember(path.stem)
                self._enqueue(path.stem)
        self._thread = threading.Thread(target=self._copy_loop, name='evan-archive', daemon=True)
        self._thread.start()

    def _remember(self, key):
        with self._condition:
            self._sizes.pop(key, None)
            self._sizes[key] = sum(p.stat().st_size for p in self.hot.paths(key) if p.exists())

    def _enqueue(self, key):
        with self._condition:
            if key not in self._pending and key not in self._archived:
                self._pending.add(key)
                self._queue.put(key)

    def _space(self, extra):
        # Called only by the single inference owner, never during a hot-file read.
        with self._condition:
            while (sum(self._sizes.values()) + extra > self.maximum
                   or shutil.disk_usage(self.hot.root).free - extra < self.reserve):
                victim = next((k for k in self._sizes if k in self._archived and k not in self._pending), None)
                if victim is None:
                    raise CacheSpaceError('Evan’s fast cache is waiting for archive storage or free disk space. Completed audio is safe; try again shortly.')
                for p in self.hot.paths(victim):
                    p.unlink(missing_ok=True)
                self._sizes.pop(victim, None)
                self._archived.discard(victim)

    def get(self, key):
        found = self.hot.get(key)
        if found:
            self._remember(key)
            self._enqueue(key)
            return found
        with self._condition:
            if self._known_archive is not None and key not in self._known_archive:
                return None
        found = self.archive.get(key)
        if not found:
            return None
        row, path = found
        with self._condition:
            self._archived.add(key)
        try:
            self._space(path.stat().st_size + 16384)
        except CacheSpaceError:
            return found  # An existing archive recording remains playable.
        with wave.open(str(path), 'rb') as reader:
            pcm = reader.readframes(row['samples'])
        promoted = self.hot.put(key, pcm, text=row['text'], profile=row['profile'],
            take=row['take'], sample_rate=row['sample_rate'], metrics=row['metrics'])
        if promoted[0]['audio_sha256'] != row['audio_sha256']:
            raise RuntimeError('Promoted recording differs from the archive')
        self._remember(key)
        return promoted

    def put(self, key, pcm, **metadata):
        found = self.hot.get(key)
        if found:
            return found
        self._space(len(pcm) + 16384)
        found = self.hot.put(key, pcm, **metadata)
        self._remember(key)
        self._enqueue(key)
        return found

    def _copy_loop(self):
        # Build a name index without reading every recording. Once complete,
        # unseen text need not wait for a negative lookup on the archive HDD.
        try:
            known = {p.stem for p in self.archive.root.glob('*/*.json')
                     if len(p.stem) == 64 and all(c in '0123456789abcdef' for c in p.stem)}
            with self._condition:
                self._known_archive = known
        except OSError:
            pass  # An incomplete index must never claim that audio is absent.
        while True:
            key = self._queue.get()
            if key is None:
                self._queue.task_done()
                return
            try:
                found = self.hot.get(key)
                if not found:
                    raise RuntimeError('Fast-cache entry needs integrity review: '+key)
                row, path = found
                archived = self.archive.get(key)
                if not archived:
                    with wave.open(str(path), 'rb') as reader:
                        pcm = reader.readframes(row['samples'])
                    self.archive.put(key, pcm, text=row['text'], profile=row['profile'],
                        take=row['take'], sample_rate=row['sample_rate'], metrics=row['metrics'])
                    archived = self.archive.get(key)
                if not archived or archived[0]['audio_sha256'] != row['audio_sha256']:
                    raise RuntimeError('Archive copy did not match the completed recording')
                with self._condition:
                    self._archived.add(key)
                    if self._known_archive is not None:
                        self._known_archive.add(key)
                    self._errors.pop(key, None)
            except Exception as exc:
                with self._condition:
                    self._errors[key] = str(exc)
            finally:
                with self._condition:
                    self._pending.discard(key)
                    self._condition.notify_all()
                self._queue.task_done()

    def status(self):
        with self._condition:
            return dict(pending=len(self._pending), hot_bytes=sum(self._sizes.values()),
                        archive_error=next(iter(self._errors.values()), None))

    def wait_for_archive(self, timeout=5):
        deadline = time.monotonic()+timeout
        with self._condition:
            while self._pending:
                remaining = deadline-time.monotonic()
                if remaining <= 0: return False
                self._condition.wait(remaining)
            return not self._errors

    def close(self):
        self._queue.put(None)
        self._thread.join(timeout=1)
