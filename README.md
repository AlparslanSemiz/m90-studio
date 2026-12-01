<h1>M90 Studio</h1>

An unofficial Windows tray app for **Edifier M90** desktop speakers. It controls the
speaker's own hardware settings over Bluetooth LE while your audio keeps playing over USB-C,
and shows a Windows-11-style volume overlay whenever the level changes, **including when you
use the speaker's remote**.

<p>
  <img src="docs/screenshot.png" width="380" alt="M90 Studio main window">
</p>
<p>
  <img src="docs/osd-vol.png" alt="Volume overlay">
  <img src="docs/osd-input.png" alt="Input overlay">
  <img src="docs/osd-eq.png" alt="EQ overlay">
</p>

## Features

- **Volume overlay** for the speaker's hardware volume (0–50): remote, keyboard or app.
- **Volume & mute**: mute remembers the previous level, even across restarts.
- **Input switching**: Bluetooth / USB / HDMI / Optical / AUX.
- **Equalizer**: the Classic / Monitor / Dynamic / Custom presets plus the 9-band custom EQ
  (62 Hz–16 kHz, ±3 dB in 0.5 dB steps). Built-in profiles ("Clean – less bass", "Night",
  "Vocal", …) and your own saved profiles. Your speaker's existing custom EQ is backed up on
  first connect.
- **Speaker settings**: subwoofer output level, sleep timer, auto power saving, Bluetooth
  connection tone, multipoint, rename, power off.
- **Volume limit & quiet hours**: a maximum level that also applies to the remote, and an
  optional lower limit during set hours.
- **Tray menu**: mute, input, EQ profile and sleep timer without opening the window;
  middle-click the tray icon to mute. The icon turns grey when the speaker isn't connected.
- **Keyboard**: optionally let the keyboard's volume keys drive the speaker; `Ctrl+Alt+1…5`
  to switch input, `Ctrl+Alt+E` for the next EQ profile.
- **Windows integration**: keep Windows' own volume for the M90 at 100 % (cleanest signal),
  mute while the PC is locked, start with Windows.

Every change is read back from the speaker, so the UI always shows what the speaker really
does. If the connection drops (speaker off, input change) the app reconnects by itself.

## Install

**Easiest:** download `M90Studio.exe` from the
[latest release](https://github.com/AlparslanSemiz/m90-studio/releases/latest) and run it.
It is not code-signed, so Windows SmartScreen may ask you to confirm the first time.

**From source** (Windows 10/11, Python 3.10+):

```powershell
git clone https://github.com/AlparslanSemiz/m90-studio
cd m90-studio
pip install -r requirements.txt
pythonw app.pyw
```

Options: `--background` starts in the tray only; `--apply-profile "Clean – less bass"`
applies an EQ profile (also works when the app is already running).

To build the exe yourself: `pip install pyinstaller` and run `.\build.ps1`.

## Good to know

- The M90 accepts **one** Bluetooth LE control connection at a time. While M90 Studio is
  connected, the EDIFIER ConneX phone app can't connect (and vice versa).
- The app remembers the first M90 it connects to and only talks to that one afterwards
  (*App → Forget speaker* to change it), so it won't touch a neighbour's speaker.
- The M90 drops the Bluetooth LE link a few seconds after an input change. M90 Studio shows
  "Switching…", reconnects and re-sends the request if needed.
- Settings: `%APPDATA%\M90Studio\settings.json` · Log: `%LOCALAPPDATA%\M90Studio\log.txt`
  (Bluetooth addresses are masked).

## Hardware self-test

```powershell
python tools/hw_selftest.py          # change, verify and restore every setting
python tools/hw_selftest.py --input  # also switch the input and back (audio drops briefly)
```

Quit M90 Studio first. The test restores all original settings even if it fails or is
interrupted, and never sends power-off.

## Protocol & safety

The BLE protocol is documented by the community in
[kralonur/edifier-speakers-ble](https://github.com/kralonur/edifier-speakers-ble) (MIT) and
was tested here on a real M90 (firmware 1.5.1). Only commands verified on hardware are
implemented; codec/LDAC changes, reset, firmware update (OTA) and pairing commands are
deliberately left out. Values are validated before anything is sent.

| File | Contents |
|---|---|
| `app.pyw` | UI, tray, overlay, settings |
| `speaker.py` | BLE connection: background thread, reconnects, read-back verification |
| `protocol.py` | Frame format, commands, reply decoding |
| `winsys.py` | Windows volume, hotkeys, lock events, autostart |
| `tools/hw_selftest.py` | Hardware self-test |

## Acknowledgements

- Protocol documentation: [kralonur/edifier-speakers-ble](https://github.com/kralonur/edifier-speakers-ble)
- Command layouts were cross-checked against [Droid567492/EdifierDesktop](https://github.com/Droid567492/EdifierDesktop).
  No code was copied from either project.

## Disclaimer

M90 Studio is an independent, unofficial project. It is not affiliated with, endorsed by,
or supported by Edifier. "Edifier", "EDIFIER ConneX" and "M90" are trademarks of their
respective owners and are used only to identify compatible hardware. The protocol was
reverse-engineered by the community; use at your own risk. The software is provided "as is"
(see [LICENSE](LICENSE)).
