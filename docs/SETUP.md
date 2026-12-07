# Setup and operation

## Environment and installation

The verified development interpreter is Python 3.11 on Windows. The application
uses Tkinter, native OpenCV/NumPy/Tesseract components and MuMu-specific capture
DLLs. Do not assume other operating systems or interpreter architectures work
because an individual module imports.

Install MuMu separately, clone the repository, and run from its root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m tkinter
```

Close the small Tk test window. Activation is optional when using the full Python
path. `requirements.txt` covers the main application, not every historical script
in `code/`; it is an unpinned dependency list.

`tesserocr` is a native Tesseract binding. A native build or missing-DLL failure
requires a compatible Python/native-library installation. Copying language data
alone cannot repair it. Installing the standalone Tesseract command also does not
guarantee that the Python binding imports in your virtual environment.

```powershell
.\.venv\Scripts\python.exe -c "import cv2, numpy, tesserocr, tkinter; print('Core imports OK')"
```

Keep the bundled `bin/adb/adb.exe` and companion DLLs, `bin/pic/`,
`bin/tessdata/eng.traineddata`, `bin/config.ini` and `bin/presets/` alongside the
source. Pip does not provide these project assets. The dashboard's OCR check
tests the engine and language data together.

## Local configuration and runtime files

| Path | Role |
| --- | --- |
| `bin/config.ini` | Tracked settings for bot behavior |
| `bin/LinkURL.ini` | Private MuMu path, optional webhook and mode-specific URLs |
| `bin/settings.json` | Private theme, geometry and start/stop schedules |
| `bin/presets/*.ini` | Named configuration presets |
| `inputID/` | Accounts queued for modes requiring input XML |
| `bin/process/` | Claimed/in-progress files, not source assets |
| `outputID/` | Results, recovered failures and diagnostics |
| `bin/stats.json` | Local aggregate statistics |
| `bin/certs/` | Generated guest-proxy certificates and keys |

For a fresh installation only:

```powershell
Copy-Item bin\LinkURL.ini.example bin\LinkURL.ini
```

The app can create the link section during discovery. The settings example is
optional and has schedules disabled. Never replace an existing private config
with an example as part of an update. Use examples when preparing another machine,
not copies of active accounts or an enabled schedule.

## First run

1. Start MuMu, install the game and launch one emulator instance.
2. Double-click `RUN.bat`. It sets the working directory and prefers the local
   virtual environment. Alternatively run `.\.venv\Scripts\python.exe START.py`.
3. Confirm that the instance appears. The internal inventory service defaults to
   `http://127.0.0.1:8000/devices`; `[SETTINGS] server_port` can change the port.
4. If discovery fails, set `PathMumu` in the Link URL editor to the directory
   containing `MuMuManager.exe`, usually `nx_main`. Correct a stale/not-found path
   before retrying.
5. Check OCR and screen capture. Templates and click coordinates depend on the
   resolution used by each mode; arbitrary display scaling can break matching.
6. Review configuration, select one instance and one mode, then start a test run.
   Confirm completion and account outputs before increasing concurrency.

The GUI opens without application login and creates the top-level input/output
folders at startup. Some modes require queued XML files and others do not. Read
the selected method in `src/automation/bot.py` for its exact input/output contract.
The game still requires a working network connection and its own login flow.

## Schedules and stopping

The GUI starts its schedule loop after loading local preferences. Inspect enabled
schedules before reusing another machine's settings. Bot modes can tap, launch
apps, transfer files and request emulator restarts; opening the dashboard alone
does not validate those operations.

The manager can terminate a worker on Stop. Do not assume its final cleanup will
always run. Staged files therefore need recovery logic. Hiding the main window in
the tray keeps the application active; check the tray before starting a duplicate.

## Remaining network features

- Internal ADB inventory: loopback, normally port 8000.
- Guest proxy: controlled by `[SETTINGS] bypassguest`, default listener port 8899,
  reachable by emulator devices. Disable it in the config or set
  `$env:GUEST_PROXY_DISABLE = '1'` before startup when not needed.
- Discord notifications: use only the webhook in the private link configuration.
  Leave the example's disabled value to avoid sending notifications.
- The game connects to its own services. Help links and legacy web assets may
  access external sites.

Former application licensing, automatic XML uploads and vendor-version polling
have been removed. That does not make game automation an offline feature.

## Legacy tools and distribution

Prefer `START.py` for normal use. Both standalone legacy apps retain their bot
implementations and enter without application login. Run them from the project
root, and avoid running duplicate GUI/device-service owners on the same ports.

`code/BOTGEAR.py` additionally uses `torch`, `easyocr` and `pytesseract`, which are
not main-app requirements. Its account-free web panel listens on `127.0.0.1` and
must not be exposed as an internet service. It is separate from the internal ADB
inventory service.

Source execution is the documented distribution workflow. The old obfuscation
and executable build entrypoints are absent. A future packaging workflow needs
tests for Windows spawn, resource paths, native OCR libraries and the capture
subprocess, plus a documented list of external `bin/` assets.
