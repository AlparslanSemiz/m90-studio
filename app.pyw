"""M90 Studio - tray app for Edifier M90 speakers: volume OSD, EQ and speaker settings."""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP_DIR)

from PySide6.QtCore import (QCoreApplication, QEvent, QObject, QPointF, QPropertyAnimation,
                            QRectF, Qt, QTime, QTimer, Signal, Property)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QCursor, QFont, QGuiApplication, QIcon,
                           QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                           QShortcut)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup, QComboBox,
                               QFrame, QHBoxLayout, QInputDialog, QLabel, QMenu,
                               QMessageBox, QPushButton, QScrollArea, QSlider,
                               QSystemTrayIcon, QTimeEdit, QVBoxLayout, QWidget)

import protocol as P
import winsys
from speaker import Speaker, mask_address

APP_NAME = "M90 Studio"
APP_ID = "M90Studio"
DATA_DIR = os.path.join(os.environ["APPDATA"], APP_ID)
LOG_DIR = os.path.join(os.environ.get("LOCALAPPDATA", DATA_DIR), APP_ID)
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
LOG_FILE = os.path.join(LOG_DIR, "log.txt")
ICON_FILE = os.path.join(DATA_DIR, "m90studio.ico")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

ACCENT = "#4cc2ff"
ICON_FONT = "Segoe Fluent Icons"
BACKUP_NAME = "Previous (backup)"
UNSAVED = "Unsaved changes"

BUILTIN_PROFILES = {
    "Clean – less bass": [-2.0, -1.5, -1.0, -0.5, 0, 0, 0, 0, 0],
    "Flat (0 dB)": [0.0] * 9,
    "Night – minimal bass": [-3.0, -3.0, -2.0, -1.0, 0, 0, 0, 0, 0],
    "Vocal / speech": [-3.0, -2.0, -1.0, 0, 0.5, 1.0, 0.5, 0, -0.5],
    "Warm / soft": [0.5, 0.5, 0, 0, 0, -0.5, -1.0, -1.0, -1.0],
}
DEFAULTS = {
    "osd": True, "volume_keys": False, "lock_windows": False, "input_keys": False,
    "mute_on_lock": False, "key_step": 1, "volume_cap": P.MAX_VOLUME,
    "quiet_hours": False, "quiet_start": "22:00", "quiet_end": "08:00", "quiet_cap": 20,
    "premute": 15, "speaker_address": None, "profiles": {}, "backup_done": False,
    "first_run_done": False,
}


# =========================================================================== settings / log
def log(msg: str):
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 500_000:
            os.replace(LOG_FILE, LOG_FILE + ".old")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def _valid_time(s) -> bool:
    return isinstance(s, str) and QTime.fromString(s, "HH:mm").isValid()


def load_settings() -> dict:
    """Load settings, falling back to defaults for anything missing or malformed."""
    s = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    for k, default in DEFAULTS.items():
        v = raw.get(k, default)
        if isinstance(default, bool):
            ok = isinstance(v, bool)
        elif isinstance(default, int):
            ok = isinstance(v, int) and not isinstance(v, bool)
        elif k in ("quiet_start", "quiet_end"):
            ok = _valid_time(v)
        elif k == "speaker_address":
            ok = v is None or (isinstance(v, str) and len(v) < 64)
        elif k == "profiles":
            ok = isinstance(v, dict)
        else:
            ok = True
        if ok:
            s[k] = v
    s["key_step"] = min(5, max(1, s["key_step"]))
    s["volume_cap"] = min(P.MAX_VOLUME, max(1, s["volume_cap"]))
    s["quiet_cap"] = min(P.MAX_VOLUME, max(0, s["quiet_cap"]))
    s["premute"] = min(P.MAX_VOLUME, max(1, s["premute"]))
    s["profiles"] = {str(n): [float(x) for x in vals] for n, vals in s["profiles"].items()
                     if isinstance(vals, list) and len(vals) == 9
                     and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in vals)}
    return s


def save_settings(s: dict):
    try:
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SETTINGS_FILE)
    except OSError as e:
        log(f"could not save settings: {e!r}")


def freq_label(hz: int) -> str:
    return f"{hz // 1000}k" if hz >= 1000 else str(hz)


def volume_glyph(v: int, mx: int) -> str:
    if v <= 0:
        return ""
    f = v / max(1, mx)
    return "" if f < 0.34 else ("" if f < 0.67 else "")


# =========================================================================== icon
def draw_icon(size: int, grey: bool = False) -> QPixmap:
    """Gradient tile with a white bookshelf speaker (woofer + tweeter)."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    s = float(size)
    small = size <= 20
    top, bottom, cut = ("#9aa3ad", "#5d6670", "#69727c") if grey else ("#6fd8ff", "#1a6dff", "#1f7bff")

    tile = QRectF(0, 0, s, s) if small else QRectF(s * 0.03, s * 0.03, s * 0.94, s * 0.94)
    grad = QLinearGradient(tile.topLeft(), tile.bottomRight())
    grad.setColorAt(0.0, QColor(top))
    grad.setColorAt(1.0, QColor(bottom))
    p.setPen(Qt.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(tile, tile.width() * 0.24, tile.width() * 0.24)

    bw, bh = s * (0.50 if small else 0.46), s * (0.70 if small else 0.64)
    body = QRectF((s - bw) / 2, (s - bh) / 2, bw, bh)
    p.setBrush(QColor("#ffffff"))
    p.drawRoundedRect(body, bw * 0.16, bw * 0.16)

    cx = s / 2
    wr = bw * 0.34                       # woofer radius
    wy = body.bottom() - bh * 0.32
    tr = bw * (0.15 if small else 0.13)  # tweeter radius
    ty = body.top() + bh * 0.24
    p.setBrush(QColor(cut))
    p.drawEllipse(QPointF(cx, wy), wr, wr)
    p.drawEllipse(QPointF(cx, ty), tr, tr)
    if not small:  # woofer dust cap + tweeter dome highlight
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(cx, wy), wr * 0.36, wr * 0.36)
        p.setBrush(QColor(255, 255, 255, 140))
        p.drawEllipse(QPointF(cx, ty), tr * 0.45, tr * 0.45)
    p.end()
    return pm


def make_icon(grey: bool = False) -> QIcon:
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(draw_icon(size, grey))
    return icon


def export_ico():
    """Write the .ico used by the startup shortcut (into the per-user data folder)."""
    try:
        if not os.path.exists(ICON_FILE):
            draw_icon(256).save(ICON_FILE, "ICO")
    except Exception as e:
        log(f"ico export failed: {e!r}")


# =========================================================================== widgets
class Toggle(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedSize(46, 24)
        self._knob = 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(120)
        self.toggled.connect(self._go)

    def _get(self):
        return self._knob

    def _set(self, v):
        self._knob = v
        self.update()

    knob = Property(float, _get, _set)

    def _go(self, on):
        self._anim.stop()
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def set_silent(self, on: bool):
        """Reflect the speaker's state without emitting signals or animating."""
        self._anim.stop()
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)
        self.knob = 1.0 if on else 0.0

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.4)
        r = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        if self.hasFocus():
            p.setPen(QPen(QColor("#ffffff"), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1),
                              (self.height() - 1) / 2, (self.height() - 1) / 2)
        on = self._knob > 0.5
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ACCENT))
        else:
            p.setPen(QPen(QColor("#9a9a9a"), 1))
            p.setBrush(QColor("#2b2b2b"))
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = 12
        x = 6 + (self.width() - 12 - d) * self._knob
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#000000") if on else QColor("#cfcfcf"))
        p.drawEllipse(QRectF(x, (self.height() - d) / 2, d, d))


