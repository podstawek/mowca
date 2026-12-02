"""Flags on the matrix (mowca/flags.py): pictures kept in the repo, from flag-icons —
no font draws a flag (🇮🇪 came out as two boxed letters)."""

from __future__ import annotations

from mowca import flags, glyphs

SCOTLAND = "\U0001F3F4\U000E0067\U000E0062\U000E0073\U000E0063\U000E0074\U000E007F"


def test_codes_and_emoji_both_ways():
    assert flags.code_of("🇮🇪") == "ie" and flags.code_of("🇵🇱") == "pl"
    assert flags.code_of(SCOTLAND) == "gb-sct"
    assert flags.emoji_of("ie") == "🇮🇪" and flags.emoji_of("gb-sct") == SCOTLAND
    assert flags.code_of("🐶") is None


def test_every_country_is_kept():
    assert len(list(flags.DATA.glob("*.png"))) >= 250
    assert (flags.DATA / "LICENSE").exists()                 # flag-icons, MIT
    for code in ("ie", "pl", "gb", "gb-sct", "gb-wls", "gb-eng", "gb-nir", "eu", "jp", "us"):
        assert flags.have(flags.emoji_of(code)), code


def test_a_flag_is_drawn_in_its_own_colours_centred():
    px = flags.pixels("🇮🇪")
    xs = {x for x, _, _ in px}
    assert min(xs) == 12 and max(xs) == 51                   # 40 wide, centred in 64
    colours = {rgb for _, _, rgb in px}
    assert any(g > r and g > b for r, g, b in colours)       # green
    assert any(r > g > b for r, g, b in colours)             # orange
    germany = flags.pixels("🇩🇪")
    assert len(germany) == 40 * 30 and flags.DARK in {rgb for *_, rgb in germany}  # black lit


def test_the_writer_draws_a_flag_and_says_so():
    drawn = []
    note = glyphs.Writer(lambda t, px, rgb=None: drawn.append((t, len(px[0])))).put(
        "🇮🇪", "the Irish flag")
    assert drawn == [("🇮🇪", 3)]                              # (x, y, colour) pixels
    assert "Showing on the screen now" in note and "Irish flag" in note
    for none in ("🇽🇽", "🇶🇿"):          # flag-icons' "unknown" placeholder; no such code
        assert "don't know how to draw" in glyphs.Writer(lambda *a: None).put(none, "Atlantis")


def test_the_panel_draws_each_pixel_in_its_colour():
    from mowca import panel

    class Board:
        turn = None

        def tick(self):
            pass

        def strip(self):
            return []

    p = panel.Painter(Board())
    p.show_text([(1, 2, (0, 155, 72)), (3, 4)], rgb=None)
    frame = p.paint()
    assert frame.get(1, 2) == (0, 155, 72)
