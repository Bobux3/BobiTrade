"""PoE2 price checker: Ctrl+D na przedmiocie w grze -> okienko z cenami."""
from __future__ import annotations

import ctypes
import html
import json
import math
import os
import collections
import copy
import re
import statistics
import urllib.parse
import sys
import threading
import time
import traceback
from pathlib import Path

import keyboard
import pyperclip
from PySide6.QtCore import QSize, QDir, QEvent, QLockFile, QObject, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QIcon, QPixmap, QCursor, QDesktopServices, QFontMetrics, QGuiApplication, QKeySequence, QColor, QPainter, QPen, QShortcut, QTextDocument, QValidator
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGraphicsScene,
                               QGraphicsView, QGridLayout, QHBoxLayout,
                               QLabel, QMessageBox, QProxyStyle, QPushButton, QSizePolicy, QStyle,
                               QStyleOptionButton, QScrollArea, QSystemTrayIcon, QToolTip, QVBoxLayout,
                               QWidget)

from item_parser import (RANGE_RE, ParsedItem, defence_mod_key, defence_stats, parse_item, quality_info, rune_mods,
                         weapon_stats)
from demand import TIER_QUALITY, Demand, item_score
from mod_rating import TierTable, tier_color
from settings import APP_VERSION, SettingsDialog, Tray
import reward_prices
import rune_check
import tablet_check
from trade import (unrevealed_count, OUTLIER_RATIO, CATEGORY_BY_CLASS, CATEGORY_TEXT, TABLET_MIN_USES, USES_STAT, EquipFilter, RateLimitError,
                   TradeClient, ago, is_exact, pseudo_matches)

ROOT = Path(__file__).parent
html_escape = html.escape  # w on_item jest zmienna lokalna "html", więc alias
CONFIG_PATH = ROOT / "config.json"
DEFAULT_CONFIG = {
    "league": "Conquerors of Wraeclast",
    "hotkey": "ctrl+d",
    "wiki_hotkey": "alt+w",           # strona przedmiotu na poe2db.tw ("" = wyłączone)
    "reward_hotkey": "alt+d",         # ceny nagród ekspedycji (zdjęcie ekranu + OCR, ceny z poe.ninja)
    "rune_hotkey": "alt+f",           # ocena run w Runeshape Combinations (zdjęcie ekranu + rozpoznanie ikon)
    "tablet_hotkey": "ctrl+g",        # szybka ocena: tablety (wagi poe2way) i Waystone'y (liczba modów), bez trade
    "tablet_keep": 1.5,               # mnożnik ceny od którego tablet jest "KEEP / SELL"
    "tablet_jackpot": 12.0,           # ... i "JACKPOT"
    "whole_amounts": False,           # bez ułamków: 8.5 c -> w exaltach, (8.5 c) obok
    "display_currency": "auto",       # auto / chaos / exalted / divine
    "only_in_game": True,             # skrót działa tylko gdy PoE2 jest aktywnym oknem
    "game_window_title": "Path of Exile 2",
    "min_value_percent": 90,          # filtr modu = 90% wartości z przedmiotu
    "auto_search_tablets": True,      # tablety: od razu szukaj po dobrych modach (wagi poe2way)
    "auto_search_rares": False,       # rary: od razu szukaj z modami zaznaczonymi wg popytu
    "same_base": False,               # False = dowolna baza tego typu (np. każda Body Armour)
    "min_worth_listing_chaos": 1.0,   # poniżej tej ceny (w chaosach) "nie warto wystawiać"
    "status": "securable",            # securable = tylko Instant Buyout (handel asynchroniczny)
    "config_version": 5,
    "poesessid": "",                  # zwykle niepotrzebne; NIGDY nikomu nie podawaj
    "window_pos": None,               # [x, y] gdy okienko przypięte w jednym miejscu
    "show_market_items": False,       # pod ceną: podgląd przedmiotów z rynku (mody, ilvl)
    "show_price_list": False,         # pod ceną: lista 10 najtańszych cen (rozwijana strzałką)
    "pseudo_totals": True,            # łączne resy / atrybuty jako jeden filtr (jak szukają kupujący)
    "market_items_count": 5,          # ile przedmiotów w podglądzie
    "manual_rates": {},
               # np. {"chaos": 0.046} gdy poe.ninja nie działa
}
DPS_MOD_RE = re.compile(r"^Adds # to # (Physical|Fire|Cold|Lightning|Chaos) Damage$|"
                        r"^#% increased Physical Damage$|^#% increased Attack Speed$", re.I)
AFFIX_CATS = ("explicit", "fractured", "crafted", "desecrated")  # prawdziwe prefiksy/sufiksy
MOD_KINDS = {  # kolor + skąd się bierze mod (podpowiedź po najechaniu)
    "implicit": ("#8fa9ff", "IMPLICIT", "Implicit: built into the item base."),
    "rune": ("#88b4ff", "RUNE", "From a rune / soul core / idol in a socket. It can be swapped out."),
    "enchant": ("#b8e0ff", "ENCHANT", "Enchant, e.g. from corruption (Vaal Orb)."),
    "crafted": ("#c9b8ff", "CRAFTED", "Crafted: added by crafting, not rolled."),
    "fractured": ("#e0c080", "FRACTURED", "Fractured: locked for good, no currency can change it "
                                           "(e.g. Fracturing Orb). Makes the base more valuable for crafting."),
    "desecrated": ("#d58ad5", "DESECRATED", "Desecrated: mod from the Abyss mechanic (desecrated currency)."),
    "pseudo": ("#e8c66a", "TOTAL", "Sum of several mods on this item, searched as one total (trade pseudo stat),\n"
                                    "the way buyers search. The single mods it counts are unchecked below.\n"
                                    "You can turn totals off in Settings > Search."),
    "skill": ("#9fd7ff", "SKILL", "Skill granted by the item. Its level has a big effect on price, so it is searched exactly."),
}
LOCK_TIP = ("Key mod: searched at exactly this value, never lowered by the \"Mods at\" %.\n"
            "Applies to e.g. skill levels, additional projectiles, charges and small numbers (up to 5),\n"
            "where even 1 point less is a completely different item.")
BADGE = "<span style='color:{c};border:1px solid {c};font-weight:bold;font-size:10px'>&nbsp;{t}&nbsp;</span>"
CURRENCIES = [("auto", "Auto"), ("chaos", "Chaos"), ("exalted", "Exalted"), ("divine", "Divine")]
SHORT = {"chaos": "c", "exalted": "ex", "divine": "div"}

# ---- wymiary (wszystko liczone z jednego miejsca, żeby kolumny się zgadzały)
WIN_W = 500           # domyślna szerokość okienka
WIN_W_MIN = 160       # najwęższe okienko (wtedy wszystko pomniejszone)
LAYOUT_W_MIN = 360    # poniżej tej szerokości treść już się nie skraca, tylko całość jest pomniejszana
WIN_W_MAX = 1000
MCARD_GAP = 6          # odstęp między ramkami przedmiotów z rynku
MCARD_MAX_H = 430
MCARD_PAD_H = 16       # ramka + padding ramki (góra i dół) + zapas      # powyżej tego podgląd rynku dostaje suwak
PANEL_MARGIN = 14
SCROLLBAR_W = 12
COL_CHECK = 22      # kwadracik checkboxa + odstęp
COL_LOCK = 16       # kłódka modu kluczowego (po prawej od nazwy modu)
COL_STARS = 30
COL_TIER = 26
COL_SPIN = 35      # pole min i pole max (każde): liczba 3-cyfrowa + minimalny zapas
NO_MAX = -99999    # wartość pola max = brak górnej granicy
ROW_SPACING = 4
ROW_H = 26
LABEL_W = (WIN_W - 2 * PANEL_MARGIN - SCROLLBAR_W - COL_CHECK - COL_LOCK - COL_STARS - COL_TIER - COL_SPIN
           - 4 * ROW_SPACING - 6)

SERIF = "'Palatino Linotype', 'Book Antiqua', Georgia, serif"
RARITY_COLORS = {"rare": "#f5d46a", "unique": "#d9853b", "magic": "#8e9bff", "normal": "#d6d2c4",
                 "currency": "#c9b98f", "gem": "#3fc9b5"}

STYLE = f"""
QWidget#panel {{
  background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(30,23,16,242), stop:1 rgba(12,10,8,242));
  border: 2px solid qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #b8893c, stop:0.5 #5e4520, stop:1 #b8893c);
  border-radius: 4px; }}
QLabel, QCheckBox {{ color: #e6dcc4; font-size: 13px; }}
QLabel#title {{ font-family: {SERIF}; font-size: 17px; font-weight: bold; }}
QLabel#dim {{ color: #9c8e72; font-size: 11px; }}
QLabel#orn {{ color: #7d6130; font-size: 10px; }}
QLabel#stats {{ background: rgba(0,0,0,70); border: 1px solid #3d2f1a; border-radius: 3px; padding: 4px 8px; }}
QPushButton {{ font-family: {SERIF}; font-size: 13px; color: #f0e2c0; padding: 4px 12px; border-radius: 3px;
  border: 1px solid #8a6a32;
  background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4a3820, stop:1 #261b0e); }}
QPushButton:hover {{ border-color: #d9a94e;
  background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #5c4527, stop:1 #2e2111); }}
QPushButton:pressed {{ background: #1c140a; }}
QPushButton:disabled {{ color: #7a6c55; border-color: #4a3a20; }}
QPushButton#pin, QPushButton#close {{ padding: 2px; font-family: 'Segoe UI'; }}
QPushButton#pin:checked {{ background: #6b4a1a; border-color: #d9a94e; }}
QComboBox, QDoubleSpinBox {{ background: #15100a; color: #f0e2c0; border: 1px solid #5e4520;
  border-radius: 3px; padding: 2px 6px; min-height: 20px; }}
QComboBox:hover, QDoubleSpinBox:focus {{ border-color: #b8893c; }}
QDoubleSpinBox#val {{ padding: 1px 2px; }}
QComboBox QAbstractItemView {{ background: #1a130b; color: #f0e2c0; selection-background-color: #5c4527;
  border: 1px solid #8a6a32; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 1px solid #8a6a32; border-radius: 2px;
  background: #120d08; }}
QCheckBox::indicator:checked {{ background: qradialgradient(cx:0.5, cy:0.5, radius:0.6, fx:0.5, fy:0.5,
  stop:0 #ffe08a, stop:0.6 #d9a94e, stop:1 #8a6a32); }}
QCheckBox::indicator:hover {{ border-color: #ffd27a; }}
QLabel#card {{ border: 1px solid #c8913a; border-radius: 4px; padding: 8px 12px;
  background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3d2c12, stop:0.6 #23190c, stop:1 #2e2010); }}
QPushButton#basechip {{ font-family: 'Segoe UI'; font-size: 12px; padding: 2px 10px; border-radius: 10px;
  color: #d8c9a6; border: 1px solid #5e4520; background: rgba(0,0,0,90); }}
QLabel#excchip {{ font-family: 'Segoe UI'; font-size: 10px; font-weight: bold; padding: 0px 6px; border-radius: 7px;
  color: #ffb070; border: 1px solid #c8662a; background: rgba(80,30,5,140); }}
QPushButton#basechip:hover {{ border-color: #d9a94e; color: #ffe08a; }}
QPushButton#basechip[on="true"] {{ color: #ffe08a; border-color: #d9a94e;
  background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4a3820, stop:1 #261b0e); }}
QScrollArea, QWidget#mods {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: #120d08; width: {SCROLLBAR_W - 4}px; margin: 0; border-radius: 4px; }}
QScrollBar::handle:vertical {{ background: #6b5228; border-radius: 4px; min-height: 20px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QLabel#mcard {{ background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #17120c, stop:1 #0c0a08);
    border: 1px solid #5e4520; border-radius: 4px; padding: 5px 6px; }}
QScrollArea#marketscroll, QWidget#marketinner {{ background: transparent; }}
QToolTip {{ background: #1a130b; color: #f0e2c0; border: 1px solid #8a6a32; padding: 4px; }}
"""


# Motywy kolorystyczne okna wg rzadkości: podmieniamy złote kolory z STYLE na odcienie danej rzadkości.
_THEME_KEYS = ["rgba(30,23,16,242)", "rgba(12,10,8,242)", "#b8893c", "#5e4520", "#8a6a32", "#d9a94e", "#c8913a",
               "#7d6130", "#3d2c12", "#23190c", "#2e2010", "#4a3820", "#261b0e", "#5c4527", "#2e2111", "#ffe08a"]
THEMES = {
    "magic": ["rgba(16,20,34,242)", "rgba(7,9,16,242)", "#5a7fd6", "#24345e", "#3e5694", "#86a6ff", "#5a7fd6",
              "#3e5694", "#16223f", "#0e1424", "#141c33", "#223257", "#101830", "#2b3f6b", "#141e38", "#c4d4ff"],
    "normal": ["rgba(26,26,26,242)", "rgba(10,10,10,242)", "#9a9a9a", "#3c3c3c", "#6a6a6a", "#d0d0d0", "#9a9a9a",
               "#5e5e5e", "#2a2a2a", "#161616", "#202020", "#3a3a3a", "#1c1c1c", "#484848", "#242424", "#ffffff"],
    "unique": ["rgba(34,18,10,242)", "rgba(14,8,5,242)", "#d06a2c", "#5a2a12", "#8f4b22", "#f08f4c", "#d06a2c",
               "#8f4b22", "#3f1d0b", "#220f06", "#301609", "#4c2912", "#27130a", "#5e3318", "#2f170a", "#ffc58f"],
}


def themed_style(rarity: str) -> str:
    colors = THEMES.get(rarity.lower())
    if not colors:
        return STYLE  # rare, waluta, gemy: złoty
    out = STYLE
    for old, new in zip(_THEME_KEYS, colors):
        out = out.replace(old, new)
    return out


# Ramki przedmiotów z rynku: kolory jak w grze, czcionka i tło z aplikacji.
MCARD_RARITY = {"Unique": ("#e0884a", "#2a1408"), "Rare": ("#e8d36a", "#241d08"),
                "Magic": ("#8fa8ff", "#10172c"), "Normal": ("#c8c8c8", "#1c1c1c")}
MCARD_MOD = {"explicit": "#8fa8ff", "fractured": "#c8a96e", "desecrated": "#b98ae6", "crafted": "#b8daf2"}


def market_card_html(l, price_html: str, when: str, best: bool) -> str:
    """Jedna oferta jako mały tooltip z PoE. Tekst pochodzi od innych graczy: zawsze escapowany."""
    fg, bg = MCARD_RARITY.get(l.rarity, MCARD_RARITY["Rare"])
    e = html.escape
    sep = "<div style='color:#4a3c26;font-size:8px'>━━━━━━ ◆ ━━━━━━</div>"
    price_c = "#f0b85a" if best else "#e8dcc0"
    out = [f"<table width='100%' cellspacing='0' cellpadding='0'><tr>"
           f"<td style='color:{price_c};font-size:13px'><b>{price_html}</b></td>"
           f"<td align='right' style='color:#7d7262;font-size:10px'>{e(when)}</td></tr></table>",
           f"<table width='100%' cellspacing='0' cellpadding='3'><tr><td align='center' bgcolor='{bg}' "
           f"style=\"color:{fg};font-family:{SERIF};font-size:12px\"><b>{e(l.name) or '—'}</b></td></tr></table>"]
    if l.ilvl:
        out.append(f"<div style='color:#7d7262;font-size:10px'>Item Level {int(l.ilvl)}</div>")
    if l.implicits:
        out.append(sep)
        out += [f"<div style='color:#a0b0d8;font-size:11px'>{e(m)}</div>" for m in l.implicits]
    if l.mods:
        out.append(sep)
        kinds = l.mod_kinds if len(l.mod_kinds) == len(l.mods) else ["explicit"] * len(l.mods)
        out += [f"<div style='color:{MCARD_MOD.get(k, MCARD_MOD['explicit'])};font-size:11px'>{e(m)}</div>"
                for m, k in zip(l.mods, kinds)]
    if l.corrupted:
        out.append(f"<div style='color:#e05050;font-size:11px'><b>Corrupted</b></div>")
    return "".join(out)


