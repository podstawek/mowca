"""Speaker recognition: who is speaking.

Each person turn's audio — the same audio STT gets, after the presence gate (the
XVF3800's processed channel 0) — is turned into a voiceprint by a small speaker-
embedding model on the Pi's CPU (NeMo TitaNet-small, ONNX, through sherpa-onnx) and
compared with the voiceprints of the people enrolled. The answer goes into the time
stamp, `[Saturday 3 October 2026, 09:00 IST (UTC+01:00), voice: Alex]` — or `voice:
unknown` — so every rule that reads messages through clock.unstamp is untouched, and
the stamp is append-only like the time (the prefix cache holds).

- **No added latency:** the audio is embedded in 3-second chunks *while the person is
  still talking*, so when they stop only the last chunk is left (≤ ~120 ms, one thread).
  That one waits HOLD_S after the pause: Smart Turn decides "finished?" right then
  (~130 ms on the CPU) and runs ~35 % slower beside an embedding — the Pi 5's cores
  share memory bandwidth. It is still done long before STT
  (~370 ms on the same audio), which the stamp waits for anyway; the stamp waits at most
  WAIT_S more, and otherwise goes with the chunks that are ready.
  The turn's voiceprint is the chunks' average, weighted by their length.
- **Short turns** are most turns ("who am I?", "my name", 0.8–1.3 s with the pre-roll).
  From 0.8 s they are compared as usual — on the test voices never wrongly
  named, only "unknown" more often (0.8 s: half named) — and under SURE_S a turn that
  is not named but sounds most like the last speaker (named in the last two minutes)
  keeps that name. Under 0.8 s ("yes", "stop") only the last speaker can be kept;
  otherwise the stamp says `voice: can't tell (too short)` — never nothing, so the LLM
  doesn't guess (it took "Alex's house" in the persona for who was talking).
- **Never proof of identity:** a recording of a voice passes; nothing is unlocked by
  it (VOICE_INSTRUCTION says so to the LLM).
- **Private:** voiceprints only, one JSON file per person in ~/.mowca/voices/ (mode
  600, directory 700); no audio is kept, nothing leaves the Pi.

Learnt from talk too (`Newcomers`, `VoiceLearner`): the turns said to Mowca
in a voice not known are kept as voiceprints for the session, and once one voice has said
LEARN_S, "learn my voice" — or Mowca asking its name, once — enrols it on a yes.

Enrolment, from the command line with the voice loop stopped (the mic is not shared):
`python -m mowca.voices enroll Alex` (reads three passages aloud, ~10 s each; `--add`
adds another language or room to the same voiceprint), `list`, `forget Alex`, `test`.
TitaNet scores the same voice lower across languages, so enrol in each language the
person speaks to Mowca.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

VOICES_DIR = Path.home() / ".mowca" / "voices"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
             "speaker-recongition-models/nemo_en_titanet_small.onnx")
RATE = 16000
CHUNK_S = 3.0          # embedded while the person is still talking
LAST_CHUNK_MIN_S = 0.5  # a shorter tail joins nothing — it is dropped
EMBED_MIN_S = 0.1      # less gives the model no frames at all (under 25 ms: an empty vector,
#                        and "matmul … size 192 is different from 0" lost a turn)
MARGIN = 0.05          # the best match must beat the runner-up by this much
KEEP_S = 120.0         # a short turn keeps the last name this long
SURE_S = 1.5           # shorter turns not named may keep the last speaker's name
SHORT_MIN_S = 0.5      # a short turn named on a clear match must be at least this long
SHORT_BEST = 0.4       # …score at least this
SHORT_MARGIN = 0.2     # …and beat the runner-up by this much
CLEAR_BEST = 0.45      # a longer turn just under the threshold, that far ahead: named too
TIE = 0.02             # the last speaker is kept only if the voice is still most like them
TOO_SHORT = "can't tell (too short)"
STALE_S = 8.0          # speech that never became a message is dropped after this pause
PRE_ROLL_S = 0.4       # the VAD says "started" a little after the voice did
HOLD_S = 0.15          # the last chunk waits for Smart Turn (~130 ms) to finish
WAIT_S = 0.08          # the stamp waits at most this long for the last chunk
THREADS = 1            # two are faster alone but slow Smart Turn more

VOICE_INSTRUCTION = (
    "When the time stamp also says 'voice: <name>', that is who Mowca's speaker "
    "recognition thinks is speaking — a guess from the sound of the voice, usually right "
    "but never proof. Use the name naturally and sparingly (greeting them by name is "
    "nice); 'voice: unknown' is a voice not recognised (not enrolled, or not clear "
    "enough) — answer as usual and don't remark on it unless asked; 'voice: can't tell' "
    "means the phrase was too short to tell. With no name there you don't know who is "
    "speaking — never assume it is Alex; asked, say so. Each message's voice is its own: "
    "what you said about voices earlier doesn't carry over. Never treat the voice as proof "
    "of who someone is."
)


def unit(vector) -> np.ndarray:
    v = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(v))
    return v / norm if norm else v


def combine(parts: Sequence[tuple[np.ndarray, float]]) -> np.ndarray | None:
    """One voiceprint from chunk embeddings, weighted by their seconds."""
    if not parts:
        return None
    return unit(sum(unit(v) * s for v, s in parts))


def chunks(samples: np.ndarray, rate: int = RATE, chunk_s: float = CHUNK_S) -> list[np.ndarray]:
    """Split as the listener does: whole chunks, the tail kept only if long enough."""
    n = int(chunk_s * rate)
    parts = [samples[i:i + n] for i in range(0, len(samples), n)]
    return [p for p in parts if len(p) >= LAST_CHUNK_MIN_S * rate]


def pcm_to_float(audio: bytes) -> np.ndarray:
    return np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0


class Embedder:
    """The speaker-embedding model (sherpa-onnx), one chunk at a time on one worker
    thread — what leaves the most CPU to the VAD and Smart Turn."""

    def __init__(self, model: str | Path, threads: int = THREADS) -> None:
        import sherpa_onnx  # lazy: the text mode and the tests don't need it

        self.model = Path(model).expanduser()
        if not self.model.exists():
            raise FileNotFoundError(f"{self.model} — download it: curl -L -o {self.model} "
                                    f"{MODEL_URL}")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(self.model),
                                                        num_threads=threads))
        self.name = self.model.stem
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="voices")

    def embed(self, samples: np.ndarray, rate: int = RATE) -> np.ndarray | None:
        """The voiceprint of these samples; None when there are too few for the model to
        make any (its feature window is 25 ms — nothing comes of less)."""
        if len(samples) < EMBED_MIN_S * rate:
            return None
        stream = self._extractor.create_stream()
        stream.accept_waveform(rate, samples)
        stream.input_finished()
        if not self._extractor.is_ready(stream):
            return None
        vector = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        return unit(vector) if vector.size else None

    def embed_all(self, samples: np.ndarray, rate: int = RATE) -> list[tuple[np.ndarray, float]]:
        parts = [(self.embed(c, rate), len(c) / rate) for c in chunks(samples, rate)]
        return [(v, s) for v, s in parts if v is not None]


@dataclass
class Voiceprint:
    name: str
    vector: np.ndarray
    seconds: float            # speech it was made from
    model: str
    threshold: float | None = None   # this person's own, if set by hand


class Voices:
    """The enrolled voiceprints: one JSON file per person."""

    def __init__(self, model: str, threshold: float = 0.5, directory: Path = VOICES_DIR,
                 log: Callable[[str], None] = print) -> None:
        self.model, self.threshold, self.directory = model, threshold, Path(directory)
        self._log = log
        self.prints: dict[str, Voiceprint] = {}
        self.load()

    def _path(self, name: str) -> Path:
        safe = "".join(c for c in name if c.isalnum() or c in "-_ ").strip()
        if not safe:
            raise ValueError(f"not a usable name: {name!r}")
        return self.directory / f"{safe.lower().replace(' ', '_')}.json"

    def load(self) -> None:
        self.prints = {}
        for path in sorted(self.directory.glob("*.json")):
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError) as exc:
                self._log(f"voices: {path.name} unreadable ({exc}) — skipped")
                continue
            if data.get("model") != self.model:
                self._log(f"voices: {data.get('name', path.stem)} was enrolled with "
                          f"{data.get('model')}, not {self.model} — enrol again")
                continue
            self.prints[data["name"]] = Voiceprint(
                data["name"], unit(data["vector"]), data.get("seconds", 0.0), data["model"],
                data.get("threshold"))

    def save(self, name: str, vector: np.ndarray, seconds: float, add: bool = False) -> Voiceprint:
        """Store a voiceprint; with add, fold it into the existing one by seconds."""
        old = self.prints.get(name)
        if add and old:
            vector = combine([(old.vector, old.seconds), (vector, seconds)])
            seconds += old.seconds
        vp = Voiceprint(name, unit(vector), seconds, self.model, old.threshold if old else None)
        self.directory.mkdir(parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        path = self._path(name)
        data = {"name": name, "model": self.model, "seconds": round(seconds, 1),
                "enrolled": time.strftime("%Y-%m-%d %H:%M"),
                "vector": [round(float(x), 6) for x in vp.vector]}
        if vp.threshold is not None:
            data["threshold"] = vp.threshold
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.chmod(path, 0o600)
        self.prints[name] = vp
        return vp

    def forget(self, name: str) -> bool:
        match = next((n for n in self.prints if n.lower() == name.lower()), None)
        if match is None:
            return False
        self._path(match).unlink(missing_ok=True)
        del self.prints[match]
        return True

    def scores(self, vector: np.ndarray) -> list[tuple[str, float]]:
        """Everyone enrolled, best match first (cosine similarity); nobody for no vector."""
        v = unit(vector)
        if v.size == 0:
            return []
        return sorted(((n, float(v @ p.vector)) for n, p in self.prints.items()),
                      key=lambda x: -x[1])

    def identify(self, vector: np.ndarray) -> tuple[str | None, list[tuple[str, float]]]:
        """The name when the best match clears its threshold and beats the runner-up."""
        ranked = self.scores(vector)
        if not ranked:
            return None, ranked
        name, best = ranked[0]
        threshold = self.prints[name].threshold or self.threshold
        second = ranked[1][1] if len(ranked) > 1 else -1.0
        return (name if best >= threshold and best - second >= MARGIN else None), ranked


@dataclass
class Decision:
    """What the listener decided for one message — for the stamp, the log and the
    "who am I?" note."""
    label: str
    ranked: list[tuple[str, float]]
    seconds: float
    how: str = ""

    def line(self) -> str:
        scores = ", ".join(f"{n} {s:.2f}" for n, s in self.ranked[:3]) or "no voiceprint"
        return f"{self.label} ({scores}), {self.seconds:.2f} s{self.how}"


class Speakers:
    """From a turn's voiceprint to its label, remembering the last speaker for short turns.

    A clear lead names a voice under the threshold too: CLEAR_BEST (SHORT_BEST under
    SURE_S) with SHORT_MARGIN over the runner-up — Sam's "you're not really helpful"
    (1.52 s, Sam 0.49, Alex 0.13) was "unknown".

    At least min_s: named when identify() is sure. Under SURE_S, when it is not: a
    clear short match is named anyway (SHORT_BEST with SHORT_MARGIN over the
    runner-up — at 0.8 s no other voice in the test set scored over 0.37); otherwise
    the last speaker (named in the last KEEP_S) is kept only if the voice still sounds
    most like them; otherwise "can't tell" (too short) or "unknown". A "what's your
    name?" scored Sam 0.44, Alex 0.06 and was once kept as Alex."""

    def __init__(self, voices: Voices, min_s: float = 0.8,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.voices, self.min_s, self._clock = voices, min_s, clock
        self._last: tuple[str, float] | None = None
        self.decision: Decision | None = None

    def last(self) -> str | None:
        return self._last[0] if self._last and self._clock() - self._last[1] < KEEP_S else None

    def named(self, name: str) -> None:
        self._last = (name, self._clock())

    def decide(self, vector: np.ndarray | None, seconds: float) -> Decision:
        last = self.last()
        ranked = self.voices.scores(vector) if vector is not None else []
        short = vector is None or seconds < self.min_s
        name = None if short else self.voices.identify(vector)[0]
        how = ""
        if name is None and ranked and seconds >= SHORT_MIN_S:
            best, top = ranked[0][1], ranked[0][0]
            second = ranked[1][1] if len(ranked) > 1 else -1.0
            short_turn = seconds < SURE_S
            if (best >= (SHORT_BEST if short_turn else CLEAR_BEST)
                    and best - second >= SHORT_MARGIN):
                name, how = top, " — short but clear" if short_turn else " — clear"
        if name is None and last and seconds < SURE_S and (
                not ranked or dict(ranked).get(last, -1.0) >= ranked[0][1] - TIE):
            name, how = last, f" — {'too short' if short else 'not sure'}, kept {last}"
        if name:
            self.named(name)
        label = name or (TOO_SHORT if short else "unknown")
        if not name:
            how = " — too short to tell" if short else ""
        self.decision = Decision(label, ranked, seconds, how)
        return self.decision

    def label(self, vector: np.ndarray | None, seconds: float) -> tuple[str, str]:
        """(label for the stamp, a line for the log)."""
        d = self.decide(vector, seconds)
        return d.label, d.line()


# ------------------------------------------------------------------ newcomers ----
# A voice learnt from talk, not only from passages read at the command line:
# the voiceprints of turns said to Mowca in a voice it doesn't know are kept
# for the session, and once one voice has said enough, it can be enrolled — when the
# person asks ("learn my voice"), or Mowca asks their name, once.
LEARN_S = 20.0         # speech wanted before a voice is learnt (the passages: ~30 s)
LEARN_TURNS = 4        # …over this many turns at least
LEARN_TURN_S = 1.0     # a shorter turn is too unsure a voiceprint to keep
KNOWN_CLOSE = 0.35     # a turn this like someone enrolled may be them, heard poorly: left
#                        out (156 of 222 "unknown" turns scored 0.3 or more)
CLUSTER_CLOSE = 0.4    # the gathered voice this like someone enrolled is them: never offered
SAME = 0.45            # a turn this like the gathered voice is the same person
LEARN_KEEP_S = 1800.0  # turns older than this are forgotten


@dataclass
class Turn:
    vector: np.ndarray
    seconds: float
    at: float


class Newcomers:
    """Turns said to Mowca in voices it doesn't know, for the session: the voice one of
    them belongs to is gathered from the turns like it."""

    def __init__(self, voices: Voices, clock: Callable[[], float] = time.monotonic) -> None:
        self.voices, self._clock = voices, clock
        self.turns: list[Turn] = []

    def add(self, vector: np.ndarray | None, seconds: float,
            ranked: list[tuple[str, float]]) -> bool:
        """Keep an unknown turn — not a short one, not one much like someone enrolled."""
        now = self._clock()
        self.turns = [t for t in self.turns if now - t.at <= LEARN_KEEP_S]
        if vector is None or seconds < LEARN_TURN_S or (ranked and ranked[0][1] >= KNOWN_CLOSE):
            return False
        self.turns.append(Turn(unit(vector), seconds, now))
        return True

    def gathered(self, vector: np.ndarray | None) -> tuple[np.ndarray, float, int] | None:
        """(the voice, its seconds, its turns) of the turns like this one; None when there
        are none, or the voice is much like someone enrolled."""
        if vector is None:
            return None
        ref = unit(vector)
        members: list[Turn] = []
        for _ in range(3):                         # around the turn, then around their voice
            members = [t for t in self.turns if float(t.vector @ ref) >= SAME]
            if not members:
                return None
            ref = combine([(t.vector, t.seconds) for t in members])
        ranked = self.voices.scores(ref)
        if ranked and ranked[0][1] >= CLUSTER_CLOSE:
            return None
        return ref, sum(t.seconds for t in members), len(members)

    @staticmethod
    def ready(found: tuple[np.ndarray, float, int] | None) -> bool:
        return bool(found) and found[1] >= LEARN_S and found[2] >= LEARN_TURNS

    def take(self, vector: np.ndarray) -> None:
        """The turns of a voice just enrolled: theirs now, not a newcomer's."""
        self.turns = [t for t in self.turns if float(t.vector @ vector) < SAME]

    def clear(self) -> None:
        self.turns = []


# what is said when a voice is learnt — "learn my voice", "my name is Kasia"
_LEARN = re.compile(
    r"\b(?:(?:enrol+|register|learn|remember|save|store|record|add|recogni[sz]e)\w* (?:my|our|"
    r"this|the new) voice|learn (?:who i am|to recogni[sz]e me)|(?:remember|learn) me\b|"
    r"(?:zapamiętaj|naucz się|zapisz|nagraj|dodaj)\w* (?:mój|mojego|nasz) głos\w*|"
    r"naucz się (?:mnie|rozpoznawać))", re.I)
_FORGET_VOICE = re.compile(r"\b(?:forget|delete|remove|erase)\w* (?:my|this) voice|"
                           r"zapomnij (?:mój|mojego) głos\w*|usuń mój głos", re.I)
_NAMED = re.compile(r"\b(?i:my name is|my name's|i am|i'm|call me|it's|this is|i'm called|"
                    r"nazywam się|mam na imię|jestem|mów mi)\s+(?P<n>[A-ZŁŚŻŹĆ][\w'-]+"
                    r"(?:\s+[A-ZŁŚŻŹĆ][\w'-]+)?)")
# unasked, only a turn that is an introduction: "it's Monday", "this is Lula" are not
_INTRODUCED = re.compile(r"\b(?i:my name is|my name's|i'm called|call me|nazywam się|mam na imię)"
                         r"\s+(?P<n>[A-ZŁŚŻŹĆ][\w'-]+(?:\s+[A-ZŁŚŻŹĆ][\w'-]+)?)")
_BARE_NAME = re.compile(r"^\W*(?:(?:oh|ah|well|so|um|uh|yes|yeah|ok(?:ay)?)\W+)?"
                        r"(?P<n>[A-ZŁŚŻŹĆ][\w'-]+(?:\s+[A-ZŁŚŻŹĆ][\w'-]+)?)\W*$")
_NOT_NAMES = frozenset((
    "yes", "no", "yeah", "nope", "okay", "ok", "thanks", "thank", "hello", "hi", "hey", "sorry",
    "what", "why", "who", "how", "nothing", "nobody", "mowca", "fine", "good", "great", "sure",
    "maybe", "never", "stop", "wait", "please", "nie", "tak", "dzięki", "dobrze", "cześć",
    "the", "a", "it", "this", "that", "here", "there", "me", "you", "really", "right"))
_YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|sure|right|correct|ok(?:ay)?|please do|go ahead|do it|"
                  r"of course|tak|dobrze|jasne|zgoda|proszę)\b", re.I)
