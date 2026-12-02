"""Mowca run by voice alone, once it starts as a service and no terminal is at hand:
the power, the conversation, and how loud its own voice is. All rules: no
LLM on the way, which could only claim to have done them.

**The power** takes the whole sentence, with the name, every time: "Mowca, please shut
down now", "Mowca, please reboot now". A turn of just those words — nothing said in
passing has that shape, and a conversation going on (the address gate's window) is not
enough. So PowerKeeper stands *before* the gate, where the name is still on. Something
shorter ("shut down", "Mowca, reboot") gets a reply saying the whole phrase is needed:
the LLM would have said "Shutting down." and done nothing. That reply must not contain
the phrase — Mowca's own voice coming back through the microphones has been a turn
before — and a turn repeating what Mowca was just saying is ignored.
Typed turns never reach PowerKeeper: tests in --text cannot switch the Pi off.

**The conversation:** "clear context" empties it, as a person leaving does. Kept facts
("remember that…") and the journal are not the conversation and stay.

**The voice's volume:** a level 1-10, the meaning --volume always had (gain = level / 10,
so 5 is -6 dB), applied from the next chunk of speech and remembered in ~/.mowca/voice.json;
--volume overrides that for its run. The music has its own level. "voice louder" and
"speak up" are always the voice; a bare "louder" is the music's while the music is on,
the voice's otherwise or right after a reply about the voice. "Louder" climbs RUNGS,
about 3 dB a step: the same gain by single points is under 1 dB at the top, which goes
unheard (the music's lesson). 0 is for --volume only: a voice with no sound
could not say what it had done; "be quiet" is the way to silence.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shlex
from collections.abc import Awaitable, Callable
from pathlib import Path

from mowca import address, music
from mowca.announce import MOWCA_DIR

VOICE_PATH = MOWCA_DIR / "voice.json"
RUNGS = (1, 2, 3, 4, 5, 7, 10)
SAY_START_S = 6.0            # the farewell should start by then (a TTS that is down: go on)
SAY_END_S = 10.0             # ... and be over by then
COMMAND_TIMEOUT_S = 20.0

SAYS = {"poweroff": "Shutting down.", "reboot": "Rebooting."}
SHOWS = {"poweroff": "Bye", "reboot": "Reboot"}
NOT_SET_UP = {"poweroff": "Shutting down by voice isn't set up on this machine.",
              "reboot": "Rebooting by voice isn't set up on this machine."}
FAILED = {"poweroff": "I couldn't shut down. The command failed.",
          "reboot": "I couldn't reboot. The command failed."}
WHOLE_PHRASE = "I need the whole phrase for that: my name, please, the command, and now."
CLEARED = "Context cleared."

_VERB = r"(?P<off>shut\W*down|power\W*off)|(?P<boot>re\W*boot)"
_POWER = re.compile(rf"^\W*(?:please\W+(?:{_VERB})\W+now|"
                    rf"(?:(?P<off2>shut\W*down|power\W*off)|(?P<boot2>re\W*boot))\W+now\W+please)"
                    r"\W*$", re.I)
_LEAD = rf"(?:{address._PLEASE_EN}\W+)*"
_NEAR = re.compile(rf"^\W*{_LEAD}(?:shut\W*(?:yourself\W+)?down|power\W*(?:yourself\W+)?off|"
                   r"(?:turn|switch) yourself off|re\W*boot|restart)"
                   r"(?:\W+(?:yourself|the (?:pi|system|machine)|now|please|right now))*\W*$", re.I)
_CLEAR = re.compile(rf"^\W*{_LEAD}(?:(?:clear|wipe|reset|erase)\W+(?:(?:the|your|this|our)\W+)?"
                    r"(?:contexts?|contacts?|conversation|chat|history)|"
                    r"forget (?:this|the|our) conversation|"
                    r"(?:start )?(?:a )?new conversation)"
                    r"(?:\W+(?:now|please|thanks|thank you))*\W*$", re.I)


def power_request(said: str) -> str | None:
    """"poweroff" or "reboot" for the whole phrase with the name at its start or end;
    None for anything else, however close."""
    plain = address.unnamed(said)
    if plain == said.strip() or not address.named(said):
        return None
    m = _POWER.match(plain)
    if not m:
        return None
    return "poweroff" if m.group("off") or m.group("off2") else "reboot"


def near_power(said: str) -> bool:
    """The power asked for without the whole phrase."""
    return bool(_NEAR.match(address.unnamed(said)))


def wants_clear(said: str) -> bool:
    return bool(_CLEAR.match(address.unnamed(said)))


class VoiceVolume:
    """The level of Mowca's own voice, read by VolumeProcessor for every chunk."""

    def __init__(self, level: int, path: Path | None = None, remembered: bool = True,
                 log: Callable[[str], None] | None = None) -> None:
        self.level = level
        self._path, self._log = path, log or (lambda m: None)
        if path is not None and remembered:
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                self.level = max(1, min(10, int(json.loads(path.read_text())["level"])))

    @property
    def gain(self) -> float:
        return self.level / 10.0

    def set(self, level: int) -> int:
        self.level = max(1, min(10, int(level)))
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps({"level": self.level}))
            except OSError as e:
                self._log(f"voice: the level could not be remembered — {e}")
        return self.level

    def step(self, up: bool, rungs: int = 1) -> int:
        """`rungs` steps up or down RUNGS, from wherever the level is."""
        level = self.level
        for _ in range(rungs):
            ahead = [r for r in RUNGS if r > level] if up else [r for r in RUNGS if r < level]
            if ahead:
                level = ahead[0] if up else ahead[-1]
        return self.set(level)


