#!/usr/bin/env python3
"""Stream Evan into a resumable workflow or an atomic WAV + provenance receipt."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import urllib.error
import urllib.request
import wave


def events(url, payload, token='', timeout=120):
    request = urllib.request.Request(url.rstrip('/')+'/v1/speech',
        data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json',
        **({'Authorization': 'Bearer '+token} if token else {})})
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(exc.read(8192).decode(errors='replace')) from exc
    with response:
        if response.headers.get_content_type() != 'application/x-ndjson':
            raise RuntimeError('Expected an Evan audio stream')
        complete = False
        for raw in response:
            if len(raw) > 2_000_000:
                raise ValueError('Oversized audio event')
            event = json.loads(raw)
            if event['type'] == 'error':
                raise RuntimeError(event['message'])
            if event['type'] == 'done':
                complete = True
            yield event
        if not complete:
            raise RuntimeError('Incomplete stream; do not publish this recording')



def prefetch(url, payload, token='', timeout=15):
    """Queue at most two future passages; success means queued, not yet complete."""
    request = urllib.request.Request(url.rstrip('/')+'/v1/prefetch',
        data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json',
        **({'Authorization': 'Bearer '+token} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 202:
                raise RuntimeError('Expected a queued prefetch response')
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(exc.read(8192).decode(errors='replace')) from exc


def render(url, payload, output, token='', on_event=None):
    output = Path(output)
    if output.exists() or output.with_suffix('.json').exists():
        raise FileExistsError('Choose a new output path; recordings are immutable')
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=output.parent, suffix='.wav.tmp')
    started = time.monotonic()
    first = None
    metadata = dict(request=payload, segments=[], review_status='unreviewed')
    try:
        with os.fdopen(fd, 'wb') as handle:
            with wave.open(handle, 'wb') as writer:
                # A rejected HTTP request may raise before the format event.
                # Initialize the disposable header so close() preserves that error.
                writer.setnchannels(1)
                writer.setsampwidth(2)
                writer.setframerate(24000)
                initialized = False
                for event in events(url, payload, token):
                    if event['type'] == 'start':
                        if initialized or event['encoding'] != 'pcm_s16le' or event['channels'] != 1:
                            raise ValueError('Unexpected audio format')
                        rate = event['sample_rate']
                        if not isinstance(rate, int) or not 8000 <= rate <= 96000:
                            raise ValueError('Invalid sample rate')
                        writer.setnchannels(1)
                        writer.setsampwidth(2)
                        writer.setframerate(rate)
                        metadata.update(profile=event['profile'], sample_rate=rate)
                        initialized = True
                    elif event['type'] == 'audio':
                        if not initialized:
                            raise ValueError('Audio arrived before its format')
                        pcm = base64.b64decode(event['pcm'], validate=True)
                        if not pcm or len(pcm) % 2:
                            raise ValueError('Invalid PCM')
                        if first is None:
                            first = time.monotonic()-started
                        writer.writeframesraw(pcm)
                    elif event['type'] == 'segment':
                        metadata['segments'].append(event)
                    elif event['type'] == 'done':
                        if first is None or len(metadata['segments']) != event['segments']:
                            raise ValueError('Incomplete passage receipts')
                        metadata['metrics'] = event
                    if on_event:
                        on_event(event)
            handle.flush()
            os.fsync(handle.fileno())
        metadata.update(first_audio_seconds=first, elapsed_seconds=time.monotonic()-started)
        metadata['audio_sha256'] = hashlib.sha256(Path(temp).read_bytes()).hexdigest()
        if len(metadata['segments']) == 1 and metadata['audio_sha256'] != metadata['segments'][0]['audio_sha256']:
            raise ValueError('Streamed WAV differs from the committed passage')
        os.replace(temp, output)
        fd, temp = tempfile.mkstemp(dir=output.parent, suffix='.json.tmp')
        with os.fdopen(fd, 'w') as handle:
            json.dump(metadata, handle, indent=2, ensure_ascii=False)
        os.replace(temp, output.with_suffix('.json'))
        return metadata
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--url', default='http://127.0.0.1:8765')
    p.add_argument('--text-file', type=Path, required=True)
    p.add_argument('--output', type=Path)
    p.add_argument('--prefetch', action='store_true')
    p.add_argument('--take', type=int, default=0)
    a = p.parse_args()
    if a.prefetch:
        print(json.dumps(prefetch(a.url, dict(text=a.text_file.read_text(), take=a.take),
                                  os.environ.get('CHOIR_API_TOKEN', ''))))
        return
    if a.output is None:
        p.error('--output is required for rendering')
    result = render(a.url, dict(text=a.text_file.read_text(), take=a.take), a.output,
                    os.environ.get('CHOIR_API_TOKEN', ''))
    print(json.dumps({k: result[k] for k in ('first_audio_seconds', 'elapsed_seconds', 'metrics')}, indent=2))


if __name__ == '__main__':
    main()