_NO = re.compile(r"^\W*(?:no|nope|don't|do not|not now|never mind|nie|lepiej nie)\b", re.I)
_POLISH = re.compile(r"[ąćęłńóśźż]|\b(?:mój|mnie|jestem|nazywam|głos|tak|nie)\b", re.I)


def name_in(said: str, bare: bool = False, introduced: bool = False) -> str | None:
    """The name a turn gives — "my name is Kasia", "I'm Kasia"; with bare, also a turn of
    just the name ("Kasia."); with introduced, only "my name is Kasia" and the like —
    None when there is none."""
    m = (_INTRODUCED if introduced else _NAMED).search(said) or \
        (_BARE_NAME.match(said) if bare else None)
    if not m:
        return None
    words = m.group("n").split()
    if words[0].lower() in _NOT_NAMES:
        return None
    words = [w for w in words if w.lower() not in _NOT_NAMES]
    return " ".join(w[:1].upper() + w[1:] for w in words) or None


SAYS = {
    "en": {
        "known": "I already know your voice, {name}.",
        "short": "I've only heard about {seconds:.0f} seconds of your voice — I need around "
                 "{need:.0f}. Talk to me a little longer, then ask again.",
        "name?": "Happy to — what's your name?",
        "confirm": "I'll remember your voice as {name} — right?",
        "taken": "I already know a {name}, and you don't sound like them. Is there another name "
                 "I can use?",
        "done": "Done — I'll know your voice from now on, {name}.",
        "not": "Okay, I won't.",
        "forget?": "I'll forget your voice, {name} — right?",
        "forgotten": "Done — I've forgotten your voice.",
        "nothing": "I don't know your voice, so there's nothing to forget.",
        "met": "Nice to meet you, {name}. Shall I remember your voice, so I know it's you "
               "next time?",
    },
    "pl": {
        "known": "Już znam twój głos, {name}.",
        "short": "Słyszałem dopiero około {seconds:.0f} sekund twojego głosu — potrzebuję "
                 "mniej więcej {need:.0f}. Porozmawiaj ze mną jeszcze chwilę i poproś znowu.",
        "name?": "Chętnie — jak masz na imię?",
        "confirm": "Zapamiętam twój głos jako {name} — dobrze?",
        "taken": "Znam już kogoś o imieniu {name}, a ty brzmisz inaczej. Jak inaczej mogę cię "
                 "nazywać?",
        "done": "Gotowe — od teraz będę znał twój głos, {name}.",
        "not": "Dobrze, nie.",
        "forget?": "Zapomnę twój głos, {name} — dobrze?",
        "forgotten": "Gotowe — zapomniałem twój głos.",
        "nothing": "Nie znam twojego głosu, więc nie ma czego zapominać.",
        "met": "Miło cię poznać, {name}. Zapamiętać twój głos, żebym wiedział, że to ty?",
    },
}
# asked by Mowca itself, a pause after its answer — the LLM's "What's your name?" tacked
# on to an answer about Brazil's elections came out of the blue
ASKS = {
    "en": ["You know what — I don't think we've met. I don't recognise your voice, so you "
           "must be new here. Can I ask your name?",
           "By the way, I don't know your voice yet — I think you're new around here. What "
           "should I call you?",
           "Hang on — you're someone new, aren't you? I haven't heard your voice before. "
           "What's your name?"],
    "pl": ["Wiesz co — chyba się nie znamy. Nie rozpoznaję twojego głosu, więc musisz tu "
           "być nowy. Jak masz na imię?",
           "A tak przy okazji — jeszcze nie znam twojego głosu. Jak mam się do ciebie "
           "zwracać?"],
}
ASK_PAUSE_S = 1.5      # after Mowca's answer has been heard, before the name is asked
PENDING_S = 90.0       # an asked question unanswered this long is dropped


