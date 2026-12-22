"""Ceny nagród z okna ekspedycji (Alt+D).

Jedno ręczne naciśnięcie = jedno zdjęcie ekranu + jeden odczyt OCR (zgodnie z zasadami GGG:
"Reading from the screen ... may only be performed once per manual key press"). Nic nie działa
w tle i nic nie jest klikane: wynik to tylko etykiety z cenami narysowane na przezroczystym
oknie nad grą, które nie przechwytuje myszy.

OCR: wbudowany w Windows silnik Windows.Media.Ocr (pakiety winrt-*), wczytywany dopiero
przy pierwszym użyciu.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

# "1x Ancient Rune of Splinters", "6x Armourer's Scrap"; OCR czasem czyta "1" jako l / I / |
QTY_RE = re.compile(r"^\s*([0-9lIi|]{1,3})\s*[x×X]\s+(.+?)\s*$")
# Runeshape Combinations (ekspedycja): "Skill Level 20: Conductive Runes", "Skill: Repulsion", "Support: Concussive Runes"
GEM_RE = re.compile(r"^\s*(Skill|Support)(?:\s+Level\s+([0-9lIoO]{1,2}))?\s*[:;.]\s*(.+?)\s*$", re.I)
MATCH_CUTOFF = 0.82   # minimalne podobieństwo nazwy z OCR do nazwy z poe.ninja
SHOW_SECONDS = 25     # po tylu sekundach etykiety same znikają
UPSCALE_MAX = 1.35    # maks. powiększenie zdjęcia przed OCR
OCR_MISSING = ("Windows OCR for the rewards hotkey is not installed. "
               "Quit the app and delete the .venv folder and run start.bat again.")


def norm(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'").replace("`", "'").replace("´", "'")
    text = re.sub(r"[^\w' ()-]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip(" -")


@dataclass
class Reward:
    qty: int
    name: str            # nazwa z poe.ninja
    unit_div: float      # cena 1 szt. w divine
    rect: tuple[float, float, float, float]  # x, y, w, h linii na zdjęciu (piksele fizyczne)
    gem_level: int = 0   # >0 = gem z Runeshape Combinations (cena z trade, nie z poe.ninja)
    support: bool = False
    pending: bool = False  # cena gemu jeszcze się sprawdza

    @property
    def total_div(self) -> float:
        return self.qty * (self.unit_div or 0.0)


def match_gem(text: str, gem_keys: dict) -> tuple[str, int, bool] | None:
    """Linia gemu z Runeshape Combinations -> (nazwa z trade, poziom, support) albo None."""
    m = GEM_RE.match(text)
    if not m or not gem_keys:
        return None
    lvl_s = re.sub(r"[oO]", "0", re.sub(r"[lI]", "1", m.group(2) or "1"))
    name = norm(m.group(3))
    if len(name) < 4 or not lvl_s.isdigit():
        return None
    hit = name if name in gem_keys else next(iter(difflib.get_close_matches(name, gem_keys, n=1, cutoff=MATCH_CUTOFF)), None)
    if hit is None:
        return None
    return gem_keys[hit], max(1, int(lvl_s)), m.group(1).lower() == "support"


def match_rewards(lines: list[tuple[str, tuple[float, float, float, float]]], by_name: dict,
                  gem_names: list[str] | None = None) -> list[Reward]:
    """lines = [(tekst linii, (x, y, w, h))], by_name = Prices.by_name {nazwa małymi literami: (id, cena w div)}.
    gem_names = nazwy gemów z danych trade; takie nagrody wracają z unit_div=0 i pending=True (cenę dopisuje trade)."""
    keys = {norm(k): k for k in by_name}
    gem_keys = {norm(g): g for g in gem_names or []}
    out = []
    for text, rect in lines:
        g = match_gem(text, gem_keys)
        if g:
            out.append(Reward(1, g[0], 0.0, rect, gem_level=g[1], support=g[2], pending=True))
            continue
        m = QTY_RE.match(text)
        if not m:
            continue
        qty_s = re.sub(r"[lIi|]", "1", m.group(1))
        if not qty_s.isdigit() or int(qty_s) == 0:
            continue
        name = norm(m.group(2))
        if len(name) < 4:
            continue
        hit = keys.get(name) or next(iter(difflib.get_close_matches(name, keys, n=1, cutoff=MATCH_CUTOFF)), None)
        if hit is None:
            continue
        real = keys[hit] if hit in keys else hit
        _, div = by_name[real]
        if not div or div <= 0:
            continue
        out.append(Reward(int(qty_s), real, float(div), rect))
    return out


def reward_item_text(name: str, qty: int, gem_level: int = 0, support: bool = False) -> str:
    """Opis jak z Ctrl+C w grze: Ctrl+D na nagrodzie wycenia ją dokładnie (waluta: Currency Exchange, gem: trade)."""
    if gem_level:
        cls = "Support Gems" if support else "Skill Gems"
        return f"Item Class: {cls}\nRarity: Gem\n{name}\n--------\nLevel: {gem_level}\n"
    return f"Item Class: Stackable Currency\nRarity: Currency\n{name}\n--------\nStack Size: {qty}/{max(qty, 1)}\n"


# ---------------------------------------------------------------- zdjęcie ekranu + OCR (tylko Windows)
def grab_screen(pos=None) -> tuple[QImage, "QScreen"]:
    """Zdjęcie ekranu, na którym jest kursor (wołać w wątku GUI)."""
    from PySide6.QtGui import QCursor
    screen = QGuiApplication.screenAt(pos or QCursor.pos()) or QGuiApplication.primaryScreen()
    pix = screen.grabWindow(0)
    return pix.toImage(), screen


_engine = None


def _ocr_engine():
    global _engine
    if _engine is None:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
        lang = Language("en-US")
        _engine = (OcrEngine.try_create_from_language(lang) if OcrEngine.is_language_supported(lang)
                   else None) or OcrEngine.try_create_from_user_profile_languages()
        if _engine is None:
            raise RuntimeError("Windows OCR has no language pack installed (add English in Windows language settings).")
    return _engine


def ocr_available() -> bool:
    try:
        import winrt.windows.media.ocr  # noqa: F401
        import winrt.windows.graphics.imaging  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def ocr_lines(img: QImage) -> tuple[list[tuple[str, tuple[float, float, float, float]]], float]:
    """Linie tekstu z obrazu. Zwraca (linie, skala), gdzie współrzędne linii / skala = piksele obrazu.

    Wołać poza wątkiem GUI (OCR trwa ok. 0,2-0,5 s).
    """
    try:
        import winrt.runtime as rt
        rt.init_apartment(rt.MTA)
    except Exception:  # noqa: BLE001  (już zainicjowane albo niepotrzebne)
        pass
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine

    engine = _ocr_engine()
    limit = int(OcrEngine.max_image_dimension or 2600)
    # OCR Windows czyta pewniej większy tekst: małe ekrany (np. 1920x1080) lekko powiększamy,
    # za duże (np. 4K) zmniejszamy do limitu silnika
    scale = min(limit / max(img.width(), img.height()), UPSCALE_MAX)
    if abs(scale - 1.0) > 0.01:
        img = img.scaled(int(img.width() * scale), int(img.height() * scale),
                         Qt.KeepAspectRatio, Qt.SmoothTransformation)
    img = img.convertToFormat(QImage.Format_ARGB32)  # w pamięci (little-endian) = BGRA
    w, h = img.width(), img.height()
    data = bytes(img.constBits())[: img.bytesPerLine() * h]
    if img.bytesPerLine() != w * 4:  # wyrównanie wierszy (dla ARGB32 zwykle brak)
        data = b"".join(data[r * img.bytesPerLine(): r * img.bytesPerLine() + w * 4] for r in range(h))
    bmp = SoftwareBitmap.create_copy_from_buffer(data, BitmapPixelFormat.BGRA8, w, h, BitmapAlphaMode.IGNORE)
    result = engine.recognize_async(bmp).get()
    lines = []
    for line in result.lines:
        words = list(line.words)
        if not words:
            continue
        xs = [wd.bounding_rect.x for wd in words]
        ys = [wd.bounding_rect.y for wd in words]
        x2 = [wd.bounding_rect.x + wd.bounding_rect.width for wd in words]
        y2 = [wd.bounding_rect.y + wd.bounding_rect.height for wd in words]
        lines.append((line.text, (min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys))))
    return lines, scale


# ---------------------------------------------------------------- etykiety nad grą
class RewardOverlay(QWidget):
    """Przezroczyste okno na cały ekran: cena obok każdej nagrody, najdroższa na złoto.

    Nie przechwytuje myszy ani klawiatury (WindowTransparentForInput), znika po SHOW_SECONDS
    albo po kolejnym Alt+D.
    """

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("BobiTrade rewards")
        self.labels: list[tuple[QRectF, str, bool]] = []  # (prostokąt linii w px logicznych, tekst, najlepsza)
        self.hits: list[tuple[QRectF, Reward]] = []      # obszary nagród we współrzędnych globalnych (Ctrl+D)
        self.note = ""
        self.on_hide = None  # wywoływane po schowaniu (np. przerwanie sprawdzania cen gemów)
        self.timer = QTimer(self, singleShot=True, timeout=self.hide)
        # Chowanie po dowolnym klawiszu (np. A/D w grze) albo kliknięciu myszą. Tylko czyta stan klawiszy
        # (GetAsyncKeyState), nic nie wysyła do gry. Ctrl/Alt trzymane = skróty apki (Ctrl+D, Alt+D) -> nie chowamy.
        self.watch = QTimer(self, interval=60, timeout=self._watch_input)
        self._held: set[int] = set()
        try:
            import ctypes
            self._key_down = lambda vk, f=ctypes.windll.user32.GetAsyncKeyState: bool(f(vk) & 0x8000)
        except Exception:  # nie-Windows
            self._key_down = None
        self.font_ = QFont("Segoe UI", 11, QFont.Bold)

    def show_labels(self, screen, labels: list[tuple[QRectF, str, bool]], note: str = "",
                    rewards: list[Reward] | None = None):
        self.labels, self.note = labels, note
        origin = screen.geometry().topLeft()
        self.hits = []
        for (line, _, _), r in zip(labels, rewards or []):
            # cała linia nagrody + miejsce na etykietę po lewej, z zapasem w pionie
            area = QRectF(line.left() - 260, line.top() - 6, line.width() + 260, line.height() + 12)
            self.hits.append((area.translated(origin.x(), origin.y()), r))
        self.setGeometry(screen.geometry())
        self.show()
        self.raise_()
        self.update()
        self.timer.start(SHOW_SECONDS * 1000)
        if self._key_down:
            self._held = {vk for vk in range(0x01, 0xFF) if self._key_down(vk)}  # to, co już trzymasz, się nie liczy
            self.watch.start()

    def update_labels(self, labels: list[tuple[QRectF, str, bool]], note: str = ""):
        """Nowe teksty etykiet (np. dopisana cena gemu) bez zmiany obszarów i bez ponownego pokazywania."""
        self.labels, self.note = labels, note
        self.update()

    def hideEvent(self, e):
        self.watch.stop()
        if self.on_hide:
            self.on_hide()
        super().hideEvent(e)

    def _watch_input(self):
        down = {vk for vk in range(0x01, 0xFF) if self._key_down(vk)}
        self._held &= down  # puszczone klawisze przestają być "stare"
        if down & {0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5}:  # Ctrl / Alt
            return
        if down - self._held:
            self.hide()

    def reward_at(self, x: float, y: float) -> Reward | None:
        """Nagroda pod kursorem (współrzędne globalne), tylko gdy etykiety są widoczne."""
        if not self.isVisible():
            return None
        for area, r in self.hits:
            if area.contains(x, y):
                return r
        return None

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setFont(self.font_)
        fm = QFontMetrics(self.font_)
        for line, text, best in self.labels:
            tw = fm.horizontalAdvance(text) + 16
            th = max(fm.height() + 6, 22)
            x = line.left() - tw - 10
            if x < 4:  # brak miejsca po lewej -> po prawej stronie linii
                x = line.right() + 10
            y = line.center().y() - th / 2
            box = QRectF(x, y, tw, th)
            p.setPen(QPen(QColor("#ffd24a") if best else QColor("#6b5530"), 2 if best else 1))
            p.setBrush(QColor(60, 44, 8, 235) if best else QColor(14, 11, 8, 225))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor("#ffe27a") if best else QColor("#e8dcc0"))
            p.drawText(box, Qt.AlignCenter, text)
        if self.note:
            box = QRectF(self.width() / 2 - 260, 40, 520, 34)
            p.setPen(QPen(QColor("#6b5530"), 1))
            p.setBrush(QColor(14, 11, 8, 230))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor("#e8dcc0"))
            p.drawText(box, Qt.AlignCenter, self.note)
        p.end()


def build_labels(rewards: list[Reward], scale: float, dpr: float, money) -> list[tuple[QRectF, str, bool]]:
    """Etykiety w pikselach logicznych ekranu. money(wartość w divine) -> tekst ceny."""
    if not rewards:
        return []
    best = max(rewards, key=lambda r: r.total_div)
    if best.total_div <= 0:
        best = None
    out = []
    for r in rewards:
        x, y, w, h = (v / scale / dpr for v in r.rect)
        if r.gem_level and r.pending:
            out.append((QRectF(x, y, w, h), "checking trade…", False))
            continue
        if r.gem_level and r.unit_div <= 0:
            out.append((QRectF(x, y, w, h), "no offers / not checked", False))
            continue
        text = money(r.total_div)
        if r.qty > 1:
            text += f"  ({money(r.unit_div)} ea)"
        out.append((QRectF(x, y, w, h), ("★ " if r is best and len(rewards) > 1 else "") + text, r is best))
    return out
