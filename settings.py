"""Panel ustawień i ikonka w zasobniku (obok zegara)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPushButton, QSystemTrayIcon, QTabWidget,
                               QVBoxLayout, QWidget)

CURRENCY_CHOICES = [("auto", "Auto (ex / c / div)"), ("chaos", "Chaos"), ("exalted", "Exalted"), ("divine", "Divine")]
STATUS_CHOICES = [("securable", "Instant Buyout (async trade)"), ("available", "Instant Buyout and in person"),
                  ("online", "In person (online)"), ("any", "All offers")]
PCT_CHOICES = [100, 95, 90, 85, 80, 70]


# Pixel art 32x32 Chaos Orba z PoE2 (trzy brązowe twarze): ikona z gry zmniejszona do 32x32,
# 9 kolorów + ciemny kontur, cieplejszy odcień. Tylko do prywatnego użytku: przed publikacją programu podmienić.
# Znaki: . = przezroczyste, 0 = kontur, 1-9 = od najciemniejszego do najjaśniejszego brązu.


def _icon_pixmap(size: int) -> QPixmap:
    """Prosta wlasna moneta (wersja do udostepniania)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    m = size * 0.06
    p.setPen(QColor("#6b4a12")); p.setBrush(QColor("#e0b040"))
    p.drawEllipse(QRectF(m, m, size - 2 * m, size - 2 * m))
    p.setPen(QColor("#a87a20")); p.setBrush(QColor("#f2cc5c"))
    m2 = size * 0.22
    p.drawEllipse(QRectF(m2, m2, size - 2 * m2, size - 2 * m2))
    p.end()
    return pm