class ElideCheckBox(QCheckBox):
    """Checkbox, który skraca tekst ("…") do szerokości, jaką faktycznie dostał w wierszu.
    Dzięki temu wiersz nigdy nie wypycha pól wartości poza okienko (inne czcionki / skala Windows)."""

    def __init__(self, text: str = ""):
        super().__init__()
        self.full_text = text
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(40)
        self._elide()

    def set_full_text(self, text: str):
        self.full_text = text
        self._elide()

    def _elide(self):
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        indicator = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, opt, self).width()
        avail = max(10, self.width() - indicator - 10)
        super().setText(self.fontMetrics().elidedText(self.full_text, Qt.ElideRight, avail))

    def setFont(self, f):
        super().setFont(f)
        self._elide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()


class ValueBox(QDoubleSpinBox):
    """Pole liczby, które można zostawić puste: puste = bez limitu z tej strony (min albo max)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.setRange(NO_MAX, 99999)
        self.setSpecialValueText(" ")  # NO_MAX wyświetla się jako puste pole

    def validate(self, text, pos):
        if not text.strip():
            return (QValidator.Acceptable, text, pos)
        return super().validate(text, pos)

    def valueFromText(self, text):
        if not text.strip():
            return self.minimum()
        return super().valueFromText(text)

    def fixup(self, text):
        return text if not text.strip() else super().fixup(text)

    def is_empty(self) -> bool:
        return self.value() <= NO_MAX


def add_value_boxes(h: "QHBoxLayout", spin: "QDoubleSpinBox"):
    """Pole min (spin) + pole max obok. Puste max = bez górnej granicy."""
    spin.setObjectName("val")
    spin.setAlignment(Qt.AlignCenter)
    mx = ValueBox(objectName="val")
    mx.setAlignment(Qt.AlignCenter)
    mx.setDecimals(spin.decimals())
    mx.setValue(NO_MAX)
    mx.setFixedWidth(COL_SPIN)
    mx.setButtonSymbols(QDoubleSpinBox.NoButtons)
    mx.setEnabled(spin.isEnabled())
    mx.setToolTip("Max value (optional). Empty = no upper limit.")
    spin.setToolTip(spin.toolTip() or "Min value searched on trade. Empty = no lower limit.")
    spin.max_spin = mx
    box = QHBoxLayout()
    box.setSpacing(2)
    box.setContentsMargins(0, 0, 0, 0)
    box.addWidget(spin)
    box.addWidget(mx)
    h.addLayout(box)


def min_of(spin) -> float | None:
    if not spin.isEnabled() or spin.value() <= NO_MAX:
        return None
    return spin.value()


def max_of(spin) -> float | None:
    mx = getattr(spin, "max_spin", None)
    if mx is None or not mx.isEnabled() or mx.value() <= NO_MAX:
        return None
    return mx.value()


def make_row() -> tuple["QWidget", "QHBoxLayout"]:
    row = QWidget()
    row.setFixedHeight(ROW_H)
    h = QHBoxLayout(row)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(ROW_SPACING)
    return row, h


def spacer(width: int) -> "QWidget":
    w = QWidget()
    w.setFixedWidth(width)
    return w


def ornament() -> "QLabel":
    lbl = QLabel("━━━━━━━━━━━━━━━  ◆  ━━━━━━━━━━━━━━━", objectName="orn")
    lbl.setAlignment(Qt.AlignCenter)
    return lbl



def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    stored = None
    if CONFIG_PATH.exists():
        try:
            stored = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(stored, dict):
                raise ValueError("config.json is not an object")
        except (ValueError, OSError):
            # Uszkodzony plik (np. błąd przy ręcznej edycji): odkładamy go na bok i startujemy z domyślnymi.
            traceback.print_exc()
            try:
                os.replace(CONFIG_PATH, CONFIG_PATH.with_name("config.broken.json"))
            except OSError:
                pass
            stored = None
    if stored is not None:
        cfg.update(stored)
        if stored.get("config_version", 1) < 2:  # v2: domyślnie tylko Instant Buyout (prośba Bobu)
            if cfg.get("status") == "online":
                cfg["status"] = "securable"
            cfg["config_version"] = 2
        if stored.get("config_version", 1) < 3:  # v3: rary domyślnie bez automatycznego szukania (prośba Bobu)
            cfg["auto_search_rares"] = False
            cfg["config_version"] = 3
            save_config(cfg)
        if stored.get("config_version", 1) < 4:  # v4: szybka ocena (tablety + Waystone'y) domyślnie Ctrl+F (prośba Bobu)
            if stored.get("tablet_hotkey", "ctrl+g") == "ctrl+g":
                cfg["tablet_hotkey"] = "ctrl+f"
            cfg["config_version"] = 4
            save_config(cfg)
        if stored.get("config_version", 1) < 5:  # v5: Ctrl+F w skrytce otwiera wyszukiwanie i psuje kopiowanie -> wracamy na Ctrl+G
            if cfg.get("tablet_hotkey") == "ctrl+f":
                cfg["tablet_hotkey"] = "ctrl+g"
            cfg["config_version"] = 5
            save_config(cfg)
    else:
        save_config(cfg)
    return cfg


def save_config(cfg: dict):
    # Zapis przez plik tymczasowy: przerwany zapis nie zostawi uszkodzonego config.json.
    tmp = CONFIG_PATH.with_name("config.json.tmp")
    try:
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
    except OSError:
        traceback.print_exc()


def foreground_title() -> str:
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        return buf.value
    except Exception:  # nie-Windows
        return ""


def fmt(v: float | None, cur: str) -> str:
    if v is None:
        return "?"
    if v >= 100:
        s = f"{v:,.0f}".replace(",", " ")
    elif v >= 10:
        s = f"{v:.1f}".rstrip("0").rstrip(".")
    elif abs(v) >= 0.01:
        s = f"{v:.2f}".rstrip("0").rstrip(".")
    else:
        s = f"{v:.1g}"
    return f"{s} {SHORT.get(cur, cur)}"


FLAG_CHIPS = (
    ("corrupted", "CORRUPTED", "#ff5050", "On (default): only corrupted items are compared.\nOff: corrupted or not."),
    ("fractured", "FRACTURED", "#e0c080", "Off (default): its mods are searched as normal mods.\n"
                                          "On: only items with a fractured mod."),
    ("desecrated", "DESECRATED", "#d58ad5", "Off (default): its mods are searched as normal mods.\n"
                                            "On: only items with a desecrated mod."),
    ("crafted", "CRAFTED", "#c9b8ff", "Off (default): its mods are searched as normal mods.\n"
                                      "On: only items with a crafted mod."),
    ("quality", "QUALITY", "#7fb2e0", "Off (default): quality is ignored (trade already compares Armour/Evasion/ES\n"
                                      "at maximum quality, pDPS at 20%).\nOn: only items with at least this quality."),
)
FLAG_TIPS = {k: tip for k, _l, _c, tip in FLAG_CHIPS}

OVERLAY_TITLE = "BobiTrade overlay"

SEARCH_STOP = {"to", "of", "the", "a", "an", "with", "on", "for", "increased", "reduced", "adds", "gain", "your",
               "and", "in", "is", "are", "you", "per", "as", "from", "while", "if", "at", "by", "local", "more", "less"}
SEARCH_MAX = 250  # limit długości wyszukiwania w stashu w grze


def search_term(template: str) -> str | None:
    """Krótki fragment tekstu modu do wyszukiwarki w grze ("# to maximum Life" -> "maximum life").

    Bierzemy najdłuższy ciągły kawałek bez słów-wypełniaczy (max 2 słowa), więc zawsze jest
    dosłownym fragmentem opisu przedmiotu.
    """
    words = re.findall(r"[A-Za-z']+", re.sub(r"\(.*?\)", "", template))
    best, run = [], []
    for w in words + ["to"]:
        if w.lower() in SEARCH_STOP:
            if len(run) > len(best):
                best = run
            run = []
        else:
            run.append(w.lower())
    best = best[:2]
    return " ".join(best) if best and len(" ".join(best)) >= 4 else None


def stash_search(templates: list[str]) -> str:
    """Tekst do pola wyszukiwania w grze: wszystkie fragmenty muszą wystąpić (spacja = i)."""
    out, seen = "", set()
    for t in templates:
        term = search_term(t)
        if not term or term in seen:
            continue
        piece = f'"{term}"'
        if len(out) + len(piece) + 1 > SEARCH_MAX:
            break
        seen.add(term)
        out = f"{out} {piece}".strip()
    return out


MAX_AFFIXES = {"rare": 3, "magic": 1}  # PoE2: rar 3 prefiksy + 3 sufiksy, magik 1 + 1


def open_affixes(item) -> tuple[str, str]:
    """('open: 1 prefix', podpowiedź) dla rarów/magików z kopii zaawansowanej; wolne miejsce = potencjał do craftu."""
    from demand import SLOT_BY_CLASS
    limit = MAX_AFFIXES.get(item.rarity.lower())
    if not limit or item.corrupted or item.unidentified or item.item_class not in SLOT_BY_CLASS:
        return "", ""
    if item.prefixes + item.suffixes == 0:  # zwykła kopia (bez nagłówków {…}): nie wiemy
        return "", ""
    p, s = max(0, limit - item.prefixes), max(0, limit - item.suffixes)
    tip = f"Prefixes {item.prefixes}/{limit}, suffixes {item.suffixes}/{limit}."
    if not p and not s:
        return "", tip
    parts = [f"{p} prefix" + ("es" if p > 1 else "")] if p else []
    parts += [f"{s} suffix" + ("es" if s > 1 else "")] if s else []
    orb = "Exalted Orb" if limit == 3 else "Orb of Augmentation"
    return "open: " + ", ".join(parts), tip + f"\nOpen affixes can still be filled ({orb}), which makes the item worth more."


def hotkey_allowed(cfg: dict, title: str) -> bool:
    """Skrót działa w grze oraz gdy aktywne jest nasze okienko (żeby drugie Ctrl+D mogło je zamknąć)."""
    return not cfg["only_in_game"] or cfg["game_window_title"] in title or title == OVERLAY_TITLE


ROLL_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*\(\s*(-?\d+(?:\.\d+)?)\s*[-–]\s*(-?\d+(?:\.\d+)?)\s*\)")


RAINBOW = ["#ff5a5a", "#ffa94d", "#ffe45c", "#6fe07a", "#5ac8ff", "#8a7dff", "#e07aff"]


def rainbow(text: str, bold: bool = True) -> str:
    """Tekst w kolorach tęczy (każda litera inny kolor): oznaczenie maksymalnych, cennych wartości."""
    letters = sum(1 for ch in text if ch != " ")
    out, i = [], 0
    for ch in text:
        if ch == " ":
            out.append(" ")
            continue
        k = round(i * (len(RAINBOW) - 1) / max(1, letters - 1))  # cała tęcza rozłożona na długość napisu
        out.append(f"<span style='color:{RAINBOW[k]}'>{html.escape(ch)}</span>")
        i += 1
    return ("<b>" if bold else "") + "".join(out) + ("</b>" if bold else "")


MAX_SKILL_LEVEL = 20  # wbudowany skill na lvl 20 = maksimum (oznaczamy tęczowo)


def roll_quality(raw: str) -> float | None:
    """Jak wysoko wypadł roll (0-1) z zakresów kopii zaawansowanej, np. '+68(60-80)' -> 0.4. Średnia dla kilku liczb."""
    parts = []
    for v, a, b in ROLL_RE.findall(raw):
        v, a, b = float(v), float(a), float(b)
        lo, hi = min(a, b), max(a, b)
        if hi > lo:
            q = (v - lo) / (hi - lo)
            parts.append(1 - q if a > b else q)  # zakres zapisany "od lepszego" (np. -10 do -20) odwracamy
    return sum(parts) / len(parts) if parts else None


def make_hotkey_hook(cfg: dict, fire, is_pressed, title=foreground_title, key_cfg: str = "hotkey"):
    """Własny skrót, który BLOKUJE klawisz w grze (żeby Ctrl+D nie ruszało postacią na D).

    Wywoływane dla każdego zdarzenia klawiatury; zwraca False = zablokuj, True = przepuść.
    Blokujemy tylko gdy PoE2 jest aktywnym oknem (albo only_in_game = false).
    """
    held = {"down": False}

    def hook(event) -> bool:
        combo = (cfg.get(key_cfg) or "").strip()
        if not combo:  # skrót wyłączony
            return True
        # Skrótu nie przepuszczamy do gry: np. Ctrl+F w skrytce otwiera pole wyszukiwania i kopiowanie
        # przedmiotu przestaje działać (błąd z 2.1)
        passthrough = False
        parts = [p.strip().lower() for p in combo.split("+")]  # czytane na bieżąco: zmiana w ustawieniach działa od razu
        key, mods = parts[-1], parts[:-1]
        if (event.name or "").lower() != key:
            return True
        if event.event_type == "up":
            if held["down"]:
                held["down"] = False
                return passthrough  # puszczenie klawisza też nie idzie do gry (chyba że przepuszczamy)
            return True
        if held["down"]:  # autorepeat przytrzymanego klawisza
            return passthrough
        if not all(is_pressed(m) for m in mods):
            return True
        if not hotkey_allowed(cfg, title()):
            return True
        held["down"] = True
        fire()
        return passthrough

    return hook


WAYSTONE_COLORS = {"danger": "#ff6b5e", "warn": "#f0a050", "ok": "#9a8f7a"}
WAYSTONE_REWARD_RE = re.compile(r"^(Item Rarity|Item Quantity|Monster Pack Size|Pack Size|Waystone Drop Chance|"
                                r"Magic Monsters|Rare Monsters|Experience)[^:]*:\s*(.+)$", re.I)


def load_waystone_rules() -> list[tuple[re.Pattern, str, str]]:
    try:
        d = json.loads((ROOT / "data" / "waystone_mods.json").read_text(encoding="utf-8"))
        return [(re.compile(m["pattern"], re.I), m["level"], m["note"]) for m in d.get("mods", [])]
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return []


def waystone_report(raw_text: str, rules) -> str:
    """Mody Waystone'a groźne / bez znaczenia dla buildu + nagrody (z właściwości mapy)."""
    found, rewards = [], []
    for line in raw_text.splitlines():
        line = re.sub(r"\s*\((implicit|enchant|rune|desecrated|fractured|crafted)\)$", "", line.strip())
        if not line or line.startswith(("{", "Item Class", "Rarity")):
            continue
        if (g := WAYSTONE_REWARD_RE.match(line)):
            rewards.append(f"{g.group(1)} {g.group(2)}")
            continue
        for rx, level, note in rules:
            if rx.search(line):
                found.append((level, line, note))
                break
    order = {"danger": 0, "warn": 1, "ok": 2}
    found.sort(key=lambda x: order.get(x[0], 3))
    out = []
    if not any(l == "danger" for l, _, _ in found):
        out.append("<span style='color:#8fd18f;font-weight:bold'>✓ No dangerous mods for your build</span>")
    for level, line, note in found:
        c = WAYSTONE_COLORS.get(level, "#9a8f7a")
        mark = {"danger": "⚠ ", "warn": "! ", "ok": "· "}.get(level, "")
        out.append(f"<span style='color:{c}'>{mark}<b>{html.escape(line)}</b></span>"
                   f"<br><span style='color:#b8ab90;font-size:11px'>&nbsp;&nbsp;&nbsp;{html.escape(note)}</span>")
    if rewards:
        out.append("<span style='color:#ffd27a'>Rewards: " + html.escape(" · ".join(rewards)) + "</span>")
    return "<br>".join(out)


def poe2db_url(item, base: str | None = None) -> str:
    """Strona przedmiotu na poe2db.tw: unikat/waluta po nazwie, reszta po bazie (np. Silk_Slippers).
    Sprawdzone: /us/Atziris_Step, /us/Silk_Slippers (2026-12-20)."""
    name = item.name if (item.is_unique or item.is_stackable or not (base or item.base_line)) else (base or item.base_line)
    name = re.sub(r"\s*\(.*?\)", "", name or "")  # np. "Waystone (Tier 15)" -> "Waystone"
    slug = re.sub(r"[^\w\s-]", "", name).strip()
    slug = re.sub(r"\s+", "_", slug)
    return f"https://poe2db.tw/us/{urllib.parse.quote(slug)}"


