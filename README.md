# TFR - Tools for Raz

**TFR** is a small Windows tray utility built in Python.

It shows the current RAM usage as a number inside the tray icon.

**Left click** the icon to open a small Windows 11 style panel with RAM usage in detail (percent and GB) and these shortcuts:

- **Text color** - switch the icon text between white and black
- **Display scale** - switch the Windows display scale between two values (175% and 225% by default); the current scale is shown on the right
- **Optimize memory** - run a [WinMemoryCleaner](https://github.com/IgorMundstein/WinMemoryCleaner) optimization directly, without opening it, and show how much memory was freed (see [Optimize memory](#optimize-memory))
- **GlideX** - start ASUS GlideX (installed from the Microsoft Store)
- **uTorrent** - start uTorrent (or bring up its window if it is already running)

At the bottom of the panel, the gear opens **Settings** and the power button exits TFR (their names show when you hover over them). The panel closes with `Esc` or a click anywhere else.

**Settings** (in the panel):

- **Text color** - the number in the tray icon: black or white
- **Panel color** - the panel itself: black or white
- **Match Windows mode** (on by default) - take both colors from the Windows mode: dark mode gives white text and a black panel, light mode gives black text and a white panel. Choosing a color by hand turns it off.
- **Show in panel** - tick the shortcuts you want; unticked ones are hidden from the panel and the right-click menu. **Text color** and **uTorrent** are unticked by default.
- **Bluetooth Auto-Off** (on by default) - automatically turn off Bluetooth when no devices are connected, after the time chosen in **Turn off after** (10 minutes to 2 hours, 30 minutes by default). See [Bluetooth Auto-Off](#bluetooth-auto-off).

**Right click** the icon for the same shortcuts as a plain menu, plus **Open WMC** to open WinMemoryCleaner itself. Hover over the icon to see `RAM Usage: NN%`.

## Optimize memory

**Optimize memory** does what the Optimize button in WinMemoryCleaner does, with the memory areas ticked there (TFR reads them from WinMemoryCleaner's settings on every click).

> WinMemoryCleaner is a separate program and is not included with TFR. Download `WinMemoryCleaner.exe` from its [releases page](https://github.com/IgorMundstein/WinMemoryCleaner/releases) and save it to `C:\Users\razda\WinMemoryCleaner.exe`, or change `WMC_PATH` in `wmc.py` to where you keep it (then build TFR again). Open it once to choose the memory areas.

WinMemoryCleaner needs admin rights. To avoid a UAC prompt on every click, TFR registers a Windows scheduled task, `\TFR\WinMemoryCleaner optimize`, that runs it with admin rights. The task has no schedule: it only runs when you click.

- The first click asks once for admin approval, to create the task.
- If you change the ticked areas in WinMemoryCleaner, the next click asks once more, to update the task.
- Every other click runs without a prompt.

To remove the task, run this in an admin PowerShell:

```powershell
schtasks /Delete /TN "\TFR\WinMemoryCleaner optimize" /F
```

## Bluetooth Auto-Off

When Bluetooth is on and none of your paired devices (headphones, mouse, keyboard, pen, phone...) is connected, TFR turns Bluetooth off after the chosen time. It is the same switch as in Windows Settings, so you turn Bluetooth back on there or in Quick Settings. TFR never turns it on.

- A device connecting stops the countdown. When the last one disconnects, it starts again from the beginning.
- Turning Bluetooth on by hand starts a new countdown (if nothing connects).
- Sleep and hibernation stop the countdown; after waking it starts over, so devices have time to reconnect.
- Changes in the settings apply right away.

It works from Windows' own connect and disconnect events: TFR does not poll or scan for devices, and starts no extra process. If TFR cannot tell for sure whether a device is connected, it leaves Bluetooth on. Each countdown, cancel and switch-off is written to the [log](#log).

The project runs on **Windows only**.

You can download the latest [Release](https://github.com/Raz-Dahan/TFR/releases/latest).
Once opened, TFR keeps running in the background until you choose **Exit** from its menu.
Starting it a second time does nothing: only one TFR runs at a time.

---

## Settings

Settings are stored in:

```text
%APPDATA%\TFR\config.json
```

The file is created with default values the first time TFR runs. The colors, the shown shortcuts and Bluetooth Auto-Off are changed in the panel's **Settings** and saved here automatically. For the other values, press `Win + R`, type `%APPDATA%\TFR` and press Enter, edit the file in any text editor, then restart TFR.

```json
{
    "refresh_interval_seconds": 0.5,
    "display_id": 1,
    "display_scales": [175, 225],
    "follow_system": true,
    "text_color": "white",
    "panel_color": "black",
    "features": {
        "text_color": false,
        "display_scale": true,
        "optimize_memory": true,
        "glidex": true,
        "utorrent": false
    },
    "bluetooth_auto_off": true,
    "bluetooth_idle_timeout": 30
}
```

| Key | Meaning | Default |
|---|---|---|
| `refresh_interval_seconds` | How often RAM usage is checked (0.1 to 60) | `0.5` |
| `display_id` | Which display **Toggle Display Scale** changes | `1` |
| `display_scales` | The two scales to switch between, in percent (100 to 500) | `[175, 225]` |
| `follow_system` | Take the colors from the Windows mode (overrides the two below) | `true` |
| `text_color` | Number in the tray icon: `"white"` or `"black"` | `"white"` |
| `panel_color` | The panel: `"black"` or `"white"` | `"black"` |
| `features` | Which shortcuts are shown in the panel and the right-click menu | all `true` except `text_color` and `utorrent` |
| `bluetooth_auto_off` | Turn Bluetooth off when no device is connected | `true` |
| `bluetooth_idle_timeout` | Minutes with nothing connected before that: `10`, `20`, `30`, `40`, `50`, `60`, `90` or `120` | `30` |

Notes:

- Any value that is missing or invalid falls back to its default, and the problem is written to the log.
- **Toggle Display Scale** switches from the first scale to the second, and from any other scale back to the first.
- **Open WMC** opens WinMemoryCleaner with admin rights, so Windows asks for approval (UAC) every time.

## Log

TFR writes a small log file to:

```text
%APPDATA%\TFR\TFR.log
```

When something fails (for example the display scale cannot be changed, or WinMemoryCleaner is not found), TFR also shows a Windows notification. The full details are in the log.

## Notifications

TFR's notifications show the TFR logo and the name **TFR** at the top. Windows takes both from a **TFR** shortcut in the Start menu, which TFR creates (and points to the running `TFR.exe`) every time it starts. The shortcut also starts TFR from the Start menu.

---

## Requirements

- Windows
- Python 3.10 or higher (only for running from source or building)
- `DisplayConfig` PowerShell module, for **Toggle Display Scale**
- [WinMemoryCleaner](https://github.com/IgorMundstein/WinMemoryCleaner/releases), downloaded separately, for **Optimize memory** (see [Optimize memory](#optimize-memory))
- ASUS GlideX from the Microsoft Store, for **GlideX**
- uTorrent, installed in its default folder (`%APPDATA%\uTorrent`), for **uTorrent**

Each of these is needed only for its own feature. Features you don't use can be hidden in the panel's **Settings**.

Python packages (versions are pinned in `requirements.txt`):

```txt
psutil
pystray
Pillow
winrt-runtime
winrt-Windows.Devices.Enumeration
winrt-Windows.Devices.Radios
winrt-Windows.Foundation
winrt-Windows.Foundation.Collections
```

The `winrt-*` packages give Python access to the Windows Runtime, for **Bluetooth Auto-Off**.

PowerShell module:

```powershell
Install-Module DisplayConfig -Scope CurrentUser
```

> `requirements.txt` is only for Python packages. The `DisplayConfig` module is installed separately through PowerShell.

---

## Run from source

1. Clone the repository:

```powershell
git clone https://github.com/Raz-Dahan/TFR.git
cd TFR
```

2. Install the Python packages and the PowerShell module:

```powershell
.\setup.ps1
```

If PowerShell asks for permission to install from PSGallery, type `Y`.

3. Run the app:

```powershell
python TFR.py
```

When run from source, log messages are also printed to the console.

> With the Python from the Microsoft Store, Windows redirects `%APPDATA%` to a private folder of that Python. A source run then uses separate settings from the built `.exe`.

---

## Build as an EXE

```powershell
.\build.ps1
```

The script:

- creates a separate virtual environment in `%USERPROFILE%\.tfr-build` (outside the project, so OneDrive does not sync it)
- installs the packages from `requirements-build.txt` there, only when it or `requirements.txt` changed
- closes TFR if it runs from `dist`, and starts the new version after the build
- builds a single `dist\TFR.exe` (about 12 MB)

What goes into the `.exe` is set in `TFR.spec`. Modules and data TFR does not use (such as OpenSSL and Tcl's time zone files) are left out, which keeps the file small and makes it start faster. The version in the file's Properties comes from `__version__` in `TFR.py`.

## Start with Windows

1. Press `Win + R`, type `shell:startup` and press Enter.
2. Copy `dist\TFR.exe` into the folder that opens.

To update, choose **Exit** from the TFR menu first, then replace the file.

---

## Project layout

| File | Purpose |
|---|---|
| `TFR.py` | The app: tray icon, menu, actions, settings and log |
| `flyout.py` | The panel that opens on a left click |
| `app_identity.py` | TFR's name and logo in notifications (the Start menu shortcut) |
| `wmc.py` | Optimize memory with WinMemoryCleaner, through the scheduled task |
| `bluetooth.py` | Bluetooth Auto-Off: follows Windows' Bluetooth events and turns the radio off |
| `requirements.txt` | Pinned Python packages |
| `requirements-build.txt` | Packages for building (adds PyInstaller) |
| `setup.ps1` | Installs the packages and the `DisplayConfig` module, for running from source |
| `build.ps1` | Builds `dist\TFR.exe` |
| `TFR.spec` | Build settings: what goes into the `.exe`, icon and version details |
| `logo.ico` | Icon of the `.exe` file |

## Customization

Most options are in `config.json` (see [Settings](#settings)).

To change how the tray icon looks, edit `TFR.py`:

- `ICON_SIZE` and `FONT_FILE` near the top
- `create_icon()` for the text size and position

To change the panel, edit `flyout.py`:

- the size and font constants at the top of the `Flyout` class
- the `DARK` and `LIGHT` colors (the black and the white panel)

The panel's rows are listed in `_flyout_rows()` in `TFR.py`. The WinMemoryCleaner path is `WMC_PATH` in `wmc.py`, and the uTorrent path is `UTORRENT_PATH` in `TFR.py`.

---

## License

This project is licensed under the MIT License.
See the [LICENSE](LICENSE) file for details.

---

## Acknowledgments

- The tray icon is implemented using the [pystray](https://github.com/moses-palmer/pystray) library.
- RAM usage is read using the [psutil](https://github.com/giampaolo/psutil) library.
- Icon text rendering is handled with [Pillow](https://github.com/python-pillow/Pillow).
- Bluetooth Auto-Off uses the Windows Runtime APIs through [PyWinRT](https://github.com/pywinrt/pywinrt).
