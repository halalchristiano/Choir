# Evan native CPU experiment

## November 30: retained decoder state and shared caching

The current probe uses `patch_stateful.py`: it keeps all eight pre-transformer
K/V histories, processes each new codec frame once, and retains projected
latents for a 12-frame convolution warmup. A new utterance resets the state;
noncontiguous windows and sequences beyond 4096 frames fail explicitly. This
path is for saved-embedding synthesis, not ICL/reference-prefix delivery.

The old 48-frame window was not a sufficient fidelity reference for the longer
Evan sample. Against a full-utterance decode of **identical speech codes**, its
waveform SNR was 15.54 dB. Retained state achieved 67.84 dB and peak error .00112.
The 40 dB / .02 quality gate was not relaxed. The first comparison against the
old streaming window correctly stopped; the independent full-context reference
then identified the old window's lost history as the source of the discrepancy.
This is native-decoder fidelity validation, not a human listening approval or
proof of parity with every original Python decoder operation.

Two paired repeats with 25-frame chunks reduced median long-passage RTF from
1.455 to 1.075 (1.35x throughput). First PCM was around 1.7 seconds. Timings
exclude model loading, cache upload and network/client playback. All complete
takes were persisted and retrieved through the shared cache; see
[SHARED_CACHE.md](SHARED_CACHE.md). Native inference benchmarks deliberately
measure uncached generation, while the normal worker reuses cache hits.

The final 50-frame paired run generated 10.296875 seconds of audio in 9.828–10.020
seconds, with first PCM at 3.454–3.690 seconds. Median RTF fell from 1.331 to
0.964 (1.381x throughput, 27.6% less generation time). Both repeats passed the
unchanged full-reference gate: 69.29 dB SNR, .000814 peak error, identical speech
codes. Fresh shared-cache reads for this take took .290–.334 seconds. The receipt
is `stateful-full-reference50-2026-11-30.json`; 50 frames is the probe default
for throughput, while 25 frames provides earlier first audio.

These are two repeats of one short original passage on an isolated 8-vCPU
Railway service, not a sustained/concurrent production capacity test. The test
service was stopped afterward. The native worker is not yet connected to the
iPhone app or its account gateway; no TestFlight build was made. All samples
remain unreviewed. Shared caching increases reuse, not voice-model training.

`compare_reference.py` runs full-utterance, legacy-window and retained-state
variants, verifies speech-code hashes, compares waveforms and repeats twice.
Each subprocess is bounded to 120 seconds and the outer run to 30 minutes.
It requires `EVAN_SHARED_CACHE_URL` and `EVAN_SHARED_CACHE_TOKEN` before generating
anything. The Dockerfile now defaults to this caching probe; the older `run.py`
is retained only to reproduce historical results.

OpenBLAS variants were measured and rejected: both passed waveform checks but
were slower. Their optional patches and receipts remain for reproducibility.
The retained-state path uses the original portable CPU backend.

`reuse_stateful.py` pins and hashes the exact source used inside the verified
private model image. The fresh Docker build path applies the same patches, but
this pass's live tests reused that image rather than re-exporting the model.

## Earlier baseline work

