# The LED matrix — layout and the status strip

Hardware: Waveshare RGB-Matrix-P2.5-64x32 (HUB75, 1/16 scan), driven by hzeller's
`rpi-rgb-led-matrix` on the Pi 5 (RP1; RIO by default, PIO with `pio = true`).
Wiring: docs/WIRING.md. Backend: `Hub75Display` in `src/mowca/display.py`
(`[display] backend = "hub75"`, `brightness`, `slowdown`, `pio`). It is drawn at
20 Hz from an asyncio task; the library refreshes the panel in its own thread.
Bench tools: `bench/matrix/matrixtest.py` (wiring test patterns),
`python -m mowca.activity palette | demo`.

## The same screen in the terminal (--text)

Everything on the matrix is painted once, into a 64x32 image in memory
(`src/mowca/panel.py`: the strip, the short answer, a colour; text with the panel
library's own BDF fonts, placed as it places them). The real panel copies that image
to its LEDs; `--display terminal` draws it **pinned at the top of the terminal**:
two pixels per character ("▀" in the top pixel's colour over the bottom one's), 64
columns by 16 rows in a frame, in 24-bit colour, with the chat scrolling in the region
below (an ANSI scroll region — no tmux needed, and it works inside one). Only the
cells that changed are sent, at most 10 times a second. In `--text` it is on by
itself (`[display] text_panel`, `--display-text-panel off`), next to whatever display
is configured: on the Pi, `hub75,terminal` — the box and the terminal show the same.
It needs a terminal of at least 66x24 with 24-bit colour (iTerm2, Windows Terminal,
GNOME Terminal, VS Code, tmux with `Tc`); smaller, or output that is not a terminal,
and it stays off.

**Cost (measured on the Pi).** The picture is painted in 0.2–0.7 ms. The
panel gets only the pixels that changed, written straight onto the picture it is
refreshing — no `SwapOnVSync`, which waited ~8 ms for the panel's refresh on the
event loop that also carries the audio, 20 times a second whether anything changed
or not. Event-loop delay with the panel on (a 10 ms tick, 600 samples):

| | p95 | p99 | max |
|---|---|---|---|
| no panel | 0.11 ms | 0.16 ms | 2.2 ms |
| before (swap at 20 Hz), a stage flashing | 8.3 ms | 8.9 ms | 22.7 ms |
| now, a stage flashing | 0.62 ms | 0.66 ms | 0.82 ms |
| now, a still picture | 0.43 ms | 0.46 ms | 0.62 ms |

The terminal panel (--text only): ~1 ms a redraw at most 10 times a second, ~1.7 KB/s
over SSH while something changes, nothing while it does not. The fonts are read when
the display starts, not mid-turn.

## Screen layout

```
 x: 0                                                            63
 y: 0  ┌──────────────────────────────────────────────────────────────┐
       │                                                              │
       │          the usable screen: 64 x 30 (rows 0-29)              │
       │  answers, drawings, the screensaver, the mouth…              │
       │                                                              │
   29  ├──────────────────────────────────────────────────────────────┤
 30-31 │VAD    STT    LLM    RL TC  DGX    OUT    TTS    DONE         │ ← status strip
       └──────────────────────────────────────────────────────────────┘
```

**The bottom two rows (30–31) are reserved for the status strip, always.** Anything
else drawn on the matrix gets **64 × 30** (rows 0–29): `display.SCREEN`; the strip's
rows are `display.STRIP_ROWS`. Nothing else may draw there.

## The status strip

Which parts of Mowca a turn used, left to right. Each bar is 8 px wide (7 lit, then a
1 px gap) and 2 px high:

| x | Stage | Colour | Lit while |
|---|---|---|---|
| 0–6 | **VAD** | violet | the voice activity detector hears speech (`VADUserStarted/StoppedSpeakingFrame`) |
| 8–14 | **STT** | blue | speech is being transcribed (from the end of speech to the `TranscriptionFrame`) |
| 16–22 | **Small LLM** | teal | Qwen on the 4090 is generating (`LLMFullResponseStart/EndFrame`), per round |
| 24–26 | **Rules** (left half) | orange | a rule added a note before the LLM: calculations, machine readings, jobs, news, explore… (`ContextInjector`) |
| 28–30 | **Tool calls** (right half) | orange | the LLM called a tool (`tools.register` handler) |
| 32–38 | **DGX** | yellow | the Spark works: deep answers, investigations, summaries — **live** |
| 40–46 | **Outside LAN** | red | a request leaves the LAN (`external.py`: Wikipedia…); and while the Spark researches on the web for a deep answer — from its first search to its answer (`web.py`) — **live** |
| 48–54 | **TTS** | white | Mowca speaks (TTS started → bot stopped speaking) |
| 56–62 | **Done** | green | the turn finished |

Behaviour:

- **Flashing (4 Hz)** while a stage works. Work too brief to see (a calculation,
  0 ms) still flashes for 0.35 s.
- **Grey** for every bar the moment a turn starts; a bar lights
  up only when its stage works.
- **Solid** once the stage has worked in this turn, until the turn ends.
- **Turn end:** every pipeline stage idle for 0.4 s after the LLM ran (and Mowca has
  stopped speaking). Then **done** turns green; stages this turn never used are still
  grey. **3 s later the strip clears.**
- **DGX and Outside LAN are live indicators:** they flash whenever that work runs,
  with or without a turn. A Spark job outlives the turn that started it, and the
  Wikipedia refresh runs every 30 minutes and the news feeds every 15 in the
  background (indexing the new items lights DGX too). Live work running
  during a turn also counts as used for that turn. The red bar works like a camera
  LED: it shows Mowca reaching the Internet.
- **Ask what the lights mean:** "what are you thinking about?", "what
  are you checking the Internet for?", "why is the red light flashing?" are answered
  from the board itself — each piece of work says what it is as it begins (the Spark
  thinking about "…", a DuckDuckGo search and its words, a page being read, the news
  feeds refreshing, the Spark indexing news), and what finished in the last 90 s is
  still told of (`busy.py`, docs/CONTEXT_SOURCES.md row 11c).
- **Red lights only for a real request**, never for a cached answer. Its one
  reporter is the external client, around each request. Answers from cache (the
  headlines, and the articles behind the top 12) come from memory. Those articles
  are fetched with the 30-minute background refresh, not when the headlines are
  asked for.
- **A turn starts** at VAD (speech), or at the LLM when nothing was said
  (greetings, unprompted news, text mode). In text mode VAD, STT and TTS are always
  grey.
- **Noise** (VAD with no transcription within 2.5 s) clears quietly: no greys, no
  green.
- **Barge-in** (speech while Mowca speaks) starts a new turn at once; the
  interrupted one gets no green.
- **Limits:**
  - Outside LAN shows **Mowca's own** outside requests only; anything else the Pi
    does (time sync, updates) is not seen. Firewall counters on non-LAN traffic
    would make it complete, later if wanted.
  - The background `du` of a folder measurement runs on gpubox, so it is not DGX.

Colours: on LEDs, navy reads as dim blue
and brown as dim orange, so the small LLM is **teal** and the tools bar **orange**.
The grey is a clearly dim white (28, 28, 28). Check them on the panel with
`python -m mowca.activity palette`.

**The example panel's colour lines are in R, B, G order:** violet showed as yellow, blue as
green, and orange as purple. This is set in software:
`[display] rgb_order = "RBG"` (`--display-rgb-order`), used by Mowca, `palette`,
`demo` and `bench/matrix/matrixtest.py`.

**To see the tool-calls half (right) light up,** the LLM has to call a tool itself.
Left alone it does so only for what it cannot do in its head — a kanji, a date it
has to look up — not for sums, which it does in its head and often gets wrong (375 g for 3 cups
of flour, with the tools offered and never called). What lights it reliably:
- a kanji asked for as a follow-up, which the writing rule does not catch: "What's
  the kanji for flower?", then "and for fire?", "for ocean" (`show_text`);
- a sum with units that no rule works out — "My recipe needs 3 cups of flour, how
  many grams is that roughly?", "If I leave at ten past eight and the drive takes an
  hour and forty, when do I get there?" — the calc rule adds a note naming the tool
  (`calc.needs_tool`), and the LLM calls it (`convert_units`, `calculate`). Both
  halves light: the note is a rule, the call is the LLM's.

A rule-caught question ("What's 7.5 litres in pints?", "3 stones and 7 ounces in
kilograms") lights the left half only.

## How it is wired

- `src/mowca/activity.py`: `StageBoard` (the logic, thread-safe; one `BOARD`),
  `StageObserver` (a Pipecat observer on the `PipelineTask`: sees every frame, no
  processor of its own, each frame counted once).
- Mowca's own work reports through `BOARD.begin()` / `end()`:
  - `inject.ContextInjector` → rules;
  - `tools.register` → tool calls;
  - `deep.DeepDesk` → DGX;
  - `external.External.get_json` → outside LAN.
- `Hub75Display.draw()` ticks the board and paints the strip; rows 0–29 are for
  what comes next.

## The answer, very short (rows 0–29)

After each answer, while it is being spoken, `ScreenWriter` (`src/mowca/screen.py`)
asks the fast LLM, in a separate small request, for the few characters the screen
can show **without scrolling** (at most 18):

**The rule: the key point of what is being talked about**, not a figure the answer
mentions on the side:

- **a number, when a number was asked for:** only the one that answers the
  question — "11:43" (not the date), "84 days", "99%", "29 GB", "4 min 12 s",
  "Fri 25 Dec"; two only if both were asked for — "1.88m 82.6kg";
- **asked what, which, who, why or how:** the thing itself, by name or kind — "LiFePO4
  battery", "Raspberry Pi 5", "El Mansouri" — never a figure mentioned on the side;
  a list: the main one, or a word for them all;
- **no question** (telling Mowca about their day): what *they* are talking about —
  "Good run", "Sandwich" — not what Mowca offers back;
- **the weather:** the figures that answer it, only those the answer says;
- **news read headline by headline:** each headline's key words, from the reply itself
  (`pacer.py`); the bulletin's title ("Cork news", "Wikipedia news") while its opening
  line is said;
- in the answer's language (the fonts have the Polish letters).

**Why a separate request:** a screen tag inside the spoken answer could be spoken
aloud, and would need filtering on its way to TTS. The separate request takes
40–250 ms and runs off the critical path.

**On the screen:** centred, in the largest font that fits:
- 10×20: one line of up to 6 characters;
- 7×13 bold: two lines of 9;
- 6×10: three lines of 10;
- 5×7: four lines of 12.

**Never shortened to fit** (a cut shows "Tax on" for "Tax on millionaires"). What
fits no font, is longer than 24 characters, or was cut off by the request's token
limit is asked for again, shorter, once; the shorter of the two that fits is shown,
and if neither fits, nothing — never a fragment.

It stays **until the next question** (a new turn on the status board: speech, a
typed line, an announcement) **or for 20 s**, whichever comes first. Tool-call
rounds are skipped: only the final answer is summarised.

## A colour, asked for (rows 0–29)

"Show me coral", "what does teal look like?", "the hex code for burgundy", "pokaż
kolor granatowy": `colours.py` puts a **disc of the colour** on the screen (radius 10,
rows 1–21) with its **HTML code** under it in 5×7 ("#FF7F50"), and Mowca says the name
— the code only when asked for it ("what's the hex code for burgundy?"); it is on the
screen. It holds the screen until the
next question or 30 s (the short answer is not written for that turn). Black is
every LED off, so it is drawn as a grey outline. Known: the 148 HTML/CSS names and
their variants, common names HTML lacks (burgundy, mustard, mint…), light / dark /
pale / deep / bright before any of them, a code ("#FF8800", "hex ff 88 00"), "red
255 green 100 blue 0", "a random colour", "a mix of blue and yellow" (mixed as
paints: green, not the grey of light), and Polish names. "The darkest green you can",
"the darkest of blue"; then "even darker", "a bit lighter" step on from the colour shown,
and "show it" / "the colour, not the text" shows it again. A colour described rather
than named ("something like a deep forest at night", "the colour of a ripe banana") is
picked by the fast LLM in one small request (#0A1F1A "midnight forest") and shown;
the LLM also has a `show_colour` tool. Requests in a row whose replies were cut off
are read newest first. On the panel without the
voice loop: `python -m mowca.colours show coral`; every name: `python -m
mowca.colours list`.

## Writing, asked for (rows 0–29)

"Show me the Japanese character for water", "show me the Greek letter pi", "write
HELLO on the screen", "show me the word 'cześć'" — and, right after such a request,
"No, I mean the kanji which means water": `glyphs.py` works out what to write (taken
as said when quoted or "write X on the screen", else the fast LLM in one small
request: 水 — "the kanji for water, read mizu") and draws it in the largest size that
fits 64×30, crisp (no grey edges). Right after a kanji, "and for coal", "and for
mercury" is the next one of the same kind; a caption that covers writing is recorded
(`screen.answer_shown`), so the LLM is never told stale writing is up. A question about
the writing up — "how is this kanji built?", "what does it mean?", "how is that read?" —
adds a note naming it, and other rules ("tell me more", introspection) leave such a
question alone.

With the optional Japanese support on, the facts come from the dictionary (`japanese.py`,
docs/CONTEXT_SOURCES.md row 31): the question gets a note with the kanji's readings,
meanings, level and parts, and the character the fast LLM picks for "the kanji for coal"
is checked against JMdict before it is drawn — 石炭, not 煤. "The kanji for whale" shows
鯨 full size for 4 s, then its reading クジラ for 2 s, round and round for 40 s instead of
the usual 30 (`glyphs.Alternating`, `japanese.KANJI_S` / `KANA_S` / `WORD_SHOW_S`; both at
once, `glyphs.render_with_reading`, is too small; the reading is said in romaji) — and so
does any Japanese word drawn another way, by the glyph rule or the LLM's show_text tool
(`glyphs.Writer.dress`, set to `japanese.dress`, looks the reading up). "What does it
consist of?" draws the parts side by side, 能 灬; "show me the ability one" draws 能 with
its reading; "give me a sample sentence" scrolls the example sentence across in Japanese
at 16 px, 20 px/s, three passes (`glyphs.Scrolling`, `japanese.SCROLL_PX_S` /
`SCROLL_PASSES`); "what does it mean?" while it scrolls gives its English. Fonts: GNU Unifont for Japanese, Chinese and Korean
(`sudo apt install fonts-unifont`; pixel-drawn at 16×16, so drawn at 32 or 16), else
DejaVu Sans (Latin, Greek, Cyrillic, symbols). A character no installed font has is
said so, never shown as a box.

**Emoji:** "show me a dog", "draw a dragon", "pokaż mi kota", "a pizza
emoji" — a thing (not writing) is shown as its emoji, from Unifont Upper (in
`fonts-unifont`: every emoji to Unicode 15.1, 1,777 checked, as 16×16 pixel art), in
one colour the fast LLM names for the thing (the dog brown, the tree green, the car
red; English or Polish colour names, `colours.py`; black or near-black stays white —
dark LEDs are off). Writing stays white. A joined emoji (🐈‍⬛, cat + black) is drawn
as its first picture. Never shown unasked: an emoji only when asked to show a thing. Right after one, "for mail" or "and a cat" is the next. A thing with no emoji of its own (Mario, Elvis): nothing drawn, and Mowca says it doesn't know how to draw it.