class Segmented(QWidget):
    selected = Signal(int)

    def __init__(self, items: dict[int, str]):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        self.group = QButtonGroup(self)
        for val, text in items.items():
            b = QPushButton(text)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self.group.addButton(b, val)
            h.addWidget(b)
        self.group.idClicked.connect(self.selected.emit)

    def set_value(self, v):
        b = self.group.button(v) if v is not None else None
        if b:
            b.setChecked(True)
        else:
            self.group.setExclusive(False)
            for x in self.group.buttons():
                x.setChecked(False)
            self.group.setExclusive(True)


class EqBandWidget(QWidget):
    def __init__(self, hz: int):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self.val = QLabel("0")
        self.val.setAlignment(Qt.AlignCenter)
        self.val.setObjectName("muted")
        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(-6, 6)  # half-dB steps
        self.slider.setPageStep(1)
        self.slider.setFixedHeight(130)
        self.slider.setCursor(Qt.PointingHandCursor)
        self.slider.setAccessibleName(f"Equalizer {freq_label(hz)}Hz")
        f = QLabel(freq_label(hz))
        f.setAlignment(Qt.AlignCenter)
        f.setObjectName("muted")
        v.addWidget(self.val)
        v.addWidget(self.slider, 0, Qt.AlignHCenter)
        v.addWidget(f)
        self.slider.valueChanged.connect(self._label)

    def _label(self, x):
        self.val.setText("0" if x == 0 else f"{x / 2:+.1f}".replace(".0", ""))

    def db(self) -> float:
        return self.slider.value() / 2

    def set_db(self, db: float):
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(db * 2)))
        self.slider.blockSignals(False)
        self._label(self.slider.value())


class WheelGuard(QObject):
    """Mouse-wheel over an unfocused slider/combo scrolls the page instead of changing it."""

    def __init__(self, scroll: QScrollArea):
        super().__init__(scroll)
        self.scroll = scroll

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Wheel and not obj.hasFocus():
            QCoreApplication.sendEvent(self.scroll.verticalScrollBar(), ev)
            return True
        return False


