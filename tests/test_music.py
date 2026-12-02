"""Music while idle (mowca/music.py): the library, a track's stream, the player's fades
and its reading of the room, and the words that control it."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import activity, music

ROOT = "/home/pi/bigpool/sound/music/from_ektoplazm"
STAMP = "[Friday 16 October 2026, 20:00 IST (UTC+01:00), voice: Alex] "


@pytest.mark.parametrize("path,words", [
    (f"{ROOT}/SmokingShiva/04 - Smoking Shiva - Psyduction.mp3", "Smoking Shiva — Psyduction"),
    (f"{ROOT}/AcidLizard/Album/01-Acid Lizard - Green.mp3", "Acid Lizard — Green"),
    (f"{ROOT}/AcidLizard/Album/07 Something Else.mp3", "Acid Lizard — Something Else"),
    (f"{ROOT}/Loose Track.mp3", "Loose Track"),
    ("/elsewhere/Band/song.mp3", "Band — song"),
    # a Latin-1 file name, kept as the bytes it is (surrogate escapes) and said right
    (f"{ROOT}/CiproStatus1/06 - Cipro Status - Ca\udcedda Desde Un \udcc1rbol.mp3",
     "Cipro Status — Caída Desde Un Árbol"),
])
def test_a_track_is_described_from_its_path(path, words):
    assert music.describe(path, ROOT) == words


def test_latin1_names_survive_the_cache_and_the_command(tmp_path):
    path = f"{ROOT}/CiproStatus1/06 - Cipro Status - Ca\udcedda Desde Un \udcc1rbol.mp3"
    assert "Ca\xedda" in music.readable(path)
    lib = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", log=lambda m: None)
    lib.tracks = [path]
    (tmp_path / "i.txt").write_bytes((path + "\n").encode(*music.ENCODING))
    again = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", log=lambda m: None)
    assert again.tracks == [path]                      # the same bytes, byte for byte
    cmd = music.ffmpeg_command("gpubox", path)
    assert cmd[-8] == "'" + path + "'"                  # quoted, the bytes untouched


def test_the_library_is_cached_and_picks_fresh_tracks(tmp_path, monkeypatch):
    index = tmp_path / "index.txt"
    lib = music.Library("gpubox", ROOT, path=index, log=lambda m: None)
    assert lib.tracks == [] and lib.stale() and lib.pick() is None
    # the list from the machine: the ssh command is stood in for by python itself
    tracks = [f"{ROOT}/A/01 - A - one.mp3", f"{ROOT}/B/01 - B - two.mp3",
              f"{ROOT}/C/01 - C - three.mp3"]
    code = "import sys; print('\\n'.join(" + repr(tracks) + "))"
    monkeypatch.setattr(music, "SSH", ("python3", "-c", code, "--"))
    assert asyncio.run(lib.refresh()) == 3
    assert index.read_text().splitlines() == tracks and not lib.stale()
    picked = {lib.pick() for _ in range(3)}
    assert picked == set(tracks)                      # none twice while others are fresh
    assert lib.describe(tracks[0]) == "A — one"
    # a second library reads the cache; an old cache is stale
    lib2 = music.Library("gpubox", ROOT, path=index, log=lambda m: None, max_age_s=10.0)
    assert lib2.tracks == tracks and not lib2.stale(time.time()) and lib2.stale(time.time() + 11)
    # a machine that cannot be read keeps the old list
    monkeypatch.setattr(music, "SSH", ("python3", "-c", "import sys; sys.exit(255)", "--"))
    assert asyncio.run(lib2.refresh()) == 3 and lib2.tracks == tracks


HOT = "/var/cache/mowca/music"
SPAWN = asyncio.create_subprocess_exec


def machine_with(monkeypatch, folders: dict[str, list[str]]) -> list[str]:
    """`find` on the music machine, stood in for by python; returns the folders asked."""
    asked: list[str] = []

    async def fake(*cmd, **kw):
        folder = next(c for c in cmd if c.startswith("/")).strip("'")
        asked.append(folder)
        tracks = folders.get(folder)
        code = (f"print({chr(10).join(tracks)!r})" if tracks else "import sys; sys.exit(1)")
        return await SPAWN("python3", "-c", code, **kw)

    monkeypatch.setattr(music.asyncio, "create_subprocess_exec", fake)
    return asked


def test_the_copy_is_played_and_the_archive_disk_not_even_listed(tmp_path, monkeypatch):
    asked = machine_with(monkeypatch, {HOT: [f"{HOT}/A/01 - A - one.mp3"],
                                       ROOT: [f"{ROOT}/A/01 - A - one.mp3"]})
    lib = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", hot_folder=HOT)
    assert asyncio.run(lib.refresh()) == 1
    assert asked == [HOT] and lib.tracks == [f"{HOT}/A/01 - A - one.mp3"]
    assert lib.describe(lib.tracks[0]) == "A — one"
    assert not lib.stale()


def test_with_the_copy_gone_the_archive_disk_plays(tmp_path, monkeypatch):
    asked = machine_with(monkeypatch, {ROOT: [f"{ROOT}/A/01 - A - one.mp3"]})
    said = []
    lib = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", hot_folder=HOT, log=said.append)
    assert asyncio.run(lib.refresh()) == 1
    assert asked == [HOT, ROOT] and lib.tracks == [f"{ROOT}/A/01 - A - one.mp3"]
    assert any("no tracks in the copy" in m for m in said)
    assert lib.describe(lib.tracks[0]) == "A — one"
    assert not lib.stale()                            # not a `find` on the disk per track
    lib.expire()                                      # tracks failing here say nothing new
    assert not lib.stale()


def test_a_list_from_before_the_copy_is_read_again_once(tmp_path, monkeypatch):
    index = tmp_path / "i.txt"
    index.write_text(f"{ROOT}/A/01 - A - one.mp3\n")
    lib = music.Library("gpubox", ROOT, path=index, hot_folder=HOT)
    assert lib.stale()
    machine_with(monkeypatch, {HOT: [f"{HOT}/A/01 - A - one.mp3"]})
    asyncio.run(lib.refresh())
    assert lib.tracks == [f"{HOT}/A/01 - A - one.mp3"] and not lib.stale()
    # and without a copy configured, the old list is simply fresh
    index.write_text(f"{ROOT}/A/01 - A - one.mp3\n")
    assert not music.Library("gpubox", ROOT, path=index).stale()


def test_tracks_of_the_copy_failing_look_for_it_again(tmp_path, monkeypatch):
    machine_with(monkeypatch, {HOT: [f"{HOT}/A/01 - A - one.mp3"],
                               ROOT: [f"{ROOT}/A/01 - A - one.mp3"]})
    lib = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", hot_folder=HOT)
    asyncio.run(lib.refresh())
    lib.expire()
    assert lib.stale()
    machine_with(monkeypatch, {ROOT: [f"{ROOT}/A/01 - A - one.mp3"]})
    asyncio.run(lib.refresh())
    assert lib.tracks == [f"{ROOT}/A/01 - A - one.mp3"]


def test_a_machine_that_cannot_be_read_keeps_the_list(tmp_path, monkeypatch):
    machine_with(monkeypatch, {HOT: [f"{HOT}/A/01 - A - one.mp3"]})
    lib = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", hot_folder=HOT)
    asyncio.run(lib.refresh())
    machine_with(monkeypatch, {})
    assert asyncio.run(lib.refresh()) == 1 and lib.tracks == [f"{HOT}/A/01 - A - one.mp3"]


def pcm_command(seconds: float, value: int = 1000) -> list[str]:
    n = int(music.RATE * seconds)
    return ["python3", "-c", f"import sys, struct; sys.stdout.buffer.write(struct.pack('<h', "
                             f"{value}) * {n})"]


def test_a_stream_reads_ahead_and_never_waits():
    async def go():
        s = music.Stream("/m/x.mp3", pcm_command(0.5), buffer_s=0.1)
        assert await s.open() and s.started
        await asyncio.sleep(0.2)
        chunk = s.take(1920)                        # 20 ms
        assert len(chunk) == 1920 and chunk[:2] == b"\xe8\x03" and s.starved == 0
        total = 1920
        while not s.over:
            total += len(s.take(1920))
            await asyncio.sleep(0.001)
        assert total >= music.RATE                   # the whole half second came through
        silence = s.take(1920)                       # over: silence, not counted as starved
        assert silence == b"\x00" * 1920 and s.starved == 0
        await s.close()
        # a decoder that fails at once
        bad = music.Stream("/m/bad.mp3", ["python3", "-c", "import sys; sys.exit(3)"])
        assert not await bad.open() and "exit 3" in bad.failed
        # nothing at all: give up after the time allowed
        music_open = music.OPEN_TIMEOUT_S
        music.OPEN_TIMEOUT_S = 0.3
        try:
            slow = music.Stream("/m/slow.mp3", ["python3", "-c", "import time; time.sleep(2)"])
            assert not await slow.open() and "no sound" in slow.failed
        finally:
            music.OPEN_TIMEOUT_S = music_open
    asyncio.run(go())


class FakeStream(music.Stream):
    """A track with its PCM already in: no process."""

    def __init__(self, path: str, seconds: float = 2.0, value: int = 1000):
        super().__init__(path, [], buffer_s=seconds + 1)
        self._buf = bytearray(value.to_bytes(2, "little", signed=True) * int(music.RATE * seconds))
        self.ended = True                            # the decoder "finished": what is in is all
        self.started = True

    async def open(self) -> bool:
        self.started = True
        return True

    async def close(self) -> None:
        self.ended = True


def player(tmp_path, idle, **kw) -> music.Player:
    lib = music.Library("gpubox", ROOT, path=tmp_path / "i.txt", log=lambda m: None)
    lib.tracks = [f"{ROOT}/A/01 - A - one.mp3", f"{ROOT}/B/01 - B - two.mp3"]
    (tmp_path / "i.txt").write_text("\n".join(lib.tracks))
    log = kw.pop("log", lambda m: None)
    activity.BOARD.turn = None
    kw.setdefault("volume", 75)
    return music.Player(lib, after_s=60.0, fade_in_s=1.0, fade_out_s=0.5,
                        idle_s=idle, open_stream=lambda p: FakeStream(p), log=log, **kw)


def talking(words: bool = False):
    """The activity board's turn: open — a voice, or Mowca speaking."""
    from types import SimpleNamespace
    return SimpleNamespace(finished_at=None, transcribed=words, llm_ran=False)


