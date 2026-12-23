"""Szybka ocena tabletów (Ctrl+G) bez zapytań do trade.

Wagi = "price impact" z poe2way.com/db/tablets: mnożnik ceny tabletu z danym modem, wyliczony
z tysięcy ofert instant buyout. Wynik tabletu = iloczyn mnożników jego modów (+ bonus za znane combo).
Wagi odświeżane raz na dobę jednym zapytaniem do poe2way (w tle); bez sieci zostaje plik z data/.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

from trade import loose_key

POE2WAY = "https://www.poe2way.com/api/"
REFRESH_SECONDS = 24 * 3600
SHOW_SECONDS = 10
LOW_LISTINGS = 40
MAX_PICK = 3               # Ctrl+D na tablecie: szukamy po najwyżej 3 najmocniejszych modach          # mniej ofert = waga mniej pewna (oznaczamy "?")
USES_RE = re.compile(r"(\d+)\s+uses?\s+remaining", re.I)
TYPE_RE = re.compile(r"\b([A-Z][a-z]+) Tablet\b")
BASE_MAX_AGE = 24 * 3600   # cena przeciętnego tabletu danego typu: 1 wyszukiwanie na typ na dobę
# progi w chaosach / divine (cena szacunkowa = cena typowego tabletu tego typu x wynik modów)
SELL_CHAOS = 5.0
GOOD_DIV = 1.0
JACKPOT_DIV = 5.0


def tablet_type(text: str) -> str | None:
    for line in text.replace("\r\n", "\n").split("\n")[:6]:
        if line.startswith("Item Class"):
            continue
        m = TYPE_RE.search(line)
        if m:
            return m.group(1)
    return None


def base_query(ttype: str, status: str) -> dict:
    """Typowy (tani) tablet danego typu z co najmniej 10 użyciami, od najtańszych."""
    return {"query": {"status": {"option": status}, "type": f"{ttype} Tablet",
                      "stats": [{"type": "and", "filters": [
                          {"id": "pseudo.pseudo_number_of_uses_remaining", "value": {"min": 10}}]}],
                      "filters": {"type_filters": {"filters": {"rarity": {"option": "nonunique"}}},
                                  "misc_filters": {"filters": {"corrupted": {"option": "false"}}}}},
            "sort": {"price": "asc"}}


class BasePrices:
    """cache/tablet_bases.json: {typ: {"c": mediana 10 najtańszych w chaosach, "t": czas}}"""

    def __init__(self, root: str):
        self.path = os.path.join(root, "cache", "tablet_bases.json")
        self.busy: set[str] = set()
        try:
            with open(self.path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}

    def get(self, ttype: str | None) -> float | None:
        e = self.data.get(ttype or "")
        return e["c"] if e else None

    def stale(self, ttype: str | None) -> bool:
        e = self.data.get(ttype or "")
        return not e or time.time() - e.get("t", 0) > BASE_MAX_AGE

    def put(self, ttype: str, chaos: float):
        self.data[ttype] = {"c": round(chaos, 2), "t": time.time()}
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)


def price_tier(chaos: float, div: float | None) -> str:
    if div is not None and div >= JACKPOT_DIV:
        return "jackpot"
    if div is not None and div >= GOOD_DIV:
        return "good"
    return "keep" if chaos >= SELL_CHAOS else "vendor"


@dataclass
class ModHit:
    text: str
    x: float
    listings: int


@dataclass
class TabletResult:
    is_tablet: bool
    score: float = 1.0
    verdict: str = ""          # "jackpot" / "keep" / "vendor"
    hits: list[ModHit] = field(default_factory=list)
    combos: list[tuple[str, float]] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    uses: int | None = None
    ttype: str | None = None


class TabletImpact:
    def __init__(self, root: str):
        self.root = root
        self.cache = os.path.join(root, "cache", "tablet_impact.json")
        self.lock = threading.Lock()
        self.data: dict = {}
        self.index: dict[str, str] = {}
        for path in (self.cache, os.path.join(root, "data", "tablet_impact.json")):
            try:
                with open(path, encoding="utf-8") as f:
                    self._use(json.load(f))
                break
            except (OSError, ValueError, KeyError):
                continue

    def _use(self, data: dict):
        index = {}
        for mid, (text, _x, _n) in data["mods"].items():
            index.setdefault(loose_key(text), mid)
        with self.lock:
            self.data, self.index = data, index

    @property
    def updated(self) -> str:
        ts = self.data.get("created")
        return time.strftime("%d.%m", time.localtime(ts / 1000)) if ts else "?"

    # ---------------------------------------------------------------- odświeżanie (1 zapytanie / dobę)
    def needs_refresh(self) -> bool:
        try:
            return time.time() - os.path.getmtime(self.cache) > REFRESH_SECONDS
        except OSError:
            return True

    def refresh(self, session) -> bool:
        """Pobiera aktualne wagi z poe2way. Zwraca True, gdy się udało."""
        q = "?page=tablets&locale=en"
        vals = session.get(POE2WAY + "db-option-values" + q, timeout=20).json()["values"]
        loc = session.get(POE2WAY + "db-game-locale" + q, timeout=20).json()

        def text_of(mid):
            for v in loc.values():
                if isinstance(v, dict) and isinstance(v.get(mid), dict) and v[mid].get("text"):
                    return v[mid]["text"][0]
            return None

        mods = {}
        for mid, m in vals["byMod"].items():
            t = text_of(mid)
            if t:
                mods[mid] = [t, round(float(m["x"]), 2), int(m.get("listings", 0))]
        if len(mods) < 30:  # coś się zmieniło po ich stronie: zostajemy przy starych wagach
            return False
        data = {"source": "poe2way.com/db/tablets", "league": vals.get("league"), "created": vals.get("createdAt"),
                "listings": vals.get("listings"), "mods": mods,
                "sets": [{"mods": s["mods"], "x": round(float(s["x"]), 2), "n": s.get("listings", 0)}
                         for s in vals.get("sets", [])]}
        os.makedirs(os.path.dirname(self.cache), exist_ok=True)
        tmp = self.cache + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, self.cache)
        self._use(data)
        return True

    # ---------------------------------------------------------------- ocena
    @staticmethod
    def active_sets(data: dict, mids) -> list[tuple[list[str], float, float]]:
        """Combo (2, 3 lub więcej modów), które ten tablet ma w całości i które jest warte więcej niż same mody.
        Zwraca (mody, x combo, x / iloczyn modów). Każdy mod liczy się najwyżej w jednym combo."""
        have = {m for m in mids if m}
        cands = []
        for s in data.get("sets", []):
            ids = list(dict.fromkeys(s["mods"]))
            if len(ids) < 2 or not have.issuperset(ids):
                continue
            base = 1.0
            for m in ids:
                base *= max(data["mods"][m][1], 1.0)
            if s["x"] > base:
                cands.append((ids, s["x"], s["x"] / base))
        out, used = [], set()
        for ids, x, gain in sorted(cands, key=lambda c: c[2], reverse=True):
            if used.isdisjoint(ids):
                used.update(ids)
                out.append((ids, x, gain))
        return out

    def evaluate(self, text: str, keep: float = 1.5, jackpot: float = 12.0) -> TabletResult:
        text = text.replace("\r\n", "\n")
        head = "\n".join(text.split("\n")[:4])
        if "Tablet" not in head:
            return TabletResult(is_tablet=False)
        with self.lock:
            data, index = self.data, self.index
        res = TabletResult(is_tablet=True, ttype=tablet_type(text))
        m = USES_RE.search(text)
        res.uses = int(m.group(1)) if m else None
        found: dict[str, ModHit] = {}
        after_affix = False  # kopia zaawansowana: linia zaraz po "{ Prefix/Suffix Modifier ... }" to na pewno mod
        for raw in text.split("\n"):
            line = raw.strip()
            if line.startswith("{"):
                after_affix = "Prefix" in line or "Suffix" in line
                continue
            if line.startswith("--------") or not line or USES_RE.search(line):
                after_affix = False
                continue
            if "(implicit)" in line or line.startswith(("Item Class", "Rarity", "Item Level", "Requires")):
                continue
            mid = index.get(loose_key(line))
            if mid:
                t, x, n = data["mods"][mid]
                found[mid] = ModHit(t, x, n)
            elif after_affix:
                res.unknown.append(line)
            after_affix = False
        score = 1.0
        for h in found.values():
            score *= max(h.x, 1.0)  # słaby mod nie obniża ceny tabletu, po prostu nic nie dodaje
        for ids, x, gain in self.active_sets(data, found):
            score *= gain
            res.combos.append((" + ".join(short(found[m].text, 24) for m in ids), x))
        res.hits = sorted(found.values(), key=lambda h: h.x, reverse=True)
        res.score = score
        res.verdict = "jackpot" if score >= jackpot else "keep" if score >= keep else "vendor"
        return res


    def mod_marks(self, lines: list[str]) -> list[tuple[int, str] | None]:
        """Dla Ctrl+D: (gwiazdki 0-3, opis) dla każdej linii moda tabletu; None = nie znamy moda.
        3 = złoto (≥×3), 2 = zaznaczony (≥×1.25 albo w dobrym combo), 1 = słaby, 0 = nic nie wnosi."""
        with self.lock:
            data, index = self.data, self.index
        mids = [index.get(loose_key(l)) for l in lines]
        in_set = {}
        for ids, x, _gain in self.active_sets(data, mids):
            in_set.update(dict.fromkeys(ids, x))
        # Do wyszukiwania idą tylko mody, które realnie robią cenę: >=x1.25 albo w dobrym combo, najwyżej MAX_PICK
        # najmocniejszych. Reszta (esencje, strongboxy itp.) zostaje odznaczona, bo tylko zawęża rynek.
        effs = {mid: max(data["mods"][mid][1], in_set.get(mid, 0)) for mid in mids if mid}
        picked = sorted((m for m, e in effs.items() if e >= 1.25), key=lambda m: effs[m], reverse=True)[:MAX_PICK]
        out = []
        for mid in mids:
            if not mid:
                out.append(None)
                continue
            _t, x, n = data["mods"][mid]
            combo = in_set.get(mid)
            eff = effs[mid]
            stars = 3 if eff >= 3 else 2 if eff >= 1.25 else 1 if eff >= 1.08 else 0
            if stars >= 2 and mid not in picked:
                stars = 1  # dobry, ale poza najmocniejszymi: nie zaznaczamy
            note = f"poe2way price impact ×{x:.2f} ({n} offers)"
            if combo:
                note += f" · ★ combo ×{combo:.1f} with the other mod(s)"
            if stars == 0:
                note += " · usually adds nothing to the price"
            out.append((stars, note))
        return out


def short(text: str, n: int = 38) -> str:
    t = re.sub(r"\s*in Map\b", "", re.sub(r"\(([\d.]+)–([\d.]+)\)", r"\1-\2", text))
    return t if len(t) <= n else t[: n - 1] + "…"


# ---------------------------------------------------------------- okienko przy kursorze
VERDICT = {"jackpot": ("JACKPOT", "#ffffff", QColor(40, 30, 60, 240)),
           "good": ("GOOD", "#7dff8a", QColor(12, 40, 16, 240)),
           "keep": ("SELL", "#ffd24a", QColor(44, 36, 8, 240)),
           "vendor": ("VENDOR", "#ff6b6b", QColor(48, 12, 12, 240))}


WAYSTONE_TIER_RE = re.compile(r"(?:Waystone Tier:\s*|\(Tier\s*)(\d+)", re.I)
WAYSTONE_TAG_RE = re.compile(r"\((implicit|enchant|rune|crafted)\)\s*$", re.I)
WAYSTONE_GOOD, WAYSTONE_OK, WAYSTONE_MIN_TIER = 8, 6, 15  # progi Bobu: 8 modów zielony, 6 żółty, < T15 czerwony


@dataclass
class WaystoneResult:
    is_waystone: bool
    tier: int | None = None
    mods: list[str] = field(default_factory=list)
    corrupted: bool = False
    unidentified: bool = False
    unrevealed: int = 0  # niezdjęte mody desecrated: liczą się jako mody

    @property
    def count(self) -> int:
        return len(self.mods) + self.unrevealed

    @property
    def verdict(self) -> str:
        if self.unidentified:
            return "unid"
        if self.tier is not None and self.tier < WAYSTONE_MIN_TIER:
            return "low"
        n = self.count
        return "good" if n >= WAYSTONE_GOOD else "ok" if n >= WAYSTONE_OK else "low"


class WaystoneMods:
    """Liczy mody Waystone'a: każdy mod ma jedną "główną" linię (reszta to ukryte nagrody)."""

    def __init__(self, root: str):
        try:
            with open(os.path.join(root, "data", "waystone_count.json"), encoding="utf-8") as f:
                self.keys = {loose_key(t) for t in json.load(f)["mods"]}
        except (OSError, ValueError, KeyError):
            self.keys = set()

    def evaluate(self, text: str) -> WaystoneResult:
        lines = [l.strip() for l in text.replace("\r\n", "\n").split("\n")]
        if not any(l.startswith("Item Class:") and "Waystone" in l for l in lines[:2]):
            return WaystoneResult(False)
        res = WaystoneResult(True, corrupted=any(l == "Corrupted" for l in lines),
                             unidentified=any(l == "Unidentified" for l in lines))
        for l in lines[:12]:
            m = WAYSTONE_TIER_RE.search(l)
            if m:
                res.tier = int(m.group(1))
                break
        for l in lines:
            if not l or l.startswith("{") or WAYSTONE_TAG_RE.search(l):
                continue
            if re.match(r"(Desecrated|Unrevealed) (Prefix|Suffix|Modifier)\b", l):
                res.unrevealed += 1
            elif loose_key(l) in self.keys:
                res.mods.append(l)
        return res


