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