def room(tmp_path, **kw):
    """A player with the two clocks in hand: the conversation's (the board's turn, the
    player's clock) and the screen's (seconds idle)."""
    clk, screen = [1000.0], [0.0]
    p = player(tmp_path, lambda: screen[0], clock=lambda: clk[0], **kw)

    def quiet(seconds: float, idle: float | None = None) -> None:
        """The turn over; `seconds` later, with the screen idle `idle` seconds."""
        activity.BOARD.turn = None
        p.step()                                      # the quiet starts being counted
        clk[0] += seconds
        if idle is not None:
            screen[0] = idle
    return p, clk, screen, quiet


def test_the_mix_fades_in_and_out_and_leaves_speech_alone_when_off(tmp_path):
    p = player(tmp_path, lambda: 0.0, volume=0.25)   # the old way: a gain of 0.25 → level 76
    p.level = music.level_of(0.25)
    assert p.volume == pytest.approx(0.25, abs=0.015)
    p.level, gain = 76, music.amplitude(76)
    silence = b"\x00" * 1920
    assert asyncio.run(p.mix(silence)) == silence     # off: the transport's bytes, untouched
    p.current = FakeStream("/m/x.mp3")
    p.fade(True, 1.0)                                 # 50 chunks of 20 ms to full
    import numpy as np
    levels = []
    for _ in range(60):
        out = np.frombuffer(asyncio.run(p.mix(silence)), dtype=np.int16)
        levels.append(int(abs(out).max()))
    assert levels[0] < levels[10] < levels[40]        # rising
    assert levels[-1] == round(1000 * gain) and p.gain == gain   # 1000 x the gain, held
    # speech over music: the speech is kept, the music under it
    speech = (np.ones(960, dtype=np.int16) * 20000).tobytes()
    out = np.frombuffer(asyncio.run(p.mix(speech)), dtype=np.int16)
    assert 20000 < out[0] <= 20000 + round(1000 * gain)
    p.fade(False)                                     # 0.5 s: 25 chunks
    for _ in range(30):
        out = np.frombuffer(asyncio.run(p.mix(silence)), dtype=np.int16)
    assert int(abs(out).max()) == 0 and p.gain == 0.0
    assert asyncio.run(p.mix(speech)) == speech       # faded out: untouched again
    # loud music under loud speech never wraps around
    p.current = FakeStream("/m/y.mp3", value=32000)
    p.level = 91                                      # 0.56 of full scale
    p.gain = p.target = p.volume
    out = np.frombuffer(asyncio.run(p.mix((np.ones(960, dtype=np.int16) * 30000).tobytes())),
                        dtype=np.int16)
    assert out.max() == 32767