WAYSTONE_VERDICT = {"good": ("GOOD", "#7dff8a", QColor(12, 40, 16, 240)),
                    "ok": ("OK", "#ffd24a", QColor(44, 36, 8, 240)),
                    "low": ("WEAK", "#ff6b6b", QColor(48, 12, 12, 240)),
                    "unid": ("UNIDENTIFIED", "#e8dcc0", QColor(30, 26, 20, 240))}


class TabletPopup(QWidget):
    """Mała plakietka obok kursora. Nie przechwytuje myszy; znika po kolejnym klawiszu / kliknięciu."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("BobiTrade tablet")
        self.lines: list[tuple[str, str]] = []
        self.title, self.color, self.bg, self.rainbow = "", "#fff", QColor(0, 0, 0, 230), False
        self.timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.watch = QTimer(self, interval=60, timeout=self._watch_input)
        self._held: set[int] = set()
        try:
            import ctypes
            self._key_down = lambda vk, f=ctypes.windll.user32.GetAsyncKeyState: bool(f(vk) & 0x8000)
        except Exception:  # nie-Windows
            self._key_down = None
        self.big = QFont("Segoe UI", 13, QFont.Bold)
        self.small = QFont("Segoe UI", 9)

    def show_result(self, res: TabletResult, pos, updated: str, price: str | None = None, tier: str | None = None,
                    note: str = ""):
        if not res.is_tablet:
            self.title, self.color, self.bg, self.rainbow = "Not a tablet / waystone", "#e8dcc0", QColor(14, 11, 8, 230), False
            self.lines = [("Hover a Tablet or Waystone and press the key again.", "#a89a80")]
        else:
            verdict = tier or res.verdict
            label, self.color, self.bg = VERDICT[verdict]
            self.rainbow = verdict == "jackpot"
            self.title = f"{label}   ≈ {price}" if price else f"{label}   ×{res.score:.1f}"
            self.lines = []
            if price:
                self.lines.append((f"mods ×{res.score:.1f} on a typical {res.ttype} Tablet", "#a89a80"))
            if note:
                self.lines.append((note, "#a89a80"))
            for c, x in res.combos:
                self.lines.append((f"★ combo ×{x:.1f}: {c}", "#ffd24a"))
            for h in res.hits[:4]:
                col = "#ffd24a" if h.x >= 2 else "#d8ccb0" if h.x >= 1.15 else "#8a8070"
                self.lines.append((f"×{h.x:.2f}  {short(h.text)}" + ("  (few offers)" if h.listings < LOW_LISTINGS else ""), col))
            if not res.hits:
                self.lines.append(("No known mods (white tablet?)", "#8a8070"))
            if res.unknown:
                self.lines.append((f"? {len(res.unknown)} mod(s) not in the data", "#8a8070"))
            foot = f"weights poe2way {updated}"
            if res.uses is not None:
                foot = f"{res.uses} uses · " + foot
                if res.uses < 10:
                    self.lines.append((f"⚠ only {res.uses} uses left: worth less", "#ff9b4a"))
            self.lines.append((foot, "#6f6656"))
        self._place(pos)

    def show_error(self, pos):
        self.title, self.color, self.bg, self.rainbow = "Rating failed", "#ff6b6b", QColor(48, 12, 12, 240), False
        self.lines = [("App error, details are in price-checker.log", "#a89a80")]
        self._place(pos)

    def show_waystone(self, res: WaystoneResult, pos):
        label, self.color, self.bg = WAYSTONE_VERDICT[res.verdict]
        self.rainbow = False
        n = res.count
        self.title = (label if res.unidentified else f"{label}   {n} mod{'s' if n != 1 else ''}") + (
            f" · T{res.tier}" if res.tier else "")
        self.lines = []
        if res.unidentified:
            self.lines.append(("Mods are hidden: identify it to count them", "#a89a80"))
        if res.unrevealed:
            self.lines.append((f"incl. {res.unrevealed} unrevealed (desecrated) mod{'s' if res.unrevealed > 1 else ''}",
                               "#d58ad5"))
        if res.tier is not None and res.tier < WAYSTONE_MIN_TIER:
            self.lines.append((f"Tier {res.tier}: below T{WAYSTONE_MIN_TIER}", "#ff9b4a"))
        self.lines.append((f"{WAYSTONE_GOOD}+ mods = good · {WAYSTONE_OK}-{WAYSTONE_GOOD - 1} = ok · fewer = weak",
                           "#6f6656"))
        if res.corrupted:
            self.lines.append(("Corrupted", "#d85a5a"))
        self._place(pos)

    def _place(self, pos):
        fb, fs = QFontMetrics(self.big), QFontMetrics(self.small)
        w = max([fb.horizontalAdvance(self.title)] + [fs.horizontalAdvance(t) for t, _ in self.lines]) + 28
        h = fb.height() + 14 + len(self.lines) * (fs.height() + 2) + 8
        self.resize(int(w), int(h))
        self.move(pos.x() + 22, pos.y() + 22)
        self.show()
        self.raise_()
        self.update()
        self.timer.start(SHOW_SECONDS * 1000)
        if self._key_down:
            self._held = {vk for vk in range(0x01, 0xFF) if self._key_down(vk)}
            self.watch.start()

    def hideEvent(self, e):
        self.watch.stop()
        super().hideEvent(e)

    def _watch_input(self):
        down = {vk for vk in range(0x01, 0xFF) if self._key_down(vk)}
        self._held &= down
        if down & {0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5}:  # Ctrl / Alt = skróty apki
            return
        if down - self._held:
            self.hide()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(1, 1, self.width() - 2, self.height() - 2)
        if self.rainbow:
            g = QLinearGradient(0, 0, self.width(), 0)
            for i, c in enumerate(("#ff5050", "#ffb347", "#fff35c", "#6dff8a", "#5cc8ff", "#b47dff")):
                g.setColorAt(i / 5, QColor(c))
            pen = QPen(g, 3)
        else:
            pen = QPen(QColor(self.color), 2)
        p.setPen(pen)
        p.setBrush(self.bg)
        p.drawRoundedRect(box, 7, 7)
        p.setFont(self.big)
        fb = QFontMetrics(self.big)
        if self.rainbow:
            g = QLinearGradient(12, 0, 12 + fb.horizontalAdvance(self.title), 0)
            for i, c in enumerate(("#ff5050", "#ffb347", "#fff35c", "#6dff8a", "#5cc8ff", "#b47dff")):
                g.setColorAt(i / 5, QColor(c))
            p.setPen(QPen(g, 1))
        else:
            p.setPen(QColor(self.color))
        p.drawText(QRectF(12, 6, self.width() - 24, fb.height() + 4), Qt.AlignLeft | Qt.AlignVCenter, self.title)
        p.setFont(self.small)
        fs = QFontMetrics(self.small)
        y = fb.height() + 12
        for text, col in self.lines:
            p.setPen(QColor(col))
            p.drawText(QRectF(12, y, self.width() - 24, fs.height() + 2), Qt.AlignLeft | Qt.AlignVCenter, text)
            y += fs.height() + 2
        p.end()
