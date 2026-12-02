"""Music while idle: tracks from a folder on gpubox, fading in
when the screensaver has come on and out the moment someone speaks; switched on and off
by voice.

The constraint: everything Mowca plays must leave through the
reSpeaker's own output — the echo-cancellation reference — or the board hears the music
as a person and barge-in breaks. So the music is not a second player on the sound card:
it is Pipecat's output-transport *mixer* (`Player`, a BaseAudioMixer). While nothing is
spoken the transport keeps writing 20 ms chunks and asks the mixer to fill them; while
Mowca speaks it asks the mixer to blend into the speech frames. Both go down the one
ALSA path.

The decoding is gpubox's: `ssh gpubox ffmpeg … -f s16le -ar 48000 -ac 1 -` streams
raw PCM (96 kB/s) into a buffer on the Pi (`Stream`); the Pi has no decoder and should
not spend its CPU on one. The next track is opened while the current one plays. The
track list (`Library`) is one `find` over the same link, cached for a day.

When to play (`Player.step`, four times a second): the first time, when the screen has
been idle — nothing shown, no turn open — for the screensaver's delay, and nobody has
switched the music off. A voice (the VAD opens a turn) or Mowca's own speech fades it
out in FADE_OUT_S; the track is paused, not lost, and it is back RESUME_S after the
conversation is over (the activity board's turn, not the screen, which the answer
caption holds for 20 s) — Alex asked for a few seconds, not the screensaver's minute.
The first fade-in is slow because that is also what keeps the AEC
adapting gradually (it attenuated the first seconds of speech when music and speech
started together).

By voice (`MusicKeeper`, a rule before the LLM, answered here like timers): "play some
music" (on, and playing now), "stop the music" / "music off", "skip" / "next track",
"what's playing?", "music louder" / "quieter". Nothing here calls an LLM; the mix is one
numpy add per 20 ms chunk.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import random
import re
import shlex
import time
from collections.abc import Callable
from pathlib import Path

from mowca.announce import MOWCA_DIR

RATE = 48000                 # the transport's output rate with music on (speech is resampled)
CHUNK_S = 0.02
BUFFER_S = 20.0              # PCM kept ahead per track; the ssh pipe holds the rest back
FADE_IN_S = 8.0
FADE_OUT_S = 0.7
FADE_NOW_S = 2.0             # "play some music": in sooner than when the saver brings it
STEP_S = 0.25                # how often the player looks at the room
RESUME_S = 4.0               # a track cut by a voice is back this long after the talk is over
INDEX_MAX_AGE_S = 24 * 3600
INDEX_TIMEOUT_S = 60.0
OPEN_TIMEOUT_S = 10.0        # ffmpeg over ssh must have started sending by then
RECENT_TRACKS = 50           # not played again soon
# The volume is a level, 0-100, on a decibel ladder: 100 is full scale, each point half
# a decibel down from it (50: -25 dB, 75: -12.5 dB), 0 is silence. A step ("louder") is
# 10 points, 5 dB — a change anyone hears, the same at every level; "much" is two.
# Amplitude percentages were not that ("Louder!" took 2 % to 3 % — nothing
# heard; "75 %" was refused for a 60 % ceiling; 1 % and 100 % were asked for and refused).
LEVEL_DEFAULT = 75
LEVEL_STEP = 10
LEVEL_FLOOR = 10             # "quieter" stops here; "mute" is 0
DB_PER_POINT = 0.5
VOLUME_PATH = MOWCA_DIR / "music.json"   # the level, remembered across restarts
INDEX_PATH = MOWCA_DIR / "music_index.txt"
TICKER_PX_S = 20.0           # the title runs across the screen at this many pixels a second
SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5")
STARVED_LOG_S = 30.0         # buffer underruns are logged at most this often


# ------------------------------------------------------------------ the library ----

# File names on the music machine are bytes; some are Latin-1, not UTF-8 ("Caída Desde Un
# Árbol" came back with replacement characters and the file could not be opened).
# Paths are kept as Python keeps them — UTF-8 with surrogate escapes, so the exact
# bytes go back out in the ssh command — and only made readable for saying and logging.
ENCODING = ("utf-8", "surrogateescape")


def readable(path: str) -> str:
    """A path for people: a Latin-1 name read as such, the rest as it is."""
    raw = path.encode(*ENCODING)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def amplitude(level: int) -> float:
    """The gain for a level: 100 is 1.0, 0 is silence, half a decibel a point between."""
    level = max(0, min(100, int(level)))
    return 0.0 if level == 0 else 10 ** ((level - 100) * DB_PER_POINT / 20)


def level_of(gain: float) -> int:
    """The level for a gain (the config's old 0-1 numbers; Pipecat's mixer settings)."""
    if gain <= 0:
        return 0
    return max(0, min(100, round(100 + 20 * math.log10(min(1.0, gain)) / DB_PER_POINT)))


def describe(path: str, root: str = "") -> str:
    """"Smoking Shiva — Psyduction" from
    ".../from_ektoplazm/SmokingShiva/04 - Smoking Shiva - Psyduction.mp3": the file's
    "NN - Artist - Title" when it has one, else the first folder under the root and the
    file's stem."""
    path, root = readable(path), readable(root)
    under = bool(root) and path.startswith(root)
    rel = path[len(root):].strip("/") if under else path
    parts = [p for p in rel.split("/") if p]
    stem = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", parts[-1]) if parts else path
    m = re.match(r"^\s*(?:\d{1,3}\s*[-._)]\s*)?(?P<artist>[^-]{1,60}?)\s+-\s+(?P<title>.{1,80})$",
                 stem)
    if m:
        return f"{m.group('artist').strip()} — {m.group('title').strip()}"
    title = re.sub(r"^\s*\d{1,3}\s*(?:[-._)]\s*|\s+)", "", stem).strip() or stem
    folder = (parts[0] if under else parts[-2]) if len(parts) > 1 else ""
    artist = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", folder)
    return f"{artist} — {title}" if artist else title


