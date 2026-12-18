"""Every font Windows and Microsoft Office put on a PC, and what to fall back to.

Mail is drawn by the recipient's client with the fonts on the recipient's
machine. A family they lack falls back to their client's default (Times, in
some), so each font here carries a stack: the closest look on Windows first,
the closest on a Mac next, a generic family last. outgoing_html writes the
stack into the sent mail; the compose editor uses the same lookalikes to show
the sender what a font they don't have will roughly look like.

No Qt imports: unit-testable, and outgoing_html depends on it.
"""
from __future__ import annotations

# Lookalike stacks, closest first. Names only; generic families are added
# per group below.
_STACKS = {
    "office":    ["Calibri", "Carlito", "Segoe UI", "Helvetica Neue", "Arial"],
    "segoe":     ["Segoe UI", "Helvetica Neue", "Arial"],
    "grotesk":   ["Arial", "Helvetica Neue", "Helvetica", "Liberation Sans"],
    "humanist":  ["Calibri", "Segoe UI", "Gill Sans", "Helvetica Neue", "Arial"],
    "gill":      ["Gill Sans MT", "Gill Sans", "Calibri", "Segoe UI", "Arial"],
    "geometric": ["Century Gothic", "Avenir Next", "Futura", "Trebuchet MS", "Arial"],
    "verdana":   ["Verdana", "Tahoma", "Geneva", "Segoe UI", "Arial"],
    "tahoma":    ["Tahoma", "Verdana", "Geneva", "Segoe UI", "Arial"],
    "trebuchet": ["Trebuchet MS", "Segoe UI", "Lucida Grande", "Arial"],
    "franklin":  ["Franklin Gothic Medium", "Arial Narrow", "Helvetica Neue", "Arial"],
    "narrow":    ["Arial Narrow", "Liberation Sans Narrow", "Helvetica Neue", "Arial"],
    "black":     ["Arial Black", "Impact", "Helvetica Neue", "Arial"],
    "lucida":    ["Lucida Sans Unicode", "Lucida Grande", "Segoe UI", "Arial"],
    "times":     ["Times New Roman", "Times", "Liberation Serif"],
    "georgia":   ["Georgia", "Cambria", "Times New Roman", "Times"],
    "cambria":   ["Cambria", "Caladea", "Georgia", "Times New Roman"],
    "palatino":  ["Palatino Linotype", "Book Antiqua", "Palatino", "Georgia"],
    "garamond":  ["Garamond", "Palatino Linotype", "Baskerville", "Georgia"],
    "century":   ["Century Schoolbook", "Century", "New Century Schoolbook", "Georgia"],
    "bookman":   ["Bookman Old Style", "Bookman", "Georgia"],
    "bodoni":    ["Bodoni MT", "Bodoni 72", "Didot", "Georgia"],
    "slab":      ["Rockwell", "Courier New", "Georgia"],
    "mono":      ["Consolas", "Cascadia Mono", "Courier New", "Menlo", "Monaco"],
    "script":    ["Segoe Script", "Brush Script MT", "Snell Roundhand", "Apple Chancery"],
    "hand":      ["Segoe Print", "Ink Free", "Comic Sans MS", "Bradley Hand", "Chalkboard"],
    "comic":     ["Comic Sans MS", "Segoe Print", "Chalkboard", "Marker Felt"],
    "display":   ["Impact", "Arial Black", "Haettenschweiler", "Helvetica Neue"],
    "blackletter": ["Old English Text MT", "Times New Roman"],
    "arabic":    ["Sakkal Majalla", "Simplified Arabic", "Traditional Arabic",
                  "Arial", "Geeza Pro", "Tahoma"],
    "hebrew":    ["Arial", "David", "Arial Hebrew", "Tahoma"],
    "thai":      ["Leelawadee UI", "Tahoma", "Thonburi"],
    "indic":     ["Nirmala UI", "Mangal", "Kohinoor Devanagari", "Arial"],
    "zh_hans":   ["Microsoft YaHei", "DengXian", "SimSun", "PingFang SC"],
    "zh_hant":   ["Microsoft JhengHei", "PMingLiU", "PingFang TC"],
    "ja":        ["Yu Gothic", "Meiryo", "MS PGothic", "Hiragino Sans"],
    "ja_serif":  ["Yu Mincho", "MS Mincho", "Hiragino Mincho ProN"],
    "ko":        ["Malgun Gothic", "Gulim", "Apple SD Gothic Neo"],
    "symbol":    [],
}

GROUPS = ["Sans serif", "Serif", "Monospace", "Script & handwriting",
          "Display", "Arabic & Hebrew", "Asian & other scripts", "Symbols"]