_ENDS = r"(?:\W+(?:please|now|then|thanks|thank you))*\W*$"
_BIT = r"(?:(?:a )?(?:bit|little|tad|much|lot|way|far)\W+)*"
_VOICE_WORD = re.compile(r"\b(?:voice|speech)\b", re.I)
_NOT_THE_LEVEL = re.compile(r"\b(?:my voice|whose|who|learn|enrol\w*|which voice|what voice|"
                            r"different|another|why|timer|alarm|screen|brightness|battery|"
                            r"minutes?|seconds?|hours?)\b", re.I)
_UP = re.compile(r"\b(?:louder|loudly|up|raise|higher|too (?:quiet|soft|low)|"
                 r"not loud enough|can'?t hear you)\b", re.I)
_DOWN = re.compile(r"\b(?:quieter|softer|quietly|softly|lower|down|"
                   r"(?:not so|too|less|a bit) loud)\b", re.I)
# Without "voice" in it, only whole turns of these: a "louder" or a number in a sentence
# is not a setting, and "what's the volume of a cube?" is not about the voice at all.
_SPEAK = re.compile(rf"^\W*{_LEAD}(?:speak|talk)\W+{_BIT}(?:up|louder|quieter|softer|lower|down|"
                    rf"(?:more )?(?:loudly|quietly|softly)){_ENDS}", re.I)
_ADDRESSED = re.compile(rf"^\W*{_LEAD}(?:you(?:'re| are)?\W+(?:being\W+)?{_BIT}"
                        rf"(?:too|so|very) (?:loud|quiet|soft)|i can'?t hear you){_ENDS}", re.I)
_BARE = re.compile(rf"^\W*{_LEAD}(?:{_BIT}(?:louder|quieter|softer)|"
                   r"(?:turn )?(?:the )?volume (?:up|down)|turn (?:it|the volume) (?:up|down)|"
                   rf"(?:(?:that's|it's|it is|a bit|not so) )?too? (?:loud|quiet)){_ENDS}", re.I)
_SET = re.compile(rf"^\W*{_LEAD}(?:(?:set|make|put|turn|change|keep)\W+)?(?:(?:the|your)\W+)?"
                  r"(?P<what>voice(?: volume| level)?|speech(?: volume| level)?|volume|level|"
                  r"volume of your voice)\W+(?:(?:to|at|on)\W+)?N"
                  rf"(?:\W*(?:%|per ?cent))?(?:\W+out of (?:N|ten))?{_ENDS}", re.I)
_SET_AFTER = re.compile(rf"^\W*(?:(?:make it|set it to|go to|try)\W+)?N{_ENDS}", re.I)
_MOST = re.compile(r"\b(?:max(?:imum)?|loudest|full(?: volume)?|as loud as (?:it goes|possible|"
                   r"you can)|all the way up)\b", re.I)
_LEAST = re.compile(r"\b(?:min(?:imum)?|quietest|softest|lowest|as (?:quiet|soft|low) as "
                    r"(?:it goes|possible|you can)|all the way down)\b", re.I)
_MUTE = re.compile(r"\b(?:mute|silen(?:t|ce)|no sound)\b", re.I)
_ASK = re.compile(r"\b(?:what(?:'s| is)(?: the| your)?(?: voice)? (?:volume|level)|"
                  r"how loud (?:is your voice|are you)|what volume (?:is your voice|are you))"
                  r"\W*$|^\W*(?:the |your )?(?:voice )?volume\W*$", re.I)
