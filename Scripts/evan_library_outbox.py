"""Durable bounded SSD outbox; archive I/O never runs on the playback thread.

Call enqueue before reporting completion. Undelivered jobs are never evicted.
get() pins canonical audio until release(key); archive delivery only marks it
eligible for later space-driven eviction. Original metadata/timing stays intact.
"""
import argparse
from collections import OrderedDict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

from evan_cache import file_digest
from evan_library_cache import LibraryCacheError, LibraryPassageCache, flush_directory, validate


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_durable(path, data):
    with path.open('xb') as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def legacy_validate(row, audio):
    if not isinstance(row, dict):
        raise LibraryCacheError('Missing legacy metadata')
    LibraryPassageCache.check_key(row.get('audio_sha256'))
    if file_digest(audio) != row['audio_sha256']:
        raise LibraryCacheError('Legacy audio checksum differs from receipt')
    with wave.open(str(audio), 'rb') as reader:
        if reader.getnchannels() != 1 or reader.getsampwidth() != 2 or reader.getnframes() <= 0:
            raise LibraryCacheError('Unsupported legacy WAV')
        if row.get('sample_rate', reader.getframerate()) != reader.getframerate():
            raise LibraryCacheError('Legacy sample rate differs from receipt')
        remaining = reader.getnframes()*2
        while remaining:
            block = reader.readframes(min(65536, remaining//2))
            if not block:
                raise LibraryCacheError('Incomplete legacy WAV')
            remaining -= len(block)


def read_job(directory):
    job = json.loads((directory/'job.json').read_bytes())
    raw = (directory/'audio.json').read_bytes()
    row = json.loads(raw)
    if (job.get('schema') != 1 or job.get('kind') not in ('canonical', 'legacy')
            or sha(raw) != job['receipt_sha256'] or row['audio_sha256'] != job['audio_sha256']):
        raise LibraryCacheError('Outbox receipt failed validation')
    identity = dict(kind=job['kind'], audio=job['audio_sha256'],
                    receipt=job['receipt_sha256'], alignment=job['alignment_sha256'])
    if sha(encoded(identity)) != directory.name:
        raise LibraryCacheError('Outbox job identity differs')
    audio = directory/'audio.wav'
    if job['kind'] == 'canonical':
        validate(job['key'], row, audio, job['audio_sha256'])
    else:
        legacy_validate(row, audio)
    if job['alignment_sha256']:
        check = (directory/'audio.check.json').read_bytes()
        report = json.loads(check)
        if (sha(check) != job['alignment_sha256'] or report.get('sha256') != job['audio_sha256']
                or not isinstance(report.get('word_times'), list)):
            raise LibraryCacheError('Outbox timing evidence differs')
    return job, row, audio


def deliver_job(directory, library_root):
    """Runs in a bounded child, preserving each receipt/evidence version."""
    directory, library_root = Path(directory), Path(library_root)
    if not library_root.is_dir():
        raise LibraryCacheError('Archive library is offline or missing')
    job, row, audio = read_job(directory)
    # The recursive library watcher consumes these normal WAV/JSON pairs. A
    # content-addressed delivery namespace preserves later timing/provenance too.
    bridge = LibraryPassageCache(library_root/'incoming'/'outbox'/directory.name)
    if job['kind'] == 'canonical':
        bridge.enqueue((row, audio))
        target = bridge.incoming/row['key'][:2]/(row['key']+'.wav')
    else:
        bridge.enqueue_legacy(row, audio)
        metadata_hash = hashlib.sha256(json.dumps(row, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        target = bridge.incoming/'legacy'/row['audio_sha256']/(metadata_hash+'.wav')
    if file_digest(target) != row['audio_sha256'] or json.loads(target.with_suffix('.json').read_bytes()) != row:
        raise LibraryCacheError('Archive delivery failed verification')
    if job['alignment_sha256'] and file_digest(target.with_suffix('.check.json')) != job['alignment_sha256']:
        raise LibraryCacheError('Archive timing evidence failed verification')


class OutboxSpaceError(LibraryCacheError):
    pass


class DurableLibraryOutbox:
    def __init__(self, spool_root, library_root, maximum_bytes=128*1024*1024,
                 reserve_bytes=256*1024*1024, retry_seconds=2, delivery_timeout=60,
                 deliver=None):
        if maximum_bytes <= 0 or reserve_bytes < 0 or retry_seconds <= 0 or delivery_timeout <= 0:
            raise ValueError('Invalid outbox limits')
        self.root = Path(spool_root).resolve()
        self.library_root = Path(library_root).absolute()  # Do not touch the archive here.
        if self.root == self.library_root or self.root.is_relative_to(self.library_root):
            raise ValueError('Outbox must be on separate working storage, outside the archive')
        self.root.mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        self._lock = (self.root/'outbox.lock').open('a')
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock.close()
            raise LibraryCacheError('Another worker owns this SSD outbox') from None
        self.maximum, self.reserve = maximum_bytes, reserve_bytes
        self.retry_seconds, self.delivery_timeout = retry_seconds, delivery_timeout
        self._deliver_override = deliver
        self._condition = threading.Condition(threading.RLock())
        self._stop = threading.Event()
        self._jobs, self._pins, self._errors = OrderedDict(), {}, {}
        self._active = None
        self._accepted = self._delivered = 0
        self._storage_error = None
        self.pending = self.root/'jobs'
        self.pending.mkdir(exist_ok=True)
        flush_directory(self.root)
        for directory in self.pending.iterdir():
            if not directory.is_dir():
                continue
            size = sum(p.stat().st_size for p in directory.iterdir() if p.is_file())
            try:
                job = json.loads((directory/'job.json').read_bytes())
                if directory.name != job['id']:
                    raise ValueError('Job directory differs')
                done = directory/'delivered.json'
                delivered = done.exists() and json.loads(done.read_bytes()) == {'id':directory.name, 'archive':str(self.library_root)}
                self._jobs[directory.name] = dict(directory=directory, job=job, size=size,
                    delivered=delivered, retry_at=0.0)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Retain partial/unrecognized bytes; count them against budget.
                self._jobs[directory.name] = dict(directory=directory, job=None, size=size,
                    delivered=False, retry_at=float('inf'))
                self._errors[directory.name] = 'Outbox entry requires inspection: '+str(exc)
        self._thread = threading.Thread(target=self._copy_loop, name='evan-library-outbox', daemon=True)
        self._thread.start()

    def _space(self, extra):
        while (sum(j['size'] for j in self._jobs.values())+extra > self.maximum
               or shutil.disk_usage(self.root).free-extra < self.reserve):
            pinned = {item for ids in self._pins.values() for item in ids}
            victim = next((key for key,j in self._jobs.items() if j['delivered'] and key not in pinned), None)
            if victim is None:
                self._storage_error = 'SSD outbox is full or disk reserve reached; completed audio is retained'
                raise OutboxSpaceError(self._storage_error)
            shutil.rmtree(self._jobs[victim]['directory'])
            flush_directory(self.pending)
            del self._jobs[victim]
            self._errors.pop(victim, None)
        self._storage_error = None

    def ensure_capacity(self, extra_bytes):
        """Preflight before synthesis, including WAV/receipt/timing overhead.

        This is a check, not a multi-producer reservation. The caller owns one
        inference stream and must bound its output to the checked budget.
        """
        if type(extra_bytes) is not int or extra_bytes < 0:
            raise ValueError('Outbox capacity must be a nonnegative byte count')
        with self._condition:
            if self._stop.is_set():
                raise LibraryCacheError('Outbox is closed')
            self._space(extra_bytes)

    def enqueue(self, found):
        row, source = found
        validate(row['key'], row, source)
        return self._enqueue('canonical', row, source)

    def enqueue_legacy(self, row, source):
        legacy_validate(row, source)
        return self._enqueue('legacy', row, source)

    def _enqueue(self, kind, row, source):
        source = Path(source)
        receipt = encoded(row)
        alignment = b''
        try:
            raw = source.with_suffix('.check.json').read_bytes()
            report = json.loads(raw)
            if isinstance(report, dict) and report.get('sha256') == row['audio_sha256'] and isinstance(report.get('word_times'), list):
                alignment = raw
        except (FileNotFoundError, ValueError):
            pass
        identity = dict(kind=kind, audio=row['audio_sha256'], receipt=sha(receipt),
                        alignment=sha(alignment) if alignment else None)
        key = sha(encoded(identity))
        job = dict(schema=1, id=key, kind=kind, audio_sha256=row['audio_sha256'],
                   receipt_sha256=sha(receipt), alignment_sha256=identity['alignment'],
                   key=row['key'] if kind == 'canonical' else None)
        job_bytes = encoded(job)
        with self._condition:
            if self._stop.is_set():
                raise LibraryCacheError('Outbox is closed')
            if key in self._jobs:
                read_job(self._jobs[key]['directory'])
                flush_directory(self.pending)
                return key
            if kind == 'canonical':
                for item in self._jobs.values():
                    original = item['job']
                    if original and original.get('key') == row['key'] and original['audio_sha256'] != row['audio_sha256']:
                        raise LibraryCacheError('Conflicting canonical take cannot overwrite SSD outbox')
            extra = source.stat().st_size + len(receipt) + len(alignment) + len(job_bytes) + 1024
            self._space(extra)
            stage = Path(tempfile.mkdtemp(dir=self.pending, prefix='.staging-'))
            destination = self.pending/key
            try:
                audio = stage/'audio.wav'
                with source.open('rb') as src, audio.open('xb') as dst:
                    shutil.copyfileobj(src, dst, 1024*1024)
                    dst.flush(); os.fsync(dst.fileno())
                if file_digest(audio) != row['audio_sha256']:
                    raise LibraryCacheError('SSD outbox copy failed checksum validation')
                write_durable(stage/'audio.json', receipt)
                if alignment:
                    write_durable(stage/'audio.check.json', alignment)
                write_durable(stage/'job.json', job_bytes)
                flush_directory(stage)
                os.replace(stage, destination)
                flush_directory(self.pending)
                size = sum(p.stat().st_size for p in destination.iterdir() if p.is_file())
                self._jobs[key] = dict(directory=destination, job=job, size=size, delivered=False, retry_at=0.0)
                self._accepted += 1
                self._condition.notify_all()
                return key
            except Exception as exc:
                if destination.exists() and key not in self._jobs:
                    size = sum(p.stat().st_size for p in destination.iterdir() if p.is_file())
                    self._jobs[key] = dict(directory=destination, job=job, size=size, delivered=False, retry_at=0.0)
                    self._errors[key] = 'SSD commit needs recovery: '+str(exc)
                    self._condition.notify_all()
                raise
            finally:
                if stage.exists():
                    shutil.rmtree(stage)

    def get(self, key):
        LibraryPassageCache.check_key(key)
        with self._condition:
            if self._stop.is_set():
                raise LibraryCacheError('Outbox is closed')
            choices = [(identifier,j) for identifier,j in self._jobs.items()
                       if j['job'] and j['job'].get('key') == key]
            if not choices:
                return None
            if len({j['job']['audio_sha256'] for _,j in choices}) != 1:
                raise LibraryCacheError('Conflicting pending library takes require inspection')
            identifier, item = choices[0]
            try:
                _, row, audio = read_job(item['directory'])
            except Exception as exc:
                self._errors[identifier] = str(exc)
                raise
            self._pins.setdefault(key, []).append(identifier)
            return row, audio

    def release(self, key):
        with self._condition:
            if self._pins.get(key):
                self._pins[key].pop()
                if not self._pins[key]:
                    del self._pins[key]

    def _deliver(self, directory):
        if self._deliver_override:
            return self._deliver_override(directory, self.library_root)
        command = [sys.executable, str(Path(__file__).resolve()), '--deliver', str(directory), '--library', str(self.library_root)]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        began = time.monotonic()
        while True:
            try:
                _, error = process.communicate(timeout=.2)
                if process.returncode:
                    raise LibraryCacheError(error.decode(errors='replace')[-1500:] or 'Archive delivery failed')
                return
            except subprocess.TimeoutExpired:
                if self._stop.is_set() or time.monotonic()-began >= self.delivery_timeout:
                    process.kill()
                    process.communicate()
                    raise LibraryCacheError('Archive delivery stopped or timed out; SSD copy retained')

    def _copy_loop(self):
        try:
            while not self._stop.is_set():
                with self._condition:
                    now = time.monotonic()
                    selected = next(((key,item) for key,item in self._jobs.items()
                                     if item['job'] and not item['delivered'] and item['retry_at'] <= now), None)
                    if not selected:
                        self._condition.wait(timeout=min(self.retry_seconds, .5))
                        continue
                    key, item = selected
                    self._active = key
                try:
                    self._deliver(item['directory'])
                    marker = item['directory']/'delivered.json'
                    marker_bytes = encoded({'id':key, 'archive':str(self.library_root)})
                    if not marker.exists() or marker.read_bytes() != marker_bytes:
                        temporary = item['directory']/'delivered.json.tmp'
                        temporary.unlink(missing_ok=True)
                        write_durable(temporary, marker_bytes)
                        os.replace(temporary, marker)
                    flush_directory(item['directory'])
                    with self._condition:
                        item['delivered'] = True
                        item['size'] = sum(p.stat().st_size for p in item['directory'].iterdir() if p.is_file())
                        self._errors.pop(key, None)
                        self._delivered += 1
                except Exception as exc:
                    with self._condition:
                        self._errors[key] = str(exc)
                        item['retry_at'] = time.monotonic()+self.retry_seconds
                finally:
                    with self._condition:
                        self._active = None
                        self._condition.notify_all()
        finally:
            # Keep the cross-process lock until the delivery thread has stopped.
            self._lock.close()

    def status(self):
        with self._condition:
            pending = [j for j in self._jobs.values() if not j['delivered']]
            return dict(pending=len(pending), pending_bytes=sum(j['size'] for j in pending),
                spool_bytes=sum(j['size'] for j in self._jobs.values()), maximum_bytes=self.maximum,
                delivered_retained=sum(j['delivered'] for j in self._jobs.values()),
                accepted_this_run=self._accepted, delivered_this_run=self._delivered,
                delivered_to_incoming_this_run=self._delivered, indexed_count=None,
                active_delivery=self._active, archive_error=next(iter(self._errors.values()), None),
                storage_error=self._storage_error, indexing_status='handled by separate library watcher')

    def wait_for_archive(self, timeout=5):
        deadline = time.monotonic()+timeout
        with self._condition:
            while any(not j['delivered'] for j in self._jobs.values()):
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(timeout=remaining)
            return True

    def close(self, timeout=2):
        self._stop.set()
        with self._condition:
            self._condition.notify_all()
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deliver', required=True, type=Path)
    parser.add_argument('--library', required=True, type=Path)
    args = parser.parse_args()
    try:
        deliver_job(args.deliver, args.library)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
