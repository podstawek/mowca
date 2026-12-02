"""Chatterbox Turbo (MLX, Apple Silicon) behind an OpenAI-style /v1/audio/speech, for
Mowca's [tts.chatterbox] engine — a voice that laughs, sighs and clears its throat when
the text says [laugh], [sigh], [clear throat] (deploy/chatterbox/README.md).

Each voice is a reference clip, voices/<name>.wav (over 5 s), encoded once at start: done
per request it cost ~0.4 s a sentence (macbox M3 Max: 0.6 s for "Okay."
against 0.19 s). The audio is streamed as it is made — raw 16-bit mono PCM at the
model's rate (24 kHz), what Pipecat's OpenAI TTS asks for — or one WAV. One sentence at a
time: MLX runs one generation, the rest wait. The decoder's noise is the same for every
decode (fixed_noise), or each streamed chunk's join thumps, and each join is cross-faded
(crossfaded), or it pops.

    .venv/bin/python server.py --port 8004 --voices voices
"""

from __future__ import annotations

import argparse
import asyncio
import io
import queue
import threading
import time
import wave
from pathlib import Path

import mlx.core as mx
import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response, StreamingResponse
from mlx_audio.tts.utils import load_model
from pydantic import BaseModel

MODEL = "mlx-community/chatterbox-turbo-4bit"
# audio per streamed chunk, nominal: a chunk comes out shorter (0.5 s gave 0.36 s), and
# Pipecat holds the audio until it has 0.5 s (24,000 bytes), so 0.5 waited for a second
# chunk. First audio through Pipecat from the Pi, median: 0.5 → 324 ms,
# 0.7 → 199 ms, 0.9 → 224 ms, 1.2 → 260 ms (Kokoro on the 4090: 182 ms) — --stream-s
STREAM_S = 0.7

# Each streamed chunk decodes the whole sentence again (mlx-audio's stream_generate) and
# keeps what is new. With fresh noise for every decode — the mel's, the vocoder's
# harmonic phases and noise source — the new start doesn't follow the old end: a short
# low thump at a join, up to 0.99 of full scale, ~once every 85 s of speech
# (10 in 853 s, 99% of it below 500 Hz, none decoding whole). As CosyVoice does, a
# draw is a slice of one fixed buffer, so a longer decode starts as the shorter one did:
# 0 in 857 s. Only the decoder (s3gen); the speech tokens are sampled as before.
MEL_FRAMES = 8192           # 50 a second: ~160 s with the voice's prompt
SAMPLES = 1_600_000         # 24 kHz: ~66 s
NOISE: dict = {}

# Even so, each decode is a slightly different waveform throughout, not only near its
# end (20 of the day's sentences: next decode vs earlier, RMS 0.034 at any
# distance back, the speech 0.037): cut from one to the next, the step at a join was 5x
# a normal one, 10x at 38 of 128 — a pop or crackle. So the last FADE of each chunk is
# held back and cross-faded into the next decode's take on it (crossfaded).
FADE = 240                  # 10 ms at 24 kHz

# The clicks left are the model's own: decoded whole, with no joins at all, 13-30 a
# minute in one process, 8-10 in the next (golding and george alike; the
# rate is set per process, not by the voice), at 9-16x the 20 ms around them and now and
# then 27-36x; of 19 in a streamed run, 0-2 were at a join. So each chunk is de-clicked
# as it goes out (declick): a 1 ms burst of the second difference over CLICK_RATIO x
# the 20 ms around it, and over CLICK_FLOOR, is faded into a smoothed copy of itself over
# 4 ms (_BELL) — a small share of the samples.
CLICK_RATIO, CLICK_FLOOR = 4.0, 0.02
DECODES: list = []          # the whole of each decode of the sentence being made

app = FastAPI()
LOCK = threading.Lock()
STATE: dict = {}


class Speech(BaseModel):
    input: str
    model: str = "chatterbox-turbo"
    voice: str = ""
    response_format: str = "pcm"
    speed: float | None = None          # accepted, not used
    instructions: str | None = None     # accepted, not used


def _fixed(kind: str, shape, make):
    """The slice of one buffer that a draw of `shape` takes, along its time axis — the
    last, or the middle of (B, T, 1); a draw with no time axis is one fixed draw."""
    shape = tuple(int(s) for s in shape)
    ax = 1 if len(shape) == 3 and shape[2] == 1 and shape[1] > 1 else len(shape) - 1
    rest = shape[:ax] + shape[ax + 1:]
    cap = MEL_FRAMES if 80 in rest else SAMPLES
    if shape[ax] > cap:
        return make(shape, None)
    key = (kind, ax, rest) if shape[ax] > 1 else (kind, shape)
    if key not in NOISE:
        full = list(shape)
        if shape[ax] > 1:
            full[ax] = cap
        NOISE[key] = make(tuple(full), mx.random.key(len(NOISE) + 1))
        mx.eval(NOISE[key])
    index = [slice(None)] * len(shape)
    index[ax] = slice(0, shape[ax])
    return NOISE[key][tuple(index)]


