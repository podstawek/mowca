# Time counters and hysteresis

Every timer and threshold behind Mowca's behaviour: presence and sessions,
time stamps, LAN jobs, house facts, deep answers, the conversation window,
exploring, the battery, calculations, Wikipedia news, the weather, the news archive, end of
turn, counting out loud, Irish, who is speaking, remembered facts, background research,
stopping work sent off, timers and alarms, music, exchange rates and the dictionaries,
and the LED matrix. How fast it all is: docs/LATENCY.md.
Each section names its code and its `config.toml` table; every voice-loop
setting also has a flag (`python -m mowca -h` shows the value in effect).
Keep this file in step with the code whenever a timer is added or changed.

## Presence sessions

A **session** starts when someone arrives: Mowca starts listening and greets
them with an AI-written line. It ends only when the person is **out of view for
`leave_s` AND nobody — they or Mowca — has spoken for `quiet_s`**, whichever
comes later:

- talking to Mowca from just outside the sensor's ~27° cone keeps it going
  (the listening gate stays open until the session ends — and while music plays
  (mowca/music.py) it is open to the whole room regardless);
- walking off silently ends it `leave_s` after leaving the cone;
- coming back before it ends continues the same session, with no second greeting.

Ending closes the listening gate and clears the conversation, so the next
visitor starts fresh.

## Timers and thresholds

| Timer / threshold | Default | Setting (config / flag) | Meaning |
|---|---|---|---|
| Reading period | 60 ms | fixed | ~16 readings/s (50 ms measurement each) |
| Startup learning | 1.0 s | fixed | whatever is in front at start is the room (background); nobody counts as present yet |
| Range | 3.0 m | `distance_m` / `--presence-distance` | a person must be nearer than this… |
| Background margin | 0.3 m | `margin_m` / `--presence-margin` | …and at least this much nearer than the learned room |
| **Arrival** | **0.4 s** | `enter_s` / `--presence-enter-secs` | in range this long = arrived; people walking past don't count |
| **Out of view** | **30 s** | `leave_s` / `--presence-leave-secs` | out of range this long = gone |
| **Conversation quiet** | **60 s** | `quiet_s` / `--presence-quiet-secs` | …**and** no speech from anyone this long = session ends |
| Greeting limit | 600 s | `greet_cooldown_s` / `--presence-greet-cooldown` | at most one greeting per 10 min |
| Address window | 30 s | `[address] window_s` / `--address-window` | after Mowca last spoke, speech needs no "Mowca" to be for it |
| Keeping quiet | until called by name | fixed (`address.HUSH`) | "stop talking", "shut up", "bądź cicho"…: said to it, or within 5 s of it speaking (`JUST_SPOKE_S`); no window, greeting or announcement meanwhile; the last 40 turns heard kept (`KEEP_OVERHEARD`) |
| Background creep | 120 s | fixed | the room may move nearer (a chair), only while nobody is present |
| Open-room reset | 5 s | fixed | nothing in range this long while absent = forget the learned room |
| Sensor stall | 2 s | fixed | no reading this long = fail open (listen without presence) |
| Sensor errors | 5 in a row | fixed | = fail open |

"Fail open" means the session is started and never ended: a broken sensor
must not make Mowca deaf.

## Hysteresis

It is in **time only**: 0.4 s to arrive, `leave_s` + `quiet_s` to end. The
distance threshold is the same in both directions. The background margin is a
spatial filter against walls and furniture, not hysteresis.

## Reading the log

| Log line | Meaning |
|---|---|
| `presence: … session ends 30 s out of view + 60 s quiet` | startup: the timers in effect |
| `presence: arrived (1.1 m) — session started` | arrival; the greeting follows |
| `presence: out of view — ending once the conversation has been quiet for 60 s` | gone, but the conversation is still going |
| `presence: back in view — the conversation continues` | returned before the session ended |
| `presence: gone and quiet — session ended, conversation cleared, not listening` | session over |
| `PRESENCE FAILED OPEN (…)` | sensor stalled or kept failing: listening from now on |

## Time awareness (the date and time Mowca knows)

