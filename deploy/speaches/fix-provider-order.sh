#!/bin/sh
# Two patches to speaches 0.1.0 (ghcr.io/speaches-ai/speaches:latest-cuda), applied inside
# the container named speaches. Run on the GPU server (gpubox in the examples); re-run after the container
# is re-created or the image updated (a newer speaches may need neither — the script
# then reports "nothing to patch"). Originals are kept as *.orig.
#
# 1. CUDA first, for Kokoro and Piper. speaches loads them with
#    providers=list(available_providers) — a Python set, whose order changes with every
#    process (string hashing is randomised); onnxruntime uses the first provider, so each
#    start is a coin toss: CUDA (Kokoro ~0.2 s a sentence, Piper ~0.15 s) or the CPU
#    (~0.8 s and ~0.4 s), with no error logged (docs/LATENCY.md).
# 2. Piper voices unload after 30 minutes unused. speaches gives TTS voices Whisper's
#    TTL (-1 = never, which Whisper needs); with Piper on the GPU, every voice ever tried
#    stays there (~0.5 GB each) until Whisper has no room and every transcription fails
#    with HTTP 500. Kokoro (one model) stays loaded.
set -e
docker exec speaches sh -c '
set -e
cd /home/ubuntu/speaches/src/speaches
for f in executors/kokoro/model_manager.py executors/piper/model_manager.py; do
  [ -f "$f" ] || { echo "$f: not found (another speaches version?) — nothing to patch"; continue; }
  if grep -q "providers=list(available_providers))" "$f"; then
    [ -f "$f.orig" ] || cp -p "$f" "$f.orig"
    sed -i "s/providers=list(available_providers))/providers=sorted(available_providers, key=lambda p: p != \"CUDAExecutionProvider\"))  # CUDA first: a set has no order (Mowca)/" "$f"
    python -m py_compile "$f" && echo "$f: CUDA first"
  else
    echo "$f: provider order — nothing to patch"
  fi
done
f=dependencies.py
if grep -q "PiperModelManager(config.whisper.ttl)" "$f"; then
  [ -f "$f.orig" ] || cp -p "$f" "$f.orig"
  sed -i "s/PiperModelManager(config.whisper.ttl)/PiperModelManager(1800)  # voices unload after 30 min unused (Mowca)/" "$f"
  python -m py_compile "$f" && echo "$f: Piper voices unload after 30 min"
else
  echo "$f: Piper TTL — nothing to patch"
fi'
docker restart speaches
