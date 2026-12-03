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


def summarize_segments(segments):
    """Keep inference, storage and consumer waiting separate; cache hits aren't inference."""
    fresh = [s.get('metrics', {}).get('engine') for s in segments if not s.get('cached')]
    fresh = [m for m in fresh if m and m.get('completed')]
    def total(field):
        return sum(m.get(field, 0.0) or 0.0 for m in fresh)
    stages = dict(generator_including_decoder=total('generator_seconds'),
        pcm=total('pcm_seconds'), cleanup=sum(total(k) for k in
        ('close_seconds', 'reset_seconds', 'allocator_clear_seconds')))
    if fresh and all(m.get('decoder_seconds') is not None for m in fresh):
        stages['decoder'] = total('decoder_seconds')
        stages['generator_excluding_decoder'] = total('non_decoder_generator_seconds')
        del stages['generator_including_decoder']
    storage = {field: sum(s.get('metrics', {}).get(field, 0.0) or 0.0 for s in segments)
               for field in ('cache_lookup_seconds', 'cache_write_seconds', 'library_spool_seconds')}
    audio = total('audio_seconds')
    return dict(uncached_segments_measured=len(fresh), fresh_audio_seconds=audio,
        compute_seconds=total('compute_seconds'),
        compute_real_time_factor=total('compute_seconds')/audio if audio else None,
        stages_seconds=stages, persistence_seconds=storage,
        generator_consumer_wait_seconds=total('consumer_wait_seconds'),
        client_backpressure_seconds=sum(s.get('metrics', {}).get('client_backpressure_seconds', 0.0)
                                        or 0.0 for s in segments),
        largest_measured_compute_stage=max(stages, key=stages.get) if fresh else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--url', default='http://127.0.0.1:8765')
    p.add_argument('--output', required=True, type=Path)
    p.add_argument('--take', type=int, default=0)
    p.add_argument('--wait-seconds', type=int, default=1800)
    p.add_argument('--fresh-neutral-corpus', action='store_true',
                   help='Use the December 3 original-prose corpus; never Bible or history repair text')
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
    warm_text = 'Here is another reading, using the voice that is already loaded.'
    if a.fresh_neutral_corpus:
        text = ('The blue notebook rests beside a small ceramic cup. '
                'We will read a little now, and leave the remaining pages for another quiet afternoon.')
        warm_text = 'A gentle breeze moved through the open window while the room grew brighter.'
    rows = []
    cases = [('first', text), ('cached', text),
             ('warm_new', warm_text)]
    for name, reading in cases:
        result = render(a.url, {'text': reading, 'take': a.take}, a.output/(name+'.wav'), token)
        rows.append(dict(result['metrics'], run=name, text=reading,
                         client_first_audio_seconds=result['first_audio_seconds'],
                         client_elapsed_seconds=result['elapsed_seconds'],
                         audio_sha256=result['audio_sha256'],
                         segments=result['segments'],
                         stage_summary=summarize_segments(result['segments'])))
        print(json.dumps(rows[-1]), flush=True)
    if rows[0]['audio_sha256'] != rows[1]['audio_sha256']:
        raise RuntimeError('Cached replay changed the recording')
    report = dict(real_voice=True, text=text, take=a.take, readiness_wait_seconds=readiness_wait,
                  model_load_seconds=health['model_load_seconds'], runs=rows,
                  profile=result['profile'], review_status='unreviewed',
                  note=('First PCM received, not first audible speech. No voice-quality approval implied. '
                        'Inference summaries exclude cache hits. Decoder profiling adds synchronization; '
                        'different interval profiles can use different deterministic seeds.'))
    (a.output/'benchmark.json').write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
