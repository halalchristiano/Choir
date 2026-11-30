#!/usr/bin/env python3
"""Persistent Evan streaming worker and local listening studio (stdlib HTTP).

One bounded GPU worker, bounded client queues, content-addressed passage cache.
Audio is an unreviewed preview until the normal editorial pipeline approves it.
"""
import argparse
import array
import base64
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import queue
import re
import threading
import time
import wave

from evan_cache import PassageCache, identity


def split_text(text, maximum=320):
    """Sentence-first, bounded prompts; only whitespace can be removed."""
    if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
        raise ValueError('Enter between 1 and 100,000 characters')
    parts = re.split(r'(?<=[.!?])\s+|\n+', text)
    result = []
    for part in parts:
        part = part.strip()
        while len(part) > maximum:
            cut = part.rfind(' ', 0, maximum + 1)
            if cut < 1:
                # Do not silently split a word or URL into different words.
                raise ValueError('A word exceeds the maximum passage length')
            result.append(part[:cut])
            part = part[cut:].lstrip()
        if part:
            result.append(part)
    return result


class Job:
    def __init__(self, segments, take=0):
        self.segments, self.take = segments, take
        self.events = queue.Queue(maxsize=8)
        self.cancelled = threading.Event()

    def emit(self, event):
        while not self.cancelled.is_set():
            try:
                self.events.put(event, timeout=0.2)
                return
            except queue.Full:
                pass
        raise InterruptedError('Listener disconnected')


