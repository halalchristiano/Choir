# Evan: generate once, listen while it is made

This is the real saved Qwen/MLX Evan voice. It is separate from the Swift
package's mock-backed synthesis engine. The web player and The One's live
preview both consume the same incremental PCM protocol.

## Start once per working session

```sh
export CHOIR_VOICE_ROOT=/path/to/Choir-Voice-2026-10-24
export CHOIR_EVAN_CACHE=/path/to/persistent/evan-cache
export CHOIR_HOT_CACHE="$HOME/Library/Application Support/Choir/EvanAudioHotCache"
export CHOIR_EVAN_LIBRARY=/path/to/private/evan-library
export CHOIR_EVAN_OUTBOX="$HOME/Library/Application Support/Choir/EvanLibraryOutbox"
bash Scripts/start_evan.sh
```

Open **http://127.0.0.1:8765**. Paste text or open a UTF-8 `.txt` file, then
Listen. Pause and Stop work during generation. Short audio chunks are scheduled
with a small initial buffer; playback does not wait for a whole chapter.
The loaded model stays resident between requests. A short internal GPU warm-up
finishes before the worker reports ready, so listeners do not pay first-kernel
compilation time. Cold-start time depends on
the drive and installed Python libraries; a slow archive HDD is not an SSD.

If the Python environment lives on a slow archive drive, dependency imports
can dominate cold start. An optional `CHOIR_RUNTIME_OVERLAY` directory on an
SSD is prepended to Python's package path. Install the **same pinned version**
of the slow dependency there with `pip install --no-deps --target`;
this keeps the existing narration environment unchanged. Do not point it at a
partial copy. Runtime versions are recorded in cache identities. On the test
host, Transformers' model-discovery scan was a major archive-drive bottleneck;
an isolated registry wheel avoids copying thousands of files from that drive.

For a dedicated MLX dependency directory with no PyTorch, set
`CHOIR_ISOLATED_RUNTIME` instead. The launcher uses Python `-S` and the
`run_evan_isolated.py` entry point, which refuses to start if PyTorch is visible.
Keep the pinned dependencies and their `.dist-info` metadata in this directory;
they can link to the original environment. Native libraries can stay at their
original locations via symlinks, while Python source files live on the SSD.
This avoids Transformers pulling an unused second inference framework into the
MLX process. It does not disable or modify PyTorch in other environments.

For an iPhone on the same network, set a strong `CHOIR_API_TOKEN` in the server
environment and add `--host 0.0.0.0` to the launch command. In The One, open
Settings → Listening → Evan live preview, enter `http://your-mac.local:8765`
and the connection key. Do not expose this plain-HTTP local service to the
public internet. A remote production service needs TLS and deployment-specific
authentication and capacity management. No model or voice-training files are
sent to a third-party service.

## Save a complete file

```sh
python3 Scripts/evan_client.py --text-file reading.txt --output reading.wav
```

This starts a streaming request and writes WAV and JSON receipts atomically.
It refuses to overwrite an existing recording. The receipt includes the actual
voice/model identity, PCM hash, passage receipts, time to first audio, total
elapsed time, and cache hits. The server's real-time factor is **elapsed / audio
duration** (below 1 means generation was faster than playback); it includes
client backpressure, so benchmark with the CLI, not a deliberately paced player.
First audio means first PCM received, not a guarantee of first audible speech.

## Reuse and integrity

- Keys bind exact passage text, voice adapter, saved speaker embedding, model
  revision and weights, runtime versions, inference implementation/settings,
  and take number. Punctuation and pronunciation changes create new entries.
- A chapter is split at sentence boundaries and, for long sentences, bounded
  word boundaries. No isolated-word stitching or word substitution is used.
- Completed passages are reusable across documents. Editing a sentence reuses
  unchanged sentence entries; editing inside a very long split sentence can
  change its adjacent chunk boundaries.
- Model weight hashes are verified once and reused only while each file’s
  resolved identity, size and modification/change timestamps are unchanged.
  Replaced or edited files are rehashed; a corrupt hash receipt is rebuilt.
