"""Read-only capture smoke check for an already connected MuMu instance.

No taps, app launches, emulator reboots, account exports, or screenshots on disk.
Run: python code/check_live_capture.py --serial 127.0.0.1:16384 --check-reconnect
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--check-reconnect', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()

    # Import the capture layer only. START/run_gui would also start services.
    from src.nemu_capture import (
        get_screenshot, _get_nemu, _get_screencap_lock, _invalidate_nemu,
        _NEMU_RETRY_INTERVAL,
    )
    from src.mumu_discovery import _serial_to_vmindex
    from ppadb.client import Client
    import cv2
    cv2.setNumThreads(1)
    device = Client(host='127.0.0.1', port=5037).device(args.serial)
    if device is None:
        raise RuntimeError('Requested device is not connected')
    vm_index = _serial_to_vmindex(args.serial)
    if vm_index is None:
        raise RuntimeError('Requested serial does not map to a MuMu IPC index')
    capture = _get_nemu(vm_index)
    report = {'timestamp_utc': datetime.now(timezone.utc).isoformat(), 'serial': args.serial,
              'ipc_available': capture is not None, 'frames_requested': 20}
    times = []
    for _ in range(report['frames_requested']):
        started = time.perf_counter()
        frame = get_screenshot(device)
        times.append(time.perf_counter() - started)
        if frame is None or frame.size == 0:
            raise RuntimeError('Capture returned no image')
        report['frame_shape'] = list(frame.shape)
        time.sleep(0.1)
    report['frames_valid'] = len(times)
    report['capture_median_ms'] = round(statistics.median(times) * 1000, 2)
    report['capture_max_ms'] = round(max(times) * 1000, 2)
    if args.check_reconnect and capture is not None:
        # Close only this Python process's capture handle. The emulator keeps running.
        with _get_screencap_lock(vm_index):
            _invalidate_nemu(vm_index, capture)
        frame = get_screenshot(device)
        report['adb_fallback_valid'] = frame is not None and frame.size > 0
        time.sleep(_NEMU_RETRY_INTERVAL + 0.1)
        replacement = _get_nemu(vm_index)
        report['ipc_reconnected'] = replacement is not None and replacement is not capture
        frame = get_screenshot(device)
        report['reconnected_capture_valid'] = frame is not None and frame.size > 0
        if not all(report[key] for key in ('adb_fallback_valid', 'ipc_reconnected', 'reconnected_capture_valid')):
            raise RuntimeError('Capture fallback/reconnection check failed')
        capture = replacement
    if capture is not None:
        with _get_screencap_lock(vm_index):
            capture.close()
    encoded = json.dumps(report, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + '\n', encoding='utf-8')
    print(encoded)


if __name__ == '__main__':
    main()
