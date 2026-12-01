"""Windows helpers: M90 endpoint volume, global hotkeys, session lock events, autostart."""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import POINTER, cast, wintypes

from PySide6.QtCore import QAbstractNativeEventFilter

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STARTUP_DIR = os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs\Startup")
STARTUP_LNK = os.path.join(STARTUP_DIR, "M90 Studio.lnk")

_user32 = ctypes.windll.user32


# ------------------------------------------------------------ endpoint volume
class M90Endpoint:
    """Windows' own (digital) volume of the 'Speakers (EDIFIER M90)' playback device."""

    def __init__(self):
        self._vol = None

    def _find(self):
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        import pycaw.constants as C

        enum = AudioUtilities.GetDeviceEnumerator()
        coll = enum.EnumAudioEndpoints(C.EDataFlow.eRender.value, C.DEVICE_STATE.ACTIVE.value)
        for i in range(coll.GetCount()):
            d = coll.Item(i)
            name = (AudioUtilities.CreateDevice(d).FriendlyName or "").upper()
            # only the M90 - never other Edifier devices such as headphones
            if "EDIFIER M90" in name:
                return cast(d.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        return None

    def lock_full(self) -> bool:
        """Keep Windows volume at 100 % and unmuted. Returns True if it changed something."""
        for _ in range(2):
            try:
                if self._vol is None:
                    self._vol = self._find()
                if self._vol is None:
                    return False
                changed = False
                if self._vol.GetMasterVolumeLevelScalar() < 0.999:
                    self._vol.SetMasterVolumeLevelScalar(1.0, None)
                    changed = True
                if self._vol.GetMute():
                    self._vol.SetMute(0, None)
                    changed = True
                return changed
            except Exception:
                self._vol = None  # device re-plugged: look it up again
        return False


# ------------------------------------------------------------ hotkeys + session events
WM_HOTKEY = 0x0312
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x7, 0x8
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
VK_VOLUME_MUTE, VK_VOLUME_DOWN, VK_VOLUME_UP = 0xAD, 0xAE, 0xAF

# id -> (modifiers, vk, action); ids are in the application range 0x0000-0xBFFF
VOLUME_KEYS = {
    0x0101: (0, VK_VOLUME_UP, "vol_up"),
    0x0102: (0, VK_VOLUME_DOWN, "vol_down"),
    0x0103: (0, VK_VOLUME_MUTE, "mute"),
}
INPUT_KEYS = {  # Ctrl+Alt+1..5 -> input source 1..5, Ctrl+Alt+E -> next EQ profile
    0x0201: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("1"), "input:1"),
    0x0202: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("2"), "input:2"),
    0x0203: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("3"), "input:3"),
    0x0204: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("4"), "input:4"),
    0x0205: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("5"), "input:5"),
    0x0206: (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("E"), "next_profile"),
}


class HotkeyGroup:
    def __init__(self, keys: dict):
        self.keys = keys
        self.active = False
        self.hwnd = None

    def enable(self, hwnd: int) -> bool:
        if self.active:
            return True
        self.hwnd = hwnd
        ok = all(_user32.RegisterHotKey(hwnd, hid, mods, vk) for hid, (mods, vk, _a) in self.keys.items())
        if not ok:
            self.disable()
            return False
        self.active = True
        return True

    def disable(self):
        for hid in self.keys:
            _user32.UnregisterHotKey(self.hwnd, hid)
        self.active = False


class NativeEvents(QAbstractNativeEventFilter):
    """Routes WM_HOTKEY and session lock/unlock messages for one window to callbacks."""

    def __init__(self, on_action, on_session):
        super().__init__()
        self.on_action = on_action      # on_action(action: str)
        self.on_session = on_session    # on_session(locked: bool)
        self.groups: list[HotkeyGroup] = []
        self.hwnd = None

    def watch_session(self, hwnd: int):
        self.hwnd = hwnd
        try:
            ctypes.windll.wtsapi32.WTSRegisterSessionNotification(hwnd, 0)  # NOTIFY_FOR_THIS_SESSION
        except Exception:
            pass

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) != b"windows_generic_MSG":
            return False, 0
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == WM_HOTKEY:
            for g in self.groups:
                if g.active and msg.wParam in g.keys:
                    self.on_action(g.keys[msg.wParam][2])
                    return True, 0
        elif msg.message == WM_WTSSESSION_CHANGE and msg.wParam in (WTS_SESSION_LOCK, WTS_SESSION_UNLOCK):
            self.on_session(msg.wParam == WTS_SESSION_LOCK)
        return False, 0


# ------------------------------------------------------------ autostart
def _pythonw() -> str:
    exe = sys.executable
    if getattr(sys, "frozen", False):  # PyInstaller build
        return exe
    cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return cand if os.path.exists(cand) else exe


def autostart_enabled() -> bool:
    return os.path.exists(STARTUP_LNK)


def set_autostart(on: bool, icon_path: str | None = None):
    if not on:
        if os.path.exists(STARTUP_LNK):
            os.remove(STARTUP_LNK)
        return
    import comtypes.client

    shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
    lnk = shell.CreateShortcut(STARTUP_LNK)
    lnk.TargetPath = _pythonw()
    if getattr(sys, "frozen", False):
        lnk.Arguments = "--background"
        lnk.WorkingDirectory = os.path.dirname(sys.executable)
    else:
        lnk.Arguments = f'"{os.path.join(APP_DIR, "app.pyw")}" --background'
        lnk.WorkingDirectory = APP_DIR
    lnk.Description = "M90 Studio - Edifier M90 control"
    if icon_path and os.path.exists(icon_path):
        lnk.IconLocation = icon_path + ",0"
    lnk.Save()
