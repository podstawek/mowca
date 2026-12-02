# Languages, voices and TTS models

How to experiment with what Mowca hears and how it sounds — all of it from
`config.toml` or the command line, no code changes. The code side is
`src/mowca/speech.py`.

English is the default and the main language. Polish (`--language pl`) is optional and
experimental; the Irish and Japanese features below are optional too. All are off by
default.

## Quick start: command-line switches

`config.toml` sets the default (the sample: English, Kokoro `bm_george`; the example
setup: Chatterbox Turbo, `emma`); flags override it
for one run. Every voice-loop config key has a flag (`python -m mowca -h`); the
speech-related ones are:

```bash
python -m mowca --list-models                          # what can I pass to --tts / --voice?
python -m mowca --list-models all --language pl        # …including downloadable Polish voices
python -m mowca                                        # the config's default
python -m mowca --language pl                          # Polish everywhere (gosia: Kokoro has no Polish)
python -m mowca --tts piper-pl_PL-gosia-medium --language pl   # name the model explicitly
python -m mowca --tts piper-pl_PL-darkman-medium --language pl # a model with no config table
python -m mowca --auto-language en,pl                  # detect per utterance: Kokoro en, Piper pl
python -m mowca --auto-language                        # detect within [stt] languages
python -m mowca --voice bf_emma                        # another voice, same engine
```

| Flag | Overrides |
|---|---|
| `--language CODE` | `[stt] auto_language = false`, `[stt] language = CODE` |
| `--auto-language [CODES]` | `[stt] auto_language = true`, and `[stt] languages` if CODES (comma-separated, first = fallback) is given. Not combinable with `--language`. |
| `--tts ENGINE\|MODEL` | `[tts] engine`. A `[tts.<engine>]` table name (`kokoro`, `piper`), or a model id, full (`speaches-ai/piper-pl_PL-gosia-medium`) or short (`piper-pl_PL-gosia-medium`). A model with no table of its own is looked up on speaches, which reports its voices and sample rate; it must be installed there (the error lists what is). |
| `--voice [LANG=]NAME` | A voice on the preferred engine: `NAME` for the fixed language (or the first one when auto-detecting), `LANG=NAME` for any language; repeatable. |
| `--tts-sample-rate HZ` | The preferred engine's `sample_rate`. |
| `--tts-url URL` | `[tts] base_url`, and the preferred engine's own `base_url`. |
| `--list-models [installed\|all]` | Print the STT and TTS models installed on speaches and the model llama-server is serving, then exit. TTS rows show the sample rate, voices per language, and the `[tts.<engine>]` table using each model (`*` = the preferred one); config tables whose model is not installed are flagged. `all` adds the TTS models speaches can download. `--language CODE` filters every section to one language. |

Startup logs what the run resolved to, one line per TTS engine in use:

```
speech: auto_language on ['en', 'pl']
speech: tts 'kokoro' = speaches-ai/Kokoro-82M-v1.0-ONNX-fp16 {'en': 'bm_george'} @ 24000 Hz
speech: tts 'piper' = speaches-ai/piper-pl_PL-gosia-medium {'pl': 'gosia'} @ 22050 Hz
```

## How it is wired

Four config keys decide everything:

| Key | What it does |
|---|---|
| `[stt] auto_language` | `false` (default): one fixed language in every stage. `true`: Whisper detects each utterance's language and the rest of the pipeline follows it. |
| `[stt] language` | The fixed language while `auto_language = false` — `"en"` unless set. `"pl"` makes the whole box Polish. |
| `[stt] languages` | Allow-list for detection, e.g. `["en", "fr"]`. The **first entry is the fallback**. Ignored while `auto_language = false`. |
| `[tts] engine` | The **preferred** `[tts.<engine>]` table — the switch for comparing TTS models. |

Each `[tts.<engine>]` table names a `model`, a `voices` map from language to
voice, and — for any engine that is not 24 kHz — its native `sample_rate`.

**Each language gets a voice from the preferred engine if it has one, else
from the next table that does.** So with `engine = "kokoro"`, English is
Kokoro's `bm_george` while Polish — which Kokoro lacks — is Piper's `gosia`.
Mowca refuses to start if no table has a voice for a language in use, rather
than failing on the first turn in that language.

### What happens per turn