class Library:
    """The tracks on the music machine: one `find` over ssh, cached in INDEX_PATH.

    `folder` holds the music; `hot_folder`, when set, is a copy of it on a disk that never
    sleeps (deploy/hotcache/) and is played instead, so that music does not spin up the
    archive disks. With the copy gone or empty, `folder` plays: slower to
    start, nothing lost."""

    def __init__(self, host: str, folder: str, path: Path | None = None,
                 log: Callable[[str], None] | None = None, max_age_s: float = INDEX_MAX_AGE_S,
                 hot_folder: str = ""):
        self.host, self.folder = host, folder.rstrip("/")
        self.hot = hot_folder.rstrip("/")
        self._path = INDEX_PATH if path is None else path
        self._log = log or (lambda m: None)
        self._max_age = max_age_s
        self.tracks: list[str] = []
        self._recent: list[str] = []
        self._looked_hot = False              # asked for the copy since starting
        self._expired = False
        self._load()

    def _on_hot(self) -> bool:
        return bool(self.hot and self.tracks and self.tracks[0].startswith(self.hot + "/"))

    def _load(self) -> None:
        try:
            lines = self._path.read_bytes().decode(*ENCODING).splitlines()
        except OSError:
            return
        self.tracks = [ln for ln in lines if ln.strip()]

    def stale(self, now: float | None = None) -> bool:
        try:
            age = (now if now is not None else time.time()) - self._path.stat().st_mtime
        except OSError:
            return True
        if self._expired or not self.tracks or age > self._max_age:
            return True
        # a list saved before there was a copy, or while it was gone: asked once a run,
        # then once a day like any list — a `find` on the archive disk for every track
        # is what the copy is there to avoid
        return bool(self.hot) and not self._looked_hot and not self._on_hot()

    def expire(self) -> None:
        """Tracks from the copy would not open: perhaps it is gone. Look again."""
        if self._on_hot():
            self._expired = True

    async def _find(self, folder: str) -> list[str] | None:
        """The tracks under a folder on the machine; None when that cannot be read."""
        cmd = [*SSH, self.host, "find", shlex.quote(folder), "-type", "f", "-iname", "'*.mp3'"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(proc.communicate(), INDEX_TIMEOUT_S)
        except (OSError, TimeoutError) as exc:
            self._log(f"music: the track list could not be read from {self.host} ({exc})")
            return None
        if proc.returncode != 0:
            self._log(f"music: the track list could not be read from {self.host} — "
                      f"{err.decode(errors='replace').strip()[:120] or f'exit {proc.returncode}'}")
            return None
        return [ln for ln in out.decode(*ENCODING).splitlines() if ln.strip()]

    async def refresh(self) -> int:
        """The list again from the machine, from the copy when it has tracks; the old list
        stays when that fails."""
        self._looked_hot, self._expired = True, False
        tracks = await self._find(self.hot) if self.hot else None
        folder = self.hot
        if not tracks:
            if self.hot:
                self._log(f"music: no tracks in the copy {self.hot}, reading {self.folder}")
            tracks, folder = await self._find(self.folder), self.folder
        if tracks is None:
            return len(self.tracks)
        if tracks:
            self.tracks = tracks
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_bytes(("\n".join(tracks) + "\n").encode(*ENCODING))
            except OSError as exc:
                self._log(f"music: the track list was not saved ({exc})")
        self._log(f"music: {len(self.tracks)} tracks under {folder} on {self.host}")
        return len(self.tracks)

    def pick(self) -> str | None:
        """A track at random, not one of the last RECENT_TRACKS."""
        if not self.tracks:
            return None
        fresh = [t for t in self.tracks if t not in self._recent] or self.tracks
        track = random.choice(fresh)
        self._recent.append(track)
        del self._recent[:-RECENT_TRACKS]
        return track

    def describe(self, path: str) -> str:
        on_hot = self.hot and path.startswith(self.hot + "/")
        return describe(path, self.hot if on_hot else self.folder)


# ------------------------------------------------------------------ one track ----

def ffmpeg_command(host: str, path: str, rate: int = RATE) -> list[str]:
    """Decode on the music machine, PCM over ssh: 16-bit mono at the transport's rate."""
    return [*SSH, host, "ffmpeg", "-nostdin", "-v", "error", "-i", shlex.quote(path),
            "-f", "s16le", "-ar", str(rate), "-ac", "1", "-"]


class Stream:
    """One track's PCM, read ahead into a buffer; `take()` never waits — short of data it
    gives silence and counts the shortfall."""

    def __init__(self, path: str, command: list[str], rate: int = RATE,
                 buffer_s: float = BUFFER_S, log: Callable[[str], None] | None = None):
        self.path, self._command = path, command
        self._limit = int(rate * 2 * buffer_s)
        self._log = log or (lambda m: None)
        self._buf = bytearray()
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self.ended = False            # the decoder is done (or failed) and sent its last byte
        self.failed = ""
        self.starved = 0              # bytes of silence handed out for want of data
        self._has_data = asyncio.Event()
        self._room = asyncio.Event()
        self._room.set()
        self.started = False

    async def open(self) -> bool:
        """Start the decoder; True once the first bytes are in (within OPEN_TIMEOUT_S)."""
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._command, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
        except OSError as exc:
            self.failed, self.ended = str(exc), True
            return False
        self._task = asyncio.create_task(self._read())
        try:
            await asyncio.wait_for(self._has_data.wait(), OPEN_TIMEOUT_S)
        except TimeoutError:
            if not self.ended:
                self.failed = "no sound within the time allowed"
            await self.close()
            return False
        self.started = not self.failed
        return self.started

    async def _read(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while True:
                await self._room.wait()
                data = await self._proc.stdout.read(32768)
                if not data:
                    break
                self._buf.extend(data)
                self._has_data.set()
                if len(self._buf) >= self._limit:
                    self._room.clear()
            err = b""
            if self._proc.stderr is not None:
                with contextlib.suppress(Exception):
                    err = await asyncio.wait_for(self._proc.stderr.read(), 2.0)
            code = await self._proc.wait()
            if code not in (0, None) and not self._buf and not self.started:
                self.failed = err.decode(errors="replace").strip()[:160] or f"exit {code}"
            elif code not in (0, None):
                self._log(f"music: the decoder of {self.path!r} ended with {code}"
                          + (f" — {err.decode(errors='replace').strip()[:120]}" if err else ""))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a broken pipe, a lost link: the track ends
            if not self.started:
                self.failed = str(exc)
        finally:
            self.ended = True
            self._has_data.set()

    def take(self, n: int) -> bytes:
        """The next n bytes of PCM; what is missing is silence."""
        got = bytes(self._buf[:n])
        del self._buf[:n]
        if len(self._buf) < self._limit // 2:
            self._room.set()
        if len(got) < n:
            if not self.ended:
                self.starved += n - len(got)
            got += b"\x00" * (n - len(got))
        return got

    @property
    def over(self) -> bool:
        return self.ended and not self._buf

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._proc.wait(), 2.0)
        self.ended = True


# ------------------------------------------------------------------ the player ----

try:
    from pipecat.audio.mixers.base_audio_mixer import BaseAudioMixer
    from pipecat.frames.frames import MixerEnableFrame, MixerUpdateSettingsFrame
except ModuleNotFoundError:  # pragma: no cover — no pipecat: the player still works
    class BaseAudioMixer:  # type: ignore[no-redef]
        pass

    MixerEnableFrame = MixerUpdateSettingsFrame = ()  # type: ignore[assignment,misc]


class Player(BaseAudioMixer):
    """The music in Pipecat's output: what plays, how loud, fading in and out."""

    def __init__(self, library: Library, volume: float = LEVEL_DEFAULT, after_s: float = 60.0,
                 fade_in_s: float = FADE_IN_S, fade_out_s: float = FADE_OUT_S,
                 idle_s: Callable[[], float | None] | None = None,
                 open_stream: Callable[[str], Stream] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str], None] | None = None, enabled: bool = True,
                 show: Callable[[str, object], None] | None = None,
                 path: Path | None = None):
        self.library = library
        self.show = show                      # display.show_ticker: the title across the screen
        self._shown = ""                      # the title last run across
        self._drawing: asyncio.Future | None = None
        self._closing: asyncio.Future | None = None    # a skipped track's decoder going
        self._path = path                     # VOLUME_PATH: the level remembered; None: not
        self.level = level_of(volume) if volume <= 1.0 else int(volume)   # the config's
        self.unmuted = self.level or LEVEL_DEFAULT                        # … or remembered
        self._remembered()
        self.after_s, self.fade_in_s, self.fade_out_s = after_s, fade_in_s, fade_out_s
        self.idle_s = idle_s                  # display.idle_seconds: nothing on, no turn open
        self._open = open_stream or (lambda p: Stream(p, ffmpeg_command(library.host, p)))
        self._clock, self._log = clock, log or (lambda m: None)
        self.enabled = enabled                # switched on (by config or by voice)
        self.wanted = False                   # the room is idle: music should sound
        self.now = False                      # "play some music": at once, not after the delay
        self.rate = RATE
        self.gain = 0.0                       # the level being applied, 0..volume
        self.target = 0.0
        self._rate_per_s = 0.0
        self.current: Stream | None = None
        self.next: Stream | None = None
        self._opening: asyncio.Task | None = None
        self._starved_said = -1e9
        self._quiet_since: float | None = None
        self._stopped = False
        self.played = 0                       # tracks started
        self._cut = False                     # faded out for a voice while it played

    @property
    def title(self) -> str:
        """What is playing, for "what's playing?": the current track's, never kept apart
        from it — a skip cut off by an interruption had cleared it with the track playing
        on, and every note after told the LLM nothing had started."""
        return self.library.describe(self.current.path) if self.current is not None else ""

    @property
    def volume(self) -> float:
        """The gain the mixer applies at full fade: the level's amplitude."""
        return amplitude(self.level)

    def _remembered(self) -> None:
        if self._path is None:
            return
        try:
            kept = json.loads(self._path.read_text())
            self.level = max(0, min(100, int(kept["volume"])))
            self.unmuted = max(1, min(100, int(kept.get("unmuted") or self.level
                                                   or LEVEL_DEFAULT)))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def set_level(self, level: int) -> int:
        """The level, 0-100, applied now (over half a second when the music is up) and
        remembered; a level above 0 is also what "unmute" returns to."""
        self.level = max(0, min(100, int(level)))
        if self.level:
            self.unmuted = self.level
        if self.wanted:
            self.fade(True, 0.5)
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps({"volume": self.level, "unmuted": self.unmuted}))
            except OSError as e:
                self._log(f"music: the volume could not be remembered — {e}")
        return self.level

    # -- the transport's side (BaseAudioMixer) ------------------------------------------
    async def start(self, sample_rate: int) -> None:
        self.rate = sample_rate
        self._log(f"music: the mixer is on at {sample_rate} Hz")

    async def stop(self) -> None:
        self._stopped = True
        for s in (self.current, self.next):
            if s is not None:
                await s.close()
        self.current = self.next = None

    async def process_frame(self, frame) -> None:
        if isinstance(frame, MixerEnableFrame):
            self.enabled = bool(frame.enable)
        elif isinstance(frame, MixerUpdateSettingsFrame):
            vol = frame.settings.get("volume")
            if vol is not None:                       # Pipecat's 0-1 gain
                self.set_level(level_of(float(vol)))

    async def mix(self, audio: bytes) -> bytes:
        """The transport's chunk (speech, or silence) with the music under it."""
        if self.gain <= 0.0 and self.target <= 0.0:
            return audio
        stream = self.current
        if stream is None or (not stream.started):
            return audio
        import numpy as np

        n = len(audio) // 2
        music = np.frombuffer(stream.take(n * 2), dtype=np.int16).astype(np.float32)
        if stream.starved and self._clock() - self._starved_said > STARVED_LOG_S:
            self._starved_said = self._clock()
            self._log(f"music: short of data — {stream.starved / (self.rate * 2):.1f} s of "
                      f"silence so far in {self.title!r}")
        # the gain moves linearly over the chunk towards its target
        step = self._rate_per_s * (n / self.rate)
        end = (min(self.target, self.gain + step) if self.target > self.gain
               else max(self.target, self.gain - step))
        ramp = np.linspace(self.gain, end, n, dtype=np.float32)
        self.gain = end
        mixed = np.frombuffer(audio, dtype=np.int16).astype(np.float32) + music * ramp
        return np.clip(mixed, -32768, 32767).astype(np.int16).tobytes()

    # -- the room's side -------------------------------------------------------------------
    def _talk_idle(self) -> float:
        """Seconds since the conversation's last turn ended (the activity board); 0.0
        while one is open — a voice, Mowca speaking. Not the screen's clock: the answer
        caption holds the screen 20 s after every reply, and "as soon as we're done
        talking" never came before the next words."""
        from mowca.activity import BOARD
        turn = BOARD.turn
        now = self._clock()
        if turn is not None and turn.finished_at is None:
            self._quiet_since = None
            return 0.0
        if self._quiet_since is None:
            self._quiet_since = now
        return now - self._quiet_since

    def _idle(self) -> float:
        """Seconds the house has been idle for the screensaver's purposes: nothing on the
        screen, no turn open — the display's reckoning, else the conversation's."""
        if self.idle_s is not None:
            idle = self.idle_s()
            if idle is not None:
                return idle
        return self._talk_idle()

    def fade(self, up: bool, seconds: float | None = None) -> None:
        self.target = self.volume if up else 0.0
        secs = seconds if seconds is not None else (self.fade_in_s if up else self.fade_out_s)
        self._rate_per_s = self.volume / max(0.05, secs) if self.volume else 1.0

    def sounding(self) -> bool:
        """Music is up, or on its way up: the room is being played to."""
        return self.enabled and (self.wanted or self.gain > 0.0)

    def heard(self) -> bool:
        """The room hears it, or just did: sounding, or faded out for a voice — by the
        time the LLM's context arrives, a "stop it" has already faded the music out."""
        return self.enabled and (self.sounding() or self._cut)

    def step(self) -> None:
        """Once every STEP_S: should the music sound now, and is a track ready?"""
        talk, idle = self._talk_idle(), self._idle()
        busy = talk < 0.5                                 # someone spoke, or Mowca is
        if busy and self.wanted:
            self.now = False                              # a voice over music asked for now
            self._cut = True
        # a track cut by a voice comes back a few seconds after the conversation is over
        # — the screensaver's delay is only for the first start
        resume = self._cut and talk >= RESUME_S
        want = self.enabled and not busy and (self.now or resume or idle >= self.after_s)
        if want != self.wanted:
            self.wanted = want
            if want:
                self._log("music: fading in" + (" now" if self.now else
                                                f" — back, quiet {talk:.0f} s" if resume
                                                else f" — idle {idle:.0f} s"))
                self.fade(True, FADE_NOW_S if self.now or resume else None)
                if resume:
                    self.now = True                   # and wanted until the next voice —
                self._cut = False                     # not only on this step
            else:
                self._log("music: fading out" + (" — someone is talking" if busy else
                                                 " — switched off"))
                self.fade(False)
        if want or (self.gain > 0 and self.current is not None) or (self.enabled and self.now):
            self._tracks()                                # "now": the track opens meanwhile
        if self.wanted and self.title and self.title != self._shown:
            self.announce()                               # a track starts sounding: its title

    def announce(self) -> None:
        """The title across the screen: when a track starts sounding,
        and again for "what's playing?". Rendered off the loop; nothing without a screen."""
        self._shown = self.title
        if self.show is not None and self.title:
            self._drawing = asyncio.ensure_future(self._ticker(self.title))

    async def _ticker(self, text: str) -> None:
        try:
            from mowca import glyphs
            pixels = await asyncio.to_thread(glyphs.render_scrolling, text, TICKER_PX_S, 1)
        except Exception as e:                            # the screen never stops the music
            self._log(f"music: the title could not be drawn — {type(e).__name__}: {e}")
            return
        if pixels and self.show is not None:
            self.show(text, pixels)

    def _tracks(self) -> None:
        """The current track, the next one opening in good time."""
        if self.current is not None and self.current.over:
            self._log(f"music: {self.title!r} ended")
            self.current, self.next = self.next, None
            if self.current is not None:
                self.played += 1
                self._log(f"music: playing {self.title!r}")
        if self.current is None and self.next is not None and self.next.started:
            self.current, self.next = self.next, None
            self.played += 1
            self._log(f"music: playing {self.title!r}")
        if (self._opening is None or self._opening.done()) and (
                self.current is None or (self.next is None and not self.current.over)):
            self._opening = asyncio.ensure_future(self._open_next())

    async def _open_next(self) -> None:
        if self.library.stale():
            await self.library.refresh()
        for _ in range(3):
            path = self.library.pick()
            if path is None:
                self._log("music: no tracks to play")
                return
            stream = self._open(path)
            if await stream.open():
                if self.current is None:
                    self.current = stream
                    self.played += 1
                    self._log(f"music: playing {self.title!r}")
                else:
                    self.next = stream
                return
            self._log(f"music: {readable(path)!r} could not be opened — {stream.failed}")
        self.library.expire()

    async def skip(self) -> str:
        """The next track now: switched at once, the old one closed meanwhile — awaited
        here, an interruption could cut the skip off halfway."""
        old, gone, self.current = self.title, self.current, None
        self._tracks()
        if gone is not None:
            self._closing = asyncio.ensure_future(gone.close())
        return old

    async def run(self) -> None:
        """The player's own task: the track list first when it is old, then step() four
        times a second, whatever happens."""
        if self.enabled and self.library.stale():
            with contextlib.suppress(Exception):
                await self.library.refresh()
        while not self._stopped:
            try:
                self.step()
            except Exception as exc:  # the music must never stop the pipeline
                self._log(f"music: step error ({type(exc).__name__}: {exc})")
            await asyncio.sleep(STEP_S)

    # -- what to say -----------------------------------------------------------------------
    def playing(self) -> str | None:
        """The track sounding now, or None."""
        return self.title if self.title and self.gain > 0 else None


