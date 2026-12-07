"""Compare isolated image/OCR work against HEAD without starting the app or ADB.

Run: python code/benchmark_runtime.py
"""
import argparse
import ctypes
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from unittest import mock

from test_runtime_regressions import ROOT, load_source, override_modules


def load_version(relative, dependencies, baseline):
    if not baseline:
        return load_source(relative, dependencies)
    source = subprocess.check_output(['git', 'show', 'HEAD:' + relative], cwd=ROOT).decode('utf-8')
    module = types.ModuleType('_baseline_' + Path(relative).stem)
    module.__file__ = str(ROOT / relative)
    with override_modules(dependencies):
        exec(compile(source, module.__file__, 'exec'), module.__dict__)
    return module


def memory_peak_mb():
    if sys.platform != 'win32':
        return None
    class Counters(ctypes.Structure):
        _fields_ = [('cb', ctypes.c_ulong), ('PageFaultCount', ctypes.c_ulong)] + [
            (name, ctypes.c_size_t) for name in (
                'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage', 'QuotaNonPagedPoolUsage',
                'PagefileUsage', 'PeakPagefileUsage')]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    get_process = ctypes.windll.kernel32.GetCurrentProcess
    get_process.restype = ctypes.c_void_p
    get_memory = ctypes.windll.psapi.GetProcessMemoryInfo
    get_memory.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_ulong]
    if not get_memory(get_process(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return round(counters.PeakWorkingSetSize / (1024 * 1024), 2)


def run_ocr(baseline):
    import cv2
    import numpy as np
    import tesserocr
    cv2.setNumThreads(1)
    config = types.SimpleNamespace(TESSDATA_PATH=str(ROOT / 'bin/tessdata'), tesserocr=tesserocr)
    module = load_version('src/ocr.py', {'src.config': config}, baseline)
    crops = []
    for label, value in [('synthetic_12345', '12345'), ('synthetic_987', '987')]:
        crop = np.full((45, 180, 3), 255, dtype=np.uint8)
        cv2.putText(crop, value, (7, 33), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2, cv2.LINE_AA)
        crops.append((label, crop))
    for name in ('crop_ruby.png', 'crop_tricket.png'):
        path = ROOT / 'code/test_ocr_out' / name
        if path.exists():
            crop = cv2.imread(str(path))
            if crop is not None:
                crops.append((name, crop))
    wall_samples, cpu_samples, predictions = [], [], []
    engine_count = 0
    original_engine = tesserocr.PyTessBaseAPI
    def counted_engine(*args, **kwargs):
        nonlocal engine_count
        engine_count += 1
        return original_engine(*args, **kwargs)
    with mock.patch.object(tesserocr, 'PyTessBaseAPI', side_effect=counted_engine):
        for _ in range(3):
            start, cpu_start = time.perf_counter(), time.process_time()
            predictions.append({name: module._ocr_number_from_crop(crop) for name, crop in crops})
            wall_samples.append(time.perf_counter() - start)
            cpu_samples.append(time.process_time() - cpu_start)
    return {'wall_median_s': round(statistics.median(wall_samples), 4),
            'cpu_median_s': round(statistics.median(cpu_samples), 4),
            'engines_created': engine_count, 'peak_working_set_mb': memory_peak_mb(),
            'predictions': predictions}


def run_images(baseline):
    import cv2
    import numpy as np
    cv2.setNumThreads(1)
    config = types.SimpleNamespace(_GC_EVERY_N=100, SHOWLOG_ACTION=False)
    imaging = load_version('src/imaging.py', {'src.config': config}, baseline)
    tool = load_version('src/automation/tooladb.py', {
        'src.config': config, 'src.imaging': imaging,
        'src.nemu_capture': types.SimpleNamespace(get_screenshot=lambda dv: None, _get_nemu=lambda idx: None,
                                                   _get_screencap_lock=lambda idx: threading.Lock()),
        'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: None),
    }, baseline)
    helper = tool.tooladb(types.SimpleNamespace(serial='synthetic'))
    frame = np.random.default_rng(40).integers(0, 255, (540, 960, 3), dtype=np.uint8)
    wall_samples, cpu_samples = [], []
    with tempfile.TemporaryDirectory(prefix='bot-benchmark-') as directory:
        paths = []
        for idx in range(12):
            path = str(Path(directory) / f'template{idx}.png')
            x = idx * 50
            cv2.imwrite(path, frame[150:180, x:x+35])
            paths.append(path)
        for _ in range(3):
            start, cpu_start = time.perf_counter(), time.process_time()
            for _ in range(10):
                helper.img = frame
                for idx, path in enumerate(paths):
                    assert helper.found(path)
                    assert helper.pos(path) == (idx * 50 + 17, 165)
            wall_samples.append(time.perf_counter() - start)
            cpu_samples.append(time.process_time() - cpu_start)
    return {'wall_median_s': round(statistics.median(wall_samples), 4),
            'cpu_median_s': round(statistics.median(cpu_samples), 4),
            'peak_working_set_mb': memory_peak_mb(), 'positions_verified': 360}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', choices=('ocr', 'images'))
    parser.add_argument('--baseline', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.worker:
        result = run_ocr(args.baseline) if args.worker == 'ocr' else run_images(args.baseline)
        print(json.dumps(result))
        return
    report = {'baseline_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()}
    for task in ('ocr', 'images'):
        report[task] = {}
        for version in ('baseline', 'updated'):
            command = [sys.executable, str(Path(__file__).resolve()), '--worker', task]
            if version == 'baseline':
                command.append('--baseline')
            output = subprocess.check_output(command, cwd=ROOT, timeout=120).decode('utf-8')
            report[task][version] = json.loads(output.strip().splitlines()[-1])
    encoded = json.dumps(report, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + '\n', encoding='utf-8')
    print(encoded)


if __name__ == '__main__':
    main()
