"""Speech to text on macbox's M3 Max (MLX), behind an OpenAI-style
/v1/audio/transcriptions — the candidates for Polish, side by side (deploy/stt/README.md):
Whisper large-v3 and large-v3-turbo (mlx-whisper) and NVIDIA's Parakeet TDT 0.6B v3
(parakeet-mlx), the request's `model` choosing. Mowca's OpenAI STT can point at it
(`--language pl` with [stt.pl], or `python -m mowca.sttbench`).

Every MLX call on one worker thread, which loads the models too: MLX arrays made on one
thread and used on another fail ("There is no Stream(gpu, 0) in current thread",
the voices' server). A model is loaded on its first request and kept.

    .venv/bin/python server.py --port 8007 --warm mlx-community/whisper-large-v3-mlx
"""

from __future__ import annotations

import argparse
import queue
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile

PARAKEET = "parakeet"          # a model id with this in it is Parakeet's, else Whisper's

app = FastAPI()
JOBS: queue.Queue = queue.Queue()
LOADED: dict = {}


def _transcribe(model: str, path: str, language: str | None, prompt: str | None) -> str:
    if PARAKEET in model.lower():
        if model not in LOADED:
            from parakeet_mlx import from_pretrained
            LOADED[model] = from_pretrained(model)
        return LOADED[model].transcribe(path).text          # finds the language itself
    import mlx_whisper
    LOADED.setdefault(model, True)
    out = mlx_whisper.transcribe(path, path_or_hf_repo=model, language=language or None,
                                 initial_prompt=prompt or None, temperature=0.0,
                                 condition_on_previous_text=False)
    return out["text"]


def _worker() -> None:
    while True:
        model, path, language, prompt, reply = JOBS.get()
        started = time.perf_counter()
        try:
            text = _transcribe(model, path, language, prompt).strip()
            reply.put(text)
            print(f"stt: {model} {time.perf_counter() - started:.2f} s, {language or 'auto'}"
                  f" — {text[:60]!r}", flush=True)
        except Exception as e:  # to the client; the worker goes on
            reply.put(e)
            print(f"stt: {model} failed — {e!r}", flush=True)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "loaded": sorted(LOADED)}


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": m, "object": "model"} for m in sorted(LOADED)]}


@app.post("/v1/audio/transcriptions")
def transcriptions(file: UploadFile = File(...), model: str = Form(...),
                   language: str | None = Form(None), prompt: str | None = Form(None),
                   response_format: str = Form("json"), temperature: float | None = Form(None)):
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
        f.write(file.file.read())
        path = f.name
    reply: queue.Queue = queue.Queue()
    JOBS.put((model, path, language, prompt, reply))
    try:
        got = reply.get(timeout=120)
    finally:
        Path(path).unlink(missing_ok=True)
    if isinstance(got, Exception):
        raise HTTPException(500, repr(got))
    return got if response_format == "text" else {"text": got}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8007)
    ap.add_argument("--warm", nargs="*", default=[], help="models to load at start")
    args = ap.parse_args()
    threading.Thread(target=_worker, daemon=True).start()
    import wave
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        with wave.open(f, "wb") as w:            # half a second of silence
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0" * 8000)
        silence = f.name
    for model in args.warm:
        reply: queue.Queue = queue.Queue()
        JOBS.put((model, silence, "pl", None, reply))
        reply.get()
    Path(silence).unlink(missing_ok=True)
    print(f"stt: ready on :{args.port}, loaded {', '.join(LOADED) or 'nothing yet'}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