_ASK_VOICE = re.compile(r"\b(?:what|how)\b.*\b(?:voice|speech)\b.*\b(?:volume|level|loud)\b|"
                        r"\b(?:what|how)\b.*\b(?:volume|level|loud)\b.*\b(?:voice|speech)\b", re.I)
_MUCH = re.compile(r"\b(?:much|a lot|way|far)\b", re.I)
VOICE_WORDS = 8              # with "voice" in it, a longer turn is a sentence, not a setting


def _numbered(said: str) -> str:
    return music._NUMBER_WORDS.sub("N", music._PERCENT.sub(
        lambda m: "N percent " if m.group("pc") else "N ", said))


def voice_request(said: str, music_on: bool = False,
                  after_voice: bool = False) -> tuple[str, int] | None:
    """What is asked of the voice's volume: ("set", level), ("louder" | "quieter", rungs),
    ("mute", 0), ("volume", 0) — or None. `music_on`: a bare "louder" is the music's;
    `after_voice`: Mowca just answered about the voice, so it is the voice's after all."""
    said = address.unnamed(said).strip()
    if _NOT_THE_LEVEL.search(said):
        return None
    voice = bool(_VOICE_WORD.search(said)) and len(said.split()) <= VOICE_WORDS
    bare_is_ours = not music_on or after_voice
    numbered = _numbered(said)
    named = voice or bool(_SPEAK.match(said) or _ADDRESSED.match(said))
    if (_ASK_VOICE.search(said) and voice) or (bare_is_ours and _ASK.search(said)):
        return "volume", 0
    if voice and _MUTE.search(said):
        return "mute", 0
    setting = _SET.match(numbered)
    if (setting and (bare_is_ours or "voice" in setting.group("what").lower()
                     or "speech" in setting.group("what").lower())) \
            or (after_voice and _SET_AFTER.match(numbered)):
        n = music.number_in(said)
        if n is not None:
            percent = bool(re.search(r"%|\bper ?cent\b", said, re.I))
            return "set", round(n / 10) if percent or n > 10 else n
    if not (named or (bare_is_ours and _BARE.match(said))):
        return None
    if _MOST.search(said):
        return "set", 10
    if _LEAST.search(said):
        return "set", 1
    rungs = 2 if _MUCH.search(said) else 1
    if _UP.search(said):                 # first: "too quiet" holds no downward word, but
        return "louder", rungs           # it would be read as nothing at all otherwise
    if _DOWN.search(said):
        return "quieter", rungs
    return None


def apply(volume: VoiceVolume, asked: tuple[str, int]) -> str:
    """Do it; the words to say, at the new level."""
    kind, n = asked
    if kind == "volume":
        return f"My voice is at {volume.level} out of 10."
    if kind == "mute" or (kind == "set" and n <= 0):
        return "One is as low as my voice goes. To stop me talking, tell me to be quiet."
    level = volume.set(n) if kind == "set" else volume.step(kind == "louder", n)
    edge = ", as loud as it goes" if level == 10 else ", as quiet as it goes" if level == 1 else ""
    return f"Voice at {level}{edge}."


