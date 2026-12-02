# VOICEVOX Engine on macbox: Japanese said in a Japanese voice

Mowca's Japanese voice (`mowca/voicevox.py`, `[voicevox]` in config.toml) — optional, off by
default (`--voicevox on`). Ask it:
- "How do you say coffee in Japanese?"
- "How do you pronounce 雲?"
- "Pronounce it", after a kanji was talked about or shown

Mowca says a lead-in in its own voice, then the Japanese in a native voice. It shows the
word on the matrix, and repeats it on "again", or more slowly on "slower".

[VOICEVOX Engine](https://github.com/VOICEVOX/voicevox_engine) is a free Japanese
text-to-speech engine:
- the engine is LGPL v3, with voices by many studios;
- it gets the pitch accent from the OpenJTalk dictionary;
- it is driven over HTTP on port 50021.

It runs natively on macbox's M3 Max, on the CPU, beside Chatterbox. Nothing leaves
the LAN. macbox (192.168.1.20) is the example host: substitute your own address below
and in `[voicevox] base_url`.

## Why

Asked to pronounce Japanese, Kokoro reads it as English.

Speaches' Kokoro has the `jf_`/`jm_` voices, but no Japanese phonemizer:
- kana and kanji come back as an empty file;
- romaji comes back read as English.

(Measured: `jf_alpha` with "こんにちは", in any `language`.)

## Measured

All silent: audio fetched and timed, never played.

| | |
|---|---|
| First request to a voice (it loads) | 0.6–0.9 s; Mowca warms its voice at startup |
| `audio_query`, then `synthesis`, a word or phrase | **145–270 ms** from the Pi, for 0.5–1.4 s of speech |
| Memory on macbox | ~2 GB on disk; the voice in use is loaded on demand |

The lead-in Mowca says first ("In Japanese, coffee is:") takes ~1.5 s. The Japanese is
ready long before it ends.

## The reading is the dictionary's

The engine reads kanji with OpenJTalk, and sometimes picks a reading the dictionary
does not:
- 生 alone comes out セエ (sei), where JMdict's word is なま (nama);
- for any word in JMdict, Mowca compares the kana the engine returns with the
  dictionary's reading, and says the dictionary's kana when they differ;
- the log shows it: `voicevox: 生 read "セ'エ", the dictionary says なま — said as the
  dictionary reads it`.

## Install (on the Mac)

Release **0.25.2** is the one tested; a newer stable release should do.

Use the macOS arm64 `.vvpp` package. It is an ordinary zip, so no 7-Zip is needed:

```sh
mkdir -p ~/voicevox && cd ~/voicevox
curl -L -o engine.vvpp \
  https://github.com/VOICEVOX/voicevox_engine/releases/download/0.25.2/voicevox_engine-macos-arm64-0.25.2.vvpp
unzip -tq engine.vvpp && mkdir 0.25.2 && unzip -q engine.vvpp -d 0.25.2 && rm engine.vvpp
chmod +x 0.25.2/run && ln -sfn 0.25.2 current
cp <mowca>/deploy/voicevox/com.user.voicevox.plist ~/Library/LaunchAgents/   # replace "you" in its paths
launchctl load ~/Library/LaunchAgents/com.user.voicevox.plist
curl localhost:50021/version            # "0.25.2"
```

How it runs:
- **The launch agent** starts the engine at login and keeps it running:
  `~/voicevox/current/run --host 0.0.0.0 --port 50021 --disable_mutable_api --output_log_utf8`.
- **Logs:** `~/Library/Logs/voicevox.{out,err}.log`.
- **Restart:** `launchctl kickstart -k gui/$(id -u)/com.user.voicevox`.
- **`--disable_mutable_api`:** the user dictionary and the settings cannot be changed
  over the LAN. Such a request is answered 403.
- **Upgrading:** unpack the new release beside the old one and point `current` at it.
  Then restart the agent.

## The voice

The default is `speaker = 14`, **冥鳴ひまり (Meimei Himari), ノーマル**: calm and clear.

Each voice is a style id. List them all with:

```sh
curl -s http://192.168.1.20:50021/speakers
```

Some alternatives:

| Id | Voice |
|---|---|
| 29 | No.7, アナウンス (announcer) |
| 13 | 青山龍星 (male, deep) |
| 11 | 玄野武宏 (male) |
| 2 | 四国めたん |
| 8 | 春日部つむぎ |

Change it with `--voicevox-speaker ID` or `[voicevox] speaker`.

**Credit.** Every voice's terms allow its use when it is credited: "VOICEVOX:冥鳴ひまり".
Read each voice's own terms with
`curl -s "http://192.168.1.20:50021/speaker_info?speaker_uuid=<uuid>" | jq -r .policy`.
- Some voices are for non-commercial use only (No.7 is one); check before using one
  outside a home.
- Mowca gives the credit when asked what it is made of (about_myself: `voicevox.credit`),
  and it is listed in docs/VOICES.md.

## Checking it

```sh
curl -s http://192.168.1.20:50021/version
curl -s -X POST "http://192.168.1.20:50021/audio_query?speaker=14" --get \
  --data-urlencode "text=ありがとうございます" -X POST | jq -r .kana   # アリ'ガトオ/ゴザイマ'_ス
python -m mowca --text          # "How do you say coffee in Japanese?" -> コーヒー (koohii)
```

Mowca's startup log says what it found:
- `voicevox: 0.25.2 at http://192.168.1.20:50021, voice 冥鳴ひまり (ノーマル) (14)`;
- or, when the engine is down, `voicevox: not reachable — …`. Mowca then spells the
  Japanese out in romaji, in its own voice, until the engine is back.