**`auto_language = false`** — STT is sent the fixed `language` (e.g. `"en"`),
the LLM's system prompt ends with "Reply in English.", TTS speaks `voices.en`.
One STT request, nothing to detect.

**`auto_language = true`** —

1. STT is sent *no* language, and asks for `verbose_json`, which carries the
   language Whisper detected.
2. If that language is in `[stt] languages`, it is used. If not — typically
   Whisper mis-hearing a short phrase such as "OK" or "yes" as Norwegian or
   Welsh — its transcript is useless, so the same audio is **transcribed again**
   as the first allowed language. That is a second STT request, and the log
   says so: `heard 'nn', not in ['en', 'fr'] — transcribing again as 'en'`.
3. When the language differs from the previous turn, `LanguageRouter` rewrites
   the LLM system prompt ("The person is speaking French. Reply in French.")
   and switches the TTS voice to `voices.fr`, before the LLM sees the turn. The
   log shows `reply language -> fr (ff_siwis)`.
4. If the new language lives on a different engine (English on Kokoro, Polish
   on Piper), Mowca runs one TTS service per engine inside a Pipecat
   `ServiceSwitcher` and makes the right one active first — each keeps its own
   model and sample rate. All three updates are uninterruptible frames, so a
   barge-in cannot leave the wrong voice active.

## Switch the whole box to one language

Example: Polish, spoken by the Piper voice `gosia` (Kokoro has no Polish).
For one run, `python -m mowca --language pl`; to make it the default:

```toml
[stt]
auto_language = false
language = "pl"

[tts]
engine = "kokoro"       # stays: Polish falls back to the piper table below

[tts.piper]
model = "speaches-ai/piper-pl_PL-gosia-medium"
voices = { pl = "gosia" }
sample_rate = 22050
```

The persona file stays in English — the appended "Reply in Polish." is what
sets the reply language. How well the answers read then depends on the LLM:
an 8B model's Polish is noticeably weaker than its English.

## What speaches can serve

speaches offers two TTS families, both installable on demand:

- **Kokoro** — 54 voices in 9 languages, 24 kHz, several voices per model.
- **Piper** — ~150 models, **one voice per model**, mostly 22.05 kHz (a few
  16 kHz), covering many languages Kokoro lacks (Polish, German, Dutch, Czech,
  Ukrainian, …). The voice name is the part after the language code:
  `piper-pl_PL-gosia-medium` → `gosia`.

Magpie-TTS is **not** available through speaches; it would need its own
OpenAI-compatible server (see *compare TTS engines* below).

```bash
python -m mowca --list-models all --language en           # browse: installed + downloadable
python -m mowca --install-model piper-en_US-bryce-medium  # download into speaches
python -m mowca --tts piper-en_US-bryce-medium            # use it: voice + rate looked up
python -m mowca --remove-model piper-en_US-bryce-medium   # delete it again
```

Model names are the full id or the short form without the owner (a short name
published by several owners picks `speaches-ai`'s). TTS models go to the `[tts]`
server and Whisper models to `[stt]`, so `--config`/`--tts-url` redirect them —
e.g. add `--config config.toml --config config.macbox.toml` to manage
macbox's copy. Installing a model that is already there just says so (speaches
0.1.0 would answer HTTP 500), and `--remove-model` refuses a model the config
uses. The same by hand, with speaches' API:
`curl -X POST http://<gpu-host>:8000/v1/models/<id>` (install) and
`curl -X DELETE …/v1/models/<id>` (remove).

A model that is not installed answers the speech request with **HTTP 404** and a
JSON error — `curl -s` saves that into your `.wav`, and `aplay` then "plays" a
fraction of a second of nothing (`Playing raw data … Unsigned 8 bit, Rate 8000
Hz`). Use `curl -f` so errors fail loudly. The first request after installing
also loads the model (~0.5 s); warm requests take ~0.1 s.

## Try a voice before touching Mowca

speaches speaks the same OpenAI API Mowca uses, so any voice can be auditioned
with `curl` — **on the Pi**, so `aplay` plays through Mowca's speaker rather
than the machine you happen to be on (`*.wav` is gitignored):

```bash
curl -sf http://<gpu-host>:8000/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"model": "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16", "voice": "bf_emma",
       "input": "Hello, I am Mowca.", "response_format": "wav"}' \
  -o voice-test.wav && aplay voice-test.wav
```

