"""Pictures for the screen from images/ (mowca/images.py)."""

from __future__ import annotations

import asyncio

import pytest

from mowca import images, mouth
from mowca.panel import SCREEN

SKETCH = '''
title = "a cat"
words = ["cat"]
show_s = 10
art = """
.k.k.
kkkkk
k.k.k
"""
[colours]
k = "#ff8800"
'''


def test_the_mowca_picture_loads_fits_and_keeps_the_real_mouth_colour():
    [mowca] = [p for p in images.load_all(log=print) if p.name == "mowca"]
    assert len(mowca.rows) == SCREEN[1] and max(map(len, mowca.rows)) == 24
    assert mowca.colours["m"] == mouth.LIP
    pixels = mowca.pixels()
    assert all(0 <= x < SCREEN[0] and 0 <= y < SCREEN[1] for x, y, _ in pixels)
    assert max(x for x, _, rgb in pixels if rgb == mowca.colours["F"]) < 32   # picture left
    assert any(x > 32 for x, _, _ in pixels)                                    # caption right


@pytest.mark.parametrize(("said", "shown"), [
    ("What do you look like?", True), ("Describe yourself.", True),
    ("How big are you?", True), ("Tell me about your face", True),
    ("What does a cat look like?", False), ("How big is the moon?", False),
    ("What's the weather?", False),
])
def test_when_the_picture_of_mowca_comes_up(said, shown):
    pictures = images.load_all(log=print)
    assert (images.wanted(pictures, said) is not None) is shown


def test_a_small_sketch_is_scaled_up_and_centred(tmp_path):
    (tmp_path / "cat.toml").write_text(SKETCH)
    [cat] = images.load_all(tmp_path)
    pixels = cat.pixels()
    scale = min(SCREEN[0] // 5, SCREEN[1] // 3)            # 10: the most that fits
    assert len(pixels) == 10 * scale * scale                # ten k's, each scale x scale
    xs = [x for x, _, _ in pixels]
    assert (min(xs) + max(xs)) // 2 in (31, 32)             # centred, no caption


def test_a_picture_that_does_not_load_is_left_out_and_said_why(tmp_path):
    (tmp_path / "bad.toml").write_text(SKETCH.replace('k = "#ff8800"', ""))
    (tmp_path / "huge.toml").write_text(SKETCH.replace(".k.k.", "k" * 70))
    said = []
    assert images.load_all(tmp_path, log=said.append) == []
    assert any("no colour for 'k'" in m for m in said)
    assert any("larger than the screen" in m for m in said)


def test_the_rule_shows_it_and_tells_mowca():
    shown = []
    pictures = images.load_all(log=print)
    rule = images.PictureInjector(pictures, lambda what, px: shown.append((what, px)))
    note = asyncio.run(rule.note("[17:40] What do you look like?", []))
    assert note.startswith(images.MARKS[0]) and "Alex's own sketch" in note
    [(what, still)] = shown
    assert what == "a picture of Mowca" and still.total_s == 25
    assert still.at(3.0) == still.at(0.0) and len(still.at(0.0)) > 300
    assert asyncio.run(rule.note("[17:41] What's the weather?", [])) is None
