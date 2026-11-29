FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libsndfile1 libportaudio2 libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir 'mlx[cpu]==0.32.4' mlx-audio==0.6.1 numpy==2.5.4 scipy==1.18.1 transformers==5.20.2 tokenizers==0.23.3 soundfile==0.14.0
ENV TOKENIZERS_PARALLELISM=false PYTHONUNBUFFERED=1 OMP_NUM_THREADS=8 OPENBLAS_NUM_THREADS=8
# Private build context only: saved voice files are never committed to Git.
COPY voice/ /voice/
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('mlx-community/Qwen3-TTS-12Hz-0.6B-Base-8bit',revision='50f45ef0047cde7e84c2ef04326acb8ada2436a7',local_dir='/voice/model',allow_patterns=['*.json','*.safetensors','*.txt','*.model'])"
RUN pip install --no-cache-dir torch==2.9.1 --index-url https://download.pytorch.org/whl/cpu
COPY Scripts/ /app/
ENV HF_HUB_OFFLINE=1
CMD ["timeout", "--signal=TERM", "--kill-after=10s", "1800", "python", "-u", "benchmark_evan_cpu.py"]
