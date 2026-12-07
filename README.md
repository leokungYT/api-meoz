# BOTLINERANGER

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Windows GUI for controlling MuMu emulator instances. The application opens directly
to the dashboard without an application account, activation key, device binding,
or licensing server.

## Run

Use Python 3.11 on Windows with Tkinter enabled. Install the existing runtime
dependencies once:

```powershell
git clone https://github.com/Doodemai/BOTLOGIN_mumu-public.git
cd BOTLOGIN_mumu-public
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

For a new installation, copy `bin/LinkURL.ini.example` to `bin/LinkURL.ini`.
Do not overwrite an existing private configuration. The settings JSON example
is optional; preferences are saved locally by the application.

Double-click `RUN.bat`, or run `python START.py` from the project root. `RUN.bat`
selects `.venv\Scripts\python.exe` when a local virtual environment exists and
sets the working directory automatically.

Keep `bin/` next to `START.py`, including the bundled ADB executable, images and
OCR language data. Install MuMu, configure its path in the application, and start
the emulator instances you want to control. Input and output folders are created
at startup. Running a bot still requires the game and a working emulator.

## Local settings and network features

Window geometry, theme and schedules are stored locally in `bin/settings.json`.
The internal ADB device service, game guest proxy and user-configured Discord
notifications remain available. The former licensing service, automatic XML
upload service and vendor update checks have been removed.

Private settings, account files, session files and generated certificates are
excluded by `.gitignore`. Do not include local runtime folders when distributing
the project. This public repository starts from a clean source snapshot and does not include
the original private repository history.

## Legacy tools

`code/ScanRuby_TRICKET.py` opens its dashboard directly.
`code/BOTGEAR.py` opens its menu directly; its web control panel listens on
`127.0.0.1` and requires no application login. These older standalone tools retain
their bot modes. BOTGEAR uses additional legacy OCR dependencies (`torch`,
`easyocr`, and `pytesseract`); they are not required by the main application.

## Developer documentation

| Guide | Contents |
| --- | --- |
| [Setup and operation](docs/SETUP.md) | Fresh installation, dependencies, configuration and remaining network features |
| [Architecture](docs/ARCHITECTURE.md) | Module map, processes, worker lifecycle and important invariants |
| [Development guide](docs/DEVELOPMENT.md) | Add modes, templates, settings and UI features; validate changes |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Startup, OCR, ADB, crash loops and account recovery |
| [Contributing](CONTRIBUTING.md) | Branch workflow and pull-request checklist |

Install development tools and run the offline regression suite:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s code -p test_runtime_regressions.py -v
```

The suite uses temporary files and simulated device operations. Passing it does
not establish that a game screen or timing change works on a real emulator.
`requirements.txt` is an unpinned dependency list, not a reproducible lockfile.

The old executable/obfuscation build entrypoints have been removed. Running from
Python source is the documented workflow in this checkout.

## License and reuse

The project's original source code and documentation are free and open source
under the [MIT License](LICENSE). You may download, use, modify, fork, redistribute
and use them commercially, subject to the license. Keep the copyright and license
notice in copies or substantial portions of the software.

To develop your own version, fork this repository or download its source through
GitHub's **Code > Download ZIP** menu, then follow the setup and development guides
above. You do not need to contribute your changes back, but pull requests are
welcome. The software is provided without warranty.

Third-party libraries, bundled binaries, game images and other third-party assets
remain subject to their respective owners' rights and licenses. The project MIT
License does not relicense those materials or grant rights to game trademarks.