def test_the_player_follows_the_room(tmp_path):
    lines = []
    p, _clk, screen, quiet = room(tmp_path, log=lines.append)

    async def go():
        activity.BOARD.turn = talking()
        screen[0] = 61.0
        p.step()
        assert not p.wanted and p.current is None     # a voice: nothing, however idle the screen
        quiet(1.0, idle=61.0)                         # the saver's delay has passed
        p.step()
        await asyncio.sleep(0.05)                     # the track opens
        assert p.wanted and p.target == pytest.approx(music.amplitude(75)) and p.current is not None
        assert p.title in ("A — one", "B — two") and p.played == 1
        assert any("fading in — idle 61 s" in ln for ln in lines)
        assert any(ln.startswith("music: playing ") for ln in lines)
        p.step()
        await asyncio.sleep(0.05)
        assert p.next is not None                     # the next one opened in good time
        activity.BOARD.turn = talking()               # someone spoke
        screen[0] = 0.0
        p.step()
        assert not p.wanted and p.target == 0.0
        assert any("fading out — someone is talking" in ln for ln in lines)
        assert p.current is not None                  # paused, not dropped
        quiet(1.0, idle=61.0)
        p.step()
        assert p.wanted and p.target == pytest.approx(music.amplitude(75))
        # the track ends: the next takes over
        p.current._buf.clear()
        first = p.title
        p.step()
        await asyncio.sleep(0.05)
        assert p.title != first and p.played == 2
        # skip
        old = await p.skip()
        await asyncio.sleep(0.05)
        assert old == p.title or p.played == 3
        # switched off: fades out and stays out however idle the room
        p.enabled = False
        p.step()
        assert not p.wanted and p.target == 0.0
        # "play some music": at once the turn is over, not after the delay — the screen
        # still shows the answer's caption, which does not count
        screen[0] = 0.0
        p.enabled, p.now = True, True
        p.step()
        assert p.wanted and any("fading in now" in ln for ln in lines)
        activity.BOARD.turn = talking()               # a voice cancels "now" too
        p.step()
        assert not p.wanted and not p.now
    asyncio.run(go())


