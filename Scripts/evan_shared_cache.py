"""Immutable, cross-worker passage cache. Credentials stay on trusted workers.

One object contains WAV + receipt, so an interrupted upload cannot expose half
an entry. Only a server-owned public-text catalog may use this cache. Private
prompts must remain outside this shared catalog. End-user account authorization
belongs in the application gateway, not this internal worker cache.
"""
import base64
import io
import json
from pathlib import Path
import urllib.error
import urllib.request
import wave

from evan_cache import PassageCache, digest, identity

MAX_OBJECT = 8_000_000


class SharedCacheError(RuntimeError):
    pass


class GatewayObjects:
    def __init__(self, url, token):
        if not url.startswith('https://') or len(token) != 64:
            raise ValueError('Shared cache requires HTTPS and a worker credential')
        self.url, self.token = url.rstrip('/'), token

    def request(self, key, payload=None):
        if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
            raise ValueError('Invalid object key')
        request = urllib.request.Request(self.url+'?key='+key, data=payload,
            headers={'x-evan-cache-token': self.token, 'Content-Type': 'application/json'},
            method='GET' if payload is None else 'POST')
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(MAX_OBJECT+1)
                if len(body) > MAX_OBJECT:
                    raise SharedCacheError('Oversized shared cache object')
                return body
        except urllib.error.HTTPError as error:
            if error.code == 404 and payload is None:
                return None
            # No response bodies or credentials in client-visible failures.
            raise SharedCacheError('Shared audio storage request failed') from None
        except OSError:
            raise SharedCacheError('Shared audio storage is unavailable') from None

    def get(self, key):
        return self.request(key)

    def put_if_absent(self, key, payload):
        # Gateway returns the committed object, including a concurrent winner.
        return self.request(key, payload)


class SharedPassageCache:
    def __init__(self, local, objects):
        self.local = PassageCache(local, durable=True)
        self.objects = objects

    def _receive(self, key, payload):
        try:
            if len(payload) > MAX_OBJECT:
                raise ValueError()
            bundle = json.loads(payload)
            row = bundle['receipt']
            audio = base64.b64decode(bundle['wav'], validate=True)
            if (bundle['schema'] != 1 or row['key'] != key
                    or identity(row['text'], row['profile'], row['take']) != key
                    or digest(audio) != row['audio_sha256']
                    or row['review_status'] != 'unreviewed'):
                raise ValueError()
            with wave.open(io.BytesIO(audio), 'rb') as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) != (
                        1, 2, row['sample_rate'], row['samples']):
                    raise ValueError()
                pcm = w.readframes(w.getnframes())
            if len(pcm) != row['samples']*2:
                raise ValueError()
        except (ValueError, KeyError, TypeError, wave.Error, EOFError):
            raise SharedCacheError('Shared audio failed integrity validation') from None
        found = self.local.put(key, pcm, text=row['text'], profile=row['profile'],
            take=row['take'], sample_rate=row['sample_rate'], metrics=row['metrics'])
        if found[0]['audio_sha256'] != row['audio_sha256']:
            raise SharedCacheError('Local audio differs from the shared recording')
        return found

    def get(self, key):
        found = self.local.get(key)
        if found:
            return found
        pending = PassageCache(self.local.root/'pending', durable=True)
        if pending.get(key):
            self.recover()
            return self.local.get(key)
        payload = self.objects.get(key)
        return None if payload is None else self._receive(key, payload)

    def put(self, key, pcm, **metadata):
        # Stage durably before network I/O; failed uploads remain recoverable.
        pending = PassageCache(self.local.root/'pending', durable=True)
        row, path = pending.put(key, pcm, **metadata)
        with wave.open(str(path), 'rb') as w:
            if w.readframes(w.getnframes()) != pcm:
                raise SharedCacheError('A pending recording already exists; recover it before generation')
        payload = json.dumps(dict(schema=1, receipt=row,
            wav=base64.b64encode(path.read_bytes()).decode()), separators=(',', ':')).encode()
        if len(payload) > MAX_OBJECT:
            raise SharedCacheError('Audio exceeds shared cache object limit')
        committed = self._receive(key, self.objects.put_if_absent(key, payload))
        for p in pending.paths(key):
            p.unlink(missing_ok=True)
        if committed[0]['audio_sha256'] != row['audio_sha256']:
            # Do not report the canonical hash for different bytes already streamed.
            raise SharedCacheError('Another recording was cached first; replay to use it')
        return committed

    def recover(self):
        pending = PassageCache(self.local.root/'pending', durable=True)
        for path in pending.root.glob('*/*.json'):
            found = pending.get(path.stem)
            if not found:
                raise SharedCacheError('Pending audio failed integrity validation')
            row, audio = found
            payload = json.dumps(dict(schema=1, receipt=row,
                wav=base64.b64encode(audio.read_bytes()).decode()), separators=(',', ':')).encode()
            self._receive(path.stem, self.objects.put_if_absent(path.stem, payload))
            for p in pending.paths(path.stem):
                p.unlink(missing_ok=True)


def public_catalog(path):
    """Trusted deployment manifest, never a client-supplied sharing flag."""
    value = json.loads(Path(path).read_text())
    if not isinstance(value, list) or not value or any(not isinstance(t, str) or not t for t in value):
        raise ValueError('Public cache catalog must contain exact nonempty passage texts')
    return frozenset(value)