`GET /v1/models` on the same host lists the models speaches has installed; the
`id` field is exactly what goes in `model =`.

**Piper speaks only the first sentence of each request** (measured: "Jaka jest
pogoda? Czy mogę wyjść na spacer z psem?" came back as 1.3 s — just the first
question). Mowca is unaffected, because Pipecat sends TTS one sentence at a
time, but audition Piper voices with a single sentence.

## Kokoro voices

The voice name encodes language and gender: first letter = language, second =
`f`emale / `m`ale. `bm_george` is **b**ritish **m**ale.

| Prefix | Language | `[stt] languages` code |
|---|---|---|
| `a` | American English | `en` |
| `b` | British English | `en` |
| `e` | Spanish | `es` |
| `f` | French | `fr` |
| `h` | Hindi | `hi` |
| `i` | Italian | `it` |
| `j` | Japanese (not in speaches: see below) | `ja` |
| `p` | Brazilian Portuguese | `pt` |
| `z` | Mandarin Chinese | `zh` |

The full voice list is in the Kokoro-82M model card (`VOICES.md` in the
`hexgrad/Kokoro-82M` repo), with quality grades per voice. **Kokoro has no
voice for any language outside this table** — for those, a different engine is
needed (below).

**Japanese is not one speaches can say.** Speaches' Kokoro has the `jf_`/`jm_` voices
but not Kokoro's Japanese phonemizer (`misaki[ja]`): kana and kanji come back as an
empty file, romaji is read as English. Japanese is said by VOICEVOX
instead (next section).

## Japanese said in a Japanese voice: VOICEVOX on macbox (optional)

"How do you say coffee in Japanese?", "how do you pronounce 雲?", "pronounce it" (after
a kanji was talked about or shown), "jak się mówi dziękuję po japońsku?" — answered
before the LLM by `mowca/voicevox.py`, as the Irish is by `irish.py`:

- **the Japanese:** written in the request, said as given; an English word is the
  dictionary's (JMdict, written as it is usually written — コーヒー, not 珈琲); romaji
  the dictionary knows is its word; a phrase it lacks, the fast LLM translates;
- **"it", "that", "this kanji":** the Japanese in Mowca's last reply — in Japanese
  script, or in romaji ("Six is roku, seven is shichi.": the fast LLM writes it in kana,
  and only words the reply really has are kept) — else what was asked for before, else
  for "how do you say that?" what the person said before, translated, else what is on
  the screen; none of them, and the LLM answers;
- **a request in pieces** ("How do you say..." / "In Japanese." / "My dog Rex is not
  so quick.") is read as one, from its end; any other turn mentioning Japanese that no
  pattern takes goes to the fast LLM (~30–100 ms), which copies out the words wanted —
  only words the turn has, "that" only if the person pointed — as irish.py does; when
  it gives Japanese instead (it translates, told only to copy), the Japanese of Mowca's
  last reply is "that", any other is its translation, said as given;
- **from one voice to the other:** the phrase last said in Irish or Japanese (3 min) is
  what "the same phrase in Irish", "Into Irish.", "and in Japanese?" and, right after
  it, "say it in Irish" mean — said in the other voice from its English, never
  as a literal "the same phrase";
- **"translate it all into Japanese":** "it all", "all of that", "what you just said",
  "the forecast" are Mowca's own last reply — not this rule's last answer, not one with
  Japanese in it — translated whole (a weather forecast: ~0.6 s, ~2 s for the engine for
  20 s of speech), the lead-in just "In Japanese:"; ranges written から (10度から12度,
  as 10〜12 was read "ten, twelve"), units in Japanese, place names in katakana (Cork コーク);
- **"the result in Japanese":** "the result", "the answer", "the number" are the number
  Mowca's last reply gave ("173 times 12 is 2,076." → 2,076, read by VOICEVOX as
  nisen nanajuuroku; a minus said マイナス, which the engine drops);
- **the words around the request:** "translate it into Japanese? I haven't heard this
  music in a while" — the sentence after; "The following phrase, X. Please translate it
  to Japanese." or "I love sushi. Translate it into Japanese." — the sentence before;
  "Translate the following sentence into Japanese." alone waits for the sentence (the
  LLM asks for it), never translating "the following sentence" itself;
  "the correct Japanese pronunciation" and "in Japanese voice" point back, "uh" and
  "um" aside;