def test_the_music_is_back_soon_after_any_conversation(tmp_path):
    """A track cut by a voice is back RESUME_S after the conversation is over — words or
    a false start alike; the screensaver's delay is only for the first start (Alex:
    "bring it back a few seconds after any conversation ends")."""
    lines = []
    p, clk, screen, quiet = room(tmp_path, log=lines.append)

    async def go():
        quiet(1.0, idle=61.0)
        p.step()
        await asyncio.sleep(0.05)
        assert p.wanted and p.sounding()
        # a conversation with words: the music is out while it lasts …
        activity.BOARD.turn = talking(words=True)
        screen[0] = 0.0
        p.step()
        assert not p.wanted and p._cut
        quiet(2.0, idle=2.0)
        p.step()
        assert not p.wanted                           # not yet
        # … and back a few seconds after it ends, the screen still showing the answer
        clk[0] += 2.5
        screen[0] = 4.5
        p.step()
        assert p.wanted and any("back, quiet" in ln for ln in lines)
        assert p.sounding() and not p._cut
        clk[0] += 0.25                                # and still, on the next look —
        screen[0] = 4.75                              # not "switched off"
        p.step()
        assert p.wanted and not any("switched off" in ln for ln in lines)
        # a noise that brings no words: the same
        activity.BOARD.turn = talking(words=False)
        screen[0] = 0.0
        p.step()
        assert not p.wanted
        quiet(music.RESUME_S + 0.5, idle=1.0)
        p.step()
        assert p.wanted
    asyncio.run(go())


def test_the_first_start_waits_for_the_screensaver(tmp_path):
    """Nothing cut, nothing asked for: the music starts only when the screen has been
    idle for the saver's delay."""
    p, _clk, _screen, quiet = room(tmp_path)

    async def go():
        quiet(30.0, idle=30.0)
        p.step()
        assert not p.wanted
        quiet(59.0, idle=59.0)
        p.step()
        assert not p.wanted
        quiet(61.0, idle=61.0)
        p.step()
        assert p.wanted
    asyncio.run(go())


def test_the_gate_hears_the_room_while_music_plays():
    from pipecat.frames.frames import InputAudioRawFrame

    from mowca import presence

    on = [False]
    lines = []
    gate = presence.PresenceGate(open_=False, also=lambda: on[0], log=lines.append)
    frame = InputAudioRawFrame(audio=b"\x00" * 320, sample_rate=16000, num_channels=1)
    down, _ = asyncio.run(run_test(gate, frames_to_send=[frame], expected_down_frames=None))
    assert not any(isinstance(f, InputAudioRawFrame) for f in down)    # nobody: dropped
    on[0] = True
    gate2 = presence.PresenceGate(open_=False, also=lambda: on[0], log=lines.append)
    down, _ = asyncio.run(run_test(gate2, frames_to_send=[frame], expected_down_frames=None))
    assert any(isinstance(f, InputAudioRawFrame) for f in down)        # music: heard
    assert lines == ["presence: the mic is open for the music, nobody in view"]


def test_the_boards_clock_when_the_display_has_none(tmp_path):
    clock = [1000.0]
    p = player(tmp_path, None, clock=lambda: clock[0])
    activity.BOARD.turn = None
    assert p._idle() == 0.0
    clock[0] += 70
    assert p._idle() == 70.0 and p._talk_idle() == 70.0
    activity.BOARD.turn = talking()
    assert p._idle() == 0.0 and p._talk_idle() == 0.0
    activity.BOARD.turn = None


def test_the_panel_tells_how_long_it_has_been_idle():
    from mowca import panel
    from mowca.activity import StageBoard

    mono = [100.0]
    board = StageBoard(clock=lambda: mono[0])
    paint = panel.Painter(board, clock=lambda: mono[0], wall=time.localtime)
    paint.paint()
    mono[0] += 30
    assert paint.idle_seconds() == 30.0
    paint.show_answer("Floods")
    paint.paint()
    assert paint.idle_seconds() == 0.0


