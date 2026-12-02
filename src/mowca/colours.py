"""Colours on the LED matrix: "show me coral" -> a disc of that colour and its code.

Asked to show a colour, Mowca draws a filled disc of it on the matrix with its HTML
code underneath ("#FF7F50"), and says the name and the code. What it knows:

- the 148 HTML/CSS colour names, with their variants ("light sea green", "dark
  goldenrod", "medium violet red"; spaces optional, "grey" or "gray");
- common names HTML lacks ("burgundy", "mustard", "mint", "navy blue", "rust"…);
- light / dark / pale / deep / bright in front of any colour it knows, worked out
  when HTML has no such name ("dark coral", "pale turquoise" is HTML's own);
- a code said or typed: "#FF8800", "hex ff 88 00", "F F 8 8 0 0";
- red, green and blue numbers: "red 255 green 100 blue 0";
- "a random colour", and "a mix of red and yellow" (half and half);
- Polish names in their forms ("czerwony", "czerwień", "granatowy", "bordo"…).

Black is every LED off, so it is shown as an outline. The disc stays until the next
question or for SHOW_S.
"""

from __future__ import annotations

import itertools
import random
import re
from dataclasses import dataclass

SHOW_S = 30.0

# the 148 HTML/CSS named colours (CSS Color Module Level 4)
CSS = {
    "aliceblue": "F0F8FF", "antiquewhite": "FAEBD7", "aqua": "00FFFF",
    "aquamarine": "7FFFD4", "azure": "F0FFFF", "beige": "F5F5DC", "bisque": "FFE4C4",
    "black": "000000", "blanchedalmond": "FFEBCD", "blue": "0000FF",
    "blueviolet": "8A2BE2", "brown": "A52A2A", "burlywood": "DEB887",
    "cadetblue": "5F9EA0", "chartreuse": "7FFF00", "chocolate": "D2691E",
    "coral": "FF7F50", "cornflowerblue": "6495ED", "cornsilk": "FFF8DC",
    "crimson": "DC143C", "cyan": "00FFFF", "darkblue": "00008B", "darkcyan": "008B8B",
    "darkgoldenrod": "B8860B", "darkgray": "A9A9A9", "darkgreen": "006400",
    "darkgrey": "A9A9A9", "darkkhaki": "BDB76B", "darkmagenta": "8B008B",
    "darkolivegreen": "556B2F", "darkorange": "FF8C00", "darkorchid": "9932CC",
    "darkred": "8B0000", "darksalmon": "E9967A", "darkseagreen": "8FBC8F",
    "darkslateblue": "483D8B", "darkslategray": "2F4F4F", "darkslategrey": "2F4F4F",
    "darkturquoise": "00CED1", "darkviolet": "9400D3", "deeppink": "FF1493",
    "deepskyblue": "00BFFF", "dimgray": "696969", "dimgrey": "696969",
    "dodgerblue": "1E90FF", "firebrick": "B22222", "floralwhite": "FFFAF0",
    "forestgreen": "228B22", "fuchsia": "FF00FF", "gainsboro": "DCDCDC",
    "ghostwhite": "F8F8FF", "gold": "FFD700", "goldenrod": "DAA520", "gray": "808080",
    "green": "008000", "greenyellow": "ADFF2F", "grey": "808080", "honeydew": "F0FFF0",
    "hotpink": "FF69B4", "indianred": "CD5C5C", "indigo": "4B0082", "ivory": "FFFFF0",
    "khaki": "F0E68C", "lavender": "E6E6FA", "lavenderblush": "FFF0F5",
    "lawngreen": "7CFC00", "lemonchiffon": "FFFACD", "lightblue": "ADD8E6",
    "lightcoral": "F08080", "lightcyan": "E0FFFF", "lightgoldenrodyellow": "FAFAD2",
    "lightgray": "D3D3D3", "lightgreen": "90EE90", "lightgrey": "D3D3D3",
    "lightpink": "FFB6C1", "lightsalmon": "FFA07A", "lightseagreen": "20B2AA",
    "lightskyblue": "87CEFA", "lightslategray": "778899", "lightslategrey": "778899",
    "lightsteelblue": "B0C4DE", "lightyellow": "FFFFE0", "lime": "00FF00",
    "limegreen": "32CD32", "linen": "FAF0E6", "magenta": "FF00FF", "maroon": "800000",
    "mediumaquamarine": "66CDAA", "mediumblue": "0000CD", "mediumorchid": "BA55D3",
    "mediumpurple": "9370DB", "mediumseagreen": "3CB371", "mediumslateblue": "7B68EE",
    "mediumspringgreen": "00FA9A", "mediumturquoise": "48D1CC",
    "mediumvioletred": "C71585", "midnightblue": "191970", "mintcream": "F5FFFA",
    "mistyrose": "FFE4E1", "moccasin": "FFE4B5", "navajowhite": "FFDEAD",
    "navy": "000080", "oldlace": "FDF5E6", "olive": "808000", "olivedrab": "6B8E23",
    "orange": "FFA500", "orangered": "FF4500", "orchid": "DA70D6",
    "palegoldenrod": "EEE8AA", "palegreen": "98FB98", "paleturquoise": "AFEEEE",
    "palevioletred": "DB7093", "papayawhip": "FFEFD5", "peachpuff": "FFDAB9",
    "peru": "CD853F", "pink": "FFC0CB", "plum": "DDA0DD", "powderblue": "B0E0E6",
    "purple": "800080", "rebeccapurple": "663399", "red": "FF0000",
    "rosybrown": "BC8F8F", "royalblue": "4169E1", "saddlebrown": "8B4513",
    "salmon": "FA8072", "sandybrown": "F4A460", "seagreen": "2E8B57",
    "seashell": "FFF5EE", "sienna": "A0522D", "silver": "C0C0C0", "skyblue": "87CEEB",
    "slateblue": "6A5ACD", "slategray": "708090", "slategrey": "708090", "snow": "FFFAFA",
    "springgreen": "00FF7F", "steelblue": "4682B4", "tan": "D2B48C", "teal": "008080",
    "thistle": "D8BFD8", "tomato": "FF6347", "turquoise": "40E0D0", "violet": "EE82EE",
    "wheat": "F5DEB3", "white": "FFFFFF", "whitesmoke": "F5F5F5", "yellow": "FFFF00",
    "yellowgreen": "9ACD32",
}
# names people use that HTML has not got
EXTRA = {
    "burgundy": "800020", "mustard": "FFDB58", "mint": "98FF98", "mintgreen": "98FF98",
    "navyblue": "000080", "babyblue": "89CFF0", "rust": "B7410E", "terracotta": "E2725B",
    "charcoal": "36454F", "emerald": "50C878", "emeraldgreen": "50C878", "ruby": "E0115F",
    "sapphire": "0F52BA", "amber": "FFBF00", "mauve": "E0B0FF", "taupe": "483C32",
    "ochre": "CC7722", "scarlet": "FF2400", "cerulean": "007BA7", "periwinkle": "CCCCFF",
    "lilac": "C8A2C8", "peach": "FFE5B4", "cream": "FFFDD0", "apricot": "FBCEB1",
    "bronze": "CD7F32", "copper": "B87333", "jade": "00A86B", "kellygreen": "4CBB17",
    "irishgreen": "009A49", "bottlegreen": "006A4E", "pistachio": "93C572",
    "sage": "BCB88A", "sagegreen": "9CAF88", "aubergine": "472C4C", "eggplant": "614051",
    "plumpurple": "8E4585", "magentapink": "CC338B", "neonpink": "FF6EC7",
    "neongreen": "39FF14", "neonyellow": "DFFF00", "neonorange": "FF5F1F",
    "cherry": "DE3163", "cherryred": "DE3163", "wine": "722F37",
    "winered": "722F37", "raspberry": "E30B5C", "strawberry": "FC5A8D",
    "lemon": "FFF700", "lemonyellow": "FFF44F", "canary": "FFFF99",
    "canaryyellow": "FFEF00", "sunflower": "FFDA03", "tangerine": "F28500",
    "pumpkin": "FF7518", "brick": "CB4154", "brickred": "CB4154", "sand": "C2B280",
    "caramel": "C68E17", "mahogany": "C04000", "coffee": "6F4E37", "mocha": "967969",
    "slate": "708090", "ice": "D6FFFA", "iceblue": "99FFFF",
    "cobalt": "0047AB", "cobaltblue": "0047AB", "electricblue": "7DF9FF",
    "ultramarine": "3F00FF", "petrol": "005F6A", "petrolblue": "005F6A",
    "seafoam": "93E9BE", "seafoamgreen": "93E9BE", "avocado": "568203",
    "army": "4B5320", "armygreen": "4B5320", "khakigreen": "8A865D",
    "rosegold": "B76E79", "rose": "FF007F", "blush": "DE5D83", "bubblegum": "FFC1CC",
    "salmonpink": "FF91A4", "violetblue": "324AB2", "grape": "6F2DA8",
    "amethyst": "9966CC", "orangeyellow": "FFAE42", "yelloworange": "FFAE42",
    "redorange": "FF5349", "bluegreen": "0D98BA", "greenblue": "1164B4",
    "purpleblue": "5D3FD3", "pinkpurple": "C154C1", "offwhite": "FAF9F6",
    "pearl": "EAE0C8", "ivorywhite": "FFFFF0", "jetblack": "0A0A0A",
    "gunmetal": "2A3439", "steel": "71797E", "goldyellow": "FFD700",
}
# Polish, by the stem of every form: czerwony, czerwona, czerwone, czerwień, czerwieni…
POLISH = [
    ("czerw", "FF0000", "czerwony (red)"),
    ("zielon", "008000", "zielony (green)"),
    ("zieleń", "008000", "zielony (green)"),
    ("niebiesk", "0000FF", "niebieski (blue)"),
    ("żółt", "FFFF00", "żółty (yellow)"),
    ("pomarańcz", "FFA500", "pomarańczowy (orange)"),
    ("fiolet", "8000FF", "fioletowy (violet)"),
    ("różow", "FFC0CB", "różowy (pink)"),
    ("brąz", "A52A2A", "brązowy (brown)"),
    ("czarn", "000000", "czarny (black)"),
    ("czerń", "000000", "czarny (black)"),
    ("biał", "FFFFFF", "biały (white)"),
    ("biel", "FFFFFF", "biały (white)"),
    ("szar", "808080", "szary (grey)"),
    ("szaroś", "808080", "szary (grey)"),
    ("błękit", "87CEEB", "błękitny (sky blue)"),
    ("granat", "000080", "granatowy (navy)"),
    ("turkus", "40E0D0", "turkusowy (turquoise)"),
    ("złot", "FFD700", "złoty (gold)"),
    ("srebr", "C0C0C0", "srebrny (silver)"),
    ("beż", "F5F5DC", "beżowy (beige)"),
    ("bord", "800020", "bordowy (burgundy)"),
    ("oliwk", "808000", "oliwkowy (olive)"),
    ("limonk", "32CD32", "limonkowy (lime green)"),
    ("purpur", "800080", "purpurowy (purple)"),
    ("karmin", "960018", "karminowy (carmine)"),
    ("łosoś", "FA8072", "łososiowy (salmon)"),
    ("lawend", "E6E6FA", "lawendowy (lavender)"),
    ("miętow", "98FF98", "miętowy (mint)"),
    ("koral", "FF7F50", "koralowy (coral)"),
    ("bursztyn", "FFBF00", "bursztynowy (amber)"),
    ("seledyn", "ACE1AF", "seledynowy (celadon)"),
    ("ceglast", "CB4154", "ceglasty (brick red)"),
    ("musztard", "FFDB58", "musztardowy (mustard)"),
]
_PL_MODIFIERS = {"jasno": "light", "ciemno": "dark", "blado": "pale"}