VARIANT_RE = re.compile(r"^Map also counts as an? \w+ Map$")  # unikaty z wariantem (biom), np. Mastered Domain

UPDATE_URL = "https://raw.githubusercontent.com/Bobux3/BobiTrade/main/version.json"
UPDATE_PAGE = "https://github.com/Bobux3/BobiTrade"


def parse_version(v: str) -> tuple | None:
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", (v or "").strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def check_update(bridge) -> None:
    """Przy starcie i raz na dobę: 1 zapytanie o version.json w repo BobiTrade na GitHubie (nic do GGG)."""
    try:
        import requests
        r = requests.get(UPDATE_URL, timeout=10, headers={"User-Agent": "BobiTrade update check"})
        if not r.ok:
            return
        data = r.json()
        ver = str(data.get("version", ""))
        url = str(data.get("url") or UPDATE_PAGE)
        new, cur = parse_version(ver), parse_version(APP_VERSION)
        if new and cur and new > cur and url.startswith("https://github.com/Bobux3/BobiTrade"):
            bridge.update_found.emit(ver, url)
    except Exception:  # noqa: BLE001
        pass  # brak sieci: spróbujemy jutro


class Bridge(QObject):
    item_copied = Signal(str)
    wiki_copied = Signal(str)
    tablet_copied = Signal(str)
    tablet_ready = Signal(str)        # cena typowego tabletu pobrana -> pokaż ocenę jeszcze raz
    art_ready = Signal(str)           # obrazek unikatu pobrany (nazwa unikatu)
    hide_overlay = Signal()
    rewards_requested = Signal()
    rewards_ready = Signal(object)    # (screen, rewards, scale, dpr, note)
    runes_requested = Signal()
    runes_ready = Signal(object)      # (screen, hits, dpr, note)
    status = Signal(str)
    result = Signal(object)
    update_found = Signal(str, str)   # (wersja, adres strony pobierania)
    variants_done = Signal(object)    # (gen, html) ceny wariantów unikatu


class WidthGrip(QWidget):
    """Uchwyt w rogu: ciągnięcie zmienia tylko szerokość okienka (wysokość zawsze wg treści)."""

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setCursor(Qt.SizeHorCursor)
        self.start = None

    def paintEvent(self, e):
        p = QPainter(self)
        p.setPen(QPen(QColor(200, 185, 150, 170), 1.5))
        w, h = self.width(), self.height()
        for k in (4, 8, 12):
            p.drawLine(w - k, h - 2, w - 2, h - k)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.start = (e.globalPosition().x(), self.owner.win_w)
            e.accept()

    def mouseMoveEvent(self, e):
        if self.start is not None:
            x0, w0 = self.start
            self.owner.set_width(int(w0 + e.globalPosition().x() - x0))
            e.accept()

    def mouseReleaseEvent(self, e):
        if self.start is not None:
            self.start = None
            self.owner.set_width(self.owner.win_w, final=True)
            e.accept()