- Cached audio is hash-checked on every read. Interrupted or silent/incomplete generation
  never becomes a reusable completed entry. With `CHOIR_HOT_CACHE`, completed
  recordings are flushed to an SSD working cache before completion is reported.
  A background worker copies them to the archive and verifies the audio hash;
  archive writes and flushes do not block the next sentence. The SSD cache defaults
  to 128 MiB and preserves 256 MiB of free disk space. Only verified archived
  recordings may be evicted. Interrupted copies resume on startup; archive errors
  appear in `/health` and the studio. If unsaved recordings fill the cache, new
  generation stops rather than deleting them. Set `CHOIR_HOT_CACHE_MB` to change
  the budget (16-1024 MiB). Keep this directory on an SSD, separate from the archive.
  Without it, the service uses the archive synchronously.
- A damaged cache entry is rejected; exported WAVs retain their separate disk
  flush. Do not delete the cache to request a retake: an explicitly selected take
  is a separate key.
- The worker admits two waiting jobs and uses a single model owner with 32
  queued audio events per listener by default (`--lookahead-chunks`, bounded 8–64). Slow listeners exert backpressure rather
  than filling memory. Disconnect cancels at the next incremental model yield.
- Cached and newly generated previews remain **unreviewed**. Neither a cache
  hit nor a matching automatic transcript grants editorial approval. Continue
  the existing Bible/history verification, pronunciation review and publication
  process. Existing attempt limits still apply.

## Production integration

The One's `scripts/evan_audio/generate.py` submits prepared `source.json`
passages to this warm worker and preserves the existing passage layout. It
uses Choir's client, not a fork of the inference code. Long offline runs may
still benefit from the existing continuous batch generator; interactive
streaming prioritizes the first listener's latency over aggregate throughput.
No running generation controller is automatically replaced or restarted.

## Tests

```sh
python3 -B -m unittest discover -s Scripts -p 'test_evan_*.py' -v
```

Tests use explicitly fake PCM and prove protocol/cache behavior, not real voice
quality or speed. To measure the actual saved voice and byte-identical cache replay:

```sh
python3 Scripts/benchmark_evan.py --output /path/to/new-benchmark-directory
```

The benchmark waits for readiness, then saves three WAV files and `benchmark.json`: initial text, its cache replay,
and different text through the already loaded voice.
Use a new output directory for each run. A first run that already hits the cache
is not a fresh-synthesis measurement. Use `--take 1` (or another unused take)
to measure fresh synthesis without deleting saved recordings. Do not claim Speechify-level latency based
on fixtures or a worker that has not completed model loading.

Recorded real-voice results and limits: [validation](docs/evan/VALIDATION.md).

## Mandatory private library capture

Every completed Evan take must retain its audio, exact text, voice/model/take
identity and checksum. Both production streaming and the mutable legacy batch
CLI require `--library` or `CHOIR_EVAN_LIBRARY`. The existing installation's
archive is discovered when present; an empty configuration no longer disables
capture. Provision the destination once while its storage is mounted. Startup
and capture do not create a missing archive mount.

New takes first reach a durable SSD working cache, then a bounded durable library
outbox **before passage completion is reported**. The CLI defaults the hot cache
and outbox to local application state directories. `--outbox` /
`CHOIR_EVAN_OUTBOX` chooses the outbox; `--outbox-mb` defaults to 256 MiB
(16–4096 MiB). Keep both hot cache and outbox on fast local storage, outside the
library. Shared-cache local staging also uses the hot-cache directory.

Archive copying, validation and flushes run in bounded background subprocesses.
Failures retry automatically while the worker runs; interrupted pending jobs
recover on restart. Pending audio is never evicted. Only verified delivered,
unpinned entries may be evicted, and a 256 MiB disk reserve is retained. Capacity
is checked before new inference. New server segments are bounded to 120 seconds;
valid older cached recordings remain playable. If storage cannot retain another
take, the request fails explicitly instead of discarding completed audio.

The outbox retains delivered audio as a bounded fast replay cache. Playback
pins its entry until the stream closes, preventing eviction during a read.
Lookup order is SSD outbox, normal/shared passage cache, then the historical
library's explicitly compatible table. Library hits already have durable
capture. They must match canonical text/profile/take, receipt, checksum and WAV
format. No profile is invented for legacy audio and no isolated-word stitching
is used. An unavailable archive can recover after remount without restarting
library lookup; model files must still be available to load a cold engine.