@pytest.mark.parametrize("said,playing,kind", [
    ("play some music", False, "play"),
    ("Can you put on some music?", False, "play"),
    ("puść muzykę", False, "play"),
    ("stop the music", True, "stop"),
    ("music off", True, "stop"),
    ("turn the music off please", False, "stop"),
    ("skip this track", True, "skip"),
    ("skip", True, "skip"),
    ("next one", True, "skip"),
    ("skip", False, None),                            # nothing to skip
    ("what's playing?", True, "what"),
    ("what is this song?", False, "what"),
    ("who is this?", True, "what"),
    ("who is this?", False, None),
    ("music louder", True, "louder"),
    ("music louder", False, "louder"),
    ("turn it down", True, "quieter"),
    ("turn it down", False, None),
    ("turn the volume down", False, None),             # off: the volume may be the voice's
    ("Still softer", True, "quieter"),                # went to the LLM
    ("No, much more louder.", True, "louder"),
    ("Make it the loudest possible.", True, "set"),    # all to the LLM, which
    ("And now make it very quiet", True, "set"),       # said "maximum volume", "minimum"
    ("Can you go a hundred percent?", True, "set"),
    ("Make it one percent.", True, "set"),
    ("okay keep playing at 20%", True, "set"),
    ("mute", True, "mute"),
    ("mute the music", False, "mute"),
    ("unmute", True, "unmute"),
    ("half volume", True, "set"),
    ("it's 20 degrees", True, None),
    ("set screen brightness to 10%", True, None),      # "Volume 10 percent."
    ("make the screen brighter", True, None),
    ("dim the display to 25 percent", True, None),
    ("is the battery at 80 percent?", True, None),
    ("start it", True, "play"),                        # after "music on", to the LLM
    ("Okay, go ahead", True, "play"),
    ("start it", False, None),
    ("Continue music.", True, "play"),                 # went to the LLM
    ("No, music is not on.", True, "play"),            # a complaint is a request
    ("is the music on?", False, "what"),
    ("is anything playing?", True, "what"),
    ("Make the music softer", False, "quieter"),
    ("set a timer for 10 minutes", True, None),
    ("what kind of music do you like?", True, None),
    ("stop", True, None),                             # the timer's word, not the music's
    ("play a different piece", True, "skip"),          # to the LLM — "Playing
    ("play a different piece", False, "play"),         # something different now", nothing did
    ("play another song", True, "skip"),
    ("something else", True, "skip"),
    ("something else", False, None),
    ("change the music", True, "skip"),
    ("change the music", False, "play"),
    ("a different truck", True, "skip"),               # Whisper, over the music
    ("no play a different truck", True, "skip"),
    ("a different truck", False, None),                # off: a truck is a truck
    ("what's the volume?", True, "volume"),
    ("make it 50% volume", True, "set"),               # read as a question
    ("Now make it 5% volume.", True, "set"),
    ("set the music to 30 percent", False, "set"),
    ("5% please", True, "set"),                        # a percent alone over the music
    ("5% please", False, None),
    ("the battery is at 80 percent, you said", True, None),   # a percent in a longer remark
    ("50 percent of what?", True, None),
    ("That's not 20%", True, None),                    # alone: a remark
    ("how loud is the music?", False, "volume"),
    ("how loud is it?", False, None),
    ("volume up", True, "louder"),
    ("tell me a joke", True, None),
    # a sum about a car on a hill, "Peace." heard in it — "Volume 20 percent."
    ("Great! And... Let's say... That... I have... A car that is... On Neutral and it "
     "rolls down the hill. The hill. Peace. The hill's angle is... 20%", True, None),
    ("the hill's angle is 20%", True, None),
    ("the slope is 20 percent", True, None),
    ("it was 30% off in the shop", True, None),
    ("there is a 40 percent chance of rain tomorrow", True, None),
    ("a hill with a grade of 20%, how fast does the car go?", True, None),
    ("Okay so the music is far too loud for me, can you set it to 20 percent", True, "set"),
    ("Okay so I'd like the music on and can you make it 20 percent please", True, "set"),
    ("peace 20%", True, "set"),                        # short: still "piece"
    # the music on: a battery figure asked back, a unit conversion
    ("Forty-four percent, you said?", True, None),
    ("How many... Feet to 5 meters.", True, None),
    ("No, how many feet to 5 meters?", True, None),
    ("How many feet is 5 meters?", True, None),
    ("No, I said 30 percent.", True, "set"),
    ("Turn it to 5.", True, "set"),
])
def test_the_words(said, playing, kind):
    assert music.request(said, playing) == kind


def test_yes_to_did_you_mean_acts_on_the_words_asked_about(tmp_path):
    """"a different truck" — the LLM: "Sorry — did you mean 'a different
    track'?" — "Yes." — "Playing a different track now.", the same track playing on."""
    p = player(tmp_path, lambda: 0.0)
    p.enabled, p.current = True, FakeStream(f"{ROOT}/A/01 - EDI - Brainwaves.mp3")
    assert p.title == "EDI — Brainwaves"
    asked = [{"role": "user", "content": STAMP + "a different truck"},
             {"role": "assistant", "content": "Sorry — did you mean 'a different track'?"}]
    assert music.confirmed("Yes.", [*asked, {"role": "user", "content": STAMP + "Yes."}]) == \
        "a different track"
    assert music.confirmed("No.", [*asked, {"role": "user", "content": STAMP + "No."}]) is None
    assert music.confirmed("Yes.", [{"role": "user", "content": "Yes."}]) is None
    context = LLMContext(messages=asked)
    activity.BOARD.turn = None
    context.add_message({"role": "user", "content": STAMP + "Yes."})
    out = asyncio.run(run_test(music.MusicKeeper(p),
                               frames_to_send=[LLMContextFrame(context=context), SleepFrame(0.05)],
                               expected_down_frames=None))
    assert [f.text for f in out[0] if isinstance(f, TTSSpeakFrame)] == ["Playing the next track."]
    assert p.title != "EDI — Brainwaves"
    # "yes" to anything else is the LLM's
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "is it Friday?"},
                                   {"role": "assistant", "content": "Did you mean today?"},
                                   {"role": "user", "content": STAMP + "Yes."}])
    out = asyncio.run(run_test(music.MusicKeeper(p),
                               frames_to_send=[LLMContextFrame(context=context), SleepFrame(0.05)],
                               expected_down_frames=None))
    assert any(isinstance(f, LLMContextFrame) for f in out[0])


@pytest.mark.parametrize("said,kind", [
    ("stop", "stop"), ("Stop it.", "stop"), ("Okay, stop.", "stop"), ("turn it off", "stop"),
    ("that's enough", "stop"), ("przestań", "stop"),
    ("stop thinking about it", None), ("stop the timer", None), ("stop, what time is it", None),
])
def test_stop_alone_while_the_music_can_be_heard(said, kind):
    """"stop" over a playing track went to the LLM — "Music stopped.", said,
    nothing done. With the music audible, the bare word is the music's; otherwise the
    timer's or the LLM's."""
    assert music.request(said, True, heard=True) == kind
    assert music.request(said, True, heard=False) is None