- **a phrase** is the dictionary's only when it is what the entry first means ("good
  morning" おはよう; "good weather" is the LLM's いい天気, not JMdict's 快晴); numbers
  are written in kana as said ("six, seven": ろく、なな, never 六七, read sixty-seven);
- **said:** a lead-in in Mowca's own voice ("In Japanese, coffee is:"), then the
  Japanese in the VOICEVOX voice, brought down to the voice's own loudness, as speech
  (barge-in still works); the word on the matrix, kanji and kana in turn;
- **the reading is the dictionary's:** the engine's kana is compared with JMdict's for
  any word in it, and a different one (生 read sei, not nama) is said from the
  dictionary's kana;
- **then:** "again", "slower" (`slow_speed`, 0.7); "what does it mean?" goes to the
  dictionary rule, which knows the word.

```bash
python -m mowca --voicevox on --voicevox-speaker 29     # No.7, the announcer
python -m mowca --voicevox off                           # Japanese in romaji (default)
```

The engine, its install, its voices and measurements: deploy/voicevox/README.md. The
voice is **VOICEVOX:冥鳴ひまり** (Meimei Himari, style 14) — the credit its terms ask
for; any other is credited the same way (`voicevox.credit`).

## Experiment: add a language

Example: French alongside English.

1. Audition French voices with the `curl` above (`ff_siwis` is the usual one).
2. Add it to the active engine's voices:
   ```toml
   [tts.kokoro]
   voices = { en = "bm_george", fr = "ff_siwis" }
   ```
3. Turn detection on and allow the language:
   ```toml
   [stt]
   auto_language = true
   languages = ["en", "fr"]   # English first = what a misdetection falls back to
   ```
4. Restart `python -m mowca`; speak each language; watch for `reply language ->`.

Keep the allow-list to the languages actually spoken in the house: every extra
entry is another way for a short phrase to be misdetected *into* a language
nobody used, and the fallback only catches languages *outside* the list.

## Experiment: detection cost vs benefit

Pipecat logs per-stage metrics (`enable_metrics=True` in `pipeline.py`). To
measure what detection costs:

1. Run with `auto_language = false`, say a fixed set of English phrases, and
   note the STT service's processing-time lines in the log.
2. Switch to `auto_language = true` with `languages = ["en"]`, repeat the same
   phrases, compare. The difference is the pure detection overhead (plus the
   `verbose_json` response).
3. Count `transcribing again` lines: each is a doubled STT request, so a high
   rate means the allow-list or the phrasing is working against you.

The latency contract (README) applies: STT TTFB ≤ 280 ms. If detection cannot
stay inside it, leave it off by default and make it a per-household opt-in.

## Polish in Mowca's voice: Chatterbox Multilingual on macbox (experimental)

`python -m mowca --tts chatterbox_multilingual --language pl` speaks Polish in `george`'s
voice, cloned, beside Turbo on :8004, which stays the English voice:
- the 4-bit v2 model, chosen over v3: faster (1.1-1.4 s a sentence) and, to Whisper,
  word-perfect where v3 slipped once;
- no sounds — they are Turbo's — so the LLM isn't offered them;
- first audio ~1.3 s from the Pi: the model makes a sentence whole. Piper's `gosia`
  (`[tts.piper]`) is the quick Polish voice, ~0.2 s.

Measurements and the server: `deploy/chatterbox/README.md`, "Chatterbox Multilingual".

## A voice that laughs: Chatterbox Turbo on macbox

`python -m mowca --tts chatterbox` speaks with Chatterbox Turbo:
- it makes `[laugh]`, `[chuckle]`, `[sigh]`, `[clear throat]` … where the LLM writes them;
- it runs on macbox's M3 Max, with MLX, behind `deploy/chatterbox/server.py`;
- first audio ~198 ms from the Pi, against Kokoro's ~182 ms.

