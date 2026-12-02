"""What the speaker was given, watched for cuts and jumps (mowca/playback.py)."""

import wave

import numpy as np

from mowca import playback

RATE = 48000


def chunks(x, size=1920):
    return [x[i:i + size].astype(np.int16).tobytes() for i in range(0, len(x), size)]


def tone(seconds, level=4000):
    t = np.arange(int(RATE * seconds)) / RATE
    x = level * np.sin(2 * np.pi * 220 * t)
    x[-480:] *= np.linspace(1, 0, 480)          # a word ends softly
    return x


AT = 12 * 1920                                  # a chunk's start, 0.48 s in


def watch(**kw):
    lines, warnings = [], []
    return playback.Watch(RATE, log=lines.append, warn=warnings.append, **kw), lines, warnings


def test_clean_speech_is_one_line_at_its_end():
    w, lines, warnings = watch()
    for c in chunks(np.r_[np.zeros(RATE // 10), tone(1.0), np.zeros(RATE)]):
        w.feed(c)
    assert warnings == [] and len(lines) == 1
    assert "clean" in lines[0] and "1.0 s played" in lines[0]


def test_a_chunk_of_silence_inside_a_word_is_a_cut():
    """The mixer's chunk over silence when the next speech was late."""
    w, _lines, warnings = watch()
    x = tone(1.0)
    x[AT - 120:AT] = 3000                       # the word was loud where it stopped
    x[AT:AT + 1920] = 0                         # 40 ms written as silence
    for c in chunks(np.r_[x, np.zeros(RATE)]):
        w.feed(c)
    assert len(warnings) == 1 and "1 glitch(es): cut at 0.48 s" in warnings[0]


def test_a_step_between_chunks_is_a_jump_and_a_pause_is_not():
    w, lines, warnings = watch()
    x = tone(1.0)
    x[AT:] += 6000                              # the next chunk starts elsewhere
    x[-480:] *= np.linspace(1, 0, 480)
    for c in chunks(np.r_[x, np.zeros(RATE)]):
        w.feed(c)
    assert "1 glitch(es): jump at 0.48 s" in warnings[0]
    w, lines, warnings = watch()
    quiet = np.r_[tone(0.4), np.zeros(RATE // 5), tone(0.4)]     # a pause between words
    quiet[int(0.4 * RATE) - 200:int(0.4 * RATE)] *= np.linspace(1, 0, 200)
    for c in chunks(np.r_[quiet, np.zeros(RATE)]):
        w.feed(c)
    assert warnings == [] and "clean" in lines[0]


def test_each_run_kept_as_played(tmp_path):
    w, lines, _ = watch(record=tmp_path)
    played = np.r_[tone(0.3), np.zeros(RATE)]
    for c in chunks(played):
        w.feed(c)
    (path,) = tmp_path.glob("out-*.wav")
    with wave.open(str(path)) as f:
        assert f.getframerate() == RATE
        kept = np.frombuffer(f.readframes(f.getnframes()), np.int16)
    assert np.array_equal(kept, played[:len(kept)].astype(np.int16)) and str(path) in lines[0]


def test_speech_cut_off_by_a_barge_in_is_no_glitch():
    """two replies talked over, each logged as a cut."""
    now = [100.0]
    w, lines, warnings = watch(clock=lambda: now[0])
    x = tone(1.0)
    x[AT - 120:AT] = 3000
    x[AT:] = 0                                  # stopped mid-word
    pieces = chunks(np.r_[x, np.zeros(RATE)])
    for i, c in enumerate(pieces):
        if i == AT // 1920:
            w.interrupted()                     # the person spoke over it
        w.feed(c)
    assert warnings == [] and "cut off by an interruption" in lines[0]
    now[0] += 5                                 # long after: a cut is a cut again
    for c in pieces:
        w.feed(c)
    assert len(warnings) == 1