def make_icon() -> QIcon:
    icon = QIcon()
    n = 24
    for mult in (1, 2, 3, 4, 6, 8):  # wielokrotności siatki = ostre piksele
        icon.addPixmap(_icon_pixmap(n * mult))
    big = _icon_pixmap(n * 4)
    for size in (16, 20, 24, 40, 48):  # rozmiary paska Windows (100-200% skali): gładko zmniejszone
        icon.addPixmap(big.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
    return icon


GREY_STYLE = """
QDialog { background: #2b2d31; }
QWidget { color: #dcdde1; font-family: 'Segoe UI', sans-serif; font-size: 13px; }
QLabel#h1 { font-size: 18px; font-weight: 600; color: #f2f3f5; }
QLabel#sub { color: #9a9ca3; font-size: 12px; }
QLabel#hint { color: #8b8d94; font-size: 11px; }
QLabel#section { color: #b5b7bd; font-size: 11px; font-weight: 600; letter-spacing: 1px; padding-top: 6px; }
QTabWidget::pane { border: 1px solid #3c3f45; border-radius: 6px; background: #313338; top: -1px; }
QTabBar::tab { background: #2b2d31; color: #a3a6ad; padding: 8px 16px; border: 1px solid #3c3f45;
               border-bottom: none; border-top-left-radius: 6px; border-top-right-radius: 6px; margin-right: 2px; }
QTabBar::tab:selected { background: #313338; color: #f2f3f5; }
QTabBar::tab:hover:!selected { color: #dcdde1; }
QLineEdit, QComboBox, QDoubleSpinBox { background: #1e1f22; border: 1px solid #45484f; border-radius: 4px;
               padding: 5px 8px; color: #f2f3f5; selection-background-color: #5865f2; }
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus { border-color: #8a8d95; }
QComboBox QAbstractItemView { background: #1e1f22; color: #f2f3f5; selection-background-color: #4e5058; border: 1px solid #45484f; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #6d7078; border-radius: 3px; background: #1e1f22; }
QCheckBox::indicator:checked { background: #e3e5e8; border: 3px solid #1e1f22; outline: none; }
QCheckBox::indicator:checked:hover, QCheckBox::indicator:hover { border-color: #8a8d95; }
QPushButton { background: #4e5058; color: #f2f3f5; border: none; border-radius: 4px; padding: 7px 18px; }
QPushButton:hover { background: #5d6069; }
QPushButton#primary { background: #d4d6da; color: #1e1f22; font-weight: 600; }
QPushButton#primary:hover { background: #ffffff; }
QToolTip { background: #111214; color: #dcdde1; border: 1px solid #3c3f45; padding: 4px; }
"""


def _page(*rows) -> QWidget:
    """Jedna zakładka: rzędy (etykieta, widżet, podpowiedź) albo nagłówki sekcji (str)."""
    w = QWidget()
    form = QFormLayout(w)
    form.setContentsMargins(18, 14, 18, 14)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(6)
    form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
    for r in rows:
        if isinstance(r, str):
            lbl = QLabel(r.upper())
            lbl.setObjectName("section")
            form.addRow(lbl)
            continue
        label, widget, hint = r
        form.addRow(label, widget)
        if hint:
            h = QLabel(hint)
            h.setObjectName("hint")
            h.setWordWrap(True)
            form.addRow("", h)
    return w



APP_VERSION = "2.1.1"

_MOD_KEYS = {Qt.Key_Control: "ctrl", Qt.Key_Alt: "alt", Qt.Key_Shift: "shift", Qt.Key_Meta: "windows", Qt.Key_AltGr: "alt"}
_KEY_NAMES = {Qt.Key_Space: "space", Qt.Key_Tab: "tab", Qt.Key_Return: "enter", Qt.Key_Enter: "enter",
              Qt.Key_Insert: "insert", Qt.Key_Home: "home", Qt.Key_End: "end", Qt.Key_PageUp: "page up",
              Qt.Key_PageDown: "page down", Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left",
              Qt.Key_Right: "right", Qt.Key_QuoteLeft: "`", Qt.Key_Minus: "-", Qt.Key_Equal: "=",
              Qt.Key_BracketLeft: "[", Qt.Key_BracketRight: "]", Qt.Key_Semicolon: ";", Qt.Key_Apostrophe: "'",
              Qt.Key_Comma: ",", Qt.Key_Period: ".", Qt.Key_Slash: "/", Qt.Key_Backslash: "\\"}


class HotkeyEdit(QLineEdit):
    """Szybkie przypisanie: klik w pole i naciśnij skrót (jeden klawisz albo modyfikator + klawisz).
    Esc = anuluj, Backspace/Delete = wyczyść (skrót wyłączony)."""

    def __init__(self, text: str, can_clear: bool = True):
        super().__init__(text)
        self.can_clear = can_clear
        self._before = text
        self.setReadOnly(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setPlaceholderText("click, then press keys")

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self._before = self.text()
        self.setText("")
        self.setPlaceholderText("press keys… (Esc = cancel" + (", Backspace = off)" if self.can_clear else ")"))

    def focusOutEvent(self, e):
        if not self.text() and self._before and not getattr(self, "_cleared", False):
            self.setText(self._before)  # nic nie wciśnięto: zostaje stary skrót
        self._cleared = False
        self.setPlaceholderText("click, then press keys")
        super().focusOutEvent(e)

    def keyPressEvent(self, e):
        key = e.key()
        if key in _MOD_KEYS:  # sam modyfikator: czekamy na właściwy klawisz
            return
        mods = e.modifiers()
        if key == Qt.Key_Escape and not mods:
            self.setText(self._before)
            self.clearFocus()
            return
        if key in (Qt.Key_Backspace, Qt.Key_Delete) and not mods:
            if self.can_clear:
                self.setText("")
                self._cleared = True
                self.clearFocus()
            return
        if Qt.Key_F1 <= key <= Qt.Key_F24:
            name = f"f{key - Qt.Key_F1 + 1}"
        elif Qt.Key_A <= key <= Qt.Key_Z or Qt.Key_0 <= key <= Qt.Key_9:
            name = chr(key).lower()
        else:
            name = _KEY_NAMES.get(key) or QKeySequence(key).toString().lower()
        if not name:
            return
        parts = [n for m, n in ((Qt.ControlModifier, "ctrl"), (Qt.AltModifier, "alt"),
                                (Qt.ShiftModifier, "shift")) if mods & m]
        self.setText("+".join(parts + [name]))
        self._before = self.text()
        self.clearFocus()


class SettingsDialog(QDialog):
    """Okno ustawień (szare, z zakładkami). Zapisuje do config.json; nowe opcje dodajemy tutaj."""

    def __init__(self, cfg: dict, on_saved, style: str = ""):  # style: zostawione dla zgodności
        super().__init__(None, Qt.WindowStaysOnTopHint)
        self.cfg, self.on_saved = cfg, on_saved
        self.setWindowTitle(f"BobiTrade {APP_VERSION} · Settings")
        self.setWindowIcon(make_icon())
        self.setStyleSheet(GREY_STYLE)
        self.setMinimumWidth(560)

        # --- pola
        self.league = QLineEdit(cfg.get("league", ""))
        self.hotkey = HotkeyEdit(cfg.get("hotkey", "ctrl+d"), can_clear=False)
        self.wiki_hotkey = HotkeyEdit(cfg.get("wiki_hotkey", "alt+w"))
        self.reward_hotkey = HotkeyEdit(cfg.get("reward_hotkey", "alt+d"))
        self.tablet_hotkey = HotkeyEdit(cfg.get("tablet_hotkey", "ctrl+g"))
        self.rune_hotkey = HotkeyEdit(cfg.get("rune_hotkey", "alt+f"))
        self.only_game = QCheckBox("Hotkey works only when the game is the active window")
        self.only_game.setChecked(cfg.get("only_in_game", True))
        self.game_title = QLineEdit(cfg.get("game_window_title", "Path of Exile 2"))

        self.status = QComboBox()
        for k, label in STATUS_CHOICES:
            self.status.addItem(label, k)
        self.status.setCurrentIndex(max(0, self.status.findData(cfg.get("status", "securable"))))
        self.pct = QComboBox()
        for p in PCT_CHOICES:
            self.pct.addItem(f"{p}% of value", p)
        self.pct.setCurrentIndex(max(0, self.pct.findData(cfg.get("min_value_percent", 90))))
        self.auto = QCheckBox("Rares: search right away with mods picked by demand")
        self.auto.setChecked(cfg.get("auto_search_rares", False))
        self.same_base = QCheckBox("Search the same base by default")
        self.same_base.setChecked(cfg.get("same_base", False))
        self.runes = QCheckBox("Count socketed runes by default")
        self.runes.setChecked(cfg.get("count_runes", False))
        self.pseudo = QCheckBox("Combine resistances and attributes into totals")
        self.pseudo.setChecked(cfg.get("pseudo_totals", True))

        self.currency = QComboBox()
        for k, label in CURRENCY_CHOICES:
            self.currency.addItem(label, k)
        self.currency.setCurrentIndex(max(0, self.currency.findData(cfg.get("display_currency", "auto"))))
        self.whole = QCheckBox("Whole amounts only")
        self.whole.setChecked(cfg.get("whole_amounts", False))
        self.min_worth = QDoubleSpinBox()
        self.min_worth.setRange(0, 1000)
        self.min_worth.setDecimals(1)
        self.min_worth.setSuffix("  chaos")
        self.min_worth.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.min_worth.setValue(float(cfg.get("min_worth_listing_chaos", 1.0)))

        self.items_count = QComboBox()
        for n in (3, 5, 10):
            self.items_count.addItem(f"{n} items", n)
        self.items_count.setCurrentIndex(max(0, self.items_count.findData(cfg.get("market_items_count", 5))))
        self.items_show = QCheckBox("Show market items under the price by default")
        self.items_show.setChecked(cfg.get("show_market_items", False))

        reset_pos = QPushButton("Show the window next to the cursor again")
        reset_pos.clicked.connect(self.reset_position)

        # --- zakładki
        tabs = QTabWidget()
        tabs.addTab(_page(
            "Game",
            ("League", self.league, "Softcore trade: \"Conquerors of Wraeclast\". Hardcore starts with \"HC\"."),
            ("Hotkey", self.hotkey, "Click the box and press the keys (e.g. Ctrl+D). Changes apply right away."),
            ("poe2db hotkey", self.wiki_hotkey, "Opens the hovered item's page on poe2db.tw. Leave empty to turn it off."),
            ("Rewards hotkey", self.reward_hotkey, "Expedition: prices next to every reward (poe.ninja, no trade searches). "
                                                   "Reads the screen once per press. Leave empty to turn it off."),
            ("Quick check hotkey", self.tablet_hotkey, "Tablets: instant rating from poe2way price weights. Waystones: mod count (8+ good, 6+ ok). "
                                                  "No trade searches. Leave empty to turn it off."),
            ("Runes hotkey", self.rune_hotkey, "Expedition Runeshape Combinations: rainbow = must-have rune (Opulent, Power, Death), green = good, red = bad; runes that pass on (gold frame) get a thick frame. "
                                               "Reads the screen once per press, no trade searches. Leave empty to turn it off."),
            ("", self.only_game, None),
            ("Game window", self.game_title, "Window title the app uses to tell that you are playing."),
        ), "General")
        tabs.addTab(_page(
            "Offers",
            ("Offer type", self.status, "Instant Buyout = async trade (you buy right away, no whispering)."),
            "Mods and bases",
            ("Mods at", self.pct, "Mod filter value as a % of the value on your item. 🔒 mods are always exact."),
            ("", self.auto, None),
            ("", self.same_base, "Off = any base of this type, e.g. all Boots. You can also switch it in the window."),
            ("", self.runes, "Off = DPS and defences calculated without runes, rune mods ignored."),
            ("", self.pseudo, "On = e.g. fire + cold + all-elemental res searched as one total (how buyers search).\n"
                              "Off = each resistance searched separately."),
        ), "Search")
        tabs.addTab(_page(
            "Display",
            ("Currency", self.currency, "Auto: below 1 chaos in ex, below 1 div in chaos, above that in div."),
            ("", self.whole, "On = no fractions: e.g. 8.5 c is shown in exalts, with (8.5 c) next to it."),
            "Verdict",
            ("Worth listing from", self.min_worth, "Below this price the window shows \"not worth listing\"."),
            "Market preview",
            ("Number of items", self.items_count, "Cheapest offers with their mods and ilvl, ▸ switch under the price card."),
            ("", self.items_show, None),
        ), "Prices")
        tabs.addTab(_page(
            "Position",
            ("", reset_pos, "Unpins the window if you dragged it to a fixed spot before."),
        ), "Window")

        # --- nagłówek i przyciski
        h1 = QLabel("Settings")
        h1.setObjectName("h1")
        sub = QLabel("BobiTrade · changes are saved to config.json")
        sub.setObjectName("sub")
        self.info = QLabel("")
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        save = QPushButton("Save", objectName="primary")
        save.setDefault(True)
        save.clicked.connect(self.save)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addWidget(self.info, 1)
        buttons.addWidget(cancel)
        buttons.addWidget(save)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(h1)
        lay.addWidget(sub)
        lay.addWidget(tabs, 1)
        lay.addLayout(buttons)

    def reset_position(self):
        self.cfg["window_pos"] = None
        self.info.setText("The window will open next to the cursor again.")

    def save(self):
        hk = self.hotkey.text().strip().lower()
        if not hk or hk.endswith("+"):
            self.info.setText("<span style='color:#f28b82'>Invalid hotkey, use e.g. ctrl+d.</span>")
            return
        wk = self.wiki_hotkey.text().strip().lower()
        if wk.endswith("+") or (wk and wk == hk):
            self.info.setText("<span style='color:#f28b82'>Invalid poe2db hotkey, use e.g. alt+w.</span>")
            return
        rk = self.reward_hotkey.text().strip().lower()
        if rk.endswith("+") or (rk and rk in (hk, wk)):
            self.info.setText("<span style='color:#f28b82'>Invalid rewards hotkey, use e.g. alt+d.</span>")
            return
        gk = self.tablet_hotkey.text().strip().lower()
        if gk.endswith("+") or (gk and gk in (hk, wk, rk)):
            self.info.setText("<span style='color:#f28b82'>Invalid tablet hotkey, use e.g. ctrl+g.</span>")
            return
        uk = self.rune_hotkey.text().strip().lower()
        if uk.endswith("+") or (uk and uk in (hk, wk, rk, gk)):
            self.info.setText("<span style='color:#f28b82'>Invalid runes hotkey, use e.g. alt+f.</span>")
            return
        old_league = self.cfg.get("league")
        self.cfg.update({
            "league": self.league.text().strip() or old_league,
            "hotkey": hk,
            "wiki_hotkey": wk,
            "reward_hotkey": rk,
            "tablet_hotkey": gk,
            "rune_hotkey": uk,
            "only_in_game": self.only_game.isChecked(),
            "display_currency": self.currency.currentData(),
            "whole_amounts": self.whole.isChecked(),
            "status": self.status.currentData(),
            "min_value_percent": self.pct.currentData(),
            "min_worth_listing_chaos": self.min_worth.value(),
            "auto_search_rares": self.auto.isChecked(),
            "same_base": self.same_base.isChecked(),
            "count_runes": self.runes.isChecked(),
            "pseudo_totals": self.pseudo.isChecked(),
            "market_items_count": self.items_count.currentData(),
            "show_market_items": self.items_show.isChecked(),
            "game_window_title": self.game_title.text().strip() or "Path of Exile 2",
        })
        self.on_saved(league_changed=self.cfg["league"] != old_league)
        self.accept()


class Tray(QSystemTrayIcon):
    def __init__(self, cfg: dict, root: Path, open_settings, quit_app, history=None, rates=None, data_info=None):
        super().__init__(make_icon())
        self.setToolTip(f"BobiTrade {APP_VERSION} ({cfg.get('hotkey', 'ctrl+d').upper()})")
        menu = QMenu()
        a_set = QAction("Settings…", menu)
        a_set.triggered.connect(open_settings)
        a_dir = QAction("Open app folder", menu)
        a_dir.triggered.connect(lambda: open_folder(root))
        a_log = QAction("Show log (errors)", menu)
        a_log.triggered.connect(lambda: open_folder(root / "price-checker.log"))
        a_quit = QAction("Quit", menu)
        a_quit.triggered.connect(quit_app)
        if history is not None:  # ostatnie sprawdzenia: (opis, url albo None)
            recent = menu.addMenu("Recent checks")

            def fill():
                recent.clear()
                entries = history()
                if not entries:
                    a = recent.addAction("No checks yet")
                    a.setEnabled(False)
                for label, url in entries:
                    a = recent.addAction(label)
                    if url:
                        a.setToolTip(url)
                        a.triggered.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
                    else:
                        a.setEnabled(False)

            recent.aboutToShow.connect(fill)
            menu.addSeparator()
        if rates is not None:  # aktualny kurs (tylko informacja)
            a_rates = menu.addAction("Rates: loading…")
            a_rates.setEnabled(False)
            menu.aboutToShow.connect(lambda: a_rates.setText(rates()))
        if data_info is not None:  # skąd i z kiedy są dane (gwiazdki modów, ceny)
            a_data = menu.addAction("Data: loading…")
            a_data.setEnabled(False)
            menu.aboutToShow.connect(lambda: a_data.setText(data_info()))
            menu.addSeparator()
        for a in (a_set, a_dir, a_log):
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction(a_quit)
        self._menu = menu
        self.setContextMenu(menu)
        self.activated.connect(lambda reason: open_settings() if reason in (
            QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger) else None)


def open_folder(path: Path):
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # noqa: S606 - otwiera folder/plik w Eksploratorze
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception:  # noqa: BLE001
        pass