Delivery creates ordinary WAV/JSON pairs under the library's recursive
`incoming/outbox/<job-id>/...` tree. Original metadata and matching raw
`.check.json` evidence are retained; separate provenance/timing versions get
separate job identities. Delivery is not the same as completed indexing.

The One's separate incoming watcher preserves these objects and its word indexer
adds timed words, names and contiguous phrases. Recognition uncertainty remains
held for review. Neither delivery, caching nor transcription grants editorial or
pronunciation approval. The Choir worker does not write the library database or
run recognition on the playback path. Keep those two index services running.

`/health` reports required capture, outbox pending bytes/jobs, archive/storage
errors and verified deliveries. `indexed_count` deliberately remains null:
indexing belongs to the separate watcher. Production completion is a durable
outbox acknowledgment, not a claim that the archive is currently online.

Library SQLite compatibility contract remains
`compatible_passages(key PRIMARY KEY, hash, receipt)` joined to
`recordings(hash PRIMARY KEY, object_path, bytes, seconds)`. Only the importer
may admit or revoke historical compatibility. Objects reside under
`library/objects`; unclassified history is not automatically synthesized from.

### Legacy batches

`Scripts/synthesize_bible_audio.py` uses the same mandatory capture contract and
a separate default `EvanBibleOutbox`. Original legacy metadata is retained;
no modern profile, cache key or approval is fabricated. New output and valid
existing output encountered on resume are both captured. On a successful run,
the CLI retries delivery and reports `awaiting-library-archive` until all pending
jobs reach the archive. A failed run reports its durable pending state and exits
with an error; the next invocation recovers those jobs.

Frozen repair runners, pinned source identities and attempt ledgers are unchanged.
Do not replace a frozen runner to obtain another synthesis attempt. Existing
outputs can still be imported without generation.

## Bounded lookahead and prefetch

The audio event buffer allows inference to advance ahead of a slower receiver,
within the configured bound. It does not make a model that runs slower than 2x
playback inherently sustain a 2x listener.

Authenticated `POST /v1/prefetch` accepts at most two exact passages, each at most
320 characters, using the same `segments`/`text` and `take` fields as speech.
It returns HTTP 202 when queued, not when finished. It shares the single model
owner, runs below foreground requests, and is interrupted at a model yield when
interactive speech arrives. Completed prefetched takes are cached and captured;
partial cancelled takes are not advertised as complete. Two queued prefetch
jobs are allowed. `/health` exposes queue/activity and the last result without
logging passage text.

```sh
python3 Scripts/evan_client.py --text-file next-two-passages.txt --prefetch
```

Applications can call `evan_client.prefetch(url, payload, token)` when upcoming
text is known. Match the same passage boundaries/take used for playback to reuse
it. This API is available for The One integration; its availability alone does
not demonstrate iPhone tap-to-audible latency or production concurrency.

## Inference and persistence measurements

Segment `metrics` separate cache lookup, generation, client backpressure,
cache writes and SSD library spooling. Fresh synthesis additionally reports
`metrics.engine`: generator, PCM conversion, consumer wait and cleanup times.
Cache hits never masquerade as fresh engine work. Optional
`CHOIR_EVAN_PROFILE_DECODER=1` adds decoder timings with explicit synchronization;
this is diagnostic instrumentation and can affect performance.

The installed MLX Audio loader compiles the entire Qwen decoder module, hiding
methods required by its own streaming generator. The Evan loader preserves the
weighted stateful decoder through a hook-local compile adapter, with explicit
model/API checks. It retains the installed weight loading, sanitization and
quantization steps; it does not modify installed packages or global MLX state.
The loader implementation is part of the cache profile, so incompatible older
recordings are retained without being falsely treated as exact matches.

The engine avoids a duplicate allocator clear only after normal completion and
runtime verification that the installed Qwen generator already clears it.
Cancellation, errors and unknown implementations retain cleanup. Numerical
settings and voice weights are unchanged. Larger streaming intervals can trade
first-audio latency for fewer decoder calls; retain measured results and voice
review before choosing a deployment setting.

Use `benchmark_evan.py --fresh-neutral-corpus --output NEW_DIRECTORY` for original
neutral test prose. Every completed benchmark take uses normal durable capture.
Measure uncached compute, cache replay and client latency separately. Existing
warm-up/resident-model behavior remains; a larger word index does not itself
accelerate new-sentence inference.