Every user message is stamped once, when it is first sent to the LLM, with the
local time it was said, with its UTC offset: `[Monday 28 September 2026, 21:43
IST (UTC+01:00)] what's on tomorrow?` (`src/mowca/clock.py`; the offset because
"IST" alone can be read as India's +05:30). The system instruction tells the LLM to use
the stamps for "now", "yesterday", "tomorrow", "in three hours", "what did I ask
this morning?" — and never to read them aloud. Stamps are append-only, so the
llama.cpp prefix cache is untouched (~15 tokens, ~2 ms per turn). Source of
truth: the Pi's clock, kept right by NTP (`timedatectl`).

## LAN jobs (house MQTT broker)

Scheduled jobs (on gpubox in the example setup) run under a job wrapper that
publishes retained JSON status to `home/jobs/<source>/<job>/status` on the MQTT
broker (format in `src/mowca/lan_jobs.py`); Mowca listens
(`src/mowca/lan_jobs.py`, `[lan_jobs]` settings; the announcer: `src/mowca/announce.py`).

| Timer / rule | Default | Setting | Meaning |
|---|---|---|---|
| Overdue | cadence x 1.5 + 15 min | fixed (cadence from each job's `--every`) | no finished run for this long = a problem ("no run since Sat 03:37"); a run still going this long = "still running since …" |
| Pause before telling | 3 s | `[announce] pause_s` / `--announce-pause-secs` | anything told unprompted mid-session waits until nobody has spoken for this long |
| Announcer check | every 1 s | fixed | how often waiting news is looked at |
| Startup settle | 5 s | fixed | first look only after the broker's retained statuses have arrived |
| Broker reconnect | 2 s .. 120 s backoff | fixed | a lost broker is retried quietly; the conversation never waits for it |

A problem is news **once**: announced keys (job + kind + run time) are kept in
`~/.mowca/lan-jobs-announced.json`, so a restart does not repeat them and the next
failure of the same job is new news. With a presence sensor, news found while
nobody is there waits for the arrival greeting.

## House facts (local + SSH)

Readings about the Pi and the LAN machines (`src/mowca/house.py`, allow-list
`tools.toml`, `[house]` settings).

| Timer / rule | Default | Setting | Meaning |
|---|---|---|---|
| Collector period | 60 s (up, temps, GPU), 300 s (disks, pool) | `every_s` per fact in `tools.toml` | how often each command runs in the background |
| Fresh enough | 90 s | `[house] fresh_s` / `--house-fresh-secs` | a question uses a reading tried this recently as it is |
| Lookup budget | 80 ms | `[house] budget_ms` / `--house-budget-ms` | a question waits at most this for older readings; a slower refresh finishes in the background, the turn goes on without it |
| Command timeout | 10 s | fixed | a background command is killed after this |
| SSH connect | 3 s | fixed | `ConnectTimeout`; kept-open connections (`ControlPersist` 600 s) make later commands ~30-50 ms |
| Problem confirm | 2 readings | fixed | a threshold crossed (`warn` in `tools.toml`) or a host not answering twice in a row is a problem |
| Stale mark | 3 x `every_s` | fixed | an older reading is given with "as of …" |
| Pause before a warning | 3 s | `[announce] pause_s` | the shared announcer: warnings wait for this much silence |

A problem is told **once** (key: fact + kind, or host + down, in
`~/.mowca/house-announced.json`) and stays told across restarts while it lasts;
once it clears, its next occurrence is news again. Only hosts with
`watch_down = true` (gpubox, the Spark) are announced when they stop answering; the
others are just "not reachable" when asked. Log: `house: readings added in N ms
— …` per question, `house: <host> not reachable (<ssh error>)` / `reachable
again` on changes.

## Deep answers (the Spark)

With the web (`src/mowca/web.py`, `[deep] web`): up to 6 tool calls a question (`WEB_STEPS`), a search ~0.7–0.9 s, a page ~0.3–0.5 s (10 s at most, 1.5 MB read at most, 3,500 characters kept), all inside `[deep] timeout_s`. Measured: 13 s (one search), 25 s (two searches and a page; a search and a page), 17 s with no search.

"Think it through: …", "ask the Spark …", "zastanów się …", or "yes" right after
the LLM offers to think it through (rarely) (`src/mowca/deep.py`, `[deep]`).

| Timer / rule | Default | Setting | Meaning |
|---|---|---|---|
| Acknowledgement | ~0.1-0.4 s | — | the LLM only says it will think it through; it does not answer |
| Spark answer | ~15-55 s measured (thinking on); ~3 s off | `[deep] thinking` / `--deep-thinking` | Qwen3 on the Spark reasons first, then writes up to four spoken sentences |
| Give up | 300 s | `[deep] timeout_s` / `--deep-timeout-secs` | then "the Spark took too long" is told instead |
| Longer answer | ~20 s after the short one (no thinking), ~350 words | fixed | for "know more": told a paragraph at a time; kept (last 20) in `~/.mowca/deep-answers.jsonl` |
| At once | 3 questions | `[deep] max_jobs` / `--deep-max-jobs` | a fourth is declined ("ask again a bit later") |
| Context | 10 exchanges | `[deep] context_turns` / `--deep-context-turns` | sent along, so "think that through" knows what "that" is |
| A promise, or "I don't know" | after the reply | fixed (`ThoughtKeeper`) | "I'll look into it" / "I'm checking…" with no job started, or "I don't know" to a factual question no note answered: the Spark is asked; a nudge ("try harder", ≤ 8 words) is skipped for the question before it |
| "Tell me more" / "yes" to "more?" | only while the previous reply was that answer (or ≥ 2 words of its text) | fixed (`delivered`) | otherwise the conversation's own "more" ("Where is Lodz" / "tell me more") |
| "Yes" to an offer | the very next message, ≤ 6 words, after a *question* offering it | fixed | "yes please", "tak, proszę"; anything longer is a normal turn; "yes" to the acknowledgement ("I'll think it through…") is not one, so the question is not sent twice |
| Pause before telling | 3 s | `[announce] pause_s` | shared announcer: one answer per pause, oldest first |
| Present for telling | session active, or anyone spoke in the last `[presence] quiet_s` (60 s) | — | otherwise held for the arrival greeting |
| Stuck "speaking" | 60 s | fixed | a start with no stop is dropped (log `activity: … reset`), so the pause can come |

While something waits to be told, the log says why once per change: `announce: 1
item(s) waiting — waiting for a pause (speaking: user)` or `— nobody present
(held for the arrival greeting)`.

Status: "are you still thinking?" gets the pending questions and how long so
far; "do you have the answer?" / "do you know?" gets a finished answer right
away, in that turn. The console display prints the hint "thinking on the Spark (N)" while any are
pending; on the matrix the yellow DGX bar shows it. If the person has left, the answer waits for the arrival greeting.
Answers live in memory only: a restart forgets questions still being thought
about. Log: `deep: #N sent to the Spark — …`, `deep: #N answered in 26 s` /
`failed after … (the Spark is not reachable)`.

## The conversation and the LLM's window

`src/mowca/history.py`, `[llm] context_tokens`.

| What | Value | Setting | Notes |
|---|---|---|---|
| Window per conversation | llama-server's n_ctx (32,768 recommended), less 2,048 for side requests when that leaves enough | `[llm] context_tokens` / `--llm-context-tokens` (0 = ask the server's /props) | the server's 4 slots share one cache: the screen text and the picks need room too (`SIDE`) |
| Fixed part | measured at startup (e.g. 4,364: prompt ~1,150 + 25 tools ~3,200) | — | the server's /tokenize, + 300 for the chat template |
| Budget | window − fixed − 1,200 (~2,630 at 8k; ~25,000 at 32k) | fixed (`RESERVE`) | past it: trimmed in one go to half the budget, at most 6,000 tokens (`TRIM_KEEP`) — re-read once at ~7,800 tokens/s, ≤ ~0.8 s |
| Time stamps | the full date on the first message of a day, then `[18:17]` / `[18:17, voice: Alex]` | fixed (`clock.py`) | stamps were half of the conversation's tokens; a trim gives the first message left the date back |
| Notes kept | on the latest 3 person messages | fixed (`KEEP_NOTES`) | older notes, Mowca's own prompts and tool results shortened |
| Estimate | 2.7 characters per token | fixed | measured: English 3.05, tools 3.6, Polish 2.7 |
| After an LLM error | usable again after 0.2 s; a full window: trimmed to a third and asked again, once | fixed | other errors said aloud at most once a minute |

## Exploring the machines (read-only accounts)

`src/mowca/explore.py`, `deploy/hosts/` (`[explore]`).

| What | Value | Setting | Notes |
|---|---|---|---|
| Account check | every 10 min until it answers | fixed (`PROBE_EVERY_S`) | `mowca-info`; then the machine's readings use the account too |
| Quick tool budget | ~4.2 s | fixed (`QUICK_BUDGET_S`) | under `[tools] timeout_s` (5 s); a slower `du` goes to the background and is told at the next pause |
| Folder index | nightly 05:35 (+ up to 10 min), 4 levels | systemd `mowca-index.timer` on the machine | idle I/O, nice 19; `--index` folders; answers say "as of …" |
| Index lookups cached | 1 h | fixed (`INDEX_FRESH_S`) | per search |
| A folder listing answers follow-ups | 5 min | fixed (`LISTING_FRESH_S`) | "check the one with Lightroom backups" |
| "Nothing is busy" | every process under 2 % CPU | fixed (`IDLE_CPU`) | kernel threads and `top` itself left out |
| Command limit on the machine | 60 s; `du`/`find` 15 min | `timeout_s` / `long_timeout_s` in `/etc/mowca-exec.json` | the whole pipeline is killed |
| Output limit | 64 KB on the machine; 3000 characters to the investigator | fixed | |
| Busiest processes | a 1 s `top` sample | fixed | CPU "now", not since boot |
| LAN sweep | ~2 s (254 pings of 1 s, at once), then 3 pings each | fixed | from the Pi; networks up to /22 |
| Investigator | up to 8 tool calls, then answers; gives up at `[deep] timeout_s` (300 s) | `[explore] max_steps` / `--explore-max-steps` | measured: 66 s for an 8-call folder question |

## Battery (Mowca's own)

The `mowca-battery` daemon samples the LTC2944 and saves its estimate; the voice
loop reads it (`src/mowca/power.py`, `[power]`, thresholds in `[battery]`).

| Timer / threshold | Default | Setting | Meaning |
|---|---|---|---|
| Daemon sample | 10 s | `[battery] sample_interval_s` | reading -> estimate -> `~/.mowca/battery-state.json` |
| Voice loop poll | 10 s | fixed (`power.STALE_S` 60 s) | reads that file; older than 60 s = "the daemon is not running" |
| Low warning | 15 % | `[battery] low_percent` | said once per discharge, while discharging |
| Almost-empty warning | 5 % (or the cutoff sag) | `[battery] critical_percent` | said once per discharge; covers "low" if both are due |
| Re-arm low / almost empty | charging, or 5 points above the threshold | fixed | a new discharge warns again |
| Fully charged | top anchor, either: the charger tapered to <= 0.8 A at >= 14.2 V and then **switched off** within 3 min (terminating chargers, like this one: 0.54 A at 14.3 V, then off); or a sustained taper <= 0.4 A at >= 14.2 V for 15 min (trickling chargers) | `[battery] term_a`, `term_window_s`; `full_v`, `taper_a`, `taper_secs` | said once per charge (not when it was already full as Mowca started); re-arms below 95 %; at most one top anchor per hour |
| Display gauge after a question | 30 s | fixed | `[battery] display = on_demand`; also shown while charging, full or low (`always` / `low_only` alternatives) |
| Cutoff | 11.9 V under load | `[battery] cutoff_v` | bottom anchor (once per discharge); then the spoken warning and, 20 s later, `poweroff_cmd` (cancelled if the charger comes) |
| What the SoC counts | the chip's charge register, every 10 s | `[battery] integrator = "chip"` | the Ah the LTC2944 counted since the sample before; the current samples drive the display, the taper detection and the voltage checks only (`"samples"` = current × time instead) |
| Current offset | +0.055 A | `[battery] current_offset_a` | added to every current sample (the example unit's, from a multimeter at eight currents, −0.7 to +4.9 A; calibrate your own, docs/BATTERY_ACCURACY.md) |
| Chip count offset | +0.030 A | `[battery] acr_offset_a` | added per hour to the chip's count — each tick and a filled gap (the example unit's: meter 35 mA, a full cycle closes at 25 mA) |
| Voltage floor | below 12.9 V under ≥ 0.2 A discharge | `[battery] v_floor`, `v_floor_load_a`; the table `battery.V_FLOOR` | the count may not say less than the voltage does (12.6 V → 8 %, 12.2 V → 3 %); only ever raises, logged as a `v-floor` event |
| Capacity relearn | at a bottom anchor after a clean top-to-bottom cycle (no blind gap, at least half the nameplate drawn) | `[battery] min_capacity_ah` 4.0 … `capacity_ah` × `capacity_max_ratio` 1.25 | capacity = Ah out since the top / (1 − `soc_floor`), up or down; outside the range it is logged and ignored |
| Counter ran out early | ≤ `critical_percent` while the voltage under load is still 0.4 V above the cutoff | fixed (`power.VOLTAGE_MARGIN`) | Mowca says the counter is behind and gives no time left, instead of "about three minutes left" |
| Charging after a held shutdown | the charger connects | — | clears the due shutdown and cancels the poweroff wait |

Warnings go through the shared announcer: the next 3 s pause, or the arrival
greeting if nobody is there. "Time left" is to the cutoff (`soc_floor` 2 %) at
the present draw. Until the first full charge the level is a voltage guess and
said as "about N percent" — only informative near the ends: on LiFePO4's flat
middle (12.95-13.35 V) it is "about 50 percent" (measured: 13.03 V was really
~61 %, the textbook curve said 23 %).

## Exact calculations and LLM tools

`src/mowca/calc.py` (`[calc]`) and `src/mowca/tools.py` (`[tools]`).

| Rule / timer | Value | Setting | Meaning |
|---|---|---|---|
| Rules (calc note) | every message, < 1 ms | `[calc] enabled` / `--calc` | arithmetic, unit conversion, world time, dates: the exact result is appended as `[Calculated exactly …]` before the LLM runs |
| Clearly asked, not computable | — | — | `[This asks for an exact calculation, but … — do not guess]` |
| "Now" | the Pi's clock, Europe/Dublin | — | the same clock as the time stamp; durations across a clock change counted in real hours |
| Units | Irish defaults | — | pint and gallon imperial, a cup 250 ml ("US cup" 240 ml) |
| Tool call | ~0.1–0.3 s extra before the first words | `[tools] enabled` / `--tools` | only when the rules missed and the LLM decides to call one |
| Tool timeout | 5 s | `[tools] timeout_s` / `--tools-timeout-secs` | a slower tool call is abandoned; the LLM says it couldn't |
| Warm-up | one tool call at startup (~0.3 s) | fixed | llama-server's first request with a tool set can take ~14 s |
| Recorded moments | kept 7 days | fixed (`calc.MARKS_KEEP_S`) | "record this moment" → `~/.mowca/time-marks.json`; survives the end of the conversation and restarts |
| Follow-ups | the message right after a calculation | — | "and in hours?", "what about Tokyo?" reuse the previous calculation |

Log: `calc: <kind> — <result>` per note, `tools: <name>(<args>) -> <result> (N ms)`
per call, `tools: warm-up tool call took N s` at startup.

## External sources (Wikipedia news)

`src/mowca/external.py` (the allow-list `external.toml`, `[external]`),
`src/mowca/wikipedia.py`, `src/mowca/headlines.py`.

| Timer / rule | Value | Setting | Meaning |
|---|---|---|---|
| Headline refresh | 30 min, and at startup | `refresh_s` in `external.toml` | Current events (today + 2 days) and In the news, fetched in parallel (~0.25 s from the Pi) — asking never waits for the Internet |
| Request timeout | 5 s | `timeout_s` in `external.toml` | a slower request fails; the last good copy is used |
| "As of …" | copies older than 3 h | fixed | headlines from an old copy are said with their time |
| Batch | 3 headlines | fixed | per question and per "yes"; never one already told this session |
| "Yes" to more | the very next message, ≤ 6 words | fixed | only right after "Are you interested in more news headlines?" |
| Detail prefetch | right after a headline is told | fixed | its article's lead is fetched then, so "more detail" does not wait |
| Session | presence session | — | what was told is forgotten when the session ends |

Log: `external: <source>.<endpoint> 200 in N ms (N KB)` per request (or `failed
after …`), `headlines: <kind> — <note>` per question.

## The weather

`src/mowca/weather.py` (`[weather]`), the source `[sources.weather]` in `external.toml`.

| Timer / rule | Value | Setting | Meaning |
|---|---|---|---|
| Reading | every 30 min, and at startup | `refresh_s` in `external.toml` (the loop: `weather.REFRESH_S`) | the regional forecast in words, the county's four days, the station's hourly observation — asking never waits |
| Old observation | older than 3 h | fixed (`STALE_S`) | said "as of …" |
| Wind | knots to km/h | fixed | worked out here, not by the LLM |
| Greeting | "hello", "good morning", the arrival greeting | — | a one-line note with the real weather, only if it mentions any |
| A place by name | ~0.3–0.4 s when first asked (the fast LLM names it, Met Éireann's point forecast is read); then kept | fixed (`weather.POINT_KEEP_S`, 30 min) | "the weather in Dingle": hourly for two days, then every few hours to ten days |
| Wording | — | — | the place ("in Cork"), never the station; the source not said |


## The news archive

`src/mowca/newsarchive.py` (`[news]`), the sources (`kind = "news"`) in
`external.toml` (in the example config CorkBeo and RTÉ).

| Timer / rule | Value | Setting | Meaning |
|---|---|---|---|
| Feed reading | every 15 min per source, and at startup | `refresh_s` in `external.toml` | CorkBeo's news feed holds ~29 hours of items, RTÉ's main feed ~21 (its Munster feed ~20 days): read less often and items are missed |
| Gap between background requests | CorkBeo 10 s, RTÉ 5 s | `min_interval_s` in `external.toml` | CorkBeo's robots.txt crawl delay; a request the person is waiting for goes at once |
| Article read for the summary | new Cork items under 48 h old, from sources with `read_articles` | fixed (`FETCH_BODY_HOURS`) | RTÉ: `on_request` — an article only when the person asks for its details, never ahead; a paywalled site: never the page |
| Indexing | right after reading; ~1–8 s an item on the Spark | `[news] index_with` | an unreachable indexer: tried again next round; a bad reply: up to 3 tries, then left unindexed (still searchable by its words) |
| Full detail | today and yesterday | fixed (`DETAIL_DAYS`) | the summary is said |
| Headlines with the gist | 2–7 days | fixed (`HEADLINE_DAYS`) | |
| Mentions | older than 7 days | — | headline, date, place; a free article is read again if asked about |
| Summary kept | 7 days | fixed (`SUMMARY_KEEP_DAYS`) | then dropped |
| Gist kept | 30 days | fixed (`GIST_KEEP_DAYS`) | then dropped; headline, description, places, topics, dates and link stay for good |
| Batch | 3 items (5 headlines, 8 mentions) | fixed | per question and per "yes" |
| Between headlines | 1.2 s of silence, after each one is spoken | `[news] headline_pause_s` / `--news-headline-pause` | `pacer.py`: one line a headline, its key words on the matrix; the first starts once the LLM has written it whole (~0.2–0.27 s into the reply, ~0.1 s later than unpaced); a reply without key words is paced by sentence |
| Greeting news | off by default; when on: the last 24 h, told once: Cork news from importance 3, Irish and world from 4 | `[news] greeting` | one or two items in one sentence; never at a pause |
| Event dates | within 400 days of the item | fixed | further = refused as a misreading |
| Session | presence session | — | what was told is forgotten when the session ends; the archive stays |

Log: `newsarchive: N new item(s); M in the archive`, `newsarchive: #N indexed — gist |
topics | when | importance`, `newsarchive: <kind> — <note>` per question.

## End of turn (voice loop)

When has the person finished speaking? Silero VAD notices a pause; then the
`[turn] detector` decides (`src/mowca/turns.py`):

- **`smart_turn`** (default): Smart Turn v3.2, local on the Pi, looks at up to
  8 s of audio — intonation and rhythm, not words — and says COMPLETE (the turn
  ends) or INCOMPLETE (keep listening; asked again at the next pause).
- **`silence`**: a fixed wait after the pause ends the
  turn, finished sentence or not. For comparing with Smart Turn.

| Timer | Default | Setting (config / flag) | Meaning |
|---|---|---|---|
| VAD start | 0.1 s | `[vad] start_secs` / `--vad-start-secs` | speech needed before a turn starts |
| VAD stop | 0.2 s | `[vad] stop_secs` / `--vad-stop-secs` | a pause this long asks the detector whether the turn is over |
| Barge-in gate | RMS 1000 | `[audio] interrupt_rms_threshold` / `--interrupt-rms` | while Mowca speaks, quieter mic frames are dropped (its own echo). On the ASR beam: echo peaks ~300–900, a voice ~1,100–3,000; 600 let Mowca interrupt itself. The `barge-in:` line flags a reply whose loudest frame came within 85% of it |
| Barge-in hold | 300 ms | `[audio] barge_in_hold_ms` / `--barge-in-hold-ms` | a frame over the gate lets the next 300 ms through, so the whole word reaches the VAD; interrupted ~0.09 s after the first loud frame |
| Barge-in steady voice | 5 frames over RMS 1500 within 0.3 s | `[audio] barge_in_steady_rms` / `--barge-in-steady-rms`, `barge_in_steady_frames` / `--barge-in-steady-frames` | also opens the gate: a voice that never peaks over the gate but stays steadily above the echo (measured at amp volume 8: a voice 1,100–2,600, the echo's p99 ~1,260); the frames held back meanwhile (up to 15) are let through with it |
| The board (XVF3800) | the ASR beam, double-talk 13 | `[audio] board_output`, `board_dtsensitive` | set at every start over USB (it forgets at power-off): its processed output suppressed a voice ~100× while Mowca spoke (`src/mowca/board.py`) |
| Smart Turn safety net | 3.0 s | `[turn] max_silence_s` / `--turn-max-silence-secs` | `smart_turn` only: silence that ends the turn even if Smart Turn keeps saying "not finished" |
| Silence wait | 0.6 s | `[turn] silence_s` / `--turn-silence-secs` | `silence` only: wait after the VAD pause; the turn ends after `stop_secs` + this (0.8 s) |

Hysteresis: none beyond these — any speech during a wait cancels it and the
turn continues. In the log: `turn: smart_turn v3.2 …` at startup, then
`End of Turn result: EndOfTurnState.INCOMPLETE / COMPLETE` per pause, and
`End of Turn complete due to stop_secs` when the safety net fires.

## Counting out loud

`src/mowca/counting.py` — before the LLM, which never sees a count.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Piece | 20 numbers | fixed (`CHUNK`) | spoken one after the other; the next once the last was spoken |
| Ask first | longer than ~60 s spoken | fixed (`CONFIRM_S`) | "That's 1000 numbers, about 21 minutes — shall I start?" |
| Too long | over 20,000 numbers | fixed (`MAX_NUMBERS`) | refused: a smaller range or bigger steps |
| A piece not reported spoken | 30 s | fixed (`STOP_WAIT_S`) | carry on anyway |

## Irish, said in an Irish voice

`src/mowca/irish.py` (optional, `[irish]`) — before the LLM; abair.ie says the Irish.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Follow-ups | 3 min after an Irish answer | fixed (`FOLLOW_S`) | "again", "slower", "are you sure?" / "check again" / "that's not right" (the Spark checks it) |
| Slower | speakingRate 1.5 | fixed (`SLOW_RATE`) | abair.ie's rate: above 1 is slower (1.11 s -> 1.57 s for "Go raibh maith agat") |
| The lead-in not reported spoken | 20 s | fixed (`STOP_WAIT_S`) | the Irish is played anyway |
| abair.ie | 8 s | `timeout_s` in `[sources.abair]` | then "I couldn't reach the Irish voice — it's written …" |
| The fast LLM's translation | 6 s | fixed | the Spark's: 40 s. In practice (thinking off): idle, median 0.53 s, up to 1.0 s (longer phrases and the first request after a pause slower); with 1-2 deep answers running on it, median 0.9-1.0 s, up to 1.3 s; the fast LLM: ~0.1 s |
| The lead-in | said at once, while the Irish is worked out | — | Kokoro takes 2-4 s to say "In Irish, thank you is:"; the Spark and abair.ie together ~0.6-1.6 s, so Neasa follows with no wait; Irish given (fadas, tS, bhf, "go raibh") is never translated |
| Kept answers | 64 (text, speed) | fixed (`CACHE`) | "again" never asks abair.ie twice |

## Who is speaking (speaker recognition)

`src/mowca/voices.py`, `[voices]` — the voice in the time stamp, worked out on the Pi
while STT runs.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Named | cosine similarity ≥ 0.5 | `threshold` / `--voices-threshold` | else `voice: unknown` |
| Clear margin | best beats the runner-up by 0.05 | fixed (`MARGIN`) | otherwise the last speaker is kept if the voice is still most like them (`TIE` 0.02) |
| Long enough | 0.8 s of speech | `min_seconds` / `--voices-min-seconds` | shorter: the last speaker, or `voice: can't tell (too short)` |
| A short turn, still named | ≥ 0.5 s, score ≥ 0.4, margin ≥ 0.2 | fixed (`SHORT_MIN_S`, `SHORT_BEST`, `SHORT_MARGIN`) | a clear "yes" from a known voice |
| Just under the threshold | best ≥ 0.45 and far ahead | fixed (`CLEAR_BEST`) | a longer turn is named anyway |
| The last speaker kept | 2 min | fixed (`KEEP_S`) | a short turn not named keeps the last name this long |
| Chunking | 3 s pieces while the person talks; a tail < 0.5 s dropped | fixed (`CHUNK_S`, `LAST_CHUNK_MIN_S`) | embedded as the speech comes, so the stamp waits at most 80 ms (`WAIT_S`) |
| The last chunk | waits 0.15 s for Smart Turn | fixed (`voices.HOLD_S`) | Smart Turn takes ~130 ms to end the turn |
| The least the model is given | 0.1 s | fixed (`EMBED_MIN_S`) | a lone tail shorter than this is nothing — the model has no frames for under 25 ms and gave an empty vector, which would lose the turn; the stamper also goes on without a voice if working it out fails |
| Speech that became no message | 8 s | fixed (`STALE_S`) | a noise the VAD heard is forgotten |

## Remembered facts

`src/mowca/memory.py`, `[memory]` — "remember that…", asked back, kept on yes.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| "— right?" left unanswered | 120 s | fixed (`ASK_S`) | the proposal is dropped; the next "yes" means something else |
| In the system prompt | up to 30 pinned facts | fixed (`MAX_PINNED`) | the rest come up with their subject, as a note |
| Refreshed | when a conversation starts | — | the prefix cache holds within one |

## Heard in passing (the journal)

`src/mowca/journal.py`, `[journal]` — talk in the room, summarised by the Spark when free.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| A stretch is over | 600 s with nothing said | `quiet_s` / `--journal-quiet` | then it is summarised: who said what, and the facts heard |
| Longest stretch | 3600 s | `max_span_s` / `--journal-max-span` | a longer one is summarised in parts |

## Polish through the translator

`src/mowca/translate.py`, `[translate]` — only under the optional, experimental
`--language pl` (off by default; deploy/bielik/README.md).

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Per sentence | 4 s | `timeout_s` / `--translate-timeout` | a sentence not translated by then is said in English |

## Background research

`src/mowca/doubt.py`, `[background]` — after a reply the fast LLM wrote from memory.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Rule filter | < 1 ms, after the reply | fixed | timely, factual or hedged replies only; rules' answers, small talk, the machines and news lists skipped |
| Side check | the fast LLM, 120 tokens, 6 s at most (~130–320 ms seen) | fixed | would research change the answer, and what to research |
| Mode | `shadow` in the sample config | `mode` / `--background` | `shadow`: logged only (`~/.mowca/background-research-shadow.jsonl`); `on`: the Spark checks it |
| Research (mode on) | only while the Spark is free; one at a time; 6 an hour | fixed (`PER_HOUR`) | dropped the moment a person asks the Spark for anything; 6 exchanges of context (`CONTEXT_TURNS`) |
| Told | at the next pause, only a correction | — | "AGREED" is kept to itself; a failed check too |

## Stopping work sent off

`src/mowca/deep.py` (`StopInjector`), `src/mowca/llmstream.py`
— "stop thinking it through", "don't look it up".

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| "Never mind" / "forget it" | right after Mowca said it was thinking or checking | fixed | stops the latest job; otherwise not a stop at all |
| Closing the request | up to 5 s | fixed (`llmstream.STOP_WAIT_S`) | the stream to llama-server is closed at the next chunk, so the slot is freed; the cancellation waits for that |
| A measurement | never stopped | — | "how big is /srv?" under way is not thinking |

## Timers and alarms

`src/mowca/timers.py`, `[timers]` — "set a timer for 10 minutes", "wake me at 7".

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| A timer | 1 s to a week, to the second | the person (`timers.TIMER_MAX_S`) | up to 8, each named after who set it by voice and their count ("Alex's Timer 2"); the countdown on the screen when nothing else is |
| Ringing | every 15 s, 4 times | `[timers] ring_every_s`, `ring_times` | a chime and one sentence; stops when someone speaks or says stop |
| The countdown's last minute | 60 s | fixed (`panel.LAST_MINUTE_S`) | back over the screensaver |
| A missed alarm or timer | told within 12 h of it | fixed (`timers.MISSED_ALARM_S`) | once, at the next start; older ones dropped |
| "Set a timer" — "for how long?" | 60 s | fixed (`timers.PENDING_S`) | the next message with a duration or a time is the answer |
| "And another one for 5 minutes" | 2 min after a timer was set | fixed (`timers.ANOTHER_S`) | "another one", "one more", "a second one", "and one" with a duration is another timer; without a duration, or later, it is the music's ("next track") |

## Music while idle

`src/mowca/music.py`, `[music]` — tracks from gpubox, mixed into Mowca's own output.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Music comes on | the screensaver's delay (`[display] saver_after_s`, 60 s) of nothing on the screen and no turn open | `[music] enabled`; `fade_in_s` 8 s | fades in; "play some music" skips the wait and fades in over 2 s once the turn is over — the conversation's turn (activity board), not the screen, which the answer caption holds for 20 s |
| Music goes | a turn opens (a voice, Mowca speaking) | `[music] fade_out_s` 0.7 s | the track is paused, not lost |
| Music back after a conversation | 4 s after the turn is over | fixed (`music.RESUME_S`) | a track cut by a voice returns a few seconds after any conversation ends — words or a false start alike — fading in over 2 s; the screensaver's delay is only for the first start |
| The music's title across the screen | 20 px/s, once (a 40-character title: ~20 s) | fixed (`music.TICKER_PX_S`) | when a track starts sounding and for "what's playing?"; in place of the screensaver, not counted as anything going on, so the saver is back at once; the volume is captioned 20 s ("Vol 35%") when set or asked |
| The music's volume | a level 0–100: 100 full scale, half a decibel a point (`music.DB_PER_POINT`), 0 silence; "louder" / "quieter" 10 points = 5 dB (`LEVEL_STEP`), "much" 20; "quieter" stops at 10 (`LEVEL_FLOOR`), "mute" is 0 | `[music] volume` to start (75), then by voice; remembered in `~/.mowca/music.json` | a change of level is applied over 0.5 s while the music is up |
| The music's room check | 4 Hz | fixed (`music.STEP_S`) | idle time read from the panel's clock (else the activity board) |
| A track's buffer | 20 s ahead | fixed (`music.BUFFER_S`) | PCM from gpubox over ssh; the next track opened while one plays; a decoder must send within 10 s (`music.OPEN_TIMEOUT_S`) |
| The track list | refreshed when older than a day | fixed (`music.INDEX_MAX_AGE_S`) | `~/.mowca/music_index.txt`; the last 50 tracks are not picked again |

## Exchange rates, dictionaries, provenance

`src/mowca/currency.py`, `src/mowca/japanese.py`, `src/mowca/gaeilge.py` (the dictionaries are optional, off by default), `src/mowca/provenance.py`.

| Rule | Value | Setting | Meaning |
|---|---|---|---|
| Exchange rates | every 3 h | fixed (`currency.REFRESH_S`); the source's `refresh_s` | the ECB publishes once a working day; the last copy is kept and its date said |
| The Japanese and Irish dictionaries | rebuilt weekly, between 02:00 and 06:00 | fixed (`japanese.REFRESH_S`, `gaeilge.REFRESH_S`, `NIGHT`) | the EDRDG, KanjiVG, BuNaMo, Wiktionary and Tatoeba files; the old copy is used until the new one is built |
| "What did you use for that?" | answers of the last 15 min | fixed (`provenance.RECENT_S`) | the record of what each answer was built from; the same question within 60 s is the same entry (`SAME_TURN_S`) |

## The LED matrix (docs/DISPLAY.md)

`src/mowca/activity.py` (status strip), `src/mowca/screen.py` (the short answer),
`src/mowca/display.py` (`[display]`).

| Timer | Value | Setting | Meaning |
|---|---|---|---|
| Drawing | 20 Hz | fixed (`display.FPS`) | the strip and the screen are redrawn from an asyncio task |
| Flashing | 4 Hz | fixed (`activity.FLASH_HZ`) | a stage at work |
| Shortest flash | 0.35 s | fixed (`activity.PULSE_S`) | work too brief to see still shows |
| Turn end | 0.4 s of every stage idle, after the LLM ran and Mowca stopped speaking | fixed (`activity.FINISH_IDLE_S`) | "done" turns green |
| Strip hold | 3 s | fixed (`activity.HOLD_S`) | then the strip clears |
| Noise | no transcription 2.5 s after VAD | fixed (`activity.FALSE_START_S`) | the turn clears quietly |
| Whisper's stock phrase from a noise | speech under 0.65 s | fixed (`replies.SHORT_S`) | "Thank you.", "Bye.", "Thanks for watching" and the like from so short a turn are dropped (`NoiseFilter`), as "You" is at any length — otherwise music or Mowca's own tail makes turns that fade the music out and have the LLM answer the air |
| What was just running | 90 s after it finished | fixed (`activity.RECENT_S`) | "what were you checking?" after the red bar stopped (busy.py) |
| The short answer | until the next question, at most 20 s | fixed (`screen.SHOW_S`) | its summary request times out after 5 s |
| Screensaver | after 60 s with no turn and nothing on the screen | `[display] saver_after_s` (`--display-saver-after`); `saver` on/off | one centred block — the time, then the weather outside (temperature, an icon for the sky, from the latest Met Éireann observation) — drifting about a pixel every two seconds and bouncing off the edges (`saver.SPEED`), so no LED burns in; anything happening takes the screen back at once |
| Brightness gauge | 6 s, or until the next turn | `brightness.GAUGE_S`; the ladder `brightness.LEVELS` 5, 10, 25 … 100; `[display] brightness` is the default and "normal" | shown when the screen is told to be brighter or dimmer: every level as a mark, filled to the one set; the level is remembered in `~/.mowca/brightness.json` |
| A colour, writing, an emoji, a flag, a number in its bases | 30 s | fixed (`colours.SHOW_S`, `glyphs.SHOW_S`) | asked for by name ("show me coral", "the Japanese for water", "255 in hex"); no caption over it |
| "Show it again", "even darker", "this in kana" | 5 min after what was shown | fixed (`glyphs.RECENT_S`) | follow-ups about the last colour or writing |