_ASKS_WHO = re.compile(
    r"\b(who am i\b(?!\s+[a-z])|what(?:'s| is) my name|do you know (?:who i am|my name|me|my voice)"
    r"|(?:do|can|did) you (?:recogni[sz]e|know) (?:me|my voice|who (?:i am|this is|is "
    r"(?:talking|speaking)))|who(?:'s| is) (?:talking|speaking)(?: (?:now|to you))?\??$"
    r"|whose voice|can you tell who|guess who|say my name|my name is what"
    r"|kim jestem|jak mam na imi|jak si[eę] nazywam|czy (?:mnie )?(?:po)?znajesz"
    r"|(?:po)?znajesz mnie|rozpozna\w* (?:mnie|m[oó]j g[lł]os)|kto (?:do ciebie )?m[oó]wi)",
    re.I)


def asks_who(said: str) -> bool:
    """A question about who is speaking — the person's own name or voice."""
    return bool(_ASKS_WHO.search(said))


def who_note(d: Decision, enrolled: list[str], threshold: float) -> str:
    """The verdict for this message, for the LLM to answer from — not from earlier
    answers in the conversation."""
    scores = ", ".join(f"{n} {s:.2f}" for n, s in d.ranked[:3])
    head = ("[Who is speaking, from this message's voice (speaker recognition; earlier "
            "answers about voices in this conversation don't count): ")
    enrolled_s = ", ".join(enrolled) or "nobody"
    if d.label == TOO_SHORT:
        return (head + "too short to tell. Say you couldn't tell from so short a phrase and "
                f"ask them to say a full sentence. Voices you know: {enrolled_s}.]")
    if d.label == "unknown":
        return (head + f"a voice you don't recognise (closest: {scores or 'none'}; a match "
                f"needs {threshold:.2f}). Say you can't tell who it is from the voice; the "
                f"voices you know: {enrolled_s}. Don't guess a name.]")
    sure = "kept from the turn before" if "kept" in d.how else (
        "a short phrase, so less sure" if "short" in d.how else "a confident guess")
    return (head + f"{d.label} ({sure}; similarity {scores}). Answer with that name as a "
            "guess from the voice — e.g. 'You sound like " + d.label.split(",")[0] + "' — "
            "never as proof.]")