class Osd(QWidget):
    """Windows-11 style flyout (volume bar or a short text), click-through, never takes focus."""

    W, H = 300, 56

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.resize(self.W, self.H)
        self.value, self.maximum, self.text, self.glyph = 0, P.MAX_VOLUME, None, ""
        self.hide_timer = QTimer(self, singleShot=True, interval=1800, timeout=self._fade_out)
        self.anim = QPropertyAnimation(self, b"windowOpacity", self)
        self.anim.finished.connect(self._anim_done)

    def show_value(self, v: int, mx: int):
        self.value, self.maximum, self.text = v, mx, None
        self._pop()

    def show_text(self, text: str, glyph: str = ""):
        self.text, self.glyph = text, glyph
        self._pop()

    def _pop(self):
        scr = (QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()).availableGeometry()
        self.move(scr.x() + (scr.width() - self.W) // 2, scr.y() + scr.height() - self.H - 48)
        self.anim.stop()
        self.setWindowOpacity(1.0)
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        self.hide_timer.start()

    def _fade_out(self):
        self.anim.setDuration(250)
        self.anim.setStartValue(1.0)
        self.anim.setEndValue(0.0)
        self.anim.start()

    def _anim_done(self):
        if self.windowOpacity() < 0.05:
            self.hide()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(0.5, 0.5, self.W - 1, self.H - 1)
        path = QPainterPath()
        path.addRoundedRect(r, 10, 10)
        p.fillPath(path, QColor(44, 44, 44, 245))
        p.setPen(QPen(QColor(70, 70, 70), 1))
        p.drawPath(path)
        p.setPen(QColor("#ffffff"))
        p.setFont(QFont(ICON_FONT, 14))
        if self.text is not None:
            p.drawText(QRectF(10, 0, 36, self.H), Qt.AlignCenter, self.glyph)
            p.setFont(QFont("Segoe UI Variable Text", 11, QFont.DemiBold))
            p.drawText(QRectF(54, 0, self.W - 66, self.H), Qt.AlignVCenter | Qt.AlignLeft, self.text)
            return
        p.drawText(QRectF(10, 0, 36, self.H), Qt.AlignCenter, volume_glyph(self.value, self.maximum))
        x1, x2, y = 56.0, self.W - 62.0, self.H / 2
        p.setPen(QPen(QColor("#5a5a5a"), 4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(x1, y), QPointF(x2, y))
        frac = max(0.0, min(1.0, self.value / max(1, self.maximum)))
        if frac > 0:
            p.setPen(QPen(QColor(ACCENT), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x1, y), QPointF(x1 + (x2 - x1) * frac, y))
        p.setPen(QColor("#ffffff"))
        if self.value == 0:
            p.setFont(QFont("Segoe UI Variable Text", 10, QFont.DemiBold))
            p.drawText(QRectF(self.W - 62, 0, 56, self.H), Qt.AlignCenter, "Muted")
        else:
            p.setFont(QFont("Segoe UI Variable Display", 13, QFont.DemiBold))
            p.drawText(QRectF(self.W - 58, 0, 48, self.H), Qt.AlignCenter, str(self.value))


STYLE = f"""
QWidget {{ color:#f3f3f3; font-family:'Segoe UI Variable Text','Segoe UI'; font-size:10pt; }}
QWidget#root, QWidget#content {{ background:#202020; }}
QFrame#card {{ background:#2b2b2b; border:1px solid #353535; border-radius:10px; }}
QFrame#card:disabled {{ background:#262626; border-color:#2e2e2e; }}
QLabel {{ background:transparent; }}
QLabel:disabled {{ color:#7a7a7a; }}
QLabel#cardTitle {{ font-size:10.5pt; font-weight:600; }}
QLabel#title {{ font-size:15pt; font-weight:600; font-family:'Segoe UI Variable Display','Segoe UI'; }}
QLabel#muted {{ color:#a8a8a8; }}
QLabel#bigVol {{ font-size:30pt; font-weight:600; font-family:'Segoe UI Variable Display','Segoe UI'; }}
QLabel#pill {{ border-radius:10px; padding:2px 10px; font-size:9pt; font-weight:600; }}
QFrame#status {{ background:#3a3220; border:1px solid #5a4a26; border-radius:10px; }}
QPushButton {{ background:#383838; border:1px solid #444; border-radius:6px; padding:6px 10px; }}
QPushButton:hover {{ background:#424242; }}
QPushButton:pressed {{ background:#333; }}
QPushButton:focus {{ border-color:#bdbdbd; }}
QPushButton:disabled {{ color:#6f6f6f; background:#303030; border-color:#3a3a3a; }}
QPushButton#seg:checked {{ background:{ACCENT}; color:#000; border-color:{ACCENT}; font-weight:600; }}
QPushButton#seg:checked:disabled {{ background:#35505e; color:#9ab; border-color:#35505e; }}
QPushButton#icon {{ font-family:'{ICON_FONT}'; font-size:13pt; padding:6px; min-width:36px; }}
QPushButton#danger {{ background:#3d2424; border-color:#5c3333; color:#ffb4b4; }}
QPushButton#danger:hover {{ background:#4a2a2a; }}
QSlider::groove:horizontal {{ height:4px; background:#5a5a5a; border-radius:2px; }}
QSlider::sub-page:horizontal {{ background:{ACCENT}; border-radius:2px; }}
QSlider::sub-page:horizontal:disabled {{ background:#555; }}
QSlider::handle:horizontal {{ background:{ACCENT}; border:4px solid #454545; width:12px; height:12px; margin:-8px 0; border-radius:10px; }}
QSlider::groove:vertical {{ width:4px; background:#5a5a5a; border-radius:2px; }}
QSlider::handle:vertical {{ background:{ACCENT}; border:4px solid #454545; width:12px; height:12px; margin:0 -8px; border-radius:10px; }}
QSlider::handle:disabled {{ background:#666; }}
QSlider:focus {{ outline:none; }}
QComboBox, QTimeEdit {{ background:#383838; border:1px solid #444; border-radius:6px; padding:5px 10px; min-width:120px; }}
QComboBox:focus, QTimeEdit:focus {{ border-color:#bdbdbd; }}
QComboBox:disabled {{ color:#6f6f6f; }}
QComboBox QAbstractItemView {{ background:#2b2b2b; border:1px solid #444; selection-background-color:{ACCENT}; selection-color:#000; outline:0; }}
QScrollArea {{ border:none; background:#202020; }}
QScrollBar:vertical {{ background:transparent; width:8px; margin:2px; }}
QScrollBar::handle:vertical {{ background:#555; border-radius:3px; min-height:30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}
QMenu {{ background:#2b2b2b; border:1px solid #444; padding:4px; }}
QMenu::item {{ padding:6px 24px 6px 24px; border-radius:4px; }}
QMenu::item:selected {{ background:#3d3d3d; }}
QMenu::item:disabled {{ color:#777; }}
QMenu::separator {{ height:1px; background:#444; margin:4px 8px; }}
"""


def card(title: str | None = None):
    f = QFrame()
    f.setObjectName("card")
    v = QVBoxLayout(f)
    v.setContentsMargins(16, 14, 16, 16)
    v.setSpacing(10)
    if title:
        lab = QLabel(title)
        lab.setObjectName("cardTitle")
        v.addWidget(lab)
    return f, v


def row(label: str, widget: QWidget, hint: str | None = None) -> QWidget:
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 2, 0, 2)
    texts = QVBoxLayout()
    texts.setSpacing(0)
    texts.addWidget(QLabel(label))
    if hint:
        hl = QLabel(hint)
        hl.setObjectName("muted")
        hl.setWordWrap(True)
        texts.addWidget(hl)
    h.addLayout(texts, 1)
    h.addWidget(widget, 0, Qt.AlignRight | Qt.AlignVCenter)
    widget.setAccessibleName(label)
    if hint:
        widget.setAccessibleDescription(hint)
    return w


# =========================================================================== main window
class Bridge(QObject):
    state = Signal(object, object)
    conn = Signal(bool, str)
    device = Signal(str)


class MainWindow(QWidget):
    def __init__(self, ctl: "Controller"):
        super().__init__()
        self.ctl = ctl
        s = ctl.settings
        self.setObjectName("root")
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(ctl.icon)
        QShortcut(QKeySequence(Qt.Key_Escape), self, self.hide)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        content = QWidget()
        content.setObjectName("content")
        self.scroll.setWidget(content)
        lay = QVBoxLayout(content)
        lay.setContentsMargins(18, 16, 18, 18)
        lay.setSpacing(12)
        self.wheel_guard = WheelGuard(self.scroll)

        # header
        head = QHBoxLayout()
        tv = QVBoxLayout()
        tv.setSpacing(0)
        self.title = QLabel(APP_NAME)
        self.title.setObjectName("title")
        self.subtitle = QLabel("")
        self.subtitle.setObjectName("muted")
        tv.addWidget(self.title)
        tv.addWidget(self.subtitle)
        head.addLayout(tv, 1)
        self.pill = QLabel("Connecting…")
        self.pill.setObjectName("pill")
        head.addWidget(self.pill, 0, Qt.AlignTop)
        lay.addLayout(head)

        # status card (shown while not connected)
        self.status = QFrame()
        self.status.setObjectName("status")
        sv = QVBoxLayout(self.status)
        sv.setContentsMargins(16, 12, 16, 14)
        self.status_text = QLabel("")
        self.status_text.setWordWrap(True)
        sv.addWidget(self.status_text)
        self.status_help = QLabel("Check that:  • the speaker is on  • Bluetooth is on in Windows  "
                                  "• the EDIFIER ConneX phone app is closed (the speaker allows one app at a time)")
        self.status_help.setObjectName("muted")
        self.status_help.setWordWrap(True)
        sv.addWidget(self.status_help)
        retry = QPushButton("Retry now")
        retry.clicked.connect(ctl.speaker.reconnect_now)
        sv.addWidget(retry, 0, Qt.AlignLeft)
        lay.addWidget(self.status)

        self.controls = QWidget()
        cl = QVBoxLayout(self.controls)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(12)
        lay.addWidget(self.controls)

        # volume
        c, v = card("Volume")
        top = QHBoxLayout()
        self.big = QLabel("–")
        self.big.setObjectName("bigVol")
        top.addWidget(self.big)
        self.of = QLabel(f"/ {P.MAX_VOLUME}")
        self.of.setObjectName("muted")
        top.addWidget(self.of, 0, Qt.AlignBottom)
        top.addStretch(1)
        self.mute_btn = QPushButton("")
        self.mute_btn.setObjectName("icon")
        self.mute_btn.setToolTip("Mute")
        self.mute_btn.setAccessibleName("Mute")
        self.mute_btn.clicked.connect(ctl.toggle_mute)
        top.addWidget(self.mute_btn)
        v.addLayout(top)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(0, P.MAX_VOLUME)
        self.vol.setCursor(Qt.PointingHandCursor)
        self.vol.setAccessibleName("Volume")
        self.vol.valueChanged.connect(self._vol_changed)
        v.addWidget(self.vol)
        self.cap_note = QLabel("")
        self.cap_note.setObjectName("muted")
        self.cap_note.hide()
        v.addWidget(self.cap_note)
        cl.addWidget(c)

        # source
        c, v = card("Input")
        self.source = Segmented(P.SOURCES)
        self.source.selected.connect(ctl.set_input)
        v.addWidget(self.source)
        cl.addWidget(c)

        # media
        self.media_card, v = card("Media")
        h = QHBoxLayout()
        for glyph, act, tip in [("", "prev", "Previous"), ("", "play", "Play"),
                                ("", "pause", "Pause"), ("", "next", "Next")]:
            b = QPushButton(glyph)
            b.setObjectName("icon")
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.clicked.connect(lambda _=False, a=act: ctl.speaker.media(a))
            h.addWidget(b)
        h.addStretch(1)
        self.media_hint = QLabel("Controls the phone or player connected over Bluetooth.")
        self.media_hint.setObjectName("muted")
        self.media_buttons = h
        v.addLayout(h)
        v.addWidget(self.media_hint)
        cl.addWidget(self.media_card)

        # EQ
        c, v = card("Equalizer")
        self.preset = Segmented(P.PRESETS)
        self.preset.selected.connect(ctl.speaker.set_preset)
        v.addWidget(self.preset)
        prow = QHBoxLayout()
        self.profiles = QComboBox()
        self.profiles.setAccessibleName("EQ profile")
        self.profiles.activated.connect(self._profile_chosen)
        prow.addWidget(self.profiles, 1)
        save = QPushButton("Save…")
        save.clicked.connect(self._save_profile)
        prow.addWidget(save)
        self.del_btn = QPushButton("Delete")
        self.del_btn.clicked.connect(self._delete_profile)
        prow.addWidget(self.del_btn)
        v.addLayout(prow)
        bands = QHBoxLayout()
        bands.setSpacing(2)
        self.bands = [EqBandWidget(hz) for hz in P.EQ_FREQS]
        for b in self.bands:
            bands.addWidget(b)
            b.slider.valueChanged.connect(self._eq_touched)
        v.addLayout(bands)
        self.eq_note = QLabel("")
        self.eq_note.setObjectName("muted")
        self.eq_note.setWordWrap(True)
        v.addWidget(self.eq_note)
        self.eq_timer = QTimer(self, singleShot=True, interval=450, timeout=self._eq_commit)
        cl.addWidget(c)

        # speaker settings
        c, v = card("Speaker settings")
        self.sub_out = QComboBox()
        for k, t in P.SUB_OUT.items():
            self.sub_out.addItem(t, k)
        self.sub_out.activated.connect(lambda i: ctl.speaker.set_sub_out(self.sub_out.itemData(i)))
        v.addWidget(row("Subwoofer output level", self.sub_out, "Only matters when an external subwoofer is connected."))
        self.timed = QComboBox()
        for m in P.TIMED_OFF:
            self.timed.addItem("Off" if m == 0 else f"In {m} min", m)
        self.timed.activated.connect(lambda i: ctl.speaker.set_timed_off(self.timed.itemData(i)))
        v.addWidget(row("Sleep timer", self.timed, "Turns the speaker off after the chosen time, counted from now."))
        self.power_save = Toggle()
        self.power_save.clicked.connect(lambda on: ctl.speaker.set_power_save(on))
        v.addWidget(row("Auto power saving", self.power_save, "Goes to standby when there is no audio for a while."))
        self.prompt = Toggle()
        self.prompt.clicked.connect(lambda on: ctl.speaker.set_prompt(on))
        v.addWidget(row("Bluetooth connection tone", self.prompt))
        self.multipoint = Toggle()
        self.multipoint.clicked.connect(lambda on: ctl.speaker.set_multipoint(on))
        v.addWidget(row("Bluetooth multipoint", self.multipoint, "Two devices can be connected at once."))
        h = QHBoxLayout()
        rename = QPushButton("Rename…")
        rename.clicked.connect(self._rename)
        h.addWidget(rename)
        h.addStretch(1)
        off = QPushButton("Turn off speaker")
        off.setObjectName("danger")
        off.clicked.connect(self._power_off)
        h.addWidget(off)
        v.addLayout(h)
        cl.addWidget(c)

        # volume limit / quiet hours (always enabled; stored locally)
        c, v = card("Volume limit")
        self.cap = QComboBox()
        for x in (P.MAX_VOLUME, 45, 40, 35, 30, 25, 20):
            self.cap.addItem("No limit" if x == P.MAX_VOLUME else str(x), x)
        self.cap.setCurrentIndex(max(0, self.cap.findData(s["volume_cap"])))
        self.cap.activated.connect(lambda i: ctl.set_value("volume_cap", self.cap.itemData(i)))
        v.addWidget(row("Maximum volume", self.cap, "Also applies to the remote: louder levels are turned back down."))
        self.t_quiet = Toggle()
        self.t_quiet.setChecked(s["quiet_hours"])
        self.t_quiet.clicked.connect(lambda on: ctl.set_value("quiet_hours", on))
        v.addWidget(row("Quiet hours", self.t_quiet, "A lower limit during the hours below."))
        qh = QWidget()
        ql = QHBoxLayout(qh)
        ql.setContentsMargins(0, 0, 0, 0)
        self.q_start = QTimeEdit(QTime.fromString(s["quiet_start"], "HH:mm"))
        self.q_end = QTimeEdit(QTime.fromString(s["quiet_end"], "HH:mm"))
        for te, key in ((self.q_start, "quiet_start"), (self.q_end, "quiet_end")):
            te.setDisplayFormat("HH:mm")
            te.timeChanged.connect(lambda t, k=key: ctl.set_value(k, t.toString("HH:mm")))
        self.q_cap = QComboBox()
        for x in (10, 15, 20, 25, 30):
            self.q_cap.addItem(f"max {x}", x)
        self.q_cap.setCurrentIndex(max(0, self.q_cap.findData(s["quiet_cap"])))
        self.q_cap.activated.connect(lambda i: ctl.set_value("quiet_cap", self.q_cap.itemData(i)))
        ql.addWidget(QLabel("From"))
        ql.addWidget(self.q_start)
        ql.addWidget(QLabel("to"))
        ql.addWidget(self.q_end)
        ql.addStretch(1)
        ql.addWidget(self.q_cap)
        v.addWidget(qh)
        lay.addWidget(c)

        # app settings (always enabled)
        c, v = card("App")
        self.t_osd = Toggle()
        self.t_osd.setChecked(s["osd"])
        self.t_osd.clicked.connect(lambda on: ctl.set_value("osd", on))
        v.addWidget(row("Volume overlay", self.t_osd,
                        "Shows the level at the bottom of the screen when it changes, including from the remote."))
        self.t_keys = Toggle()
        self.t_keys.setChecked(s["volume_keys"])
        self.t_keys.clicked.connect(lambda on: ctl.set_value("volume_keys", on))
        v.addWidget(row("Keyboard volume keys control the speaker", self.t_keys,
                        "Volume keys change the speaker's own volume instead of Windows'."))
        self.key_step = QComboBox()
        for x in (1, 2, 3, 5):
            self.key_step.addItem(f"{x} per press", x)
        self.key_step.setCurrentIndex(max(0, self.key_step.findData(s["key_step"])))
        self.key_step.activated.connect(lambda i: ctl.set_value("key_step", self.key_step.itemData(i)))
        v.addWidget(row("Volume key step", self.key_step))
        self.t_lock = Toggle()
        self.t_lock.setChecked(s["lock_windows"])
        self.t_lock.clicked.connect(lambda on: ctl.set_value("lock_windows", on))
        v.addWidget(row("Keep Windows volume at 100%", self.t_lock,
                        "Cleanest sound: Windows never attenuates the M90, the level is set on the speaker only."))
        self.t_input_keys = Toggle()
        self.t_input_keys.setChecked(s["input_keys"])
        self.t_input_keys.clicked.connect(lambda on: ctl.set_value("input_keys", on))
        v.addWidget(row("Input & EQ shortcuts", self.t_input_keys,
                        "Ctrl+Alt+1…5: Bluetooth / USB / HDMI / Optical / AUX.  Ctrl+Alt+E: next EQ profile."))
        self.t_mute_lock = Toggle()
        self.t_mute_lock.setChecked(s["mute_on_lock"])
        self.t_mute_lock.clicked.connect(lambda on: ctl.set_value("mute_on_lock", on))
        v.addWidget(row("Mute while the PC is locked", self.t_mute_lock, "Restores the volume when you unlock."))
        self.t_start = Toggle()
        self.t_start.setChecked(winsys.autostart_enabled())
        self.t_start.clicked.connect(ctl.set_autostart)
        v.addWidget(row("Start with Windows", self.t_start))
        self.dev_label = QLabel("")
        self.dev_label.setObjectName("muted")
        forget = QPushButton("Forget speaker")
        forget.clicked.connect(ctl.forget_speaker)
        v.addWidget(row("Paired speaker", forget, None))
        v.addWidget(self.dev_label)
        lay.addWidget(c)
        lay.addStretch(1)

        for w in content.findChildren(QSlider) + content.findChildren(QComboBox) + content.findChildren(QTimeEdit):
            w.setFocusPolicy(Qt.StrongFocus)
            w.installEventFilter(self.wheel_guard)

        self.refresh_profiles()
        self.update_device_label(s.get("speaker_address"))
        self.set_connected(False, "Looking for the speaker…")
        self._fit_size(content)

    def _fit_size(self, content: QWidget):
        """Sensible default size; never narrower than the controls need (no clipped options)."""
        self.status.show()  # measure with the widest state visible
        min_w = content.minimumSizeHint().width() + self.scroll.verticalScrollBar().sizeHint().width() + 6
        self.status.setVisible(not self.controls.isEnabled())
        self.setMinimumSize(max(min_w, 500), 480)  # height: header + volume card stay visible
        avail = (QGuiApplication.primaryScreen() or QGuiApplication.screens()[0]).availableGeometry()
        w = max(self.minimumWidth(), 560)
        h = min(940, avail.height() - 80)
        self.resize(w, max(self.minimumHeight(), h))

    # ---- helpers
    def showEvent(self, e):
        super().showEvent(e)
        try:  # dark title bar
            hwnd = int(self.winId())
            val = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), 4)
        except Exception:
            pass

    def closeEvent(self, e):
        e.ignore()
        self.hide()

    def update_device_label(self, address):
        self.dev_label.setText(f"Remembered: {mask_address(address)}" if address
                               else "None yet — the first M90 found nearby will be remembered.")

    def set_connected(self, ok: bool, text: str):
        self.controls.setEnabled(ok)
        switching = text.startswith("Switching")
        self.pill.setText("Connected" if ok else ("Switching…" if switching else "Not connected"))
        self.pill.setStyleSheet(
            f"background:{'#1f5131' if ok else '#22415a' if switching else '#4a3a1a'};"
            f"color:{'#9ff0b8' if ok else '#a8dcff' if switching else '#ffd98a'};")
        self.status.setVisible(not ok)
        self.status_text.setText(text)
        self.status_help.setVisible(not switching)
        if not ok:
            self.big.setText("–")
            if not switching:
                self.source.set_value(None)

    def _vol_changed(self, v):
        if self.vol.signalsBlocked():
            return
        self.ctl.request_volume(v)

    def update_state(self, st: dict, changed: set):
        if "name" in changed:
            self.title.setText(st["name"] or APP_NAME)
        if "firmware" in changed:
            self.subtitle.setText(f"Firmware {st['firmware']}")
        if "volume" in st and changed & {"volume", "max_volume"}:
            v = st["volume"]
            self.big.setText("Muted" if v == 0 else str(v))
            self.mute_btn.setText("" if v == 0 else "")
            self.mute_btn.setToolTip("Unmute" if v == 0 else "Mute")
            self.mute_btn.setAccessibleName(self.mute_btn.toolTip())
            if not self.vol.isSliderDown():
                self.vol.blockSignals(True)
                self.vol.setValue(v)
                self.vol.blockSignals(False)
        if "source" in changed:
            self.source.set_value(st["source"])
            bt = st["source"] == 1
            for i in range(self.media_buttons.count()):
                w = self.media_buttons.itemAt(i).widget()
                if w:
                    w.setEnabled(bt)
            self.media_hint.setText("Controls the phone or player connected over Bluetooth." if bt
                                    else "Switch the input to Bluetooth to use these.")
        if "preset" in changed:
            self.preset.set_value(st["preset"])
            self._update_eq_note(st["preset"])
        if "custom_eq" in changed and not self.eq_timer.isActive() and not any(b.slider.isSliderDown() for b in self.bands):
            for w, band in zip(self.bands, st["custom_eq"].bands):
                w.set_db(band.db)
            self._select_matching_profile()
        if "sub_out" in changed:
            self.sub_out.setCurrentIndex(max(0, self.sub_out.findData(st["sub_out"])))
        if "timed_off" in changed:
            i = self.timed.findData(st["timed_off"])
            if i < 0:
                self.timed.addItem(f"In {st['timed_off']} min", st["timed_off"])
                i = self.timed.count() - 1
            self.timed.setCurrentIndex(i)
        for key, t in (("power_save", self.power_save), ("prompt", self.prompt), ("multipoint", self.multipoint)):
            if key in changed:
                t.set_silent(st[key])

    def set_cap_note(self, text: str):
        self.cap_note.setText(text)
        self.cap_note.setVisible(bool(text))

    # ---- EQ
    def _update_eq_note(self, preset):
        if preset == 3:
            self.eq_note.setText("Bands are ±3 dB in 0.5 dB steps and are written to the speaker "
                                 "when you release a slider.")
        else:
            self.eq_note.setText(f"The '{P.PRESETS.get(preset, '?')}' preset is active, so the bands below are "
                                 "not in use. Moving a band or picking a profile switches to 'Custom'.")

    def current_eq_db(self) -> list[float]:
        return [b.db() for b in self.bands]

    def _eq_touched(self, _):
        self.eq_timer.start()

    def _eq_commit(self):
        if any(b.slider.isSliderDown() for b in self.bands):
            self.eq_timer.start()
            return
        self.ctl.speaker.apply_eq([P.db_to_code(d) for d in self.current_eq_db()])
        self._select_matching_profile()

    def all_profiles(self) -> dict:
        d = dict(BUILTIN_PROFILES)
        d.update(self.ctl.settings["profiles"])
        return d

    def refresh_profiles(self):
        self.profiles.blockSignals(True)
        self.profiles.clear()
        for name in self.all_profiles():
            self.profiles.addItem(name)
        self.profiles.addItem(UNSAVED)
        self.profiles.blockSignals(False)
        self._select_matching_profile()
        self.ctl.rebuild_profile_menu()

    def matching_profile(self) -> str | None:
        cur = [P.db_to_code(x) for x in self.current_eq_db()]
        for name, vals in self.all_profiles().items():
            if [P.db_to_code(x) for x in vals] == cur:
                return name
        return None

    def _select_matching_profile(self):
        name = self.matching_profile()
        self.profiles.setCurrentIndex(self.profiles.findText(name) if name else self.profiles.count() - 1)
        self.del_btn.setEnabled(self.profiles.currentText() in self.ctl.settings["profiles"])
        self.ctl.sync_profile_menu(name)

    def _profile_chosen(self, i):
        name = self.profiles.itemText(i)
        if name in self.all_profiles():
            self.ctl.apply_profile(name)

    def apply_db(self, vals: list[float]):
        for w, d in zip(self.bands, vals):
            w.set_db(d)
        self._select_matching_profile()

    def _save_profile(self):
        name, ok = QInputDialog.getText(self, "Save profile", "Profile name:")
        name = name.strip()
        if not ok or not name:
            return
        if name in BUILTIN_PROFILES or name == UNSAVED:
            QMessageBox.information(self, "Save profile", "That name is reserved; pick another one.")
            return
        if name in self.ctl.settings["profiles"] and QMessageBox.question(
                self, "Save profile", f"Replace the existing profile '{name}'?") != QMessageBox.Yes:
            return
        self.ctl.settings["profiles"][name] = self.current_eq_db()
        save_settings(self.ctl.settings)
        self.refresh_profiles()

    def _delete_profile(self):
        name = self.profiles.currentText()
        if name in self.ctl.settings["profiles"] and QMessageBox.question(
                self, "Delete profile", f"Delete the profile '{name}'?") == QMessageBox.Yes:
            del self.ctl.settings["profiles"][name]
            save_settings(self.ctl.settings)
            self.refresh_profiles()

    # ---- misc
    def _rename(self):
        cur = self.ctl.speaker.state.get("name", "")
        name, ok = QInputDialog.getText(self, "Speaker name", "New name (up to 35 characters, fewer with accents):",
                                        text=cur)
        name = name.strip()
        if ok and name and name != cur:
            try:
                self.ctl.speaker.set_name(name)
            except ValueError:
                QMessageBox.warning(self, "Speaker name", "That name is too long or contains invalid characters.")

    def _power_off(self):
        if QMessageBox.question(self, "Turn off speaker",
                                "Turn the speaker off? You'll need the remote or the power button to turn it back on.") \
                == QMessageBox.Yes:
            self.ctl.speaker.power_off()


