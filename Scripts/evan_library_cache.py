"""Exact-identity bridge to the private historical audio library.

No model dependency and no legacy-profile inference. Only explicitly compatible
canonical passage receipts are eligible for reuse. New takes are durably copied
to incoming/ for the separate library importer; source-cache eviction cannot
remove that copy. Nothing here publishes or approves a recording.
"""
import ctypes
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import wave

from evan_cache import file_digest, identity


def default_library():
    configured = os.environ.get('CHOIR_EVAN_LIBRARY')
    if configured is not None:
        return configured or None
    installed = Path('/Volumes/UnitarianArchive/Evan-Audio-Library')
    return str(installed) if installed.is_dir() else None


class LibraryCacheError(RuntimeError):
    pass


def validate(key, row, path, expected_hash=None):
    try:
        if (not isinstance(row, dict) or row.get('schema', 1) != 1
                or row['key'] != key or row['review_status'] != 'unreviewed'
                or not isinstance(row['text'], str) or not row['text'].strip()
                or not isinstance(row['profile'], dict) or not row['profile']
                or type(row['take']) is not int or row['take'] < 0
                or type(row['sample_rate']) is not int or not 8000 <= row['sample_rate'] <= 96000
                or type(row['samples']) is not int or row['samples'] <= 0
                or identity(row['text'], row['profile'], row['take']) != key
                or (expected_hash is not None and row['audio_sha256'] != expected_hash)
                or file_digest(path) != row['audio_sha256']):
            raise ValueError()
        with wave.open(str(path), 'rb') as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) != (
                    1, 2, row['sample_rate'], row['samples']):
                raise ValueError()
            remaining = row['samples']*2
            while remaining:
                block = w.readframes(min(65536, remaining//2))
                if not block:
                    raise ValueError()
                remaining -= len(block)
        return row, Path(path)
    except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError):
        raise LibraryCacheError('Library recording failed identity or audio validation') from None


def flush_directory(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def stage_alignment(source, audio, expected_hash):
    """Carry existing hash-bound timing evidence without editing or approving it."""
    check = Path(source).with_suffix('.check.json')
    destination = Path(audio).with_suffix('.check.json')
    try:
        raw = check.read_bytes()
        report = json.loads(raw)
    except (FileNotFoundError, ValueError):
        return False
    if (not isinstance(report, dict) or report.get('sha256') != expected_hash
            or not isinstance(report.get('word_times'), list)):
        return False
    if destination.exists():
        # Preserve the first report unchanged. Other evidence remains at source
        # and is collected by the full historical importer, never overwritten.
        return destination.read_bytes() == raw
    fd, temporary = tempfile.mkstemp(dir=destination.parent, suffix='.check.json.tmp')
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
        flush_directory(destination.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


class LibraryPassageCache:
    def __init__(self, root, create_incoming=True):
        self.root = Path(root).resolve()
        self.incoming = self.root/'incoming'
        if create_incoming:
            self.incoming.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def check_key(key):
        if not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('Invalid cache key')

    def get(self, key):
        self.check_key(key)
        database = self.root/'library.sqlite3'
        if not database.exists():
            return None
        try:
            with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True, timeout=10)) as db:
                result = db.execute('SELECT c.hash,c.receipt,r.object_path FROM compatible_passages c '
                    'JOIN recordings r ON r.hash=c.hash WHERE c.key=?', (key,)).fetchone()
        except sqlite3.OperationalError as exc:
            if 'no such table' in str(exc):
                return None  # Older archive-only libraries have no eligible receipts.
            raise LibraryCacheError('Private audio library is unavailable') from None
        if result is None:
            return None
        sha, receipt, path = result
        try:
            path = Path(path).resolve()
            if not path.is_relative_to(self.root/'objects'):
                raise ValueError()
            row = json.loads(receipt)
        except (TypeError, ValueError):
            raise LibraryCacheError('Invalid private library receipt') from None
        return validate(key, row, path, sha)

    def enqueue_legacy(self, row, source):
        """Preserve a completed legacy take without inventing a modern cache key."""
        if not isinstance(row, dict):
            raise LibraryCacheError('Legacy recording requires original metadata')
        expected = row.get('audio_sha256')
        self.check_key(expected)
        source = Path(source)
        if file_digest(source) != expected:
            raise LibraryCacheError('Legacy audio differs from its original receipt')
        try:
            with wave.open(str(source), 'rb') as w:
                if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getnframes() <= 0:
                    raise ValueError()
                if row.get('sample_rate', w.getframerate()) != w.getframerate():
                    raise ValueError()
                remaining = w.getnframes()*2
                while remaining:
                    block = w.readframes(min(65536, remaining//2))
                    if not block:
                        raise ValueError()
                    remaining -= len(block)
        except (OSError, ValueError, wave.Error, EOFError):
            raise LibraryCacheError('Legacy WAV failed integrity validation') from None
        # Hash metadata separately so identical audio with distinct provenance is
        # retained as separate source receipts instead of overwriting either one.
        encoded = json.dumps(row, ensure_ascii=False, sort_keys=True).encode('utf-8')
        metadata_hash = hashlib.sha256(encoded).hexdigest()
        directory = self.incoming/'legacy'/expected
        directory.mkdir(parents=True, exist_ok=True)
        audio = directory/(metadata_hash+'.wav')
        receipt = directory/(metadata_hash+'.json')
        with (self.incoming/'queue.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if receipt.exists():
                if receipt.read_bytes() != encoded or not audio.exists() or file_digest(audio) != expected:
                    raise LibraryCacheError('Existing legacy queue entry needs inspection')
                stage_alignment(source, audio, expected)
                return
            if audio.exists() and file_digest(audio) != expected:
                raise LibraryCacheError('Incomplete legacy queue audio conflicts with its receipt')
            temporary = None
            try:
                fd, temporary = tempfile.mkstemp(dir=directory, suffix='.wav.tmp')
                os.close(fd)
                os.unlink(temporary)
                try:
                    clone = ctypes.CDLL(None, use_errno=True).clonefile
                    clone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
                    if clone(os.fsencode(source), os.fsencode(temporary), 0) != 0:
                        raise OSError(ctypes.get_errno(), 'clonefile failed')
                except (AttributeError, OSError):
                    shutil.copyfile(source, temporary)
                if file_digest(temporary) != expected:
                    raise LibraryCacheError('Legacy queue copy failed checksum verification')
                with open(temporary, 'rb') as dest:
                    os.fsync(dest.fileno())
                os.replace(temporary, audio)
                fd, temporary = tempfile.mkstemp(dir=directory, suffix='.json.tmp')
                with os.fdopen(fd, 'wb') as dest:
                    dest.write(encoded)
                    dest.flush()
                    os.fsync(dest.fileno())
                os.replace(temporary, receipt)
                stage_alignment(source, audio, expected)
                flush_directory(directory)
                flush_directory(directory.parent)
                flush_directory(self.incoming)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)

    def enqueue(self, found):
        row, source = found
        key = row['key']
        self.check_key(key)
        validate(key, row, source)
        # One independent incoming copy per exact take. The importer scans this
        # directory; it must retain metadata and explicitly classify compatibility.
        directory = self.incoming/key[:2]
        directory.mkdir(parents=True, exist_ok=True)
        audio, receipt = directory/(key+'.wav'), directory/(key+'.json')
        with (self.incoming/'queue.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if audio.exists() and receipt.exists():
                try:
                    previous = json.loads(receipt.read_text())
                except (OSError, ValueError):
                    raise LibraryCacheError('Existing incoming recording needs inspection') from None
                validate(key, previous, audio)
                if previous['audio_sha256'] != row['audio_sha256']:
                    raise LibraryCacheError('Conflicting take cannot overwrite the private library queue')
                stage_alignment(source, audio, row['audio_sha256'])
                return
            if receipt.exists():
                raise LibraryCacheError('Incoming receipt has no audio; inspection required')
            if audio.exists() and file_digest(audio) != row['audio_sha256']:
                raise LibraryCacheError('Incomplete incoming recording conflicts with this take')
            temporary = None
            try:
                fd, temporary = tempfile.mkstemp(dir=directory, suffix='.wav.tmp')
                os.close(fd)
                os.unlink(temporary)
                try:
                    clone = ctypes.CDLL(None, use_errno=True).clonefile
                    clone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
                    if clone(os.fsencode(source), os.fsencode(temporary), 0) != 0:
                        raise OSError(ctypes.get_errno(), 'clonefile failed')
                except (AttributeError, OSError):
                    shutil.copyfile(source, temporary)
                with open(temporary, 'rb') as dest:
                    os.fsync(dest.fileno())
                validate(key, row, temporary)
                os.replace(temporary, audio)
                fd, temporary = tempfile.mkstemp(dir=directory, suffix='.json.tmp')
                with os.fdopen(fd, 'w') as dest:
                    json.dump(row, dest, ensure_ascii=False, sort_keys=True)
                    dest.flush()
                    os.fsync(dest.fileno())
                os.replace(temporary, receipt)
                stage_alignment(source, audio, row['audio_sha256'])
                flush_directory(directory)
                flush_directory(self.incoming)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)
