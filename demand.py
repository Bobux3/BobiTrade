"""Popyt na mody: jak często topowe postacie (poe.ninja) mają dany mod na rarze w danym slocie.

Plik data/mod_demand.json można edytować ręcznie (np. dopisać mod albo zmienić gwiazdki
w sekcji "overrides"). Odświeżamy go co jakiś czas z poe.ninja.
"""
from __future__ import annotations

import json
from pathlib import Path

from mod_rating import GREEN, ORANGE, YELLOW, tier_color

DATA = Path(__file__).with_name("data")

# Klasa przedmiotu z gry -> slot/kategoria w danych z poe.ninja
SLOT_BY_CLASS = {
    "Helmets": "Helmet", "Body Armours": "Body Armour", "Gloves": "Gloves", "Boots": "Boots",
    "Rings": "Ring", "Amulets": "Amulet", "Belts": "Belt", "Quivers": "Quiver", "Foci": "Focus",
    "Shields": "Shield", "Bucklers": "Buckler", "Wands": "Wand", "Staves": "Staff",
    "Sceptres": "Sceptre", "Bows": "Bow", "Crossbows": "Crossbow", "Quarterstaves": "Quarterstaff",
    "Spears": "Spear", "One Hand Maces": "One Hand Mace", "Two Hand Maces": "Two Hand Mace",
    "One Hand Swords": "One Hand Sword", "Two Hand Swords": "Two Hand Sword",
    "One Hand Axes": "One Hand Axe", "Two Hand Axes": "Two Hand Axe", "Daggers": "Dagger",
    "Claws": "Claw", "Flails": "Flail", "Talismans": "Talisman",
}

STAR_LEVELS = [(0.40, 3), (0.15, 2), (0.05, 1)]  # udział rarów w slocie, który ma ten mod
BASE_STAR_LEVELS = (0.25, 0.10, 0.04)            # udział bazy wśród rarów w slocie (★★★ / ★★ / ★)
TIER_QUALITY = {GREEN: 1.0, YELLOW: 0.6, ORANGE: 0.3, None: 0.6}
STAR_POINTS = {3: 3.0, 2: 2.0, 1: 1.0, 0: 0.0}


def norm(template: str) -> str:
    return template.replace("+#", "#").strip().lower()


class Demand:
    def __init__(self, path: Path = DATA / "mod_demand.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
        self.meta = {k: v for k, v in raw.items() if k not in ("slots", "overrides", "bases")}
        self.bases: dict[str, dict[str, float]] = raw.get("bases", {})
        self.slots: dict[str, dict[str, float]] = {
            slot: {norm(t): share for t, share in mods.items()} for slot, mods in raw.get("slots", {}).items()}
        # ręczne nadpisania: {"*": {"szablon": gwiazdki}, "Boots": {...}}
        self.overrides: dict[str, dict[str, int]] = {
            slot: {norm(t): int(v) for t, v in mods.items()} for slot, mods in raw.get("overrides", {}).items()}

        try:  # mody "jackpot" (np. tablety), data/jackpots.json
            jp = json.loads((DATA / "jackpots.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            jp = {}
        self.jackpots = {k.lower(): [(norm(e["re"]), int(e["stars"]), e.get("note", "")) for e in v]
                         for k, v in jp.items() if not k.startswith("_")}

    def jackpot(self, item_class: str, template: str) -> tuple[int, str] | None:
        """(gwiazdki, opis) jeśli mod jest na liście jackpotów dla tej klasy (np. 'Tablet')."""
        t = norm(template)
        cls = item_class.lower()
        for key, entries in self.jackpots.items():
            if key in cls:
                for frag, stars, note in entries:
                    if frag in t:
                        return stars, note
        return None

    def base_popularity(self, item_class: str, base: str) -> tuple[int, float, int] | None:
        """(gwiazdki 0-3, udział, wielkość próbki) bazy w slocie wśród rarów topowych postaci."""
        slot = self.slot_for(item_class)
        share = self.bases.get(slot or "", {}).get(base)
        if share is None:
            return None
        stars = 3 if share >= BASE_STAR_LEVELS[0] else 2 if share >= BASE_STAR_LEVELS[1] else 1 if share >= BASE_STAR_LEVELS[2] else 0
        return stars, share, int(self.meta.get("sample_sizes", {}).get(slot) or 0)

    def slot_for(self, item_class: str) -> str | None:
        return SLOT_BY_CLASS.get(item_class)

    def stars(self, item_class: str, template: str) -> tuple[int, float | None]:
        """(gwiazdki 0-3, udział w %) dla modu na tej klasie przedmiotu."""
        slot = self.slot_for(item_class)
        t = norm(template)
        for key in (slot, "*"):
            if key and t in self.overrides.get(key, {}):
                return self.overrides[key][t], None
        share = self.slots.get(slot or "", {}).get(t)
        if share is None:
            return 0, None
        for threshold, stars in STAR_LEVELS:
            if share >= threshold:
                return stars, share
        return 0, share


def item_score(rows: list[tuple[int, int | None, int | None]]) -> float:
    """Ocena 0-10 z listy (gwiazdki, tier, liczba_tierów) dla modów przedmiotu.

    Każdy mod daje punkty = gwiazdki × jakość tieru; 3 najlepsze mody liczą się najbardziej,
    bo za rary płaci się głównie za 2-3 mocne, poszukiwane mody.
    """
    pts = sorted((STAR_POINTS[s] * TIER_QUALITY[tier_color(t, c)] for s, t, c in rows), reverse=True)
    weights = [1.0, 0.9, 0.7, 0.4, 0.25, 0.15]
    total = sum(p * w for p, w in zip(pts, weights))
    max_total = 3.0 * (1.0 + 0.9 + 0.7)  # trzy mody ★★★ w zielonym tierze = 10/10
    return round(min(10.0, 10.0 * total / max_total), 1)