# ------------------------------------------------------------------ by voice ----

_MUSIC = re.compile(r"\b(?:music|muzyk\w*|songs?|tracks?|tunes?|pieces?|playlist|"
                    r"piosenk\w*|utw[óo]r\w*|kawa[łl]\w*)\b", re.I)
_PLAY = re.compile(r"\b(?:play|put on|start|turn on|switch on|resume|continue|carry on|"
                   r"keep going|back on|w[łl][ąa]cz|puść|zagraj|graj|dalej|wznów)\b", re.I)
# "the music is not on", "no music", "it stopped": a complaint that is a request
# ("No, music is not on." went to the LLM — "It's playing — I just said so.")
_NOT_ON = re.compile(r"\b(?:is(?:n'?t| not) (?:on|playing|working)|not (?:on|playing)|"
                     r"(?:has |it )?stopped|no music|nie gra|nie ma muzyki)\b", re.I)
_IS_ON = re.compile(r"\b(?:is|are) (?:the |there |any )?(?:music|song|anything) (?:on|playing|"
                    r"still playing|still on)\b|\bczy (?:gra|leci) (?:muzyka|co[śs])\b", re.I)
_STOP = re.compile(r"\b(?:stop|pause|turn off|switch off|off|quiet|silence|no more|enough|"
                   r"wy[łl][ąa]cz|przesta[ńn]|cisza|wystarczy)\b", re.I)
