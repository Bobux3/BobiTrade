"""Parsowanie tekstu przedmiotu skopiowanego z PoE2 (Ctrl+C / Ctrl+Alt+C)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SEPARATOR = "--------"

PROP_RE = re.compile(r"^(Physical Damage|Elemental Damage|Fire Damage|Cold Damage|Lightning Damage|Chaos Damage|"
                     r"Attacks per Second|Critical Hit Chance|Quality|Armour|Evasion Rating|Energy Shield|Spirit|"
                     r"Block chance|Reload Time|Level): (.+)$")

# Dopiski na końcu linii modu -> kategoria statystyk w trade API
TAG_TO_CATEGORY = {
    "implicit": "implicit",
    "rune": "rune",
    "augment": "rune",
    "enchant": "enchant",
    "crafted": "crafted",
    "fractured": "fractured",
    "desecrated": "desecrated",
}

TAG_RE = re.compile(r"\s*\((implicit|rune|augment|enchant|crafted|fractured|desecrated)\)\s*$", re.I)
RANGE_RE = re.compile(r"\(\s*-?\d+(?:\.\d+)?\s*[-–]\s*-?\d+(?:\.\d+)?\s*\)")  # "(80-99)" z kopii zaawansowanej
NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
ADV_AFFIX_RE = re.compile(r"(Prefix|Suffix|Implicit|Unique)", re.I)
ADV_KIND_RE = re.compile(r"^\{\s*(Crafted|Fractured|Desecrated|Corrupted|Enchant\w*)\b", re.I)
ADV_NAME_RE = re.compile(r'"([^"]+)"')
ADV_TIER_RE = re.compile(r"Tier:\s*(\d+)", re.I)


@dataclass
class ModLine:
    raw: str                 # linia tak jak w grze
    template: str            # tekst z liczbami zamienionymi na "#"
    values: list[float]
    category: str            # explicit / implicit / rune / ...
    tier: int | None = None  # tylko z kopii zaawansowanej (Ctrl+Alt+C)
    affix: str | None = None # Prefix / Suffix
    adv_name: str | None = None  # nazwa modu z kopii zaawansowanej, np. "Hellion's"
    adv_kind: str | None = None  # np. "Crafted" / "Fractured" z nagłówka {…}

    @property
    def value(self) -> float | None:
        """Jedna wartość do filtra: średnia (np. 'Adds 5 to 10' -> 7.5)."""
        if not self.values:
            return None
        return sum(self.values) / len(self.values)


@dataclass
class ParsedItem:
    item_class: str = ""
    rarity: str = ""
    name: str = ""
    base_line: str = ""      # druga linia nagłówka (baza) albo jedyna linia
    item_level: int | None = None
    corrupted: bool = False
    unidentified: bool = False
    stack_size: int | None = None
    sockets: int = 0         # sockety na runy ("Sockets: S S")
    prefixes: int = 0        # z kopii zaawansowanej: ile nagłówków {Prefix …} (mod hybrydowy liczy się raz)
    suffixes: int = 0
    mod_candidates: list[ModLine] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)  # "Physical Damage" -> "58-98 (augmented)"
    raw_text: str = ""

    @property
    def is_unique(self) -> bool:
        return self.rarity.lower() == "unique"

    @property
    def is_gem(self) -> bool:
        return self.rarity.lower() == "gem" or self.item_class.endswith("Gems")

    @property
    def gem_level(self) -> int | None:
        m = re.match(r"\s*(\d+)", self.props.get("Level", ""))
        return int(m.group(1)) if m and self.is_gem else None

    @property
    def is_stackable(self) -> bool:
        return self.rarity.lower() == "currency" or self.stack_size is not None


def to_template(line: str) -> tuple[str, list[float]]:
    line = RANGE_RE.sub("", line)
    values = [float(v) for v in NUM_RE.findall(line)]
    template = NUM_RE.sub("#", line)
    template = re.sub(r"\s+", " ", template).strip()
    return template, values


def strip_markup(line: str) -> str:
    # Opisy z API mają "[Pinned|Pin]" -> "Pin"; w grze tego nie ma, ale nie zaszkodzi
    return re.sub(r"\[([^\]|]+\|)?([^\]]+)\]", r"\2", line)


def parse_item(text: str) -> ParsedItem | None:
    text = text.replace("\r\n", "\n").strip()
    first_lines = text.split("\n")[:3]
    if not any(l.startswith(("Item Class:", "Rarity:")) for l in first_lines):
        return None

    item = ParsedItem(raw_text=text)
    sections = [s.strip("\n") for s in text.split(SEPARATOR)]
    header = [l.strip() for l in sections[0].split("\n") if l.strip()]

    names = []
    for l in header:
        if l.startswith("Item Class:"):
            item.item_class = l.split(":", 1)[1].strip()
        elif l.startswith("Rarity:"):
            item.rarity = l.split(":", 1)[1].strip()
        else:
            names.append(l)
    if len(names) >= 2:
        item.name, item.base_line = names[0], names[1]
    elif names:
        item.name = item.base_line = names[0]

    pending_adv: tuple | None = None
    for section in sections[1:]:
        pending_adv = None  # nagłówek z kopii zaawansowanej działa tylko w swojej sekcji
        for line in section.split("\n"):
            line = line.strip()
            if not line:
                continue
            if line.startswith("Item Level:"):
                item.item_level = int(NUM_RE.findall(line)[0])
                continue
            if line.startswith("Sockets:"):
                item.sockets = len(line.split(":", 1)[1].split())
                continue
            if line.startswith("Stack Size:"):
                nums = NUM_RE.findall(line.replace(",", "").replace("\u00a0", ""))
                item.stack_size = int(float(nums[0])) if nums else None
                continue
            pm = PROP_RE.match(line)
            if pm:
                item.props[pm.group(1)] = pm.group(2)
                continue
            if line == "Corrupted":
                item.corrupted = True
                continue
            if line == "Unidentified":
                item.unidentified = True
                continue
            if line.startswith("{"):
                a, t = ADV_AFFIX_RE.search(line), ADV_TIER_RE.search(line)
                k, n = ADV_KIND_RE.match(line), ADV_NAME_RE.search(line)
                pending_adv = (a.group(1).capitalize() if a else None, int(t.group(1)) if t else None,
                               n.group(1) if n else None, k.group(1).capitalize() if k else None)
                if pending_adv[0] == "Prefix":
                    item.prefixes += 1
                elif pending_adv[0] == "Suffix":
                    item.suffixes += 1
                continue
            # Każda inna linia to "kandydat" na mod. Właściwości ("Energy Shield: 123"),
            # wymagania i tekst fabularny odpadną, bo nie pasują do żadnej statystyki trade.
            category = "explicit"
            m = TAG_RE.search(line)
            if m:
                category = TAG_TO_CATEGORY[m.group(1).lower()]
                line = TAG_RE.sub("", line)
            clean = strip_markup(line)
            # kopia zaawansowana dopisuje do modów bez liczb " — Unscalable Value" (nie ma tego na trade)
            clean = re.sub(r"\s*[—–-]+\s*Unscalable Value\s*$", "", clean)
            template, values = to_template(clean)
            affix, tier, adv_name, adv_kind = pending_adv if pending_adv else (None, None, None, None)
            if affix and affix.lower() == "implicit":
                category = "implicit"
            if adv_kind and category == "explicit" and adv_kind.lower() in ("crafted", "fractured", "desecrated"):
                category = adv_kind.lower()  # gdy linia nie ma taga, a nagłówek mówi np. "Fractured Prefix"
            item.mod_candidates.append(ModLine(raw=clean, template=template, values=values, category=category,
                                               tier=tier, affix=affix, adv_name=adv_name, adv_kind=adv_kind))
            # nagłówek {…} dotyczy też kolejnych linii modu hybrydowego, aż do następnego nagłówka
    return item


# ------------------------------------------------------------------ liczby z właściwości
def _ranges(text: str) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in re.findall(r"(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)", text)]


def _num(text: str | None) -> float | None:
    if not text:
        return None
    m = re.search(r"\d+(?:\.\d+)?", text.replace(",", ""))
    return float(m.group()) if m else None


def _local(item: ParsedItem, cats: tuple[str, ...], pred) -> float:
    """Suma wartości modów z danych kategorii, których szablon spełnia pred (średnia dla 'Adds a to b')."""
    tot = 0.0
    for m in item.mod_candidates:
        if m.category in cats and m.values and pred(m.template):
            tot += m.value if m.template.startswith("Adds") else m.values[0]
    return tot


def weapon_stats(item: ParsedItem, with_runes: bool = True) -> dict[str, float] | None:
    """pDPS / eDPS / DPS jak na trade (pDPS liczone jak przy jakości 20%, tak robi trade).
    with_runes=False odejmuje to, co dodają runy włożone w broń."""
    aps = _num(item.props.get("Attacks per Second"))
    if not aps:
        return None
    phys = sum((a + b) / 2 for a, b in _ranges(item.props.get("Physical Damage", "")))
    ele = sum((a + b) / 2 for k in ("Elemental Damage", "Fire Damage", "Cold Damage", "Lightning Damage")
              for a, b in _ranges(item.props.get(k, "")))
    chaos = sum((a + b) / 2 for a, b in _ranges(item.props.get("Chaos Damage", "")))
    quality = _num(item.props.get("Quality")) or 0.0
    inc = 0.0  # lokalne % increased Physical Damage (też z modów hybrydowych)
    for m in item.mod_candidates:
        if m.template.endswith("#% increased Physical Damage") and m.category == "explicit" and m.values:
            inc += m.values[0]
    if not with_runes:
        r_inc = _local(item, ("rune",), lambda t: t.endswith("#% increased Physical Damage"))
        r_flat = _local(item, ("rune",), lambda t: t == "Adds # to # Physical Damage")
        # wynik = (baza + flat) * (1 + (Q + inc + r_inc)%)  ->  zdejmujemy r_inc, potem flat z runy
        phys = phys * (100 + quality + inc) / (100 + quality + inc + r_inc) - r_flat * (100 + quality + inc) / 100
        ele -= _local(item, ("rune",), lambda t: re.fullmatch(r"Adds # to # (Fire|Cold|Lightning) Damage", t) is not None)
        chaos -= _local(item, ("rune",), lambda t: t == "Adds # to # Chaos Damage")
        phys, ele, chaos = max(phys, 0), max(ele, 0), max(chaos, 0)
    pdps = phys * aps
    q20 = pdps * (100 + 20 + inc) / (100 + quality + inc) if quality < 20 else pdps
    out = {"pdps": round(q20, 1), "pdps_now": round(pdps, 1), "edps": round(ele * aps, 1),
           "cdps": round(chaos * aps, 1), "aps": aps}
    out["dps"] = round(out["pdps"] + out["edps"] + out["cdps"], 1)
    crit = _num(item.props.get("Critical Hit Chance"))
    if crit:
        out["crit"] = crit
    return out


def quality_info(item: ParsedItem) -> tuple[float, float]:
    """(obecne quality, maksymalne quality). Maks = 20 + mody '+#% to Maximum Quality' albo 'Maximum Quality is #%'."""
    q = _num(item.props.get("Quality")) or 0.0
    fixed = [m.values[0] for m in item.mod_candidates if m.values and m.template == "Maximum Quality is #%"]
    if fixed:
        mx = max(fixed)
    else:
        mx = 20.0 + _local(item, ("explicit", "implicit", "fractured", "crafted", "desecrated", "rune", "enchant"),
                           lambda t: t == "#% to Maximum Quality")
    return q, max(q, mx)


DEF_WORD = {"ar": "Armour", "ev": "Evasion", "es": "Energy Shield"}


def _def_inc(word: str):
    # "#% increased Armour", "#% increased Armour and Energy Shield", "#% increased Armour, Evasion and Energy Shield"
    return lambda t: t.startswith("#% increased ") and word in t[len("#% increased "):] and "Damage" not in t \
        and "Recharge" not in t and "Rate" not in t.replace("Evasion Rating", "")


DEF_FLAT = {"ar": "# to Armour", "ev": "# to Evasion Rating", "es": "# to maximum Energy Shield"}


def defence_mod_key(template: str) -> str | None:
    """'ar'/'ev'/'es', gdy mod to lokalna obrona (płaska albo % increased), którą już liczy łączna wartość."""
    for key, word in DEF_WORD.items():
        if template == DEF_FLAT[key] or _def_inc(word)(template):
            return key
    return None


def defence_stats(item: ParsedItem, with_runes: bool = True) -> dict[str, float]:
    """Armour / Evasion / ES / Spirit. with_runes=False zdejmuje to, co dodają runy.
    AR/EV/ES liczone przy maksymalnym quality, tak jak filtry na trade ("includes maximum quality")."""
    out = {}
    q, max_q = quality_info(item)
    for key, prop in (("ar", "Armour"), ("ev", "Evasion Rating"), ("es", "Energy Shield"), ("spirit", "Spirit")):
        v = _num(item.props.get(prop))
        if not v:
            continue
        if not with_runes and key in DEF_WORD:
            w = DEF_WORD[key]
            inc = _local(item, ("explicit", "implicit", "crafted", "fractured", "desecrated"), _def_inc(w))
            r_inc = _local(item, ("rune",), _def_inc(w))
            r_flat = _local(item, ("rune",), lambda t, k=key: t == DEF_FLAT[k])
            v = v * (100 + q + inc) / (100 + q + inc + r_inc) - r_flat * (100 + q + inc) / 100
            v = max(round(v), 0)
        if key in DEF_WORD and max_q > q:
            w = DEF_WORD[key]
            cats = ("explicit", "implicit", "crafted", "fractured", "desecrated") + (("rune",) if with_runes else ())
            inc = _local(item, cats, _def_inc(w))
            v = round(v * (100 + max_q + inc) / (100 + q + inc))
        out[key] = v
    return out


def rune_mods(item: ParsedItem) -> list[ModLine]:
    return [m for m in item.mod_candidates if m.category == "rune"]