The engine table's `sounds` decides what the LLM is told it may write (`--tts-sounds
none`: no sounds). Kokoro, Piper and the screen get the text with the tags taken out.
Kokoro is the sample config's default; the example setup uses Chatterbox (`[tts] engine`). Measurements, install and the voice clip: `deploy/chatterbox/README.md`.
It streams a sentence in pieces, so the Pi's resampler is kept from dropping 16–26 ms of a
word at each pause, which would be heard as pops (`music.RateUnifier`; the README's *The
pops that were left*).

**The sounds:** five that are heard — laugh, chuckle, sigh, cough, clear
throat (speech.AUDIBLE).
- The model has ten sound tags, and `[breath]` is not one of them.
- Measured mid-sentence, as the loudness of the gap Whisper's word times leave against
  the speech's (a plain pause: 0.23):

  | Sound | Loudness |
  |---|---|
  | laugh | 1.12 |
  | sigh | 1.08 |
  | cough | 1.07 |
  | clear throat | 0.79 |
  | chuckle | 0.78 |
  | crying | 0.21 |
  | shush | 0.20 |
  | sniff, groan | 0.16 |
  | breath | 0.10 |
  | gasp | 0.08 |

- The last six make a pause at most, so they aren't offered to the LLM.
- They, the nine style tags (`[whispering]`, `[sarcastic]` …) and a copied `[voice: …]`
  label are taken out for every voice.

**How often:** `sounds_rate` (`--tts-sounds-rate`) is `rare`, `normal` or `lively`.
- The LLM is told when each sound fits.
- On the way to the voice, `sounds.Governor` holds it to the rate. Left alone, the LLM put
  a sound in 30 of 30 typical replies; at `normal`, 15 of 30 keep one.
- At `normal`, a reply with a sound is followed by one without, and a reply has at most
  two sounds. The sound used in the reply before is not used again.
- Two quiet replies after each sound left 2 of 10 replies of a jokey morning with one:
  too few to hear.
- A reply about death, crime or illness, or one answering a question about them, keeps
  only a quiet sound (sigh, cough, clear throat).
- Tags the model doesn't have are mapped to one it does (`[heavy sigh]` becomes a sigh)
  or dropped. A `[shush]` that opens a reply is dropped: the LLM uses it there for
  "oh".
- A cleared throat at the very start waits for the second sentence, so the first word
  isn't held back.
- Now and then (one reply in eight, at `normal`) the Governor adds a cleared throat
  before the second sentence itself. Rule replies, such as the headlines, get this too.
- Cost: ~41 µs a sentence.

`python -m mowca.sounds report --since "YYYY-MM-DD HH:MM"` counts them from the voice
log: replies with a sound, which ones (the LLM's or added), and what was dropped and
why.

## Experiment: compare TTS engines (Kokoro vs Piper, Magpie and others)

Each engine is a table; switching is one line:

```toml
[tts]
base_url = "http://<gpu-host>:8000/v1"
engine = "piper"             # was "kokoro"

[tts.piper]
model = "speaches-ai/piper-en_GB-alan-medium"
voices = { en = "alan" }
sample_rate = 22050

# A model speaches does not serve (e.g. Magpie) on its own server:
# [tts.magpie]
# model = "<model id>"
# voices = { en = "<voice>" }
# sample_rate = <its native rate, if not 24000>
# base_url = "http://<host>:<port>/v1"
```

Requirements for any engine to work with Mowca as-is:

- **An OpenAI-compatible `POST /v1/audio/speech`** endpoint — speaches, or any
  other server speaking that API (then set the engine's own `base_url`).
- **The right `sample_rate`.** Pipecat's OpenAI TTS client requests raw PCM,
  which carries no header, and labels it 24 kHz unless the engine table says
  otherwise. A 22.05 kHz Piper voice left unlabelled plays ~9% fast and high.
  Find the rate in the registry listing above, or request `"response_format":
  "wav"` with `curl` and read it with `file`. Pipecat then logs `OpenAI TTS only
  supports 24000Hz sample rate … may cause issues` — that warning assumes
  OpenAI's own service; with the rate set correctly, the output stage
  resamples and it is harmless.
- **Voice names** go through Mowca's own allow-list patch, so any string works.

To compare: switch `engine`, restart, say the same phrases, and compare the TTS
service's TTFB lines in the log (gate: ≤ 300 ms first audio, no mid-utterance
stalls) — and listen, because speed only matters if the voice is good.

An engine that is **not** OpenAI-compatible needs a Pipecat `TTSService`
subclass in code.