_SKIP = re.compile(r"\b(?:skip|next|another|change|different|else|dalej|nast[ęe]pn\w*|"
                   r"inn[ąey]|co[śs] innego|zmie[ńn])\b", re.I)
# what Whisper makes of the music words over the music: "a different truck" twice for
# "a different track" — the LLM asked "did you mean 'a different track'?",
# was told yes, and said "Playing a different track now" with nothing done
_MISHEARD = re.compile(r"\b(?:trucks?|treks?|peace|attract)\b", re.I)
# "skip", "next one", "something else", "change it" on their own (or nearly), while the
# music is on: "she's talking about something else", a TV's words over the music,
# skipped the track
SKIP_IT_WORDS = 8
_SKIP_IT = re.compile(r"\b(?:skip|next (?:track|song|one|piece)|another one|something (?:else|"
                      r"different)|(?:change|switch) (?:it|that)|a different one|co[śs] innego|"
                      r"nast[ęe]pny)\b", re.I)
# "stop", "stop it", "turn it off", "enough" alone, while the music can be heard: not a
# word for the LLM ("stop" over a playing track — "Music stopped.", said,
# and nothing done; the timer takes "stop" first while it rings)
_STOP_IT = re.compile(r"^\W*(?:ok(?:ay)?,?\s*|please,?\s*|mowca,?\s*|no,?\s*)*(?:stop(?: it| that|"
                      r" this| the music| playing)?|turn (?:it|that) off|switch (?:it|that) off|"
                      r"off|(?:that'?s )?enough|przesta[ńn]|wy[łl][ąa]cz(?: to)?|do[śs][ćc])"
                      r"\W*(?:please\W*)?$", re.I)