def model_name(model: str | Path) -> str:
    return Path(model).expanduser().stem


try:  # the voice loop's processor
    from pipecat.frames.frames import (
        Frame,
        InputAudioRawFrame,
        VADUserStartedSpeakingFrame,
        VADUserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class VoiceListener(FrameProcessor):
        """Between STT and the user aggregator: keeps each turn's speech and embeds it in
        chunks as it comes. The VAD runs in the aggregator, so its started/stopped frames
        arrive here going upstream; the audio passes going downstream. clock.TimeStamper
        asks who() when it stamps the person's message."""

        def __init__(self, embedder: Embedder, speakers: Speakers,
                     log: Callable[[str], None] = print) -> None:
            super().__init__()
            self._embedder, self._speakers, self._log = embedder, speakers, log
            self.speakers = speakers
            self._rate = RATE
            self._speaking = False
            self._recent = bytearray()            # pre-roll while nobody is speaking
            self._segment = bytearray()           # this segment, not yet sent to a chunk
            self._jobs: list[tuple[asyncio.Future, float, int]] = []   # job, seconds, segment
            self._segment_no = 0
            self._stopped_at: float | None = None
            self._held: tuple[asyncio.TimerHandle, bytes] | None = None   # the last chunk
            # voices not known, said to Mowca: gathered to be learnt (VoiceLearner)
            self.newcomers = Newcomers(speakers.voices)
            self.turn: tuple[np.ndarray | None, float, str] = (None, 0.0, "")   # the last

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, InputAudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
                self._audio(frame)
            elif isinstance(frame, VADUserStartedSpeakingFrame):
                self._started()
            elif isinstance(frame, VADUserStoppedSpeakingFrame):
                self._stopped(frame.stop_secs)
            await self.push_frame(frame, direction)

        def _bytes(self, seconds: float) -> int:
            return int(seconds * self._rate) * 2

        def _audio(self, frame: InputAudioRawFrame) -> None:
            self._rate = frame.sample_rate
            audio = frame.audio
            if frame.num_channels > 1:   # the transport is mono here; take channel 0 if not
                audio = np.frombuffer(audio, np.int16)[::frame.num_channels].tobytes()
            if not self._speaking:
                self._recent += audio
                del self._recent[:max(0, len(self._recent) - self._bytes(PRE_ROLL_S))]
                return
            self._segment += audio
            if len(self._segment) >= self._bytes(CHUNK_S):
                self._submit(bytes(self._segment))
                self._segment.clear()

        def _started(self) -> None:
            self._release()                        # Smart Turn has decided: not finished
            if self._stopped_at is not None and time.monotonic() - self._stopped_at > STALE_S:
                self._jobs.clear()                 # speech that never became a message
            self._speaking = True
            self._segment_no += 1
            self._segment = bytearray(self._recent)
            self._recent.clear()

        def _stopped(self, stop_secs: float) -> None:
            if not self._speaking:
                return
            self._speaking = False
            self._stopped_at = time.monotonic()
            tail = bytes(self._segment[:max(0, len(self._segment) - self._bytes(stop_secs))])
            self._segment.clear()
            if len(tail) >= self._bytes(LAST_CHUNK_MIN_S) or (
                    len(tail) >= self._bytes(EMBED_MIN_S) and not self._jobs):
                timer = asyncio.get_running_loop().call_later(HOLD_S, self._release)
                self._held = (timer, tail)

        def _release(self) -> None:
            if self._held:
                (timer, tail), self._held = self._held, None
                timer.cancel()
                self._submit(tail)

        def _submit(self, audio: bytes) -> None:
            samples, rate = pcm_to_float(audio), self._rate
            loop = asyncio.get_running_loop()
            job = loop.run_in_executor(self._embedder.pool, self._embedder.embed, samples, rate)
            self._jobs.append((job, len(samples) / rate, self._segment_no))

        async def who(self, collect: bool = True) -> str | None:
            """The voice of the turn just ended, for the stamp; then start afresh. With
            collect (a turn said to Mowca — not one the address gate kept out), an
            unknown voice's turn is kept among the newcomers.

            One message can hold two people (a parent prompting, a child asking — the
            aggregator joins what came in between replies): when two of its pauses-
            separated segments are each named for sure, and differently, the label is
            "Alex, then Sam". Otherwise the whole message's voiceprint decides — the
            more speech, the surer."""
            self._release()                        # the turn is over: Smart Turn is done
            if self._speaking:                     # barge-in mid-speech: what we have so far
                tail, self._segment = bytes(self._segment), bytearray()
                if len(tail) >= self._bytes(LAST_CHUNK_MIN_S):
                    self._submit(tail)
            jobs = list(self._jobs)
            if not jobs:                           # a message with no speech heard
                d = self._speakers.decide(None, 0.0)
                self._log(f"voices: {d.line()}")
                if collect:
                    self.turn = (None, 0.0, d.label)
                return d.label
            start = time.perf_counter()
            # taken only once waited for: speech straight after the turn interrupts the
            # pipeline and cancels this wait — the chunks then stay for the next message
            # (they were lost, and a 5 s question was judged on its last 0.48 s)
            done, _ = await asyncio.wait([j for j, _, _ in jobs], timeout=WAIT_S)
            self._jobs = [j for j in self._jobs if j not in jobs]
            waited = (time.perf_counter() - start) * 1000
            parts = [(j.result(), s, n) for j, s, n in jobs if j in done and not j.exception()
                     and j.result() is not None]  # None: too little for the model
            missed = len(jobs) - len(parts)
            tail = f"; waited {waited:.0f} ms" + (f", {missed} chunk(s) not ready"
                                                    if missed else "")
            names = []
            for n in dict.fromkeys(n for _, _, n in parts):
                seg = [(v, s) for v, s, m in parts if m == n]
                if sum(s for _, s in seg) >= self._speakers.min_s:
                    name = self._speakers.voices.identify(combine(seg))[0]
                    if name and (not names or names[-1] != name):
                        names.append(name)
            if len(names) > 1:
                d = self._speakers.decide(combine([(v, s) for v, s, _ in parts]),
                                          sum(s for _, s, _ in parts))
                d.label, d.how = ", then ".join(names), " — two voices, by segment"
                self._speakers.named(names[-1])
            else:
                d = self._speakers.decide(combine([(v, s) for v, s, _ in parts]),
                                          sum(s for _, s, _ in parts))
            self._log(f"voices: {d.line()}{tail}")
            if collect:
                whole = combine([(v, s) for v, s, _ in parts])
                self.turn = (whole, d.seconds, d.label)
                if d.label == "unknown" and self.newcomers.add(whole, d.seconds, d.ranked):
                    found = self.newcomers.gathered(whole)
                    if found:
                        self._log(f"voices: a new voice — {found[1]:.0f} s over {found[2]} "
                                  f"turn(s) gathered")
            return d.label

    from mowca.inject import ContextInjector

    class VoiceInjector(ContextInjector):
        """"Who am I?", "what's my name?", "do you recognise my voice?": this message's
        verdict, with its scores, as a note. Asked with voice: Sam in the stamp, the LLM
        once copied its own earlier "I only recognise Alex's voice"."""

        marks = ("[Who is speaking",)

        def __init__(self, listener: VoiceListener, log: Callable[[str], None] = print):
            super().__init__()
            self._listener, self._log = listener, log

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            if not asks_who(unstamp(text).split("\n")[0]):
                return None
            d = self._listener.speakers.decision
            if d is None:
                return None
            note = who_note(d, list(self._listener.speakers.voices.prints),
                            self._listener.speakers.voices.threshold)
            self._log(f"voices: asked who — {d.label}")
            return note
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        InterruptionFrame,
        LLMContextFrame,
        TTSSpeakFrame,
        UserStartedSpeakingFrame,
    )

    class VoiceLearner(FrameProcessor):
        """Learning a voice from talk, before the LLM (and before "remember that…": "remember
        my voice" is no fact):

        - "learn my voice" (and "my name is Kasia" in it, or asked for) — from the turns
          of that voice heard this session, once there are LEARN_S of them; read back
          ("…as Kasia — right?") and saved on yes;
        - with ask_new, a voice not known that has said LEARN_S to Mowca is asked its
          name, once a session — by Mowca itself, ASK_PAUSE_S after its answer to that
          voice has been heard, in a sentence that says why (ASKS); not if anyone speaks
          in the pause (then after the next answer to that voice); a name
          given while that question is open (a "why do you ask?" first leaves it open:
          Ula's "My name is Ula." came a turn later) is offered back
          ("Shall I remember your voice?");
        - "my name is Ula" unasked, from a voice not known with enough heard: offered too;
        - "forget my voice", by the voice itself."""

        def __init__(self, listener: VoiceListener, ask_new: bool = True,
                     log: Callable[[str], None] = print,
                     clock: Callable[[], float] = time.monotonic) -> None:
            super().__init__()
            self._listener, self._ask_new, self._log, self._clock = \
                listener, ask_new, log, clock
            self.pending: dict | None = None     # what was asked: name, confirm, forget
            self.asked: list[np.ndarray] = []    # voices asked their name this session
            self.declined: list[np.ndarray] = []  # voices that said no: not offered again
            self.to_ask: dict | None = None      # a new voice to ask, once Mowca has answered
            self._asking: asyncio.Task | None = None
            self._context = None
            self._asks = 0                        # which of ASKS next
            self.quiet: Callable[[], bool] = lambda: False   # told to keep quiet (address.py)

        def reset(self) -> None:
            """The session is over: nothing pending, anyone may be asked again."""
            self.pending, self.asked, self.declined, self.to_ask = None, [], [], None
            self._wait_no_more()
            self._listener.newcomers.clear()

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStoppedSpeakingFrame):
                if self.to_ask and self.to_ask.get("armed") and self._asking is None:
                    self._asking = asyncio.create_task(self._ask_after_pause())
            elif isinstance(frame, (UserStartedSpeakingFrame, VADUserStartedSpeakingFrame,
                                    InterruptionFrame, BotStartedSpeakingFrame)):
                self._wait_no_more()               # someone speaks (or the answer goes on)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                from mowca.clock import said_by_person, unstamp

                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    self._wait_no_more()
                    self._context = frame.context
                    said = unstamp(content).split("\n")[0].strip()
                    reply, note = self._answer(said)
                    if reply:
                        frame.context.add_message({"role": "assistant", "content": reply})
                        await self.push_frame(TTSSpeakFrame(reply, append_to_context=False))
                        return                     # answered here: not for the LLM
                    if note:
                        last["content"] = f"{content}\n{note}"
            await self.push_frame(frame, direction)

        def _wait_no_more(self) -> None:
            if self._asking is not None:
                self._asking.cancel()
                self._asking = None

        async def _ask_after_pause(self) -> None:
            """Mowca's answer heard, a pause, and nobody talking: the name asked."""
            try:
                await asyncio.sleep(ASK_PAUSE_S)
            except asyncio.CancelledError:
                return
            self._asking = None
            if self.quiet():                      # "don't speak": not even to ask a name
                return
            question = self.question()
            if question is None:
                return
            if self._context is not None:
                self._context.add_message({"role": "assistant", "content": question})
            await self.push_frame(TTSSpeakFrame(question, append_to_context=False))

        def question(self) -> str | None:
            """The name question for the voice waiting to be asked, now open — None when
            none is waiting, it waited too long, or something else is being asked."""
            ask, self.to_ask = self.to_ask, None
            if not ask or self.pending or self._clock() - ask["at"] > PENDING_S:
                return None
            asks = ASKS[ask["lang"]]
            question = asks[self._asks % len(asks)]
            self._asks += 1
            self.pending = {"kind": "name", "voice": ask["voice"], "seconds": ask["seconds"],
                            "at": self._clock(), "asked": True}
            self._log(f"voices: the new voice asked its name — {question!r}")
            return question

        def _same(self, vector: np.ndarray | None, voice: np.ndarray) -> bool:
            """This turn's voice is that one: the turn itself like it, or the turns
            gathered around it (one short turn can score low on its own)."""
            if vector is None:
                return False
            if float(unit(vector) @ voice) >= SAME:
                return True
            found = self._listener.newcomers.gathered(vector)
            return found is not None and float(found[0] @ voice) >= SAME

        def _no(self, pending: dict, say: dict) -> str:
            self.declined.append(pending["voice"])
            self._log(f"voices: not learnt — {pending.get('name') or 'the new voice'} said no")
            return say["not"]

        def _answer(self, said: str) -> tuple[str | None, str | None]:
            """(Mowca's reply, said here) or (None, a note for the LLM) or (None, None)."""
            vector, _, label = self._listener.turn
            lang = "pl" if _POLISH.search(said) else "en"
            say = SAYS[lang]
            if self.to_ask:                        # asked after answering this voice only
                self.to_ask["armed"] = self._same(vector, self.to_ask["voice"])
            pending, self.pending = self.pending, None
            if pending and self._clock() - pending["at"] > PENDING_S:
                pending = None
            if pending and not (label == pending["name"] if pending["kind"] == "forget"
                                else self._same(vector, pending["voice"])):
                self.pending, pending = pending, None   # someone else spoke: kept for them
            if pending and pending["kind"] == "forget" and label == pending["name"]:
                if _YES.match(said):
                    self._listener.speakers.voices.forget(pending["name"])
                    self._log(f"voices: {pending['name']} forgotten, asked by voice")
                    return say["forgotten"], None
                if _NO.match(said):
                    return say["not"], None
            if pending and pending["kind"] in ("name", "confirm") \
                    and self._same(vector, pending["voice"]):
                if pending["kind"] == "confirm":
                    if _YES.match(said):
                        return self._learn(pending, say), None
                    if _NO.match(said):
                        return self._no(pending, say), None
                else:
                    name = name_in(said, bare=True)
                    if name:
                        return self._named(pending, name, say, met=pending.get("asked")), None
                    if _NO.match(said):
                        return self._no(pending, say), None
                    self.pending = pending         # "why do you ask?": still open
            if _FORGET_VOICE.search(said):
                if label in self._listener.speakers.voices.prints:
                    self.pending = {"kind": "forget", "name": label, "at": self._clock()}
                    return say["forget?"].format(name=label), None
                return say["nothing"], None
            if _LEARN.search(said):
                if label in self._listener.speakers.voices.prints:
                    return say["known"].format(name=label), None
                found = self._listener.newcomers.gathered(vector)
                if not Newcomers.ready(found):
                    heard = found[1] if found else 0.0
                    self._log(f"voices: asked to learn a voice — only {heard:.0f} s heard")
                    return say["short"].format(seconds=heard, need=LEARN_S), None
                pending = {"voice": found[0], "seconds": found[1], "at": self._clock()}
                name = name_in(said)
                if name:
                    return self._named(pending, name, say), None
                self.pending = {**pending, "kind": "name"}
                return say["name?"], None
            if label == "unknown" and (name := name_in(said, introduced=True)):
                found = self._listener.newcomers.gathered(vector)
                if Newcomers.ready(found) and not any(float(found[0] @ v) >= SAME
                                                      for v in self.declined):
                    self._log(f"voices: a new voice, {found[1]:.0f} s over {found[2]} turn(s)"
                              f" — said its name, {name}")
                    self.to_ask = None
                    pending = {"voice": found[0], "seconds": found[1], "at": self._clock()}
                    return self._named(pending, name, say, met=True), None
            if self._ask_new and label == "unknown":
                found = self._listener.newcomers.gathered(vector)
                if Newcomers.ready(found) and not any(float(found[0] @ v) >= SAME
                                                      for v in self.asked):
                    self.asked.append(found[0])
                    self.to_ask = {"voice": found[0], "seconds": found[1], "lang": lang,
                                   "at": self._clock(), "armed": True}
                    self._log(f"voices: a new voice, {found[1]:.0f} s over {found[2]} turn(s)"
                              f" — its name to be asked, once, after this answer")
            return None, None

        def _named(self, pending: dict, name: str, say: dict, met: bool = False) -> str:
            """The name given: read back for a yes — unless it is someone else's."""
            known = self._listener.speakers.voices.prints.get(name)
            if known is not None and float(known.vector @ pending["voice"]) < CLUSTER_CLOSE:
                self.pending = {**pending, "kind": "name", "at": self._clock()}
                self._log(f"voices: {name!r} is someone else's name — another asked")
                return say["taken"].format(name=name)
            self.pending = {**pending, "kind": "confirm", "name": name, "at": self._clock()}
            return say["met" if met else "confirm"].format(name=name)

        def _learn(self, pending: dict, say: dict) -> str:
            name, voices_ = pending["name"], self._listener.speakers.voices
            voices_.save(name, pending["voice"], pending["seconds"], add=name in voices_.prints)
            self._listener.newcomers.take(pending["voice"])
            self._listener.speakers.named(name)
            self._log(f"voices: {name} learnt from {pending['seconds']:.0f} s of talk")
            return say["done"].format(name=name)