SHADES = {   # light / dark / … in front of a colour HTML has no name for
    "light": ("mix", 0.45), "lighter": ("mix", 0.6), "pale": ("mix", 0.7),
    "dark": ("scale", 0.6), "darker": ("scale", 0.45), "deep": ("scale", 0.75),
    "bright": ("bright", 1.0), "vivid": ("bright", 1.0), "dull": ("mix_grey", 0.4),
    # "the darkest green you can", "the lightest blue"
    "darkest": ("scale", 0.25), "deepest": ("scale", 0.4), "lightest": ("mix", 0.85),
    "palest": ("mix", 0.88), "brightest": ("bright", 1.0),
    "muted": ("mix_grey", 0.4), "medium": ("scale", 0.85),
}


@dataclass
class Colour:
    name: str            # as said back: "coral", "dark coral", "#FF8800"
    hex: str             # "FF7F50"
    how: str = "name"    # name | shade | code | rgb | random | mix

    @property
    def rgb(self) -> tuple[int, int, int]:
        return tuple(int(self.hex[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]

    @property
    def code(self) -> str:
        return "#" + self.hex

    def spoken_code(self) -> str:
        """ "#FF7F50" said: "hash F F 7 F 5 0"."""
        return "hash " + " ".join(self.hex)


def _hex(rgb) -> str:
    return "".join(f"{max(0, min(255, round(v))):02X}" for v in rgb)


def _key(text: str) -> str:
    return re.sub(r"[^a-z]", "", text.lower())


KNOWN = {**CSS, **{_key(k): v for k, v in EXTRA.items()}}
_PRETTY = {}   # "lightseagreen" -> "light sea green", for saying it back
_PARTS = sorted({"light", "dark", "medium", "pale", "deep", "sea", "sky", "slate", "steel",
                 "spring", "lawn", "lime", "forest", "olive", "drab", "golden", "rod",
                 "royal", "midnight", "dodger", "cornflower", "cadet", "powder", "alice",
                 "navajo", "papaya", "whip", "blanched", "almond", "lemon", "chiffon",
                 "misty", "rose", "lavender", "blush", "ghost", "floral", "antique",
                 "old", "lace", "white", "smoke", "mint", "cream", "honey", "dew", "hot",
                 "indian", "fire", "brick", "saddle", "sandy", "rosy", "burly", "wood",
                 "peach", "puff", "orange", "red", "green", "blue", "yellow", "violet",
                 "purple", "pink", "grey", "gray", "cyan", "magenta", "turquoise", "orchid",
                 "salmon", "coral", "khaki", "aquamarine", "goldenrod", "brown", "dim",
                 "rebecca", "corn", "silk", "neon", "baby", "navy", "kelly", "irish",
                 "bottle", "cherry", "wine", "canary", "electric", "cobalt", "petrol",
                 "seafoam", "army", "jet", "off", "ice", "emerald", "sage", "plum",
                 "bubblegum", "grape", "black"}, key=len, reverse=True)


def pretty(key: str) -> str:
    """ "lightseagreen" -> "light sea green" (greedy, longest words first)."""
    if key in _PRETTY:
        return _PRETTY[key]
    out, rest = [], key
    while rest:
        part = next((p for p in _PARTS if rest.startswith(p)), None)
        if part is None:
            out.append(rest)
            break
        out.append(part)
        rest = rest[len(part):]
    _PRETTY[key] = " ".join(out)
    return _PRETTY[key]


def shade(hex_: str, how: str) -> str:
    return _apply(hex_, *SHADES[how])


def _apply(hex_: str, kind: str, k: float) -> str:
    r, g, b = (int(hex_[i:i + 2], 16) for i in (0, 2, 4))
    if kind == "mix":
        return _hex(v + (255 - v) * k for v in (r, g, b))
    if kind == "scale":
        return _hex(v * k for v in (r, g, b))
    if kind == "mix_grey":
        return _hex(v * (1 - k) + 128 * k for v in (r, g, b))
    top = max(r, g, b) or 1                       # bright: the strongest channel to full
    return _hex(v * 255 / top for v in (r, g, b))


# the painter's colour wheel (red, yellow, blue) against the light one (red, green,
# blue): RYB hue -> RGB hue. Blue and yellow averaged as light are grey;
# as paints, green.
_WHEEL = [(0, 0), (60, 35), (120, 60), (180, 120), (240, 240), (300, 275), (360, 360)]


def _between(x: float, pairs: list[tuple[float, float]]) -> float:
    for (a0, b0), (a1, b1) in itertools.pairwise(pairs):
        if a0 <= x <= a1:
            return b0 + (b1 - b0) * (x - a0) / (a1 - a0)
    return x


def mix(a: tuple[int, int, int], b: tuple[int, int, int]) -> str:
    """Two colours mixed as paints are: around the red-yellow-blue wheel, halfway."""
    import colorsys

    hsv = [colorsys.rgb_to_hsv(*(v / 255 for v in c)) for c in (a, b)]
    greys = [s < 0.1 for _, s, _ in hsv]
    if all(greys) or any(greys):                 # with white, black or grey: lighten/darken
        return _hex(((x + y) / 2 for x, y in zip(a, b, strict=True)))
    ryb = [_between(h * 360, [(y, x) for x, y in _WHEEL]) for h, _, _ in hsv]
    lo, hi = sorted(ryb)
    mid = (lo + hi) / 2 if hi - lo <= 180 else ((lo + hi + 360) / 2) % 360   # the short way
    hue = _between(mid, _WHEEL) / 360
    s = (hsv[0][1] + hsv[1][1]) / 2
    v = (hsv[0][2] + hsv[1][2]) / 2
    return _hex(x * 255 for x in colorsys.hsv_to_rgb(hue, s, v))


def find_name(text: str) -> Colour | None:
    """The longest colour name in the text, with a shade word before it if any."""
    words = re.findall(r"[a-ząćęłńóśźż]+", text.lower())
    best: Colour | None = None
    for i in range(len(words)):
        for j in range(min(len(words), i + 4), i, -1):         # up to 4 words: "light sea green"
            key = _key("".join(words[i:j]))
            if key in KNOWN:
                name = pretty(key)
                hex_ = KNOWN[key]
                shade_word = words[i - 1] if i > 0 and words[i - 1] in SHADES else ""
                if not shade_word and i > 1 and words[i - 1] == "of" \
                        and words[i - 2] in SHADES:          # "the darkest of blue"
                    shade_word = words[i - 2]
                if shade_word and _key(shade_word + key) not in KNOWN:
                    found = Colour(f"{shade_word} {name}", shade(hex_, shade_word), "shade")
                elif shade_word:
                    found = Colour(pretty(_key(shade_word + key)),
                                   KNOWN[_key(shade_word + key)])
                else:
                    found = Colour(name, hex_)
                if best is None or len(found.name) > len(best.name):
                    best = found
                break
    return best


def find_polish(text: str) -> Colour | None:
    low = text.lower()
    for stem, hex_, name in POLISH:
        m = re.search(rf"\b(jasno|ciemno|blado)?-?({stem}\w*)", low)
        if m:
            if m.group(1):
                how = _PL_MODIFIERS[m.group(1)]
                base, _, english = name.partition(" (")
                return Colour(f"{m.group(1)}{base} ({how} {english}", shade(hex_, how),
                              "shade")
            return Colour(name, hex_)
    return None


_CODE = re.compile(r"(?:#|\bhash\s+|\bhex(?:adecimal)?(?:\s+code)?\s+|\bcode\s+)"
                   r"((?:[0-9a-f]\s*){6})\b", re.I)
_RGB = re.compile(r"\bred\s+(\d{1,3})\D{1,12}green\s+(\d{1,3})\D{1,12}blue\s+(\d{1,3})\b",
                  re.I)
_MIX = re.compile(r"\b(?:mix|mixture|blend)\s+of\s+(.+?)\s+and\s+(.+?)(?:[?.!]|$)", re.I)
_RANDOM = re.compile(r"\b(random|any|surprise me|some) colou?r\b|\blosowy kolor\b", re.I)


def parse(text: str) -> Colour | None:
    """The colour a message names, or None."""
    m = _CODE.search(text)
    if m:
        hex_ = re.sub(r"\s", "", m.group(1)).upper()
        name = next((pretty(k) for k, v in CSS.items() if v == hex_), "")
        return Colour(name or "#" + hex_, hex_, "code")
    m = _RGB.search(text)
    if m:
        hex_ = _hex(int(v) for v in m.groups())
        return Colour("#" + hex_, hex_, "rgb")
    m = _MIX.search(text)
    if m:
        a, b = find_name(m.group(1)) or find_polish(m.group(1)), \
            find_name(m.group(2)) or find_polish(m.group(2))
        if a and b:
            return Colour(f"a mix of {a.name} and {b.name}", mix(a.rgb, b.rgb), "mix")
    if _RANDOM.search(text):
        key = random.choice(sorted(CSS))
        return Colour(pretty(key), CSS[key], "random")
    return find_name(text) or find_polish(text)


# asking to see a colour, or for its code
_SHOW = re.compile(r"\b(show|display|see|light up|put|make (?:the screen|it)|turn (?:the "
                   r"screen|it)|paint|what does .{1,40} look like|what colou?r is|"
                   r"(?:can|could) you do|do me|give me|"
                   r"(?:hex|html|rgb) (?:code|value)|code for|pokaż|wyświetl|zaświeć|"
                   r"jak wygląda)\b", re.I)
_FILLER = {"can", "could", "would", "will", "you", "please", "show", "me", "us", "the", "a",
           "an", "display", "see", "let", "what", "does", "do", "look", "like", "now",
           "on", "screen", "your", "matrix", "put", "up", "light", "make", "it", "turn",
           "paint", "hey", "mowca", "and", "i", "want", "to", "some", "pokaż", "mi",
           "wyświetl", "proszę", "zaświeć", "jak", "wygląda", "is", "how", "about",
           "okay", "ok", "even", "of", "so", "just", "really", "very", "again", "more",
           "bit", "little", "but", "actually", "go", "for", "with", "that",
           "this", "one", "possible", "most"}
_COLOURISH = re.compile(r"\b(colou?r|shade|hue|kolor\w*|barw\w*|hex|html|#)\b|#", re.I)


def asked(text: str) -> Colour | None:
    """A request to show a colour: "show me coral", "what does teal look like?", "the
    hex code for mustard", "pokaż kolor granatowy"."""
    if not _SHOW.search(text):
        return None
    colour = parse(text)
    if colour is None:
        return None
    # "show me the green party news": a colour word, but not a colour to show — without
    # "colour", only the colour and polite filler may be there
    if colour.how in ("name", "shade") and not _COLOURISH.search(text):
        rest = set(re.findall(r"[a-ząćęłńóśźż]+", text.lower())) \
            - set(colour.name.lower().split()) - _FILLER
        if len(rest) > 1:
            return None
        # "give me coffee" put the colour coffee on the screen: a thing's
        # name is a colour only with "colour" or a word that means the screen
        if colour.name.lower().split()[-1] in _THINGS and not _EXPLICIT.search(text):
            return None
    return colour


# colour names that are things first — asked for without "colour" or "show", the thing
_THINGS = frozenset({
    "coffee", "chocolate", "salmon", "olive", "tomato", "wheat", "linen", "lavender", "plum",
    "ivory", "snow", "honey", "lemon", "cherry", "wine", "strawberry", "raspberry", "pumpkin",
    "sand", "brick", "mint", "mustard", "rust", "copper", "bronze", "jade", "amber", "ruby",
    "sapphire", "emerald", "gold", "silver", "peach", "cream", "apricot", "tangerine",
    "sunflower", "canary", "orange", "coral", "khaki", "tan", "rose", "violet", "lilac",
    "pistachio", "sage", "aubergine", "eggplant", "charcoal", "burgundy", "terracotta",
    "ochre", "mauve", "taupe", "periwinkle", "scarlet", "teal", "navy", "beige", "maroon",
    "mocha", "caramel", "vanilla", "butter", "almond", "chestnut", "walnut", "cocoa", "kawa",
    "czekolada", "łosoś", "oliwka", "pomidor", "cytryna", "wiśnia", "wino", "truskawka",
    "malina", "dynia", "piasek", "cegła", "mięta", "musztarda", "rdza", "miedź", "brąz",
    "złoto", "srebro", "brzoskwinia", "morela", "śmietanka"})
_EXPLICIT = re.compile(r"\b(show|display|paint|light up|turn (?:the screen|it)|make (?:the "
                       r"screen|it)|what does .{1,40} look like|what colou?r is|code for|hex|"
                       r"html|rgb|pokaż|wyświetl|zaświeć|jak wygląda)\b", re.I)


# "even darker", "a bit lighter" — the colour just shown, changed
_RELATIVE = re.compile(r"\b(?:even |a bit |a little |slightly |much |bit )?(darker|lighter|"
                       r"brighter|paler|deeper)\b|\bciemniej\w*|\bjaśniej\w*", re.I)
_RELATIVE_STEP = {"darker": ("scale", 0.65), "deeper": ("scale", 0.8),
                  "lighter": ("mix", 0.35), "paler": ("mix", 0.45),
                  "brighter": ("bright", 1.0), "ciemniej": ("scale", 0.65),
                  "jaśniej": ("mix", 0.35)}
# "show it", "the colour, not the text": the colour last talked about, again
_AGAIN = re.compile(r"\b(show (?:it|that|this|me that|me it)|(?:do|show) it now|"
                    r"colou?r,? not (?:the )?text|not (?:the )?text|as a colou?r|"
                    r"pokaż (?:to|go))\b", re.I)
_ONLY_SHADE = re.compile(r"^\W*(?:ok(?:ay)?,? |now,? )?(?:even |a bit |a little |slightly |much |"
                         r"still )?(?:darker|lighter|brighter|paler|deeper|ciemniej|jaśniej)"
                         r"(?: still| please| again| yet)?\W*$", re.I)
_CODE_ASKED = re.compile(r"\b(code|hex|hexadecimal|html|rgb|kod)\b", re.I)


def changed(colour: Colour, word: str) -> Colour:
    """The colour one step darker, lighter…: "darker green", "darker darker green"."""
    word = word.lower()
    key = next(k for k in _RELATIVE_STEP if word.startswith(k))
    english = {"ciemniej": "darker", "jaśniej": "lighter"}.get(key, key)
    return Colour(f"{english} {_base(colour.name)}", _apply(colour.hex, *_RELATIVE_STEP[key]),
                  "shade")


def _base(name: str) -> str:
    """ "darker dark green" -> "green": the colour without its shade words."""
    words = name.split()
    while len(words) > 1 and words[0] in SHADES:
        words = words[1:]
    return " ".join(words)


def note(colour: Colour, code_asked: bool = False) -> str:
    black = (" Black is every LED off, so the screen shows only its outline; say so."
             if colour.hex == "000000" else "")
    code = (f" Give the code, spoken as \"{colour.spoken_code()}\"." if code_asked else
            " Do not read the code out — it is on the screen — unless they ask for it.")
    return (f"[Showing on the screen now: {colour.name} — a disc of it with its HTML code "
            f"{colour.code} under it (red {colour.rgb[0]}, green {colour.rgb[1]}, blue "
            f"{colour.rgb[2]}). Name it — {colour.name} — in one short sentence of your own, "
            f"not the same way every time." + code + black + "]")


_LIKE = re.compile(r"\b(something like|the colou?r of|a shade|a colou?r|like a|like the)\b",
                   re.I)
CHOOSE_NOTE = ("[Showing on the screen: nothing — it is not a colour Mowca could work out. "
               "Say so in one sentence and suggest a colour name; never say something is on "
               "the screen.]")
PICK_PROMPT = ("You choose colours for an LED screen. Reply with the one HTML colour code "
               "(#RRGGBB) that best matches the description, and a name of two to four words "
               "for it, like: #0B3D2E deep forest green")


def pick(base_url: str, model: str, description: str, timeout: float = 5.0) -> Colour | None:
    """A colour described, not named ("a deep forest at night", "the sea in Kerry"):
    the fast LLM chooses its code — the voice LLM, left to call show_colour, said
    "I'll show you…" and showed nothing."""
    import json
    import urllib.request

    body = {"model": model, "max_tokens": 24, "temperature": 0,
            "messages": [{"role": "system", "content": PICK_PROMPT},
                         {"role": "user", "content": description}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = json.load(response)["choices"][0]["message"].get("content") or ""
    except (OSError, ValueError, KeyError, IndexError):
        return None
    m = re.search(r"#([0-9A-Fa-f]{6})\s*[-—:,]?\s*([A-Za-z][A-Za-z '-]{0,40})?", text)
    if not m:
        return None
    name = (m.group(2) or "").strip().lower() or description
    return Colour(name, m.group(1).upper(), "picked")


def described(said: str) -> str:
    """ "Show me something like a deep forest at night" -> "a deep forest at night"."""
    text = re.sub(r"^\W*(?:ok(?:ay)?,?\s*)?(?:hey,?\s*)?(?:can|could) you\s+", "", said, flags=re.I)
    text = re.sub(r"^\W*(?:please\s+)?(?:show|display|give|do)(?: me| us)?\s+", "", text,
                  flags=re.I)
    text = re.sub(r"^(?:something like|the colou?r of|a colou?r like|a shade of)\s+", "", text,
                  flags=re.I)
    return text.strip(" ?.!") or said


class Palette:
    """What is on the screen: the last colour, for "even darker" and "show it"."""

    def __init__(self, show, log=None, clock=None, llm: dict | None = None):
        import time

        self._show, self._log = show, log or (lambda m: None)
        self.llm = llm                    # {"base_url", "model"}: for colours described
        self._clock = clock or time.monotonic
        self.last: Colour | None = None
        self.at = -1e9

    def recent(self) -> Colour | None:
        """The colour on the screen lately — only while it was the last thing shown: after
        a kanji, "show this to me in kana" re-showed the blue from before."""
        from mowca import glyphs
        if glyphs.LAST_SHOWN[0] not in ("", "colour"):
            return None
        return self.last if self._clock() - self.at < 300 else None

    def request(self, said: str) -> Colour | None:
        """The colour this sentence asks to see, or None."""
        rel = _RELATIVE.search(said)
        last = self.recent()
        # a request, not a remark: "Even darker." / "a bit lighter please", or "can you make
        # it darker" — not "it's getting darker outside"
        wanted = rel is not None and (_ONLY_SHADE.match(said) or _SHOW.search(said) or
                                      re.search(r"\b(make it|go|can you|could you|try)\b",
                                                said, re.I))
        if last is not None and wanted and len(said.split()) <= 10:
            named = parse(said)
            # "even darker", "a bit lighter", "even darker green" after green: one step on
            # from what is shown — not a fixed "darker green" again
            if named is None or (re.search(r"\b(even|still|bit|little|slightly|more)\b",
                                           said, re.I)
                                 and _base(named.name) == _base(last.name)):
                return changed(last, rel.group(1) or rel.group(0))
        colour = asked(said)
        if colour is None and last is not None and _AGAIN.search(said):
            colour = last
        if colour is None and len(said.split()) <= 7:
            from mowca import glyphs
            # "now blue", "and now the colour of the sea", right after something was shown
            if glyphs.shown_recently() and glyphs.FOLLOW_UP.match(said):
                colour = parse(said)
        return colour

    def put(self, colour: Colour) -> None:
        import time

        from mowca import glyphs
        self.last, self.at = colour, self._clock()
        glyphs.SHOWN_AT[0], glyphs.LAST_SHOWN[0] = time.monotonic(), "colour"
        self._show(colour.name, colour.rgb)
        self._log(f"colours: {colour.name} {colour.code} ({colour.how})")


def tool(palette: Palette):
    """show_colour for the LLM: what the rules missed still becomes a disc, not text."""
    from mowca.tools import Tool

    def run(colour: str) -> str:
        found = parse(colour) or (parse("#" + colour.lstrip("#"))
                                  if re.fullmatch(r"#?[0-9A-Fa-f]{6}", colour) else None)
        if found is None:
            return f"{colour!r} is not a colour Mowca knows; say so"
        palette.put(found)
        return note(found)[1:-1]

    return Tool("show_colour", "Show a colour on Mowca's LED screen as a disc with its code: "
                "a name ('dark olive green', 'burgundy') or an HTML code ('#003300'). Only "
                "for colours — never for a character, word or symbol (show_text).",
                {"colour": {"type": "string", "description": "a colour name or #RRGGBB"}},
                ["colour"], run)


try:
    from mowca.inject import ContextInjector

    class ColourInjector(ContextInjector):
        """ "Show me coral": the colour on the matrix, and a note to say its name."""

        marks = ("[Showing on the screen",)
        varied = True

        def __init__(self, palette: Palette):
            super().__init__()
            self._palette = palette

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            # the newest sentence first: unanswered requests in a row (barge-in) were
            # joined into one long sentence that no longer looked like a colour request
            # ("Okay, show me green" after two others)
            newest = unstamp(messages[-1]["content"]).split("\n")[0]
            joined = unstamp(text).split("\n")[0]
            from mowca import glyphs
            before = next((unstamp(m["content"]).split("\n")[0] for m in reversed(messages[:-1])
                           if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
            if glyphs.asks(newest, before):
                return None                # writing, not a colour ("the Japanese for water")
            said = newest
            colour = self._palette.request(newest)
            if colour is None and joined != newest:
                said, colour = joined, self._palette.request(joined)
            if colour is None:
                # "show me something like a deep forest at night": no name it knows — the
                # LLM said "it's showing now" with nothing shown
                if not (_SHOW.search(newest) and (_COLOURISH.search(newest)
                                                  or _LIKE.search(newest)
                                                  or self._palette.recent() is not None)) \
                        or re.search(r"\b(news|weather|time|battery|article|story)\b",
                                     newest, re.I):
                    return None
                llm = self._palette.llm
                if llm:
                    import asyncio
                    colour = await asyncio.to_thread(pick, llm["base_url"], llm["model"],
                                                     described(newest))
                if colour is None:
                    return CHOOSE_NOTE
                said = newest
            self._palette.put(colour)
            return note(colour, code_asked=bool(_CODE_ASKED.search(said)))
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    ColourInjector = None  # type: ignore[assignment,misc]


def main(argv: list[str] | None = None) -> None:
    """python -m mowca.colours show coral [--seconds 10] — on the real matrix; list: the
    names known."""
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(prog="python -m mowca.colours")
    parser.add_argument("what", choices=["show", "list"])
    parser.add_argument("colour", nargs="*", help='"coral", "dark coral", "#FF8800"…')
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--brightness", type=int, default=40)
    args = parser.parse_args(argv)
    if args.what == "list":
        print(", ".join(sorted({pretty(k) for k in KNOWN})))
        return
    colour = parse(" ".join(args.colour))
    if colour is None:
        raise SystemExit(f"not a colour I know: {' '.join(args.colour)!r}")
    print(f"{colour.name} {colour.code} rgb{colour.rgb}")
    from mowca.activity import StageBoard, _matrix

    display = _matrix(StageBoard(), args.brightness)

    async def show() -> None:
        await display.start()
        display.show_colour(colour.name, colour.rgb)
        await asyncio.sleep(args.seconds)
        await display.stop()

    asyncio.run(show())


if __name__ == "__main__":
    main()
