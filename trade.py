"""Oficjalne trade API PoE2 + kursy walut z poe.ninja.

Zasady (żeby GGG nas nie zablokowało):
- jedno naciśnięcie skrótu = jedno wyszukiwanie (+ max 2 zapytania 'fetch'),
- czytamy nagłówki X-Rate-Limit-* i czekamy/odmawiamy, zanim przekroczymy limit,
- po 429 nie ponawiamy automatycznie, tylko mówimy ile czekać.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import statistics
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path

import requests

from item_parser import ModLine, ParsedItem

API = "https://www.pathofexile.com/api/trade2"
SITE = "https://www.pathofexile.com/trade2/search/poe2"
NINJA = "https://poe.ninja/poe2/api/economy/exchange/current/overview"
NINJA_TYPES = ["Currency", "Fragments", "Runes", "Essences", "Ritual", "Expedition", "Delirium",
               "Breach", "Abyss", "UncutGems", "Idols", "LineageSupportGems", "Verisium"]
USER_AGENT = "poe2-personal-pricecheck/0.1 (narzedzie osobiste)"
CACHE_DIR = Path(__file__).with_name("cache")
RESULT_TTL = 120          # s: ten sam przedmiot/zapytanie w tym czasie nie idzie drugi raz do GGG
WARN_RATIO = 0.8          # ostrzegamy przy 80% któregoś limitu GGG
SEARCH_LOG = CACHE_DIR / "search_log.json"
GEM_PRICES = CACHE_DIR / "gem_prices.json"   # ceny gemów z nagród ekspedycji (Alt+D), ważne GEM_PRICE_TTL
GEM_PRICE_TTL = 12 * 3600
SEARCH_WARN_6H = 70       # GGG ma też nieopisany limit na dłuższy czas: ostrzegamy przy tylu wyszukiwaniach w 6 h
CACHE_MAX_AGE = 24 * 3600   # dane GGG (statystyki, bazy) zmieniają się rzadko
NINJA_MAX_AGE = 2 * 3600    # kursy z poe.ninja: odświeżane co 2 h (div/chaos/ex i tak bierzemy z oficjalnego trade)
OFFICIAL_MAX_AGE = 3600     # oficjalne kursy div/chaos/ex (Bulk Exchange): co godzinę
NINJA_GAP = 1.5             # s przerwy między zapytaniami do poe.ninja (13 typów nie leci naraz)
NINJA_BACKOFF = 30 * 60     # po 429 / błędzie: tyle nie pytamy poe.ninja wcale (używamy starych kursów)

LOCAL_CLASSES = ("Gloves", "Boots", "Body Armours", "Helmets", "Shields", "Foci", "Bucklers",
                 "Wands", "Staves", "Sceptres", "Bows", "Crossbows", "Quarterstaves", "Spears",
                 "One Hand", "Two Hand", "Claws", "Daggers", "Flails", "Talismans")


# Mody "core", których wartości NIE obniżamy przy wyszukiwaniu (poziomy skilli, liczba strzał/pocisków,
# charge'e, sloty). Teksty sprawdzone w /api/trade2/data/stats (2026-12-19).
EXACT_PATTERNS = [re.compile(p, re.I) for p in (
    r"to Level of",                                   # +# to Level of all (Physical) Spell Skills itd.
    r"fire # additional (Arrows?|Projectiles?|Bolts?)",  # Bow Attacks fire # additional Arrows
    r"Chain \+?# times",                               # Projectiles from Spells Chain +# times
    r"Split towards # targets",
    r"^# uses? remaining$",                           # tablety: liczba użyć
    r"to Maximum (Power|Frenzy|Endurance) Charges",
    r"Charm Slot",
    r"increased Movement Speed",                      # buty: progi co 5%, kupujący filtrują pełną wartość
    r"to maximum number of",                          # totemy, Elemental Infusions
    r"^Grants Skill: Level #",
)]
SMALL_INT_EXACT = 5  # małe liczby całkowite (np. +2, +3) też zostają bez obniżania


def is_exact(text: str, value: float | None) -> bool:
    if any(p.search(text) for p in EXACT_PATTERNS):
        return True
    return value is not None and float(value).is_integer() and 0 < abs(value) <= SMALL_INT_EXACT


# Klasa przedmiotu z gry -> kategoria trade (sprawdzone w /api/trade2/data/filters, 2026-12-19)
CATEGORY_BY_CLASS = {
    "Claws": "weapon.claw", "Daggers": "weapon.dagger", "One Hand Swords": "weapon.onesword",
    "One Hand Axes": "weapon.oneaxe", "One Hand Maces": "weapon.onemace", "Spears": "weapon.spear",
    "Flails": "weapon.flail", "Two Hand Swords": "weapon.twosword", "Two Hand Axes": "weapon.twoaxe",
    "Two Hand Maces": "weapon.twomace", "Quarterstaves": "weapon.warstaff", "Talismans": "weapon.talisman",
    "Bows": "weapon.bow", "Crossbows": "weapon.crossbow", "Wands": "weapon.wand", "Sceptres": "weapon.sceptre",
    "Staves": "weapon.staff", "Traps": "weapon.trap", "Helmets": "armour.helmet", "Body Armours": "armour.chest",
    "Gloves": "armour.gloves", "Boots": "armour.boots", "Quivers": "armour.quiver", "Shields": "armour.shield",
    "Foci": "armour.focus", "Bucklers": "armour.buckler", "Amulets": "accessory.amulet", "Belts": "accessory.belt",
    "Rings": "accessory.ring", "Jewels": "jewel", "Life Flasks": "flask.life", "Mana Flasks": "flask.mana",
    "Charms": "flask.charm",
    "Tablet": "map.tablet",
    "Tablets": "map.tablet",
    "Precursor Tablet": "map.tablet",
}


CATEGORY_TEXT = {  # do wyświetlania („Dowolne: …”), nazwy jak na stronie trade
    "Claws": "Claw", "Daggers": "Dagger", "One Hand Swords": "One-Handed Sword", "One Hand Axes": "One-Handed Axe",
    "One Hand Maces": "One-Handed Mace", "Spears": "Spear", "Flails": "Flail", "Two Hand Swords": "Two-Handed Sword",
    "Two Hand Axes": "Two-Handed Axe", "Two Hand Maces": "Two-Handed Mace", "Quarterstaves": "Quarterstaff",
    "Talismans": "Talisman", "Bows": "Bow", "Crossbows": "Crossbow", "Wands": "Wand", "Sceptres": "Sceptre",
    "Staves": "Staff", "Traps": "Trap", "Helmets": "Helmet", "Body Armours": "Body Armour", "Gloves": "Gloves",
    "Boots": "Boots", "Quivers": "Quiver", "Shields": "Shield", "Foci": "Focus", "Bucklers": "Buckler",
    "Amulets": "Amulet", "Belts": "Belt", "Rings": "Ring", "Jewels": "Jewel", "Life Flasks": "Life Flask",
    "Mana Flasks": "Mana Flask", "Charms": "Charm",
    "Tablet": "Tablet", "Tablets": "Tablet", "Precursor Tablet": "Tablet",
}


class RateLimitError(Exception):
    pass


# ---------------------------------------------------------------- rate limit
class RateLimiter:
    """Pilnuje limitów per polityka (search / fetch) na podstawie nagłówków serwera."""

    DEFAULTS = {  # ostrożne wartości startowe (sprawdzone 2026-12-19)
        "search": [(5, 10), (15, 60), (30, 300)],
        "fetch": [(12, 4), (16, 12), (50, 300)],
        "exchange": [(5, 15), (10, 90), (30, 300)],  # Bulk Exchange ma ostrzejsze limity
    }

    def __init__(self):
        self.rules = {k: list(v) for k, v in self.DEFAULTS.items()}
        self.history: dict[str, deque] = defaultdict(deque)
        self.blocked_until = 0.0
        self.lock = threading.Lock()
        self.on_warn = None       # funkcja(str): dymek przy ikonce, gdy zbliżamy się do limitu
        self._last_warn = 0.0

    def wait_turn(self, kind: str, max_wait: float = 8.0):
        with self.lock:
            now = time.time()
            if now < self.blocked_until:
                raise RateLimitError(f"GGG rate limit: wait {int(self.blocked_until - now) + 1} s")
            hist = self.history[kind]
            wait = 0.0
            for max_hits, period in self.rules[kind]:
                recent = [t for t in hist if now - t < period]
                if len(recent) >= max_hits - 1:  # zostawiamy 1 zapas
                    wait = max(wait, period - (now - recent[0]) + 0.2)
            if wait > max_wait:
                raise RateLimitError(f"Too many requests, try again in {int(wait) + 1} s")
        if wait > 0:
            time.sleep(wait)
        with self.lock:
            self.history[kind].append(time.time())
            while len(self.history[kind]) > 200:
                self.history[kind].popleft()

    def warn(self, msg: str, every: float = 60.0):
        now = time.time()
        if self.on_warn and now - self._last_warn >= every:
            self._last_warn = now
            try:
                self.on_warn(msg)
            except Exception:  # noqa: BLE001
                pass

    def update(self, kind: str, resp: requests.Response):
        h = resp.headers
        rules, block = [], 0.0
        worst = (0.0, 0, 0, 0)  # (zajętość, trafienia, limit, okres)
        for scope in ("Ip", "Account"):
            limits = h.get(f"X-Rate-Limit-{scope}")
            state = h.get(f"X-Rate-Limit-{scope}-State")
            if not limits:
                continue
            for lim, st in zip(limits.split(","), (state or "").split(",")):
                max_hits, period, _penalty = map(int, lim.split(":"))
                rules.append((max_hits, period))
                if st:
                    hits, _p, active_penalty = map(int, st.split(":"))
                    if max_hits and hits / max_hits > worst[0]:
                        worst = (hits / max_hits, hits, max_hits, period)
                    if active_penalty > 0:
                        block = max(block, active_penalty)
                    elif hits >= max_hits:
                        block = max(block, period)
        with self.lock:
            if rules:
                self.rules[kind] = rules
            if resp.status_code == 429:
                block = max(block, float(h.get("Retry-After", 60)))
            if block:
                self.blocked_until = max(self.blocked_until, time.time() + block)
        if worst[0] >= WARN_RATIO:
            name = {"search": "search", "fetch": "item", "exchange": "Bulk Exchange"}.get(kind, kind)
            self.warn(f"Close to GGG's {name} limit ({worst[1]}/{worst[2]} in {worst[3]} s). "
                      f"Slow down for a moment to avoid a timeout.")


# ---------------------------------------------------------------- dane
def _cached_json(session: requests.Session, name: str, url: str, max_age: float = CACHE_MAX_AGE) -> dict:
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / name
    if path.exists() and time.time() - path.stat().st_mtime < max_age:
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        r = session.get(url, timeout=20)
        r.raise_for_status()
        data = r.json()
        path.write_text(json.dumps(data), encoding="utf-8")
        return data
    except Exception:
        if path.exists():  # stara kopia lepsza niż nic
            return json.loads(path.read_text(encoding="utf-8"))
        raise


def _ninja_json(session: requests.Session, t: str, url: str) -> dict:
    """poe.ninja oszczędnie: świeża kopia z dysku, a jak trzeba pobrać, to z przerwą między zapytaniami.
    Po 429 albo błędzie sieci przez NINJA_BACKOFF nie pytamy wcale i używamy starych plików."""
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / f"ninja_{t}.json"
    stamp = CACHE_DIR / "ninja_backoff"
    fresh = path.exists() and time.time() - path.stat().st_mtime < NINJA_MAX_AGE
    backing_off = stamp.exists() and time.time() < stamp.stat().st_mtime
    if fresh or (backing_off and path.exists()):
        return json.loads(path.read_text(encoding="utf-8"))
    if backing_off:
        raise RuntimeError("poe.ninja backoff")
    if _ninja_last[0]:
        time.sleep(max(0.0, NINJA_GAP - (time.time() - _ninja_last[0])))
    _ninja_last[0] = time.time()
    try:
        r = session.get(url, timeout=20)
        if r.status_code == 429:
            wait = NINJA_BACKOFF
            try:
                wait = max(wait, int(r.headers.get("Retry-After", 0)))
            except ValueError:
                pass
            raise RuntimeError(f"429, backing off {wait}s") from None
        r.raise_for_status()
        data = r.json()
        path.write_text(json.dumps(data), encoding="utf-8")
        return data
    except Exception:
        stamp.touch()
        until = time.time() + NINJA_BACKOFF
        os.utime(stamp, (until, until))  # znacznik: do kiedy nie pytamy
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        raise


_ninja_last = [0.0]


UNREVEALED_RE = re.compile(r"^Desecrated (Prefix|Suffix)\s*$", re.M)


def unrevealed_count(item) -> int:
    """Ile modów desecrated jeszcze nie odkryto (w kopii z gry: linie "Desecrated Prefix" / "Desecrated Suffix")."""
    return len(UNREVEALED_RE.findall(getattr(item, "raw_text", "") or ""))


USES_STAT = "pseudo.pseudo_number_of_uses_remaining"  # sprawdzone w /api/trade2/data/stats, 2026-12-20
USES_RE = re.compile(r"^\d+ uses? remaining$")
TABLET_MIN_USES = 10  # Bobu: tablety domyślnie od 10 użyć (mniej, gdy tablet ma mniej)


@dataclass
class StatMatch:
    mod: ModLine
    stat_id: str
    text: str
    value: float | None
    negate: bool = False  # "reduced" dopasowane do statystyki "increased"
    alt_ids: tuple = ()   # ten sam tekst pod innym id (np. prefiks i sufiks tabletu): szukamy "którykolwiek"
    fixed_ids: tuple = ()  # id bez "#" w tekście (np. "an additional Shrine"): szukamy samej obecności, bez wartości
    parts: tuple = ()      # mod wieloliniowy: linie z kopii, które składają się na ten jeden mod


# Sumy statystyk (pseudo na trade) - tak szukają kupujący. Id sprawdzone w /api/trade2/data/stats, 2026-12-20.
ELEMENTS = ("Fire", "Cold", "Lightning")
ATTRS = ("Strength", "Dexterity", "Intelligence")
_RES_ONE = re.compile(r"^#% to (Fire|Cold|Lightning) Resistance$")
_RES_TWO = re.compile(r"^#% to (Fire|Cold|Lightning) and (Fire|Cold|Lightning) Resistances$")
_RES_ALL = re.compile(r"^#% to all Elemental Resistances$")
_ATTR_ONE = re.compile(r"^# to (Strength|Dexterity|Intelligence)$")
_ATTR_TWO = re.compile(r"^# to (Strength|Dexterity|Intelligence) and (Strength|Dexterity|Intelligence)$")
_ATTR_ALL = re.compile(r"^# to all Attributes$")
PSEUDO_CATS = ("explicit", "implicit", "fractured", "crafted", "desecrated", "enchant", "rune")


@dataclass
class PseudoMatch:
    """Suma kilku modów jako jeden filtr trade (np. łączny res żywiołów)."""
    stat_id: str
    text: str
    value: float
    covers: list            # ModLine-y, z których powstała suma
    mod: ModLine | None = None
    negate: bool = False

    def __post_init__(self):
        self.mod = ModLine(raw=self.text, template=self.text, values=[self.value], category="pseudo")


def pseudo_matches(item: ParsedItem, with_runes: bool = True) -> list[PseudoMatch]:
    """Sumy liczone tylko wtedy, gdy składają się z >= 2 modów (inaczej wystarczy sam mod)."""
    res = {e: 0.0 for e in ELEMENTS}
    attr = {a: 0.0 for a in ATTRS}
    res_src: list = []
    attr_src: dict[str, list] = {a: [] for a in ATTRS}
    for m in item.mod_candidates:
        if m.category not in PSEUDO_CATS or (m.category == "rune" and not with_runes) or not m.values:
            continue
        v, t = m.values[0], m.template
        if (g := _RES_ONE.match(t)):
            res[g.group(1)] += v
            res_src.append(m)
        elif (g := _RES_TWO.match(t)):
            res[g.group(1)] += v
            res[g.group(2)] += v
            res_src.append(m)
        elif _RES_ALL.match(t):
            for e in ELEMENTS:
                res[e] += v
            res_src.append(m)
        elif (g := _ATTR_ONE.match(t)):
            attr[g.group(1)] += v
            attr_src[g.group(1)].append(m)
        elif (g := _ATTR_TWO.match(t)):
            for a in (g.group(1), g.group(2)):
                attr[a] += v
                attr_src[a].append(m)
        elif _ATTR_ALL.match(t):
            for a in ATTRS:
                attr[a] += v
                attr_src[a].append(m)
    out = []
    if len(res_src) >= 2:
        total = sum(res.values())
        out.append(PseudoMatch("pseudo.pseudo_total_elemental_resistance",
                               f"+{total:g}% total Elemental Resistance", total, res_src))
    for a in ATTRS:
        if len(attr_src[a]) >= 2:
            out.append(PseudoMatch(f"pseudo.pseudo_total_{a.lower()}", f"+{attr[a]:g} total to {a}", attr[a], attr_src[a]))
    return out


@dataclass
class EquipFilter:
    """Filtr z właściwości przedmiotu (equipment_filters na trade): dps, pdps, edps, ar, ev, es, spirit."""
    key: str
    label: str
    value: float
    mod: None = None
    group: str = "equipment_filters"  # ilvl siedzi w type_filters
    exact: bool = False                # ilvl / sockety: bez obniżania %


SUFFIX_RE = re.compile(r" \([A-Za-z][A-Za-z ']*\)$")  # " (Gold Piles)" na końcu tekstu statystyki


def _singular(w: str) -> str:
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if re.search(r"(ss|x|ch|sh)es$", w):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def loose_key(text: str) -> str:
    """Luźne porównanie: same słowa i %, bez liczb, "a"/"an" i liczby mnogiej.
    Gra pisze "Map contains 2 additional Shrines", trade ma "Map contains an additional Shrine"."""
    words = re.findall(r"[a-z]+|%", text.lower())
    return " ".join(_singular(w) for w in words if w not in ("a", "an"))


class StatIndex:
    def __init__(self, stats_json: dict):
        # (kategoria, szablon) -> [(id, tekst, czy_local)]
        self.by_key: dict[tuple[str, str], list[tuple[str, str, bool]]] = defaultdict(list)
        # mody wieloliniowe (głównie unikaty): w grze 2-4 osobne linie, na trade jedna statystyka z "\n"
        self.multi: dict[tuple[str, str], list[tuple[str, str, bool]]] = defaultdict(list)
        self.multi_sizes: set[int] = set()
        for cat in stats_json["result"]:
            for e in cat["entries"]:
                text = e["text"]
                if "\n" in text:
                    lines = [l.strip() for l in text.replace(" (Local)", "").split("\n") if l.strip()]
                    self.multi[(cat["id"], loose_key(" ".join(lines)))].append((e["id"], text, text.endswith("(Local)")))
                    self.multi_sizes.add(len(lines))
                    continue
                local = text.endswith("(Local)")
                key_text = text.replace(" (Local)", "").replace("+#", "#").strip()
                self.by_key[(cat["id"], key_text)].append((e["id"], text, local))
        # Trade dopisuje czasem wyróżnik w nawiasie, którego nie ma w grze, np.
        # "#% increased Gold found in Map (Gold Piles)". Dodajemy wersję bez nawiasu,
        # ale tylko gdy taki tekst nie istnieje już sam (wtedy zostaje dokładny).
        for (cat_id, key_text), cands in list(self.by_key.items()):
            m = SUFFIX_RE.search(key_text)
            if m and (cat_id, key_text[:m.start()]) not in self.by_key:
                self.by_key[(cat_id, key_text[:m.start()])] = list(cands)
        # Luźny klucz (same litery, # i %): łapie ukryte znaki z gry (np. po ikonce w tekście), podwójne spacje itp.
        self.by_loose: dict[tuple[str, str], list[tuple[str, str, bool]]] = defaultdict(list)
        for (cat_id, key_text), cands in self.by_key.items():
            lst = self.by_loose[(cat_id, loose_key(key_text))]
            lst.extend(c for c in cands if c not in lst)

    def match(self, mod: ModLine, item_class: str, is_unique: bool = False) -> StatMatch | None:
        template = mod.template.replace("+#", "#")
        if template.startswith("Grants Skill: Level #"):  # wbudowany skill (różdżki, kostury, berła…)
            cands = self.by_key.get(("skill", template)) or self.by_loose.get(("skill", loose_key(template)))
            if cands:  # zwykłe bazy: wersja bez "unique_" w id, unikaty odwrotnie
                cands = sorted(cands, key=lambda c: ("unique_" in c[0]) != is_unique)
                return StatMatch(mod, cands[0][0], cands[0][1], mod.value, False)
        tries = [(template, False)]
        for a, b in (("reduced", "increased"), ("less", "more"), ("increased", "reduced"), ("more", "less"),
                     ("slower", "faster"), ("faster", "slower"), ("Lose ", "Gain ")):
            if a in template:
                tries.append((template.replace(a, b), True))
        prefer_local = any(c in item_class for c in LOCAL_CLASSES)
        # fractured / crafted / desecrated: najpierw zwykły explicit (szerzej: kupujący chce modu, nie jego pochodzenia)
        cats = ("explicit", mod.category) if mod.category in ("fractured", "crafted", "desecrated") else (mod.category,)
        # gdy w swojej kategorii nic nie ma: trade trzyma czasem mod gdzie indziej
        # (np. "Grants Skill: Unleash" z unikatowego kostura jako explicit, mody reliktów jako sanctum)
        cats += tuple(c for c in ("explicit", "implicit", "sanctum") if c not in cats)
        tries = [(t, n, c) for c in cats for t, n in tries]
        for text, negate, cat in tries:
            cands = self.by_key.get((cat, text)) or self.by_loose.get((cat, loose_key(text)))
            if cands:
                return self._make(mod, cands, negate, prefer_local)
        return None

    def variants(self, text: str) -> list[tuple[str, str]]:
        """Wszystkie warianty modu różniące się ostatnim słowem przed " Map", np. biomy "Map also counts as a X Map"."""
        m = re.match(r"^(.*?\b)an? \w+ Map$", text)
        if not m:
            return []
        rx = re.compile("^" + re.escape(m.group(1)) + r"an? (\w+) Map$")
        out = {(w.group(1), cands[0][0]) for (cat, key_text), cands in self.by_key.items()
               if cat == "explicit" and (w := rx.match(key_text))}
        return sorted(out)

    def match_multi(self, mods: list, item_class: str) -> StatMatch | None:
        """Mod z kilku kolejnych linii (np. "Ignites you inflict spread to other Enemies that" + "stay within ...")."""
        if len(mods) < 2 or len(mods) not in self.multi_sizes:
            return None
        first = mods[0]
        cats = (first.category, "explicit", "implicit") if first.category != "explicit" else ("explicit", "implicit")
        key = loose_key(" ".join(m.template for m in mods))
        for cat in cats:
            cands = self.multi.get((cat, key))
            if cands:
                joined = ModLine(raw=" / ".join(m.raw for m in mods), template=" / ".join(m.template for m in mods),
                                 values=[v for m in mods for v in m.values], category=first.category,
                                 tier=first.tier, affix=first.affix, adv_name=first.adv_name, adv_kind=first.adv_kind)
                prefer_local = any(c in item_class for c in LOCAL_CLASSES)
                sm = self._make(joined, cands, False, prefer_local)
                sm.parts = tuple(mods)
                return sm
        return None

    def _make(self, mod: ModLine, cands, negate: bool, prefer_local: bool) -> StatMatch:
        # lokalne przy broni/pancerzu; wersja z "#" (przyjmuje wartość) przed "an additional"
        cands = sorted(cands, key=lambda c: (c[2] != prefer_local, "#" not in c[1]))
        stat_id, stat_text, _ = cands[0]
        alt = tuple(c[0] for c in cands[1:] if loose_key(c[1]) == loose_key(stat_text) and c[0] != stat_id)
        value = mod.value
        # tekst na trade ma stałe liczby (np. "... up to 100%"): bierzemy tylko wartości z miejsc "#"
        toks = re.findall(r"#|[+-]?\d+(?:\.\d+)?", stat_text.replace("+#", "#"))
        if mod.values and len(toks) == len(mod.values) and any(t != "#" for t in toks):
            vals = [v for t, v in zip(toks, mod.values) if t == "#"]
            value = sum(vals) / len(vals) if vals else None
        elif "#" not in stat_text:
            value = None  # stały tekst: szukamy samej obecności modu
        if value is not None and negate:
            value = -value
        fixed = tuple(c[0] for c in cands if "#" not in c[1] and (c[0] == stat_id or c[0] in alt))
        return StatMatch(mod, stat_id, stat_text, value, negate, alt, fixed)


class Prices:
    """Kursy z poe.ninja: ile Divine'ów jest wart 1 egzemplarz danej waluty."""

    def __init__(self, session: requests.Session, league: str, manual: dict | None = None):
        self.div_value: dict[str, float] = {"divine": 1.0}
        self.by_name: dict[str, tuple[str, float]] = {}
        self.display: dict[str, str] = {}  # nazwa małymi literami -> nazwa jak w grze
        self.error = None
        self.official = False  # True = kurs div/chaos/ex z oficjalnego trade (Bulk Exchange)
        self.loaded_at = time.time()
        for t in NINJA_TYPES:
            url = f"{NINJA}?{urllib.parse.urlencode({'league': league, 'type': t})}"
            try:
                data = _ninja_json(session, t, url)
            except Exception as e:  # noqa: BLE001
                self.error = f"poe.ninja unavailable ({e.__class__.__name__})"
                continue
            names = {i["id"]: i["name"] for i in data.get("items", [])}
            for line in data.get("lines", []):
                self.div_value.setdefault(line["id"], line["primaryValue"])
                if line["id"] in names:
                    self.by_name[names[line["id"]].lower()] = (line["id"], line["primaryValue"])
                    self.display[names[line["id"]].lower()] = names[line["id"]]
        for cur, div in (manual or {}).items():  # ręczne nadpisanie z config.json
            self.div_value[cur] = div

    def convert(self, amount: float, currency: str, target: str) -> float | None:
        if currency not in self.div_value or target not in self.div_value:
            return None
        return amount * self.div_value[currency] / self.div_value[target]