class _FixedRandom:
    def __getattr__(self, name):
        return getattr(mx.random, name)

    def normal(self, shape=(), dtype=mx.float32, loc=0.0, scale=1.0, key=None, **_):
        draw = _fixed("n", shape, lambda s, k: mx.random.normal(s, dtype=dtype, key=k))
        return draw * scale + loc

    def uniform(self, low=0.0, high=1.0, shape=(), dtype=mx.float32, key=None, **_):
        draw = _fixed("u", shape, lambda s, k: mx.random.uniform(0.0, 1.0, s, dtype=dtype, key=k))
        return draw * (high - low) + low


class _DecoderMX:
    """mlx.core, but its random draws fixed — what the decoder modules see as `mx`."""
    random = _FixedRandom()

    def __getattr__(self, name):
        return getattr(mx, name)


def fixed_noise() -> None:
    from mlx_audio.tts.models.chatterbox_turbo.models.s3gen import flow_matching, hifigan, s3gen
    for module in (flow_matching, hifigan, s3gen):
        module.mx = _DecoderMX()


def keep_decodes() -> None:
    """Each decode's whole waveform into DECODES: mlx-audio passes on only what is new."""
    from mlx_audio.tts.models.chatterbox_turbo.models.s3gen.s3gen import S3Token2Wav
    stream, whole = S3Token2Wav.inference_stream, S3Token2Wav.inference

    def inference_stream(self, *args, prev_audio_samples=0, **kw):
        wav, total = stream(self, *args, prev_audio_samples=0, **kw)
        DECODES.append(np.asarray(wav, dtype=np.float32).reshape(-1))
        return wav[:, prev_audio_samples:], total

    def inference(self, *args, **kw):
        out = whole(self, *args, **kw)
        DECODES.append(np.asarray(out[0], dtype=np.float32).reshape(-1))
        return out
    S3Token2Wav.inference_stream, S3Token2Wav.inference = inference_stream, inference


