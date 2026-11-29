# Evan native CPU experiment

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
top-k 50, top-p 1.0, maximum 180 frames and upstream RNG. Upstream currently does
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
benchmark files from pinned Choir commit `fa571b2`, verifies their SHA-256 hashes,
restores only the explicitly listed disposable upstream source files, applies
the benchmark patch, and recompiles the small native target. Model artifacts and
reference tensors remain unchanged. Keep the outer 30-minute timeout and NEVER
restart policy. This is a diagnostic shortcut, not a production startup design.
Railway redeploying a specific older deployment preserves that deployment's
startup config; a new configuration deployment is required to apply an override.