# =========================================================================== controller
class Controller:
    def __init__(self, app: QApplication, background: bool, apply_profile: str | None):
        self.app = app
        self.settings = load_settings()
        self.icon = make_icon()
        self.icon_grey = make_icon(grey=True)
        self.bridge = Bridge()
        self.speaker = Speaker(self.bridge.state.emit, self.bridge.conn.emit, log,
                               address=self.settings.get("speaker_address"), on_device=self.bridge.device.emit)
        self.osd = Osd()
        self.endpoint = winsys.M90Endpoint()
        self.native = winsys.NativeEvents(self.on_hotkey, self.on_session)
        self.volume_keys = winsys.HotkeyGroup(winsys.VOLUME_KEYS)
        self.input_keys = winsys.HotkeyGroup(winsys.INPUT_KEYS)
        self.native.groups = [self.volume_keys, self.input_keys]
        app.installNativeEventFilter(self.native)
        self.connected = False
        self.volume_known = False
        self.muted_by_lock = False
        self.pending_profile = apply_profile
        self.profile_menu = None
        self.profile_group = None

        self.tray = QSystemTrayIcon(self.icon_grey)
        self._build_tray_menu()
        self.window = MainWindow(self)
        self.rebuild_profile_menu()
        self.window.refresh_profiles()
        self.hwnd = int(self.window.winId())  # native handle for hotkeys / session events
        self.native.watch_session(self.hwnd)
        self.tray.activated.connect(self._tray_click)
        self.tray.setToolTip(f"{APP_NAME} – connecting")
        self.tray.show()

        self.lock_timer = QTimer(interval=1500, timeout=self._lock_tick)
        if self.settings["lock_windows"]:
            self.lock_timer.start()
            self._lock_tick()
        self.cap_timer = QTimer(interval=30_000, timeout=self.enforce_cap)
        self.cap_timer.start()

        self.bridge.state.connect(self.on_state)
        self.bridge.conn.connect(self.on_conn)
        self.bridge.device.connect(self.on_device)
        self.speaker.start()
        self._sync_hotkeys()
        if not background:
            self.show_window()
        if not self.settings["first_run_done"]:
            self.settings["first_run_done"] = True
            save_settings(self.settings)
            self.tray.showMessage(APP_NAME, "Running in the tray. Click the speaker icon to open, "
                                            "middle-click to mute.", self.icon, 6000)

    # ---- tray
    def _build_tray_menu(self):
        m = QMenu()
        m.addAction("Open M90 Studio", self.show_window)
        m.addSeparator()
        self.mute_action = m.addAction("Mute", self.toggle_mute)
        self.input_menu = m.addMenu("Input")
        self.input_group = QActionGroup(self.input_menu)
        self.input_actions = {}
        for k, name in P.SOURCES.items():
            a = QAction(name, self.input_menu, checkable=True)
            a.triggered.connect(lambda _=False, src=k: self.set_input(src))
            self.input_group.addAction(a)
            self.input_menu.addAction(a)
            self.input_actions[k] = a
        self.profile_menu = m.addMenu("EQ profile")
        self.timer_menu = m.addMenu("Sleep timer")
        self.timer_group = QActionGroup(self.timer_menu)
        self.timer_actions = {}
        for mins in P.TIMED_OFF:
            a = QAction("Off" if mins == 0 else f"In {mins} min", self.timer_menu, checkable=True)
            a.triggered.connect(lambda _=False, x=mins: self.speaker.set_timed_off(x))
            self.timer_group.addAction(a)
            self.timer_menu.addAction(a)
            self.timer_actions[mins] = a
        m.addSeparator()
        m.addAction("Quit", self.quit)
        self.tray_menu = m
        self.tray.setContextMenu(m)
        self._set_device_actions(False)

    def _set_device_actions(self, enabled: bool):
        for w in (self.mute_action, self.input_menu.menuAction(), self.profile_menu.menuAction(),
                  self.timer_menu.menuAction()):
            w.setEnabled(enabled)

    def rebuild_profile_menu(self):
        if self.profile_menu is None:
            return
        self.profile_menu.clear()
        self.profile_group = QActionGroup(self.profile_menu)
        for name in self.window.all_profiles() if hasattr(self, "window") else BUILTIN_PROFILES:
            a = QAction(name, self.profile_menu, checkable=True)
            a.triggered.connect(lambda _=False, n=name: self.apply_profile(n))
            self.profile_group.addAction(a)
            self.profile_menu.addAction(a)

    def sync_profile_menu(self, name: str | None):
        if self.profile_group is None:
            return
        for a in self.profile_group.actions():
            a.setChecked(a.text() == name)

    def show_window(self):
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _tray_click(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            if self.window.isVisible() and self.window.isActiveWindow():
                self.window.hide()
            else:
                self.show_window()
        elif reason == QSystemTrayIcon.MiddleClick:
            self.toggle_mute()

    def quit(self):
        self.volume_keys.disable()
        self.input_keys.disable()
        self.tray.hide()
        self.speaker.stop()
        self.app.quit()

    # ---- speaker events
    def on_conn(self, ok: bool, text: str):
        self.connected = ok
        if not ok:
            self.volume_known = False
        self.window.set_connected(ok, text)
        self.tray.setIcon(self.icon if ok else self.icon_grey)
        self.tray.setToolTip(f"{APP_NAME} – {'connected' if ok else text}"[:120])
        self._set_device_actions(ok)
        self._sync_hotkeys()

    def on_device(self, address: str):
        self.settings["speaker_address"] = address
        save_settings(self.settings)
        self.window.update_device_label(address)

    def on_state(self, st: dict, changed: set):
        self.window.update_state(st, changed)
        if "source" in changed and st["source"] in self.input_actions:
            self.input_actions[st["source"]].setChecked(True)
        if "timed_off" in changed and st["timed_off"] in self.timer_actions:
            self.timer_actions[st["timed_off"]].setChecked(True)
        if "volume" in changed and "volume" in st:
            v, mx = st["volume"], st.get("max_volume", P.MAX_VOLUME)
            self.tray.setToolTip(f"{APP_NAME} – {'muted' if v == 0 else f'volume {v}/{mx}'}")
            self.mute_action.setText("Unmute" if v == 0 else "Mute")
            if v > 0 and v != self.settings["premute"]:
                self.settings["premute"] = v
                self._save_later()
            if not self.enforce_cap():
                if self.volume_known and self.settings["osd"] and not self.window.isActiveWindow():
                    self.osd.show_value(v, mx)
            self.volume_known = True
        if "custom_eq" in changed:
            self._ensure_backup(st["custom_eq"])
            if self.pending_profile:
                name, self.pending_profile = self.pending_profile, None
                self.apply_profile(name)

    def _save_later(self):
        if not hasattr(self, "_save_timer"):
            self._save_timer = QTimer(singleShot=True, interval=2000, timeout=lambda: save_settings(self.settings))
        self._save_timer.start()

    def _ensure_backup(self, eq: P.CustomEq):
        if not self.settings.get("backup_done"):
            self.settings["profiles"][BACKUP_NAME] = [b.db for b in eq.bands]
            self.settings["backup_done"] = True
            save_settings(self.settings)
            self.window.refresh_profiles()
            self.tray.showMessage(APP_NAME, f"Your speaker's current custom EQ was saved as '{BACKUP_NAME}'.",
                                  self.icon, 5000)
            log("EQ backup saved")

    # ---- actions
    def apply_profile(self, name: str):
        vals = self.window.all_profiles().get(name)
        if vals is None:
            log(f"unknown profile {name!r}")
            return
        log(f"apply profile {name}")
        self.window.apply_db(vals)
        self.speaker.apply_eq([P.db_to_code(x) for x in vals])

    def set_input(self, src: int):
        self.speaker.set_input(src)
        self.osd.show_text(f"Input: {P.SOURCES[src]}", "")

    def current_cap(self) -> int:
        cap = self.settings["volume_cap"]
        s = self.settings
        if s["quiet_hours"]:
            now = QTime.currentTime().toString("HH:mm")
            start, end = s["quiet_start"], s["quiet_end"]
            inside = start <= now < end if start <= end else (now >= start or now < end)
            if inside:
                cap = min(cap, s["quiet_cap"])
        return cap

    def enforce_cap(self) -> bool:
        """Turn the speaker down to the active limit. Returns True if it had to."""
        cap = self.current_cap()
        self.window.set_cap_note("" if cap >= P.MAX_VOLUME else f"Limited to {cap}.")
        v = self.speaker.state.get("volume")
        if self.connected and v is not None and v > cap:
            log(f"volume {v} above limit, lowering to {cap}")
            self.speaker.set_volume(cap)
            self.osd.show_text(f"Volume limited to {cap}", "")
            return True
        return False

    def request_volume(self, v: int):
        cap = self.current_cap()
        if v > cap:
            v = cap
            self.osd.show_text(f"Volume limited to {cap}", "")
        self.speaker.set_volume(v)

    def toggle_mute(self):
        v = self.speaker.current_volume()
        if v is None:
            return
        target = 0 if v > 0 else min(max(1, self.settings["premute"]), self.current_cap())
        self.speaker.set_volume(target)
        self.osd.show_value(target, self.speaker.state.get("max_volume", P.MAX_VOLUME))

    def on_hotkey(self, action: str):
        log(f"hotkey {action}")
        if action in ("vol_up", "vol_down"):
            step = self.settings["key_step"] * (1 if action == "vol_up" else -1)
            cur = self.speaker.current_volume()
            if cur is None:
                return
            target = min(max(0, cur + step), self.current_cap())
            self.speaker.set_volume(target)
            # always give feedback for key presses, even with the overlay setting off
            self.osd.show_value(target, self.speaker.state.get("max_volume", P.MAX_VOLUME))
        elif action == "mute":
            self.toggle_mute()
        elif action.startswith("input:"):
            self.set_input(int(action.split(":")[1]))
        elif action == "next_profile":
            names = list(self.window.all_profiles())
            cur = self.window.matching_profile()
            name = names[(names.index(cur) + 1) % len(names)] if cur in names else names[0]
            self.apply_profile(name)
            self.osd.show_text(f"EQ: {name}", "")

    def on_session(self, locked: bool):
        if not self.settings["mute_on_lock"] or not self.connected:
            return
        v = self.speaker.current_volume()
        if locked and v:
            self.muted_by_lock = True
            self.settings["premute"] = v
            save_settings(self.settings)
            self.speaker.set_volume(0)
            log("muted on lock")
        elif not locked and self.muted_by_lock:
            self.muted_by_lock = False
            if v == 0:
                self.speaker.set_volume(min(self.settings["premute"], self.current_cap()))
            log("restored on unlock")

    def forget_speaker(self):
        if QMessageBox.question(self.window, "Forget speaker",
                                "Forget the remembered speaker? The app will then connect to the nearest M90.") \
                != QMessageBox.Yes:
            return
        self.settings["speaker_address"] = None
        save_settings(self.settings)
        self.window.update_device_label(None)
        self.speaker.forget()

    # ---- options
    def set_value(self, key: str, value):
        self.settings[key] = value
        save_settings(self.settings)
        if key in ("volume_keys", "input_keys"):
            self._sync_hotkeys()
            group = self.volume_keys if key == "volume_keys" else self.input_keys
            if value and self.connected and not group.active:
                QMessageBox.warning(self.window, APP_NAME, "Those keys are already taken by another app.")
        elif key == "lock_windows":
            if value:
                self.lock_timer.start()
                self._lock_tick()
                if not self.settings["volume_keys"] and QMessageBox.question(
                        self.window, APP_NAME,
                        "Windows will now keep the M90 at 100%, so your keyboard's volume keys would no longer "
                        "change anything. Let the volume keys control the speaker instead?") == QMessageBox.Yes:
                    self.window.t_keys.setChecked(True)
                    self.set_value("volume_keys", True)
            else:
                self.lock_timer.stop()
        elif key in ("volume_cap", "quiet_hours", "quiet_start", "quiet_end", "quiet_cap"):
            self.enforce_cap()

    def set_autostart(self, on: bool):
        try:
            winsys.set_autostart(on, ICON_FILE)
        except Exception as e:
            log(f"autostart error {e!r}")
            QMessageBox.warning(self.window, "Start with Windows", f"Could not change it: {e}")
        self.window.t_start.set_silent(winsys.autostart_enabled())

    def _sync_hotkeys(self):
        for group, key in ((self.volume_keys, "volume_keys"), (self.input_keys, "input_keys")):
            want = self.settings[key] and self.connected
            if want and not group.active:
                log(f"{key}: {'registered' if group.enable(self.hwnd) else 'already taken by another app'}")
            elif not want and group.active:
                group.disable()
                log(f"{key}: unregistered")

    def _lock_tick(self):
        if self.endpoint.lock_full():
            log("windows volume locked to 100%")


# =========================================================================== entry point
def main():
    args = sys.argv[1:]
    background = "--background" in args
    apply_profile = None
    if "--apply-profile" in args:
        i = args.index("--apply-profile")
        apply_profile = args[i + 1] if i + 1 < len(args) else None

    # single instance: a named mutex is race-free (the local socket is only used to talk)
    session = ctypes.c_ulong(0)
    ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(session))
    server_name = f"{APP_ID}-{os.environ.get('USERNAME', 'user')}-{session.value}"
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    mutex = k32.CreateMutexW(None, False, f"Local\\{APP_ID}")
    already_running = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS

    try:  # own taskbar identity/icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_ID}.App")
    except Exception:
        pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)

    if already_running:  # hand our request to the running instance and exit
        sock = QLocalSocket()
        sock.connectToServer(server_name)
        if sock.waitForConnected(2000):
            msg = b"apply:" + apply_profile.encode("utf-8") if apply_profile else (b"bg" if background else b"show")
            sock.write(msg)
            sock.flush()
            sock.waitForBytesWritten(1000)
        return

    app.setApplicationName(APP_NAME)
    app.setWindowIcon(make_icon())
    app.setStyleSheet(STYLE)
    app.setQuitOnLastWindowClosed(False)
    export_ico()

    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    QLocalServer.removeServer(server_name)
    if not server.listen(server_name):
        log(f"single-instance server failed: {server.errorString()}")

    log("start")
    ctl = Controller(app, background, apply_profile)

    def handle(c):
        data = bytes(c.readAll())
        if data.startswith(b"apply:"):
            ctl.apply_profile(data[6:].decode("utf-8", "replace"))
        elif data == b"show":
            ctl.show_window()

    def on_conn():
        c = server.nextPendingConnection()
        if c is None:
            return
        if c.bytesAvailable():
            handle(c)
        else:
            c.readyRead.connect(lambda: handle(c))

    server.newConnection.connect(on_conn)
    code = app.exec()
    del mutex
    sys.exit(code)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log("fatal: " + traceback.format_exc())
        raise
