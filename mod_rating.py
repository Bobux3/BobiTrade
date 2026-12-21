"""Ocena modów: kolor tieru (dane z poe2db.tw) i później gwiazdki przydatności."""
from __future__ import annotations

import json
import math
from pathlib import Path

DATA = Path(__file__).with_name("data")

GREEN, YELLOW, ORANGE = "#8fd18f", "#e6d36a", "#e89a4c"

# Klasa przedmiotu z gry -> klucze klas z poe2db (tarcze mają kilka rodzajów)
CLASS_ALIASES = {
    "Shields": ["Tower_Shields", "Targes", "Crest_Shields"],
    "Body Armour": ["Body_Armours"],
}


class TierTable:
    def __init__(self, path: Path = DATA / "tier_counts.json"):
        self.table: dict[tuple[str, str], dict[str, int]] = {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))["tiers"]
        except Exception:  # noqa: BLE001 - brak pliku = tylko heurystyka
            raw = {}
        for key, classes in raw.items():
            gen, template = key.split("|", 1)
            self.table[(gen, template.lower())] = classes

    def count(self, item_class: str, template: str, affix: str | None) -> int | None:
        keys = CLASS_ALIASES.get(item_class, [item_class.replace(" ", "_")])
        gens = {"Prefix": ["1"], "Suffix": ["2"]}.get(affix or "", ["1", "2"])
        t = template.replace("+#", "#").lower()
        best = None
        for g in gens:
            classes = self.table.get((g, t))
            if not classes:
                continue
            for k in keys:
                if k in classes:
                    best = max(best or 0, classes[k])
        return best


def tier_color(tier: int | None, count: int | None) -> str | None:
    """Zielony = górna 1/3 tierów, żółty = środek, pomarańczowy = dolna 1/3. T1 = najlepszy."""
    if tier is None:
        return None
    if count and count >= tier:
        if tier <= math.ceil(count / 3):
            return GREEN
        if tier <= math.ceil(2 * count / 3):
            return YELLOW
        return ORANGE
    # brak danych o liczbie tierów: prosta heurystyka
    return GREEN if tier <= 2 else YELLOW if tier <= 4 else ORANGE