class Worker:
    def __init__(self, factory, cache, hot_cache=None, hot_limit=128*1024*1024,
                 shared_cache=None, shared_texts=frozenset(), library=None):
        self.factory = factory
        self.library = library
        self.shared_cache, self.shared_texts = shared_cache, frozenset(shared_texts)
        if hot_cache:
            from evan_tiered_cache import TieredPassageCache
            self.cache = TieredPassageCache(cache, hot_cache, maximum=hot_limit)
        else:
            self.cache = PassageCache(cache)
        self.jobs = queue.Queue(maxsize=2)
        self.ready = threading.Event()
        self.error = None
        self.engine = None
        self.active = False
        threading.Thread(target=self.run, name='evan-inference', daemon=True).start()

    def run(self):
        try:
            if self.shared_cache:
                self.shared_cache.recover()
            self.engine = self.factory()
        except Exception as exc:
            self.error = str(exc)
            return
        self.ready.set()
        while True:
            job = self.jobs.get()
            try:
                if not job.cancelled.is_set():
                    self.active = True
                    self.render(job)
            except InterruptedError:
                pass
            except Exception as exc:
                if not job.cancelled.is_set():
                    try:
                        job.emit(dict(type='error', message=str(exc)))
                    except InterruptedError:
                        pass
            finally:
                self.active = False
                self.jobs.task_done()

    def render(self, job):
        started = time.monotonic()
        first_audio = None
        total_samples = 0
        hits = 0
        rate = self.engine.sample_rate
        job.emit(dict(type='start', sample_rate=rate, channels=1,
                      encoding='pcm_s16le', segments=len(job.segments),
                      profile=self.engine.profile, review_status='unreviewed'))
        for index, text in enumerate(job.segments):
            if job.cancelled.is_set():
                raise InterruptedError()
            key = identity(text, self.engine.profile, job.take)
            cache = self.shared_cache if self.shared_cache and text in self.shared_texts else self.cache
            found = cache.get(key)
            library_hit = False
            if found is None and self.library:
                found = self.library.get(key)
                library_hit = found is not None
            cache_hit = found is not None
            elapsed = time.monotonic()
            pcm = bytearray()
            segment_first = None
            if found:
                hits += 1

                def cached_chunks():
                    with wave.open(str(found[1]), 'rb') as w:
                        while True:
                            block = w.readframes(rate // 4)
                            if not block:
                                break
                            yield block
                chunks = cached_chunks()
            else:
                # Stable per-text seed; unrelated job ordering cannot change the take.
                chunks = self.engine.chunks(text, int(key[:8], 16))
            try:
                for block in chunks:
                    if job.cancelled.is_set():
                        raise InterruptedError()
                    if not block or len(block) % 2:
                        raise ValueError('Invalid PCM block')
                    if segment_first is None:
                        segment_first = time.monotonic() - elapsed
                    if first_audio is None:
                        first_audio = time.monotonic() - started
                    pcm.extend(block)
                    total_samples += len(block) // 2
                    job.emit(dict(type='audio', segment=index, key=key,
                        cached=bool(found), pcm=base64.b64encode(block).decode()))
            finally:
                chunks.close()
            if len(pcm) < rate // 5 * 2:
                raise ValueError('Empty or implausibly short audio; not cached')
            samples = array.array('h', pcm)
            rms = math.sqrt(sum(int(s)*int(s) for s in samples)/len(samples))/32768
            if rms < 0.002:
                raise ValueError('Silent audio; not cached')
            metrics = dict(seconds=len(pcm)/2/rate,
                           generation_seconds=time.monotonic()-elapsed,
                           first_audio_seconds=segment_first)
            if not found:
                found = cache.put(key, pcm, text=text, profile=self.engine.profile,
                    take=job.take, sample_rate=rate, metrics=metrics)
            if self.library and not library_hit:
                self.library.enqueue(found)
            row, _ = found
            job.emit(dict(type='segment', index=index, key=key, cached=cache_hit,
                          text=text, audio_sha256=row['audio_sha256'],
                          seconds=row['samples']/rate, review_status=row['review_status']))
        elapsed = time.monotonic()-started
        seconds = total_samples/rate
        job.emit(dict(type='done', audio_seconds=seconds, elapsed_seconds=elapsed,
            first_audio_seconds=first_audio, cache_hits=hits, segments=len(job.segments),
            real_time_factor=elapsed/seconds, review_status='unreviewed'))


def handler(worker, token):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_):
            pass  # Do not log text or bearer credentials.

        def handle(self):
            try:
                super().handle()
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        def json_response(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def authorized(self):
            # No cross-origin browser requests, even on loopback (DNS rebinding).
            origin = self.headers.get('Origin')
            if not token and self.headers.get('Host', '').split(':')[0] not in ('localhost', '127.0.0.1'):
                return False
            if origin and origin != 'http://' + self.headers.get('Host', ''):
                return False
            return not token or hmac.compare_digest(
                self.headers.get('Authorization', ''), 'Bearer ' + token)

        def do_GET(self):
            if self.path == '/':
                data = Path(__file__).with_name('evan_studio.html').read_bytes()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif self.path == '/health':
                if not self.authorized():
                    return self.json_response(401, dict(error='Authentication required'))
                self.json_response(200, dict(ready=worker.ready.is_set(),
                    active=worker.active, queued=worker.jobs.qsize(), error=worker.error,
                    model_load_seconds=getattr(worker.engine, 'load_seconds', None),
                    cache=worker.cache.status() if hasattr(worker.cache, 'status') else None))
            else:
                self.json_response(404, dict(error='Not found'))

        def do_POST(self):
            self.connection.settimeout(30)
            if self.path != '/v1/speech':
                return self.json_response(404, dict(error='Not found'))
            if not self.authorized():
                self.close_connection = True
                return self.json_response(401, dict(error='Authentication required'))
            if not worker.ready.is_set():
                self.close_connection = True
                return self.json_response(503, dict(error=worker.error or 'Evan is loading'))
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 500_000 or self.headers.get('Transfer-Encoding'):
                    raise ValueError('Invalid request size')
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError('Expected a JSON object')
                take = body.get('take', 0)
                if type(take) is not int or not 0 <= take <= 100:
                    raise ValueError('Invalid take')
                if 'segments' in body:
                    segments = body['segments']
                    if (not isinstance(segments, list) or not 0 < len(segments) <= 1000
                            or any(not isinstance(s, str) or not s.strip() or len(s) > 1000 for s in segments)
                            or sum(map(len, segments)) > 100_000):
                        raise ValueError('Invalid passages')
                else:
                    segments = split_text(body.get('text'))
                job = Job(segments, take)
                worker.jobs.put_nowait(job)
            except (ValueError, TypeError) as exc:
                self.close_connection = True
                return self.json_response(400, dict(error=str(exc)))
            except queue.Full:
                self.close_connection = True
                return self.json_response(429, dict(error='Evan is busy; try again shortly'))
            self.send_response(200)
            self.send_header('Content-Type', 'application/x-ndjson')
            self.send_header('Transfer-Encoding', 'chunked')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            try:
                while True:
                    try:
                        event = job.events.get(timeout=1)
                    except queue.Empty:
                        event = dict(type='waiting')
                    data = (json.dumps(event, ensure_ascii=False)+'\n').encode()
                    self.wfile.write(('%x\r\n' % len(data)).encode()+data+b'\r\n')
                    self.wfile.flush()
                    if event['type'] in ('done', 'error'):
                        break
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except (OSError, ConnectionError):
                self.close_connection = True
            finally:
                job.cancelled.set()
    return Handler


def main():
    from evan_library_cache import default_library
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--voice-root', required=True, type=Path)
    parser.add_argument('--cache', required=True, type=Path)
    parser.add_argument('--hot-cache', type=Path)
    parser.add_argument('--library', type=Path, default=default_library(),
                        help='Private historical audio library; exact compatible takes only')
    parser.add_argument('--hot-cache-mb', type=int, default=128)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--interval', type=float, default=0.64)
    parser.add_argument('--shared-catalog', type=Path,
                        help='Server-owned JSON array of exact public passage texts')
    args = parser.parse_args()
    token = os.environ.get('CHOIR_API_TOKEN', '')
    if args.host not in ('127.0.0.1', 'localhost', '::1') and len(token) < 24:
        parser.error('LAN access requires CHOIR_API_TOKEN with at least 24 characters')
    if not 0.24 <= args.interval <= 2:
        parser.error('Choose a streaming interval between 0.24 and 2 seconds')
    if not 16 <= args.hot_cache_mb <= 1024:
        parser.error('Choose a fast-cache budget between 16 and 1024 MB')
    from evan_engine import EvanEngine
    args.cache.mkdir(parents=True, exist_ok=True)
    lock = (args.cache/'worker.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error('An Evan worker already owns this cache')
    hot_lock = None
    if args.hot_cache:
        args.hot_cache.mkdir(parents=True, exist_ok=True)
        hot_lock = (args.hot_cache/'worker.lock').open('a')
        try:
            fcntl.flock(hot_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error('An Evan worker already owns this fast cache')
    shared, shared_texts = None, frozenset()
    if args.shared_catalog:
        from evan_shared_cache import GatewayObjects, SharedPassageCache, public_catalog
        shared_texts = public_catalog(args.shared_catalog)
        shared = SharedPassageCache(args.cache/'shared-v1', GatewayObjects(
            os.environ.get('EVAN_SHARED_CACHE_URL', ''),
            os.environ.get('EVAN_SHARED_CACHE_TOKEN', '')))
    library = None
    if args.library:
        from evan_library_cache import LibraryPassageCache
        library = LibraryPassageCache(args.library)
    worker = Worker(lambda: EvanEngine(args.voice_root, args.interval), args.cache,
                    args.hot_cache, args.hot_cache_mb*1024*1024, shared, shared_texts, library)
    server = ThreadingHTTPServer((args.host, args.port), handler(worker, token))
    print(json.dumps(dict(studio=f'http://{args.host}:{args.port}', stage='loading')), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if hasattr(worker.cache, 'close'):
            worker.cache.close()


if __name__ == '__main__':
    main()