async def run_command(command: str, log: Callable[[str], None],
                      timeout_s: float = COMMAND_TIMEOUT_S) -> bool:
    """The configured command, which must not wait on anyone: True when it succeeded."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *shlex.split(command), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    except (OSError, ValueError) as e:
        log(f"control: {command!r} did not start — {e}")
        return False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        log(f"control: {command!r} took over {timeout_s:g} s — stopped")
        return False
    if proc.returncode != 0:
        log(f"control: {command!r} failed, exit {proc.returncode}: "
            f"{out.decode(errors='replace').strip()[:200]}")
    return proc.returncode == 0


try:
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        Frame,
        LLMContextFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp
    from mowca.inject import person_said
    from mowca.replies import Replies, _plain_words

    def _rule_done() -> None:
        from mowca.activity import BOARD

        BOARD.begin("rules", mark=False)
        BOARD.end("rules", used=True)
        BOARD.answered()

    class PowerKeeper(FrameProcessor):
        """Before the address gate: the whole phrase, then the farewell, then the command
        (see the module's doc). A command that fails is said aloud, and Mowca carries on."""

        def __init__(self, commands: dict[str, str], said: Replies,
                     log: Callable[[str], None] | None = None,
                     show: Callable[[str], object] | None = None,
                     run: Callable[[str, Callable[[str], None]], Awaitable[bool]] = run_command,
                     say_start_s: float = SAY_START_S, say_end_s: float = SAY_END_S) -> None:
            super().__init__()
            self._commands, self._said = commands, said
            self._log, self._show = log or (lambda m: None), show or (lambda s: None)
            self._run = run
            self._say_start_s, self._say_end_s = say_start_s, say_end_s
            self._started, self._stopped = asyncio.Event(), asyncio.Event()
            self._going = False

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStartedSpeakingFrame):
                self._started.set()
                self._stopped.clear()   # a reply cut off just before is not the farewell's end
            elif isinstance(frame, BotStoppedSpeakingFrame):
                self._stopped.set()
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                content = messages[-1].get("content") if messages else None
                if messages and messages[-1].get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(content).split("\n")[0]
                    kind = power_request(said)
                    if kind and self._echo(said):
                        self._log(f"control: {said!r} is Mowca's own voice — ignored")
                        frame.context.set_messages(messages[:-1])
                        _rule_done()
                        return
                    if kind:
                        await self._power(frame.context, kind, said)
                        return
            await self.push_frame(frame, direction)

        def _echo(self, said: str) -> bool:
            last = self._said.last
            if last is None:
                return False
            words = " ".join(_plain_words(address.unnamed(said)))
            return words in " ".join(_plain_words(last.text))

        async def _power(self, context, kind: str, said: str) -> None:
            _rule_done()
            command = self._commands.get(kind, "")
            if self._going:
                return
            words = SAYS[kind] if command else NOT_SET_UP[kind]
            context.add_message({"role": "assistant", "content": words})
            self._log(f"control: heard {said!r} — {kind}"
                      + ("" if command else ", but no command is configured ([control])"))
            self._started.clear()
            self._stopped.clear()
            await self.push_frame(TTSSpeakFrame(words, append_to_context=False))
            if command:
                self._going = True
                self._show(SHOWS[kind])
                self.create_task(self._after_farewell(kind, command))

        async def _after_farewell(self, kind: str, command: str) -> None:
            try:
                await asyncio.wait_for(self._started.wait(), self._say_start_s)
                await asyncio.wait_for(self._stopped.wait(), self._say_end_s)
            except TimeoutError:
                self._log("control: the farewell was not heard to end — going on")
            self._log(f"control: running {command!r}")
            if not await self._run(command, self._log):
                self._going = False
                await self.push_frame(TTSSpeakFrame(FAILED[kind], append_to_context=False))

    class ControlKeeper(FrameProcessor):
        """Among the rules, ahead of the music's: "clear context", the voice's volume, and
        the reply to the power asked for without the whole phrase."""

        def __init__(self, volume: VoiceVolume, clear: Callable[[], Awaitable[None]],
                     music_on: Callable[[], bool] = lambda: False,
                     log: Callable[[str], None] | None = None,
                     show: Callable[[str], object] | None = None) -> None:
            super().__init__()
            self._volume, self._clear, self._music_on = volume, clear, music_on
            self._log, self._show = log or (lambda m: None), show or (lambda s: None)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                content = messages[-1].get("content") if messages else None
                if messages and messages[-1].get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(person_said(messages)).split("\n")[0]
                    before = messages[-2].get("content") if len(messages) > 1 else None
                    if await self._answered(frame.context, said, before):
                        return
            await self.push_frame(frame, direction)

        async def _answered(self, context, said: str, before: object) -> bool:
            if wants_clear(said):
                self._log(f"control: heard {said!r} — the conversation cleared")
                await self._clear()
                _rule_done()
                await self.push_frame(TTSSpeakFrame(CLEARED, append_to_context=False))
                return True
            if near_power(said):
                self._log(f"control: heard {said!r} — not the whole phrase, nothing done")
                await self._say(context, WHOLE_PHRASE)
                return True
            asked = voice_request(said, self._music_on(), after_voice=(
                isinstance(before, str) and before.startswith(("Voice at", "My voice is at"))))
            if asked is None:
                return False
            reply = apply(self._volume, asked)
            self._log(f"control: heard {said!r} — {asked[0]}: {reply}")
            self._show(f"Voice {self._volume.level}/10")
            await self._say(context, reply)
            return True

        async def _say(self, context, words: str) -> None:
            _rule_done()
            context.add_message({"role": "assistant", "content": words})
            await self.push_frame(TTSSpeakFrame(words, append_to_context=False))
except ModuleNotFoundError:  # pragma: no cover
    PowerKeeper = ControlKeeper = None  # type: ignore[assignment,misc]