_WHAT = re.compile(r"\b(?:what(?:'s| is)(?: this| that)?(?: (?:song|track|tune|music|playing))|"
                   r"who(?:'s| is) (?:this|that|playing|singing)|what(?:'s| is) playing|"
                   r"what am i (?:listening|hearing)|co (?:to )?(?:gra|leci)|kto to (?:gra|"
                   r"śpiewa))\b", re.I)
# the volume, in every way it was asked for and refused or misread:
# "louder", "much more louder", "make it 50% volume", "Make it 75%.", "Make it one
# percent.", "Can you go a hundred percent?", "keep playing at 20%", "1%", "Make it the
# loudest possible.", "make it very quiet", "What's the volume?"; and "5% please" right
# after a reply about it
_LEVEL = re.compile(r"\b(?:volume|loud(?:er|est|ness)?|quiet(?:er|est)?|soft(?:er|est)?|level|"
                    r"g[łl]o[śs]no[śs]?[ćc]?|g[łl]o[śs]niej|ciszej|cicho)\b", re.I)
_LOUDER = re.compile(r"\b(?:louder|turn (?:it |the music |the volume )?up|volume up|more volume|"
                     r"g[łl]o[śs]niej)\b", re.I)
_QUIETER = re.compile(r"\b(?:quieter|softer|lower|turn (?:it |the music |the volume )?down|"
                      r"volume down|less volume|(?:not so|too|less|a bit) loud|ciszej)\b", re.I)
_MAX = re.compile(r"\b(?:max(?:imum)?|loudest|full(?: volume| blast)?|as loud as (?:it goes|"
                  r"possible|you can)|all the way up|top volume|na maksa|maksymalnie|"
                  r"najg[łl]o[śs]niej)\b", re.I)
_MIN = re.compile(r"\b(?:min(?:imum)?|quietest|softest|lowest|very (?:quiet|soft|low)|"
                  r"as (?:quiet|soft|low) as (?:it goes|possible|you can)|all the way down|"
                  r"barely audible|najciszej|bardzo cicho)\b", re.I)
_MUTE = re.compile(r"\b(?:mute|silence|silent|no sound|wycisz|bez d[źz]wi[ęe]ku)\b", re.I)
_UNMUTE = re.compile(r"\b(?:unmute|sound back|od(?:cisz|głoś))\b", re.I)
_HALF = re.compile(r"\b(?:half|halfway|po[łl]ow[aęe]|na p[óo][łl])\b", re.I)
_ASK_LEVEL = re.compile(r"\b(?:what(?:'s| is) the (?:volume|level)|how loud|what volume|"
                        r"^\W*(?:the )?volume\W*$|jak g[łl]o[śs]no)", re.I)
_PERCENT = re.compile(r"(?<![\d.])(?P<n>\d{1,3})\s*(?P<pc>%|percent|per cent|procent)?", re.I)
_PERCENT_WORD = re.compile(r"%|\bper ?cent\b|\bprocent\b", re.I)
_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
          "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20,
          "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
          "ninety": 90, "hundred": 100, "a hundred": 100, "one hundred": 100}
_NUMBER_WORDS = re.compile(r"\b(?P<w>(?:a |one )?hundred|" + "|".join(
    w for w in _WORDS if "hundred" not in w) + r")(?:[ -](?P<u>one|two|three|four|five|six|"
    r"seven|eight|nine))?\b", re.I)
# "Forty-four percent, you said?" — the battery's figure asked back — set the music to 44:
# a number repeated as a question is not a request either
_NOT_A_REQUEST = re.compile(r"\b(?:not|isn't|wasn't|that's not|of what|why|you said|"
                            r"did you say|you mean|did you mean)\b", re.I)
# a count or a measure, not a level: "How many feet to 5 meters?" set the music to 5
#
_A_COUNT = re.compile(r"\d\s*(?:minutes?|seconds?|hours?|days?|weeks?|tracks?|songs?|"
                      r"degrees?|°|met(?:er|re)s?|m\b|km|kilomet(?:er|re)s?|cm|centimet(?:er|re)s?|"
                      r"mm|feet|foot|ft|inch(?:es)?|miles?|yards?|kilos?|kg|grams?|g\b|"
                      r"pounds?|lbs?|ounces?|oz|lit(?:er|re)s?|l\b|gallons?|pints?|euros?|"
                      r"dollars?|cents?|people|times)\b", re.I)