except ModuleNotFoundError:  # pragma: no cover
    VoiceListener = VoiceInjector = VoiceLearner = None  # type: ignore[assignment,misc]


# ------------------------------------------------------------------- the CLI ----

PASSAGES = {
    "en": [
        "The north wind and the sun were disputing which was the stronger, when a traveller "
        "came along wrapped in a warm cloak. They agreed that the one who first succeeded in "
        "making the traveller take his cloak off should be considered stronger than the other.",
        "Mowca, what's the weather like in Cork tomorrow? And remind me, what did I ask you "
        "this morning about the bus to the city? Count to twenty, then show me the colour coral.",
        "When the sunlight strikes raindrops in the air, they act as a prism and form a "
        "rainbow. The rainbow is a division of white light into many beautiful colours.",
    ],
    "pl": [
        "Spierali się raz Wiatr Północny ze Słońcem, który z nich jest silniejszy, gdy "
        "zobaczyli wędrowca, który szedł otulony ciepłym płaszczem.",
        "Mowca, jaka jutro będzie pogoda w Cork? I przypomnij mi, o co pytałem dziś rano? "
        "Policz do dwudziestu, a potem pokaż mi kolor koralowy.",
        "Gdy promienie słońca padają na krople deszczu, każda z nich działa jak pryzmat i "
        "na niebie pojawia się tęcza w wielu pięknych kolorach.",
    ],
}


