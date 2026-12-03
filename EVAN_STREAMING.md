# Evan: generate once, listen while it is made

This is the real saved Qwen/MLX Evan voice. It is separate from the Swift
package's mock-backed synthesis engine. The web player and The One's live
preview both consume the same incremental PCM protocol.

## Start once per working session

```sh
export CHOIR_VOICE_ROOT=/path/to/Choir-Voice-2026-10-24
export CHOIR_EVAN_CACHE=/path/to/persistent/evan-cache
export CHOIR_HOT_CACHE="$HOME/Library/Application Support/Choir/EvanAudioHotCache"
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
- The worker admits two waiting jobs and uses a single model owner with eight
  queued audio events per listener. Slow listeners exert backpressure rather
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

## Private historical library

Set `CHOIR_EVAN_LIBRARY=/Volumes/UnitarianArchive/Evan-Audio-Library` before
`Scripts/start_evan.sh`, or pass `--library` to the worker. This is optional and
separate from the shared public-text cloud cache. The worker checks its normal
cache first, then the library's explicitly compatible passage table. A library
hit must match the exact canonical text/profile/take key, original receipt,
recording SHA-256 and mono 16-bit WAV dimensions. No historical profile is
invented, no word clips are substituted, and an unclassified/ambiguous historical
take is not eligible. Corrupt eligible records fail explicitly instead of
silently generating another take. Older archive-only databases remain usable
archives but yield no synthesis hits.

After completed generation or an ordinary cache hit, the worker durably copies
the WAV plus canonical JSON receipt into `library/incoming/<prefix>/<key>.*`
before reporting passage completion. This is an independent copy, so hot-cache
eviction cannot remove it. The queue serializes writers, detects conflicting
PCM for the same identity and survives restarts. A failure to enqueue is an
explicit request error; the original completed passage remains in its existing
cache, allowing the next request to retry archival without another inference.
The incoming queue is not a fallback around library compatibility revocations.

The separate library importer in The One must scan `incoming` to preserve/index
those entries and populate compatible passages. It owns the historical archive,
word alignment and any conflict classification. This worker does not import The
One modules, modify the library database, run transcription or publish audio.
Enabling this option alone does not start the importer or a model server.

Library SQLite contract: `compatible_passages(key PRIMARY KEY, hash, receipt)`
joins `recordings(hash PRIMARY KEY, object_path, bytes, seconds)`. Receipt is the
original schema-1-identity `PassageCache` JSON, with full original profile/take
and `review_status="unreviewed"`. Objects must reside under `library/objects`.
Only the importer may declare a historical entry compatible; deleting a
compatible row immediately revokes library lookup eligibility.

Durability tradeoff: incoming archival currently runs synchronously before the
next segment begins. A slow library drive can therefore add inter-segment delay.
Same-volume APFS sources use independent copy-on-write clones when available;
cross-volume/other-platform sources use a normal independent copy. Hash/WAV
validation and flushes still run, so no latency improvement is claimed without
measurement. This optional path prioritizes retaining completed recordings and
does not replace the existing fast SSD/background-archive configuration.

### Legacy Bible batches and this installation's default

Both the streaming CLI and `Scripts/synthesize_bible_audio.py` now select
`/Volumes/UnitarianArchive/Evan-Audio-Library` automatically **only when that
existing directory is present**, unless `CHOIR_EVAN_LIBRARY` is explicitly set.
An explicit `--library` overrides the default. An empty environment value
(`CHOIR_EVAN_LIBRARY=''`) disables automatic selection. No absent archive mount
or installation directory is created by default discovery.

The legacy batch synthesizer archives a take after its original metadata is
written, and also archives verified existing outputs it skips during a resumed
batch. It calls `enqueue_legacy(metadata, audio_path)`: audio SHA-256 must match
its original receipt, WAV data must be complete, and all original metadata
fields are retained. Staging lives under
`incoming/legacy/<audio_sha256>/<metadata_sha256>.wav` with matching `.json`.
Different provenance for identical PCM remains distinct; no modern `key`,
`profile` or review status is manufactured. The library importer classifies
these historical takes and handles any eligible word-indexing work separately.

This hook does not change synthesis math or authorize another generation.
Frozen repair runners and saved inference queues pin source hashes/copies:
**do not rewrite their identities or swap in this updated script to bypass a
pinned receipt or attempt ledger**. Their existing outputs can be imported
read-only; enabling hooks in a future authorized runner is a separate source
change. In particular, a queue prepared against an earlier script correctly
refuses to match this changed script hash.

Both canonical and legacy archival also carry an adjacent `.check.json` report
when its `sha256` matches the exact WAV and `word_times` is a list. Raw report
bytes are preserved; timestamps are not rewritten or promoted to approval.
Reports arriving after audio are picked up on the next archival/cache-hit pass.
A different report already staged at that destination is never overwritten;
additional evidence stays at its source for the historical importer. This lets
the watcher reuse existing word timing rather than scheduling fresh recognition
for audio that already has compatible timing evidence.

## Required library capture and next speed work (2026-12-03)

User requirement: retain every completed Evan recording, its exact source text,
voice/model/take identity, and audio checksum. Index its words, names and
contiguous phrases in the background. Preserve uncertain recognition evidence
for review; do not invent names, grant approval, or stitch isolated words into
new speech. Interrupted audio must not masquerade as a completed reusable take.

Current review findings (not a claim of new performance measurements):

- `Worker.run` already loads one resident engine; `EvanEngine` warms the GPU
  before readiness. `Worker.render` already streams PCM and checks compatible
  caches before inference. These are existing behaviors, not new optimizations.
- With a configured library, completed ordinary-cache hits and new takes go
  through `LibraryPassageCache.enqueue` before segment completion. That extra
  library copy/flush is synchronous, even when the ordinary hot cache archives
  asynchronously. A durable SSD library outbox with verified background delivery
  is the next way to remove this disk wait without losing completed audio.
- Library capture is still optional at the CLI/configuration level. Existing
  local launch configuration supplies it, but this is not universal enforcement.
  Production readiness requires configured durable capture, visible persistence
  failures and retry/recovery; silently disabling capture is not acceptable.
  Offline-archive handling needs a durable outbox, not discarded recordings.
- Word/name/phrase alignment belongs off the inference/playback path. The
  separate archive watcher and word indexer currently provide this local stage.
  An indexer backlog must remain observable and resumable.
- For faster genuinely new speech, benchmark warm uncached requests and separate
  tokenizer/model/decoder time, client backpressure, and disk persistence time.
  Optimize the measured bottleneck and verify voice quality before changing
  precision, backend or model. A larger word index is not faster inference.
- Test next-passage lookahead, stable phrase boundaries and cached playback
  separately from synthesis throughput. Measure first received PCM, first audible
  speech on the phone, sustained generation rate and buffering at 2x playback.

This records the required behavior and outstanding work. It does not claim that
mandatory capture in every deployment, the SSD library outbox, or an uncached
inference speedup has been implemented or demonstrated by this review.