# a sum, not a level: "What's 70 per…", "what is 70% of 125?" just after "Volume 30
# percent." set the music to 70 and kept it there
_A_SUM = re.compile(r"(?:\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twenty|"
                    r"thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred))\s*"
                    r"(?:%|per ?cent|procent)?\s*(?:of|z|od)\s+(?:\d|a |an |the |one|two|"
                    r"three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|"
                    r"sixty|seventy|eighty|ninety|hundred)|"
                    r"\b(?:what(?:'s| is)|how much is|ile (?:to )?jest)\s+\d|\bhow many\b|"
                    r"\b(?:plus|minus|times|divided|multiplied|squared|calculate|"
                    r"square root|razy|podzieli[ćc])\b|\d\s*[-+*/x×÷]\s*\d", re.I)


# a percent that is a quantity in a problem, not a level: "The hill's angle is... 20%"
# set the music to 20
_A_QUANTITY = re.compile(r"\b(?:angle|slope|grade|gradient|incline|discount|off|interest|"
                         r"tax|vat|tip|chance|probability|likely|odds|rate|humidity|"
                         r"efficiency|growth|increase|decrease|faster|slower|bigger|smaller|"
                         r"cheaper|more expensive|spadek|wzrost|rabat|nachylenie)\b", re.I)
# a remark longer than this sets the level only when the clause with the number names the
# music or its level ("…the hill's angle is… 20%" holds neither)
LONG_REMARK_WORDS = 10
_CLAUSE = re.compile(r"[.!?;…]+|\.\.\.")


def number_clause(said: str) -> str:
    """The sentence or clause of `said` the level named in it is in ("" when none)."""
    for part in _CLAUSE.split(said):
        if number_in(part) is not None:
            return part
    return ""


def number_in(said: str) -> int | None:
    """A level named in the words: "50%", "20 percent", "one percent", "a hundred
    percent", "seventy-five"; None when there is none."""
    m = _PERCENT.search(said)
    if m:
        return int(m.group("n"))
    m = _NUMBER_WORDS.search(said)
    if m:
        n = _WORDS[m.group("w").lower()]
        if m.group("u"):
            n += _WORDS[m.group("u").lower()]
        return n
    return None


def volume_request(said: str, about: bool, on: bool,
                   after_volume: bool = False) -> tuple[str, int | None] | None:
    """What is asked of the volume: ("louder" | "quieter" | "set" | "mute" | "unmute" |
    "volume", the level for "set") — or None. Read when the words are about the music or
    its level, when the music is on, or ("5% please") right after a reply about it."""
    level_words = bool(_LEVEL.search(said))
    if not (about or on or (after_volume and level_words)):
        return None
    if _A_SUM.search(said) and not level_words and not about:
        return None                                   # for the calculator
    if _ASK_LEVEL.search(said) and number_in(said) is None:
        return "volume", None
    if _UNMUTE.search(said):
        return "unmute", None
    if _MUTE.search(said):
        return "mute", None
    n = number_in(said)
    explicit = about or level_words or after_volume    # the volume named, or just spoken of
    percent = bool(_PERCENT_WORD.search(said) or re.search(r"\b(?:at|to)\s+\d", said))
    if n is not None and not _A_COUNT.search(said) and (explicit or percent):
        if _NOT_A_REQUEST.search(said):               # "That's not 20%": say what it is
            return ("volume", None) if explicit else None
        if not explicit and len(said.split()) > 6:    # a percent in a longer remark
            return None
        if not (level_words or after_volume):
            if _A_QUANTITY.search(said):              # "the angle is 20%": a problem's
                return None
            clause = number_clause(said)
            if len(said.split()) > LONG_REMARK_WORDS and not _MUSIC.search(clause):
                return None
        return "set", max(0, min(100, n))
    if _MAX.search(said) and (level_words or about or _LOUDER.search(said)):
        return "set", 100
    if _MIN.search(said) and (level_words or about or _QUIETER.search(said)):
        return "set", LEVEL_FLOOR
    if _HALF.search(said) and (level_words or about):
        return "set", 50
    if _LOUDER.search(said):
        return "louder", None
    if _QUIETER.search(said):
        return "quieter", None
    return None


# not about Mowca's music: a timer's chime, the news, a question about music in general —
# and the screen's brightness or the battery, which are also set and asked in percent
# ("set screen brightness to 10%" over the music — "Volume 10 percent.")
_NOT = re.compile(r"\b(?:timer|alarm|news|weather|what kind of|do you like|favou?rite|"
                  r"history of|who (?:wrote|composed)|lyrics|screen|bright(?:ness|er)?|"
                  r"dimm?(?:er)?|display|matrix|LEDs?|battery|charg(?:e|ed|ing)|jasno[śs][ćc]|"
                  r"ekran)\b", re.I)


def request(said: str, on: bool, heard: bool = False, after_volume: bool = False) -> str | None:
    """What is asked of the music, if anything: "play", "stop", "skip", "what", or one of
    the volume's ("louder", "quieter", "set", "mute", "unmute", "volume" — see
    `volume_request`), else None — in which case the LLM answers, with a note on the
    music. `on`: the music is switched on (a track is known); `heard`: it was sounding
    when they spoke; `after_volume`: Mowca's last reply was about the volume ("5%
    please"). A message about the music ("music", "song", "track", "piece"…) is read in
    full — and so is one with a word Whisper makes of them over the music ("truck" for
    track) while it is on; "skip", "stop", "start it" and the volume words count on
    their own only while the music is on — on, not audible: the voice saying "still
    softer" has just faded it out. "Play a different piece" with the music
    on is a skip, not a start."""
    if _NOT.search(said):
        return None
    from mowca import legend
    if legend.following() and legend.asks(said) is not None:
        return None     # "next one?" while the status bars are explained: the next bar
    #                     (legend.py) — "the next track" is still the music's
    # a word Whisper makes of "track" or "piece" counts in a short request only: "Peace."
    # amid a sum about a car on a hill made it about the music
    about = bool(_MUSIC.search(said)) or (on and bool(_MISHEARD.search(said))
                                          and len(said.split()) <= SKIP_IT_WORDS)
    if _IS_ON.search(said):
        return "what"
    if _WHAT.search(said) and (about or on):
        return "what"
    volume = volume_request(said, about, on, after_volume)
    if volume is not None:
        return volume[0]
    if about and _STOP.search(said) and not _PLAY.search(said) and not _NOT_ON.search(said) \
            and not _SKIP.search(said):
        return "stop"
    if heard and _STOP_IT.match(said):
        return "stop"
    if _SKIP.search(said) and (about or (on and _SKIP_IT.search(said)
                                         and len(said.split()) <= SKIP_IT_WORDS)):
        return "skip" if on else "play"               # off: nothing to skip — start it
    if about and (_PLAY.search(said) or _NOT_ON.search(said)):
        return "play"
    if on and _PLAY_IT.match(said):                   # "start it", after "music on"
        return "play"
    return None