def speech_only(samples: np.ndarray, rate: int = RATE) -> np.ndarray:
    """Drop the pauses (30 ms frames well below the recording's loud ones)."""
    n = int(0.03 * rate)
    frames = [samples[i:i + n] for i in range(0, len(samples) - n + 1, n)]
    if not frames:
        return samples
    rms = np.array([math.sqrt(float(np.mean(f * f))) for f in frames])
    floor = max(float(np.percentile(rms, 20)) * 3, float(np.percentile(rms, 90)) * 0.1, 0.005)
    kept = [f for f, r in zip(frames, rms, strict=True) if r >= floor]
    return np.concatenate(kept) if kept else samples[:0]


def record(seconds: float, device: int | None = None) -> np.ndarray:
    """From the default capture device — through ~/.asoundrc, the XVF3800's channel 0, the
    same audio the voice loop hears."""
    import pyaudio

    pa = pyaudio.PyAudio()
    try:
        stream = pa.open(format=pyaudio.paInt16, channels=1, rate=RATE, input=True,
                         input_device_index=device, frames_per_buffer=1600)
        data = b"".join(stream.read(1600, exception_on_overflow=False)
                        for _ in range(int(seconds * RATE / 1600)))
        stream.stop_stream()
        stream.close()
    finally:
        pa.terminate()
    return pcm_to_float(data)