def test_the_level_is_a_decibel_ladder():
    """0-100: full scale at 100, half a decibel a point, silence at 0 — "Louder!" from
    2 % to 3 % of amplitude was nothing anyone heard."""
    assert music.amplitude(100) == 1.0 and music.amplitude(0) == 0.0
    assert round(music.amplitude(75), 3) == 0.237 and round(music.amplitude(50), 4) == 0.0562
    assert music.amplitude(80) / music.amplitude(70) == pytest.approx(10 ** (5 / 20))  # 5 dB
    assert music.level_of(0.25) == 76 and music.level_of(1.0) == 100 and music.level_of(0) == 0
    assert music.level_of(music.amplitude(37)) == 37


@pytest.mark.parametrize("said,n", [
    ("make it 50% volume", 50), ("Make it one percent.", 1), ("Can you go a hundred percent?", 100),
    ("seventy-five percent", 75), ("volume 10%", 10), ("twenty", 20), ("nothing here", None),
])
def test_numbers_in_words(said, n):
    assert music.number_in(said) == n


def test_the_volume_in_every_way_asked(tmp_path):
    """A real log, end to end: each request changes the level and says so; the
    level is remembered in a file and survives a restart."""
    kept = tmp_path / "music.json"
    p = player(tmp_path, lambda: 0.0, path=kept)
    assert p.level == 75 and not kept.exists()

    async def go():
        assert await music.answer(p, "louder") == "Volume 85 percent."
        assert await music.answer(p, "louder", "No, much more louder.") == \
            "Volume 100 percent — that's the maximum."
        assert await music.answer(p, "louder") == "Volume 100 percent — that's the maximum."
        assert await music.answer(p, "set", "make it 50% volume") == "Volume 50 percent."
        assert p.volume == pytest.approx(music.amplitude(50))
        assert await music.answer(p, "set", "Make it one percent.") == "Volume 1 percent."
        assert await music.answer(p, "louder") == "Volume 11 percent."
        assert await music.answer(p, "quieter") == \
            "Volume 10 percent — the quietest; say mute for silence."
        assert await music.answer(p, "set", "Can you go a hundred percent?") == \
            "Volume 100 percent — that's the maximum."
        assert await music.answer(p, "quieter", "much quieter") == "Volume 80 percent."
        assert await music.answer(p, "set", "Make it the loudest possible.") == \
            "Volume 100 percent — that's the maximum."
        assert await music.answer(p, "set", "And now make it very quiet") == "Volume 10 percent."
        assert await music.answer(p, "set", "half volume") == "Volume 50 percent."
        assert await music.answer(p, "volume") == "The music is at 50 percent."
        assert await music.answer(p, "mute") == "Muted." and p.level == 0 and p.volume == 0.0
        assert await music.answer(p, "volume") == "Muted."
        assert await music.answer(p, "unmute") == "Sound back: 50 percent."
        assert await music.answer(p, "set", "That's not 20%") == "Still 50 percent."
    asyncio.run(go())
    assert json.loads(kept.read_text()) == {"volume": 50, "unmuted": 50}
    again = player(tmp_path, lambda: 0.0, path=kept)      # a restart: the level remembered
    assert again.level == 50
    kept.write_text("not json")
    assert player(tmp_path, lambda: 0.0, path=kept).level == 75    # a broken file: the config
    assert player(tmp_path, lambda: 0.0, volume=0.25).level == 76  # the old 0-1 numbers


def test_answers_do_what_they_say(tmp_path):
    p, _clk, _screen, quiet = room(tmp_path)

    async def go():
        activity.BOARD.turn = talking()               # the asker is talking
        p.enabled = False
        assert await music.answer(p, "what") == "Nothing's playing."
        p.enabled = True
        assert (await music.answer(p, "what")).startswith("Not right now — it starts")
        reply = await music.answer(p, "play")
        assert p.enabled and p.now and reply == "Music on — as soon as we're done talking."
        assert not p.wanted                           # not over the asker's own words
        await asyncio.sleep(0.05)
        assert p.title                                # but the track is opened meanwhile
        assert await music.answer(p, "play") == "It's on — it starts as soon as we're done talking."
        assert (await music.answer(p, "what")).startswith("Not right now — ")   # paused: the truth
        quiet(1.0, idle=3.0)                          # the turn is over: now, not after 60 s
        p.step()
        assert p.wanted and p.target == pytest.approx(music.amplitude(75))
        assert await music.answer(p, "what") == f"This is {p.title}."
        p.gain = 0.1
        assert await music.answer(p, "play") == "It's playing."
        # a command is a voice too: the music fades out for it, and must come straight back
        activity.BOARD.turn = talking()
        p.step()
        assert not p.wanted and not p.now
        assert await music.answer(p, "louder") == "Volume 85 percent."       # 5 dB
        assert p.now                                  # back as soon as the turn is over
        quiet(1.0)
        p.step()
        assert p.wanted
        activity.BOARD.turn = talking()
        p.step()
        assert await music.answer(p, "quieter") == "Volume 75 percent."
        assert p.now
        assert await music.answer(p, "skip") == "Playing the next track."
        assert p.now
        assert await music.answer(p, "stop") == "Music off."
        assert not p.enabled and not p.wanted and p.target == 0.0
        assert await music.answer(p, "skip") == "Nothing's playing."
        activity.BOARD.turn = None
    asyncio.run(go())


