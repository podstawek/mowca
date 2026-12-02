"""Polish said in Polish: Mowca's English, translated just before it is spoken.

The fast LLM's own Polish was poor — "Która godzina?" with the exact time in its note came
out "Czterdzieści siedem. Dzisiaj, w południe." — while its English, its
rules and its tools are good. So under `--language pl` ([translate] languages) it keeps
thinking and answering in English (speech.reply_instruction), and each sentence is turned
into Polish by Bielik 11B v3 (SpeakLeash's Polish model, MLX on macbox,
deploy/bielik/) on its way to the voice — a TTS text transformer, last after the sounds
are taken out. The conversation keeps the English: the LLM reads its own replies as it
wrote them, and drifts into nothing.

- **Cost:** ~0.6 s a sentence (0.13 s to the first word, from the Pi). The
  first sentence waits for it; the next is translated while one is heard.
- **Already Polish** (a rule's own Polish: "Dobrze, nie."), Japanese and Irish lead-ins'
  words and anything with no letters pass as they are.
- **Bielik down or slow** (`timeout_s`): the English is said, and the log says so — never
  silence.
- **Remembered:** the same sentence twice ("Okay.") is translated once.
- Try it: `python -m mowca.translate "Still no coffee, though."`.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.request
from collections import OrderedDict
from collections.abc import Callable

TIMEOUT_S = 4.0
CACHE = 256
LOG_EVERY_S = 60.0           # a failure is logged at most this often

# Fixed for the server's prompt cache: the same prefix every call, ~0.3 s saved.
# The examples mend what the first tries got wrong: "Music on" said as an order ("Włącz
# muzykę"), "w Cork" undeclined, a range read "10-12", quotes around the answer, and the
# Irish rule's lead-in "In Irish, thank you is:" answered in made-up Irish.
PROMPTS = {
    "pl": (
        "Tłumaczysz na polski to, co mówi Mowca: złośliwe, zrzędliwe pudełko z głosem, które "
        "stoi na półce w domu Aleksa w Cork w Irlandii i wiecznie brakuje mu kawy. Każde zdanie "
        "przełóż na naturalny, mówiony polski, tak jak powiedziałby je Polak: ten sam sens, ten "
        "sam ton i sarkazm, nic nie dodawaj i nic nie pomijaj. Twierdzenie zostaje "
        "twierdzeniem, a nie poleceniem. Imiona i nazwy miejsc zostaw, ale odmieniaj je po "
        "polsku (w Dublinie, do Galway). Godziny, daty i liczby pisz słowami, tak jak się je "
        "wymawia, a przedziały jako od ... do .... Słowa w innym języku (irlandzkim, "
        "japońskim) zostaw, jak są. Nazwy domowych maszyn zostaw (np. Spark). "
        "Bez cudzysłowów, bez komentarzy, bez opisów — samo "
        "tłumaczenie.\n\nPrzykłady:\n"
        "Music on — as soon as we're done talking. → Muzyka włączona — jak tylko skończymy "
        "rozmawiać.\n"
        "About time. → No, najwyższy czas.\n"
        "The temperature will reach 10 to 12 degrees. → Temperatura wyniesie od dziesięciu do "
        "dwunastu stopni.\n"
        "It's raining in Cork again. → W Corku znowu pada.\n"
        "In Irish, thank you is: → Po irlandzku „thank you” to:\n"
        "In Japanese, coffee is: → Po japońsku „coffee” to:\n"
        "It's pronounced: → Wymawia się to tak:\n"
        "The Spark is still thinking it through. → Spark wciąż to przemyśliwuje."),
}

_LETTERS = re.compile(r"[^\W\d_]", re.UNICODE)
_PAIRS = re.compile(r"\[\[.*?\]\]")
# already Polish: its letters, or its everyday words with no English ones
_POLISH = {
    "pl": re.compile(r"[ąćęłńóśźż]|\b(?:jest|nie|się|tak|dobrze|proszę|dzień|czy|już|"
                     r"jeszcze|teraz|tylko|bardzo|może|wiem|mam|masz|to|że|co|jak)\b", re.I),
}
# ("i", "a", "to", "on", "my" are Polish words too: not signs of English)
_ENGLISH = re.compile(r"\b(?:the|is|are|was|you|it's|i'm|and|of|what|that|this|with|for|"
                      r"not|have|but|it|in|your)\b", re.I)


def needs(text: str, language: str) -> bool:
    """Is there English here to translate? Not for no letters, nor what is already in
    the language."""
    if not _LETTERS.search(text):
        return False
    polish = _POLISH.get(language)
    return not (polish and polish.search(text) and not _ENGLISH.search(text))


def clean(reply: str, source: str) -> str:
    """The model's answer, as the voice should get it: one paragraph, no quotes, no
    "Tłumaczenie:"; "" when there is nothing usable."""
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
    text = re.split(r"\n\s*\n", text)[0].strip()
    text = re.sub(r"^(?:tłumaczenie|translation)\s*:\s*", "", text, flags=re.I)
    text = text.strip().strip("\"'“”„«»`").strip()
    if source.rstrip().endswith(":") and ":" in text:   # a lead-in: what follows is the
        text = text[:text.index(":") + 1]               # rule's (a stop at ":" let it put
        #                                                 the answer before it, "to féachaint")
    if not _LETTERS.search(text) or len(text) > 3 * len(source) + 60:   # made-up Irish
        return ""                                 # a lecture, not a translation
    return text


class Translator:
    """An OpenAI-compatible chat endpoint (mlx_lm.server on macbox) as a translator,
    and a TTS text transformer: `await translator(text, aggregation_type)`."""

    def __init__(self, base_url: str, model: str, language: str = "pl",
                 timeout_s: float = TIMEOUT_S, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.base_url, self.model, self.language = base_url.rstrip("/"), model, language
        self.timeout_s, self._log, self._clock = timeout_s, log, clock
        self._prompt = PROMPTS[language]
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._failed_at = -1e9

    def _post(self, text: str) -> str:
        body = {"model": self.model, "temperature": 0, "max_tokens": max(60, 3 * len(text)),
                "messages": [{"role": "system", "content": self._prompt},
                             {"role": "user", "content": text}]}
        request = urllib.request.Request(self.url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
            return json.load(response)["choices"][0]["message"].get("content") or ""

    async def translate(self, text: str) -> str:
        """The text in the language; the text as it was when there is nothing to do, or
        the translator fails."""
        source = _PAIRS.sub("", text).strip()
        if not needs(source, self.language):
            return text
        space = " " if text.endswith(" ") else ""   # between sentences, as it came
        if source in self._cache:
            self._cache.move_to_end(source)
            return self._cache[source] + space
        started = time.perf_counter()
        try:
            got = clean(await asyncio.wait_for(asyncio.to_thread(self._post, source),
                                               self.timeout_s + 1), source)
        except Exception as exc:  # down or slow: the English is said, not nothing
            if self._clock() - self._failed_at >= LOG_EVERY_S:
                self._log(f"translate: failed, said in English — {exc!r}")
            self._failed_at = self._clock()
            return text
        if not got:
            self._log(f"translate: nothing usable for {source[:60]!r}; said in English")
            return text
        self._log(f"translate: {(time.perf_counter() - started) * 1000:.0f} ms — "
                  f"{source[:50]!r} -> {got[:50]!r}")
        self._cache[source] = got
        if len(self._cache) > CACHE:
            self._cache.popitem(last=False)
        return got + space

    async def __call__(self, text: str, aggregation_type=None) -> str:
        return await self.translate(text)

    def about(self) -> str:
        """For the startup log: the model, and the time of one sentence — warmed."""
        started = time.perf_counter()
        got = clean(self._post("Still no coffee, though."), "Still no coffee, though.")
        return (f"{self.model} at {self.base_url}, "
                f"{(time.perf_counter() - started) * 1000:.0f} ms a sentence ({got!r})")


def main(argv: list[str] | None = None) -> int:
    import argparse
    import tomllib
    from pathlib import Path

    p = argparse.ArgumentParser(prog="python -m mowca.translate",
                                description="Mowca's English said in Polish, as --language pl.")
    p.add_argument("text", nargs="+")
    p.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "config.toml"))
    args = p.parse_args(argv)
    with open(args.config, "rb") as f:
        cfg = tomllib.load(f).get("translate", {})
    t = Translator(cfg.get("base_url", "http://localhost:8006/v1"),
                   cfg.get("model", "speakleash/Bielik-11B-v3.0-Instruct-MLX-4bit"),
                   log=lambda m: None)
    for line in args.text:
        started = time.perf_counter()
        out = asyncio.run(t.translate(line))
        print(f"{(time.perf_counter() - started) * 1000:5.0f} ms  {line}\n        -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