# ---------------------------------------------------------------- klient
@dataclass
class Listing:
    amount: float
    currency: str
    converted: float | None
    indexed: str
    seller: str
    name: str = ""                                   # nazwa + baza z oferty
    ilvl: int | None = None
    mods: list[str] = field(default_factory=list)    # mody explicit/fractured/crafted/desecrated
    corrupted: bool = False
    mod_kinds: list[str] = field(default_factory=list)  # rodzaj każdego modu z `mods`
    implicits: list[str] = field(default_factory=list)
    rarity: str = ""


@dataclass
class ExchangeResult:
    item_id: str                                # id waluty na trade (np. "divine")
    pay: str                                    # czym płacimy (exalted / chaos / divine)
    levels: list[tuple[float, int, int]]        # (cena za 1 szt. w `pay`, sztuk w tej cenie, ofert)
    total: int
    url: str
    skipped: list[tuple[float, int, int]] = field(default_factory=list)  # podejrzanie tanie (odrzucone) progi
    tried: list = field(default_factory=list)  # rynki sprawdzone wcześniej, na których było za mało ofert (oferty w innej walucie)


@dataclass
class SearchResult:
    query_id: str
    total: int
    listings: list[Listing]
    url: str

    def summary(self, n: int = 10):
        vals = [l.converted for l in self.listings[:n] if l.converted is not None]
        if not vals:
            return None
        return {"min": min(vals), "median": statistics.median(vals), "count": len(vals)}