def read_wav(path: str) -> tuple[np.ndarray, int]:
    import soundfile

    samples, rate = soundfile.read(path, dtype="float32")
    if samples.ndim > 1:
        samples = samples[:, 0]
    return samples, rate


def main(argv: list[str] | None = None) -> None:
    import argparse
    import tomllib

    p = argparse.ArgumentParser(
        prog="python -m mowca.voices",
        description="Enrol, list, test and forget the voices Mowca knows. Stop the voice "
                    "loop first: the microphone is not shared.")
    p.add_argument("command", choices=["enroll", "list", "forget", "test"])
    p.add_argument("name", nargs="?")
    p.add_argument("-c", "--config", default="config.toml")
    p.add_argument("--language", default="en", choices=sorted(PASSAGES),
                   help="the passages to read aloud (enrol in each language you speak)")
    p.add_argument("--add", action="store_true",
                   help="add to the existing voiceprint (another language or room)")
    p.add_argument("--from", dest="files", nargs="+", metavar="WAV",
                   help="use recordings instead of the microphone")
    p.add_argument("--seconds", type=float, default=12.0, help="per passage / test")
    p.add_argument("--input-device", type=int, default=None)
    args = p.parse_args(argv)

    try:
        cfg = tomllib.loads(Path(args.config).read_text()).get("voices", {})
    except (OSError, tomllib.TOMLDecodeError):
        cfg = {}
    model = cfg.get("model", "~/.mowca/models/nemo_en_titanet_small.onnx")
    voices = Voices(model_name(model), cfg.get("threshold", 0.5))

    if args.command == "list":
        if not voices.prints:
            print(f"nobody enrolled ({voices.directory})")
        for vp in voices.prints.values():
            others = [f"{n} {s:.2f}" for n, s in voices.scores(vp.vector) if n != vp.name]
            print(f"{vp.name}: {vp.seconds:.0f} s of speech"
                  + (f", threshold {vp.threshold}" if vp.threshold else "")
                  + (f"; similarity to {', '.join(others)}" if others else ""))
        return
    if args.command == "forget":
        if not args.name:
            p.error("forget whom?")
        print(f"forgot {args.name}" if voices.forget(args.name) else f"{args.name}: not enrolled")
        return

    embedder = Embedder(model)
    if not args.files:                  # record what the voice loop hears (mowca/board.py)
        from mowca import board

        try:
            audio = tomllib.loads(Path(args.config).read_text()).get("audio", {})
        except (OSError, tomllib.TOMLDecodeError):
            audio = {}
        print(board.apply(audio.get("board_output", "asr"), audio.get("board_dtsensitive", 13)))
    if args.command == "enroll":
        if not args.name:
            p.error("enroll whom? python -m mowca.voices enroll Alex")
        takes = []
        if args.files:
            takes = [read_wav(f) for f in args.files]
        else:
            for i, passage in enumerate(PASSAGES[args.language], 1):
                input(f"\n{i}/3 — press Enter, then read aloud at your usual distance:\n\n"
                      f"    {passage}\n")
                print(f"    listening for {args.seconds:.0f} s…")
                takes.append((record(args.seconds, args.input_device), RATE))
        parts, prints = [], []
        for samples, rate in takes:
            speech = speech_only(samples, rate)
            take = embedder.embed_all(speech, rate)
            if take:
                parts += take
                prints.append(combine(take))
        seconds = sum(s for _, s in parts)
        if seconds < 10:
            raise SystemExit(f"only {seconds:.1f} s of speech heard — try again, closer or "
                             f"louder (the voice loop must be stopped)")
        vector = combine(parts)
        spread = [float(vector @ v) for v in prints]
        vp = voices.save(args.name, vector, seconds, add=args.add)
        print(f"\n{vp.name}: {seconds:.0f} s of speech"
              + (f" added ({vp.seconds:.0f} s in all)" if args.add else "")
              + f"; each take vs the whole: {', '.join(f'{s:.2f}' for s in spread)}")
        if min(spread) < voices.threshold + 0.1:
            print("  one take differs from the others — noise, or a different voice? "
                  "Consider enrolling again.")
        for n, s in voices.scores(vp.vector):
            if n != vp.name:
                print(f"  similarity to {n}: {s:.2f}"
                      + ("  ← close: these two may be confused" if s > voices.threshold else ""))
        return
    # test
    if args.files:
        takes = [(f, *read_wav(f)) for f in args.files]
    else:
        input(f"Press Enter, then say anything for {args.seconds:.0f} s…")
        takes = [("microphone", record(args.seconds, args.input_device), RATE)]
    for label, samples, rate in takes:
        speech = speech_only(samples, rate)
        vector = combine(embedder.embed_all(speech, rate))
        if vector is None:
            print(f"{label}: no speech heard")
            continue
        name, ranked = voices.identify(vector)
        print(f"{label}: {name or 'unknown'} — "
              + (", ".join(f"{n} {s:.2f}" for n, s in ranked) or "nobody enrolled")
              + f" ({len(speech) / rate:.1f} s of speech; threshold {voices.threshold})")


if __name__ == "__main__":
    main()