# "did you mean 'a different track'?" — "Yes.": the LLM's question about a music request
# it could not read is answered to the rule, which acts on the words it asked about
_YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|correct|exactly|that'?s (?:right|it)|i did|tak|"
                  r"dok[łl]adnie)\b[\W\w]{0,12}$", re.I)
_QUOTE = "'\"\u2018\u2019\u201c\u201d"           # straight and curly quotes
_MEANT = re.compile(rf"did you mean[^{_QUOTE}]*[{_QUOTE}](?P<words>[^{_QUOTE}]+)[{_QUOTE}]", re.I)


def confirmed(said: str, messages: list[dict]) -> str | None:
    """The words the LLM asked "did you mean '…'?" about, when this message says yes."""
    if not _YES.match(said) or len(messages) < 2:
        return None
    before = messages[-2]
    if before.get("role") != "assistant" or not isinstance(before.get("content"), str):
        return None
    m = _MEANT.search(before["content"])
    return m.group("words").strip() if m else None


_MUCH = re.compile(r"\b(?:much|a lot|way|lot|far|znacznie|du[żz]o|bardziej)\b", re.I)
# "start it", "play it then", "go on", "go ahead" with the music on: the LLM, seeing only
# "Music on — as soon as we're done talking" in the conversation, had said "Music's queued
# — just say the word to start it" and then "Playing music now"
_PLAY_IT = re.compile(r"^\W*(?:ok(?:ay)?,?\s*|so,?\s*|yes,?\s*|please,?\s*)*(?:(?:start|play|"
                      r"put) (?:it|that|them)\b|go (?:on|ahead)\b|start\W*$|play\W*$)", re.I)
# what the LLM is told about the music while it is on, so it never claims to have
# started, queued or stopped it
STATE_NOTE = ("[Music: {state}. Asked whether music is on or playing, answer from this line "
              "exactly — never from your earlier replies. It is run by the words \"play some "
              "music\", \"stop the music\", \"skip\", \"louder\", \"quieter\", \"volume 50 "
              "percent\" alone, never by you: "
              "do not say you started, queued, stopped or will start it, and do not offer to.]")
STATE_MARK = "[Music:"


# what may be about the music or the sound in the room: only then the note goes in.
# On every turn, "Thank you.", "Uh-huh.", "It's so delicious.", "Mowca." got "Music is
# playing." and the screen "Music playing" — the only fact in the turn
_ABOUT_SOUND = re.compile(r"\b(?:play\w*|sound\w*|noise|hear\w*|listen\w*|loud\w*|quiet\w*|"
                          r"soft\w*|volume|artist|band|singer|sing\w*|album|genre|beat|"
                          r"background|what(?:'s| is) (?:that|this)|"
                          r"turn(?:ed)? (?:up|down)|gra\w*|s[łl]ycha[ćc]|g[łl]o[śs]\w*|cich\w*|"
                          r"d[źz]wi[ęe]k\w*)\b", re.I)
# About the music only while it sounds: otherwise "stop" is about Mowca's own talk
# ("Stop it. Stop it." over the news got the note and the screen showed 'No music')
_WHILE_SOUNDING = re.compile(r"\b(?:stop\w*|pause\w*|on|off|enough|przesta\w*)\b", re.I)


def about_sound(said: str, before: str = "", sounding: bool = False) -> bool:
    """The words may be about the music or the sound in the room — or follow Mowca's
    own reply about it ("Who's that?" after "This is Xenomma — Iota."); "stop", "off"
    only while the music sounds."""
    return bool(_MUSIC.search(said) or _ABOUT_SOUND.search(said)
                or (sounding and _WHILE_SOUNDING.search(said))
                or _MUSIC.search(before) or " percent" in before or before == "Muted.")


def state_note(player: Player) -> str | None:
    """The note for the LLM while the music is on; None when it is off. Exact about
    whether anything is sounding: "paused for this conversation; back as soon as it is
    over" became "the music's already rolling" and "It's playing — I just said so" while
    nothing played."""
    if not player.enabled:
        return None
    if player.gain > 0 and player.title:
        state = f"SOUNDING now — '{player.title}' is playing in the background"
    elif player.title and player._cut:
        # it was sounding when they spoke: "NOT sounding" made the LLM say "no music
        # playing now" to "not so loud" over it
        state = (f"PLAYING — '{player.title}' was sounding until the person spoke; it is "
                 "only turned down under the voices and comes back by itself a few seconds "
                 "after this conversation is over")
    elif player.title:
        state = (f"NOT sounding now — '{player.title}' is paused because people are talking; "
                 "it comes back by itself a few seconds after this conversation is over")
    else:
        when = ("as soon as this conversation is over" if player.now else
                "once the room has been quiet for a minute (the screensaver's delay), or "
                "when someone says \"play the music\"")
        state = f"NOT sounding now — nothing has started yet; it starts by itself {when}"
    return STATE_NOTE.format(state=state)


async def answer(player: Player, kind: str, said: str = "") -> str:
    """What Mowca says back, having done it. Every command but "stop" brings the music
    back as soon as the turn is over — "make the music louder" had faded it out like any
    other voice, and it then waited the whole idle delay to return."""
    if kind == "stop":
        player.enabled, player.now = False, False
        player.step()
        return "Music off."
    if kind == "play":
        if player.enabled and player.gain > 0:
            return "It's playing."
        if player.enabled and player.now:
            return "It's on — it starts as soon as we're done talking."
        player.enabled, player.now = True, True
        player.step()                                 # the track opens while Mowca answers
        return "Music on — as soon as we're done talking."
    if player.enabled and (player._cut or player.wanted or player.gain > 0):
        player.now = True                             # it was sounding: straight back
    if kind == "skip":
        if not player.enabled:
            return "Nothing's playing."
        await player.skip()
        return "Playing the next track."   # "Skipping." came out "skiffing"
    if kind == "what":
        if player.playing() or (player.title and (player.wanted or player._cut)):
            return f"This is {player.title}."         # cut: only turned down under the voice
        if player.enabled and player.title:       # paused: say so, never "it's playing"
            return (f"Not right now — {player.title} is paused while we talk; it's back a "
                    "few seconds after we're done.")
        if player.enabled:
            return "Not right now — it starts by itself once it's been quiet a minute."
        return "Nothing's playing."
    if kind in ("louder", "quieter", "set", "mute", "unmute", "volume"):
        return volume_answer(player, kind, said)
    return "Nothing's playing."


