"""Chatterbox Multilingual (MLX, Apple Silicon) behind an OpenAI-style /v1/audio/speech,
for Mowca's [tts.chatterbox_multilingual] engine: Polish (and 22 other languages) in a
cloned voice — Mowca's own, george, by default (deploy/chatterbox/README.md).

Beside Chatterbox Turbo (server.py, :8004), never instead of it: its own process, port
(:8005), launch agent and voices folder. The voice names the language: "pl:george" is
voices_multilingual/george.wav speaking Polish ("george" alone: --language).

The model makes a sentence whole — mlx-audio's Chatterbox has no streaming — so the
first audio waits for all of it: 0.9-1.6 s on macbox's M3 Max for 2-6 s of Polish
(4-bit). With --clauses, a long sentence is made a clause at a time (at a
comma, semicolon, colon or dash) and each is sent as soon as it is made: the first audio
waits for the first clause only. Each piece is de-clicked as Turbo's are (server.declick).

    .venv/bin/python server_multilingual.py --port 8005 --voices voices_multilingual
"""

from __future__ import annotations

import argparse
import asyncio
import io
import queue
import re
import threading
import time
import wave
from pathlib import Path

import mlx.core as mx
import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from mlx_audio.tts.models.chatterbox.chatterbox import SUPPORTED_LANGUAGES
from mlx_audio.tts.utils import load_model
from pydantic import BaseModel
from server import declick

MODEL = "mlx-community/chatterbox-4bit"   # v2, 4-bit: faster and cleaner than v3 in Polish
LANGUAGE = "pl"
CLAUSE_MIN = 24                           # characters: a shorter piece joins the next
GAP_S = 0.12                              # silence between clauses, as a comma's pause

app = FastAPI()
STATE: dict = {}
# Every MLX call on one thread, which loads the model too: arrays made on one thread and
# used on another failed, "There is no Stream(gpu, 0) in current thread".
# One sentence at a time, as MLX runs one generation.
JOBS: queue.Queue = queue.Queue()


class Speech(BaseModel):
    input: str
    model: str = "chatterbox-multilingual"
    voice: str = ""
    response_format: str = "pcm"
    speed: float | None = None          # accepted, not used
    instructions: str | None = None     # accepted, not used


def clauses(text: str, split: bool) -> list[str]:
    """The pieces made one at a time: the sentence, or its clauses of CLAUSE_MIN or
    more characters."""
    if not split:
        return [text]
    parts = [p.strip() for p in re.split(r"(?<=[,;:])\s+|\s+[—–-]\s+", text) if p.strip()]
    out: list[str] = []
    for p in parts:
        if out and len(out[-1]) < CLAUSE_MIN:
            out[-1] = f"{out[-1]} {p}"
        else:
            out.append(p)
    if len(out) > 1 and len(out[-1]) < CLAUSE_MIN:
        out[-2:] = [f"{out[-2]} {out[-1]}"]
    return out


