# Architecture

## Process and service layout

```mermaid
flowchart TD
    Entry[START.py] --> Main[src/main.py: run_gui]
    Main --> GUI[Tkinter BotGUI]
    Main --> Inventory[Internal ADB inventory thread]
    Main --> Proxy[Guest proxy watchdog]
    GUI --> Manager[BotManager]
    Manager --> Worker[One spawned worker per selected device]
    Worker --> Modes[automation/bot.py: adb modes]
    Modes --> Device[MuMu instance through ADB]
    Worker --> Logs[Multiprocessing log queue]
    Worker --> Progress[Per-worker shared progress buffer]
    Logs --> GUI
    Progress --> Manager
    GUI --> Capture[Separate capture-tool process]
    Capture --> Inventory
```

`START.py` imports the application modules at top level, calls
`multiprocessing.freeze_support()` inside its main guard, then invokes `run_gui()`.
Startup creates data/log folders, installs GUI logging, creates the worker log
queue, starts the guest-proxy watchdog, initializes MuMu discovery and starts the
internal ADB service before constructing the Tk window.

`BotGUI` loads local preferences, builds the dashboard and starts refresh and
schedule loops directly. There is no application-authentication gate.

## Module map

| Module | Responsibility |
| --- | --- |
| `src/config.py` | Environment setup, shared paths, constants and compatibility imports |
| `src/settings.py` | Local GUI preferences, cached INI reads and statistics transactions |
| `src/logging_utils.py` | GUI/file logging and cross-process log transport |
| `src/mumu_discovery.py` | MuMu location, inventory access, readiness and reboot requests |
| `src/adb_server.py` | Loopback inventory service and utility launch helpers |
| `src/bot_manager.py` | Device status, process start/stop, monitoring and restart policy |
| `src/process_entry.py` | Worker setup, mode dispatch, result handling and crash diagnostics |
| `src/automation/bot.py` | Main `adb` class and game-mode implementations |
| `src/automation/tooladb.py` | Device actions and reusable ADB helpers |
| `src/automation/checkretry.py` | Retry/watchdog behavior used by modes |
| `src/automation/adb_state.py` | Window-focus cache and command-change detection |
| `src/runtime_status.py` | Latest-value progress reporting and action tracking |
| `src/file_queue.py` | Account claims, atomic moves, recovery and clipboard coordination |
| `src/nemu_capture.py` | MuMu native capture and fallback screenshot handling |
| `src/imaging.py` | Template loading, caching and image matching |
| `src/ocr.py` | Thread-local OCR engines and recognition helpers |
| `src/template_scan.py` | Hero/gear recognition and preference transfer |
| `src/notify.py` | Optional Discord notifications |
| `src/automation/guest_proxy.py` | Main-process guest-login proxy and device routing |
| `src/gui/main_window.py` | Dashboard, editors, schedules and UI actions |
| `src/gui/theme.py` | Theme values, translations, mode labels and menu entries |
| `src/gui/capture_tool.py` | Independent capture/crop UI |
| `src/gui/xml_sorter.py` | XML sorting utility |

The large mode file is intentionally kept together. The legacy applications in
`code/` are separate implementations, not modules imported by the main app.

## Worker lifecycle

1. `BotManager.start_bot(index, mode)` resolves a discovered instance and prevents
   duplicate/live worker reuse. It creates an 8192-byte shared progress buffer and
   spawns `run_bot_process(serial, index, mode, log_queue, status_buffer)`.
2. The worker configures reporting, limits native-library thread counts, redirects
   logs and installs native-crash diagnostics. `grouprun` controls startup batches.
3. It services a pending emulator reboot before dispatch and sets the run switch
   on the **bot module**: `setattr(_botmod, f'sw_emu{bot_num}', True)`.
4. It resolves the method with `getattr(adb(), mode)` and calls it with
   `(device_id, bot_num)`.
5. The return value determines monitoring behavior:

| Result | Worker behavior |
| --- | --- |
| `READY_DONE` | Successful terminal status and exit code 0 |
| `BACKUP_FAILED` | Preserve the account, record diagnostics and exit 0 to prevent automatic restart |
| Any other result, including `None` | Record abnormal completion and exit 1 |
| Unhandled exception | Record traceback and exit 1 |

The manager distinguishes deliberate completion/stopping from restartable worker
failure. A bare `return` in a mode is therefore not interchangeable with successful
completion. Preserve pending reboot requests until the reboot succeeds.

## Logs, progress and account data

Logs use a multiprocessing queue drained into the GUI. Progress uses a bounded
latest-value JSON payload in a per-worker buffer with a size/checksum header.
Readers reject incomplete/corrupt reads rather than waiting indefinitely on a
lock abandoned by a terminated writer. Use `set_stage()` and `report_action()`;
do not edit the binary buffer layout from a mode.

Account queues move input files into per-bot process storage. Use the queue's
atomic helpers rather than a list-then-copy sequence that lets two workers claim
the same file. Clipboard transfers also require the shared clipboard lock.
Export code validates staged XML before publishing the result and only then
performs remote temporary-file cleanup. A failed backup must preserve the account
instead of proceeding to generate a replacement.

## Invariants that are easy to break

### Windows spawn and imports

Spawned workers re-import the entrypoint. The manager singleton/monitor and notify
thread are intentionally initialized at module import. Moving their initialization
under `__main__` changes worker behavior. Conversely, starting the guest proxy at
module import would make every child compete for the same listener; it belongs
only to main GUI startup.

### Shared module state

Use qualified access for values reassigned after import:

```python
from src import logging_utils
logging_utils._log_queue = queue
```

Importing `_log_queue` by value and rebinding a local variable does not update the
owning module. The same rule applies to `config.IN_BOT_PROCESS` and bot run switches.
Keep the lazy manager import used inside bot helpers to avoid circular imports.

### GUI isolation and responsiveness

Tk callbacks belong on the GUI thread; workers should report results through the
existing handoff mechanisms. Keep expensive device/network operations out of
refresh callbacks. Import and initialize ttkbootstrap inside the capture-tool
child entrypoint, not in a module imported by the main Tk process: it can change
Windows/Tk theming globally even before a themed window is created.

### Paths and device ownership

Reuse `BASE_DIR` and configured paths. A file under `src/` or `code/` is one level
below the project root; a single `dirname(__file__)` points at the wrong `bin/`.
Run the entrypoint from the root because some operations also use relative paths.
Do not reset the shared ADB server or run `adb root` from a utility; these can
disconnect other workers. Device discovery should use the internal service.

### Capture and OCR state

Native capture failures must not disable unrelated instances. Preserve fallback
and retry behavior. OCR engines are thread-local; numeric/UID operations change
engine settings, so reset whitelist/page-segmentation settings before general
recognition. Respect cached image ownership when modifying an array.

## Guest proxy boundary

The GUI owns one proxy/watchdog. `bypassguest` enables it; workers do not import or
configure it. Its selective routing handles the country check while forwarding
pinned game connections transparently. Per-device setup and routing must not be
repeated indiscriminately in bot loops. Use its existing configuration and logging
when diagnosing it instead of introducing another proxy owner.
