"""Content-addressed, immutable Evan passages. No model dependency.

An entry is visible only after its WAV and receipt have both been committed.
Writes are atomic; callers can request file-content flushes. A damaged
entry is rejected on read and can be regenerated. Exported recordings use the
client's separate durable-write path. Preview completion is NOT editorial approval. Raw PCM never belongs in Git.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import wave


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def identity(text, profile, take=0):
    payload = dict(schema=1, text=text, profile=profile, take=take)
    return digest(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                             separators=(',', ':')).encode())


class PassageCache:
    def __init__(self, root, durable=False):
        self.durable = durable
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def paths(self, key):
        if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('Invalid cache key')
        directory = self.root / key[:2]
        return directory / (key + '.wav'), directory / (key + '.json')

    def get(self, key):
        audio, receipt = self.paths(key)
        try:
            row = json.loads(receipt.read_text())
            if row['key'] != key or row['audio_sha256'] != file_digest(audio):
                return None
            if identity(row['text'], row['profile'], row['take']) != key:
                return None
            with wave.open(str(audio), 'rb') as f:
                if (f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getnframes()) != (
                        1, 2, row['sample_rate'], row['samples']):
                    return None
            return row, audio
        except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError):
            return None

    def put(self, key, pcm, *, text, profile, take, sample_rate, metrics):
        if not pcm or len(pcm) % 2 or sample_rate <= 0:
            raise ValueError('Invalid PCM')
        if key != identity(text, profile, take):
            raise ValueError('Cache identity mismatch')
        audio, receipt = self.paths(key)
        audio.parent.mkdir(parents=True, exist_ok=True)
        # The service serializes inference; never replace a completed entry.
        existing = self.get(key)
        if existing:
            return existing
        fd, temporary = tempfile.mkstemp(dir=audio.parent, suffix='.wav.tmp')
        try:
            with os.fdopen(fd, 'wb') as handle:
                with wave.open(handle, 'wb') as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(sample_rate)
                    w.writeframes(pcm)
                handle.flush()
                if self.durable:
                    os.fsync(handle.fileno())
            row = dict(key=key, text=text, profile=profile, take=take,
                       sample_rate=sample_rate, samples=len(pcm)//2,
                       audio_sha256=file_digest(temporary),
                       review_status='unreviewed', metrics=metrics)
            os.replace(temporary, audio)
            fd, temporary = tempfile.mkstemp(dir=audio.parent, suffix='.json.tmp')
            with os.fdopen(fd, 'w') as handle:
                json.dump(row, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                if self.durable:
                    os.fsync(handle.fileno())
            os.replace(temporary, receipt)
            return row, audio
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