def test_every_voice_reaches_the_transport_at_one_rate():
    """The first voice start with music on died on Pipecat's single output resampler:
    Kokoro at 24 kHz, then Piper at 22.05 kHz, both to 48 kHz."""
    from pipecat.frames.frames import OutputAudioRawFrame, TTSAudioRawFrame

    frames = [TTSAudioRawFrame(audio=b"\x10\x00" * 2400, sample_rate=24000, num_channels=1),
              TTSAudioRawFrame(audio=b"\x10\x00" * 2205, sample_rate=22050, num_channels=1),
              OutputAudioRawFrame(audio=b"\x10\x00" * 4800, sample_rate=48000, num_channels=1),
              TTSAudioRawFrame(audio=b"\x10\x00" * 2400, sample_rate=24000, num_channels=1)]
    down, _ = asyncio.run(run_test(music.RateUnifier(48000), frames_to_send=frames,
                                   expected_down_frames=None))
    audio = [f for f in down if isinstance(f, OutputAudioRawFrame)]
    assert len(audio) == 4 and all(f.sample_rate == 48000 for f in audio)
    assert all(f.num_frames == len(f.audio) // 2 for f in audio)
    # four tenths of a second at 48 kHz is 38,400 bytes; a streaming resampler holds a
    # filter tail at the start of each stream, so a little less arrives in these frames
    assert 28800 <= sum(len(f.audio) for f in audio) <= 38400
    assert len(audio[2].audio) == 9600                # already at 48 kHz: untouched


def test_speech_in_pieces_with_pauses_loses_nothing_on_its_way_to_48_khz():
    """Chatterbox streams a sentence in pieces ~0.27 s apart; Pipecat's resampler dropped
    its filter's audio after 0.2 s idle — 16-26 ms cut from a word at each, spliced: the
    pops. Now nothing is dropped, and the end comes out at TTSStoppedFrame."""
    import numpy as np
    from pipecat.frames.frames import OutputAudioRawFrame, TTSAudioRawFrame, TTSStoppedFrame
    from pipecat.tests.utils import SleepFrame

    t = np.arange(24000) / 24000
    voice = (8000 * np.sin(2 * np.pi * 180 * t)).astype(np.int16)
    pieces = [voice[i:i + 6000].tobytes() for i in range(0, 24000, 6000)]
    frames = []
    for piece in pieces:
        frames += [TTSAudioRawFrame(audio=piece, sample_rate=24000, num_channels=1),
                   SleepFrame(0.3)]
    down, _ = asyncio.run(run_test(music.RateUnifier(48000),
                                   frames_to_send=[*frames, TTSStoppedFrame()],
                                   expected_down_frames=None))
    out = np.frombuffer(b"".join(f.audio for f in down if isinstance(f, OutputAudioRawFrame)),
                        np.int16).astype(float)
    assert abs(len(out) - 48000) <= 2                  # all of it, tail included
    steps = np.abs(np.diff(out[2000:-2000]))           # a 180 Hz tone at 8,000: no splice
    assert steps.max() < 2 * np.pi * 180 / 48000 * 8000 * 1.2


def test_the_rule_answers_here_and_lets_the_rest_through(tmp_path):
    p = player(tmp_path, lambda: 0.0)
    p.enabled = False                                 # off until asked
    shown = []
    context = LLMContext(messages=[])
    activity.BOARD.turn = None

    def say(text):
        proc = music.MusicKeeper(p, show=shown.append)
        context.add_message({"role": "user", "content": STAMP + text})
        out = asyncio.run(run_test(proc, frames_to_send=[LLMContextFrame(context=context),
                                                         SleepFrame(0.05)],
                                   expected_down_frames=None))
        return out[0]

    down = say("tell me a joke")
    assert any(isinstance(f, LLMContextFrame) for f in down)
    assert "[Music:" not in context.get_messages()[-1]["content"]     # off: nothing to say
    down = say("play some music")
    said = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
    assert len(said) == 1 and said[0].startswith("Music on")
    assert not any(isinstance(f, LLMContextFrame) for f in down)
    assert context.get_messages()[-1]["role"] == "assistant"
    # what follows a reply about the music carries the truth about it, so the LLM never
    # says it queued or started it ("Music's queued — just say the word")
    down = say("tell me a joke")
    assert any(isinstance(f, LLMContextFrame) for f in down)         # on to the LLM
    note = context.get_messages()[-1]["content"]
    assert "[Music: NOT sounding now — '" in note and "paused because people are talking" in note
    assert "a few seconds after this conversation is over" in note and "never by you" in note
    context.add_message({"role": "assistant", "content": "No."})      # the LLM answered
    down = say("start it")                                           # the follow-up is ours
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["It's on — it starts as soon as we're done talking."]
    p.gain = 0.1
    down = say("what's playing?")
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == [f"This is {p.title}."]
    assert p._shown == p.title                        # the title ran across the screen
    down = say("music louder")
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Volume 85 percent."]
    assert shown[-1] == "Vol 85%"                     # the volume captioned
    down = say("what's the volume?")
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["The music is at 85 percent."]
    down = say("5% please")                           # right after a reply about the volume
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Volume 5 percent."]
    assert p.level == 5 and shown[-1] == "Vol 5%"
    down = say("make it 90 percent volume")
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Volume 90 percent."]
    down = say("mute")
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Muted."]
    assert shown[-1] == "Vol muted"
    down = say("unmute")
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Sound back: 90 percent."]
    assert music.request("5% please", True, after_volume=True) == "set"
    assert music.request("5% please", False, after_volume=True) is None
    # a sum just after "Volume 30 percent." is the calculator's
    for sum_ in ("What's 70 per...", "What is 70% of 125?", "Percent of one hundred twenty "
                 "five. No, what is 70% of 125?", "15 percent of 80", "what's 20 plus 30%",
                 "how much is 30% of 200", "ile jest 20 procent z 50", "70 times 3"):
        assert music.request(sum_, True, heard=True, after_volume=True) is None, sum_
    assert music.request("set the volume to 70% of the maximum", True) == "set"
    assert music.request("make it 70 percent", True, after_volume=True) == "set"
    say("how are you?")       # just after "Sound back: 90 percent.": may be about it
    assert f"SOUNDING now — '{p.title}' is playing" in context.get_messages()[-1]["content"]
    # on every turn, "Thank you.", "Uh-huh.", "Mowca." got "Music is playing."
    # and the screen "Music playing" — now only what may be about the music or the sound
    for said, noted in (("Thank you.", False), ("Uh-huh.", False), ("Mowca.", False),
                        ("It's so delicious.", False), ("what's that noise?", True),
                        ("is something on in the background?", True),
                        ("who's the artist?", True)):
        context.add_message({"role": "assistant", "content": "Sure."})
        say(said)
        assert ("[Music:" in context.get_messages()[-1]["content"]) == noted, said
    assert not music.about_sound("Stop it. Stop it.")         # over the news
    assert music.about_sound("Stop it. Stop it.", sounding=True)
    assert music.about_sound("stop the music")
    context.add_message({"role": "assistant", "content": f"This is {p.title}."})
    say("Who is it?")                                  # a follow-up to the track's title
    assert "[Music:" in context.get_messages()[-1]["content"]


def test_a_track_that_starts_sounding_is_announced_once(tmp_path):
    """The title runs across the screen when a track starts sounding — not when it is
    merely opened while people talk, and not again when it resumes."""
    shown = []
    p, _clk, _screen, quiet = room(tmp_path, show=lambda text, px: shown.append(text))

    async def go():
        p.enabled, p.now = True, True
        activity.BOARD.turn = talking(words=True)     # "play some music", still talking
        p.step()
        await asyncio.sleep(0.05)
        assert p.title and not p.wanted and shown == []    # opened, not announced
        quiet(1.0, idle=1.0)
        p.step()
        assert p.wanted and p._shown == p.title            # sounding: announced
        await asyncio.sleep(0.1)                           # the rendering, off the loop
        activity.BOARD.turn = talking()
        p.step()
        quiet(music.RESUME_S + 0.5, idle=1.0)
        p.step()
        assert p.wanted and p._shown == p.title            # the same track: not again
        p.show = None
        p._shown = ""
        p.step()
        assert p._shown == p.title                         # nothing without a screen
    asyncio.run(go())
    assert shown in ([], [p.title])                        # drawn when the fonts are here


def test_a_skip_cut_off_never_leaves_the_music_playing_untitled(tmp_path):
    """a TV's "she's talking about something else" skipped the track, the next
    words interrupted the skip while it waited for the old decoder, and the title was gone
    with the track playing on: every note after told the LLM nothing had started."""
    class SlowClose(FakeStream):
        async def close(self):
            await asyncio.sleep(1.0)
            self.ended = True

    async def go():
        p = player(tmp_path, lambda: 0.0)
        p._open = lambda path: SlowClose(path, seconds=30)
        p.enabled = True
        await p._open_next()
        job = asyncio.create_task(music.answer(p, "skip", "skip"))
        await asyncio.sleep(0.05)
        job.cancel()                                  # the interruption
        await asyncio.gather(job, return_exceptions=True)
        for _ in range(3):
            p.step()
            await asyncio.sleep(0.01)
        assert p.title and p.current is not None and "nothing has started" not in \
            music.state_note(p)
    asyncio.run(go())
    said = "I still see, she's still working, she's talking about something else, but"
    assert music.request(said, True) is None
    assert music.request("put something else on please", True) == "skip"


def test_music_cut_by_a_voice_is_still_playing_to_the_llm(tmp_path):
    """"Not so loud" over the music — the note said "NOT sounding now", and
    the LLM: "Volume lowered — no music playing now", nothing lowered."""
    p = player(tmp_path, lambda: 0.0)
    p.enabled, p.current = True, FakeStream(f"{ROOT}/A/01 - EDI - Brainwaves.mp3")
    p._cut = True                                     # faded down for the voice
    assert "PLAYING — 'EDI — Brainwaves'" in music.state_note(p)
    assert asyncio.run(music.answer(p, "what")) == "This is EDI — Brainwaves."
    p._cut = False
    assert "is paused because people are talking" in music.state_note(p)
    for said in ("Not so loud", "too loud", "a bit loud"):
        assert music.request(said, True, heard=True) == "quieter"
    assert music.request("too loud", False) is None
