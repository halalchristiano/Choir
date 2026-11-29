#!/usr/bin/env python3
"""Measure the real worker and cache. Never substitutes fixture audio."""
import argparse
import json
import os
from pathlib import Path
import time
import urllib.request
import urllib.error
from evan_client import render


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--url', default='http://127.0.0.1:8765')
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--take', type=int, default=0)
    p.add_argument('--wait-seconds', type=int, default=1800)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    token = os.environ.get('CHOIR_API_TOKEN', '')
    started = time.monotonic()
    while True:
        request = urllib.request.Request(a.url.rstrip('/')+'/health', headers={
            **({'Authorization': 'Bearer '+token} if token else {})})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                health = json.load(response)
        except urllib.error.HTTPError:
            raise
        except OSError:
            if time.monotonic()-started > a.wait_seconds:
                raise TimeoutError('Worker did not respond before the readiness deadline')
            time.sleep(5)
            continue
        if health.get('error'): raise RuntimeError(health['error'])
        if health['ready']: break
        if time.monotonic()-started > a.wait_seconds:
            raise TimeoutError('Real voice did not become ready; no speed claim is valid')
        time.sleep(5)
    readiness_wait = time.monotonic()-started
    text = 'Welcome to the listening studio. We can begin listening while the rest of the reading is being prepared.'
    rows = []
    cases = [('first', text), ('cached', text),
             ('warm_new', 'Here is another reading, using the voice that is already loaded.')]
    for name, reading in cases:
        result = render(a.url, {'text': reading, 'take': a.take}, a.output/(name+'.wav'), token)
        rows.append(dict(result['metrics'], run=name, text=reading,
                         client_first_audio_seconds=result['first_audio_seconds'],
                         client_elapsed_seconds=result['elapsed_seconds'],
                         audio_sha256=result['audio_sha256']))
        print(json.dumps(rows[-1]), flush=True)
    if rows[0]['audio_sha256'] != rows[1]['audio_sha256']:
        raise RuntimeError('Cached replay changed the recording')
    report = dict(real_voice=True, text=text, take=a.take, readiness_wait_seconds=readiness_wait,
                  model_load_seconds=health['model_load_seconds'], runs=rows,
                  profile=result['profile'], review_status='unreviewed',
                  note='First PCM received, not first audible speech. No voice-quality approval implied.')
    (a.output/'benchmark.json').write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