class Overlay(QWidget):
    def __init__(self, cfg: dict, bridge: Bridge):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setWindowTitle(OVERLAY_TITLE)
        self.cfg, self.bridge = cfg, bridge
        self.client: TradeClient | None = None
        self.tiers = TierTable()
        self.demand = Demand()
        self.impact = tablet_check.TabletImpact(ROOT)  # wagi modów tabletów (poe2way), też dla Ctrl+G
        self.waystone_rules = load_waystone_rules()
        try:  # typowa maks. liczba socketów na typ przedmiotu (data/sockets.json, edytowalne)
            self.socket_norms = json.loads((Path(__file__).parent / "data" / "sockets.json").read_text("utf-8"))["max"]
        except Exception:
            self.socket_norms = {}
        self.item: ParsedItem | None = None
        self.mod_rows: list[tuple[QCheckBox, QDoubleSpinBox, object]] = []
        self.last_url = None
        self.last_result = None  # (przedmiot, wynik z trade) do przeliczania waluty bez zapytania
        self._busy = False      # trwa zapytanie do GGG
        self._again = False     # w trakcie kliknięto coś, co wymaga nowego zapytania
        self._gen = 0           # numer wyszukiwania; wynik starszego (przerwanego) jest pomijany
        self.last_trade = None
        self.setAttribute(Qt.WA_TranslucentBackground)

        # Panel z całą treścią siedzi w QGraphicsView: dzięki temu poniżej LAYOUT_W_MIN
        # okienko da się płynnie pomniejszać w całości (jak zoom), a nie tylko ucinać tekst.
        panel = QWidget(objectName="panel")
        self.panel = panel
        panel.setAttribute(Qt.WA_StyledBackground, True)  # tło i ramka panelu ze stylu
        panel.setStyleSheet(STYLE)
        panel.installEventFilter(self)
        self.scene = QGraphicsScene(self)
        self.proxy = self.scene.addWidget(panel)
        self.view = QGraphicsView(self.scene, self)
        self.view.setFrameShape(QFrame.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.view.setStyleSheet("QGraphicsView { background: transparent; border: none; }")
        self.view.viewport().setAutoFillBackground(False)
        self.view.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.view)
        self.view.viewport().installEventFilter(self)  # podpowiedzi widżetów w scenie pokazujemy sami
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.hide)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(PANEL_MARGIN, 10, PANEL_MARGIN, 12)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.title = QLabel("", objectName="title")
        self.title.setWordWrap(True)
        self.pin_btn = QPushButton("📌", objectName="pin")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(bool(cfg.get("window_pos")))
        self.pin_btn.setToolTip("Pinned: the window always opens in the same place.\n"
                                "Unpinned: it opens next to the cursor. Drag the window to pin it.")
        self.pin_btn.toggled.connect(self.on_pin)
        self.pin_btn.setFixedSize(30, 26)
        close = QPushButton("✕", objectName="close")
        close.setFixedSize(30, 26)
        close.clicked.connect(self.hide)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(self.title)
        self.base_chip = QPushButton("", objectName="basechip")
        self.base_chip.setCursor(Qt.PointingHandCursor)
        self.base_chip.setToolTip("Click to switch between:\n• the same base (e.g. Silk Slippers)\n"
                                  "• any base of this type (e.g. all Boots)")
        self.base_chip.clicked.connect(self.toggle_base)
        self.base_chip.hide()
        self.rune_chip = QPushButton("", objectName="basechip")
        self.rune_chip.setCursor(Qt.PointingHandCursor)
        self.rune_chip.setToolTip("Click to choose whether runes socketed in the item count.\n"
                                  "Off (default): rune mods are not searched, and DPS / Armour / Evasion / ES\n"
                                  "are calculated without what the runes add, so items with empty sockets are found too.")
        self.rune_chip.clicked.connect(self.toggle_runes)
        self.rune_chip.hide()
        chip_row = QHBoxLayout()
        chip_row.setSpacing(6)
        chip_row.addWidget(self.base_chip)
        chip_row.addWidget(self.rune_chip)
        self.base_pop = QLabel("")  # jak popularna jest ta baza u topowych postaci (poe.ninja)
        self.base_pop.setStyleSheet("color:#ffd27a; font-size:11px;")
        self.base_pop.hide()
        chip_row.addWidget(self.base_pop)
        chip_row.addStretch(1)
        title_col.addLayout(chip_row)
        top.addLayout(title_col, 1)
        self.db_btn = QPushButton("DB", objectName="pin")
        self.db_btn.setFixedSize(30, 26)
        self.db_btn.setToolTip("Open this item on poe2db.tw (also: Alt+W on an item in game).")
        self.db_btn.clicked.connect(lambda: self.item and self.open_poe2db(self.item))
        top.addWidget(self.db_btn, 0, Qt.AlignTop)
        self.find_btn = QPushButton("⌕", objectName="pin")
        self.find_btn.setFixedSize(30, 26)
        self.find_btn.setToolTip("Copy a search for the checked mods. In game paste it (Ctrl+V) into the stash\n"
                                 "or vendor search box to highlight similar items.")
        self.find_btn.clicked.connect(self.copy_stash_search)
        top.addWidget(self.find_btn, 0, Qt.AlignTop)
        top.addWidget(self.pin_btn, 0, Qt.AlignTop)
        top.addWidget(close, 0, Qt.AlignTop)
        self.drag_from = None
        lay.addLayout(top)
        self.subtitle = QLabel("", objectName="dim")
        self.subtitle.setWordWrap(True)  # wąskie okienko: klasa · rzadkość · ilvl · wolne afiksy zawijają się
        self.subtitle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.exc_chip = QLabel("⚠ Exceptional", objectName="excchip")  # szczegóły dopiero w podpowiedzi
        self.exc_chip.hide()
        sub_row = QHBoxLayout()
        sub_row.setSpacing(6)
        sub_row.addWidget(self.subtitle, 1)
        sub_row.addWidget(self.exc_chip)
        lay.addLayout(sub_row)
        # CORRUPTED / FRACTURED / DESECRATED / CRAFTED: klikalne, włączone = szukaj tylko takich przedmiotów
        flag_row = QHBoxLayout()
        flag_row.setSpacing(4)
        self.flag_btns = {}
        for k, label, color, tip in FLAG_CHIPS:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(f"QPushButton {{ font-family:'Segoe UI'; color:#6f6656; border:1px solid #4a4236; background:transparent;"
                            f" font-size:10px; font-weight:bold; padding:1px 6px; border-radius:3px; }}"
                            f" QPushButton:checked {{ color:{color}; border-color:{color}; }}")
            b.setToolTip(tip)
            b.toggled.connect(self.on_flag_toggled)
            b.hide()
            self.flag_btns[k] = b
            flag_row.addWidget(b)
        flag_row.addStretch(1)
        lay.addLayout(flag_row)
        # niezidentyfikowany unikat: obrazki unikatów z tej bazy do wyboru (jak w Exiled Exchange 2)
        self.unique_pick: str | None = None
        self.uniq_btns: dict[str, QPushButton] = {}
        self._art_loading: set[str] = set()
        try:
            self.unique_art = json.loads((ROOT / "data" / "unique_art.json").read_text("utf-8"))
        except Exception:  # noqa: BLE001
            self.unique_art = {"art": {}}
        self.uniq_w = QWidget()
        uv = QVBoxLayout(self.uniq_w)
        uv.setContentsMargins(0, 2, 0, 2)
        uv.setSpacing(3)
        self.uniq_hint = QLabel("Which unique is it? Click one to search only that unique.", objectName="dim")
        self.uniq_hint.setWordWrap(True)
        self.uniq_hint.setStyleSheet("font-size:11px;")
        uv.addWidget(self.uniq_hint)
        self.uniq_grid = QGridLayout()
        self.uniq_grid.setSpacing(4)
        uv.addLayout(self.uniq_grid)
        self.uniq_w.hide()
        lay.addWidget(self.uniq_w)
        bridge.art_ready.connect(self.on_art_ready)
        lay.addWidget(ornament())
        self.stats_lbl = QLabel("", objectName="stats")
        self.stats_lbl.setTextFormat(Qt.RichText)
        self.stats_lbl.hide()
        lay.addWidget(self.stats_lbl)
        # unikaty z wariantem (np. Mastered Domain: biom mapy): ceny każdego wariantu, tylko na kliknięcie
        self.variant_lbl = QLabel("", objectName="stats")
        self.variant_lbl.setTextFormat(Qt.RichText)
        self.variant_lbl.setWordWrap(True)
        self.variant_lbl.linkActivated.connect(lambda link: self.compare_variants() if link == "variants" else None)
        self.variant_lbl.hide()
        lay.addWidget(self.variant_lbl)
        self._variant = None  # (StatMatch wariantu, [(nazwa, stat_id)])
        self.score_lbl = QLabel("")
        self.score_lbl.setTextFormat(Qt.RichText)
        self.score_lbl.hide()
        self.stats_lbl.hide()
        lay.addWidget(self.score_lbl)

        self.mods_box = QVBoxLayout()
        self.mods_box.setSpacing(4)
        self.mods_box.setContentsMargins(0, 0, SCROLLBAR_W, 0)
        mods_w = QWidget(objectName="mods")
        mods_w.setLayout(self.mods_box)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(mods_w)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lay.addWidget(self.scroll)

        pct_row = QHBoxLayout()
        pct_row.setSpacing(8)
        self.pct_lbl = QLabel("Mods at:", objectName="dim")
        self.pct = QComboBox()
        for p in (100, 95, 90, 85, 80, 70):
            self.pct.addItem(f"{p}% of value", p)
        self.pct.setCurrentIndex(max(0, self.pct.findData(int(cfg["min_value_percent"]))))
        self.pct.setToolTip("Slightly lowers mod values in the search to find more similar items.")
        self.pct.currentIndexChanged.connect(self.on_pct)
        pct_row.addWidget(self.pct_lbl)
        pct_row.addWidget(self.pct)
        pct_row.addStretch(1)

        self.pct_box = QWidget()
        self.pct_box.setLayout(pct_row)
        pct_row.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.pct_box)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.currency = QComboBox()
        for cid, label in CURRENCIES:
            self.currency.addItem(label, cid)
        ids = [c for c, _ in CURRENCIES]
        self.currency.setCurrentIndex(ids.index(cfg["display_currency"]) if cfg["display_currency"] in ids else 0)
        self.currency.currentIndexChanged.connect(self.on_currency)
        self.search_btn = QPushButton("Search")
        self.search_btn.clicked.connect(lambda: self.run_search(force=True))
        self.trade_btn = QPushButton("Open trade")
        self.trade_btn.clicked.connect(lambda: self.last_url and QDesktopServices.openUrl(QUrl(self.last_url)))
        bar.addWidget(self.currency)
        bar.addStretch(1)
        bar.addWidget(self.search_btn)
        bar.addWidget(self.trade_btn)
        lay.addLayout(bar)
        lay.addWidget(ornament())

        self.card = QLabel("", objectName="card")
        self.card.setTextFormat(Qt.RichText)
        self.card.setWordWrap(True)  # wąskie okienko: tekst obok ceny się zawija
        self.card.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.card.hide()
        lay.addWidget(self.card)

        # Kalkulator wymiany (Currency Exchange): ile masz -> ile dostaniesz w ex / chaos / div
        calc_row = QHBoxLayout()
        calc_row.setContentsMargins(0, 0, 0, 0)
        calc_row.setSpacing(6)
        self.calc_qty = QDoubleSpinBox()
        self.calc_qty.setRange(0, 9999999)
        self.calc_qty.setDecimals(0)
        self.calc_qty.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.calc_qty.setFixedWidth(COL_SPIN + 16)
        self.calc_qty.setToolTip("How many you have (filled in from the stack you copied).")
        self.calc_qty.valueChanged.connect(self.update_calc)
        self.calc_target = QComboBox()
        for cid, label in (("exalted", "Exalted"), ("chaos", "Chaos"), ("divine", "Divine")):
            self.calc_target.addItem(label, cid)
        self.calc_target.setCurrentIndex(max(0, self.calc_target.findData(cfg.get("calc_target", "chaos"))))
        self.calc_target.setToolTip("Currency to convert into.")
        self.calc_target.currentIndexChanged.connect(self.on_calc_target)
        self.calc_out = QLabel("", objectName="calcout")
        self.calc_out.setTextFormat(Qt.RichText)
        self.calc_out.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.calc_out.setToolTip("Your amount × the cheapest price on the market, converted at poe.ninja rates.\n"
                                 "That is what other sellers ask, so a quick sale may get a bit less.")
        calc_row.addWidget(QLabel("You have", objectName="dim"))
        calc_row.addWidget(self.calc_qty)
        calc_row.addWidget(QLabel("→", objectName="dim"))
        calc_row.addWidget(self.calc_target)
        calc_row.addWidget(self.calc_out, 1)
        self.calc_box = QWidget()
        self.calc_box.setLayout(calc_row)
        self.calc_box.hide()
        self.calc_unit = None  # (cena za 1 szt., waluta tej ceny)
        lay.addWidget(self.calc_box)

        self.items_btn = QPushButton("", objectName="basechip")  # pokaż / schowaj przedmioty z rynku
        self.items_btn.setCursor(Qt.PointingHandCursor)
        self.items_btn.setToolTip("Shows the mods and ilvl of the items the price is compared with.")
        self.items_btn.clicked.connect(self.toggle_items)
        self.items_btn.hide()
        self.prices_btn = QPushButton("", objectName="basechip")  # pokaż / schowaj listę cen
        self.prices_btn.setCursor(Qt.PointingHandCursor)
        self.prices_btn.setToolTip("Shows the 10 cheapest prices and how long ago they were listed.")
        self.prices_btn.clicked.connect(self.toggle_prices)
        self.prices_btn.hide()
        items_row = QHBoxLayout()
        items_row.addWidget(self.prices_btn)
        items_row.addStretch(1)
        items_row.addWidget(self.items_btn)
        lay.addLayout(items_row)

        self.result_lbl = QLabel("")
        self.result_lbl.setWordWrap(True)
        self.result_lbl.setTextFormat(Qt.RichText)
        self.result_lbl.setOpenExternalLinks(False)
        self.result_lbl.linkActivated.connect(lambda link: self.relax() if link == "relax" else None)
        lay.addWidget(self.result_lbl)

        # podgląd przedmiotów z rynku: małe ramki jak tooltipy z gry, po 2 w rzędzie
        self.market_inner = QWidget(objectName="marketinner")
        self.market_grid = QGridLayout(self.market_inner)
        self.market_grid.setContentsMargins(0, 0, 0, 0)
        self.market_grid.setSpacing(MCARD_GAP)
        self.market_scroll = QScrollArea(objectName="marketscroll")
        self.market_scroll.setWidget(self.market_inner)
        self.market_scroll.setWidgetResizable(True)
        self.market_scroll.setFrameShape(QFrame.NoFrame)
        self.market_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.market_scroll.hide()
        lay.addWidget(self.market_scroll)
        self.currency.setFixedWidth(96)
        self.pct.setFixedWidth(120)
        # szerokość: zmieniana uchwytem w prawym dolnym rogu i zapamiętywana; wysokość dopasowuje się do treści
        self.setMinimumWidth(WIN_W_MIN)
        self.setMaximumWidth(WIN_W_MAX)
        self.win_w = max(WIN_W_MIN, min(WIN_W_MAX, int(cfg.get("window_width", WIN_W))))
        self.grip = WidthGrip(self)
        self.grip.setToolTip("Drag to resize the window")
        self.grip.setFixedSize(16, 16)
        self._save_w = QTimer(self, singleShot=True, interval=400)
        self._save_w.timeout.connect(self._store_width)
        self._refit = QTimer(self, singleShot=True, interval=60)
        self._refit.timeout.connect(self.fit)
        self._live = QTimer(self, singleShot=True, interval=33)  # przy ciągnięciu uchwytu: max ~30 przeliczeń/s
        self._live.timeout.connect(self._live_fit)

        self.history = collections.deque(maxlen=10)  # ostatnie sprawdzenia (tylko w pamięci)
        bridge.item_copied.connect(self.on_item)
        bridge.wiki_copied.connect(self.on_wiki_text)
        bridge.hide_overlay.connect(self.hide)
        bridge.status.connect(self.result_lbl.setText)
        bridge.result.connect(self.on_result)
        bridge.variants_done.connect(self.on_variants_done)

    # ---------------------------------------------------------- waluta
    def unit_for(self, value: float | None, cur: str) -> str:
        """Auto: < 1 chaos -> exalty, < 1 divine -> chaosy, reszta w divine (value jest w divine)."""
        if cur != "auto":
            return cur
        if value is None or not self.client:
            return "divine"
        if value >= 1:
            return "divine"
        in_chaos = self.client.prices.convert(value, "divine", "chaos")
        return "exalted" if in_chaos is not None and in_chaos < 1 else "chaos"

    def remember(self, item, price: str, url: str | None):
        what = item.item_class if not (item.is_unique or item.is_stackable) else ""
        label = f"{item.name}" + (f" ({what})" if what else "") + f" · {price} · {time.strftime('%H:%M')}"
        self.history = collections.deque([h for h in self.history if h[0].rsplit(' · ', 2)[0] != label.rsplit(' · ', 2)[0]],
                                         maxlen=10)
        self.history.appendleft((label, url))

    def stats_height(self) -> int:
        """heightForWidth nie liczy ramki i paddingu ze stylu (#stats: 1px + 4px/8px)."""
        lbl = self.stats_lbl
        lbl.ensurePolished()
        doc = QTextDocument()
        doc.setDefaultFont(lbl.font())
        doc.setDocumentMargin(0)
        doc.setHtml(lbl.text())
        doc.setTextWidth(self.layout_w - 2 * PANEL_MARGIN - 18)
        return max(lbl.heightForWidth(self.layout_w - 2 * PANEL_MARGIN - 18), math.ceil(doc.size().height())) + 12

    def open_poe2db(self, item):
        base = None
        if self.client and not item.is_unique and not item.is_stackable:
            try:
                base = self.client.resolve_base(item)
            except Exception:  # noqa: BLE001
                base = None
        QDesktopServices.openUrl(QUrl(poe2db_url(item, base)))

    def on_wiki_text(self, text: str):
        item = parse_item(text)
        if item:
            self.open_poe2db(item)

    def show_calc(self, unit_price: float | None, unit_cur: str, qty: int | None):
        self.calc_unit = (unit_price, unit_cur) if unit_price is not None else None
        if self.calc_unit is None:
            self.calc_box.hide()
            return
        self.calc_qty.blockSignals(True)
        self.calc_qty.setValue(max(1, qty or 1))
        self.calc_qty.blockSignals(False)
        self.calc_box.show()
        self.update_calc()

    def on_calc_target(self):
        self.cfg["calc_target"] = self.calc_target.currentData()
        save_config(self.cfg)
        self.update_calc()

    def update_calc(self):
        if not self.calc_unit or not self.client:
            self.calc_out.setText("")
            return
        price, cur = self.calc_unit
        target = self.calc_target.currentData()
        per_unit = self.client.prices.convert(price, cur, target)
        if per_unit is None:
            self.calc_out.setText("<span style='color:#9a8f7a'>no rate</span>")
            return
        total = per_unit * self.calc_qty.value()
        self.calc_out.setText(f"<span style='color:#ffd27a;font-size:15px'><b>≈ {fmt(total, target)}</b></span>")

    def money(self, value: float | None, cur: str) -> str:
        """value jest w walucie zapytania (w divine, gdy cur == 'auto')."""
        unit = self.unit_for(value, cur)
        if cur == "auto" and value is not None and self.client:
            value = self.client.prices.convert(value, "divine", unit)
        if (self.cfg.get("whole_amounts") and value is not None and self.client and value < 100
                and abs(value - round(value)) > 0.05 and unit in ("divine", "chaos")):
            lower = "chaos" if unit == "divine" else "exalted"
            v2 = self.client.prices.convert(value, unit, lower)
            if v2 is not None:
                return f"{fmt(round(v2), lower)} ({fmt(value, unit)})"
        return fmt(value, unit)

    @property
    def layout_w(self) -> int:
        """Szerokość, dla której układamy treść (przed pomniejszeniem)."""
        return max(LAYOUT_W_MIN, self.win_w)

    @property
    def zoom(self) -> float:
        return min(1.0, self.win_w / LAYOUT_W_MIN)

    def fit(self):
        """Wysokość wg treści, szerokość taka, jaką ustawił użytkownik uchwytem (poniżej LAYOUT_W_MIN: pomniejszenie)."""
        self._fitting = True  # zmiany rozmiaru z fit to nie ruch uchwytu
        try:
            lw = self.layout_w
            lay = self.panel.layout()
            lay.activate()
            ph = lay.totalHeightForWidth(lw) if lay.hasHeightForWidth() else -1
            if ph <= 0:
                ph = self.panel.sizeHint().height()
            ph = max(ph, self.panel.minimumSizeHint().height())
            self.panel.setFixedSize(lw, ph)
            self.scene.setSceneRect(0, 0, lw, ph)
            z = self.zoom
            self.view.resetTransform()
            self.view.scale(z, z)
            self.resize(self.win_w, math.ceil(ph * z))
        finally:
            self._fitting = False

    def _store_width(self):
        self.cfg["window_width"] = self.win_w
        save_config(self.cfg)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.grip.move(self.width() - self.grip.width() - 3, self.height() - self.grip.height() - 3)
        self.grip.raise_()

    def set_width(self, w: int, final: bool = False):
        """Ciągnięcie uchwytu: nowa szerokość, przeliczenie układu najwyżej co 33 ms (nie przy każdym ruchu myszy)."""
        w = max(WIN_W_MIN, min(WIN_W_MAX, w))
        changed = w != self.win_w
        self.win_w = w
        if final:
            self._live.stop()
            self._live_fit(listings=True)
            self._save_w.start()
        elif changed and not self._live.isActive():
            self._live.start()

    def _live_fit(self, listings: bool = False):
        if self.stats_lbl.isVisible():
            self.stats_lbl.setFixedHeight(self.stats_height())
        if listings and self.last_trade and self.cfg.get("show_market_items", False):
            self.render_listings(*self.last_trade)  # cięższe: tylko po puszczeniu uchwytu
        self.fit()

    # ---------------------------------------------------------- zdarzenia
    def mousePressEvent(self, e):  # przeciąganie za tło / tytuł
        if e.button() == Qt.LeftButton:
            self.drag_from = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self.drag_from is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self.drag_from)

    def mouseReleaseEvent(self, e):
        if self.drag_from is not None:
            self.drag_from = None
            self.cfg["window_pos"] = [self.x(), self.y()]
            save_config(self.cfg)
            self.pin_btn.blockSignals(True)
            self.pin_btn.setChecked(True)
            self.pin_btn.blockSignals(False)

    def on_pin(self, on: bool):
        self.cfg["window_pos"] = [self.x(), self.y()] if on else None
        save_config(self.cfg)

    def apply_pct(self):
        pct = self.pct.currentData() / 100
        for cb, spin, sm in self.mod_rows:
            if sm.value is None:
                continue
            if getattr(sm, "exact", False) or (sm.mod is not None and is_exact(sm.mod.template, sm.value)):  # mody "core" / ilvl / sockety
                spin.setValue(sm.value)
                continue
            v = sm.value * pct if sm.value >= 0 else sm.value
            spin.setValue(math.floor(v) if spin.decimals() == 0 else math.floor(v * 10) / 10)

    def update_base_chip(self):
        item = self.item
        if not item or item.is_unique or item.is_stackable or not item.base_line:
            self.base_chip.hide()
            self.base_pop.hide()
            return
        base = self.client.resolve_base(item) if self.client else item.base_line
        pop = self.demand.base_popularity(item.item_class, base)
        if pop and pop[0] > 0:
            stars, share, n = pop
            self.base_pop.setText("★" * stars + " base")
            self.base_pop.setToolTip(f"Popular base: {share * 100:.0f}% of the rare "
                                     f"{CATEGORY_TEXT.get(item.item_class, item.item_class)} items top players wear"
                                     + (f" ({n} items" + (f", {self.demand.meta.get('updated')}" if self.demand.meta.get('updated') else "") + ")" if n else "")
                                     + ".\nGood to keep white / magic ones of this base for crafting.")
            self.base_pop.show()
        else:
            self.base_pop.hide()
        normal = item.rarity.lower() == "normal"
        self.base_chip.setEnabled(not normal)  # biały przedmiot: zawsze ta sama baza
        if normal or self.cfg.get("same_base", False):
            self.base_chip.setText(f"⇄  Base: {base}")
            self.base_chip.setProperty("on", True)
        else:
            self.base_chip.setText(f"⇄  Any: {CATEGORY_TEXT.get(item.item_class, item.item_class)}")
            self.base_chip.setProperty("on", False)
        self.base_chip.style().unpolish(self.base_chip)
        self.base_chip.style().polish(self.base_chip)
        self.base_chip.show()

    def flag_options(self) -> dict:
        return {k: b.isChecked() for k, b in self.flag_btns.items() if not b.isHidden()}

    def on_flag_toggled(self, _checked: bool):
        if self.item and not self.item.is_stackable:
            self.run_search()

    def toggle_base(self):
        self.cfg["same_base"] = not self.cfg.get("same_base", False)
        save_config(self.cfg)
        self.update_base_chip()
        if self.item and not self.item.is_unique and not self.item.is_stackable:
            self.run_search()

    def sync_from_config(self):
        """Po zmianie w ustawieniach: przestaw listy w okienku bez odpalania wyszukiwań."""
        for combo, val in ((self.currency, self.cfg.get("display_currency", "auto")),
                           (self.pct, self.cfg.get("min_value_percent", 90))):
            i = combo.findData(val)
            if i >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(i)
                combo.blockSignals(False)
        self.update_base_chip()
        self.update_rune_chip()

    def toggle_items(self):
        self.cfg["show_market_items"] = not self.cfg.get("show_market_items", False)
        save_config(self.cfg)
        if self.last_trade:
            self.render_listings(*self.last_trade)
            QTimer.singleShot(0, self.fit)  # po usunięciu ramek okienko ma się zmniejszyć

    def toggle_prices(self):
        self.cfg["show_price_list"] = not self.cfg.get("show_price_list", False)
        save_config(self.cfg)
        if self.last_trade:
            self.render_listings(*self.last_trade)
            QTimer.singleShot(0, self.fit)

    def update_items_btn(self):
        on = self.cfg.get("show_market_items", False)
        n = self.cfg.get("market_items_count", 5)
        self.items_btn.setText(f"▾  Hide market items" if on else f"▸  Show {n} market items")
        self.items_btn.setProperty("on", on)
        self.items_btn.style().unpolish(self.items_btn)
        self.items_btn.style().polish(self.items_btn)

    def render_listings(self, data, cur):
        """Lista ofert: krótka (cena + kiedy) albo z podglądem przedmiotów (mody, ilvl)."""
        detailed = self.cfg.get("show_market_items", False)
        n = self.cfg.get("market_items_count", 5) if detailed else 10
        self.update_items_btn()
        self.items_btn.setVisible(any(l.mods or l.name for l in data.listings))
        prices_on = self.cfg.get("show_price_list", False) and not detailed
        self.prices_btn.setText("▾  Hide prices" if prices_on else f"▸  {min(10, len(data.listings))} prices")
        self.prices_btn.setProperty("on", prices_on)
        self.prices_btn.style().unpolish(self.prices_btn)
        self.prices_btn.style().polish(self.prices_btn)
        self.prices_btn.setVisible(bool(data.listings) and not detailed)
        rows, cards = [], []
        for i, l in enumerate(data.listings[:n]):
            unit = self.unit_for(l.converted, cur)
            price = self.money(l.converted, cur) if l.converted is not None else f"{l.amount:g} {l.currency}"
            orig = "" if l.currency == unit else f" <span style='color:#9a8f7a'>({l.amount:g} {l.currency})</span>"
            color = "#f0b85a" if i == 0 else "#e8dcc0"
            if detailed:
                cards.append(market_card_html(l, f"{price}{orig}", ago(l.indexed), i == 0))
                continue
            if not prices_on:
                continue
            rows.append(f"<tr><td style='color:{color};padding-right:10px'><b>{price}</b>{orig}</td>"
                        f"<td style='color:#9a8f7a' align='right'>{ago(l.indexed)} ago</td></tr>")
        self.result_lbl.setText("<table width='100%'>" + "".join(rows) + "</table>" if rows else "")
        self.result_lbl.setVisible(bool(rows))
        self.fill_market_cards(cards)

    def fill_market_cards(self, cards):
        while self.market_grid.count():
            w = self.market_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        if not cards:
            self.market_scroll.hide()
            return
        col_w = (self.layout_w - 2 * PANEL_MARGIN - MCARD_GAP - SCROLLBAR_W) // 2
        row_h = {}
        for i, text in enumerate(cards):
            lbl = QLabel(objectName="mcard")
            lbl.setTextFormat(Qt.RichText)
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
            lbl.setText(text)
            lbl.setFixedWidth(col_w)
            r, c = divmod(i, 2)
            # heightForWidth nie liczy ramki i paddingu ze stylu (#mcard: 1px + 5px góra/dół)
            row_h[r] = max(row_h.get(r, 0), lbl.heightForWidth(col_w) + MCARD_PAD_H)
            self.market_grid.addWidget(lbl, r, c, Qt.AlignTop)
        for i in range(self.market_grid.count()):  # równa wysokość ramek w rzędzie
            self.market_grid.itemAt(i).widget().setFixedHeight(row_h[i // 2])
        total = sum(row_h.values()) + MCARD_GAP * (len(row_h) - 1)
        self.market_scroll.setFixedHeight(min(total, MCARD_MAX_H))
        self.market_scroll.show()

    def update_rune_chip(self):
        item = self.item
        if not item or item.is_stackable or not (rune_mods(item) or item.sockets):
            self.rune_chip.hide()
            return
        on = self.cfg.get("count_runes", False)
        self.rune_chip.setText("ᚱ  Runes: counted" if on else "ᚱ  Runes: ignored")
        self.rune_chip.setProperty("on", on)
        self.rune_chip.style().unpolish(self.rune_chip)
        self.rune_chip.style().polish(self.rune_chip)
        self.rune_chip.show()

    def toggle_runes(self):
        self.cfg["count_runes"] = not self.cfg.get("count_runes", False)
        save_config(self.cfg)
        if self.item:
            self.on_item(self.item.raw_text, keep_pos=True)

    def on_pct(self):
        self.cfg["min_value_percent"] = self.pct.currentData()
        save_config(self.cfg)
        self.apply_pct()

    def eventFilter(self, obj, e):  # przeciąganie okienka za tło panelu (panel jest w QGraphicsView)
        view = getattr(self, "view", None)
        if view is not None and obj is view.viewport() and e.type() == QEvent.ToolTip:
            scene_pt = self.view.mapToScene(e.pos())
            w = self.panel.childAt(scene_pt.toPoint()) or self.panel
            while w is not None and not w.toolTip() and w is not self.panel:
                w = w.parentWidget()
            tip = w.toolTip() if w is not None else ""
            if tip:
                QToolTip.showText(e.globalPos(), tip, self.view)
            else:
                QToolTip.hideText()
            return True
        if obj is self.panel:
            t = e.type()
            if t == QEvent.MouseButtonPress:
                self.mousePressEvent(e)
                return True
            if t == QEvent.MouseMove:
                self.mouseMoveEvent(e)
                return True
            if t == QEvent.MouseButtonRelease:
                self.mouseReleaseEvent(e)
                return True
        return super().eventFilter(obj, e)

    def changeEvent(self, e):  # klik poza okienkiem -> chowamy
        if e.type() == e.Type.ActivationChange and not self.isActiveWindow() and self.isVisible():
            QTimer.singleShot(150, lambda: (not self.isActiveWindow()) and self.hide())
        super().changeEvent(e)

    def show_near_cursor(self, keep_pos: bool = False):
        self.fit()
        self._refit.start()  # druga miarka po przeliczeniu układu (zawijany tekst, lista modów)
        if keep_pos and self.isVisible():
            return
        saved = self.cfg.get("window_pos")
        if saved and QGuiApplication.screenAt(QPoint(*saved)):
            self.move(*saved)
        else:
            pos = QCursor.pos()
            screen = QGuiApplication.screenAt(pos) or QGuiApplication.primaryScreen()
            geo = screen.availableGeometry()
            x = min(pos.x() + 20, geo.right() - self.width())
            y = max(geo.top(), min(pos.y() - 40, geo.bottom() - self.height()))
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    def on_currency(self):
        shown = self.currency.currentData()
        self.cfg["display_currency"] = shown
        save_config(self.cfg)
        if not self.item:
            return
        last = self.last_result
        if last is not None and last[0] is self.item and self.client:
            # Wynik z trade już mamy: zmieniamy tylko walutę wyświetlania, bez nowego zapytania do GGG.
            cur = "divine" if shown == "auto" else shown
            for l in last[1].listings:
                l.converted = self.client.prices.convert(l.amount, l.currency, cur)
            self.on_result(("trade", last[1], shown, self.item))
            return
        self.run_search()

    def on_item(self, text: str, keep_pos: bool = False):
        item = parse_item(text)
        if not item:
            return
        self.item = item
        self.last_url = None
        self.last_result = None
        while self.mods_box.count():
            w = self.mods_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.mod_rows.clear()
        self._variant = None
        self.variant_lbl.hide()

        self.panel.setStyleSheet(themed_style(item.rarity))
        self.title.setStyleSheet(f"color:{RARITY_COLORS.get(item.rarity.lower(), '#f0b85a')}")
        show_chip = not (item.is_unique or item.is_stackable) and bool(item.base_line)
        if show_chip:  # rar/magik: nazwa na górze, a baza jako klikalny przełącznik pod nią
            self.title.setText(item.name)
        else:
            self.title.setText(item.name if item.name == item.base_line else f"{item.name}<br>{item.base_line}")
        self.update_base_chip()
        self.update_rune_chip()
        bits = [item.item_class, item.rarity]
        if item.item_level:
            bits.append(f"ilvl {item.item_level}")
        badges = []
        if item.unidentified:
            badges.append(BADGE.format(c="#c0c0c0", t="UNIDENTIFIED"))
        cats = {m.category for m in item.mod_candidates}
        qual, max_q = quality_info(item)
        has = {"corrupted": item.corrupted, "fractured": "fractured" in cats,
               "desecrated": "desecrated" in cats, "crafted": "crafted" in cats,
               "quality": False}  # quality ma teraz własny wiersz z polami min/max (niżej)
        exc_q = qual > 20  # quality ponad 20 (mody / corrupt) = wyjątkowe, domyślnie szukane
        qb = self.flag_btns["quality"]
        qb.setText(f"Q {qual:g}%" + (" ⚠" if exc_q else ""))
        qb.setToolTip(FLAG_TIPS["quality"] + (f"\n\n⚠ Exceptional: {qual:g}% is above the normal 20% "
                                              f"(max for this item: {max_q:g}%), so it is on by default." if exc_q else ""))
        for k, b in self.flag_btns.items():
            b.blockSignals(True)
            b.setChecked(k == "corrupted" or (k == "quality" and exc_q))  # reszta = zwykłe mody
            b.blockSignals(False)
            b.setVisible(bool(has[k]) and not item.is_stackable)
        self.setup_unique_picker(item)
        open_txt, open_tip = open_affixes(item)
        if open_txt:
            bits.append(f"<span style='color:#8fd18f'>{open_txt}</span>")
        self.subtitle.setToolTip(open_tip)
        self.subtitle.setTextFormat(Qt.RichText)
        self.subtitle.setText(" · ".join(b for b in bits if b) + ("&nbsp;&nbsp;" + "&nbsp;".join(badges) if badges else ""))
        self.result_lbl.setText("")
        self.result_lbl.show()
        self.exc_chip.hide()
        self.fill_market_cards([])
        self.last_trade = None
        self.items_btn.hide()
        self.prices_btn.hide()
        self.card.hide()
        self.calc_box.hide()
        self.calc_unit = None
        self.pct_box.hide()
        self.score_lbl.hide()
        self.stats_lbl.hide()

        if self.client is None:
            self.result_lbl.setText("Loading trade data… (first run)")
            self.show_near_cursor(keep_pos)
            return

        if item.is_stackable:
            self.scroll.hide()
            self.show_near_cursor(keep_pos)
            self.run_search()
            return

        # gem: opis to tekst umiejętności, nie mody (fałszywe trafienia); liczą się poziom, quality, sockety
        matches = [] if item.is_gem else self.client.match_mods(item)
        self.scroll.setVisible(bool(matches))
        self.pct_box.setVisible(bool(matches))
        is_magic = item.rarity.lower() == "magic"
        equip = []
        runes_on = self.cfg.get("count_runes", False)
        has_runes = bool(rune_mods(item))
        ws = weapon_stats(item, runes_on)
        ds = defence_stats(item, runes_on)
        bits = []
        if ws:
            if ws["pdps"]:
                equip.append(EquipFilter("pdps", f"pDPS {ws['pdps']:.0f}" + (" (Q20)" if ws["pdps"] != ws["pdps_now"] else ""), ws["pdps"]))
            if ws["edps"]:
                equip.append(EquipFilter("edps", f"eDPS {ws['edps']:.0f}", ws["edps"]))
            equip.append(EquipFilter("dps", f"DPS {ws['dps']:.0f}", ws["dps"]))
            bits = [f"pDPS <b>{ws['pdps']:.0f}</b>", f"eDPS <b>{ws['edps']:.0f}</b>", f"DPS <b>{ws['dps']:.0f}</b>",
                    f"{ws['aps']:.2f} APS"] + ([f"crit {ws['crit']:g}%"] if ws.get("crit") else [])
        names = {"ar": "Armour", "ev": "Evasion", "es": "Energy Shield", "spirit": "Spirit"}
        q_now, q_max = quality_info(item)
        for k, v in ds.items():
            mq = f" (Q{q_max:g})" if k != "spirit" and q_max > q_now else ""  # jak na trade: przy maks. quality
            equip.append(EquipFilter(k, f"{names[k]} {v:.0f}{mq}", v))
            bits.append(f"{names[k]} <b>{v:.0f}</b>")
        for sm in matches:  # wbudowany skill na samą górę
            if sm.stat_id.startswith("skill.") and sm.value is not None:
                name = re.sub(r"^Grants Skill: Level \d+\s*", "", sm.mod.raw)
                if sm.value >= MAX_SKILL_LEVEL:  # maksymalny poziom: tęczowo
                    bits.insert(0, f"<span style='color:#9fd7ff'>⚡ {name}</span> " + rainbow(f"lvl {int(sm.value)} MAX"))
                else:
                    bits.insert(0, f"<span style='color:#9fd7ff'>⚡ {name} <b>lvl {int(sm.value)}</b></span>")
        if has_runes and not runes_on and bits:
            bits.append("<span style='color:#9a8f7a'>(without runes)</span>")
        notes = []
        jackpots = {id(sm): self.demand.jackpot(item.item_class, sm.mod.template) for sm in matches}
        if "Tablet" in item.item_class and self.impact.data:  # tablety: wagi z poe2way (pary też), bezużyteczne odznaczone
            for sm, mark in zip(matches, self.impact.mod_marks([sm.mod.raw for sm in matches])):
                if mark is not None:
                    jackpots[id(sm)] = mark
        top = [sm.mod.raw for sm in matches if (jackpots[id(sm)] or (0,))[0] >= 3]
        if top:
            notes.append("<span style='color:#ffd700;font-weight:bold'>✦ JACKPOT: " + " + ".join(top) + "</span>"
                         "<br><span style='color:#d9c9a8'>Mods like these make a tablet's price, check the market carefully.</span>")
        if "Waystone" in item.item_class:
            notes.append(waystone_report(item.raw_text, self.waystone_rules))
        else:
            # Mody, których nie udało się dopasować do statystyk trade: pokazujemy zamiast gubić po cichu.
            # (Za mod uznajemy linię z nagłówkiem kopii zaawansowanej albo z tagiem typu "(implicit)".)
            matched = {id(sm.mod) for sm in matches} | {id(p) for sm in matches for p in sm.parts}
            missing = [RANGE_RE.sub("", m.raw) for m in item.mod_candidates if id(m) not in matched
                       and (m.affix or m.adv_kind or m.category != "explicit")
                       and not (m.category == "implicit" and re.match(r"Adds (an? )?.+ to a Map$", m.raw.strip()))
                       and not re.match(r"Desecrated (Prefix|Suffix)$", m.raw.strip())]
            n_unrev = unrevealed_count(item)
            if n_unrev:
                notes.append(f"<span style='color:#d58ad5'>{n_unrev} unrevealed desecrated mod(s): compared only with "
                             "unrevealed copies. Its real value depends on what they reveal.</span>")
            if missing:
                notes.append("<span style='color:#8a8070;font-size:11px'>? not found on trade (not searched): "
                             + html_escape("; ".join(missing)) + "</span>")
        if item.sockets and not item.is_gem:
            normal_max = self.socket_norms.get(CATEGORY_BY_CLASS.get(item.item_class, ""), 0)
            unusual = bool(normal_max) and item.sockets > normal_max
            if unusual:
                self.exc_chip.setToolTip(f"Unusually many sockets: {item.sockets} (this base has max {normal_max}; "
                                         f"more come from e.g. corruption).\nItems like this have exceptional prices, "
                                         f"so only items with this many sockets are searched.")
                self.exc_chip.show()
            equip.insert(0, EquipFilter("rune_sockets", f"Sockets: {item.sockets}" + ("  ⚠" if unusual else ""),
                                        item.sockets, exact=True))
            equip[0].default = unusual
        q_now, q_max = quality_info(item)
        if item.is_gem and item.gem_level:
            ef = EquipFilter("gem_level", f"Gem Level: {item.gem_level}", item.gem_level, group="misc_filters", exact=True)
            ef.default = True  # gem 20 lvl a 1 lvl to zupełnie inna cena
            equip.insert(0, ef)
            if item.sockets:
                ef = EquipFilter("gem_sockets", f"Support Sockets: {item.sockets}", item.sockets,
                                 group="misc_filters", exact=True)
                ef.default = False
                equip.append(ef)
        if not item.is_stackable and (item.is_gem or q_now > 0 or CATEGORY_BY_CLASS.get(item.item_class, "jewel")
                                                   .split(".")[0] in ("weapon", "armour", "accessory", "flask")):
            ef = EquipFilter("quality", f"Quality: {q_now:g}%" + (" ⚠" if q_now > 20 else ""), q_now,
                             group="type_filters", exact=True)
            ef.default = q_now > 20  # ponad 20% (mody / corrupt) = wyjątkowe, domyślnie szukane
            equip.insert(0, ef)
        if item.item_level:
            ef = EquipFilter("ilvl", f"Item Level: {item.item_level}", item.item_level, group="type_filters", exact=True)
            ef.default = item.rarity.lower() == "normal"  # dla białej bazy ilvl decyduje o tym, co da się wycraftować
            equip.insert(0, ef)
        if item.is_unique:  # na unikacie z właściwości pokazujemy tylko wbudowany skill (⚡)
            bits = [x for x in bits if "⚡" in x]
        if bits or notes:
            html = ("<span style='color:#e8dcc0;font-size:13px'>" + " · ".join(bits) + "</span>") if bits else ""
            self.stats_lbl.setText(html + ("<br>" if html and notes else "") + "<br>".join(notes))
            self.stats_lbl.setWordWrap(True)
            # zawijany tekst: wysokość liczymy sami, inaczej Qt potrafi nałożyć listę modów na pasek "Mody od"
            self.stats_lbl.setMinimumHeight(0)
            self.stats_lbl.setMaximumHeight(16777215)  # zdejmujemy poprzednią stałą wysokość
            self.stats_lbl.setFixedHeight(self.stats_height())
            self.stats_lbl.show()
        if item.is_unique:  # unikat: tylko ilvl i sockety (opcjonalnie)
            equip = [e for e in equip if e.key in ("ilvl", "rune_sockets", "quality")]
        if True:
            for ef in equip:
                row, h = make_row()
                cb = ElideCheckBox(ef.label)
                cb.setToolTip(ef.label)
                cb.setStyleSheet("color:#ffd27a; font-weight:bold;")
                if hasattr(ef, "default"):
                    cb.setChecked(ef.default)
                    cb.setToolTip({"ilvl": "Item level of the item (min.).",
                                   "gem_level": "Gem level (min.). Off = any level.",
                                   "gem_sockets": "Support gem sockets of the skill gem (min.).",
                                   "quality": "Quality of the item. Off: ignored (trade already compares Armour/Evasion/ES at "
                                              "max quality, pDPS at 20%).\nOn: searched with the min/max you type "
                                              "(empty = no limit). Checked automatically above 20%."}.get(
                        ef.key, "Number of rune sockets (min.). Checked automatically when the count is unusual."))
                else:
                    cb.setChecked(not is_magic and ef.key in ("dps", "ar", "ev", "es", "spirit"))
                    cb.setToolTip("Filter from the item's properties (trade: equipment filters). pDPS is calculated at 20% quality, "
                                  "same as on trade." + ("" if runes_on or not has_runes else "\nCalculated WITHOUT the runes socketed in the item."))
                spin = ValueBox()
                spin.setDecimals(0)
                spin.setFixedWidth(COL_SPIN)
                spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
                h.addWidget(cb, 1)
                h.addWidget(spacer(COL_LOCK + ROW_SPACING + COL_STARS + ROW_SPACING + COL_TIER))
                add_value_boxes(h, spin)
                self.mods_box.addWidget(row)
                self.mod_rows.append((cb, spin, ef))
            if equip:
                self.scroll.show()
                self.pct_box.show()
        star_info = [(jackpots[id(sm)][0], None) if jackpots[id(sm)] else self.demand.stars(item.item_class, sm.mod.template)
                     for sm in matches]
        has_demand = any(st > 0 for st, _ in star_info)
        score_rows = []
        pseudo_at = self.mods_box.count()
        row_of_mod = {}  # id(ModLine) -> checkbox, do sum (pseudo)
        for sm, (stars, share) in zip(matches, star_info):
            row, h = make_row()
            label = RANGE_RE.sub("", sm.mod.raw)  # zakresy z kopii zaawansowanej tylko w podpowiedzi
            kind = "skill" if sm.stat_id.startswith("skill.") else sm.mod.category
            if kind in MOD_KINDS and kind != "skill":  # "Grants Skill" mówi samo za siebie
                label += f"  [{MOD_KINDS[kind][1].lower()}]"
            exact = is_exact(sm.mod.template, sm.value)
            cb = ElideCheckBox()
            tip = label
            if kind in MOD_KINDS:
                tip += f"\n\n{MOD_KINDS[kind][2]}"
            if sm.mod.adv_name or sm.mod.adv_kind:
                tip += "\nIn game: " + " ".join(x for x in (sm.mod.adv_kind, sm.mod.affix,
                                                             f"\"{sm.mod.adv_name}\"" if sm.mod.adv_name else None) if x)
            if label != sm.mod.raw:
                tip = tip.replace(label, sm.mod.raw, 1)
            cb.setToolTip(tip)
            cb.set_full_text(label)
            if kind in MOD_KINDS:
                cb.setStyleSheet(f"color:{MOD_KINDS[kind][0]};")
            tcount = self.tiers.count(item.item_class, sm.mod.template, sm.mod.affix) if sm.mod.tier else None
            worth = stars * TIER_QUALITY[tier_color(sm.mod.tier, tcount)]
            jp = jackpots[id(sm)]
            if jp is not None:  # tablety itp.: mody "jackpot" świecą na złoto i są zaznaczone
                cb.setChecked(jp[0] >= 2)
                cb.setToolTip(cb.toolTip() + f"\n\n{'✦' * jp[0] or '·'} {jp[1]}")
                if jp[0] >= 3:
                    cb.setStyleSheet("color:#ffd700; font-weight:bold;")
                    bold = cb.font()
                    bold.setBold(True)
                    cb.setFont(bold)
                    cb.set_full_text("✦ " + label)
                    row.setObjectName("jackpot")  # tylko tło wiersza, bez dzieci
                    row.setStyleSheet("#jackpot { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
                                      " stop:0 rgba(255,200,60,80), stop:0.7 rgba(255,200,60,0)); border-radius:4px; }")
                elif jp[0] == 2:
                    cb.setStyleSheet("color:#f0d68a;")
                else:
                    cb.setStyleSheet("color:#9a8f7a;")
            elif is_magic:  # magik: szukamy dokładnie jego modów (bez implicitu)
                cb.setChecked(sm.mod.category in AFFIX_CATS)
            elif has_demand:  # zaznaczamy to, czego realnie szukają gracze: popyt × jakość tieru (+ mody 🔒)
                cb.setChecked(sm.mod.category in AFFIX_CATS and (worth >= 1.2 or exact))
            else:
                cb.setChecked(sm.mod.category in AFFIX_CATS)
            if kind == "skill":
                cb.setChecked(True)
            if sm.stat_id == USES_STAT:  # tablety: liczba użyć zawsze zaznaczona i dokładna
                cb.setChecked(True)
                cb.setToolTip(cb.toolTip() + f"\n\nTablet uses: searched from min. {int(sm.value)} "
                                             f"(default {TABLET_MIN_USES}, or fewer if this tablet has fewer).")
            if sm.mod.category == "rune":
                cb.setChecked(runes_on)
                cb.setToolTip(cb.toolTip() + "\n\nRune mod" + ("." if runes_on else ": ignored (ᚱ Runes switch at the top)."))
            if item.is_unique and VARIANT_RE.match(sm.text.replace(" (Local)", "")):
                cb.setChecked(True)  # wariant unikatu (np. biom) decyduje o cenie: szukamy dokładnie tego
                cb.setToolTip(cb.toolTip() + "\n\nUnique variant: the price depends on it, so it is checked.")
                self._variant = (sm, self.client.stats.variants(sm.text) if self.client else [])
            elif item.is_unique:  # unikat: domyślnie szukamy po nazwie; zaznacz mod, by szukać egzemplarzy z takim rollem
                cb.setChecked(False)
                cb.setToolTip(cb.toolTip() + "\n\nUnique: searched by name only by default. Check this mod to find copies "
                                             "with a similar roll (value box = min).")
            if ws and not is_magic and DPS_MOD_RE.search(sm.mod.template):
                cb.setChecked(False)  # już siedzi w filtrze DPS, nie filtrujemy podwójnie
                cb.setToolTip(cb.toolTip() + "\n\nAlready counted in DPS (DPS filter at the top), so unchecked by default.")
            dk = defence_mod_key(sm.mod.template) if sm.mod.category != "rune" else None
            if dk and dk in ds and not is_magic:
                cb.setChecked(False)  # łączny Armour/Evasion/ES u góry już to liczy; liczy się wynik, nie skąd pochodzi
                cb.setToolTip(cb.toolTip() + f"\n\nAlready counted in total {names[dk]} (row at the top), "
                                             "so unchecked by default.")
            spin = ValueBox()
            spin.setDecimals(0 if sm.value is None or float(sm.value).is_integer() else 1)
            spin.setFixedWidth(COL_SPIN)
            spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
            if sm.value is None:
                spin.setEnabled(False)
                spin.setSpecialValueText("")
            if exact:
                spin.setStyleSheet("color:#ffd27a; border-color:#c8913a;")
            h.addWidget(cb, 1)
            lock = QLabel("🔒" if exact else "")
            lock.setFixedWidth(COL_LOCK)
            lock.setAlignment(Qt.AlignCenter)
            if exact:
                lock.setToolTip(LOCK_TIP)
            h.addWidget(lock)
            star_lbl = QLabel("" if item.is_unique else "★" * stars)  # na unikatach popyt modu nic nie mówi o cenie
            star_lbl.setFixedWidth(COL_STARS)
            star_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            star_lbl.setStyleSheet("color:#ffd27a; font-size:10px;" if stars >= 2 else "color:#b8a27a; font-size:10px;")
            star_lbl.setToolTip(f"Demand: {'★' * stars or 'none'}" + (f" ({share * 100:.0f}% of rares in this slot on top "
                                                                      f"characters have this mod)" if share is not None else ""))
            h.addWidget(star_lbl)
            count = self.tiers.count(item.item_class, sm.mod.template, sm.mod.affix) if sm.mod.tier else None
            if sm.mod.category in AFFIX_CATS:
                score_rows.append((stars, sm.mod.tier, count))
            if sm.mod.tier:
                color = tier_color(sm.mod.tier, count)
                badge = QLabel(f"T{sm.mod.tier}")
                badge.setAlignment(Qt.AlignCenter)
                badge.setFixedWidth(COL_TIER)
                badge.setStyleSheet(f"color:{color}; border:1px solid {color}; border-radius:3px; "
                                    f"font-weight:bold; font-size:10px; padding:0px;")
                badge.setToolTip(f"Tier {sm.mod.tier}" + (f" of {count} (T1 = best, data: poe2db.tw)" if count
                                                          else " (no data on the number of tiers)"))
                h.addWidget(badge)
            elif kind == "skill" and sm.value is not None and sm.value >= MAX_SKILL_LEVEL:  # skill na max poziomie
                badge = QLabel(rainbow("MAX"))
                badge.setAlignment(Qt.AlignCenter)
                badge.setFixedWidth(COL_TIER)
                badge.setStyleSheet("border:1px solid #ffd27a; border-radius:3px; font-size:9px; padding:0px;")
                badge.setToolTip(f"Skill level {int(sm.value)}: the maximum.")
                h.addWidget(badge)
            elif item.is_unique and roll_quality(sm.mod.raw) is not None:  # unikat: jak dobry jest roll
                rq = roll_quality(sm.mod.raw)
                color = "#8fd18f" if rq >= 0.67 else "#e8c060" if rq >= 0.34 else "#e89a4c"
                is_max = rq >= 0.999
                badge = QLabel(f"{rq * 100:.0f}%")
                if is_max and stars >= 2:  # perfekcyjny roll poszukiwanej statystyki: tęczowe MAX
                    badge.setText(rainbow("MAX"))
                    color = "#ffd27a"
                elif is_max:
                    badge.setText("MAX")
                badge.setAlignment(Qt.AlignCenter)
                badge.setFixedWidth(COL_TIER)
                badge.setStyleSheet(f"color:{color}; border:1px solid {color}; border-radius:3px; "
                                    f"font-weight:bold; font-size:9px; padding:0px;")
                badge.setToolTip(("PERFECT ROLL (max of the range)" + (" of a sought-after stat" if stars >= 2 else "")
                                  if is_max else f"Roll: {rq * 100:.0f}% of the possible range (0% = worst, 100% = perfect).")
                                 + f"\n{sm.mod.raw}")
                h.addWidget(badge)
            else:
                h.addWidget(spacer(COL_TIER))
            add_value_boxes(h, spin)
            self.mods_box.addWidget(row)
            self.mod_rows.append((cb, spin, sm))
            row_of_mod[id(sm.mod)] = (cb, stars)
        if self.cfg.get("pseudo_totals", True) and not item.is_unique and not is_magic:
            for i, pm in enumerate(pseudo_matches(item, runes_on)):
                parts = [row_of_mod[id(m)] for m in pm.covers if id(m) in row_of_mod]
                row, h = make_row()
                cb = ElideCheckBox()
                cb.set_full_text(f"{pm.text}  [total]")
                cb.setStyleSheet(f"color:{MOD_KINDS['pseudo'][0]}; font-weight:bold;")
                cb.setToolTip(f"{pm.text}\n\nCounts: " + ", ".join(m.raw for m in pm.covers) + "\n\n" + MOD_KINDS["pseudo"][2])
                cb.setChecked(any(c.isChecked() for c, _ in parts) or not parts)
                for c, _ in parts:
                    if c.isChecked():
                        c.setChecked(False)
                        c.setToolTip(c.toolTip() + "\n\nCounted in the total at the top, so unchecked.")
                stars = max((st for _, st in parts), default=0)
                spin = ValueBox()
                spin.setDecimals(0)
                spin.setFixedWidth(COL_SPIN)
                spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
                h.addWidget(cb, 1)
                h.addWidget(spacer(COL_LOCK))
                star_lbl = QLabel("★" * stars)
                star_lbl.setFixedWidth(COL_STARS)
                star_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                star_lbl.setStyleSheet("color:#ffd27a; font-size:10px;" if stars >= 2 else "color:#b8a27a; font-size:10px;")
                h.addWidget(star_lbl)
                h.addWidget(spacer(COL_TIER))
                add_value_boxes(h, spin)
                self.mods_box.insertWidget(pseudo_at + i, row)
                self.mod_rows.append((cb, spin, pm))
        self.apply_pct()
        if score_rows and has_demand and not item.is_unique:
            sc = item_score(score_rows)
            col = "#8fd18f" if sc >= 6 else "#e6d36a" if sc >= 3 else "#e89a4c"
            wanted = sum(1 for st, _, _ in score_rows if st > 0)
            self.score_lbl.setText(f"<span style='color:{col};font-size:14px;font-weight:bold'>Score: {sc}/10</span>"
                                   f"<span style='color:#9a8f7a'> · wanted mods: {wanted}</span>")
            self.score_lbl.show()
        n = len(self.mod_rows)
        rows_h = n * ROW_H + max(0, n - 1) * self.mods_box.spacing() + 2
        self.scroll.setFixedHeight(min(rows_h, 9 * ROW_H + 8 * self.mods_box.spacing()))
        self.show_near_cursor(keep_pos)
        if self.mod_rows:
            self.scroll.show()
            self.pct_box.setVisible(True)
        any_checked = any(cb.isChecked() for cb, _, _ in self.mod_rows)
        auto = any_checked and (self.cfg.get("auto_search_rares", False)
                                or ("Tablet" in item.item_class and self.cfg.get("auto_search_tablets", True)))
        if self._variant and len(self._variant[1]) > 1:
            n = len(self._variant[1])
            self.variant_lbl.setText(f"<a href='variants' style='color:#ffd27a'>▸ Prices for every variant</a>"
                                     f"<span style='color:#8a8070;font-size:11px'> ({n} searches, one by one)</span>")
            self.variant_lbl.show()
        if item.is_unique or item.is_gem or auto:  # unikaty po nazwie, gemy po nazwie i poziomie, rary wg popytu
            self.run_search()
        else:
            self.result_lbl.setText("Check the mods and click <b>Search</b>.")

    UNIQ_COLS = 2
    UNIQ_ICON = 44

    def unique_candidates(self, item: ParsedItem) -> list[str]:
        """Unikaty, które mogą mieć tę bazę (z danych trade /data/items, bez żadnego wyszukiwania)."""
        if not (self.client and item.is_unique and item.unidentified and item.name == item.base_line):
            return []
        base = self.client.resolve_base(item) or item.base_line
        names = []
        for c in self.client.items.get("result", []):
            for e in c.get("entries", []):
                if e.get("name") and e.get("type") == base and e.get("flags", {}).get("unique", True) \
                        and not e["name"].isupper():  # trade ma też zaślepki typu "INCOMPLETE"
                    if e["name"] not in names:
                        names.append(e["name"])
        return names

    def setup_unique_picker(self, item: ParsedItem):
        self.unique_pick = None
        while self.uniq_grid.count():
            w = self.uniq_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.uniq_btns = {}
        names = self.unique_candidates(item)
        if len(names) == 1:  # tylko jeden możliwy unikat: od razu szukamy właśnie jego
            self.unique_pick = names[0]
            self.uniq_hint.setText(f"Only one unique uses this base: <b>{html.escape(names[0])}</b>.")
        elif names:
            self.uniq_hint.setText("Which unique is it? Click one to search only that unique "
                                   "(none picked = any unique on this base).")
        self.uniq_w.setVisible(bool(names))
        for i, name in enumerate(names):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(name == self.unique_pick)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(name)
            b.setIconSize(QSize(self.UNIQ_ICON, self.UNIQ_ICON))
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            if name in self.unique_art.get("art", {}):  # miejsce na obrazek: równe kafelki
                b.setFixedHeight(self.UNIQ_ICON + 8)
            b.setStyleSheet("QPushButton { font-family:'Segoe UI'; font-size:10px; color:#c9b38a; border:1px solid #3a332a;"
                            " background:transparent; padding:2px; border-radius:3px; text-align:left; }"
                            " QPushButton:checked { color:#ffb35a; border-color:#ffb35a; background:rgba(255,179,90,0.08); }"
                            " QPushButton:hover { border-color:#8a7650; }")
            b.clicked.connect(lambda _=False, n=name: self.pick_unique(n))
            self.uniq_btns[name] = b
            self.uniq_grid.addWidget(b, i // self.UNIQ_COLS, i % self.UNIQ_COLS)
            self.load_art(name)

    def pick_unique(self, name: str):
        self.unique_pick = None if self.unique_pick == name else name
        for n, b in self.uniq_btns.items():
            b.setChecked(n == self.unique_pick)
        self.run_search(force=True)

    def art_file(self, name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")
        return ROOT / "cache" / "art" / f"{safe}.webp"

    def load_art(self, name: str):
        """Obrazek unikatu: z cache/art albo raz pobrany z cdn.poe2db.tw w tle (brak = sama nazwa)."""
        f = self.art_file(name)
        if f.exists():
            self.on_art_ready(name)
            return
        rel = self.unique_art.get("art", {}).get(name)
        if not rel or name in self._art_loading:
            return
        self._art_loading.add(name)
        url = self.unique_art.get("base", "https://cdn.poe2db.tw/image/Art/2DItems/") + rel + self.unique_art.get("ext", ".webp")

        def work():
            try:
                import requests
                r = requests.get(url, timeout=8, headers={"User-Agent": "BobiTrade (personal PoE2 price checker)"})
                if r.ok and r.content[:4] == b"RIFF":
                    f.parent.mkdir(parents=True, exist_ok=True)
                    tmp = f.with_suffix(".tmp")
                    tmp.write_bytes(r.content)
                    os.replace(tmp, f)
                    self.bridge.art_ready.emit(name)
            except Exception:  # noqa: BLE001
                pass  # bez obrazka zostaje sama nazwa
        threading.Thread(target=work, daemon=True).start()

    def on_art_ready(self, name: str):
        b = self.uniq_btns.get(name)
        if not b:
            return
        pm = QPixmap(str(self.art_file(name)))
        if pm.isNull():
            return
        b.setIcon(QIcon(pm.scaled(self.UNIQ_ICON, self.UNIQ_ICON, Qt.KeepAspectRatio, Qt.SmoothTransformation)))

    def copy_stash_search(self):
        """Kopiuje do schowka tekst wyszukiwania z zaznaczonych modów (gra sama nic nie dostaje)."""
        temps = [sm.mod.template for cb, _, sm in self.mod_rows
                 if cb.isChecked() and getattr(sm, "mod", None) is not None and not isinstance(sm, EquipFilter)
                 and sm.mod.category != "pseudo" and not sm.stat_id.startswith("skill.")]
        text = stash_search(temps) or (f'"{self.item.base_line}"' if self.item and self.item.base_line else "")
        if not text:
            return
        try:
            pyperclip.copy(text)
        except Exception:  # noqa: BLE001
            return
        QToolTip.showText(QCursor.pos(), f"Copied: {text}", self.find_btn)

    def weakest_checked(self):
        """Najmniej ważny zaznaczony mod (najmniej gwiazdek, potem najsłabszy tier); bez modów 🔒, skilli i filtrów u góry."""
        item = self.item
        if not item:
            return None
        best = None
        for cb, spin, sm in self.mod_rows:
            if not cb.isChecked() or getattr(sm, "mod", None) is None or isinstance(sm, EquipFilter):
                continue
            if sm.stat_id.startswith("skill.") or sm.stat_id == USES_STAT or is_exact(sm.mod.template, sm.value):
                continue
            if sm.mod.category == "pseudo":  # suma resów/atrybutów: zwykle to, czego szukają kupujący
                stars, worth = 2, 2.0
            else:
                stars, _ = self.demand.stars(item.item_class, sm.mod.template)
                count = self.tiers.count(item.item_class, sm.mod.template, sm.mod.affix) if sm.mod.tier else None
                worth = stars * TIER_QUALITY[tier_color(sm.mod.tier, count)]
            key = (worth, stars, -(sm.mod.tier or 0))
            if best is None or key < best[0]:
                best = (key, cb)
        return (best[1],) if best else None

    def relax(self):
        """'Luzowanie' wyszukiwania: odznacza najmniej ważny mod i szuka jeszcze raz (1 wyszukiwanie, tylko na klik)."""
        weakest = self.weakest_checked()
        if weakest is None:
            return
        weakest[0].setChecked(False)
        self.run_search()

    def run_search(self, force: bool = False):
        """force = kliknięty Search: przerywa trwające wyszukiwanie (jego wynik zostanie pominięty) i szuka od nowa."""
        if not self.item or not self.client:
            return
        if self._busy and not force:  # zmiana w trakcie: po obecnym zrobimy jedno z najnowszymi ustawieniami
            self._again = True
            return
        self._busy = True
        self._again = False
        self._gen += 1
        gen = self._gen
        shown = self.currency.currentData()
        cur = "divine" if shown == "auto" else shown  # w tej walucie liczymy
        item = self.item
        qitem = item
        if self.unique_pick and item.unidentified and item.is_unique:
            qitem = copy.copy(item)  # wybrany obrazek: szukamy tylko tego unikatu (nadal niezidentyfikowanego)
            qitem.name = self.unique_pick
        selected = [(sm, min_of(spin), max_of(spin))
                    for cb, spin, sm in self.mod_rows if cb.isChecked()]
        flags = self.flag_options()
        self.result_lbl.setText("Searching… <span style='color:#9a8f7a;font-size:11px'>(change mods and click "
                                "Search again to restart)</span>")

        def work():
            try:
                if item.is_stackable:
                    try:  # najpierw oficjalny Bulk Exchange na trade
                        ex = self.client.exchange_price(item, shown)
                    except RateLimitError:
                        raise
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()
                        ex = None
                    if ex and ex.levels:
                        self.bridge.result.emit(("exchange", ex, shown, item, gen))
                        return
                    res = self.client.stackable_price(item, cur)
                    self.bridge.result.emit(("stack", res, shown, item, gen))
                    return
                q = self.client.build_query(qitem, selected, self.cfg["status"], self.cfg.get("same_base", False),
                                         flags)
                self.bridge.result.emit(("trade", self.client.search(q, cur), shown, item, gen))
            except RateLimitError as e:
                self.bridge.result.emit(("error", str(e), cur, item, gen))
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                self.bridge.result.emit(("error", f"Error: {e}", cur, item, gen))

        threading.Thread(target=work, daemon=True).start()

    def compare_variants(self):
        """Ceny każdego wariantu unikatu (np. 6 biomów Mastered Domain). Tylko po kliknięciu, wyszukiwania po kolei."""
        if not (self._variant and self.item and self.client) or self._busy:
            return
        sm, variants = self._variant
        item, gen = self.item, self._gen
        shown = self.currency.currentData()
        cur = "divine" if shown == "auto" else shown
        base = [(s, min_of(spin), max_of(spin)) for cb, spin, s in self.mod_rows if cb.isChecked() and s is not sm]
        flags = self.flag_options()
        status, same = self.cfg["status"], self.cfg.get("same_base", False)
        self.variant_lbl.setText("<span style='color:#9a8f7a'>Checking every variant…</span>")

        def work():
            rows = []
            for name, sid in variants:
                v = copy.copy(sm)
                v.stat_id, v.alt_ids, v.fixed_ids = sid, (), (sid,)
                try:
                    res = self.client.search(self.client.build_query(item, base + [(v, None, None)], status, same, flags), cur)
                    vals = sorted(l.converted for l in res.listings if l.converted is not None)
                    while len(vals) >= 3 and vals[0] < OUTLIER_RATIO * statistics.median(vals[1:4]):
                        vals.pop(0)
                    price = f"<b>{self.money(vals[0], cur)}</b>" if vals else "no offers"
                    rows.append(f"{html_escape(name)}: {price}" + (f" <span style='color:#8a8070'>({res.total})</span>"
                                                                     if vals else ""))
                except RateLimitError:
                    rows.append(f"{html_escape(name)}: <span style='color:#e89a4c'>rate limit, try later</span>")
                    break
                except Exception as e:  # noqa: BLE001
                    rows.append(f"{html_escape(name)}: <span style='color:#e89a4c'>error</span>")
                    print("variant search failed:", e)
            self.bridge.variants_done.emit((gen, "<span style='color:#e8dcc0'>" + " · ".join(rows) + "</span>"))

        threading.Thread(target=work, daemon=True).start()

    def on_variants_done(self, payload):
        gen, text = payload
        if gen == self._gen:
            self.variant_lbl.setText(text)

    def verdict(self, data, cur: str) -> str:
        """Sugerowana cena = najtańsza WIARYGODNA oferta minus 5%.

        Zawyżone oferty nic nie zmieniają, bo patrzymy od dołu. Mediany nie używamy, bo ciągną ją w górę ludzie,
        którzy wystawiają za drogo. Pomijamy tylko podejrzanie tanie oferty na samym dole (fejk / pomyłka),
        a przy 1–2 ofertach mówimy wprost, że cena jest niepewna."""
        vals = sorted(l.converted for l in data.listings if l.converted is not None)
        if not vals or not self.client:
            return ""
        skipped = 0
        while len(vals) >= 3 and vals[0] < OUTLIER_RATIO * statistics.median(vals[1:4]):
            vals.pop(0)
            skipped += 1
        suggested = vals[0] * 0.95
        qcur = "divine" if cur == "auto" else cur
        note = (f"<br><span style='color:#9a8f7a;font-size:11px'>skipped {skipped} suspiciously cheap "
                f"offer{'s' if skipped > 1 else ''}</span>") if skipped else ""
        in_chaos = self.client.prices.convert(suggested, qcur, "chaos")
        if in_chaos is not None and in_chaos < self.cfg.get("min_worth_listing_chaos", 1.0):
            return f"<span style='color:#e89a4c'><b>✗ not worth listing</b> (~{self.money(suggested, cur)})</span>" + note
        if len(vals) < 3:
            return (f"<span style='color:#e8c060'><b>? ~{self.money(suggested, cur)}</b> · only {len(vals)} "
                    f"offer{'s' if len(vals) > 1 else ''}, price uncertain</span>" + note)
        return f"<span style='color:#8fd18f'><b>✓ list for ~{self.money(suggested, cur)}</b></span>" + note

    def show_card(self, caption: str, value: str, side: str):
        self.card.setText(
            f"<table width='100%'><tr><td>"
            f"<span style='color:#c8a46a;font-size:10px;letter-spacing:1px'>{caption}</span><br>"
            f"<span style='color:#ffd27a;font-size:26px;font-weight:bold'>{value}</span></td>"
            f"<td align='right' style='color:#d8cbb0;font-size:12px'>{side}</td></tr></table>")
        self.card.show()

    def on_result(self, payload):
        kind, data, cur, item = payload[:4]
        if len(payload) > 4 and payload[4] != self._gen:
            return  # wynik przerwanego wyszukiwania: nowsze już trwa
        self._busy = False
        if self._again:  # w trakcie zmieniono przedmiot/ustawienia: ten wynik jest nieaktualny
            self._again = False
            self.run_search()
            return
        if item is not self.item:
            return
        self.items_btn.hide()
        self.prices_btn.hide()
        if kind == "error":
            self.card.hide()
            self.result_lbl.setText(f"<span style='color:#e06060'>{data}</span>")
        elif kind == "exchange":
            self.last_url = data.url
            p0, st0, n0 = data.levels[0]
            side = f"<b>{st0}</b> in stock at this price<br><span style='color:#9a8f7a'>({n0} offers)</span>"
            self.show_card("PRICE PER UNIT · BULK EXCHANGE", fmt(p0, data.pay), side)
            self.remember(item, f"{fmt(p0, data.pay)} / unit", data.url)
            self.show_calc(p0, data.pay, item.stack_size)
            if data.skipped:
                side += ("<br><span style='color:#9a8f7a;font-size:11px'>ignored suspiciously cheap: "
                         + ", ".join(f"{fmt(p, data.pay)} ({st} pcs)" for p, st, _ in data.skipped) + "</span>")
                self.show_card("PRICE PER UNIT · BULK EXCHANGE", fmt(p0, data.pay), side)
            if data.tried:
                side += ("<br><span style='color:#9a8f7a;font-size:11px'>few offers for "
                         + "/".join(SHORT.get(c, c) for c in data.tried) + f", showing the {data.pay} market</span>")
                self.show_card("PRICE PER UNIT · BULK EXCHANGE", fmt(p0, data.pay), side)
            rows = [f"<tr><td style='color:#9a8f7a;font-size:11px;padding-right:10px'>{fmt(p, data.pay)}</td>"
                    f"<td style='color:#9a8f7a;font-size:11px' align='right'>{st} in stock · {n} offers</td></tr>"
                    for p, st, n in data.levels[1:4]]
            head = "<span style='color:#c8a46a;font-size:10px;letter-spacing:1px'>NEXT PRICES</span>" if rows else ""
            self.result_lbl.setText(head + "<table width='100%'>" + "".join(rows) + "</table>"
                                    "<span style='color:#7a7060;font-size:10px'>source: official trade (Bulk Exchange), "
                                    f"cheapest online offers for {data.pay}</span>")
        elif kind == "stack":
            if not data:
                self.result_lbl.setText("poe.ninja has no price for this currency.")
            else:
                val, _ = data
                self.show_card("PRICE PER UNIT", self.money(val, cur), "source: poe.ninja")
                self.remember(item, f"{self.money(val, cur)} / unit", None)
                self.show_calc(val, "divine" if cur == "auto" else cur, item.stack_size)
                self.result_lbl.setText("")
        else:
            self.last_url = data.url
            self.last_result = (item, data)
            summ = data.summary()
            if not data.listings:
                weakest = self.weakest_checked()
                msg = f"No offers (found {data.total})."
                if weakest is not None:
                    msg += (f" <a href='relax' style='color:#ffd27a'>Drop “{html.escape(weakest[0].full_text)}” "
                            f"and search again</a>")
                else:
                    msg += " Uncheck some mods or lower the value %."
                self.result_lbl.setText(msg)
            else:
                cheapest = data.listings[0]
                best = (self.money(summ["min"], cur) if summ else f"{cheapest.amount:g} {cheapest.currency}")
                side = (f"median of 10 cheapest: <b>{self.money(summ['median'], cur)}</b><br>" if summ else "")
                side += f"offers on market: <b>{data.total}</b>"
                side += "<br>" + self.verdict(data, cur)
                self.show_card("CHEAPEST ON MARKET", best, side)
                self.remember(item, f"from {best}", data.url)
                self.last_trade = (data, cur)
                self.render_listings(data, cur)
        self.fit()


def setup_logging():
    """Bez czarnego okna (pythonw) print/traceback idą do pliku price-checker.log."""
    if sys.stdout is None or sys.stderr is None or "--log" in sys.argv:
        f = open(ROOT / "price-checker.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = f
        print(f"\n=== start {time.strftime('%Y-%m-%d %H:%M:%S')} ===")


TOOLTIP_DELAY_MS = 60  # domyślnie Qt czeka ok. 700 ms


class FastTooltipStyle(QProxyStyle):
    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.SH_ToolTip_WakeUpDelay:
            return TOOLTIP_DELAY_MS
        if hint == QStyle.SH_ToolTip_FallAsleepDelay:
            return 0
        return super().styleHint(hint, option, widget, returnData)


def main():
    setup_logging()
    cfg = load_config()
    app = QApplication(sys.argv)
    app.setStyle(FastTooltipStyle(app.style()))  # podpowiedzi prawie od razu po najechaniu
    app.setQuitOnLastWindowClosed(False)
    # Jedna blokada dla wszystkich kopii (stabilna, robocza): dwie naraz = dwa hooki na Ctrl+D = podwójne zapytania do GGG.
    lock = QLockFile(str(Path(QDir.tempPath()) / "poe2-price-checker.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, "BobiTrade",
                                "BobiTrade is already running (icon next to the clock).\n"
                                "Quit it first, so only one copy sends requests to GGG.")
        return
    bridge = Bridge()
    overlay = Overlay(cfg, bridge)
    tray = None

    def notify(msg: str):
        print(msg)
        bridge.status.emit(msg)

    def data_text() -> str:
        meta = overlay.demand.meta
        when = meta.get("updated") or "19.12"
        chars = meta.get("characters") or 100
        txt = f"Mod stars: {when}, {chars} characters"
        c = overlay.client
        if c is not None and c.prices:
            txt += f" · prices {time.strftime('%H:%M', time.localtime(c.prices.loaded_at))}"
        return txt

    def rates_text() -> str:
        c = overlay.client
        if c is None or not c.prices:
            return "Rates: loading…"
        d = c.prices.div_value
        if "chaos" not in d or "exalted" not in d:
            return "Rates: unavailable"
        src = "official trade" if c.prices.official else "poe.ninja"
        return f"Rates: 1 div = {1 / d['chaos']:.1f} c · 1 c = {d['chaos'] / d['exalted']:.1f} ex  ({src})"

    def init_client():
        try:
            overlay.client = TradeClient(cfg["league"], cfg.get("poesessid") or None, cfg.get("manual_rates"))
            overlay.client.limiter.on_warn = notify  # dymek przy ikonce, gdy zbliżamy się do limitów GGG
            bad_league = overlay.client.check_league()  # najpierw liga: przy złej nie ma sensu pytać o kurs
            if bad_league:
                notify(bad_league)
                return
            try:
                overlay.client.refresh_official_rates()  # kurs div/chaos/ex z oficjalnego trade (2 zapytania)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            msg = f"Ready. League: {cfg['league']}. Hover an item in game and press {cfg['hotkey'].upper()}."
            if overlay.client.prices.error:
                msg += f" (Note: {overlay.client.prices.error}, prices only in their original currency)"
            notify(msg)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            notify(f"Could not load trade data: {e}")

    threading.Thread(target=init_client, daemon=True).start()

    def refresh_prices():  # kursy z poe.ninja odświeżane w tle (co godzinę), bez zapytań do GGG
        client = overlay.client
        if client is None:
            return

        def work():
            try:
                client.refresh_prices()
                client.refresh_official_rates()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        threading.Thread(target=work, daemon=True).start()

    price_timer = QTimer(interval=10 * 60 * 1000)
    price_timer.timeout.connect(refresh_prices)
    price_timer.start()

    def on_saved(league_changed: bool = False):
        save_config(cfg)
        overlay.sync_from_config()
        if tray:
            tray.setToolTip(f"BobiTrade ({cfg['hotkey'].upper()})")
        if league_changed:
            overlay.client = None
            threading.Thread(target=init_client, daemon=True).start()

    dialogs = []

    def open_settings():
        if dialogs and dialogs[0].isVisible():
            dialogs[0].raise_()
            dialogs[0].activateWindow()
            return
        dialogs[:] = [SettingsDialog(cfg, on_saved, STYLE)]
        dialogs[0].show()
        dialogs[0].raise_()
        dialogs[0].activateWindow()

    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = Tray(cfg, ROOT, open_settings, app.quit, history=lambda: list(overlay.history), rates=rates_text,
                    data_info=data_text)
        tray.show()
        bridge.status.connect(lambda m: tray.showMessage("BobiTrade", m, tray.icon(), 4000))
        upd = {"url": None, "shown": 0.0}

        def on_update(ver, url):
            upd["url"], upd["shown"] = url, time.time()
            tray.showMessage("BobiTrade", f"New version {ver} is available. Click to download.", tray.icon(), 15000)

        def on_msg_click():
            if upd["url"] and time.time() - upd["shown"] < 20:  # klik w dymek o nowej wersji
                QDesktopServices.openUrl(QUrl(upd["url"]))
        bridge.update_found.connect(on_update)
        tray.messageClicked.connect(on_msg_click)
        if parse_version(APP_VERSION):  # tylko paczki z numerem wersji (nie kopia dev)
            QTimer.singleShot(30_000, lambda: threading.Thread(target=check_update, args=(bridge,), daemon=True).start())
            upd_timer = QTimer(app)
            upd_timer.timeout.connect(lambda: threading.Thread(target=check_update, args=(bridge,), daemon=True).start())
            upd_timer.start(24 * 3600 * 1000)

    busy = threading.Lock()

    def on_hotkey(signal=None):
        signal = signal or bridge.item_copied
        if not hotkey_allowed(cfg, foreground_title()):
            return
        if not busy.acquire(blocking=False):
            return
        try:
            marker = f"__pc_{time.time()}__"
            try:
                old = pyperclip.paste()
            except Exception:  # noqa: BLE001
                old = ""
            pyperclip.copy(marker)
            # Jedno naciśnięcie = jedno skopiowanie opisu (funkcja samej gry). Najpierw kopia
            # zaawansowana (z tierami modów), a gdy nic nie przyjdzie, zwykłe Ctrl+C.
            text = ""
            # Ctrl+G (tablety): tylko zwykłe Ctrl+C. Bez Alt gra nie zostaje z "przytrzymanym" Alt i
            # zawieszonym opisem przedmiotu przy szybkim klikaniu.
            combos = ("ctrl+c",) if signal is bridge.tablet_copied else ("ctrl+alt+c", "ctrl+c")
            for combo in combos:
                keyboard.send(combo)
                for _ in range(25):
                    time.sleep(0.02)
                    text = pyperclip.paste()
                    if text != marker:
                        break
                if text and text != marker:
                    break
            if "ctrl+alt+c" in combos:
                # szybkie klikanie potrafi zostawić w grze "wciśnięty" Alt (opis z tierami wisi na ekranie):
                # zawsze wysyłamy puszczenie Alt na koniec
                try:
                    keyboard.release("alt")
                except Exception:  # noqa: BLE001
                    pass
            got = bool(text) and text != marker
            if not got and signal is bridge.item_copied:
                # Ctrl+D na nagrodzie ekspedycji (gra nic nie skopiowała): bierzemy nagrodę z ostatniego
                # odczytu Alt+D, bez nowego zdjęcia ekranu, i sprawdzamy ją dokładnie na Currency Exchange
                pos = QCursor.pos()
                hit = rewards_win.reward_at(pos.x(), pos.y())
                if hit is not None:
                    pyperclip.copy(old)
                    if hit.gem_level:
                        fake = reward_prices.reward_item_text(hit.name, 1, hit.gem_level, hit.support)
                    else:
                        disp = overlay.client.prices.display.get(hit.name, hit.name) if overlay.client else hit.name
                        fake = reward_prices.reward_item_text(disp, hit.qty)
                    if overlay.isVisible() and overlay.item and overlay.item.raw_text == fake.strip():
                        bridge.hide_overlay.emit()  # drugie Ctrl+D na tej samej nagrodzie zamyka okienko
                    else:
                        signal.emit(fake)
                    return
            if signal is bridge.item_copied and overlay.isVisible():
                # okienko otwarte: ten sam przedmiot (albo nic pod kursorem) -> zamknij; inny przedmiot -> pokaż nowy
                cur = overlay.item.raw_text if overlay.item else None
                if not got or (cur is not None and text.replace("\r\n", "\n").strip() == cur):
                    bridge.hide_overlay.emit()
                    if not got:
                        pyperclip.copy(old)
                    return
            if got:
                signal.emit(text)
            else:
                pyperclip.copy(old)
        finally:
            busy.release()

    # ---- Alt+D: ceny nagród ekspedycji (1 zdjęcie ekranu + 1 OCR na naciśnięcie, ceny z poe.ninja)
    rewards_win = reward_prices.RewardOverlay()
    reward_busy = {"on": False, "gen": 0}
    GEM_SEARCHES_PER_PRESS = 6  # gemy z Runeshape Combinations: najwyżej tyle wyszukiwań na jedno Alt+D

    def on_rewards_hidden():
        if not reward_busy["on"]:
            reward_busy["gen"] += 1  # schowane etykiety: kolejne ceny gemów nie są już potrzebne

    rewards_win.on_hide = on_rewards_hidden

    def reward_money(v_div: float) -> str:
        cur = cfg.get("display_currency", "auto")
        if cur == "auto":
            return overlay.money(v_div, "auto")
        return fmt(overlay.client.prices.convert(v_div, "divine", cur) if overlay.client else None, cur)

    def on_rewards_requested():
        if rewards_win.isVisible():  # drugie naciśnięcie = schowaj
            rewards_win.hide()
            return
        if reward_busy["on"]:
            return
        if not overlay.client:
            bridge.status.emit("Prices are still loading, try again in a moment.")
            return
        if not reward_prices.ocr_available():
            bridge.status.emit(reward_prices.OCR_MISSING)
            return
        reward_busy["on"] = True
        try:
            img, screen = reward_prices.grab_screen()
        except Exception as e:  # noqa: BLE001
            reward_busy["on"] = False
            bridge.status.emit(f"Screen capture failed ({e.__class__.__name__}).")
            return
        dpr = img.devicePixelRatio() or 1.0
        client = overlay.client
        by_name = dict(client.prices.by_name)
        gem_names = client.gem_names()
        reward_busy["gen"] += 1
        gen = reward_busy["gen"]
        status = cfg["status"]

        def work():
            try:
                lines, scale = reward_prices.ocr_lines(img)
                found = reward_prices.match_rewards(lines, by_name, gem_names)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                bridge.rewards_ready.emit((gen, screen, [], 1.0, dpr, f"Reading the screen failed: {e}"))
                return
            gems = [r for r in found if r.gem_level]
            for r in gems:  # najpierw to, co już znamy (bez wyszukiwania)
                known, price = client.cached_gem_price(r.name, r.gem_level)
                if known:
                    r.unit_div, r.pending = price or 0.0, False
            note = "" if found else "No priced rewards found on screen (open the Expedition reward window first)."
            todo = sorted((r for r in gems if r.pending), key=lambda r: -r.gem_level)
            if len(todo) > GEM_SEARCHES_PER_PRESS:
                note = (f"{len(todo) - GEM_SEARCHES_PER_PRESS} gem prices not checked (search limit per press). "
                        "Press again in a moment for the rest.")
            for r in todo[GEM_SEARCHES_PER_PRESS:]:
                r.pending = False
            bridge.rewards_ready.emit((gen, screen, found, scale, dpr, note))
            for r in todo[:GEM_SEARCHES_PER_PRESS]:
                if gen != reward_busy["gen"]:
                    break  # okno schowane albo nowe Alt+D: nie szukamy dalej
                try:
                    r.unit_div = client.gem_price(r.name, r.gem_level, status) or 0.0
                except RateLimitError:
                    note = "Trade rate limit: some gem prices not checked, try later."
                    for x in todo:
                        x.pending = False
                    bridge.rewards_ready.emit((gen, screen, found, scale, dpr, note))
                    return
                except Exception as e:  # noqa: BLE001
                    print("gem price failed:", e)
                    r.unit_div = 0.0
                r.pending = False
                bridge.rewards_ready.emit((gen, screen, found, scale, dpr, note))

        threading.Thread(target=work, daemon=True).start()

    def on_rewards_ready(payload):
        gen, screen, found, scale, dpr, note = payload
        if gen != reward_busy["gen"]:
            return
        labels = reward_prices.build_labels(found, scale, dpr, reward_money)
        if not reward_busy["on"]:  # dopisana cena gemu: tylko gdy etykiety wciąż wiszą
            if rewards_win.isVisible():
                rewards_win.update_labels(labels, note)
            return
        reward_busy["on"] = False
        rewards_win.show_labels(screen, labels, note, found)

    # ---- Alt+F: ocena run w Runeshape Combinations (1 zdjęcie ekranu na naciśnięcie, bez zapytań do trade)
    runes_win = rune_check.RuneOverlay()
    rune_templates = rune_check.RuneTemplates(ROOT)
    rune_busy = {"on": False}

    def on_runes_requested():
        if runes_win.isVisible():  # drugie naciśnięcie = schowaj
            runes_win.hide()
            return
        if rune_busy["on"]:
            return
        if rune_check.np is None:
            bridge.status.emit(rune_check.NUMPY_MISSING)
            return
        rune_busy["on"] = True
        try:
            img, screen = reward_prices.grab_screen()
        except Exception as e:  # noqa: BLE001
            rune_busy["on"] = False
            bridge.status.emit(f"Screen capture failed ({e.__class__.__name__}).")
            return
        dpr = img.devicePixelRatio() or 1.0

        def work():
            try:
                hits = rune_templates.scan(img)
                known = [h for h in hits if h.name]
                note = "" if known else "No runes found on screen (open the Runeshape Combinations window first)."
                bridge.runes_ready.emit((screen, hits, dpr, note))
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                bridge.runes_ready.emit((screen, [], dpr, f"Reading the screen failed: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def on_runes_ready(payload):
        rune_busy["on"] = False
        screen, hits, dpr, note = payload
        runes_win.show_marks(screen, hits, dpr, note)

    bridge.runes_requested.connect(on_runes_requested)
    bridge.runes_ready.connect(on_runes_ready)
    keyboard.hook(make_hotkey_hook(cfg, bridge.runes_requested.emit, keyboard.is_pressed,
                                   key_cfg="rune_hotkey"), suppress=True)

    bridge.rewards_requested.connect(on_rewards_requested)
    bridge.rewards_ready.connect(on_rewards_ready)
    keyboard.hook(make_hotkey_hook(cfg, bridge.rewards_requested.emit, keyboard.is_pressed,
                                   key_cfg="reward_hotkey"), suppress=True)

    # ---- Ctrl+G: ocena tabletu z wag poe2way (bez zapytań do trade)
    impact = overlay.impact
    tablet_win = tablet_check.TabletPopup()

    bases = tablet_check.BasePrices(ROOT)
    last_tablet = {"text": None}

    def fetch_base(ttype):
        # 1 wyszukiwanie na typ tabletu na dobę, tylko po naciśnięciu Ctrl+G (jak każde inne sprawdzenie)
        try:
            sr = overlay.client.search(tablet_check.base_query(ttype, cfg.get("status", "securable")), "chaos", 10)
            vals = sorted(l.converted for l in sr.listings if l.converted is not None)
            if vals:
                bases.put(ttype, statistics.median(vals))
        except Exception as e:  # noqa: BLE001
            print("tablet base price failed:", e)
        finally:
            bases.busy.discard(ttype)
            bridge.tablet_ready.emit(ttype)

    waystones = tablet_check.WaystoneMods(ROOT)

    def on_tablet(text, reshow=False):
        try:
            rate_tablet(text, reshow)
        except Exception:  # noqa: BLE001  błąd ma być widoczny na ekranie, a nie tylko w logu
            traceback.print_exc()
            tablet_win.show_error(QCursor.pos())

    def rate_tablet(text, reshow=False):
        ws = waystones.evaluate(text)
        if ws.is_waystone:  # ten sam skrót: Waystone = liczba modów (bez trade)
            tablet_win.show_waystone(ws, QCursor.pos())
            return
        res = impact.evaluate(text, float(cfg.get("tablet_keep", 1.5)), float(cfg.get("tablet_jackpot", 12.0)))
        last_tablet["text"] = text
        price = tier = None
        note = ""
        base = bases.get(res.ttype) if res.is_tablet else None
        if res.is_tablet and res.ttype and bases.stale(res.ttype) and not reshow:
            if overlay.client and res.ttype not in bases.busy:
                bases.busy.add(res.ttype)
                threading.Thread(target=fetch_base, args=(res.ttype,), daemon=True).start()
            if base is None:
                note = f"checking the price of a typical {res.ttype} Tablet…"
        if base is not None and overlay.client:
            est = base * res.score
            v_div = overlay.client.prices.convert(est, "chaos", "divine")
            tier = tablet_check.price_tier(est, v_div)
            price = reward_money(v_div) if v_div is not None else f"{est:.0f} c"
        pos = tablet_win.pos() - QPoint(22, 22) if reshow else QCursor.pos()
        tablet_win.show_result(res, pos, impact.updated, price, tier, note)

    def on_tablet_ready(ttype):
        t = last_tablet["text"]
        if t and tablet_win.isVisible() and tablet_check.tablet_type(t) == ttype:
            on_tablet(t, reshow=True)

    bridge.tablet_copied.connect(on_tablet)
    bridge.tablet_ready.connect(on_tablet_ready)

    def refresh_impact():
        if not impact.needs_refresh():
            return
        try:
            import requests
            with requests.Session() as sess:
                sess.headers["User-Agent"] = "BobiTrade (personal PoE2 price checker)"
                impact.refresh(sess)
        except Exception as e:  # noqa: BLE001  bez sieci zostają wagi z pliku
            print("tablet weights refresh failed:", e)

    threading.Thread(target=refresh_impact, daemon=True).start()
    keyboard.hook(make_hotkey_hook(cfg, lambda: threading.Thread(target=on_hotkey, args=(bridge.tablet_copied,),
                                                                 daemon=True).start(),
                                   keyboard.is_pressed, key_cfg="tablet_hotkey"), suppress=True)

    keyboard.hook(make_hotkey_hook(cfg, lambda: threading.Thread(target=on_hotkey, daemon=True).start(),
                                   keyboard.is_pressed), suppress=True)
    keyboard.hook(make_hotkey_hook(cfg, lambda: threading.Thread(target=on_hotkey, args=(bridge.wiki_copied,),
                                                                 daemon=True).start(),
                                   keyboard.is_pressed, key_cfg="wiki_hotkey"), suppress=True)
    print(f"Price checker is running. Hotkey: {cfg['hotkey'].upper()}. Turn it off from the icon menu next to the clock.")
    code = app.exec()
    keyboard.unhook_all()
    lock.unlock()
    sys.exit(code)


if __name__ == "__main__":
    main()