_GENERIC = {
    "Sans serif": "sans-serif", "Serif": "serif", "Monospace": "monospace",
    "Script & handwriting": "cursive", "Display": "sans-serif",
    "Arabic & Hebrew": "sans-serif", "Asian & other scripts": "sans-serif",
    "Symbols": "",
}

# "Name: stack" per line, one block per group. The fonts that come with
# Windows 10/11, with Office (desktop and the Microsoft 365 cloud fonts),
# and the language packs Windows installs on demand.
_CATALOG = """
# Sans serif
Abadi: humanist
Agency FB: narrow
Aptos: office
Aptos Display: office
Aptos Narrow: narrow
Arial: grotesk
Arial Narrow: narrow
Arial Nova: grotesk
Arial Nova Cond: narrow
Arial Rounded MT Bold: verdana
Avenir Next LT Pro: geometric
Bahnschrift: narrow
Berlin Sans FB: humanist
Berlin Sans FB Demi: humanist
Bierstadt: grotesk
Calibri: office
Calibri Light: office
Candara: humanist
Candara Light: humanist
Cavolini: comic
Century Gothic: geometric
Corbel: humanist
Corbel Light: humanist
Daytona: humanist
Dubai: humanist
Eras Bold ITC: humanist
Eras Demi ITC: humanist
Eras Light ITC: humanist
Eras Medium ITC: humanist
Franklin Gothic Book: franklin
Franklin Gothic Demi: franklin
Franklin Gothic Demi Cond: narrow
Franklin Gothic Heavy: franklin
Franklin Gothic Medium: franklin
Franklin Gothic Medium Cond: narrow
Gill Sans MT: gill
Gill Sans MT Condensed: narrow
Gill Sans Nova: gill
Gill Sans Ultra Bold: black
Grandview: humanist
Helvetica: grotesk
Leelawadee UI: segoe
Lucida Sans: lucida
Lucida Sans Unicode: lucida
Maiandra GD: humanist
Microsoft Sans Serif: tahoma
MS Reference Sans Serif: verdana
Neue Haas Grotesk Text Pro: grotesk
Nina: tahoma
Posterama: geometric
Quire Sans: humanist
Seaford: humanist
Segoe UI: segoe
Segoe UI Black: segoe
Segoe UI Light: segoe
Segoe UI Semibold: segoe
Segoe UI Semilight: segoe
Segoe UI Variable: segoe
Selawik: segoe
Skeena: humanist
Tahoma: tahoma
Tenorite: humanist
Trade Gothic Next: grotesk
Trebuchet MS: trebuchet
Tw Cen MT: geometric
Tw Cen MT Condensed: narrow
Univers: grotesk
Univers Condensed: narrow
Verdana: verdana
Verdana Pro: verdana

# Serif
Amasis MT Pro: century
Aptos Serif: georgia
Baskerville Old Face: garamond
Bell MT: garamond
Bodoni MT: bodoni
Bodoni MT Condensed: bodoni
Book Antiqua: palatino
Bookman Old Style: bookman
Calisto MT: garamond
Californian FB: garamond
Cambria: cambria
Centaur: garamond
Century: century
Century Schoolbook: century
Constantia: georgia
Footlight MT Light: garamond
Garamond: garamond
Georgia: georgia
Georgia Pro: georgia
Goudy Old Style: garamond
High Tower Text: garamond
Lucida Bright: georgia
Lucida Fax: georgia
Modern No. 20: bodoni
Palatino Linotype: palatino
Perpetua: garamond
Rockwell: slab
Rockwell Condensed: slab
Rockwell Nova: slab
Sagona Book: georgia
Sitka Banner: georgia
Sitka Display: georgia
Sitka Heading: georgia
Sitka Small: georgia
Sitka Subheading: georgia
Sitka Text: georgia
Sylfaen: georgia
Times New Roman: times
Tisa Offc Serif Pro: georgia
Walbaum Display: bodoni
Walbaum Text: bodoni

# Monospace
Aptos Mono: mono
Cascadia Code: mono
Cascadia Mono: mono
Consolas: mono
Courier New: mono
Lucida Console: mono
Lucida Sans Typewriter: mono
OCR A Extended: mono

# Script & handwriting
Blackadder ITC: script
Bradley Hand ITC: hand
Brush Script MT: script
Comic Sans MS: comic
Edwardian Script ITC: script
Freestyle Script: script
French Script MT: script
Gabriola: script
Gigi: hand
Harlow Solid Italic: script
Ink Free: hand
Informal Roman: hand
Juice ITC: hand
Kristen ITC: comic
Kunstler Script: script
Lucida Calligraphy: script
Lucida Handwriting: hand
Matura MT Script Capitals: script
Mistral: hand
Modern Love: hand
Monotype Corsiva: script
MV Boli: hand
Palace Script MT: script
Pristina: hand
Rage Italic: script
Script MT Bold: script
Segoe Print: hand
Segoe Script: script
Tempus Sans ITC: hand
Viner Hand ITC: hand
Vivaldi: script
Vladimir Script: script

# Display
Algerian: display
Arial Black: black
Bauhaus 93: display
Bernard MT Condensed: display
Britannic Bold: display
Broadway: display
Castellar: display
Chiller: display
Colonna MT: display
Cooper Black: black
Copperplate Gothic Bold: display
Copperplate Gothic Light: display
Curlz MT: display
Elephant: black
Engravers MT: display
Felix Titling: display
Forte: display
Gloucester MT Extra Condensed: display
Goudy Stout: display
Haettenschweiler: display
Imprint MT Shadow: display
Impact: display
Jokerman: display
Magneto: display
Niagara Engraved: display
Niagara Solid: display
Old English Text MT: blackletter
Onyx: display
Parchment: script
Papyrus: display
Perpetua Titling MT: display
Playbill: display
Poor Richard: display
Ravie: display
Showcard Gothic: display
Snap ITC: display
Stencil: display
Wide Latin: black

# Arabic & Hebrew
Aharoni: hebrew
Aldhabi: arabic
Andalus: arabic
Arabic Typesetting: arabic
David: hebrew
FrankRuehl: hebrew
Gisha: hebrew
Levenim MT: hebrew
Microsoft Uighur: arabic
Miriam: hebrew
Narkisim: hebrew
Sakkal Majalla: arabic
Simplified Arabic: arabic
Simplified Arabic Fixed: arabic
Traditional Arabic: arabic
Urdu Typesetting: arabic

# Asian & other scripts
Angsana New: thai
Aparajita: indic
Batang: ko
Browallia New: thai
Cordia New: thai
DengXian: zh_hans
Dotum: ko
Ebrima: segoe
FangSong: zh_hans
Gadugi: segoe
Gulim: ko
Gungsuh: ko
Javanese Text: segoe
KaiTi: zh_hans
Kokila: indic
Leelawadee: thai
Malgun Gothic: ko
Mangal: indic
Meiryo: ja
Microsoft Himalaya: segoe
Microsoft JhengHei: zh_hant
Microsoft New Tai Lue: segoe
Microsoft PhagsPa: segoe
Microsoft Tai Le: segoe
Microsoft YaHei: zh_hans
Microsoft Yi Baiti: segoe
MingLiU: zh_hant
Mongolian Baiti: segoe
MS Gothic: ja
MS Mincho: ja_serif
MS PGothic: ja
Myanmar Text: segoe
Nirmala UI: indic
PMingLiU: zh_hant
Segoe UI Historic: segoe
SimHei: zh_hans
SimSun: zh_hans
Utsaah: indic
Yu Gothic: ja
Yu Mincho: ja_serif

# Symbols
Bookshelf Symbol 7: symbol
MS Reference Specialty: symbol
MT Extra: symbol
Segoe UI Emoji: symbol
Segoe UI Symbol: symbol
Symbol: symbol
Webdings: symbol
Wingdings: symbol
Wingdings 2: symbol
Wingdings 3: symbol
"""


