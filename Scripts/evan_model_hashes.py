"""Memoize verified immutable model hashes; audio cache reads still hash every WAV."""
import json
import os
from pathlib import Path
import tempfile
from evan_cache import file_digest


def fingerprint(path):
    s = Path(path).stat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


class ModelHashes:
    def __init__(self, receipt):
        self.receipt = Path(receipt)
        try:
            saved = json.loads(self.receipt.read_text())
            self.entries = saved.get('entries', {}) if isinstance(saved, dict) and saved.get('schema') == 1 else {}
            if not isinstance(self.entries, dict): self.entries = {}
        except (OSError, ValueError, KeyError, TypeError):
            self.entries = {}

    def digest(self, path):
        path = Path(path).resolve()
        stamp = fingerprint(path)
        prior = self.entries.get(str(path), {})
        digest = prior.get('sha256', '') if isinstance(prior, dict) else ''
        if (isinstance(digest, str) and len(digest) == 64
                and all(c in '0123456789abcdef' for c in digest)
                and prior.get('fingerprint') == stamp):
            return digest
        digest = file_digest(path)
        if fingerprint(path) != stamp:
            raise RuntimeError('Model file changed while being verified: '+str(path))
        self.entries[str(path)] = dict(fingerprint=stamp, sha256=digest)
        return digest

    def save(self):
        self.receipt.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=self.receipt.parent, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(dict(schema=1, entries=self.entries), f, sort_keys=True)
            os.replace(temp, self.receipt)
        finally:
            if os.path.exists(temp): os.unlink(temp)
