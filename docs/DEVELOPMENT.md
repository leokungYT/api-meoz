# Development guide

## Prepare a development checkout

Follow [setup](SETUP.md), install `requirements-dev.txt` and read
[architecture](ARCHITECTURE.md) before changing worker startup or shared state.
Use a dedicated emulator instance for device-facing changes. Preserve an account
backup before experimenting with a mode that replaces account preferences.

Search by the actual method identifier, not only its translated label:

```powershell
rg -n 'login_to_main' src
rg -n 'BOT_MENU|_MODE_NAMES' src/gui/theme.py
```

The UI label, stored mode value and Python method name are different concepts.
The stored value must resolve to a callable on the `adb` class.

## Add a bot mode

1. Find the closest existing mode in `src/automation/bot.py`. Identify its setup,
   input claim, retry behavior, reboot boundaries and completion handling.
2. Add a method with `(self, device_id, bot_num)`. Keep shared helpers in the same
   module; avoid introducing a second manager or device-discovery implementation.
3. Report progress through `set_stage()`/`report_action()`. For repeated work, follow
   existing run-switch and pending-reboot patterns and use the project sleep helper.
4. Return `READY_DONE` on normal completion. Preserve `BACKUP_FAILED` when account
   export cannot be confirmed; never convert it into a retry that overwrites data.
5. Register the method name in `BOT_MENU` and its Thai/English display names in
   `_MODE_NAMES` in `src/gui/theme.py`. Add translations for new UI text.
6. Add offline tests for decisions and failure paths, then run the mode on one
   emulator before testing concurrency and restart behavior.

This minimal example reads a device property and finishes; it belongs inside the
existing `adb` class and uses imports already present in that module:

```python
def inspect_device(self, device_id, bot_num):
    if not globals().get(f'sw_emu{bot_num}', False):
        return 'READY_DONE'
    set_stage('Inspect device')
    report_action('Read emulator model')
    client = AdbClient(host='127.0.0.1', port=5037)
    device = client.device(device_id)
    if device is None:
        raise RuntimeError('Selected emulator is not connected')
    model = device.shell('getprop ro.product.model').strip()
    print(f'[BOT {bot_num}] Emulator model: {model}')
    return 'READY_DONE'
```

Use `inspect_device` as the menu's stored mode value. This example is a one-shot
inspection, not a template for account replacement or a complete game loop.
Long-running modes additionally need the established retry/reboot/queue behavior.

## Add or repair an image template

1. Capture the relevant screen with the independent capture/crop tool.
2. Crop a stable visual feature; avoid timers, account names and changing counters.
3. Save it under the appropriate `bin/pic/` directory with a descriptive name.
4. Use the existing screenshot and `ImgSearchADB` paths, including their cache
   behavior. Do not reload templates or reconnect ADB on every GUI refresh.
5. Test the match on positive and negative screens at the expected resolution.
   A more permissive threshold can fix one screen while causing false taps elsewhere.
6. Include a sanitized fixture or a clear manual test procedure with the change.

When adjusting OCR, test both the target crop and the next recognition operation
on the same thread. A leftover digit whitelist can break hero-name recognition
even if the numeric scan itself passes. Verify native-capture failure and fallback
when modifying the screenshot path.

## Add a setting

Bot behavior belongs in `bin/config.ini`; personal paths and webhook/URL settings
belong in the private link file. Window preferences and schedules use
`_SimpleSettings` in `src/settings.py`.

- Add a documented default and use a safe fallback for older configurations.
- Validate values at the use site and define whether changes take effect live,
  on the next worker start, or after application restart.
- Update the visual/raw editor where applicable. Preserve unknown existing keys.
- Use cached INI reads for hot paths and existing merge/transaction helpers for
  writes. Avoid independent writer caches that overwrite each other's changes.
- Update examples without including real account data or machine-specific values.

## Add UI behavior

Work in `src/gui/main_window.py` and the theme/translation dictionaries. Preserve
the language toggle and existing geometry/theme persistence. Use the existing
background-work/result-handoff pattern for slow tasks. A callback that runs after
an exception handler must capture its message explicitly; Python clears the
exception variable when the handler exits:

```python
except Exception as exc:
    message = str(exc)
    self.root.after(0, lambda message=message: show_error(message))
```

Here `show_error` represents the feature's actual UI error handler; use the
existing handler rather than adding this pseudocode unchanged. New themed utility
windows should follow `launch_capture_tool()` and run in a separate process.

## Validate changes

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s code -p test_runtime_regressions.py -v
.\.venv\Scripts\python.exe -m pyflakes src\automation\bot.py
.\.venv\Scripts\python.exe code\gui_smoke_check.py
git diff --check
```

`gui_smoke_check.py` builds the real dashboard against temporary settings and
proxy files (the operator's saved preferences are untouched). It verifies that
every `BOT_MENU` entry still resolves to a callable mode value in both languages
and that the schedule tab roundtrips its stored mode, so run it after editing
`BOT_MENU`, `_MODE_NAMES`, `_CAT_NAMES` or the dashboard selectors.

Run Pyflakes on every changed Python file, not just the example above. The offline
suite covers behavior including queue ownership, clipboard locking, account backup,
capture recovery, worker outcomes, device-list refresh and statistics. Some tests
extract functions into a controlled namespace: when adding a genuine dependency,
update the test fixture rather than weakening its assertions.

Manual device checks should cover normal completion, cancellation, device loss,
restart and failed export where relevant. Use synthetic data for destructive/error
paths. Record the emulator version/resolution and distinguish tested behavior from
assumptions.

## Performance tools

```powershell
.\.venv\Scripts\python.exe code\benchmark_runtime.py
.\.venv\Scripts\python.exe code\check_live_capture.py --serial 127.0.0.1:16384
```

Replace the sample serial with one discovered locally. The benchmark compares
working files against `HEAD`; after committing it no longer represents the old
implementation automatically. The capture check needs an already connected MuMu
instance. Inspect `--help` before enabling extra checks. Do not present an isolated
image benchmark as whole-bot performance.

## Packaging and larger changes

There is no current executable build recipe. A new one should preserve
`freeze_support`, top-level import ordering and frozen/unfrozen resource paths,
and verify all native dependencies and the capture subprocess. Keep packaging
changes separate from mode behavior changes so reviewers can validate each.
