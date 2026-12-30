# TFR - Tools for Raz

**TFR** is a small Windows tray utility built in Python.

It shows the current RAM usage as a number inside the tray icon.

**Left click** the icon to open a small Windows 11 style panel with RAM usage in detail (percent and GB) and these shortcuts:

- **Text color** - switch the icon text between white and black
- **Display scale** - switch the Windows display scale between two values chosen in setup; the current scale is shown on the right
- **Optimize memory** - run a [WinMemoryCleaner](https://github.com/IgorMundstein/WinMemoryCleaner) optimization directly, without opening it, and show how much memory was freed (see [Optimize memory](#optimize-memory))
- **Rotate PDF** - turn all pages of the PDF selected in File Explorer to portrait or landscape (see [Rotate PDF](#rotate-pdf))
- **GlideX** - start ASUS GlideX (installed from the Microsoft Store)
- **uTorrent** - start uTorrent (or bring up its window if it is already running); the folder icon on the right opens uTorrent's folder

At the bottom of the panel, the gear opens **Settings** and the power button exits TFR (their names show when you hover over them). The panel closes with `Esc` or a click anywhere else.

The panel works like Windows 11's own taskbar flyouts (such as Quick Settings): it opens centered over the TFR icon, the same distance above the taskbar (also with an auto-hiding taskbar), slides up from behind the taskbar and back down when it closes, and has the same rounded corners and shadow. With **Animation effects** turned off in Windows, it just appears.

**Settings** (in the panel):

- **Text color** - the number in the tray icon: black or white
- **Panel color** - the panel itself: black (the color of Windows' dark taskbar) or white
- **Match Windows mode** (on by default) - take both colors from the Windows mode: dark mode gives white text and a black panel, light mode gives black text and a white panel. Choosing a color by hand turns it off.
- **Show in panel** - tick the shortcuts you want; unticked ones are hidden from the panel and the right-click menu
- **Bluetooth Auto-Off** - automatically turn off Bluetooth when no devices are connected, after the time chosen in **Turn off after** (10 minutes to 2 hours, 30 minutes by default). See [Bluetooth Auto-Off](#bluetooth-auto-off).
- **Run setup again** - open the setup window to add or remove features, or change the display, the scales or the programs TFR starts
- **Uninstall TFR** - see [Uninstall](#uninstall)

The settings offer only the features chosen in setup. Features left out in setup are not in the panel, the menu or the settings at all; to add one, use **Run setup again**.

**Right click** the icon for the same shortcuts as a plain menu, plus **Open WMC** to open WinMemoryCleaner itself (when **Optimize memory** is shown). Hover over the icon to see `RAM Usage: NN%`.

The project runs on **Windows only**.

---

## Install

1. Download `TFR-Wizard.exe` from the latest [Release](https://github.com/Raz-Dahan/TFR-Public/releases/latest).
2. Open the wizard. If Windows blocks the file, see [Windows security](#windows-security).
3. The setup window asks:
   - which features TFR includes (GlideX is offered only on ASUS computers, or when it is installed). Only these are in its panel, menu and settings.
   - for **Display scale**: which display, and the two scales to switch between (only the scales Windows offers for that display)
   - for **Optimize memory**: the WinMemoryCleaner on this computer, or download the latest version from its GitHub page (checked against the release after the download)
   - for **Rotate PDF**: nothing. If PdfCraft is not on this computer, setup downloads it (about 125 MB) and installs it for your account, without admin approval.
   - for **uTorrent**: the uTorrent it found, or a link to its download page and a button to choose `uTorrent.exe`. Its installer offers extra programs to decline, so setup leaves installing it to you.
   - whether to turn on **Bluetooth Auto-Off** (only when the computer has Bluetooth)
4. Choose **Start TFR when I sign in** if you want automatic startup. It is off on new installs. Click **Install**. Setup installs `%LOCALAPPDATA%\Programs\TFR\TFR.exe` for your account and launches it. **Open TFR** opens the panel.

The downloaded `TFR-Wizard.exe` is not needed afterwards and can be deleted.

> Windows may hide a new tray icon behind the `^` next to the clock. To keep TFR's number in sight, drag it from there to the taskbar, or turn TFR on in Windows Settings > Personalization > Taskbar > **Other system tray icons**.

RAM sampling pauses while your session is locked. TFR refreshes the icon when you return and responds to changes in display scale and Windows theme.

Once started, TFR keeps running in the background until you choose **Exit** from its menu. Starting it a second time does nothing: only one TFR runs at a time.

### Windows security

Automatic startup uses a [Windows Startup shortcut](https://support.microsoft.com/en-us/windows/experience/startup-boot/configure-startup-applications-in-windows) (`shell:startup\TFR.lnk`). You can change the choice in **Run setup again**. If Windows blocks shortcut creation, TFR can still run manually from Start or its installation folder. Check **Settings > Apps > Startup** if Windows has disabled the entry.

[SmartScreen](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation) may warn about a new or unsigned download. Download TFR from the official [Releases page](https://github.com/Raz-Dahan/TFR-Public/releases). If Defender quarantines a file, keep protection enabled and report the detection name, file hash and version to the maintainer. Maintainers can [submit a suspected false positive to Microsoft](https://www.microsoft.com/en-us/wdsi/filesubmission).

### Update

Download the new `TFR-Wizard.exe` and open it. Setup shows the installed version and offers **Update**, which keeps your settings, closes the running TFR, replaces the application and starts the new one. Setup detects older Startup installations and removes the old executable after the new copy starts and the sign-in preference is applied. **Change settings** goes through the setup pages first and saves what you choose there, the same as **Run setup again**. That is also how to add a feature that is new in this version, like **Rotate PDF**.

### Change your choices

In the panel, open **Settings** and click **Run setup again**. Saving restarts TFR with the new choices. A feature you add is shown in the panel and the menu right away (and Bluetooth Auto-Off is turned on); the features that were already included keep what you chose in **Show in panel**.

### Uninstall

In the panel, open **Settings** and click **Uninstall TFR** (or run `TFR-Wizard.exe --uninstall`). It removes:

- the installed executable and any TFR Startup shortcut or legacy Startup executable
- its settings and log (`%APPDATA%\TFR`)
- its Start menu shortcut
- the WinMemoryCleaner scheduled task, if there is one (Windows asks for admin approval)
- WinMemoryCleaner, if setup downloaded it (`%LOCALAPPDATA%\TFR`)

Other programs, like uTorrent, GlideX, PdfCraft (also when setup installed it) or a WinMemoryCleaner you saved yourself, stay. To remove PdfCraft, use Windows Settings > Apps > Installed apps.

---

## Optimize memory

**Optimize memory** does what the Optimize button in WinMemoryCleaner does, with the memory areas ticked there (TFR reads them from WinMemoryCleaner's settings on every click; if WinMemoryCleaner was never opened, all areas are used). To choose the areas, right-click TFR's icon, click **Open WMC** and tick them.

> WinMemoryCleaner is a separate program by Igor Mundstein and is not part of TFR. Setup finds it on this computer or downloads it from its [releases page](https://github.com/IgorMundstein/WinMemoryCleaner/releases).

WinMemoryCleaner needs admin rights. To avoid a UAC prompt on every click, TFR registers a Windows scheduled task, `\TFR\WinMemoryCleaner optimize`, that runs it with admin rights. The task has no schedule: it only runs when you click.

- The first click asks once for admin approval, to create the task.
- If you change the ticked areas in WinMemoryCleaner, the next click asks once more, to update the task.
- Every other click runs without a prompt.

[Uninstall](#uninstall) removes the task. To remove it by hand, run this in an admin PowerShell:

```powershell
schtasks /Delete /TN "\TFR\WinMemoryCleaner optimize" /F
```

## Rotate PDF

Select a PDF in File Explorer (or on the desktop), open TFR and click **Rotate PDF**. A window in the middle of the screen asks for **Portrait** or **Landscape**:

- **Portrait** turns the landscape pages 90° left.
- **Landscape** turns the portrait pages 90° right.
- Pages that already are as chosen stay as they are.

The likely choice is already marked: portrait if any page is landscape, otherwise landscape. Press Enter to accept it, the arrow keys to switch, or Esc to cancel. With several PDFs selected, the choice applies to all of them.

The window then shows a gray check mark while the pages turn. It becomes green when the PDF is saved, and the window closes by itself after a moment (or at once with a click, Enter or Esc). If something goes wrong, it shows the reason and stays open until you close it.

The rotation is saved in the PDF itself, without a copy. Only the page angles are added to the file, so the quality does not change, and rotating back undoes it. A PDF that is read-only, locked by another program or protected by a password is left as it was, and TFR says so.

With several File Explorer windows open, TFR takes the selection from the one used last that has a PDF selected. The window shows the file name before anything changes.

> This uses the command line of [PdfCraft](https://getartcraft.com/apps/pdfcraft), a separate free program that is not part of TFR. Setup uses the PdfCraft on this computer, or installs version 0.23.2 from its [releases page](https://github.com/storytold/pdfcraft/releases) (checked after the download), without a desktop icon or right-click menu entries.

## Bluetooth Auto-Off

When Bluetooth is on and none of your paired devices (headphones, mouse, keyboard, pen, phone...) is connected, TFR turns Bluetooth off after the chosen time. It is the same switch as in Windows Settings, so you turn Bluetooth back on there or in Quick Settings. TFR never turns it on.

- A device connecting stops the countdown. When the last one disconnects, it starts again from the beginning.
- Turning Bluetooth on by hand starts a new countdown (if nothing connects).
- Sleep and hibernation stop the countdown; after waking it starts over, so devices have time to reconnect.
- Changes in the settings apply right away.

It works from Windows' own connect and disconnect events: TFR does not poll or scan for devices, and starts no extra process. If TFR cannot tell for sure whether a device is connected, it leaves Bluetooth on. Each countdown, cancel and switch-off is written to the [log](#log).

---

## Settings

Settings are stored in:

```text
%APPDATA%\TFR\config.json
```

Setup writes the file atomically. TFR keeps the previous readable version in `config.json.bak` and uses it if the main file becomes unreadable. The colors, the shown shortcuts and Bluetooth Auto-Off are changed in the panel's **Settings**; the included features, the display, the scales and the program paths in **Run setup again**. To edit another value, press `Win + R`, type `%APPDATA%\TFR` and press Enter, edit the file in any text editor, then restart TFR.

```json
{
    "refresh_interval_seconds": 0.5,
    "display": "\\\\?\\DISPLAY#...",
    "display_scales": [175, 225],
    "follow_system": true,
    "text_color": "white",
    "panel_color": "black",
    "included": ["display_scale", "optimize_memory", "rotate_pdf", "glidex", "bluetooth_auto_off"],
    "features": {
        "text_color": false,
        "display_scale": true,
        "optimize_memory": true,
        "rotate_pdf": true,
        "glidex": true,
        "utorrent": false
    },
    "bluetooth_auto_off": true,
    "bluetooth_idle_timeout": 30,
    "wmc_path": "%USERPROFILE%\\WinMemoryCleaner.exe",
    "utorrent_path": "%APPDATA%\\uTorrent\\uTorrent.exe"
}
```

| Key | Meaning | Default |
|---|---|---|
| `refresh_interval_seconds` | How often RAM usage is checked (0.1 to 60) | `0.5` |
| `display` | Which display **Display scale** changes, as Windows names it (setup picks it; `""` is the main display) | `""` |
| `display_scales` | The two scales to switch between, in percent (100 to 500) | `[175, 225]` |
| `follow_system` | Take the colors from the Windows mode (overrides the two below) | `true` |
| `text_color` | Number in the tray icon: `"white"` or `"black"` | `"white"` |
| `panel_color` | The panel: `"black"` or `"white"` | `"black"` |
| `included` | What setup included: feature names and `bluetooth_auto_off`. Only these are in the panel, the menu and the settings; the rest stay off. In a settings file without it (from an older version), what that file shows counts as included | set by setup |
| `features` | Which shortcuts are shown in the panel and the right-click menu | all `true` except `text_color` and `utorrent` |
| `bluetooth_auto_off` | Turn Bluetooth off when no device is connected | `true` |
| `bluetooth_idle_timeout` | Minutes with nothing connected before that: `10`, `20`, `30`, `40`, `50`, `60`, `90` or `120` | `30` |
| `wmc_path` | `WinMemoryCleaner.exe` (`%VARIABLES%` are allowed) | `%USERPROFILE%\WinMemoryCleaner.exe` |
| `utorrent_path` | `uTorrent.exe` (`%VARIABLES%` are allowed) | `%APPDATA%\uTorrent\uTorrent.exe` |

Notes:

- Any value that is missing or invalid falls back to its default, and the problem is written to the log.
- **Display scale** switches from the first scale to the second, and from any other scale back to the first. A scale Windows does not offer for the display gives an error notification.
- **Open WMC** opens WinMemoryCleaner with admin rights, so Windows asks for approval (UAC) every time.
- Settings files from TFR versions without setup still work: their `display_id` is ignored, and the main display is used until setup is run again.

## Log

TFR writes a small log file to:

```text
%APPDATA%\TFR\TFR.log
```

When something fails (for example the display scale cannot be changed, or WinMemoryCleaner is not found), TFR also shows a Windows notification. The full details are in the log. Setup writes to the same log.

## Notifications

TFR's notifications show the TFR logo and the name **TFR** at the top. Windows takes both from a **TFR** shortcut in the Start menu, which TFR creates (and points to the running `TFR.exe`) every time it starts. The shortcut also starts TFR from the Start menu.

---

## Requirements

- Windows 10 or 11
- Python 3.10 or higher (only for running from source or building)
- [WinMemoryCleaner](https://github.com/IgorMundstein/WinMemoryCleaner/releases), for **Optimize memory** (setup can download it)
- [PdfCraft](https://getartcraft.com/apps/pdfcraft), for **Rotate PDF** (setup installs it)
- ASUS GlideX from the Microsoft Store, for **GlideX**
- uTorrent, for **uTorrent**

Each of these is needed only for its own feature. **Display scale** uses Windows itself and needs nothing extra.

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

---

## Run from source

1. Clone the repository:

```powershell
git clone https://github.com/Raz-Dahan/TFR-Public.git
cd TFR-Public
```

2. Install the Python packages:

```powershell
.\setup.ps1
```

3. Choose the features (optional; without it TFR uses the defaults):

```powershell
python TFR.py --setup
```

4. Run the app:

```powershell
python TFR.py
```

When run from source, log messages are also printed to the console. Setup run from source saves the settings and starts TFR from source; it does not copy anything to the Startup folder.

> With the Python from the Microsoft Store, Windows redirects `%APPDATA%` to a private folder of that Python. A source run then uses separate settings from the built `.exe`.

---

## Build as an EXE

```powershell
.\build.ps1
```

The script:

- creates a separate virtual environment in `%USERPROFILE%\.tfr-build` (outside the project, so OneDrive does not sync it)
- installs the packages from `requirements-build.txt` there, only when it or `requirements.txt` changed
- closes `dist\TFR-Wizard.exe` if it is open (the installed TFR is not touched)
- builds a single `dist\TFR-Wizard.exe` (about 12 MB)

Open `dist\TFR-Wizard.exe` to install it or update the installed TFR. It is the same program as the installed TFR: outside the installation directory it opens setup. The installed `TFR.exe` runs the tray app. Either one takes `--setup` or `--uninstall`.

For a signed release, run `.\build.ps1 -SigningThumbprint <thumbprint>` with a trusted code signing certificate in the current user's Personal store. The build verifies the timestamped signature. Without the parameter the build is unsigned.

Run `python -m unittest discover -s tests` on a Windows desktop to check the UI, tray, settings, Bluetooth and installer.

What goes into the `.exe` is set in `TFR.spec`. Modules and data TFR does not use (such as OpenSSL and Tcl's time zone files) are left out, which keeps the file small and makes it start faster. Setup downloads through Windows' own `curl.exe`. The version in the file's Properties comes from `__version__` in `TFR.py`.

---

## Project layout

| File | Purpose |
|---|---|
| `TFR.py` | The app: tray icon, menu, actions, settings and log; starts setup when needed |
| `tray.py` | Windows tray icon, RAM timer, theme and session changes, Explorer recovery |
| `flyout.py` | The panel that opens on a left click |
| `shadow.py` | The panel's rounded edge and shadow, and its slide in and out |
| `wizard.py` | The setup window: install, update, change choices, uninstall |
| `installer.py` | What setup does: find programs, download WinMemoryCleaner, install PdfCraft, install and manage the Startup shortcut, close and start TFR |
| `display_scale.py` | Reads and changes the display scale through Windows' display API |
| `app_identity.py` | TFR's name and logo in notifications (the Start menu shortcut) |
| `wmc.py` | Optimize memory with WinMemoryCleaner, through the scheduled task |
| `pdf_rotate.py` | Rotate PDF: finds PdfCraft and turns the pages with it |
| `rotate_dialog.py` | The window that asks for portrait or landscape and shows the result |
| `explorer.py` | Which files are selected in File Explorer |
| `bluetooth.py` | Bluetooth Auto-Off: follows Windows' Bluetooth events and turns the radio off |
| `requirements.txt` | Pinned Python packages |
| `requirements-build.txt` | Packages for building (adds PyInstaller) |
| `setup.ps1` | Installs the Python packages, for running from source |
| `build.ps1` | Builds `dist\TFR-Wizard.exe` |
| `TFR.spec` | Build settings: what goes into the `.exe`, icon and version details |
| `logo.ico` | Icon of the `.exe` file and the setup window |

## Customization

Most options are in `config.json` (see [Settings](#settings)).

To change how the tray icon looks, edit `tray.py`:

- `ICON_FONT`, `ICON_FONT_SIZE` and `ICON_TEXT_MIDDLE` near the top, for the number's font, size and height
- `create_icon()` for how it is drawn. The icon is drawn at the exact size Windows shows tray icons at, so the number stays sharp.

To change the panel, edit `flyout.py`:

- the size and font constants at the top of the `Flyout` class
- the `DARK` and `LIGHT` colors (the black and the white panel). The grays are worked out from the panel and text colors, at the strengths listed there.

The shadow, corners and slide timing are at the top of `shadow.py`.

The panel's rows are defined in `_define_features()` in `TFR.py`. The setup pages are the `_draw_...` methods in `wizard.py`.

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
- Rotate PDF uses [PdfCraft](https://github.com/storytold/pdfcraft) by the ArtCraft Team.
- Optimize memory runs [WinMemoryCleaner](https://github.com/IgorMundstein/WinMemoryCleaner) by Igor Mundstein.
