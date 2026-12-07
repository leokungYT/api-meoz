# Troubleshooting

## Startup fails or the window closes immediately

Run from a terminal in the repository root so the error remains visible:

```powershell
.\.venv\Scripts\python.exe START.py
```

Check the first traceback. Confirm the same interpreter installed dependencies,
that Tkinter opens and that `bin/` is present. `RUN.bat` prefers `.venv` when it
exists, so installing packages into a different global Python will not repair
that environment. Do not use an old build command absent from this checkout.

## No emulator appears

Confirm MuMu is running and `PathMumu` points to the directory containing
`MuMuManager.exe`. Inspect the configured internal service without restarting ADB:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/devices
```

Use the configured `server_port` if different. A connection failure suggests that
the service did not start or another application owns the port. Check startup
logs and close duplicate app instances. Do not run `adb kill-server` or `adb root`
as a routine refresh: these disrupt other active workers.

## Bot starts and immediately restarts

Read these files before changing retry timing:

| Evidence | What it helps identify |
| --- | --- |
| `outputID/error/bot_crash.log` | Python traceback, unknown mode, abnormal return or backup failure |
| `outputID/error/faulthandler_bot<N>.log` | Native crash inside capture/OCR/image libraries |
| Monitor log and exit code | Normal finish versus restartable failure |

Check that the menu value exactly names a method on `adb`, that the bot-module
run switch is set in `process_entry.py`, and that the mode returns `READY_DONE`
when it finishes. A bare return produces `None`, which is an abnormal outcome.
Check pending reboot handling when a mode fails before its normal loop begins.

## Account backup fails or queue files appear stuck

`BACKUP_FAILED` deliberately stops without automatic restart to preserve the
current emulator account. Do not repeatedly regenerate, clear game data, or
delete the staged file to make the UI look idle. Inspect the traceback and staged
XML, recover/validate the account backup, then decide whether to restart.

Stop the relevant worker before investigating its `bin/process/` files. Use the
existing recovery action instead of moving a live worker's input manually. Inspect
`outputID/login_fail/` for recovered files. Do not overwrite a same-named completed
output; the queue helpers preserve distinct results.

## OCR import or recognition failure

Distinguish an import/native-DLL error from a model/path problem. Verify
`import tesserocr` with the app's interpreter, then verify
`bin/tessdata/eng.traineddata` and run the GUI OCR check. Confirm crop coordinates,
resolution and text content if the engine starts but recognition is wrong.

For regressions following a numeric scan, inspect whitelist and page segmentation
resetting in `get_ocr_api()`. Do not share one mutable OCR engine across threads.

## Black screenshots, stale images or false template matches

Try the capture tool on the affected instance and compare with another instance.
Check native DLL compatibility and fallback behavior in `src/nemu_capture.py`.
Use the read-only capture check from the development guide with a discovered serial.
Inspect template resolution and thresholds before adding retries or random delays.

## Guest button is missing

Verify `[SETTINGS] bypassguest`, the `GUEST_PROXY_DISABLE` override and whether the
main GUI owns the guest-proxy listener. Device setup also depends on the emulator
environment. For additional diagnostics, set `$env:GUEST_PROXY_DEBUG = '1'` before
startup and inspect `outputID/error/guest_proxy.log`.

Do not import/start the guest proxy from each bot process or force all game TLS
traffic through interception. Preserve the selective forwarding behavior already
implemented. Restarting shared ADB while workers run is not a proxy repair.

## GUI theme changes unexpectedly or refresh becomes slow

Check for a new top-level ttkbootstrap import. It must remain inside the capture
child process. Check for device scans, OCR or network requests added to GUI refresh
callbacks. Keep cached device state and progress updates separate from expensive
operations, and avoid rebuilding unchanged device rows.

## Information to include in an issue

Include Python and MuMu versions, operating system, mode identifier, resolution,
one-instance versus multi-instance behavior, reproduction steps and a sanitized
traceback. Remove webhook URLs, account XML, private paths and screenshots showing
account details. State whether the problem occurs on a fresh checkout and which
checks passed. Never attach an entire runtime directory as a diagnostic bundle.
