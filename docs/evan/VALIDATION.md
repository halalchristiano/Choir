# Real Evan streaming validation - 2026-11-29

Measured with the actual saved Evan adapter and Qwen3-TTS MLX model, after
GPU warm-up, using the SSD working cache and background archive writer.
Original prose was used; no restricted KJV repair attempts were consumed.

| Request | First PCM at client | Audio duration | Server completion | Cache hits |
| --- | ---: | ---: | ---: | ---: |
| Fresh two-sentence reading | 0.437 s | 4.96 s | 3.240 s | 0/2 |
| Same recording replayed | 0.00357 s | 4.96 s | 0.00806 s | 2/2 |
| Different fresh sentence | 0.430 s | 3.92 s | 2.406 s | 0/1 |
| Fresh six-sentence reading | 0.465 s | 39.04 s | 24.207 s | 0/6 |

The six-sentence request generated at a real-time factor of 0.620 (about
1.61 seconds of speech per second of generation). Its arrival trace predicted
no underruns with a 0.5-second initial buffer. This is an arrival-time simulation,
not an acoustic measurement or a guarantee for every text or machine load.
The browser adds a 0.5-second initial buffer for new audio and 0.05 seconds for
cached audio. Reported first PCM times are not first audible speech times.

The initial and cached WAV hashes match exactly. All nine fresh passages were
independently hash-checked in both SSD cache and archive after copying finished.
The ready service reported zero pending copies and no archive error.

Cold start remains material: this run waited 416 seconds for readiness on an
external USB archive drive, including imports, model materialization, integrity
checks and GPU warm-up. The model-loading portion reported 310.612 seconds.
The host had less than 1 GiB free on its startup disk and other jobs running.
Keep the worker resident between requests. These measurements establish faster
warm streaming, not instant cold startup or instant whole-book export.
CLI file completion can additionally wait for the exported WAV's archive-disk
flush; server completion in the table excludes that separate export flush.

## Checks

- Eleven Choir tests passed: protocol, identity, corruption, cancellation,
  backpressure, authentication, model hash invalidation, bounded SSD eviction,
  blocked archive isolation and interrupted-copy recovery.
- The One's cross-repository test passed: prepared source to stream to immutable
  receipt, reuse without synthesis, changed-source refusal and KJV route block.
- Browser JavaScript and Bash launcher syntax checks passed.
- Chrome showed real audio playing, completed cached playback with 2/2 hits,
  and successfully transitioned through pause, resume and stop on a longer
  cached request. These observations do not certify pronunciation quality.
- The One player, view and audio coordinator passed Swift 6 simulator-SDK
  typechecking; Info.plist validation passed. A full app build, physical-device
  playback and TestFlight distribution were not performed in this work pass.

Raw timings and model/runtime identity are in `benchmark.json`; the longer
stream's arrival trace is in `long-reading-timing.json`. All audio remains
unreviewed and requires the existing editorial checks before publication.
The broad legacy Choir suite was not certified: its system-Python run lacked
MLX/numerical dependencies. The eleven focused tests above all passed.

## December 3: required capture, stage profiling and real local playback pipeline

A bounded original-prose test exercised the actual saved Evan model through the
HTTP worker with a dedicated SSD cache/hot cache/outbox, required library capture,
and 32-event lookahead. No Bible or history repair take was generated. Decoder
profiling was **enabled** (`CHOIR_EVAN_PROFILE_DECODER=1`) in both runs; this adds
an explicit decoder synchronization and is diagnostic, not a claim about an
unprofiled production deployment. The existing word indexer was temporarily
suspended to avoid competing GPU work and resumed afterward.

The first startup attempt exposed an installed MLX Audio 0.6.1 incompatibility:
its post-load hook compiled the entire decoder module into a callable without
`streaming_step` or `reset_streaming_state`, although its streaming generator
requires those methods. The Evan loader now uses the same installed config,
weight sanitization, configured quantization and strict-loading primitives, then
runs the unchanged hook with a function-local MLX view that retains the original
weighted stateful decoder module. No global MLX monkeypatch, installed dependency
edit, voice replacement or precision conversion is involved. Unknown model types
or missing stateful APIs fail explicitly. The corrected worker completed real
streaming, including restoration of the diagnostic wrapper across passages.

| Interval | Request | First PCM at client | Audio | Server completion | Cache hits |
| --- | --- | ---: | ---: | ---: | ---: |
| 0.64 s | Fresh two-sentence prose | 0.944 s | 8.24 s | 5.154 s | 0/2 |
| 0.64 s | Exact replay | 0.00129 s | 8.24 s | 0.00155 s | 2/2 |
| 0.64 s | Different warm sentence | 0.377 s | 4.40 s | 2.121 s | 0/1 |
| 1.28 s | Fresh two-sentence prose | 0.778 s | 8.24 s | 4.353 s | 0/2 |
| 1.28 s | Exact replay | 0.00187 s | 8.24 s | 0.00189 s | 2/2 |
| 1.28 s | Different warm sentence | 0.691 s | 4.56 s | 2.173 s | 0/1 |

The first cache/library lookup cost 0.613 s in the 0.64 run and 0.103 s in the
1.28 run. Do not attribute this difference to model acceleration. Warm-sentence
server real-time factors were 0.482 and 0.477 respectively, while the larger
interval delayed first PCM. Keep 0.64 as the default: this small diagnostic pair
does not establish a meaningful sustained-throughput benefit for 1.28. Different
intervals have different cache profiles/seeds and produced different takes, so
this is a latency/throughput observation, not an identical-waveform A/B test.

For the warm 0.64 sentence, measured compute was 2.111 s: 1.731 s in generation
outside the decoder, 0.379 s in the decoder, 0.00083 s in PCM conversion and
0.00034 s in wrapper cleanup. Durable cache write and library spool took 0.00124
and 0.00201 s. Consumer suspension and client backpressure were recorded
separately, not counted as slower model inference. The dominant measured compute
stage is token generation, not PCM conversion or durable SSD capture.

Normal completion now skips our redundant second allocator clear only when
runtime source inspection proves the installed base generator already ends with
`mx.clear_cache()`. Cancellation/error and unknown implementations retain
cleanup. The inspected upstream source SHA-256 was
`cf264ff51fa16c232cca5ded3ce052af6f4f1137d1371b86ba9f4e2a1a526f0a`.
No numerical speedup is attributed to this small cleanup correction alone.

Readiness took 43.17 s and 40.24 s, including 30.08 s and 33.61 s of reported
model loading. Cached replay hashes matched in both runs. All six completed
passages were durably captured and delivered to library incoming; an explicit
outbox-only drain completed the final pending delivery after the second test.
Final outbox status: six retained delivered takes, zero pending, no archive or
storage error. Indexing is a separate watcher, so delivery is not a claim that
all six takes have finished word alignment. Both owned test servers were stopped
and the original indexer resumed.

Private raw receipts, WAVs, startup-failure evidence and final outbox receipt are
under `Evan-Audio-Library/control/choir-speed-20261203/`. These are localhost,
single-worker tests. First PCM is not first audible speech on an iPhone, and
neither timing nor checksum agreement constitutes acoustic/editorial approval.

Final validation: all 164 Python tests passed using the existing voice virtual
environment, including all 54 Evan-focused tests. The system/isolated Python
runs lacked optional legacy verification dependencies; the complete environment
run resolved those import-only failures. `git diff --check` passed.
