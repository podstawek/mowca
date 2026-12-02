# Mowca

A voice assistant for the home that runs on your own machines. A Raspberry Pi 5 in a
small box listens, shows what it is doing on an LED matrix, and answers out loud.
The models run on computers on the LAN, and nothing leaves the house except
requests to a short, curated list of sources. The name "Mowca" comes from Polish
"Mówca" (meaning "Speaker, as in "person who does public speaking". However, Mowca
herself would always mispronounce this as "Mocha" or "Mow-cah", and ultimately
I just stopped correcting her.

- **Fast to answer:** median ~0.4 s from the end of your sentence to its first sound,
  measured with `python -m mowca.latency report`.
- **Exact where it matters:** sums, unit and currency conversions, dates, timers, the
  weather and the news are worked out in code or fetched from a named source, never
  guessed by the LLM.
- **Knows when it's spoken to:** its name, or a conversation already going on. A TV or
  a chat across the room is left alone.
- **Shows its work:** a status strip on the matrix lights up for each stage of a turn,
  and `python -m mowca.watch` draws the same in a terminal, with every payload.
- **Built from parts you can swap:** each model is an OpenAI-compatible endpoint chosen
  by a URL, each feature is a config switch, and the character is a text file.

Built on [Pipecat](https://github.com/pipecat-ai/pipecat).

## How it works

```
            ┌──────────────────── client (Raspberry Pi 5) ─────────────────────┐
  mic ──► presence gate ──► barge-in gate ──► Silero VAD ──► Smart Turn v3.2
                                                                        │ HTTP
                                                                        ▼
                    STT — Whisper large-v3-turbo via speaches (GPU server)
                                                                        │ text
                                                                        ▼
                    said to Mowca? its name, or a conversation going on — else dropped
                    + time stamp, the speaker's voice, context notes from ~35 rules
                      (sums, timers, weather, news, machines, battery…); history
                      trimmed to the LLM's window
                    LLM — e.g. Qwen3-30B-A3B-Instruct-2507 via llama-server (GPU server)
                      ⇄ tools for what the rules missed
                                                                        │ streamed reply
                                                                        ▼
                    TTS — Kokoro / Piper via speaches, or Chatterbox (Mac)
                                                                        │ streamed audio
  speakers ◄── amplifier ◄── XVF3800 line-out ◄── transport.output ◄────┘

  side: HUB75 64×32 LED matrix (status strip, short answer, pictures), VL53L1X distance
        sensor (presence), LTC2944 charge gauge (battery), the Spark (deep answers)
```

- **On the Pi:** audio in and out through a reSpeaker XVF3800 microphone array, which
  cancels Mowca's own voice in hardware so you can talk over it. Also Silero VAD,
  Smart Turn end-of-turn detection, speaker recognition (TitaNet), the rules, the
  display and the sensors.
- **On a GPU server:** speech-to-text and speech (speaches), and the voice LLM
  (llama-server).
- **Optional:** a slower, stronger LLM (the examples use an NVIDIA DGX Spark) for
  questions that deserve careful thought or a web search, answered at the next pause.
  An Apple Silicon Mac for more voices (Chatterbox, VOICEVOX).

**Rules first, then the LLM.** Before the LLM sees a question, small rules recognise
what they can answer exactly and add the answer as a note. The LLM puts it into words.
What the rules miss, the LLM can fetch with tools. A whole turn, its flow and timings
are drawn in [docs/flow.html](docs/flow.html).

## Quick start

You need a Pi 5 with a microphone and speaker, and a machine running speaches and
llama-server. All of it is in [SETUP.md](SETUP.md); in short:

```bash
# On the Pi
sudo apt install portaudio19-dev
git clone <this repo> ~/mowca && cd ~/mowca
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
cp config.sample.toml config.toml   # point [stt], [llm] and [tts] at your server
python -m mowca                     # speak to it
python -m mowca --text --display terminal   # or type to it; the matrix in the terminal
python -m mowca.watch               # in another terminal: each turn as it happens
```

Every setting is both a `config.toml` key and a flag (`python -m mowca --help`).

## What it can do

Always on, with no extra servers:
- the time and dates, exact sums and unit conversions, counting out loud;
- timers and alarms ("wake me at 7", "every Tuesday at 8:32");
- remembering facts ("remember that…");
- the matrix: colours, writing (kanji too), emoji and flags, brightness by voice, a
  screensaver with the time;
- what it is doing and why ("what does the red bar mean?", "what resources did you use
  for that?"), and its own hardware with live readings.

Optional (a config section each, off by default):

| Feature | Section | Needs |
|---|---|---|
| LLM tool calling | `[tools]` | — |
| Deep answers, web research, background fact-checking | `[deep]`, `[background]` | a second LLM server |
| Outside sources: Wikipedia, news feeds, currency rates | `[external]`, `[news]`, `[currency]` | Internet, listed in `external.toml` |
| The weather (Met Éireann), sunrise and sunset, place names | `[weather]`, `[sun]` | Ireland as the example locale |
| A local copy of Wikipedia | `[encyclopedia]` | kiwix-serve |
| Who is speaking | `[voices]` | `pip install -e ".[voices]"`, a TitaNet model |
| Presence: listening only when someone is near, greetings | `[presence]` | VL53L1X sensor |
| The battery: level, warnings, shutdown at empty | `[power]`, `[battery]` | LTC2944 gauge |
| The house's machines: disks, GPUs, pings, open questions | `[house]`, `[explore]` | read-only accounts (deploy/hosts) |
| Scheduled jobs' reports ("did the backup work?") | `[lan_jobs]` | an MQTT broker |
| Music while idle | `[music]` | MP3s on a machine reachable over SSH |
| Talk heard in passing, summarised | `[journal]` | the second LLM |
| Japanese: dictionaries, a Japanese voice | `[japanese]`, `[voicevox]` | VOICEVOX |
| Irish: dictionaries, grammar checks, an Irish voice | `[gaeilge]`, `[irish]` | `external.toml` sources |
| Polish (experimental) | `--language pl`, `[translate]` | Bielik on a Mac |

## Watching it work

`python -m mowca.watch` follows the log and prints each turn in the status strip's
colours:
- what the microphone heard, what Whisper made of it, and whether it was said to Mowca;
- what the rules added, what went to the LLM, and each tool call with its result;
- every sentence given to the voice, and the timings.

The Spark's work and each fetch beyond the LAN appear between turns. See SETUP.md.

## Documentation

| | |
|---|---|
| [SETUP.md](SETUP.md) | every part on every machine: install, run, check |
| [docs/CLIENT.md](docs/CLIENT.md) | the Pi: OS, audio, matrix, sensors, services |
| [docs/WIRING.md](docs/WIRING.md), [docs/wiring.html](docs/wiring.html), [BOM.md](BOM.md) | hardware: parts and wiring |
| [docs/flow.html](docs/flow.html) | a turn, from the microphone to the speaker |
| [docs/CONTEXT_SOURCES.md](docs/CONTEXT_SOURCES.md) | every rule, tool and source a reply can draw on |
| [docs/DISPLAY.md](docs/DISPLAY.md) | the LED matrix: layout, the status strip |
| [docs/VOICES.md](docs/VOICES.md) | languages, TTS engines and voices |
| [docs/LATENCY.md](docs/LATENCY.md) | how fast each stage is, and how it is measured |
| [docs/BATTERY_ACCURACY.md](docs/BATTERY_ACCURACY.md) | the state of charge: the method and its checks |
| [TIME_COUNTERS.md](TIME_COUNTERS.md) | every timer and threshold |
| [GLOSSARY.md](GLOSSARY.md) | terms |
| [CONTRIBUTING.md](CONTRIBUTING.md) | the rules for changes |

To browse the HTML pages from the Pi: `python3 -m http.server 8080 --directory docs`.

## Repo layout

```
src/mowca/          the package — the main pieces:
  pipeline.py         the voice loop; options.py: every setting (config key + flag)
  textchat.py         --text: the same loop, typed; watch.py: the turn-by-turn view
  address.py          said to Mowca?; turns.py: end of turn; bargein.py: talking over it
  inject.py           the rules (context notes); tools.py: the LLM's tools
  calc.py, counting.py, timers.py, currency.py, clock.py     exact answers
  deep.py, web.py, doubt.py, journal.py      work for the Spark
  house.py, explore.py, inventory.py, lan_jobs.py            the house's machines and jobs
  external.py, wikipedia.py, headlines.py, newsarchive.py, encyclopedia.py,
  weather.py, sun.py, places.py              outside sources (allow-listed)
  memory.py, voices.py, presence.py, power.py, battery.py    people, presence, battery
  display.py, panel.py, activity.py, screen.py, saver.py, glyphs.py, flags.py,
  colours.py, images.py, mouth.py, legend.py, brightness.py  the LED matrix
  speech.py, spoken.py, sounds.py, catalog.py, translate.py  voices and languages
  irish.py, gaeilge.py, japanese.py, voicevox.py             Irish and Japanese
  introspect.py, provenance.py, busy.py      Mowca about itself and its answers
  data/               places in Ireland (GeoNames), flags (flag-icons)
tests/              pytest suite, hardware faked
bench/              benchmarks: LLMs, the XVF3800, the matrix, the battery gauge
deploy/             systemd units; servers for the Mac (Chatterbox, VOICEVOX, Bielik);
                    read-only accounts on the machines (hosts/); kiwix; speaches patch
docs/               the documentation above
images/             pictures for the matrix as ASCII pixel art
personas/           the character prompt
config.sample.toml  the config template (copy to config.toml)
tools.toml          the machines and the only commands Mowca runs on them (an example)
external.toml       the only places Mowca reaches outside the LAN
self.toml           what Mowca knows about itself
```

## Privacy

- Audio is processed on the LAN; no audio is stored.
- Voiceprints, remembered facts and logs stay on the Pi, in `~/.mowca/`.
- Outside the LAN Mowca reaches only the sources in `external.toml`, plus — when deep
  answers' web research is on — a web search and the public pages it finds. It never
  fetches LAN addresses on the web's behalf.

## License

MIT — see [LICENSE](LICENSE). Bundled data: GeoNames (CC BY 4.0), flag-icons (MIT).
