FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libsndfile1 libportaudio2 libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir 'mlx[cpu]==0.32.4' mlx-audio==0.6.1 numpy==2.5.4 scipy==1.18.1 transformers==5.20.2 tokenizers==0.23.3 soundfile==0.14.0
ENV TOKENIZERS_PARALLELISM=false PYTHONUNBUFFERED=1 OMP_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8
# Private build context only: saved voice files are never committed to Git.
COPY voice/ /voice/
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit',revision='50f45ef0047cde7e84c2ef04326acb8ada2436a7',local_dir='/voice/model',allow_patterns=['*.json','*.safetensors','*.txt','*.model'])"
RUN pip install --no-cache-dir torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu
RUN apt-get update && apt-get install -y --no-install-recommends git cmake build-essential && rm -rf /var/lib/apt/lists/*
RUN git clone https://github.com/predict-woo/qwen3-tts.cpp.git /engine && cd /engine && git checkout 134251fbf573036f4aebb0a2283a4fbfe7c31633 && git submodule update --init --recursive
RUN pip install --no-cache-dir gguf==0.19.0
COPY native/ /native/
RUN python /native/patch_engine.py
RUN python /native/patch_stateful.py
RUN cmake -S /engine/ggml -B /engine/ggml/build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_METAL=OFF -DGGML_CUDA=OFF && cmake --build /engine/ggml/build -j4
RUN cmake -S /engine -B /engine/build -DCMAKE_BUILD_TYPE=Release -DQWEN3_TTS_COREML=OFF && cmake --build /engine/build --target evan-native-benchmark -j4
COPY Scripts/ /app/
ENV HF_HUB_OFFLINE=1 MLX_DISABLE_COMPILE=1 QWEN3_TTS_BACKEND=cpu QWEN3_TTS_STREAM_CHUNK_FRAMES=50 PYTHONPATH=/app
ENV EVAN_NATIVE_LONG_TEXT="The morning light filled the quiet room. We opened the book and began to read together, taking our time with every sentence. Outside, the rain had stopped and the garden was still."
RUN python -u /app/export_evan_gguf.py
CMD ["timeout", "--signal=TERM", "--kill-after=10s", "1800", "python", "-u", "/native/compare_reference.py"]