Uses [predict-woo/qwen3-tts.cpp](https://github.com/predict-woo/qwen3-tts.cpp)
at immutable commit `134251fbf573036f4aebb0a2283a4fbfe7c31633`, including its pinned
GGML submodule. The upstream MIT license remains in the private build image.
This does not replace Evan with a stock voice: it exports the pinned MLX base,
merges the saved LoRA adapter, and supplies the saved speaker embedding directly.

Prepare outside the public repository:

```
python3 deploy/railway-evan-ggml/prepare.py --voice-root /path/to/Choir-Voice-2026-10-24 --output /private/path/evan-native-probe
```

Upload this directory with Railway CLI `up --path-as-root` and explicit isolated
project/environment/service IDs. Use 8 vCPU/8 GiB maximum and restart NEVER. No
public domain, database or production secret is used. Private voice/model files
are in the private build image only. Never publish that image or commit them.

The build validates adapter and speaker hashes, checks LoRA merge error, exports
Q8_0 transformer weights (per-matrix relative error under 2%) and F16 codec
weights, and records hashes. Native startup compares final prefill hidden states
and logits to an MLX float32 reference. It refuses speech if cosine is <= .99 or
relative L2 error >= .15. These are numerical compatibility screens, not proof
of pronunciation, speaker identity or perceptual quality.

The narrow upstream patch adds a streaming callback to saved-embedding synthesis.
The benchmark generates two original-prose samples, logs first PCM and total
latency, and verifies finite non-silent output. Samples are exported through
private benchmark logs for local review. Runtime is bounded to 30 minutes;
build/export time is additional. `EVAN_NATIVE_THREADS` defaults to 4. No cache
speed or HTTP/phone playback is claimed by this native benchmark.

Sampling is not identical to the earlier Python runs: native temperature .7,
top-k 50, top-p 1.0, maximum 180 frames and a fixed native RNG seed. Upstream currently does
not apply top-p. The streaming codec also differs from the Python incremental
codec. Separate cache identities and listening review are required before any
production use. Exported artifacts and numerical/sample results must be reviewed
before treating this as a production engine.

The thread-sweep patch also applies the requested CPU thread count to both
transformer and decoder backends (the upstream pipeline parsed it but did not
apply it), and fixes the benchmark RNG seed to 20261129. The runner compares
1/2/4/8 threads and exports the best measured samples. The upstream license is
preserved in `LICENSE.upstream`. No thread-sweep result should be inferred from
the earlier initial native run, whose requested thread value was not wired.

If registry publication stalls while iterating on this benchmark, `reuse_image.py`
can run inside the already verified private model image. It fetches only three
benchmark files from the immutable Choir commit recorded in the script, verifies their SHA-256 hashes,
restores only the explicitly listed disposable upstream source files, applies
the benchmark patch, and recompiles the small native target. Model artifacts and
reference tensors remain unchanged. Keep the outer 30-minute timeout and NEVER
restart policy. This is a diagnostic shortcut, not a production startup design.
Railway redeploying a specific older deployment preserves that deployment's
startup config; a new configuration deployment is required to apply an override.

Measured on Railway with 8 vCPU / 8 GiB, saved Evan adapter and speaker:

| Configuration | First PCM | Generation seconds / audio second |
| --- | --- | --- |
| Earlier MLX CPU baseline | about 15–16 s | about 17 |
| PyTorch BF16 transformer + convolution | 3.69–3.71 s | 5.80–5.95 |
| Native portable, 8 threads, 8-frame chunks | 0.90–1.58 s | 2.60 weighted |
| Native portable, 8 threads, 25-frame chunks | 1.69–1.78 s | 1.18 weighted |
| Native host-tuned, 8 threads, 25-frame chunks | 2.22–2.34 s | 1.51 weighted |

These are two short original-prose samples, not chapter benchmarks. Engines can
sample different audio even with the same seed. Cross-engine ratios describe
observed throughput, not a controlled identical-waveform speedup. First PCM
excludes model loading, deployment and HTTP/client buffering. The native model
loads once and handles both requests. Audio is still unreviewed.

The longer follow-up (`native-long25-2026-11-29.json`) took 35.32 seconds for
10.30 seconds of audio, with first PCM at 4.90 seconds (RTF 3.43). Its identical
short control produced the same WAV SHA-256 as the earlier 25-frame run but took
10.62 seconds instead of 2.82. This directly demonstrates deployment-to-deployment
timing variability; its cause is not isolated. The best short result above is
not a reliable latency guarantee. Sustained real-time CPU service is not proven.

The final 50-frame / 4-second chunk probe (`native-long50-2026-11-30.json`)
generated the same 10.30-second passage in 12.19 seconds (RTF 1.18), first PCM
3.51 seconds. The short control took 1.98 seconds for 2.30 seconds of audio.
Context remained 48 frames, numerical checks passed, and both WAV hashes were
verified after local retrieval. Chunking changes codec output at boundaries;
this is still unreviewed audio. Different deployment timing prevents attributing
the entire improvement over long25 to chunk size. The isolated benchmark service
was stopped after recording results; this does not enable Evan in the phone app.

Recommended next engineering work: preserve decoder state between chunks to
avoid re-decoding warmup context, then repeat longer multi-request benchmarks
and listening checks before implementing a production streaming endpoint.
The current export/patch harness is reusable, but its fixed seed and diagnostic
startup compilation are benchmark behavior, not production serving policy.

Keep `QWEN3_TTS_STREAM_CONTEXT_FRAMES=48`; reducing this was not tested or used
to improve the numbers. `QWEN3_TTS_STREAM_CHUNK_FRAMES=25` gives 2-second chunks.
`EVAN_NATIVE_THREAD_SWEEP=8` limits a follow-up probe to eight threads.
`EVAN_NATIVE_LONG_TEXT` replaces the second original-prose sample, retaining the
180-frame safety limit. A run hitting that limit fails instead of counting
truncated speech as a successful benchmark.

`EVAN_NATIVE_HOST_TUNE=1` rebuilds GGML on the execution host during the diagnostic
bootstrap. It was slower on the tested AMD EPYC 9655P and is not selected. Never
ship that host-specific binary to an unknown CPU. No production server, app
endpoint, audio-quality approval or concurrent-user capacity is established here.