**Flags:** "show me the Irish flag", "flag of Poland", "emoji for ireland", "pokaż flagę Polski" — no font draws a flag (Unifont has only the two letters a flag emoji is made of: 🇮🇪 came out as boxed I and E), so each is a small picture kept in the repo: `src/mowca/data/flags/<code>.png`, 271 of them (every country, England, Scotland, Wales, Northern Ireland, the EU, some regions), 40×30 in their own colours, centred; black parts drawn a dim grey so the flag keeps its shape. Built once from flag-icons v7.5.0 (github.com/lipis/flag-icons, MIT, its LICENSE kept beside them): `pip install -e .[flags-build] && python -m mowca.flags build`; nothing is fetched while Mowca runs. The fast LLM gives the flag's code (`flag:gb-sct`), not the emoji (it gets the subdivision tag letters wrong). No flag (Atlantis): Mowca says it can't draw it. Asking for an emoji, an icon or a flag never reads the news.

A kanji fills Unifont's 16×16 cell, so doubled it is
32 tall: it is doubled across and all but its two least-changing rows doubled down —
32×30, crisp, every stroke kept (two characters: 64×30; three or more: 16 tall).
Follow-ups right after something was shown count without "show" ("Now the letter
A", "And now the kanji for tree", "now blue"), and the fast LLM sees the last few
exchanges, so "show me the kanji character" after "what's japanese for water" is 水;
when it cannot tell, Mowca asks which one. A reply claiming something is on the
screen when nothing was put there that turn is made true by `ScreenKeeper` (it
shows what was asked for), and the LLM is told never to claim it. Colours keep out of it: the colour rule does not take "the japanese for water" for a
colour description. The LLM has a `show_text` tool beside `show_colour`.

## The screensaver: the time and the weather (rows 0–29)

Left alone — no turn open on the strip and nothing asked for on the screen (an answer,
a colour, writing) for `[display] saver_after_s` (60 s; `--display-saver-after`) — the
screen shows **one block, centred**: the **time on the left** (6x13B, "14:07"), a gap,
and the **weather outside on the right** — a 13×13 icon for the sky over the temperature
("13°", 6x10) — from Met Éireann's latest observation at the configured station
(`mowca/weather.py`, read every 30 min; the county forecast's symbol stands in when the
observation's words are "--"). Icons: sun, moon (a clear sky from sunset to sunrise —
`mowca/sun.py` works the times out for the configured position; 21:00–07:00
only when no sun is given), partly cloudy (by day and by night), cloud, rain, thunder,
snow (sleet and hail too), fog (mist, haze).
Without any weather known the time alone, the same way. **The block drifts**: from the
centre it moves about a pixel every two seconds, a little slower up and down than
across, and bounces off the edges of the 64×30 (a triangle wave on each axis, so the
path keeps changing) — no LED is lit in one place for hours (burn-in). Soft colours. `mowca/saver.py`
classifies the words and draws; `panel.Painter` decides when (`set_saver`, through the
display) and how far the drift has got.

Anything happening takes the screen back at once — a word on the strip, an answer, a
drawing — and the saver returns after the same quiet. Nothing it shows is noted to the
LLM (no "screen showed:"); the system prompt says the screen shows the time and the
weather when left alone. Off: `[display] saver = false` or `--display-saver off`.

```
 ..##.....##.........##..######.............####.................
 .###.....##...##...####.....##...........######......  ← a rain cloud (white, grey)
 ####....###..####.##..##...##.........#########......     over blue drops,
 ..##...####...##..##..##...##........###########.....     the temperature below
 ..##...#.##.......##..##..##..           ...
 ..##..##.##.......##..##..##..          #   #   #
 ..##..######..##..##..##.##...         #   #   #
 ..##.....##..####..####..##...
 ######...##...##....##...##...          13°
```

## Brightness by voice, with a gauge (rows 0–29)

"Make the screen brighter", "screen lighter", "darker", "dimmer", "brightness up / down",
"dim the screen", "night mode", "full brightness", "screen brightness 30 percent",
"normal brightness" (and the Polish forms) set the matrix at once — a rule, not the LLM
(`mowca/brightness.py`, `BrightnessInjector`): the driver takes a new brightness while
running (`Hub75Display.set_brightness`; it applies as pixels are written, so the whole
picture is sent once more). A word steps along a ladder — **5, 10, 25, 40, 55, 70,
85, 100** — so each is a visible change ("lowest" is 5, the same floor "dimmer" reaches); a number sets
it exactly, 5 to 100, never fully dark; "what's the brightness?" is answered from the
rule, with the range; "normal" is the config's `[display] brightness`. The level is remembered in
`~/.mowca/brightness.json`, so a restart keeps it, and "about itself" says the live one.

**The gauge.** While the level changes the screen shows a bar across its width with a
mark at every level of the ladder, filled up to the level set, that level's mark bright
white, and the number below (5x7), for 6 s or until the next turn — so the scale, and
where the setting sits on it, can be seen at the brightness just set:

```
      #       #       #       #       #        #       #
    ########################################################
      #       #       #       #       #        #       #
    ###############################       #        #       #     ← filled to 55 %,
    ###############################       #        #       #       the 55 mark bright,
    ###############################       #        #       #       the rest outlines
      #       #       #       #       #        #       #
    ########################################################
                          55%
```

The reply confirms it in a few words from a note (`[Screen brightness now 55 percent
(was 40) …]`; at an end: `[… already at 100 percent — as bright as it goes …]`, the gauge
shown anyway). **Follow-ups:** for five minutes after a change any short sentence (up to seven
words, no colour or weather word) with the words carries on — "brighter", "even dimmer",
"the dimmest", "make it dimmer", "can't you do 5%?", "max", "back to normal" — the way
"even darker" carries a colour on; the screen's last use decides whose a bare word is
(`glyphs.LAST_SHOWN`: a brightness change parks the colour's follow-up and the other way
round). Cold, "make it darker" alone is nobody's and the LLM answers; the system prompt
says the brightness changes only when a note says so, so it never announces a change
nothing made.

## A number in its bases (rows 0–29)

"What's 255 in hex?", "1010 binary in decimal", "0xFF to binary", "the binary for 42",
then "and in octal?": the calc rule (`calc.py`, number bases) works it out and puts the
number on the screen in **decimal, hex and binary, one per line**, when the three fit —
`panel.render_lines`, the largest of 7x13, 6x10, 5x7, 4x6 where every line fits, the
block centred:

```
      255
     0xFF
  0b11111111
```

When they do not fit (a 16-bit number's binary is 18 characters), **only the one asked
for** is shown, a long binary wrapped by bytes (`0b11111111` / `11111111`); a number too
long even so shows nothing, and the note says so. The note tells the LLM what the screen
shows and to say only the base asked for, hex as letters and digits. Shown for
`glyphs.SHOW_S` like writing; "what's on your screen?" shows it again.

## Timers and alarms (rows 0–29)

"Set a timer for 10 minutes", "pasta timer, nine minutes", "wake me at 7", "every Tuesday
at 8:32", "a timer for 1 minute and another for 3", "a timer for 10 minutes. Also an alarm
for 17:45" (`timers.py`, docs/CONTEXT_SOURCES.md row 30). Every reply the countdown does
not cover puts a few characters on the matrix ("How long?", "Alarm 17:45", "1 timer, 1
alarm", "Cancelled", "Which one?"). Three pictures:

- **The countdown.** Whenever nothing else is on the screen (no answer, colour, writing or
  gauge, no turn open), the soonest timer's time left — `MM:SS`, `H:MM:SS` or `2d 03:14` —
  in the largest of 10x20, 9x15B, 7x13B, 6x10 that fits, its name small beneath (4x6): the
  label, else whose it is — "Alex's Timer 1"; nothing for a nameless one.
  Conversation takes the screen back; the countdown returns when it is over. The last ten
  seconds are orange (`panel.RING_COLOUR`).
- **The screensaver still comes** after its 60 s of quiet, carrying a small hourglass
  while timers run and a small bell while alarms are set (`saver.SMALL`, 7x7, stacked at
  the block's left, drifting with it). The countdown comes back over the saver for the
  last minute (`panel.LAST_MINUTE_S`).
- **Ringing.** A timer run out or an alarm come: the big hourglass or bell (`saver.ICONS`)
  flashing twice a second between orange and the outline grey, beside it the timer's label,
  else the name of whoever set it ("Alex"), else `UP!`; or the alarm's time — over
  everything else, until the ringing stops (answered, "stop", or after `[timers]
  ring_times` chimes).

The chime itself is made in code (three rising notes for a timer, four beeps for an
alarm) and played as speech audio, so barge-in works on it and the status strip's TTS bar
shows it; in `--text` the log says `[sound]` instead.

## The music's title, running across (rows 0–29)

When a track starts sounding (`mowca/music.py`, the first of the idle hour and each one
after it, not a track resuming after a conversation) and when someone asks "what's
playing?", its **artist and title run across the screen once**, right to left, 16 px
high in the saver's grey (`panel.TICKER_COLOUR`), at 20 px a second (`music.TICKER_PX_S`;
a 40-character title takes about 20 s). The strip is a `glyphs.Scrolling`, rendered off
the loop with the writing fonts (Unifont for what the others lack). It is shown only
when nothing else is on, **in place of the screensaver, and it does not count as
anything going on**: the saver is back the moment it has passed, not a minute later
(`Painter.show_ticker`). Through the displays as `show_ticker(text, pixels)`; the
console display prints "♪ Artist — Title".

**The volume** is captioned when it is set or asked — "music louder", "quieter",
"what's the volume?" — as "Vol 35%", the short-answer way, for 20 s.

## The face's mouth (rows 0–29)

In its case the box is a face: the two speakers are its eyes, the matrix low between
them its mouth. So **whenever nothing else is on** — no answer, drawing, colour, gauge,
countdown or title; listening, speaking before the caption is up, or idle before the
screensaver — the screen shows a mouth (`mowca/mouth.py`, 45 px wide, `[display] mouth`,
`--display-mouth on|off`). Five: **grin** (corners up, a row of teeth), **flat** (a
straight line), **angry** (gritted teeth, corners down, a hotter red), **sad** (closed,
corners down), **cunning** (a lopsided smirk).

- **The mood:** after each LLM answer, `screen.ScreenWriter` asks the fast LLM for the
  exchange's mood, beside the caption and off the reply's path (one word, `max_tokens`
  4; ~40-200 ms on the GPU server). It gets the person's words and the answer with its sound
  tags ([sigh], [laugh]); the persona's snark alone is no mood, and a plain question
  and its answer is "none". Logged as `mouth: sad (41 ms)`. A mood holds
  `mouth.MOOD_S` (90 s).
- **No mood:** one at random, picked again each time the mouth comes back and every
  20-40 s while it stays (`mouth.CHANGE_S`).
- **Over the screensaver:** every 2½-5 minutes (`PEEK_EVERY_S`) the mouth looks out for
  `PEEK_S` (6 s), then the time and the weather are back.
- **It is the resting face, not something shown:** it never holds off the screensaver
  (`Painter._busy_at` ignores it) and is not in the "screen showed:" stamp; the screen
  instruction tells the LLM the screen is its mouth when nothing else is on.
- **Asked about it** ("what's your mouth doing?", "why are you smiling?", "show me your
  mouth"): the introspection note says which mouth is drawn this moment, and that answer
  gets **no caption and no new mood**, so letters never cover the mouth being talked
  about.

## Mowca knows what its screen shows

The short answer is drawn after the reply, so the LLM would not otherwise know it. Everything put on
the screen — the short answer, a news line's key words, a drawing, a colour — is noted
(`screen.ScreenLog`, wrapped around the display), and the person's next message carries
it in its time stamp: `[15:02, voice: Alex, screen showed: € symbol]` (the last three;
commas and brackets taken out so the stamp still parses). The system prompt says, once,
what the screen does on its own and what it can draw when asked, and that the stamp and
the drawing notes are all that has been on it — never claim or deny anything else; asked
what is on it, say just what it showed. Asked about the screen ("what's on your screen?"),
the screen puts the same thing up again rather than a summary of the reply; and such a
question never reads the news or the weather ("what's on" is not an events query here).
Cost: nothing in time; ~3–6 tokens per message, ~190 in the cached system prompt.
