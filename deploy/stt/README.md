# Speech to text on macbox: choosing a recogniser for Polish

**Optional and experimental; off by default.** Needed only for `--language pl`. The
example host is macbox (an Apple-silicon Mac, 192.168.1.20); use your own Mac.

Whisper large-v3-turbo on gpubox (speaches) hears English well, and real household
Polish badly ("jedenastu tepa", "jaki joj ovać", "Nie umy."). This server
holds the candidates side by side on macbox's M3 Max (MLX), behind an OpenAI-style
`/v1/audio/transcriptions` on port **8007**, the request's `model` choosing:

| model | |
|---|---|
| `mlx-community/whisper-large-v3-mlx` | Whisper large-v3, the full model turbo is cut down from |
| `mlx-community/whisper-large-v3-turbo` | the same as gpubox's, on the Mac |
| `mlx-community/parakeet-tdt-0.6b-v3` | NVIDIA Parakeet TDT 0.6B v3: 25 European languages, Polish among them (CC-BY-4.0); finds the language itself |

Nothing changes for English. Under `--language pl` only, Mowca can be pointed at one
(`[stt] pl_url`, `pl_model`, or `--stt-pl-url` / `--stt-pl-model`).

## Choosing: the household's own voices

```sh
python -m mowca --language pl --record-in ~/.mowca/heard-pl    # talk; each turn is kept
python -m mowca.sttbench prepare ~/.mowca/heard-pl             # truth.tsv to correct by hand
python -m mowca.sttbench run ~/.mowca/heard-pl                 # every candidate, scored
```

`run` gives each candidate's word error rate against `truth.tsv` (and without numbers:
Whisper writes "21" for "dwudziestego pierwszego"), its median and longest time from the
Pi, and its worst lines. The default recogniser (gpubox) is the baseline.

**A first check** — synthetic Polish (13 clips, Chatterbox and Piper, 119
words), not the real test:

| | WER | without numbers | median | max |
|---|---|---|---|---|
| gpubox turbo (default) | 10.1% | 3.8% | 0.23 s | 0.34 s |
| macbox large-v3 | 11.8% | 4.8% | 0.50 s | 1.02 s |
| macbox turbo | 10.9% | 3.8% | 0.30 s | 0.42 s |
| macbox Parakeet v3 | 10.9% | 4.8% | **0.09 s** | 0.20 s |

On half a second of silence large-v3 "heard" "Dziękuję za uwagę." — Whisper's habit;
Parakeet "Yeah.".

## Install (on the Mac)

```sh
mkdir -p ~/mlx-stt && cd ~/mlx-stt
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python mlx-whisper==0.4.3 parakeet-mlx==0.5.3 \
  fastapi uvicorn python-multipart
.venv/bin/python -c "from huggingface_hub import snapshot_download as s; [s(r) for r in \
  ('mlx-community/whisper-large-v3-mlx', 'mlx-community/whisper-large-v3-turbo', \
   'mlx-community/parakeet-tdt-0.6b-v3')]"
cp <mowca>/deploy/stt/server.py .
cp <mowca>/deploy/stt/com.user.mlx-stt.plist ~/Library/LaunchAgents/   # replace "you" in its paths
launchctl load ~/Library/LaunchAgents/com.user.mlx-stt.plist
curl localhost:8007/health
```

- All three are loaded at start (large-v3 takes ~20 s the first time), on one worker
  thread — MLX arrays don't cross threads. Requests wait their turn.
- ffmpeg (`~/.local/bin`, on the agent's PATH) decodes the audio for both libraries.
- Logs: `~/Library/Logs/mlx-stt.{out,err}.log`, one line a request: model, time, text.
