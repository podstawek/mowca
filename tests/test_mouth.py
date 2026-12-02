"""The face's mouth (mowca/mouth.py) and where the screen shows it (panel.Painter)."""

from __future__ import annotations

import json
import random
import time

from mowca import mouth, panel


class Board:
    turn = None

    def tick(self):
        pass

    def strip(self):
        return [None] * 64


def test_every_mouth_is_inside_the_screen_and_symmetric_where_it_should_be():
    for e in mouth.EXPRESSIONS:
        p = mouth.pixels(e)
        assert p and all(0 <= x < 64 and 0 <= y < panel.SCREEN[1] for x, y in p)
        if e != "cunning":                     # the smirk is the lopsided one
            assert {(mouth.LEFT + mouth.RIGHT - x, y) for x, y in p} == set(p), e
    def corner_y(e):                           # the left corner's lowest pixel
        return max(y for x, y in mouth.pixels(e) if x == mouth.LEFT)

    def middle_y(e):
        return max(y for x, y in mouth.pixels(e) if x == 31)

    assert corner_y("grin") < middle_y("grin")     # corners up
    assert corner_y("sad") > middle_y("sad")       # corners down
    assert mouth.TEETH in mouth.pixels("angry").values()


def test_the_mood_holds_then_a_random_one():
    face = mouth.Face(random.Random(1))
    face.set_mood("sad", 0.0)
    assert face.expression(1.0) == "sad"
    assert face.expression(mouth.MOOD_S) == "sad"
    assert face.expression(mouth.MOOD_S + 1) in mouth.EXPRESSIONS
    face.set_mood("nonsense", 200.0)               # none of them: at random
    assert face.expression(201.0) in mouth.EXPRESSIONS


def test_with_no_mood_it_changes_now_and_then():
    face = mouth.Face(random.Random(3))
    seen = {face.expression(float(t)) for t in range(0, 600)}
    assert len(seen) > 1


def test_the_mouth_fills_the_empty_screen_but_not_an_answer():
    clock = [100.0]
    p = panel.Painter(Board(), clock=lambda: clock[0])
    assert not any(True for _ in p.paint().lit())  # no face: dark, as before
    p.set_mouth(mouth.Face(random.Random(0)))
    p.show_mood("grin")
    assert dict(((x, y), rgb) for x, y, rgb in p.paint().lit()) == mouth.pixels("grin")
    p.show_answer("20:52")
    lit = {(x, y) for x, y, _ in p.paint().lit()}
    assert lit and lit != set(mouth.pixels("grin"))


def test_the_mouth_never_holds_off_the_screensaver_and_peeks_over_it():
    clock = [0.0]
    p = panel.Painter(Board(), clock=lambda: clock[0], wall=time.localtime)
    p.set_saver(lambda: (None, None), 60.0)
    p.set_mouth(mouth.Face(random.Random(0)))
    p.show_mood("cunning")
    smirk = mouth.pixels("cunning")
    clock[0] = 30.0
    assert {(x, y) for x, y, _ in p.paint().lit()} == set(smirk)
    clock[0] = 61.0                                # the saver: on time, mouth or not
    first = {(x, y) for x, y, _ in p.paint().lit()}
    assert first != set(smirk)
    shown = []
    for t in range(62, 62 + 2 * int(mouth.PEEK_EVERY_S[1]) + 20):
        clock[0] = float(t)
        lit = {(x, y) for x, y, _ in p.paint().lit()}
        shown.append(any(lit == set(mouth.pixels(e)) for e in mouth.EXPRESSIONS))
    assert any(shown) and not all(shown)
    assert sum(shown) <= 2 * (mouth.PEEK_S + 1)    # a moment, not a takeover


def test_the_mood_is_read_from_the_llm_reply(monkeypatch):
    replies = iter(["<think>hm</think>Sad", "none", "I'd say grin."])

    class Response:
        def __init__(self, text):
            self.text = text

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": self.text}}]}).encode()

    sent = []

    def fake_urlopen(request, timeout):
        sent.append(json.loads(request.data))
        return Response(next(replies))

    monkeypatch.setattr(mouth.urllib.request, "urlopen", fake_urlopen)
    assert mouth.mood("http://x/v1", "m", "My cat died.", "[sigh] I'm sorry.") == "sad"
    assert "[sigh]" in sent[0]["messages"][1]["content"]
    assert mouth.mood("http://x/v1", "m", "What time is it?", "Ten past six.") is None
    assert mouth.mood("http://x/v1", "m", "Hi!", "Hello!") == "grin"