def volume_answer(player: Player, kind: str, said: str = "") -> str:
    """The volume done and said: "Volume 60 percent."; at the ends, "— that's the
    maximum" / "— the quietest; say mute for silence"; "Muted." / "Sound back: 60
    percent."; asked, "The music is at 60 percent."."""
    was = player.level
    if kind == "volume":
        return "Muted." if was == 0 else f"The music is at {was} percent."
    if kind == "mute":
        player.set_level(0)
        return "Muted."
    if kind == "unmute":
        return f"Sound back: {player.set_level(player.unmuted)} percent."
    if kind == "set":
        asked = volume_request(said, True, True)
        level = asked[1] if asked and asked[0] == "set" and asked[1] is not None else was
    else:
        steps = 2 if _MUCH.search(said) else 1
        level = was + (LEVEL_STEP if kind == "louder" else -LEVEL_STEP) * steps
        level = min(100, max(LEVEL_FLOOR, level))     # "quieter" stops at the floor
    level = player.set_level(level)
    if level == 0:
        return "Muted."
    if level == 100:
        return "Volume 100 percent — that's the maximum."
    if level <= LEVEL_FLOOR and kind == "quieter":
        return f"Volume {level} percent — the quietest; say mute for silence."
    if level == was:
        return f"Still {level} percent."
    return f"Volume {level} percent."


try:  # the voice loop's processors
    from pipecat.frames.frames import (
        Frame,
        InterruptionFrame,
        LLMContextFrame,
        OutputAudioRawFrame,
        TTSSpeakFrame,
        TTSStoppedFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp
    from mowca.inject import person_said

    class RateUnifier(FrameProcessor):
        """Right before the output transport: every audio frame brought to the output
        rate, each source rate with a streaming resampler of its own. The transport has
        one, and it refuses a second input rate — Kokoro's 24 kHz and then Piper's 22.05
        kHz, both now below the 48 kHz the music needs, broke the first voice start with
        music on ("cannot be reused with different sample rates").

        Never cleared for a pause: Pipecat's resampler drops what its filter holds after
        0.2 s without audio, and Chatterbox streams a sentence in pieces ~0.27 s apart —
        16-26 ms cut out of a word at each, spliced: the pops and cracks
        ("World War Two" played 4 cuts short of the server's audio). What it holds goes
        out when the speech stops (TTSStoppedFrame), and is dropped on an interruption."""

        def __init__(self, rate: int = RATE) -> None:
            super().__init__()
            self._rate = rate
            self._resamplers: dict[int, object] = {}
            self._last: dict[int, type] = {}          # each rate's frame class, for its tail

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, OutputAudioRawFrame) and frame.sample_rate != self._rate \
                    and frame.num_channels == 1:
                resampler = self._resamplers.get(frame.sample_rate)
                if resampler is None:
                    from pipecat.audio.utils import create_stream_resampler
                    resampler = self._resamplers[frame.sample_rate] = \
                        create_stream_resampler(clear_after_secs=None)
                self._last[frame.sample_rate] = type(frame)
                frame.audio = await resampler.resample(frame.audio, frame.sample_rate, self._rate)
                frame.sample_rate = self._rate
                frame.num_frames = len(frame.audio) // 2
            elif isinstance(frame, TTSStoppedFrame):
                for rate, resampler in self._resamplers.items():
                    tail = await resampler.flush()
                    if tail:
                        await self.push_frame(self._last.get(rate, OutputAudioRawFrame)(
                            audio=tail, sample_rate=self._rate, num_channels=1), direction)
            elif isinstance(frame, InterruptionFrame):
                for resampler in self._resamplers.values():
                    await resampler.flush()                    # cut off: not played
            await self.push_frame(frame, direction)

    class MusicKeeper(FrameProcessor):
        """Before the LLM: "play some music", "stop the music", "skip", "what's playing?",
        "music louder" — done and answered here; the title runs across the screen for
        "what's playing?", the volume is captioned ("Vol 35%") when set or asked."""

        def __init__(self, player: Player, log: Callable[[str], None] | None = None,
                     show: Callable[[str], object] | None = None) -> None:
            super().__init__()
            self._player = player
            self._log = log or (lambda m: None)
            self._show = show or (lambda s: None)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(person_said(messages)).split("\n")[0]
                    p = self._player
                    on, heard = p.enabled and bool(p.title), p.heard()
                    before = messages[-2] if len(messages) > 1 else {}
                    kind = request(said, on, heard=heard, after_volume=(
                        before.get("role") == "assistant" and isinstance(before.get("content"), str)
                        and (" percent" in before["content"] or before["content"] == "Muted.")))
                    if kind is None:                  # "yes" to "did you mean '…'?"
                        meant = confirmed(said, messages)
                        if meant and (kind := request(meant, on, heard=heard)):
                            said = meant
                    if kind is not None:
                        reply = await answer(self._player, kind, said)
                        self._log(f"music: heard {said!r} — {kind}: {reply}")
                        await self._reply(frame.context, reply)
                        return
                    note = state_note(self._player)   # the truth about the music, for
                    reply = before.get("content") if isinstance(before.get("content"),
                                                                str) else ""
                    if note and STATE_MARK not in content and (
                            about_sound(said, reply, heard)
                            or (p.title and p.title in reply)):
                        last["content"] = f"{content}\n{note}"
            await self.push_frame(frame, direction)

        async def _reply(self, context, text: str) -> None:
            from mowca.activity import BOARD

            BOARD.begin("rules", mark=False)
            BOARD.end("rules", used=True)
            BOARD.answered()
            context.add_message({"role": "assistant", "content": text})
            if self._player.title and text.startswith("This is"):
                self._player.announce()                   # the title across the screen
            elif " percent" in text or text == "Muted.":  # the volume, set or asked
                self._show("Vol muted" if self._player.level == 0 else
                           f"Vol {self._player.level}%")
            await self.push_frame(TTSSpeakFrame(text, append_to_context=False))
except ModuleNotFoundError:  # pragma: no cover
    MusicKeeper = RateUnifier = None  # type: ignore[assignment,misc]
