"""Alt+F: ocena run w oknie Runeshape Combinations (ekspedycja).

Jedno zdjęcie ekranu na naciśnięcie (jak Alt+D). Szukamy kwadratowych pól run (cienka rdzawa ramka),
wycinamy z nich ciemny/fioletowy znak i porównujemy z wzorcami 33 run z poe2db
(data/rune_templates.json, zrobione narzędziem tools/build_rune_templates.py).
Nic nie wysyłamy do gry; wynik to przezroczysta nakładka z ramkami: zielona = dobra runa, czerwona = zła.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

try:
    import numpy as np
except ImportError:  # brak numpy: Alt+F pokaże komunikat, reszta apki działa
    np = None

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QConicalGradient, QFont, QFontMetricsF, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

ROOT = Path(__file__).resolve().parent
N = 24                 # rozmiar znormalizowanego znaku (N x N)
MIN_SCORE = 0.35       # poniżej: nie rozpoznano pewnie (bez ramki)
MIN_MARGIN = 0.12      # najlepszy wzorzec musi wygrać z drugim przynajmniej o tyle
MIN_ROW = 3            # rząd kombinacji ma co najmniej 3 pola (pojedyncze "pola" gdzie indziej to szum)
SHOW_SECONDS = 25
NUMPY_MISSING = ("Rune check needs the numpy library. Quit the app and run start.bat once "
                 "(it installs missing libraries).")
DEFAULT_RATINGS = {
    "must": ["Opulent", "Power", "Death"],   # "jackpot": tęczowa ramka
    "good": ["Bond", "Oath", "Time"],
    "bad": ["Vision", "Stone", "Protective"],
}


# ---------------------------------------------------------------- obraz -> tablica
def qimage_to_array(img: QImage):
    img = img.convertToFormat(QImage.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)
    return buf[:, : w * 3].reshape(h, w, 3).astype(np.int16)


def resize_area(m, n: int = N):
    """Średnia z obszarów (bez PIL): maska HxW (0/1) -> n x n wartości 0..1."""
    h, w = m.shape
    ys = np.linspace(0, h, n + 1)
    xs = np.linspace(0, w, n + 1)
    out = np.zeros((n, n))
    f = m.astype(float)
    for i in range(n):
        y0, y1 = int(ys[i]), max(int(ys[i]) + 1, int(round(ys[i + 1])))
        row = f[y0:y1]
        for j in range(n):
            x0, x1 = int(xs[j]), max(int(xs[j]) + 1, int(round(xs[j + 1])))
            out[i, j] = row[:, x0:x1].mean()
    return out


def norm_vec(mask):
    """Znak przycięty do swojego prostokąta, wyśrodkowany w kwadracie, N x N, średnia 0, długość 1."""
    ys, xs = np.nonzero(mask)
    if len(ys) < 5:
        return None
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    h, w = y1 - y0 + 1, x1 - x0 + 1
    s = max(h, w)
    sq = np.zeros((s, s), dtype=np.uint8)
    sq[(s - h) // 2:(s - h) // 2 + h, (s - w) // 2:(s - w) // 2 + w] = mask[y0:y1 + 1, x0:x1 + 1]
    v = resize_area(sq) - 0.0
    v -= v.mean()
    n = np.linalg.norm(v)
    return v / n if n else None


# ---------------------------------------------------------------- wykrywanie pól run
def border_mask(a):
    """Cienka rdzawa ramka pola runy (np. 110,74,57 / 127,80,50 / 88,58,42)."""
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    return (r >= 80) & (r <= 180) & ((r - b) >= 0.36 * r) & (g <= 0.78 * r)


def _runs(col, gap: int = 2):
    ys = np.flatnonzero(col)
    if not len(ys):
        return []
    br = np.flatnonzero(np.diff(ys) > gap + 1)
    starts = np.concatenate(([ys[0]], ys[br + 1]))
    ends = np.concatenate((ys[br], [ys[-1]]))
    return list(zip(starts.tolist(), ends.tolist()))


def find_cells(a) -> list[tuple[int, int, int, int]]:
    """Pola run: (x0, y0, x1, y1). Pionowe boki ramki o długości ~ boku pola, para boków w odległości ~ wysokości."""
    m = border_mask(a)
    H, W = m.shape
    lo, hi = max(14, H // 110), max(40, H // 10)
    cols = np.flatnonzero(m.sum(0) >= lo)
    V = []
    for x in cols.tolist():
        for s, e in _runs(m[:, x]):
            if lo <= e - s + 1 <= hi:
                V.append((x, s, e))
    by_s: dict[int, list] = {}
    for v in V:
        by_s.setdefault(v[1] // 4, []).append(v)

    def near(s):
        k = s // 4
        return by_s.get(k - 1, []) + by_s.get(k, []) + by_s.get(k + 1, [])

    out = []
    for x, s, e in V:
        L = e - s + 1
        same_row = [v for v in near(s) if abs(v[1] - s) <= 4]
        right = [v for v in same_row if 0.8 * L <= v[0] - x <= 1.2 * L and abs(v[2] - e) <= 4]
        inner = [v for v in same_row if x + 3 < v[0] < x + 0.8 * L]
        if right and not inner:
            out.append((x, s, min(v[0] for v in right), e))
    out.sort()
    cells: list[tuple[int, int, int, int]] = []
    for c in out:
        if all(abs(c[0] - d[0]) > 5 or abs(c[1] - d[1]) > 5 for d in cells):
            cells.append(c)
    rows = []
    for row in _rows(cells):
        row = _complete_row(a, row)
        if len(row) >= MIN_ROW:
            rows.append(row)
    return [c for row in rows for c in row]


def _rows(cells):
    """Pola w rzędy: ten sam pas wysokości (pole w złotej ramce bywa przesunięte o kilka pikseli)."""
    rows: list[list] = []
    for c in sorted(cells, key=lambda c: c[1]):
        h = c[3] - c[1]
        for row in rows:
            if abs(row[0][1] - c[1]) <= h * 0.35:
                row.append(c)
                break
        else:
            rows.append([c])
    return [sorted(r) for r in rows]


def _complete_row(a, row):
    """Uzupełnia rząd o pola, których ramka nie jest rdzawa (niebieska, złota, zasłonięta): co krok siatki
    w lewo/prawo i w przerwach, ale tylko tam, gdzie jest ramka pola i znak."""
    H, W = a.shape[:2]
    ws = sorted(c[2] - c[0] for c in row)
    w = ws[len(ws) // 2]
    y0 = sorted(c[1] for c in row)[len(row) // 2]
    y1 = sorted(c[3] for c in row)[len(row) // 2]
    xs = sorted(c[0] for c in row)
    steps = [b - a_ for a_, b in zip(xs, xs[1:]) if b - a_ >= w * 1.05]
    unit = min(steps) if steps and min(steps) <= w * 1.5 else round(w * 1.24)
    out = list(row)
    x = xs[0] - 2 * unit
    while x <= xs[-1] + 6 * unit:
        if 0 <= x and x + w < W and all(abs(x - c[0]) > unit * 0.3 for c in out):
            cand = (x, y0, x + w, y1)
            if _frame_score(a, cand) >= 0.5 and _has_glyph(a, cand):
                out.append(cand)
        x += unit
    return sorted(out)


def _frame_score(a, c) -> float:
    """Jaka część obwodu pola ma kolor ramki (rdzawa, niebieska albo złota), z tolerancją 2 px."""
    x0, y0, x1, y1 = c
    H, W = a.shape[:2]

    def framey(px):
        r, g, b = px[..., 0], px[..., 1], px[..., 2]
        rust = (r >= 80) & (r <= 180) & ((r - b) >= 0.36 * r) & (g <= 0.78 * r)
        blue = (b > r + 15) & (g > r)
        gold = (r > 180) & (g > 130) & (b < 130) & (r - b > 80)
        return rust | blue | gold

    hits = total = 0
    for side in ("l", "r", "t", "b"):
        if side in "lr":
            x = x0 if side == "l" else x1
            band = a[y0:y1 + 1, max(0, x - 2):min(W, x + 3)]
            ok = framey(band).any(1)
        else:
            y = y0 if side == "t" else y1
            band = a[max(0, y - 2):min(H, y + 3), x0:x1 + 1]
            ok = framey(band).any(0)
        hits += int(ok.sum())
        total += ok.size
    return hits / total if total else 0.0


def _has_glyph(a, c) -> bool:
    m = glyph_mask(a, c)
    return m is not None and 0.04 < m.mean() < 0.45


# ---------------------------------------------------------------- znak w polu
def _components_clean(m):
    """Usuwa resztki ramki (cienkie kawałki przy krawędzi) i pojedyncze piksele."""
    H, W = m.shape
    seen = np.zeros_like(m, dtype=bool)
    keep = np.zeros_like(m, dtype=bool)
    total = int(m.sum())
    for y0, x0 in zip(*np.nonzero(m)):
        if seen[y0, x0]:
            continue
        stack, pts = [(y0, x0)], []
        seen[y0, x0] = True
        while stack:
            y, x = stack.pop()
            pts.append((y, x))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < H and 0 <= nx < W and m[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        if len(pts) < 3:
            continue
        ys = [p[0] for p in pts]
        xs = [p[1] for p in pts]
        edge = min(ys) == 0 or min(xs) == 0 or max(ys) == H - 1 or max(xs) == W - 1
        if edge and (max(ys) - min(ys) <= 1 or max(xs) - min(xs) <= 1 or len(pts) < total * 0.08):
            continue  # resztka ramki / cień przy krawędzi pola
        for p in pts:
            keep[p] = True
    return keep


def glyph_mask(a, c):
    x0, y0, x1, y1 = c
    p = max(2, round((x1 - x0) * 0.09))
    sub = a[y0 + p:y1 - p + 1, x0 + p:x1 - p + 1]
    if sub.size == 0:
        return None
    r, g, b = sub[..., 0], sub[..., 1], sub[..., 2]
    lum = sub.mean(2)
    purple = (b > r) & (b > g + 20) & (r > g + 10)  # fiolet (nie niebieskie narożniki pierwszego pola)
    if purple.mean() > 0.03:  # fioletowy znak jest cienki i poszarpany: pogrubiamy o 1 px
        d = purple.copy()
        d[1:] |= purple[:-1]
        d[:-1] |= purple[1:]
        d[:, 1:] |= purple[:, :-1]
        d[:, :-1] |= purple[:, 1:]
        purple = d
    ink = (lum < np.percentile(lum, 50) * 0.65) & (r >= b - 5)  # ciemny brązowy tusz (bez niebieskiej ramki)
    m = ink | purple
    return _components_clean(m)


def gold_frame(a, c) -> bool:
    """Złota ramka (runa przechodzi dalej): złote piksele na obwodzie pola."""
    x0, y0, x1, y1 = c
    pad = max(3, (x1 - x0) // 6)
    box = a[max(0, y0 - pad):y1 + pad + 1, max(0, x0 - pad):x1 + pad + 1]
    r, g, b = box[..., 0], box[..., 1], box[..., 2]
    gold = (r > 180) & (g > 130) & (b < 130) & (r - b > 80)
    return int(gold.sum()) >= (x1 - x0) * 1.5


# ---------------------------------------------------------------- rozpoznanie
@dataclass
class RuneHit:
    rect: tuple[int, int, int, int]   # piksele zdjęcia (fizyczne)
    name: str | None                  # None = nie rozpoznano pewnie
    score: float
    gold: bool
    rating: str                       # "must" / "good" / "bad" / "neutral" / "unknown"


class RuneTemplates:
    def __init__(self, root: Path = ROOT):
        self.names: list[str] = []
        self.mat = None
        self.ratings = dict(DEFAULT_RATINGS)
        try:
            d = json.loads((root / "data" / "rune_templates.json").read_text(encoding="utf-8"))
            if np is not None:
                self.names = list(d["templates"])
                self.mat = np.array([d["templates"][n] for n in self.names], dtype=float).reshape(len(self.names), -1)
            self.ratings = d.get("ratings", self.ratings)
        except Exception:  # noqa: BLE001
            pass

    def rating(self, name: str | None) -> str:
        if name is None:
            return "unknown"
        if name in self.ratings.get("must", []):
            return "must"
        if name in self.ratings.get("good", []):
            return "good"
        if name in self.ratings.get("bad", []):
            return "bad"
        return "neutral"

    def identify(self, a, c) -> tuple[str | None, float]:
        m = glyph_mask(a, c)
        v = norm_vec(m) if m is not None else None
        if v is None or self.mat is None:
            return None, 0.0
        sc = self.mat @ v.reshape(-1)
        order = np.argsort(sc)[::-1]
        best, second = float(sc[order[0]]), float(sc[order[1]])
        if best < MIN_SCORE or best - second < MIN_MARGIN:
            return None, best
        return self.names[order[0]], best

    def scan(self, img: QImage) -> list[RuneHit]:
        a = qimage_to_array(img)
        hits = []
        for c in find_cells(a):
            name, score = self.identify(a, c)
            hits.append(RuneHit(c, name, score, gold_frame(a, c), self.rating(name)))
        return hits


# ---------------------------------------------------------------- nakładka
RAINBOW = ["#ff4d4d", "#ffb84d", "#fff04d", "#5cff7a", "#4dd2ff", "#7a5cff", "#ff4dd8", "#ff4d4d"]
COLORS = {"good": "#3ed46b", "bad": "#ff5a4e", "neutral": "#c9b98a", "unknown": "#9a8f7a"}


class RuneOverlay(QWidget):
    """Przezroczyste okno: tęczowa ramka = obowiązkowa runa (Opulent/Power/Death), zielona = dobra, czerwona = zła. Runy w złotej ramce (przechodzą dalej):
    gruba ramka z nazwą, także obojętne (beżowa). Klik-through, znika samo."""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("BobiTrade runes")
        self.marks: list[tuple[QRectF, str, str, bool]] = []  # (pole w px logicznych, ocena, podpis, złota ramka)
        self.note = ""
        self.timer = QTimer(self, singleShot=True, timeout=self.hide)
        self.watch = QTimer(self, interval=60, timeout=self._watch_input)
        self._held: set[int] = set()
        self._key_down = None
        try:
            import ctypes
            gaks = ctypes.windll.user32.GetAsyncKeyState
            self._key_down = lambda vk: bool(gaks(vk) & 0x8000)
        except Exception:  # noqa: BLE001
            pass

    def show_marks(self, screen, hits: list[RuneHit], dpr: float, note: str = ""):
        self.marks = []
        for h in hits:
            # złota ramka (runa przechodzi dalej): zawsze, grubo; reszta: tylko obowiązkowe/dobre/złe, cienko. Zawsze z nazwą.
            if not h.gold and h.rating not in ("must", "good", "bad"):
                continue
            x0, y0, x1, y1 = (v / dpr for v in h.rect)
            label = h.name or "?"
            self.marks.append((QRectF(x0 - 3, y0 - 3, x1 - x0 + 6, y1 - y0 + 6), h.rating, label, h.gold))
        self.note = note
        self.setGeometry(screen.geometry())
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
        if not self._key_down:
            return
        down = {vk for vk in range(0x01, 0xFF) if self._key_down(vk)}
        self._held &= down
        if down & {0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5}:  # Ctrl / Alt trzymane = skróty apki
            return
        if down - self._held:
            self.hide()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont("Segoe UI", 8)
        f.setBold(True)
        p.setFont(f)
        for rect, rating, label, gold in self.marks:
            col = QColor(COLORS.get(rating, "#9a8f7a"))
            box = rect if gold else rect.adjusted(2, 2, -2, -2)
            if rating == "must":  # tęczowa ramka "jackpot"
                grad = QConicalGradient(box.center(), 0)
                for i, c in enumerate(RAINBOW):
                    grad.setColorAt(i / (len(RAINBOW) - 1), QColor(c))
                p.setPen(QPen(QBrush(grad), 4 if gold else 3))
                col = QColor("#ffd27a")
            else:
                p.setPen(QPen(col, 4 if gold else 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box, 4, 4)
            # podpis w dolnej części pola (nie zasłania rzędu niżej); czcionka mniejsza, aż cała nazwa się zmieści
            fit = QFont(f)
            for size in (8, 7.5, 7, 6.5, 6):
                fit.setPointSizeF(size)
                tw = QFontMetricsF(fit).horizontalAdvance(label) + 4
                if tw <= rect.width():
                    break
            tw = max(tw, rect.width())
            tag = QRectF(rect.center().x() - tw / 2, rect.bottom() - 13, tw, 13)
            p.setFont(fit)
            p.fillRect(tag, QColor(14, 11, 8, 210))
            p.setPen(col)
            p.drawText(tag, Qt.AlignCenter, label)
            p.setFont(f)
        if self.note:
            box = QRectF(self.width() / 2 - 260, 40, 520, 34)
            p.setPen(QPen(QColor("#6b5530"), 1))
            p.setBrush(QColor(14, 11, 8, 230))
            p.drawRoundedRect(box, 6, 6)
            p.setPen(QColor("#e8dcc0"))
            p.drawText(box, Qt.AlignCenter, self.note)
        p.end()
