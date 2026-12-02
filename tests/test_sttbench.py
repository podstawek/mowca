"""Choosing a recogniser for Polish (mowca/sttbench.py)."""

import asyncio
from types import SimpleNamespace

from mowca import sttbench


def test_word_errors_and_numbers_left_out():
    assert sttbench.errors(["a", "b", "c"], ["a", "x", "c", "d"]) == 2
    said = "Dzień Babci wypada w czwartek, dwudziestego pierwszego stycznia."
    heard = "Dzień Babci wypada w czwartek, 21 stycznia."
    assert sttbench.wer([(said, heard)]) == 2 / 8
    assert sttbench.wer([(said, heard)], numbers=False) == 0.0
    assert sttbench.wer([("Jedenastu tepa.", "Jedenastu tepa.")]) == 0.0
    assert sttbench.wer([("dziękuję", "dziekuje")]) == 1.0      # the letters count


def test_recorded_as_heard_and_prepared_for_correcting(tmp_path):
    async def transcribe(audio):
        return SimpleNamespace(text=" Jaki joj  ovać. ")

    stt = SimpleNamespace(_transcribe=transcribe)
    sttbench.record(stt, tmp_path, "turbo", log=lambda m: None)
    got = asyncio.run(stt._transcribe(b"RIFF....WAVE"))
    assert got.text.strip() == "Jaki joj  ovać."               # passed on unchanged
    [wav] = list(tmp_path.glob("*.wav"))
    assert wav.read_bytes() == b"RIFF....WAVE"
    assert (tmp_path / "heard.tsv").read_text() == f"{wav.name}\tJaki joj ovać.\tturbo\n"
    assert sttbench.main(["prepare", str(tmp_path)]) == 0
    assert sttbench.read_tsv(tmp_path / "truth.tsv") == [(wav.name, "Jaki joj ovać.")]
    assert sttbench.main(["prepare", str(tmp_path)]) == 1        # never overwritten


def test_every_candidate_scored(tmp_path, monkeypatch):
    (tmp_path / "a.wav").write_bytes(b"a")
    (tmp_path / "b.wav").write_bytes(b"b")
    (tmp_path / "truth.tsv").write_text("# comment\na.wav\tJak używać jojo\n"
                                        "b.wav\tKtóra godzina\nc.wav\t\n")
    heard = {("good", b"a"): "Jak używać jojo", ("good", b"b"): "Która godzina",
             ("bad", b"a"): "Jaki joj ovać", ("bad", b"b"): "Która godzina"}

    def transcribe(url, model, wav, language="pl", prompt="", timeout=120):
        if model == "down":
            raise OSError("refused")
        return heard[(model, wav)], 0.1

    monkeypatch.setattr(sttbench, "transcribe", transcribe)
    out = sttbench.run(tmp_path, [("good", "u", "good"), ("bad", "u", "bad"),
                                  ("down", "u", "down")])
    assert "2 recording(s), 5 words" in out
    assert "good                       0.0%" in out
    assert "bad                       60.0%" in out
    assert "down                     failed" in out
    assert "said:  Jak używać jojo\n    heard: Jaki joj ovać" in out