MIN_EXCHANGE_LEVELS = 3  # tyle progów cenowych uznajemy za "są oferty" na danym rynku
OUTLIER_RATIO = 0.5  # próg cenowy tańszy niż połowa ceny odniesienia = podejrzany (fejk / pomyłka)


def filter_outliers(levels: list[tuple[float, int, int]], ref: float | None = None):
    """Odrzuca najtańsze progi, które odstają od reszty rynku (np. Divine za 6c, gdy reszta po 20c+).
    Odniesienie: mediana cen następnych progów, a gdy jest kurs z poe.ninja, niższa z tych dwóch."""
    kept = list(levels)
    skipped = []
    while len(kept) >= 2:
        rest = [p for p, _, _ in kept[1:4]]
        ref_here = statistics.median(rest)
        if ref:
            ref_here = min(ref_here, ref)
        if kept[0][0] < OUTLIER_RATIO * ref_here:
            skipped.append(kept.pop(0))
        else:
            break
    return kept, skipped


class TradeClient:
    def __init__(self, league: str, poesessid: str | None = None, manual_rates: dict | None = None):
        self.league = league
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        if poesessid:
            self.s.cookies.set("POESESSID", poesessid, domain=".pathofexile.com")
        self.limiter = RateLimiter()
        self.stats = StatIndex(_cached_json(self.s, "stats.json", f"{API}/data/stats"))
        self.items = _cached_json(self.s, "items.json", f"{API}/data/items")
        self.base_set = {e["type"] for c in self.items["result"] for e in c["entries"]}
        self.base_types = sorted({e["type"] for c in self.items["result"] for e in c["entries"]
                                  if "name" not in e}, key=len, reverse=True)
        self.manual_rates = manual_rates
        self.prices = Prices(self.s, league, manual_rates)
        self._results: dict = {}  # pamięć wyników: klucz -> (czas, wynik)
        self.official: dict | None = None  # oficjalny kurs z Bulk Exchange (div->chaos, chaos->ex)
        self.official_at = 0.0
        self._search_times = self._load_search_log()

    def check_league(self) -> str | None:
        """Czy liga z ustawień istnieje na trade (1 GET danych, nie wyszukiwanie). Zwraca ostrzeżenie albo None."""
        try:
            data = _cached_json(self.s, "leagues.json", f"{API}/data/leagues", 6 * 3600)
        except Exception:  # noqa: BLE001
            return None  # brak sieci: nie straszymy, wyszukiwanie samo pokaże błąd
        ids = [l.get("id") for l in data.get("result", []) if l.get("realm", "poe2") == "poe2"]
        if ids and self.league not in ids:
            return (f"League \"{self.league}\" doesn't exist on trade (anymore). "
                    f"Pick one in Settings: {', '.join(ids)}.")
        return None

    def refresh_prices(self):
        """Świeże kursy z poe.ninja (wołane w tle co godzinę; do GGG nic nie idzie)."""
        # co 2 h; gdy część kategorii się nie pobrała (np. limit poe.ninja), próbujemy wcześniej (timer co 10 min,
        # a w czasie przerwy po 429 i tak nie idzie żadne zapytanie)
        if time.time() - self.prices.loaded_at < NINJA_MAX_AGE and not self.prices.error:
            return
        fresh = Prices(self.s, self.league, self.manual_rates)
        if fresh.div_value.keys() - {"divine"}:  # tylko gdy coś się udało pobrać
            self.prices = fresh
            self._apply_official()  # oficjalny kurs ma pierwszeństwo przed poe.ninja

    # -- pamięć wyników i licznik wyszukiwań
    def _remembered(self, key):
        hit = self._results.get(key)
        if hit and time.time() - hit[0] < RESULT_TTL:
            return hit[1]
        self._results.pop(key, None)
        return None

    def _remember(self, key, value):
        now = time.time()
        self._results = {k: v for k, v in self._results.items() if now - v[0] < RESULT_TTL}
        self._results[key] = (now, value)

    @staticmethod
    def _load_search_log() -> list[float]:
        try:
            now = time.time()
            return [t for t in json.loads(SEARCH_LOG.read_text("utf-8")) if now - t < 6 * 3600]
        except (OSError, ValueError, TypeError):
            return []

    def _count_search(self):
        now = time.time()
        self._search_times = [t for t in self._search_times if now - t < 6 * 3600] + [now]
        try:
            CACHE_DIR.mkdir(exist_ok=True)
            SEARCH_LOG.write_text(json.dumps(self._search_times), "utf-8")
        except OSError:
            pass
        n = len(self._search_times)
        if n >= SEARCH_WARN_6H:
            self.limiter.warn(f"{n} trade searches in the last 6 h. GGG may limit heavy use for a while, "
                              f"so take it easy for some time.", every=1800)

    # -- pomocnicze
    def resolve_base(self, item: ParsedItem) -> str | None:
        """Baza przedmiotu; dla magicznych/normalnych szukamy nazwy bazy w linii."""
        if item.rarity.lower() in ("rare", "unique") and item.base_line:
            return item.base_line
        line = item.base_line.replace("Superior ", "")
        for bt in self.base_types:  # najdłuższe pierwsze
            if bt in line:
                return bt
        return line or None

    def match_mods(self, item: ParsedItem) -> list[StatMatch]:
        out = []
        cands = item.mod_candidates
        skip = 0
        for i, m in enumerate(cands):
            if skip:
                skip -= 1
                continue
            multi = None
            for n in sorted(self.stats.multi_sizes, reverse=True):  # najpierw najdłuższe
                # tablety: linii "N uses remaining" nie łączymy (osobny filtr pseudo, min 10 użyć)
                if i + n <= len(cands) and not any(USES_RE.match(c.raw) for c in cands[i:i + n]):
                    multi = self.stats.match_multi(cands[i:i + n], item.item_class)
                    if multi:
                        skip = n - 1
                        break
            if multi:
                out.append(multi)
                continue
            if "Tablet" in item.item_class and USES_RE.match(m.raw):  # tablety: liczba użyć (pseudo na trade)
                out.append(StatMatch(m, USES_STAT, "# uses remaining (Tablets)",
                                     min(m.value, TABLET_MIN_USES) if m.value is not None else TABLET_MIN_USES))
                continue
            sm = self.stats.match(m, item.item_class, item.is_unique)
            if sm:
                out.append(sm)
        return out

    def _request(self, kind: str, method: str, url: str, max_wait: float = 8.0, **kw) -> dict:
        self.limiter.wait_turn(kind, max_wait)
        if kind in ("search", "exchange"):
            self._count_search()
        r = self.s.request(method, url, timeout=20, **kw)
        self.limiter.update(kind, r)
        if r.status_code == 429:
            raise RateLimitError(f"GGG rate limit (429), wait {r.headers.get('Retry-After', '60')} s")
        if r.status_code == 403:
            raise RuntimeError("403 from pathofexile.com (Cloudflare?). Try setting POESESSID in config.json")
        if r.status_code >= 400:
            try:
                msg = r.json()["error"]["message"]
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise RuntimeError(f"Trade API {r.status_code}: {msg}")
        return r.json()

    # -- zapytania
    def build_query(self, item: ParsedItem, selected: list[tuple[StatMatch, float | None]],
                    status: str = "online", same_base: bool = False, flags: dict | None = None) -> dict:
        q: dict = {"status": {"option": status}, "stats": [{"type": "and", "filters": []}], "filters": {}}
        base = self.resolve_base(item)
        if item.is_gem:  # gem: dokładnie ten gem (nazwa = typ), bez filtra rzadkości
            q["type"] = item.base_line or item.name
            q["filters"]["type_filters"] = {"filters": {}}
        elif item.is_unique:
            if item.name != item.base_line:  # niezidentyfikowany unikat ma tylko bazę
                q["name"] = item.name
            if base:
                q["type"] = base
            q["filters"]["type_filters"] = {"filters": {"rarity": {"option": "unique"}}}
        else:
            rarity = item.rarity.lower()
            tf = {"rarity": {"option": rarity if rarity in ("magic", "normal") else "nonunique"}}
            category = CATEGORY_BY_CLASS.get(item.item_class)
            if rarity == "normal":
                same_base = True  # biały przedmiot = liczy się tylko baza
            if (same_base or not category) and base in self.base_set:
                q["type"] = base  # dokładnie ta sama baza
            elif category:
                tf["category"] = {"option": category}  # dowolna baza tego typu, np. każda Body Armour
            q["filters"]["type_filters"] = {"filters": tf}
        flags = flags or {}
        misc = {}
        if not item.corrupted:
            misc["corrupted"] = {"option": "false"}
        elif flags.get("corrupted", True):
            misc["corrupted"] = {"option": "true"}
        for k, fid in (("fractured", "fractured_item"), ("desecrated", "desecrated"), ("crafted", "crafted")):
            if flags.get(k):
                misc[fid] = {"option": "true"}
        if unrevealed_count(item):  # niezdjęte mody desecrated: porównujemy tylko z niezdjętymi egzemplarzami
            misc["veiled"] = {"option": "true"}
        if item.unidentified:  # niezidentyfikowany: porównujemy tylko z niezidentyfikowanymi (inaczej cena z gotowych rolli)
            misc["identified"] = {"option": "false"}
        q["filters"]["misc_filters"] = {"filters": misc}
        if flags.get("quality"):  # QUALITY włączone: tylko przedmioty z co najmniej takim quality
            qv = item.props.get("Quality") or ""
            mq = re.search(r"\d+", qv)
            if mq and int(mq.group()) > 0:
                q["filters"].setdefault("type_filters", {"filters": {}})["filters"]["quality"] = {"min": int(mq.group())}
        for sel in selected:
            sm, min_value = sel[0], sel[1]
            max_value = sel[2] if len(sel) > 2 else None  # opcjonalne pole "max"
            if isinstance(sm, EquipFilter):
                eq = q["filters"].setdefault(sm.group, {"filters": {}})["filters"]
                rng = {}
                if min_value is not None:
                    rng["min"] = min_value
                if max_value is not None:
                    rng["max"] = max_value
                if rng:
                    eq[sm.key] = rng
                continue
            f: dict = {"id": sm.stat_id}
            if min_value is not None and min_value < 0:  # mody ujemne: "co najwyżej"
                f["value"] = {"max": min_value}
            elif min_value is not None or max_value is not None:
                f["value"] = {k: v for k, v in (("min", min_value), ("max", max_value)) if v is not None}
            fixed = getattr(sm, "fixed_ids", ())
            if getattr(sm, "alt_ids", ()):  # ten sam mod pod kilkoma id (prefiks/sufiks): wystarczy którykolwiek
                fs = [dict(f, id=i) for i in (sm.stat_id, *sm.alt_ids)]
                q["stats"].append({"type": "count", "value": {"min": 1},
                                   "filters": [{"id": x["id"]} if x["id"] in fixed else x for x in fs]})
                continue
            if sm.stat_id in fixed:
                f = {"id": sm.stat_id}
            q["stats"][0]["filters"].append(f)
        return {"query": q, "sort": {"price": "asc"}}

    def gem_names(self) -> list[str]:
        """Nazwy wszystkich gemów z danych trade (kategoria "gem")."""
        return [e["type"] for c in self.items["result"] if c.get("id") == "gem" for e in c["entries"]]

    def cached_gem_price(self, name: str, level: int) -> tuple[bool, float | None]:
        """(czy jest w pamięci, cena w divine albo None = brak ofert)."""
        try:
            data = json.loads(GEM_PRICES.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return False, None
        hit = data.get(f"{name}|{level}")
        if hit and time.time() - hit[0] < GEM_PRICE_TTL:
            return True, hit[1]
        return False, None

    def gem_price(self, name: str, level: int, status: str) -> float | None:
        """Cena gemu (najtańsza wiarygodna oferta, w divine), nieskorumpowany, poziom >= level. 1 wyszukiwanie,
        wynik zapamiętany na GEM_PRICE_TTL. RateLimitError leci dalej (przerywamy kolejne gemy)."""
        known, price = self.cached_gem_price(name, level)
        if known:
            return price
        misc = {"corrupted": {"option": "false"}}
        if level > 1:
            misc["gem_level"] = {"min": level}
        query = {"query": {"status": {"option": status}, "type": name,
                           "filters": {"misc_filters": {"filters": misc}}},
                 "sort": {"price": "asc"}}
        res = self.search(query, "divine", 10)
        vals = sorted(l.converted for l in res.listings if l.converted is not None)
        while len(vals) >= 3 and vals[0] < OUTLIER_RATIO * statistics.median(vals[1:4]):
            vals.pop(0)
        price = vals[0] if vals else None
        try:
            CACHE_DIR.mkdir(exist_ok=True)
            try:
                data = json.loads(GEM_PRICES.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                data = {}
            now = time.time()
            data = {k: v for k, v in data.items() if now - v[0] < GEM_PRICE_TTL}
            data[f"{name}|{level}"] = [now, price]
            tmp = GEM_PRICES.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, GEM_PRICES)
        except OSError:
            pass
        return price

    def search(self, query: dict, target_currency: str, max_results: int = 20) -> SearchResult:
        key = ("search", json.dumps(query, sort_keys=True), max_results)
        cached = self._remembered(key)
        if cached is not None:  # to samo zapytanie przed chwilą: tylko przeliczamy na wybraną walutę
            for l in cached.listings:
                l.converted = self.prices.convert(l.amount, l.currency, target_currency)
            return cached
        res = self._search(query, target_currency, max_results)
        self._remember(key, res)
        return res

    def _search(self, query: dict, target_currency: str, max_results: int) -> SearchResult:
        league = urllib.parse.quote(self.league)
        data = self._request("search", "POST", f"{API}/search/poe2/{league}", json=query)
        ids, qid = data.get("result", []), data["id"]
        listings: list[Listing] = []
        for i in range(0, min(len(ids), max_results), 10):
            chunk = ",".join(ids[i:i + 10])
            fetched = self._request("fetch", "GET", f"{API}/fetch/{chunk}?query={qid}")
            for r in fetched.get("result", []):
                if not r or not r.get("listing", {}).get("price"):
                    continue
                p = r["listing"]["price"]
                listings.append(Listing(
                    amount=p["amount"], currency=p["currency"],
                    converted=self.prices.convert(p["amount"], p["currency"], target_currency),
                    indexed=r["listing"].get("indexed", ""),
                    seller=(r["listing"].get("account") or {}).get("name", ""),
                    **_listing_item(r.get("item") or {})))
        return SearchResult(qid, data.get("total", 0), listings, f"{SITE}/{league}/{qid}")

    # -- Bulk Exchange (oficjalny trade): waluty, runy, esencje, fragmenty…
    def exchange_id(self, item: ParsedItem) -> str | None:
        if not hasattr(self, "_static_ids"):
            data = _cached_json(self.s, "static.json", f"{API}/data/static")
            self._static_ids = {e["text"].lower(): e["id"] for g in data.get("result", [])
                                for e in g.get("entries", []) if e.get("id") and e["id"] != "sep" and e.get("text")}
        return self._static_ids.get(item.name.lower()) or self._static_ids.get(item.base_line.lower())

    def pick_pay(self, item_id: str, est_div: float | None, wanted: str) -> str:
        """Czym płacimy: Auto -> wg wartości (>=1 div: divine, >=1 chaos: chaos, mniej: exalted)."""
        if wanted == "auto":
            if est_div is None:
                wanted = "exalted"
            elif est_div >= 1:
                wanted = "divine"
            else:
                c = self.prices.convert(est_div, "divine", "chaos")
                wanted = "exalted" if c is not None and c < 1 else "chaos"
        if wanted == item_id:  # nie płacimy walutą za tę samą walutę
            wanted = {"divine": "exalted", "exalted": "chaos", "chaos": "exalted"}.get(item_id, "exalted")
        return wanted

    def exchange_price(self, item: ParsedItem, wanted: str, levels: int = 4) -> ExchangeResult | None:
        item_id = self.exchange_id(item)
        if not item_id:
            return None
        key = ("exchange", item_id, wanted, levels)
        cached = self._remembered(key)
        if cached is not None:
            return cached
        res = self._exchange_price(item, item_id, wanted, levels)
        if res is not None:
            self._remember(key, res)
        return res

    def _exchange_levels(self, pay: str, want: str, max_wait: float = 8.0):
        """Jedno zapytanie do Bulk Exchange: progi cenowe (cena za 1 szt. w `pay`, sztuk, ofert), od najtańszych."""
        league = urllib.parse.quote(self.league)
        q = {"query": {"status": {"option": "online"}, "have": [pay], "want": [want]},
             "sort": {"have": "asc"}, "engine": "new"}
        data = self._request("exchange", "POST", f"{API}/exchange/poe2/{league}", json=q, max_wait=max_wait)
        grouped: dict[float, list[int]] = {}
        for r in (data.get("result") or {}).values():
            for off in (r or {}).get("listing", {}).get("offers", []):
                ex, it = off.get("exchange", {}), off.get("item", {})
                if ex.get("currency") != pay or not it.get("amount"):
                    continue
                price = float(f"{ex['amount'] / it['amount']:.3g}")
                g = grouped.setdefault(price, [0, 0])
                g[0] += int(it.get("stock") or 0)
                g[1] += 1
        return data, [(p, st, n) for p, (st, n) in sorted(grouped.items())]

    def refresh_official_rates(self):
        """Kurs div/chaos/ex z oficjalnego Bulk Exchange (2 zapytania, w tle, najwyżej co godzinę).
        Nadpisuje kursy poe.ninja dla tych trzech walut; reszta (wartości innych walut) zostaje z poe.ninja."""
        if time.time() - self.official_at < OFFICIAL_MAX_AGE:
            return
        try:
            _, div_lv = self._exchange_levels("chaos", "divine", max_wait=0)    # ile chaosów za 1 divine
            _, ex_lv = self._exchange_levels("exalted", "divine", max_wait=0)   # ile exów za 1 divine (najpłynniejszy rynek)
        except RateLimitError:
            return  # limit zajęty przez Twoje sprawdzanie: spróbujemy przy następnym odświeżeniu
        rates = {}
        for cur, lv in (("chaos", div_lv), ("exalted", ex_lv)):
            lv, _ = filter_outliers(lv)
            if len(lv) >= 2:
                rates[cur] = statistics.median(p for p, _, _ in lv[:3])  # sztuk za 1 divine
        if not rates:
            return
        self.official = rates
        self.official_at = time.time()
        self._apply_official()

    def _apply_official(self):
        if not self.official:
            return
        manual = self.manual_rates or {}  # ręczny kurs z config.json zawsze wygrywa
        for cur, per_div in self.official.items():
            if cur in manual or not per_div:
                continue
            ninja = self.prices.div_value.get(cur)
            new = 1 / per_div
            if ninja and not (0.6 < new / ninja < 1.6):
                continue  # podejrzanie daleko od poe.ninja (np. pusty rynek): zostaje kurs z poe.ninja
            self.prices.div_value[cur] = new
            self.prices.official = True
        for k, (cid, _) in list(self.prices.by_name.items()):  # np. "exalted orb" -> ta sama wartość co kurs
            if cid in ("chaos", "exalted", "divine"):
                self.prices.by_name[k] = (cid, self.prices.div_value[cid])

    def _exchange_price(self, item: ParsedItem, item_id: str, wanted: str, levels: int) -> ExchangeResult | None:
        hit = self.prices.by_name.get(item.name.lower())
        est = self.prices.div_value.get(item_id) or (hit[1] if hit else None)
        league = urllib.parse.quote(self.league)
        ref_div = est
        if wanted == "auto":
            # Auto: najpierw rynek za chaosy, przy braku ofert za exy; drogie (>= 1 div) najpierw za divy.
            order = (["divine"] if est and est >= 1 else []) + ["chaos", "exalted"]
        else:  # ręczny wybór: tylko ten rynek
            order = [self.pick_pay(item_id, est, wanted)]
        order = list(dict.fromkeys(c for c in order if c != item_id)) or [self.pick_pay(item_id, est, "auto")]
        best = None
        tried: list[str] = []
        for cur in order:
            data, all_lv = self._exchange_levels(cur, item_id)
            ref = self.prices.convert(ref_div, "divine", cur) if ref_div else None
            lv, skipped = filter_outliers(all_lv, ref)
            url = f"{SITE.replace('/search/', '/exchange/')}/{league}/{data.get('id', '')}"
            res = ExchangeResult(item_id, cur, lv[:levels], data.get("total", 0), url, skipped)
            res.tried = list(tried)
            tried.append(cur)
            if best is None or len(lv) > len(best.levels):
                best = res
            if len(lv) >= MIN_EXCHANGE_LEVELS:
                return res
        return best

    def stackable_price(self, item: ParsedItem, target_currency: str) -> tuple[float, str] | None:
        hit = self.prices.by_name.get(item.name.lower())
        if not hit:
            return None
        cur_id, _ = hit
        val = self.prices.convert(1, cur_id, target_currency)
        return (val, cur_id) if val is not None else None


_MARKUP_PIPE_RE = re.compile(r"\[[^\]|]*\|([^\]]*)\]")   # [ItemRarity|Rarity of Items] -> Rarity of Items
_MARKUP_RE = re.compile(r"\[([^\]|]*)\]")                 # [Quality] -> Quality


def _mod_text(m, kind: str) -> tuple[str, str]:
    """Mod z oferty: trade podaje go jako tekst albo jako słownik z 'description' (z markupem [A|B])."""
    if isinstance(m, dict):
        text = str(m.get("description") or "")
        flags = m.get("flags") or {}
        domain = str(m.get("domain") or "")
        hash_ = str(m.get("hash") or "")
        for k in ("fractured", "desecrated", "crafted"):
            if flags.get(k) or domain == k or hash_.startswith(f"stat.{k}."):
                kind = k
    else:
        text = str(m)
    text = _MARKUP_RE.sub(r"\1", _MARKUP_PIPE_RE.sub(r"\1", text)).strip()
    return text, kind


def _listing_item(it: dict) -> dict:
    """Skrót przedmiotu z oferty do podglądu (tekst od innych graczy: w UI zawsze escapowany)."""
    mods, kinds = [], []
    for key, kind in (("fracturedMods", "fractured"), ("explicitMods", "explicit"),
                      ("desecratedMods", "desecrated"), ("craftedMods", "crafted")):
        for m in it.get(key) or []:
            text, real_kind = _mod_text(m, kind)
            if text and text not in mods:  # ten sam mod bywa w dwóch listach
                mods.append(text); kinds.append(real_kind)
    name = " ".join(x for x in (it.get("name"), it.get("typeLine")) if x)
    return {"name": name, "ilvl": it.get("ilvl"), "mods": mods, "mod_kinds": kinds,
            "implicits": [t for t, _ in (_mod_text(m, "implicit") for m in it.get("implicitMods") or []) if t],
            "rarity": str(it.get("rarity") or ""), "corrupted": bool(it.get("corrupted"))}


def ago(iso: str) -> str:
    m = re.match(r"(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)", iso or "")
    if not m:
        return ""
    t = calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    d = time.time() - t
    if d < 3600:
        return f"{int(d // 60)} min"
    if d < 86400:
        return f"{int(d // 3600)} h"
    return f"{int(d // 86400)} d"