def declick(x: np.ndarray, lo: int, hi: int, rate: int = 24000) -> int:
    """Clicks whose 1 ms lies in x[lo:hi] mended in place (see CLICK_RATIO); x needs 10 ms
    on either side to judge them. The number mended."""
    ms = rate // 1000
    d2 = np.zeros_like(x)
    d2[1:-1] = x[2:] - 2 * x[1:-1] + x[:-2]
    n = len(d2) // ms
    if n < 25:
        return 0
    e = np.sqrt(np.mean(d2[:n * ms].reshape(n, ms) ** 2, axis=1))
    sq = np.r_[0.0, np.cumsum(e ** 2)]
    mended = 0
    for i in range(max(10, -(-lo // ms) + 1), min(n - 10, -(-hi // ms))):   # not into what went out
        around = (sq[i - 1] - sq[i - 10] + sq[i + 11] - sq[i + 2]) / 18
        if e[i] > CLICK_FLOOR and e[i] ** 2 > CLICK_RATIO ** 2 * around \
                and e[i] >= e[i - 2:i + 3].max():
            a, b = (i - 1) * ms - ms // 2, (i + 2) * ms + ms // 2
            near = x[a - 8:b + 8]
            smooth = np.convolve(near, _SMOOTH, mode="same")[8:-8]
            x[a:b] += _BELL[:b - a] * (smooth - x[a:b])
            mended += 1
    return mended


# a mend: the 4 ms around a click faded into a smoothed copy of itself and back — a
# straight line across it left a corner at each end, a new click
_SMOOTH = np.hanning(19)[1:-1].astype(np.float32)
_SMOOTH /= _SMOOTH.sum()
_BELL = np.hanning(96 + 2)[1:-1].astype(np.float32)


def crossfaded(decodes):
    """The sentence's audio from its successive decodes, each join cross-faded over FADE
    and each chunk de-clicked: `decodes` yields (whole waveform so far, is it the last)."""
    sent, held = 0, np.zeros(0, dtype=np.float32)
    tail = np.zeros(0, dtype=np.float32)           # what went out just before, to judge by
    for wav, last in decodes:
        stop = len(wav) if last else len(wav) - FADE
        if not last and stop <= sent + len(held):
            continue                            # nothing past the fade yet
        out = wav[sent:stop].copy()
        k = min(len(held), len(out))
        if k:
            w = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, k, dtype=np.float32))
            out[:k] = held[:k] * (1 - w) + out[:k] * w
        ahead = wav[stop:stop + FADE]
        seg = np.concatenate([tail, out, ahead])
        for _ in range(2):                      # a mend can leave a smaller one beside it
            declick(seg, len(tail), len(tail) + len(out))
        out = seg[len(tail):len(tail) + len(out)]
        yield out
        sent, held = stop, ahead
        tail = np.concatenate([tail, out])[-FADE:]


def _decodes(model, text: str):
    DECODES.clear()
    for _ in model.generate(text=text, stream=True, streaming_interval=STATE["stream_s"]):
        yield DECODES[-1], False
    if DECODES:
        yield DECODES[-1], True


def _pcm(audio) -> bytes:
    return (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2").tobytes()


def _generate(text: str, voice: str, out: queue.Queue, stop: threading.Event) -> None:
    """The sentence's audio into `out`, then None; stops at the next chunk once `stop`
    is set. The lock is held here, never across a yield to the client: a stream the
    client left (Pipecat on an interruption) wasn't closed by Starlette and kept the lock,
    and every sentence after it waited for ever — silence."""
    model = STATE["model"]
    with LOCK:
        started = time.perf_counter()
        first, total, ended = None, 0, "done"
        try:
            model._conds = STATE["voices"][voice]
            for audio in crossfaded(_decodes(model, text)):
                if stop.is_set():
                    ended = "client gone"
                    break
                data = _pcm(audio)
                if first is None:
                    first = time.perf_counter() - started
                total += len(data) // 2
                out.put(data)
        except Exception as e:  # to the client, and the lock let go
            ended = f"failed: {e!r}"
            out.put(e)
        finally:
            out.put(None)
        took = time.perf_counter() - started
        print(f"tts: {voice} {total / model.sample_rate:.2f} s of audio in {took:.2f} s, "
              f"first chunk {first or 0:.2f} s, {ended} — {text[:60]!r}", flush=True)


def _chunks(text: str, voice: str):
    """The sentence's audio as it is made, by a thread of its own."""
    out: queue.Queue = queue.Queue()
    stop = threading.Event()
    threading.Thread(target=_generate, args=(text, voice, out, stop), daemon=True).start()
    try:
        while (data := out.get()) is not None:
            if isinstance(data, Exception):
                raise data
            yield data
    finally:
        stop.set()


async def _streamed(text: str, voice: str):
    """_chunks for a streamed response: async, so that Starlette cancels it when the
    client goes, and the sentence stops at its next chunk — a dropped stream left alone
    made the next sentence wait for it to finish (1.7 s for a 5 s one)."""
    out: queue.Queue = queue.Queue()
    stop = threading.Event()
    threading.Thread(target=_generate, args=(text, voice, out, stop), daemon=True).start()
    try:
        while (data := await asyncio.to_thread(out.get)) is not None:
            if isinstance(data, Exception):
                raise data
            yield data
    finally:
        stop.set()


@app.get("/health")
def health() -> dict:
    return {"ok": "model" in STATE, "voices": sorted(STATE.get("voices", {})),
            "stream_s": STATE.get("stream_s")}


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": "chatterbox-turbo", "object": "model",
                                        "owned_by": "resemble-ai",
                                        "voices": sorted(STATE["voices"])}]}


@app.post("/v1/audio/speech")
def speech(req: Speech):
    voice = req.voice or STATE["default"]
    if voice not in STATE["voices"]:
        raise HTTPException(404, f"no voice {voice!r}; have {sorted(STATE['voices'])}")
    rate = STATE["model"].sample_rate
    if not any(c.isalnum() for c in req.input):     # "", "—", a sound Mowca dropped: no
        return Response(b"", media_type="audio/pcm",  # audio, no error (an error frame
                        headers={"X-Sample-Rate": str(rate)})   # in Pipecat)
    if req.response_format == "pcm":
        return StreamingResponse(_streamed(req.input, voice), media_type="audio/pcm",
                                 headers={"X-Sample-Rate": str(rate)})
    if req.response_format == "wav":
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"".join(_chunks(req.input, voice)))
        return Response(buf.getvalue(), media_type="audio/wav")
    raise HTTPException(400, "response_format: pcm or wav")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8004)
    ap.add_argument("--voices", type=Path, default=Path(__file__).with_name("voices"))
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--stream-s", type=float, default=STREAM_S)
    args = ap.parse_args()
    started = time.perf_counter()
    model = load_model(args.model)
    fixed_noise()
    keep_decodes()
    voices = {}
    for clip in sorted(args.voices.glob("*.wav")):
        model.prepare_conditionals(str(clip))
        voices[clip.stem] = model._conds
    if not voices:
        raise SystemExit(f"no voices: put a reference clip (over 5 s) in {args.voices}/<name>.wav")
    STATE.update(model=model, voices=voices, default=next(iter(voices)), stream_s=args.stream_s)
    for _ in _chunks("Warming up.", STATE["default"]):
        pass
    print(f"chatterbox: {args.model}, voices {', '.join(voices)}, ready in "
          f"{time.perf_counter() - started:.1f} s on :{args.port}", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