def _pcm(audio) -> bytes:
    return (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2").tobytes()


def _voice(name: str) -> tuple[str, str]:
    lang, _, voice = name.rpartition(":")
    return voice or STATE["default"], lang or STATE["language"]


def _worker(args, ready: threading.Event) -> None:
    started = time.perf_counter()
    model = load_model(args.model)
    voices = {clip.stem: model.prepare_conditionals(str(clip), model.sample_rate)
              for clip in sorted(args.voices.glob("*.wav"))}
    STATE.update(model=model, model_id=args.model, voices=voices,
                 default="george" if "george" in voices else next(iter(voices), ""),
                 language=args.language, split=args.clauses)
    if voices:
        _generate("Rozgrzewka.", STATE["default"], args.language, queue.Queue(),
                  threading.Event())
    STATE["ready_s"] = time.perf_counter() - started
    ready.set()
    while True:
        _generate(*JOBS.get())


def _generate(text: str, voice: str, lang: str, out: queue.Queue, stop: threading.Event) -> None:
    model, rate = STATE["model"], STATE["model"].sample_rate
    started = time.perf_counter()
    first, total, ended = None, 0, "done"
    try:
        pieces = clauses(text, STATE["split"])
        for n, piece in enumerate(pieces):
            if stop.is_set():
                ended = "client gone"
                break
            audio = np.concatenate([np.asarray(r.audio, dtype=np.float32).reshape(-1)
                                    for r in model.generate(text=piece,
                                                            conds=STATE["voices"][voice],
                                                            lang_code=lang)])
            for _ in range(2):
                declick(audio, 0, len(audio), rate)
            if n < len(pieces) - 1:
                audio = np.concatenate([audio, np.zeros(int(GAP_S * rate), np.float32)])
            data = _pcm(audio)
            if first is None:
                first = time.perf_counter() - started
            total += len(data) // 2
            out.put(data)
    except Exception as e:  # to the client; the worker goes on
        ended = f"failed: {e!r}"
        out.put(e)
    finally:
        out.put(None)
        mx.clear_cache()
    took = time.perf_counter() - started
    print(f"tts: {lang}:{voice} {total / rate:.2f} s of audio in {took:.2f} s, first "
          f"piece {first or 0:.2f} s, {ended} — {text[:60]!r}", flush=True)


def _start(text: str, voice: str, lang: str) -> tuple[queue.Queue, threading.Event]:
    out: queue.Queue = queue.Queue()
    stop = threading.Event()
    JOBS.put((text, voice, lang, out, stop))
    return out, stop


async def _streamed(text: str, voice: str, lang: str):
    out, stop = _start(text, voice, lang)
    try:
        while (data := await asyncio.to_thread(out.get)) is not None:
            if isinstance(data, Exception):
                raise data
            yield data
    finally:
        stop.set()


@app.get("/health")
def health() -> dict:
    return {"ok": "model" in STATE, "model": STATE.get("model_id"),
            "voices": sorted(STATE.get("voices", {})), "language": STATE.get("language"),
            "clauses": STATE.get("split")}


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": "chatterbox-multilingual", "object": "model",
                                        "owned_by": "resemble-ai",
                                        "voices": sorted(STATE["voices"]),
                                        "languages": sorted(SUPPORTED_LANGUAGES)}]}


@app.post("/v1/audio/speech")
def speech(req: Speech):
    voice, lang = _voice(req.voice)
    if voice not in STATE["voices"]:
        raise HTTPException(404, f"no voice {voice!r}; have {sorted(STATE['voices'])}")
    if lang not in SUPPORTED_LANGUAGES:
        raise HTTPException(400, f"no language {lang!r}; have {sorted(SUPPORTED_LANGUAGES)}")
    rate = STATE["model"].sample_rate
    if not any(c.isalnum() for c in req.input):
        return Response(b"", media_type="audio/pcm", headers={"X-Sample-Rate": str(rate)})
    if req.response_format == "pcm":
        return StreamingResponse(_streamed(req.input, voice, lang), media_type="audio/pcm",
                                 headers={"X-Sample-Rate": str(rate)})
    if req.response_format == "wav":
        out, _ = _start(req.input, voice, lang)
        chunks = []
        while (data := out.get()) is not None:
            if isinstance(data, Exception):
                raise HTTPException(500, repr(data))
            chunks.append(data)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"".join(chunks))
        return Response(buf.getvalue(), media_type="audio/wav")
    raise HTTPException(400, "response_format: pcm or wav")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8005)
    ap.add_argument("--voices", type=Path,
                    default=Path(__file__).with_name("voices_multilingual"))
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--language", default=LANGUAGE, help="when the voice names none")
    ap.add_argument("--clauses", action="store_true",
                    help="make a long sentence a clause at a time: earlier first audio")
    args = ap.parse_args()
    if not any(args.voices.glob("*.wav")):
        raise SystemExit(f"no voices: put a reference clip (over 5 s) in {args.voices}/<name>.wav")
    ready = threading.Event()
    threading.Thread(target=_worker, args=(args, ready), daemon=True).start()
    ready.wait()
    print(f"chatterbox multilingual: {args.model}, voices {', '.join(STATE['voices'])}, "
          f"{args.language} by default, clauses {'on' if args.clauses else 'off'}, ready in "
          f"{STATE['ready_s']:.1f} s on :{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