class FontInfo:
    __slots__ = ("name", "group", "lookalikes")

    def __init__(self, name: str, group: str, lookalikes: list[str]):
        self.name = name
        self.group = group
        self.lookalikes = lookalikes   # closest first, never the font itself

    def __repr__(self) -> str:
        return f"FontInfo({self.name!r}, {self.group!r})"


def _parse() -> list[FontInfo]:
    out: list[FontInfo] = []
    group = ""
    for raw in _CATALOG.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            group = line.lstrip("# ").strip()
            continue
        name, key = (s.strip() for s in line.rsplit(":", 1))
        look = [f for f in _STACKS[key] if f.lower() != name.lower()]
        out.append(FontInfo(name, group, look))
    return out


FONTS: list[FontInfo] = _parse()
_BY_NAME = {f.name.lower(): f for f in FONTS}

# Families the picker and the Settings combo offer, in catalog order.
FONT_NAMES: list[str] = [f.name for f in FONTS]


def info(family: str) -> FontInfo | None:
    return _BY_NAME.get((family or "").strip().lower())


def _quote(family: str) -> str:
    return f"'{family}'"


def css_stack(family: str) -> str | None:
    """The CSS font-family value for *family*: itself, its lookalikes and a
    generic family. None for a font we know nothing about, or a symbol font
    (there is nothing a missing Wingdings can be shown as)."""
    f = info(family)
    if f is None or f.group == "Symbols":
        return None
    parts = [_quote(f.name)] + [_quote(x) for x in f.lookalikes]
    generic = _GENERIC.get(f.group, "")
    if generic:
        parts.append(generic)
    return ",".join(parts)
