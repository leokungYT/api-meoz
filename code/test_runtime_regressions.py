"""Offline regression checks. Never import START, connect ADB, or use account files.

Run from the project root: python -m unittest discover -s code -p test_runtime_regressions.py -v
"""
import ast
from contextlib import contextmanager
import importlib.util
import multiprocessing as mp
import os
import re
import random
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import traceback
import unittest
from unittest import mock

# Keep shared C-extension dependencies loaded outside temporary module overrides.
for _dependency in ('json', 'requests'):
    importlib.import_module(_dependency)

ROOT = Path(__file__).resolve().parents[1]
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, str(ROOT))
for _name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ[_name] = '1'


def load_source(relative, dependencies):
    name = '_offline_' + Path(relative).stem
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    # Python 3.12+ dataclasses look the class up through sys.modules[cls.__module__];
    # a module executed without registration makes @dataclass raise AttributeError.
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        with override_modules(dependencies):
            spec.loader.exec_module(module)
    finally:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
    return module


@contextmanager
def override_modules(dependencies):
    # Restore only our substitutes. Removing newly imported numpy/OpenCV modules
    # would attempt to initialize native extensions twice on the next test.
    previous = {name: sys.modules.get(name) for name in dependencies}
    sys.modules.update(dependencies)
    try:
        yield
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def load_settings(directory):
    config = types.ModuleType('src.config')
    for name in ('SETTINGS_PATH', 'CONFIG_PATH', 'LINKURL_PATH', 'STATS_PATH', 'VERSION_FILE_PATH'):
        setattr(config, name, str(Path(directory) / (name + '.json')))
    config.VERSION_URL = 'https://unused.invalid'
    return load_source('src/settings.py', {'src.config': config})


def increment_in_process(directory, gate, count):
    settings = load_settings(directory)
    if not gate.wait(10):
        raise RuntimeError('Worker start gate timed out')
    for _ in range(count):
        if not settings._increment_stats_json('heroes', 'test_hero'):
            raise RuntimeError('Statistics increment failed')


def load_file_queue(directory):
    root = Path(directory)
    config = types.SimpleNamespace(QUEUE_ROOT=str(root / 'processing'), QUEUE_DIR=str(root / 'queue'),
                                   INPUT_DIR=str(root / 'input'), OUTPUT_DIR=str(root / 'output'))
    return load_source('src/file_queue.py', {'src.config': config, 'src.settings': load_settings(directory)})


def claim_in_process(directory, bot_num, gate, results):
    module = load_file_queue(directory)
    if not gate.wait(10):
        raise RuntimeError('Claim start gate timed out')
    claimed = []
    for _ in range(500):
        path = module.get_next_input_file(bot_num, spin_sleep=0)
        if path is None:
            break
        if path != module.WAIT_TOKEN:
            claimed.append(Path(path).name)
    results.put(claimed)


def simulate_clipboard_in_process(directory, worker, gate, results):
    module = load_file_queue(directory)
    # Model one shared clipboard without touching the user's real clipboard.
    clipboard = Path(directory) / 'simulated_clipboard.txt'
    if not gate.wait(10):
        raise RuntimeError('Clipboard start gate timed out')
    mismatches = 0
    for iteration in range(12):
        with module.clipboard_lock:
            expected = f'worker{worker}-item{iteration}'
            clipboard.write_text(expected, encoding='utf-8')
            time.sleep(0.003)
            if clipboard.read_text(encoding='utf-8') != expected:
                mismatches += 1
    results.put(mismatches)


def hold_clipboard_in_process(directory, ready):
    module = load_file_queue(directory)
    with module.clipboard_lock:
        ready.set()
        # This worker is intentionally terminated; avoid abandoning a shared
        # Event condition lock that the parent would later need to acquire.
        time.sleep(15)


class FakeProcess:
    def __init__(self, alive=False, exitcode=1, **kwargs):
        self.alive = alive
        self.exitcode = exitcode
        self.closed = False
        self.started = False
        self.kwargs = kwargs

    def is_alive(self):
        if self.closed:
            raise ValueError('Process is closed')
        return self.alive

    def start(self):
        self.started = True
        self.alive = True
        self.exitcode = None

    def terminate(self):
        self.alive = False
        self.exitcode = -15

    def join(self, timeout=None):
        pass

    def close(self):
        assert not self.alive
        self.closed = True


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-manager-test-')
        self.addCleanup(self.tmp.cleanup)
        config = types.SimpleNamespace(HISTORY_LOG_PATH=str(Path(self.tmp.name) / 'history'),
                                       INTERNAL_SERVER_URL='https://unused.invalid')
        dependencies = {'src.config': config,
                        'src.logging_utils': types.SimpleNamespace(_log_queue=None),
                        'src.process_entry': types.SimpleNamespace(run_bot_process=lambda: None)}
        with mock.patch('threading.Thread.start'):
            self.module = load_source('src/bot_manager.py', dependencies)
        self.manager = self.module.BotManager()
        self.manager.log = mock.Mock()
        self.manager._last_scan = time.monotonic()
        self.manager.active_devices = {1: 'test-device'}
        self.manager._bot_serials = {1: 'test-device'}
        self.manager.bot_procs = {1: FakeProcess()}
        self.manager.bot_status = {1: 1}
        self.manager.bot_modes = {1: 'test_mode'}
        self.manager.bot_start_times = {1: 0}

    def test_gui_poll_preserves_restart_and_all_crashes_restart_together(self):
        for idx in range(2, 9):
            self.manager.active_devices[idx] = f'test-{idx}'
            self.manager._bot_serials[idx] = f'test-{idx}'
            self.manager.bot_procs[idx] = FakeProcess()
            self.manager.bot_status[idx] = 1
            self.manager.bot_modes[idx] = 'test_mode'
        self.assertEqual(self.manager.get_status_json()[0]['status'], 0)
        self.assertEqual(self.manager.bot_status[1], 1)
        self.assertEqual(self.manager.bot_modes[1], 'test_mode')
        self.manager._monitor_once()
        self.assertEqual(len(self.manager._restart_at), 8)
        self.manager.get_status_json()
        self.manager._restart_at = {idx: 0 for idx in range(1, 9)}
        with mock.patch.object(self.module.mp, 'Process', side_effect=lambda **kw: FakeProcess(**kw)):
            self.manager._monitor_once()
        self.assertTrue(all(proc.started for proc in self.manager.bot_procs.values()))

    def test_stop_cancels_pending_restart_and_releases_handle(self):
        old = self.manager.bot_procs[1]
        self.manager._monitor_once()
        self.manager.stop_bot(1)
        self.manager._monitor_once()
        self.assertEqual(self.manager.bot_status[1], 0)
        self.assertNotIn(1, self.manager.bot_procs)
        self.assertTrue(old.closed)

    def test_successful_worker_is_not_restarted(self):
        self.manager.bot_procs[1].exitcode = 0
        self.manager._monitor_once()
        self.assertEqual(self.manager.bot_status[1], 0)
        self.assertNotIn(1, self.manager.bot_start_times)

    def test_restart_failure_is_retried_without_killing_monitor(self):
        self.manager._restart_at[1] = 0
        failed = FakeProcess()
        failed.start = mock.Mock(side_effect=OSError('synthetic spawn failure'))
        with mock.patch.object(self.module.mp, 'Process', return_value=failed):
            self.manager._monitor_once()
        self.assertIn(1, self.manager.bot_procs)
        self.manager._restart_at[1] = 0
        replacement = FakeProcess()
        with mock.patch.object(self.module.mp, 'Process', return_value=replacement):
            self.manager._monitor_once()
        self.assertTrue(replacement.started)

    def test_disconnected_worker_stays_visible_and_index_is_not_retargeted(self):
        self.manager.active_devices = {1: 'different-device'}
        self.manager._restart_at[1] = 0
        self.manager._monitor_once()
        self.assertFalse(self.manager.bot_procs[1].started)
        self.manager.active_devices = {}
        self.assertEqual(self.manager.get_status_json()[0]['serial'], 'test-device')

    def test_slow_http_never_blocks_status_reads_or_starts_duplicate_scans(self):
        entered, release = threading.Event(), threading.Event()
        def slow_get(*args, **kwargs):
            entered.set()
            release.wait(5)
            return types.SimpleNamespace(status_code=503)
        self.manager._last_scan = float('-inf')
        with mock.patch.object(self.module.requests, 'get', side_effect=slow_get) as request:
            try:
                start = time.perf_counter()
                self.manager.get_status_json()
                self.assertLess(time.perf_counter() - start, 0.25)
                self.assertTrue(entered.wait(2))
                for _ in range(10):
                    self.manager.get_status_json()
                self.assertEqual(request.call_count, 1)
            finally:
                release.set()
                deadline = time.monotonic() + 3
                while self.manager._scan_running and time.monotonic() < deadline:
                    time.sleep(0.01)
        self.assertEqual(self.manager.active_devices, {1: 'test-device'})


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-stats-test-')
        self.addCleanup(self.tmp.cleanup)
        self.settings = load_settings(self.tmp.name)

    def test_spawned_writers_preserve_every_increment_and_readers_see_valid_json(self):
        self.settings.write_stats({'heroes': {}, 'gears': {}})
        ctx = mp.get_context('spawn')
        gate = ctx.Event()
        processes = [ctx.Process(target=increment_in_process, args=(self.tmp.name, gate, 40))
                     for _ in range(4)]
        try:
            for process in processes:
                process.start()
            gate.set()
            deadline = time.monotonic() + 30
            while any(process.is_alive() for process in processes) and time.monotonic() < deadline:
                self.settings.read_stats()
                time.sleep(0.005)
            for process in processes:
                process.join(timeout=1)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(self.settings.read_stats()['heroes']['test_hero'], 160)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=2)
                process.close()

    def test_malformed_stats_are_preserved(self):
        path = Path(self.settings.STATS_PATH)
        path.write_text('{broken', encoding='utf-8')
        self.assertFalse(self.settings._increment_stats_json('heroes', 'test'))
        self.assertEqual(path.read_text(encoding='utf-8'), '{broken')

    def test_missing_optional_config_does_not_freeze_required_config_cache(self):
        path = Path(self.settings.CONFIG_PATH)
        path.write_text('[SETTINGS]\nvalue=1\n', encoding='utf-8')
        self.assertEqual(self.settings._read_config_cached().getint('SETTINGS', 'value'), 1)
        path.write_text('[SETTINGS]\nvalue=2\n', encoding='utf-8')
        os.utime(path, ns=(time.time_ns(), time.time_ns() + 10000000))
        self.assertEqual(self.settings._read_config_cached().getint('SETTINGS', 'value'), 2)


class ImagingTests(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np
        self.cv2, self.np = cv2, np
        cv2.setNumThreads(1)
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-image-test-')
        self.addCleanup(self.tmp.cleanup)
        self.imaging = load_source('src/imaging.py', {'src.config': types.SimpleNamespace(_GC_EVERY_N=100)})
        self.tool = load_source('src/automation/tooladb.py', {
            'src.config': types.SimpleNamespace(SHOWLOG_ACTION=False),
            'src.imaging': self.imaging,
            'src.nemu_capture': types.SimpleNamespace(get_screenshot=lambda dv: None, _get_nemu=lambda idx: None,
                                                       _get_screencap_lock=lambda idx: threading.Lock()),
            'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: None),
        })
        self.template = np.random.default_rng(42).integers(0, 255, (18, 21, 3), dtype=np.uint8)
        self.path = str(Path(self.tmp.name) / 'template.png')
        self.cv2.imwrite(self.path, self.template)
        self.frame = np.zeros((120, 160, 3), dtype=np.uint8)
        self.frame[30:48, 50:71] = self.template

    def test_matches_reused_only_within_one_frame_and_same_threshold(self):
        helper = self.tool.tooladb(types.SimpleNamespace(serial='test', shell=mock.Mock()))
        helper.img = self.frame
        with mock.patch.object(self.tool, 'ImgSearchADB', wraps=self.imaging.ImgSearchADB) as search:
            self.assertTrue(helper.found(self.path))
            self.assertEqual(helper.pos(self.path), (60, 39))
            helper.click(self.path, sleep=0, refresh=False)
            self.assertEqual(search.call_count, 1)
            helper.found(self.path, threshold=0.9)
            self.assertEqual(search.call_count, 2)
            helper.img = self.np.zeros_like(self.frame)
            self.assertFalse(helper.found(self.path))
            self.assertEqual(search.call_count, 3)
            helper.img = None
            self.assertFalse(helper.found(self.path))

    def test_color_and_gray_cache_entries_do_not_collide(self):
        self.assertTrue(self.imaging.ImgSearchADB(self.frame, self.path))
        self.assertTrue(self.imaging.is_black_screen_fullmatch(self.template, self.path))
        self.assertEqual(self.imaging._get_template(self.path)[0].ndim, 2)
        self.assertEqual(self.imaging._get_template(self.path, self.cv2.IMREAD_COLOR)[0].ndim, 3)

    def test_template_cache_enforces_byte_budget(self):
        self.imaging._TEMPLATE_CACHE_BYTES = 100
        for i in range(10):
            template = self.np.zeros((8, 8), dtype=self.np.uint8)
            self.imaging._template_cache_set(i, (template, 8, 8))
        self.assertLessEqual(sum(v[0].nbytes for v in self.imaging._template_cache.values()), 100)


class CallbackTests(unittest.TestCase):
    def test_error_callback_retains_exception_message(self):
        tree = ast.parse((ROOT / 'src/gui/main_window.py').read_text(encoding='utf-8'))
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == '_run_clear_process')
        namespace = {'clear_all_stuck_files': mock.Mock(side_effect=OSError('synthetic error'))}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<callback-test>', 'exec'), namespace)
        callbacks = []
        popup = mock.Mock()
        gui = types.SimpleNamespace(root=types.SimpleNamespace(after=lambda delay, fn: callbacks.append(fn)),
                                    _show_clear_popup=popup)
        with mock.patch('threading.Thread', side_effect=lambda target, **kw: types.SimpleNamespace(start=target)):
            namespace['_run_clear_process'](gui)
        callbacks[0]()
        popup.assert_called_once_with(-1, 'synthetic error')


class WorkerEntryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-entry-test-')
        self.addCleanup(self.tmp.cleanup)
        tree = ast.parse((ROOT / 'src/process_entry.py').read_text(encoding='utf-8'))
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'run_bot_process')
        self.pending = False
        self.events = []
        def reboot(device):
            self.events.append('reboot')
            self.pending = False
            return True
        self.mode = mock.Mock(return_value='READY_DONE')
        self.botmod = types.SimpleNamespace()
        self.config = types.SimpleNamespace(ERROR_DIR=self.tmp.name,
                                           CONFIG_PATH=str(Path(self.tmp.name) / 'missing.ini'))
        self.namespace = dict(os=os, sys=sys, time=time, random=random, traceback=traceback,
                              configure_status=mock.Mock(), report_action=mock.Mock(),
                              finish_status=mock.Mock(),
                              faulthandler=mock.Mock(), config=self.config, _botmod=self.botmod,
                              _is_reboot_pending=lambda device: self.pending,
                              _execute_pending_reboot=reboot, _crash_report=mock.Mock(),
                              adb=lambda: types.SimpleNamespace(test_mode=self.mode),
                              Fore=types.SimpleNamespace(GREEN='', YELLOW=''),
                              Style=types.SimpleNamespace(RESET_ALL=''))
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<worker-entry-test>', 'exec'), self.namespace)

    def run_worker(self):
        cv2_stub = types.SimpleNamespace(setNumThreads=lambda n: None,
                                         ocl=types.SimpleNamespace(setUseOpenCL=lambda flag: None))
        with mock.patch.dict(sys.modules, {'cv2': cv2_stub}), self.assertRaises(SystemExit) as result:
            self.namespace['run_bot_process']('test-device', 1, 'test_mode')
        self.assertFalse(self.botmod.sw_emu1)
        return result.exception.code

    def test_pending_reboot_is_executed_before_mode_and_not_discarded(self):
        self.pending = True
        self.mode.side_effect = lambda *args: self.events.append('mode') or 'READY_DONE'
        self.assertEqual(self.run_worker(), 0)
        self.assertEqual(self.events, ['reboot', 'mode'])

    def test_reboot_arriving_during_mode_is_handled_before_exit(self):
        def mode(*args):
            self.pending = True
            return 'READY_DONE'
        self.mode.side_effect = mode
        self.assertEqual(self.run_worker(), 0)
        self.assertEqual(self.events, ['reboot'])

    def test_failed_reboot_does_not_run_mode(self):
        self.pending = True
        self.namespace['_execute_pending_reboot'] = lambda device: False
        self.assertEqual(self.run_worker(), 1)
        self.mode.assert_not_called()
        self.namespace['_crash_report'].assert_called_once()

    def test_abnormal_return_and_exception_remain_restartable(self):
        self.mode.return_value = None
        self.assertEqual(self.run_worker(), 1)
        self.mode.side_effect = RuntimeError('synthetic crash')
        self.assertEqual(self.run_worker(), 1)
        self.assertEqual(self.namespace['_crash_report'].call_count, 2)

    def test_backup_failure_stops_without_restarting_or_rebooting_the_account(self):
        def mode(*args):
            self.pending = True
            return 'BACKUP_FAILED'
        self.mode.side_effect = mode
        self.assertEqual(self.run_worker(), 0)
        self.assertEqual(self.events, [])
        self.assertTrue(self.pending)
        self.namespace['_crash_report'].assert_called_once()


class AccountBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-backup-test-')
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / 'output'
        self.queue = load_file_queue(self.tmp.name)
        self.xml = '<map><string name="test">synthetic</string></map>'
        def command(args, **kwargs):
            if args[3] == 'pull':
                Path(args[-1]).write_text(self.xml, encoding='utf-8')
            return types.SimpleNamespace(returncode=0)
        self.run = mock.Mock(side_effect=command)
        self.sleep = mock.Mock()
        parsed = ast.parse((ROOT / 'src/automation/bot.py').read_text(encoding='utf-8'))
        node = next(n for n in ast.walk(parsed) if isinstance(n, ast.FunctionDef)
                    and n.name == '_export_generated_account')
        self.namespace = {
            'report_action': mock.Mock(),
            'bot_sleep': self.sleep,
            'os': os, 're': re, 'BASE_DIR': self.tmp.name, '_no_window': lambda: None,
            '_atomic_move': self.queue._atomic_move, 'time': types.SimpleNamespace(sleep=self.sleep),
            'subprocess': types.SimpleNamespace(run=self.run, DEVNULL=subprocess.DEVNULL,
                                                SubprocessError=subprocess.SubprocessError),
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<backup-test>', 'exec'), self.namespace)

    def export(self, label='test-account', hero=''):
        return self.namespace['_export_generated_account'](
            None, 'synthetic-device', 1, str(self.output), label, hero)

    def test_valid_export_is_published_before_remote_cleanup_without_fixed_delays(self):
        path = self.export()
        self.assertEqual(Path(path).read_text(encoding='utf-8'), self.xml)
        self.assertEqual(Path(path).name, 'test-account_JEABDOOKDUI.xml')
        calls = self.run.call_args_list
        self.assertEqual([call.args[0][3] for call in calls], ['shell', 'pull', 'shell'])
        self.assertTrue(calls[-1].args[0][-1].startswith("'rm "))
        self.assertTrue(all(call.kwargs['check'] for call in calls))
        self.assertTrue(all(call.kwargs['timeout'] > 0 for call in calls))
        self.sleep.assert_not_called()
        self.assertFalse(list(self.output.glob('*.part')))

    def test_failed_pull_preserves_remote_account_and_never_publishes(self):
        def command(args, **kwargs):
            if args[3] == 'pull':
                raise subprocess.CalledProcessError(1, 'synthetic pull')
            return types.SimpleNamespace(returncode=0)
        self.run.side_effect = command
        self.assertIsNone(self.export())
        self.assertEqual(sum(call.args[0][3] == 'pull' for call in self.run.call_args_list), 3)
        self.assertFalse(any(call.args[0][-1].startswith("'rm ") for call in self.run.call_args_list))
        self.assertFalse(list(self.output.glob('*.xml')))

    def test_malformed_xml_remains_staged_instead_of_becoming_a_finished_backup(self):
        self.xml = '<map><string'
        self.assertIsNone(self.export())
        self.assertFalse(list(self.output.glob('*.xml')))
        staged = list(self.output.glob('*.part'))
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0].read_text(), self.xml)

    def test_existing_account_filename_is_preserved(self):
        first = self.export()
        second = self.export()
        self.assertNotEqual(first, second)
        self.assertEqual(Path(first).read_text(), self.xml)
        self.assertEqual(Path(second).read_text(), self.xml)

    def test_missing_or_pathlike_clipboard_names_stay_unique_and_in_output_directory(self):
        paths = [self.export(None), self.export(None), self.export('../../outside\\item:bad*')]
        self.assertEqual(len(set(paths)), 3)
        self.assertTrue(all(Path(path).parent == self.output for path in paths))
        self.assertTrue(all(not Path(path).name.startswith('None') for path in paths))

    def test_cleanup_timeout_does_not_discard_a_successful_backup(self):
        original_command = self.run.side_effect
        def command(args, **kwargs):
            if args[-1].startswith("'rm "):
                raise subprocess.TimeoutExpired('synthetic cleanup', 10)
            return original_command(args, **kwargs)
        self.run.side_effect = command
        self.assertTrue(Path(self.export()).is_file())


class OcrTests(unittest.TestCase):
    def test_engine_is_thread_local_and_resets_uid_settings(self):
        engines = []
        def create_engine(**kwargs):
            api = mock.Mock()
            engines.append(api)
            return api
        tess = types.SimpleNamespace(PyTessBaseAPI=create_engine, PSM=types.SimpleNamespace(AUTO=3))
        module = load_source('src/ocr.py', {'src.config': types.SimpleNamespace(TESSDATA_PATH='unused', tesserocr=tess)})
        first = module.get_ocr_api()
        first.SetVariable('tessedit_char_whitelist', '0123456789')
        self.assertIs(module.get_ocr_api(), first)
        first.SetVariable.assert_called_with('tessedit_char_whitelist', '')
        first.SetPageSegMode.assert_called_with(3)
        other = []
        thread = threading.Thread(target=lambda: other.append(module.get_ocr_api()))
        thread.start()
        thread.join(timeout=2)
        self.assertIsNot(other[0], first)
        self.assertEqual(len(engines), 2)


class FileQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-queue-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.config = types.SimpleNamespace(QUEUE_ROOT=str(root / 'processing'), QUEUE_DIR=str(root / 'queue'),
                                            INPUT_DIR=str(root / 'input'), OUTPUT_DIR=str(root / 'output'))
        self.module = load_source('src/file_queue.py', {'src.config': self.config,
                                                       'src.settings': load_settings(self.tmp.name)})

    def test_existing_destination_is_never_overwritten(self):
        source, target = Path(self.tmp.name) / 'source', Path(self.tmp.name) / 'target'
        source.write_text('new', encoding='utf-8')
        target.write_text('old', encoding='utf-8')
        self.assertFalse(self.module._atomic_move(str(source), str(target)))
        self.assertEqual(source.read_text(), 'new')
        self.assertEqual(target.read_text(), 'old')

    def test_concurrent_claims_have_exactly_one_winner(self):
        source = Path(self.tmp.name) / 'source'
        source.write_text('synthetic job', encoding='utf-8')
        gate = threading.Barrier(8)
        results = []
        def claim(idx):
            gate.wait(timeout=5)
            results.append(self.module._atomic_move(str(source), str(Path(self.tmp.name) / str(idx))))
        threads = [threading.Thread(target=claim, args=(idx,)) for idx in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(sum(results), 1)

    def test_clear_preserves_same_named_previous_result(self):
        source_dir = Path(self.config.QUEUE_ROOT) / 'bot1'
        target_dir = Path(self.config.OUTPUT_DIR) / 'login_fail'
        source_dir.mkdir(parents=True)
        target_dir.mkdir(parents=True)
        (source_dir / 'job.xml').write_text('new', encoding='utf-8')
        (target_dir / 'job.xml').write_text('old', encoding='utf-8')
        self.assertEqual(self.module.clear_all_stuck_files(), 1)
        self.assertEqual(sorted(path.read_text() for path in target_dir.iterdir()), ['new', 'old'])

    def test_spawned_workers_distribute_all_jobs_once(self):
        input_dir = Path(self.config.INPUT_DIR)
        input_dir.mkdir()
        expected = {f'job{idx:03}.xml' for idx in range(80)}
        for name in expected:
            (input_dir / name).write_text('synthetic job', encoding='utf-8')
        ctx = mp.get_context('spawn')
        gate, results = ctx.Event(), ctx.Queue()
        processes = [ctx.Process(target=claim_in_process, args=(self.tmp.name, idx, gate, results))
                     for idx in range(1, 5)]
        try:
            for process in processes:
                process.start()
            gate.set()
            claimed = [name for _ in processes for name in results.get(timeout=15)]
            for process in processes:
                process.join(timeout=5)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(len(claimed), len(expected))
            self.assertEqual(set(claimed), expected)
            actual = list(Path(self.config.QUEUE_ROOT).glob('bot*/*.xml'))
            self.assertEqual(len(actual), len(expected))
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=2)
                process.close()
            results.close()
            results.join_thread()


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.module = load_source('src/nemu_capture.py', {
            'src.config': types.SimpleNamespace(LINKURL_PATH='unused'),
            'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: 1),
        })

    def test_one_failed_device_does_not_disable_other_devices(self):
        failed = types.SimpleNamespace(_ok=False, close=mock.Mock())
        working = types.SimpleNamespace(_ok=True, close=mock.Mock())
        with mock.patch.object(self.module, 'NemuCapture', side_effect=[failed, working, working]) as constructor:
            self.assertIsNone(self.module._get_nemu(1))
            self.assertIs(self.module._get_nemu(2), working)
            self.assertIsNone(self.module._get_nemu(1))
            self.assertEqual(constructor.call_count, 2)
            self.module._nemu_fail_time[1] -= 31
            self.assertIs(self.module._get_nemu(1), working)

    def test_failed_capture_closes_stale_handle_and_uses_adb_until_retry(self):
        import cv2
        import numpy as np
        image = np.full((20, 30, 3), 127, dtype=np.uint8)
        encoded = cv2.imencode('.png', image)[1].tobytes()
        cam = types.SimpleNamespace(_ok=True, close=mock.Mock(), snap=lambda: None)
        self.module._nemu_pool[1] = cam
        device = types.SimpleNamespace(serial='test', screencap=lambda: encoded)
        np.testing.assert_array_equal(self.module.get_screenshot(device), image)
        cam.close.assert_called_once()
        self.assertNotIn(1, self.module._nemu_pool)
        self.assertIsNone(self.module._get_nemu(1))


class ClipboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bot-clipboard-test-')
        self.addCleanup(self.tmp.cleanup)
        self.module = load_file_queue(self.tmp.name)

    def test_spawned_workers_cannot_read_each_others_clipboard_transfer(self):
        ctx = mp.get_context('spawn')
        gate, results = ctx.Event(), ctx.Queue()
        processes = [ctx.Process(target=simulate_clipboard_in_process,
                                 args=(self.tmp.name, worker, gate, results)) for worker in range(4)]
        try:
            for process in processes:
                process.start()
            gate.set()
            mismatches = [results.get(timeout=15) for _ in processes]
            for process in processes:
                process.join(timeout=5)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(mismatches, [0, 0, 0, 0])
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=2)
                process.close()
            results.close()
            results.join_thread()

    def test_lock_is_released_on_exception_and_reusable(self):
        with self.assertRaises(RuntimeError):
            with self.module.clipboard_lock:
                raise RuntimeError('synthetic transfer failure')
        with self.module.clipboard_lock:
            pass

    def test_terminated_worker_does_not_leave_clipboard_locked(self):
        ctx = mp.get_context('spawn')
        ready = ctx.Event()
        process = ctx.Process(target=hold_clipboard_in_process, args=(self.tmp.name, ready))
        try:
            process.start()
            self.assertTrue(ready.wait(10))
            process.terminate()
            process.join(timeout=5)
            self.assertFalse(process.is_alive())
            started = time.monotonic()
            with self.module.clipboard_lock:
                self.assertLess(time.monotonic() - started, 1.0)
        finally:
            if process.is_alive():
                process.terminate()
            process.join(timeout=2)
            process.close()


class DeviceTreeTests(unittest.TestCase):
    def test_refresh_preserves_selection_and_updates_rows_without_recreating_them(self):
        import tkinter as tk
        from tkinter import ttk
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        tree = ttk.Treeview(root, columns=('select', 'index', 'serial', 'status', 'uptime', 'mode'))
        rows = [{'index': 1, 'serial': 'synthetic', 'status': 1, 'mode': 'test', 'uptime': 5}]
        parsed = ast.parse((ROOT / 'src/gui/main_window.py').read_text(encoding='utf-8'))
        node = next(n for n in ast.walk(parsed) if isinstance(n, ast.FunctionDef) and n.name == '_refresh_devices')
        namespace = {'manager': types.SimpleNamespace(get_status_json=lambda: rows),
                     '_mode_display': lambda mode, lang: mode, '_uptime_str': str}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<tree-test>', 'exec'), namespace)
        gui = types.SimpleNamespace(_view_mode='list', _tv=tree, _selection={1}, _lang='en',
                                    _t=lambda value: value, _lbl_total=mock.Mock(), _lbl_running=mock.Mock(),
                                    _lbl_sel=mock.Mock(), _refresh_logs=mock.Mock())
        refresh = lambda: namespace['_refresh_devices'](gui)
        refresh()
        tree.selection_set('1')
        with mock.patch.object(tree, 'delete', wraps=tree.delete) as delete:
            rows[0]['uptime'] = 8
            refresh()
            delete.assert_not_called()
        self.assertEqual(tree.selection(), ('1',))
        self.assertEqual(str(tree.item('1')['values'][4]), '8')
        rows.clear()
        refresh()
        self.assertEqual(tree.get_children(), ())


class LinegameTermsTests(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np
        self.cv2, self.np = cv2, np
        cv2.setNumThreads(1)
        prev_cwd = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, prev_cwd)

        self.imaging = load_source('src/imaging.py', {'src.config': types.SimpleNamespace(_GC_EVERY_N=100)})
        self.tool = load_source('src/automation/tooladb.py', {
            'src.config': types.SimpleNamespace(SHOWLOG_ACTION=False),
            'src.imaging': self.imaging,
            'src.nemu_capture': types.SimpleNamespace(get_screenshot=lambda dv: None, _get_nemu=lambda idx: None,
                                                       _get_screencap_lock=lambda idx: threading.Lock()),
            'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: None),
        })

        parsed = ast.parse((ROOT / 'src/automation/bot.py').read_text(encoding='utf-8'))
        method_names = {
            '_is_terms_checkbox_checked',
            '_is_terms_teal_button',
            '_find_terms_close_button',
            '_find_unchecked_terms_boxes',
            '_tap_unchecked_terms_boxes',
            '_handle_linegame_terms',
        }
        nodes = [n for n in ast.walk(parsed) if isinstance(n, ast.FunctionDef) and n.name in method_names]
        self.bot_sleep = mock.Mock()
        namespace = {'np': np, 'bot_sleep': self.bot_sleep}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<terms-test>', 'exec'), namespace)

        class TermsBot:
            _is_terms_checkbox_checked = staticmethod(namespace['_is_terms_checkbox_checked'])
            _is_terms_teal_button = staticmethod(namespace['_is_terms_teal_button'])
            _find_terms_close_button = staticmethod(namespace['_find_terms_close_button'])
            _find_unchecked_terms_boxes = namespace['_find_unchecked_terms_boxes']
            _tap_unchecked_terms_boxes = namespace['_tap_unchecked_terms_boxes']
            _handle_linegame_terms = namespace['_handle_linegame_terms']

        self.bot = TermsBot()
        self.tpl_header = cv2.imread(str(ROOT / 'bin/pic/Linegame.png'))
        self.tpl_unchecked = cv2.imread(str(ROOT / 'bin/pic/Terms4.png'))
        terms5 = cv2.imread(str(ROOT / 'bin/pic/Terms5.png'))
        self.tpl_checked = terms5[0:25, 2:27]
        self.tpl_teal = terms5[29:54, 0:28]
        self.tpl_agree = cv2.imread(str(ROOT / 'bin/pic/agree.png'))
        self.tpl_failterm = cv2.imread(str(ROOT / 'bin/pic/failterm.png'))

    def _paste(self, canvas, patch, cx, cy):
        ph, pw = patch.shape[:2]
        x1, y1 = int(cx) - pw // 2, int(cy) - ph // 2
        canvas[y1:y1 + ph, x1:x1 + pw] = patch

    def _render_terms_screen(self, checked_states, scrolled=False, modal_open=False):
        img = self.np.full((540, 960, 3), 255, dtype=self.np.uint8)
        img[25:80, :] = (0, 160, 0)
        self._paste(img, self.tpl_header, 482, 53)
        if not scrolled:
            positions = [(925, 177), (925, 336), (925, 423), (925, 510)]
            for idx, (bx, by) in enumerate(positions):
                self._paste(img, self.tpl_checked if checked_states[idx] else self.tpl_unchecked, bx, by)
                if idx < 3:
                    self._paste(img, self.tpl_teal, 925, by + 28)
        else:
            positions = [(925, 155), (925, 242), (925, 330)]
            for offset, (bx, by) in enumerate(positions, start=1):
                self._paste(img, self.tpl_checked if checked_states[offset] else self.tpl_unchecked, bx, by)
            self._paste(img, self.tpl_agree, 425, 430)
        if modal_open:
            img = (img.astype(self.np.float32) * (124.0 / 255.0)).astype(self.np.uint8)
            img[215:345, 210:755] = 255
            self._paste(img, self.tpl_failterm, 353, 260)
            # Draw green Close text block matching (713, 306)
            img[299:313, 689:738] = (0, 185, 0)
        return img

    def _make_helper(self, state):
        taps = []
        swipes = []
        shell_cmds = []

        def shell(cmd):
            shell_cmds.append(cmd)
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if state['modal_open']:
                    if 675 <= x <= 760 and 285 <= y <= 330:
                        state['modal_open'] = False
                    return ''
                if state['scrolled'] and 395 <= x <= 455 and 415 <= y <= 445:
                    if all(state['checked']):
                        state['agreed'] = True
                    else:
                        state['modal_open'] = True
                    return ''
                box_coords = (
                    [(1, (925, 155)), (2, (925, 242)), (3, (925, 330))]
                    if state['scrolled']
                    else [(0, (925, 177)), (1, (925, 336)), (2, (925, 423)), (3, (925, 510))]
                )
                for idx, (bx, by) in box_coords:
                    if abs(x - bx) <= 12 and abs(y - by) <= 12:
                        state['checked'][idx] = not state['checked'][idx]
                        break
            elif len(parts) >= 6 and parts[0] == 'input' and parts[1] == 'swipe':
                x1, y1, x2, y2 = int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5])
                swipes.append((x1, y1, x2, y2))
                if not state['modal_open']:
                    if y1 > y2:
                        state['scrolled'] = True
                    elif y2 > y1:
                        state['scrolled'] = False
            return ''

        dv = types.SimpleNamespace(serial='terms-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            if state['agreed']:
                helper.img = self.np.zeros((540, 960, 3), dtype=self.np.uint8)
            else:
                helper.img = self._render_terms_screen(
                    state['checked'], scrolled=state['scrolled'], modal_open=state['modal_open']
                )
            return helper

        helper.snap = snap
        snap()
        return helper, dv, taps, swipes, shell_cmds

    def test_checks_only_remaining_unchecked_boxes_at_updated_positions_then_agrees(self):
        state = {'checked': [True, False, False, False], 'scrolled': False, 'modal_open': False, 'agreed': False}
        helper, dv, taps, swipes, _ = self._make_helper(state)

        self.assertTrue(self.bot._handle_linegame_terms(helper, dv))
        self.assertTrue(state['agreed'])
        self.assertEqual(state['checked'], [True, True, True, True])
        self.assertFalse(any(abs(y - 177) <= 12 for _, y in taps))
        self.assertGreaterEqual(len(swipes), 1)

    def test_dismisses_failterm_modal_via_close_recovers_top_box_and_agrees(self):
        state = {'checked': [False, False, False, False], 'scrolled': True, 'modal_open': True, 'agreed': False}
        helper, dv, taps, swipes, shell_cmds = self._make_helper(state)

        self.assertTrue(self.bot._handle_linegame_terms(helper, dv))
        self.assertTrue(state['agreed'])
        self.assertEqual(state['checked'], [True, True, True, True])
        self.assertFalse(any('am force-stop' in cmd for cmd in shell_cmds))
        self.assertTrue(any(685 <= x <= 740 and 295 <= y <= 320 for x, y in taps))
        self.assertTrue(any(y1 < y2 for _, y1, _, y2 in swipes))

    def test_ticks_unchecked_box_revealed_after_scroll_before_tapping_agree(self):
        state = {'checked': [True, True, True, False], 'scrolled': False, 'modal_open': False, 'agreed': False}
        helper, dv, _, _, _ = self._make_helper(state)

        # Simulate Box 4 missing from top view (off-screen) so it is only visible after scrolling.
        orig_render = self._render_terms_screen

        def render_without_box4(checked_states, scrolled=False, modal_open=False):
            img = orig_render(checked_states, scrolled=scrolled, modal_open=modal_open)
            if not scrolled:
                img[495:530, 905:945] = 255
            return img

        self._render_terms_screen = render_without_box4
        helper.snap()
        self.assertTrue(self.bot._handle_linegame_terms(helper, dv))
        self.assertTrue(state['agreed'])
        self.assertEqual(state['checked'], [True, True, True, True])

    def test_fallback_checks_new_coordinates_without_tapping_checked_box_or_teal_button(self):
        state = {'checked': [True, False, False, False], 'scrolled': False, 'modal_open': False, 'agreed': False}
        helper, _, _, _, _ = self._make_helper(state)
        with mock.patch.object(helper, '_find', return_value=[]):
            boxes = self.bot._find_unchecked_terms_boxes(helper, allow_fallback=True)
        self.assertEqual(boxes, [(925, 336), (925, 423), (925, 510)])


class LobbyGachaTests(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np
        self.cv2, self.np = cv2, np
        cv2.setNumThreads(1)
        prev_cwd = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, prev_cwd)

        self.imaging = load_source('src/imaging.py', {'src.config': types.SimpleNamespace(_GC_EVERY_N=100)})
        self.tool = load_source('src/automation/tooladb.py', {
            'src.config': types.SimpleNamespace(SHOWLOG_ACTION=False),
            'src.imaging': self.imaging,
            'src.nemu_capture': types.SimpleNamespace(get_screenshot=lambda dv: None, _get_nemu=lambda idx: None,
                                                       _get_screencap_lock=lambda idx: threading.Lock()),
            'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: None),
        })

        parsed = ast.parse((ROOT / 'src/automation/bot.py').read_text(encoding='utf-8'))
        nodes = [
            n for n in ast.walk(parsed)
            if isinstance(n, ast.FunctionDef) and n.name in {'_find_lobby_gacha', '_click_lobby_gacha'}
        ]
        namespace = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<gacha-test>', 'exec'), namespace)

        class GachaBot:
            _find_lobby_gacha = namespace['_find_lobby_gacha']
            _click_lobby_gacha = namespace['_click_lobby_gacha']

        self.bot = GachaBot()
        self.tpl_event = cv2.imread(str(ROOT / 'bin/pic/gacha_event.png'))
        self.tpl_classic = cv2.imread(str(ROOT / 'bin/pic/gacha.png'))
        self.tpl_mainstate = cv2.imread(str(ROOT / 'bin/pic/mainstate.png'))
        self.tpl_gacha2 = cv2.imread(str(ROOT / 'bin/pic/gacha2.png'))

    def _paste(self, canvas, patch, cx, cy):
        ph, pw = patch.shape[:2]
        x1, y1 = int(cx) - pw // 2, int(cy) - ph // 2
        canvas[y1:y1 + ph, x1:x1 + pw] = patch

    def _make_helper(self, img):
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                taps.append((int(parts[2]), int(parts[3])))
            return ''

        helper = self.tool.tooladb(types.SimpleNamespace(serial='gacha-test', shell=shell))
        helper.img = img
        helper.snap = lambda: helper
        return helper, taps

    def test_clicks_event_gacha_template_when_classic_template_absent(self):
        canvas = self.np.full((540, 960, 3), 240, dtype=self.np.uint8)
        self._paste(canvas, self.tpl_event, 664, 154)
        helper, taps = self._make_helper(canvas)

        orig_find = helper._find

        def hide_classic(path, threshold=0.88, multi=False):
            if path == 'bin/pic/gacha.png':
                return []
            return orig_find(path, threshold=threshold, multi=multi)

        with mock.patch.object(helper, '_find', side_effect=hide_classic):
            self.assertTrue(self.bot._click_lobby_gacha(helper))
        self.assertEqual(taps, [(664, 154)])

    def test_clicks_classic_gacha_within_lobby_roi_even_under_glow_shift(self):
        canvas = self.np.full((540, 960, 3), 240, dtype=self.np.uint8)
        glowed = self.tpl_classic.copy().astype(self.np.int32)
        glowed[glowed < 120] += 55
        glowed = self.np.clip(glowed, 0, 255).astype(self.np.uint8)
        self._paste(canvas, glowed, 664, 152)
        helper, taps = self._make_helper(canvas)

        self.assertTrue(self.bot._click_lobby_gacha(helper, allow_mainstate_fallback=False))
        self.assertEqual(taps, [(664, 152)])

    def test_mainstate_fallback_clicks_lobby_gacha_only_when_allowed(self):
        canvas = self.np.full((540, 960, 3), 240, dtype=self.np.uint8)
        self._paste(canvas, self.tpl_mainstate, 477, 158)
        helper, taps = self._make_helper(canvas)

        self.assertIsNone(self.bot._find_lobby_gacha(helper, allow_mainstate_fallback=False))
        self.assertTrue(self.bot._click_lobby_gacha(helper, allow_mainstate_fallback=True))
        self.assertEqual(taps, [(664, 153)])

    def test_does_not_click_when_already_on_gacha_screen(self):
        canvas = self.np.full((540, 960, 3), 240, dtype=self.np.uint8)
        self._paste(canvas, self.tpl_gacha2, 120, 40)
        self._paste(canvas, self.tpl_event, 664, 154)
        helper, taps = self._make_helper(canvas)

        self.assertFalse(self.bot._click_lobby_gacha(helper))
        self.assertEqual(taps, [])


class TutorialStageTests(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np
        self.cv2, self.np = cv2, np
        cv2.setNumThreads(1)
        prev_cwd = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, prev_cwd)

        self.imaging = load_source('src/imaging.py', {'src.config': types.SimpleNamespace(_GC_EVERY_N=100)})
        self.tool = load_source('src/automation/tooladb.py', {
            'src.config': types.SimpleNamespace(SHOWLOG_ACTION=False),
            'src.imaging': self.imaging,
            'src.nemu_capture': types.SimpleNamespace(get_screenshot=lambda dv: None, _get_nemu=lambda idx: None,
                                                       _get_screencap_lock=lambda idx: threading.Lock()),
            'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: None),
        })

        parsed = ast.parse((ROOT / 'src/automation/bot.py').read_text(encoding='utf-8'))
        names = {
            '_is_patch_bright',
            '_find_bright_button',
            '_is_lobby_button_bright',
            '_click_bright_any',
            '_find_lobby_gacha',
            '_click_lobby_gacha',
            '_click_bright_lobby_gacha',
            '_find_bright_tutorial_gacha_button',
            '_click_tutorial_gacha_button',
            '_click_tutorial_popups',
            '_run_tutorial_myteam_step',
            '_exit_tutorial_gacha_to_lobby',
            '_run_tutorial_gacha_stage6',
            '_run_tutorial_stage7',
            '_run_tutorial_lobby_step',
        }
        nodes = [n for n in ast.walk(parsed) if isinstance(n, ast.FunctionDef) and n.name in names]
        namespace = {
            '_get_template': self.imaging._get_template,
            'bot_sleep': mock.Mock(),
            'DELAY_BOT': 0,
            'sw_emu1': True,
        }
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<tutorial-test>', 'exec'), namespace)
        self.ns = namespace

        class TutorialBot:
            _is_patch_bright = namespace['_is_patch_bright']
            _find_bright_button = namespace['_find_bright_button']
            _is_lobby_button_bright = namespace['_is_lobby_button_bright']
            _click_bright_any = namespace['_click_bright_any']
            _find_lobby_gacha = namespace['_find_lobby_gacha']
            _click_lobby_gacha = namespace['_click_lobby_gacha']
            _click_bright_lobby_gacha = namespace['_click_bright_lobby_gacha']
            _find_bright_tutorial_gacha_button = namespace['_find_bright_tutorial_gacha_button']
            _click_tutorial_gacha_button = namespace['_click_tutorial_gacha_button']
            _click_tutorial_popups = namespace['_click_tutorial_popups']
            _run_tutorial_myteam_step = namespace['_run_tutorial_myteam_step']
            _exit_tutorial_gacha_to_lobby = namespace['_exit_tutorial_gacha_to_lobby']
            _run_tutorial_gacha_stage6 = namespace['_run_tutorial_gacha_stage6']
            _run_tutorial_stage7 = namespace['_run_tutorial_stage7']
            _run_tutorial_lobby_step = namespace['_run_tutorial_lobby_step']

        self.bot = TutorialBot()
        self.tpl_mainstate = cv2.imread(str(ROOT / 'bin/pic/mainstate.png'))
        self.tpl_myteam = cv2.imread(str(ROOT / 'bin/pic/myteam.png'))
        self.tpl_event = cv2.imread(str(ROOT / 'bin/pic/gacha_event.png'))
        self.tpl_save = cv2.imread(str(ROOT / 'bin/pic/save.png'))
        self.tpl_ngacha1 = cv2.imread(str(ROOT / 'bin/pic/Ngacha1.png'))
        self.tpl_gacha2 = cv2.imread(str(ROOT / 'bin/pic/gacha2.png'))
        self.tpl_gacha6 = cv2.imread(str(ROOT / 'bin/pic/gacha6.png'))
        self.tpl_okgem = cv2.imread(str(ROOT / 'bin/pic/okgem.png'))
        self.tpl_skip1 = cv2.imread(str(ROOT / 'bin/pic/skip1.png'))
        self.tpl_learngacha7 = cv2.imread(str(ROOT / 'bin/pic/learngacha7.png'))
        self.tpl_main = cv2.imread(str(ROOT / 'bin/pic/main.png'))
        self.tpl_ok1 = cv2.imread(str(ROOT / 'bin/pic/ok1.png'))
        self.tpl_cancel = cv2.imread(str(ROOT / 'bin/pic/cancel.png'))
        self.tpl_skip = cv2.imread(str(ROOT / 'bin/pic/skip.png'))
        self.tpl_myteam1 = cv2.imread(str(ROOT / 'bin/pic/myteam1.png'))

    def _paste(self, canvas, patch, cx, cy):
        ph, pw = patch.shape[:2]
        x1, y1 = int(cx) - pw // 2, int(cy) - ph // 2
        canvas[y1:y1 + ph, x1:x1 + pw] = patch

    def _dim(self, img):
        return (img.astype(self.np.float32) * 0.30).astype(self.np.uint8)

    def test_distinguishes_bright_from_tutorial_dimmed_lobby_buttons(self):
        canvas = self.np.full((540, 960, 3), 180, dtype=self.np.uint8)
        self._paste(canvas, self._dim(self.tpl_mainstate), 477, 158)
        self._paste(canvas, self._dim(self.tpl_myteam), 187, 479)
        self._paste(canvas, self.tpl_event, 664, 154)

        helper = self.tool.tooladb(types.SimpleNamespace(serial='bright-test', shell=lambda cmd: ''))
        helper.img = canvas
        self.assertFalse(self.bot._is_lobby_button_bright(helper, 'bin/pic/mainstate.png'))
        self.assertFalse(self.bot._is_lobby_button_bright(helper, 'bin/pic/myteam.png'))
        self.assertTrue(self.bot._is_lobby_button_bright(helper, 'bin/pic/gacha_event.png'))

    def test_tutorial_lobby_step_clicks_gacha_when_mainstate_is_dimmed_then_mainstate_when_bright(self):
        state = {'dimmed': True}
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if 610 <= x <= 720 and 130 <= y <= 175:
                    state['dimmed'] = False
            return ''

        helper = self.tool.tooladb(types.SimpleNamespace(serial='tut-step-test', shell=shell))

        def snap():
            canvas = self.np.full((540, 960, 3), 120, dtype=self.np.uint8)
            ms = self._dim(self.tpl_mainstate) if state['dimmed'] else self.tpl_mainstate
            mt = self._dim(self.tpl_myteam) if state['dimmed'] else self.tpl_myteam
            self._paste(canvas, ms, 477, 158)
            self._paste(canvas, mt, 187, 479)
            self._paste(canvas, self.tpl_event, 664, 154)
            helper.img = canvas
            return helper

        helper.snap = snap
        snap()
        self.assertTrue(self.bot._run_tutorial_lobby_step(helper))
        self.assertEqual(taps, [(664, 154)])
        self.assertTrue(self.bot._run_tutorial_lobby_step(helper))
        self.assertEqual(taps, [(664, 154), (477, 158)])

    def test_stage6_saves_myteam_first_then_clicks_gacha_on_dimmed_lobby_before_exiting(self):
        # Phase progression: save_myteam -> gacha_spotlight -> ngacha -> gacha_done
        state = {'phase': 'save_myteam'}
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if state['phase'] == 'save_myteam' and 440 <= x <= 520 and 420 <= y <= 470:
                    state['phase'] = 'gacha_spotlight'
                elif state['phase'] == 'gacha_spotlight' and 610 <= x <= 720 and 130 <= y <= 175:
                    state['phase'] = 'ngacha'
                elif state['phase'] == 'ngacha' and 650 <= x <= 770 and 380 <= y <= 460:
                    state['phase'] = 'gacha_done'
            return ''

        dv = types.SimpleNamespace(serial='stage6-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 80, dtype=self.np.uint8)
            if state['phase'] == 'save_myteam':
                self._paste(canvas, self.tpl_save, 480, 445)
            elif state['phase'] == 'gacha_spotlight':
                self._paste(canvas, self._dim(self.tpl_mainstate), 477, 158)
                self._paste(canvas, self._dim(self.tpl_myteam), 187, 479)
                self._paste(canvas, self.tpl_event, 664, 154)
            elif state['phase'] == 'ngacha':
                self._paste(canvas, self.tpl_ngacha1, 710, 420)
                self._paste(canvas, self.tpl_main, 60, 30)
            elif state['phase'] == 'gacha_done':
                self._paste(canvas, self.tpl_main, 60, 30)
            helper.img = canvas
            return helper

        helper.snap = snap
        self.assertTrue(self.bot._run_tutorial_gacha_stage6(helper, dv, 1, 10))
        self.assertEqual(state['phase'], 'gacha_done')
        self.assertEqual(taps, [(480, 445), (664, 154), (710, 420)])

    def test_stage6_clicks_bright_5plus1_gacha6_and_ignores_dimmed_ngacha1(self):
        state = {'phase': 'gacha_spotlight'}
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if state['phase'] == 'gacha_spotlight' and 610 <= x <= 720 and 130 <= y <= 175:
                    state['phase'] = 'gacha_5x_spotlight'
                elif state['phase'] == 'gacha_5x_spotlight' and 385 <= x <= 450 and 425 <= y <= 475:
                    state['phase'] = 'confirm_okgem'
                elif state['phase'] == 'confirm_okgem' and 520 <= x <= 580 and 380 <= y <= 430:
                    state['phase'] = 'skip_anim'
                elif state['phase'] == 'skip_anim' and 820 <= x <= 920 and 460 <= y <= 520:
                    state['phase'] = 'unlock_back'
                elif state['phase'] == 'unlock_back' and 15 <= x <= 55 and 10 <= y <= 45:
                    state['phase'] = 'lobby_done'
            return ''

        dv = types.SimpleNamespace(serial='stage6-5plus1-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 70, dtype=self.np.uint8)
            if state['phase'] == 'gacha_spotlight':
                self._paste(canvas, self._dim(self.tpl_mainstate), 477, 158)
                self._paste(canvas, self._dim(self.tpl_myteam), 187, 479)
                self._paste(canvas, self.tpl_event, 664, 154)
            elif state['phase'] == 'gacha_5x_spotlight':
                self._paste(canvas, self._dim(self.tpl_gacha2), 114, 24)
                self._paste(canvas, self._dim(self.tpl_learngacha7), 33, 27)
                self._paste(canvas, self._dim(self.tpl_ngacha1), 230, 451)
                self._paste(canvas, self.tpl_gacha6, 415, 451)
            elif state['phase'] == 'confirm_okgem':
                self._paste(canvas, self._dim(self.tpl_gacha2), 114, 24)
                self._paste(canvas, self._dim(self.tpl_ngacha1), 230, 451)
                self._paste(canvas, self._dim(self.tpl_gacha6), 415, 451)
                self._paste(canvas, self.tpl_okgem, 550, 405)
            elif state['phase'] == 'skip_anim':
                self._paste(canvas, self.tpl_skip1, 870, 490)
            elif state['phase'] == 'unlock_back':
                self._paste(canvas, self.tpl_gacha2, 114, 24)
                self._paste(canvas, self.tpl_learngacha7, 33, 27)
                self._paste(canvas, self._dim(self.tpl_ngacha1), 230, 451)
                self._paste(canvas, self.tpl_gacha6, 415, 451)
            elif state['phase'] == 'lobby_done':
                self._paste(canvas, self.tpl_mainstate, 477, 158)
                self._paste(canvas, self.tpl_myteam, 187, 479)
            helper.img = canvas
            return helper

        helper.snap = snap
        self.assertTrue(self.bot._run_tutorial_gacha_stage6(helper, dv, 1, 15))
        self.assertEqual(state['phase'], 'lobby_done')
        self.assertEqual(taps, [(664, 154), (415, 451), (549, 404), (870, 490), (33, 27)])

    def test_stage7_clicks_bright_5plus1_gacha6_instead_of_dimmed_ngacha1_then_exits_on_bright_mainstate(self):
        state = {'phase': 'gacha_5x_spotlight'}
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if state['phase'] == 'gacha_5x_spotlight' and 385 <= x <= 450 and 425 <= y <= 475:
                    state['phase'] = 'unlock_back'
                elif state['phase'] == 'unlock_back' and 15 <= x <= 55 and 10 <= y <= 45:
                    state['phase'] = 'lobby_done'
            return ''

        dv = types.SimpleNamespace(serial='stage7-5plus1-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 70, dtype=self.np.uint8)
            if state['phase'] == 'gacha_5x_spotlight':
                self._paste(canvas, self._dim(self.tpl_gacha2), 114, 24)
                self._paste(canvas, self._dim(self.tpl_learngacha7), 33, 27)
                self._paste(canvas, self._dim(self.tpl_ngacha1), 230, 451)
                self._paste(canvas, self.tpl_gacha6, 415, 451)
            elif state['phase'] == 'unlock_back':
                self._paste(canvas, self.tpl_gacha2, 114, 24)
                self._paste(canvas, self.tpl_learngacha7, 33, 27)
                self._paste(canvas, self._dim(self.tpl_ngacha1), 230, 451)
                self._paste(canvas, self.tpl_gacha6, 415, 451)
            elif state['phase'] == 'lobby_done':
                self._paste(canvas, self.tpl_mainstate, 477, 158)
            helper.img = canvas
            return helper

        helper.snap = snap
        ok, _ = self.bot._run_tutorial_stage7(helper, dv, 1, 10)
        self.assertTrue(ok)
        self.assertEqual(state['phase'], 'lobby_done')
        self.assertEqual(taps, [(415, 451), (33, 27)])

    def test_does_not_click_dimmed_lobby_gacha_when_myteam_is_spotlighted(self):
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                taps.append((int(parts[2]), int(parts[3])))
            return ''

        canvas = self.np.full((540, 960, 3), 70, dtype=self.np.uint8)
        self._paste(canvas, self._dim(self.tpl_mainstate), 477, 158)
        self._paste(canvas, self._dim(self.tpl_event), 664, 154)
        self._paste(canvas, self.tpl_myteam, 187, 479)

        helper = self.tool.tooladb(types.SimpleNamespace(serial='myteam-spot-test', shell=shell))
        helper.img = canvas
        helper.snap = lambda: helper

        self.assertFalse(self.bot._click_bright_lobby_gacha(helper))
        self.assertTrue(self.bot._run_tutorial_lobby_step(helper))
        self.assertEqual(taps, [(187, 479)])

    def test_stage6_clicks_both_ok_and_save_across_team_skip_and_save_modals(self):
        # Sequence: lobby -> "Skip the tutorial this time?" [OK] -> "Save the current team and continue?" [SAVE] -> done
        state = {'phase': 'gacha_spotlight'}
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if state['phase'] == 'gacha_spotlight' and 610 <= x <= 720 and 130 <= y <= 175:
                    state['phase'] = 'skip_modal_ok'
                elif state['phase'] == 'skip_modal_ok' and 530 <= x <= 575 and 340 <= y <= 380:
                    state['phase'] = 'save_modal_confirm'
                elif state['phase'] == 'save_modal_confirm' and 520 <= x <= 585 and 340 <= y <= 380:
                    state['phase'] = 'lobby_done'
            return ''

        dv = types.SimpleNamespace(serial='team-double-confirm-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 20, dtype=self.np.uint8)
            if state['phase'] == 'gacha_spotlight':
                canvas[:] = 70
                self._paste(canvas, self._dim(self.tpl_mainstate), 477, 158)
                self._paste(canvas, self.tpl_event, 664, 154)
            elif state['phase'] == 'skip_modal_ok':
                self._paste(canvas, self._dim(self.tpl_skip), 771, 25)
                self._paste(canvas, self._dim(self.tpl_myteam1), 108, 25)
                self._paste(canvas, self.tpl_cancel, 403, 359)
                self._paste(canvas, self.tpl_ok1, 552, 359)
            elif state['phase'] == 'save_modal_confirm':
                self._paste(canvas, self._dim(self.tpl_myteam1), 108, 25)
                self._paste(canvas, self.tpl_cancel, 403, 359)
                self._paste(canvas, self.tpl_save, 552, 358)
            elif state['phase'] == 'lobby_done':
                canvas[:] = 70
                self._paste(canvas, self.tpl_mainstate, 477, 158)
            helper.img = canvas
            return helper

        helper.snap = snap
        self.assertTrue(self.bot._run_tutorial_gacha_stage6(helper, dv, 1, 10))
        self.assertEqual(state['phase'], 'lobby_done')
        self.assertEqual(taps, [(664, 154), (552, 359), (552, 358)])


class MainStagePlayTests(unittest.TestCase):
    def setUp(self):
        import cv2
        import numpy as np
        self.cv2, self.np = cv2, np
        cv2.setNumThreads(1)
        prev_cwd = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, prev_cwd)

        self.imaging = load_source('src/imaging.py', {'src.config': types.SimpleNamespace(_GC_EVERY_N=100)})
        self.tool = load_source('src/automation/tooladb.py', {
            'src.config': types.SimpleNamespace(SHOWLOG_ACTION=False),
            'src.imaging': self.imaging,
            'src.nemu_capture': types.SimpleNamespace(get_screenshot=lambda dv: None, _get_nemu=lambda idx: None,
                                                       _get_screencap_lock=lambda idx: threading.Lock()),
            'src.mumu_discovery': types.SimpleNamespace(_serial_to_vmindex=lambda serial: None),
        })

        parsed = ast.parse((ROOT / 'src/automation/bot.py').read_text(encoding='utf-8'))
        names = {
            '_find_stage_node',
            '_play_main_stage',
            '_goto_main_stage_target',
            '_dismiss_mission_modals',
            '_find_claimable_mission_get',
            '_claim_main_mission_rewards',
            '_run_loginfast_login',
            'loginfast',
            '_run_play30_100_150_sequence',
            'loginR_play30_100_150',
            'loginfast_play30_100_150',
        }
        nodes = [n for n in ast.walk(parsed) if isinstance(n, ast.FunctionDef) and n.name in names]
        self.stages = []
        self.mock_adb_client = mock.MagicMock()
        self.moved_files = []
        self.notifications = []
        namespace = {
            'os': os,
            'cv2': cv2,
            '_get_template': self.imaging._get_template,
            'bot_sleep': mock.Mock(),
            'AdbClient': self.mock_adb_client,
            'track_device': lambda dv: dv,
            'start_bot_watchdog': mock.Mock(),
            'checkretry': types.SimpleNamespace(
                check_retry_play=mock.Mock(),
                check_retry_play2=mock.Mock(),
            ),
            'tooladb': self.tool.tooladb,
            'set_stage': self.stages.append,
            'sw_emu1': True,
            'DELAY_BOT': 0,
            'QUEUE_ROOT': os.path.join(os.getcwd(), 'bin', 'queue_test_unused'),
            'OUTPUT_DIR': os.path.join(os.getcwd(), 'output_test_unused'),
            'INPUT_DIR': os.path.join(os.getcwd(), 'input_test_unused'),
            'Fore': types.SimpleNamespace(RED='', WHITE='', GREEN='', YELLOW=''),
            'Style': types.SimpleNamespace(RESET_ALL=''),
            '_notify': self.notifications.append,
            '_is_reboot_pending': lambda dev: False,
            '_execute_pending_reboot': mock.Mock(),
        }
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<mainstage-test>', 'exec'), namespace)
        self.ns = namespace

        class MainStageBot:
            _find_stage_node = namespace['_find_stage_node']
            _play_main_stage = namespace['_play_main_stage']
            _goto_main_stage_target = namespace['_goto_main_stage_target']
            _dismiss_mission_modals = namespace['_dismiss_mission_modals']
            _find_claimable_mission_get = namespace['_find_claimable_mission_get']
            _claim_main_mission_rewards = namespace['_claim_main_mission_rewards']
            _run_loginfast_login = namespace['_run_loginfast_login']
            loginfast = namespace['loginfast']
            _run_play30_100_150_sequence = namespace['_run_play30_100_150_sequence']
            loginR_play30_100_150 = namespace['loginR_play30_100_150']
            loginfast_play30_100_150 = namespace['loginfast_play30_100_150']

            def __init__(self_bot, test_case):
                self_bot._tc = test_case

            def safe_move_file(self_bot, src, dst_dir):
                self_bot._tc.moved_files.append((src, dst_dir))

            def autostart2(self_bot, devicsX, bot_num):
                return None

            def _setup_next_file(self_bot, dv, devicsX, bot_num, stop_program, process_dir):
                return None, stop_program, False, True

            def _handle_linegame_terms(self_bot, t, dv):
                return None

        self.bot = MainStageBot(self)
        tpl_names = (
            'mainstate', '30s', '30s_map', '100s', '150s',
            'stagechange', 'stagechange2', 'stagechange3', 'stagechange4', 'stagechange5',
            'next', 'start', 'win', 'playstage', 'speedx22', 'speedx23',
            'oklevelup', 'stopclearbonus', 'stopclearbonus2',
            'menu_mission', 'pass1', 'pass2', 'pass3', 'passend', 'ok1', 'okpass', 'get', 'SM',
            'pass_line_login', 'pass_clear_badge', 'passX', 'passok', 'unlock_advent',
        )
        self.tpls = {name: cv2.imread(str(ROOT / f'bin/pic/{name}.png')) for name in tpl_names}

    def _paste(self, canvas, patch, cx, cy):
        ph, pw = patch.shape[:2]
        x1, y1 = int(cx) - pw // 2, int(cy) - ph // 2
        canvas[y1:y1 + ph, x1:x1 + pw] = patch

    def test_theme_and_runtime_status_wire_play30_100_150_mode(self):
        theme = load_source('src/gui/theme.py', {})
        runtime_status = load_source('src/runtime_status.py', {
            'src.automation.adb_state': types.SimpleNamespace(
                WindowFocusCache=object,
                changes_window_focus=lambda *a, **k: False,
            ),
        })
        self.assertEqual(
            theme._MODE_NAMES.get('loginR_play30_100_150'),
            ('เล่นด่าน 30 100 150', 'Play stage 30 100 150'),
        )
        self.assertEqual(
            theme._MODE_NAMES.get('loginfast_play30_100_150'),
            ('เล่นด่าน 30 100 150', 'Play stage 30 100 150'),
        )
        self.assertIn(('เล่นด่าน 30 100 150', 'loginR_play30_100_150'), theme.BOT_MENU['เครื่องมือเสริม'])
        self.assertIn(('เล่นด่าน 30 100 150', 'loginfast_play30_100_150'), theme.BOT_MENU['ล็อคอินไก่บี้'])
        for helper_name in (
            '_find_stage_node', '_play_main_stage', '_goto_main_stage_target',
            '_dismiss_mission_modals', '_find_claimable_mission_get', '_claim_main_mission_rewards',
            '_run_loginfast_login', '_run_play30_100_150_sequence', 'loginfast_play30_100_150',
        ):
            self.assertIn(helper_name, runtime_status._HELPER_LABELS)

    def test_goto_stage30_closes_stagechange_selects_stage1_once_and_swipes_to_zoomed_30(self):
        state = {'phase': 'lobby', 'swipes': 0}
        events = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                events.append(('tap', x, y))
                if state['phase'] == 'lobby' and 430 <= x <= 520 and 125 <= y <= 190:
                    state['phase'] = 'map_stagechange_open'
                elif state['phase'] == 'map_stagechange_open' and 740 <= x <= 840 and 425 <= y <= 470:
                    state['phase'] = 'map_stage1_closed'
                elif state['phase'] in {'map_stage1_closed', 'map_stage30'} and 760 <= x <= 885 and 475 <= y <= 525:
                    state['phase'] = 'map_stagechange_open'
            elif len(parts) >= 6 and parts[0] == 'input' and parts[1] == 'swipe':
                state['swipes'] += 1
                events.append(('swipe', int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5])))
                if state['phase'] == 'map_stage1_closed' and state['swipes'] >= 2:
                    state['phase'] = 'map_stage30'
            return ''

        dv = types.SimpleNamespace(serial='mainstage-30-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 80, dtype=self.np.uint8)
            if state['phase'] == 'lobby':
                self._paste(canvas, self.tpls['mainstate'], 477, 158)
            elif state['phase'] == 'map_stagechange_open':
                self._paste(canvas, self.tpls['stagechange4'], 822, 500)
                self._paste(canvas, self.tpls['stagechange2'], 801, 404)
                self._paste(canvas, self.tpls['stagechange3'], 789, 448)
            elif state['phase'] == 'map_stage1_closed':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
            elif state['phase'] == 'map_stage30':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
                self._paste(canvas, self.tpls['30s_map'], 113, 128)
            helper.img = canvas
            return helper

        helper.snap = snap
        ok = self.bot._goto_main_stage_target(
            helper, 1, ('bin/pic/30s.png', 'bin/pic/30s_map.png'),
            area_pic='bin/pic/stagechange3.png',
            scale_tpl='bin/pic/30s.png', scales=(0.78, 0.85, 1.15),
            swipe_pattern=((480, 150, 480, 420), (220, 270, 680, 270)),
            max_loop=20,
        )
        self.assertTrue(ok)
        self.assertEqual(state['phase'], 'map_stage30')
        # Selected STAGE 1 once instead of reopening STAGE CHANGE on every swipe iteration
        self.assertEqual(sum(1 for e in events if e[0] == 'tap' and 740 <= e[1] <= 840 and 425 <= e[2] <= 470), 1)
        self.assertEqual(state['swipes'], 2)

    def test_goto_stage150_uses_stage100_dropdown_and_scaled_fallback(self):
        state = {'phase': 'map_other', 'swipes': 0}
        events = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                events.append(('tap', x, y))
                if state['phase'] == 'map_other' and 755 <= x <= 885 and 485 <= y <= 515:
                    state['phase'] = 'dropdown_open'
                elif state['phase'] == 'dropdown_open' and 755 <= x <= 845 and 385 <= y <= 420:
                    state['phase'] = 'map_stage100'
            elif len(parts) >= 6 and parts[0] == 'input' and parts[1] == 'swipe':
                state['swipes'] += 1
                events.append(('swipe', int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5])))
                if state['phase'] == 'map_stage100' and state['swipes'] >= 2:
                    state['phase'] = 'map_stage150_scaled'
            return ''

        dv = types.SimpleNamespace(serial='mainstage-150-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 80, dtype=self.np.uint8)
            if state['phase'] in {'map_other', 'map_stage100'}:
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
            elif state['phase'] == 'dropdown_open':
                self._paste(canvas, self.tpls['stagechange4'], 822, 500)
                self._paste(canvas, self.tpls['stagechange2'], 801, 404)
                self._paste(canvas, self.tpls['stagechange3'], 789, 448)
            elif state['phase'] == 'map_stage150_scaled':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
                tpl150 = self.tpls['150s']
                scaled = self.cv2.resize(
                    tpl150,
                    (int(round(tpl150.shape[1] * 0.72)), int(round(tpl150.shape[0] * 0.72))),
                    interpolation=self.cv2.INTER_AREA,
                )
                self._paste(canvas, scaled, 320, 210)
            helper.img = canvas
            return helper

        helper.snap = snap
        ok = self.bot._goto_main_stage_target(
            helper, 1, ('bin/pic/150s.png',),
            area_pic='bin/pic/stagechange2.png',
            scale_tpl='bin/pic/150s.png', scales=(0.50, 0.72, 0.85, 1.15),
            swipe_pattern=((480, 150, 480, 410), (220, 270, 720, 270)),
            max_loop=20,
        )
        self.assertTrue(ok)
        self.assertEqual(state['phase'], 'map_stage150_scaled')
        # Must NOT tap empty space above STAGE 100 (old buggy y=355)
        self.assertFalse(any(e[0] == 'tap' and e[2] < 380 for e in events))

    def test_play_main_stage_clicks_zoomed_30_clears_bonus_modals_and_returns_to_map(self):
        state = {'phase': 'map_stage30'}
        taps = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                taps.append((x, y))
                if state['phase'] == 'map_stage30' and 90 <= x <= 135 and 110 <= y <= 145:
                    state['phase'] = 'stage_info'
                elif state['phase'] == 'stage_info' and 430 <= x <= 530 and 390 <= y <= 450:
                    state['phase'] = 'team_ready'
                elif state['phase'] == 'team_ready' and 420 <= x <= 540 and 410 <= y <= 470:
                    state['phase'] = 'battle'
                elif state['phase'] == 'battle' and x == 47 and y == 46:
                    state['phase'] = 'win_banner'
                elif state['phase'] == 'win_banner' and 430 <= x <= 530 and 390 <= y <= 450:
                    state['phase'] = 'bonus_stop'
                elif state['phase'] == 'bonus_stop' and 430 <= x <= 530 and 390 <= y <= 450:
                    state['phase'] = 'bonus_ok'
                elif state['phase'] == 'bonus_ok' and 430 <= x <= 530 and 390 <= y <= 450:
                    state['phase'] = 'map_done'
            return ''

        dv = types.SimpleNamespace(serial='play-30-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 90, dtype=self.np.uint8)
            if state['phase'] == 'map_stage30':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
                self._paste(canvas, self.tpls['30s_map'], 113, 128)
            elif state['phase'] == 'stage_info':
                self._paste(canvas, self.tpls['next'], 480, 420)
            elif state['phase'] == 'team_ready':
                self._paste(canvas, self.tpls['start'], 480, 440)
            elif state['phase'] == 'battle':
                self._paste(canvas, self.tpls['playstage'], 880, 60)
            elif state['phase'] == 'win_banner':
                self._paste(canvas, self.tpls['win'], 480, 420)
            elif state['phase'] == 'bonus_stop':
                self._paste(canvas, self.tpls['stopclearbonus'], 480, 420)
            elif state['phase'] == 'bonus_ok':
                self._paste(canvas, self.tpls['stopclearbonus2'], 480, 420)
            elif state['phase'] == 'map_done':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
                self._paste(canvas, self.tpls['30s_map'], 113, 128)
            helper.img = canvas
            return helper

        helper.snap = snap
        ok = self.bot._play_main_stage(
            helper, 1, ('bin/pic/30s.png', 'bin/pic/30s_map.png'),
            scale_tpl='bin/pic/30s.png', scales=(0.78, 0.85, 1.15), max_loop=30,
        )
        self.assertTrue(ok)
        self.assertEqual(state['phase'], 'map_done')
        self.assertIn((113, 128), taps)

    def test_claim_main_mission_rewards_opens_menu_dismisses_pass_and_claims_all_tabs(self):
        state = {'phase': 'map_150', 'daily_gets': 1, 'special_gets': 3, 'special_scroll_gets': 1, 'tab': 'DAILY'}
        events = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                events.append(('tap', x, y))
                if state['phase'] == 'map_150' and 890 <= x <= 940 and 25 <= y <= 65:
                    state['phase'] = 'menu_open'
                elif state['phase'] == 'menu_open' and 855 <= x <= 945 and 155 <= y <= 245:
                    state['phase'] = 'pass_popup'
                elif state['phase'] == 'pass_popup' and 450 <= x <= 510 and 475 <= y <= 520:
                    state['phase'] = 'mission_screen'
                elif state['phase'] == 'reward_modal' and 450 <= x <= 510 and 300 <= y <= 460:
                    state['phase'] = 'mission_screen'
                elif state['phase'] == 'mission_screen':
                    if 160 <= x <= 300 and 65 <= y <= 110:
                        state['tab'] = 'DAILY'
                    elif 320 <= x <= 460 and 65 <= y <= 110:
                        state['tab'] = 'WEEKLY'
                    elif 480 <= x <= 620 and 65 <= y <= 110:
                        state['tab'] = 'SPECIAL'
                    elif 745 <= x <= 825 and 135 <= y <= 430:
                        if state['tab'] == 'DAILY' and state['daily_gets'] > 0:
                            state['daily_gets'] -= 1
                            state['phase'] = 'reward_modal'
                        elif state['tab'] == 'SPECIAL' and state['special_gets'] > 0:
                            state['special_gets'] -= 1
                            state['phase'] = 'reward_modal'
                        elif state['tab'] == 'SPECIAL_SCROLLED' and state['special_scroll_gets'] > 0:
                            state['special_scroll_gets'] -= 1
                            state['phase'] = 'reward_modal'
            elif len(parts) >= 6 and parts[0] == 'input' and parts[1] == 'swipe':
                events.append(('swipe', int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5])))
                if state['phase'] == 'mission_screen' and state['tab'] == 'SPECIAL':
                    state['tab'] = 'SPECIAL_SCROLLED'
            return ''

        dv = types.SimpleNamespace(serial='mission-claim-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 85, dtype=self.np.uint8)
            if state['phase'] == 'map_150':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
            elif state['phase'] == 'menu_open':
                self._paste(canvas, self.tpls['stagechange'], 821, 499)
                self._paste(canvas, self.tpls['menu_mission'], 901, 199)
            elif state['phase'] == 'pass_popup':
                self._paste(canvas, self.tpls['passend'], 566, 439)
                self._paste(canvas, self.tpls['ok1'], 477, 497)
            elif state['phase'] == 'reward_modal':
                self._paste(canvas, self.tpls['ok1'], 480, 380)
            elif state['phase'] == 'mission_screen':
                self._paste(canvas, self.tpls['pass3'], 178, 28)
                if state['tab'] in {'SPECIAL', 'SPECIAL_SCROLLED'}:
                    self._paste(canvas, self.tpls['SM'], 547, 80)
                if state['tab'] == 'DAILY' and state['daily_gets'] > 0:
                    self._paste(canvas, self.tpls['get'], 785, 269)
                elif state['tab'] == 'SPECIAL' and state['special_gets'] > 0:
                    for idx in range(state['special_gets']):
                        self._paste(canvas, self.tpls['get'], 785, 162 + idx * 118)
                elif state['tab'] == 'SPECIAL_SCROLLED' and state['special_scroll_gets'] > 0:
                    self._paste(canvas, self.tpls['get'], 785, 399)
            helper.img = canvas
            return helper

        helper.snap = snap
        ok = self.bot._claim_main_mission_rewards(helper, 1, max_loop=40)
        self.assertTrue(ok)
        self.assertEqual(state['daily_gets'], 0)
        self.assertEqual(state['special_gets'], 0)
        self.assertEqual(state['special_scroll_gets'], 0)
        self.assertEqual(state['tab'], 'SPECIAL_SCROLLED')

    def test_claim_mission_skips_line_login_reward_row_and_blacklists_passok_popup(self):
        # Row 1: LINE login 3 times reward (must be skipped without ever tapping GET at y=162)
        # Row 2: Valid claimable GET (y=280) -> claims cleanly
        # Row 3: Unrecognized row GET (y=399) triggering passok.png -> dismissed once & blacklisted (no loop)
        state = {'phase': 'mission_screen', 'tab': 'DAILY', 'row2_valid': True, 'row3_clicks': 0}
        events = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                events.append(('tap', x, y))
                if state['phase'] == 'passok_modal' and 450 <= x <= 510 and 300 <= y <= 460:
                    state['phase'] = 'mission_screen'
                elif state['phase'] == 'reward_modal' and 450 <= x <= 510 and 300 <= y <= 460:
                    state['phase'] = 'mission_screen'
                elif state['phase'] == 'mission_screen':
                    if 160 <= x <= 300 and 65 <= y <= 110:
                        state['tab'] = 'DAILY'
                    elif 320 <= x <= 460 and 65 <= y <= 110:
                        state['tab'] = 'WEEKLY'
                    elif 480 <= x <= 620 and 65 <= y <= 110:
                        state['tab'] = 'SPECIAL'
                    elif 745 <= x <= 825 and state['tab'] == 'SPECIAL':
                        if 240 <= y <= 320 and state['row2_valid']:
                            state['row2_valid'] = False
                            state['phase'] = 'reward_modal'
                        elif 360 <= y <= 440:
                            state['row3_clicks'] += 1
                            state['phase'] = 'passok_modal'
            elif len(parts) >= 6 and parts[0] == 'input' and parts[1] == 'swipe':
                if state['phase'] == 'mission_screen' and state['tab'] == 'SPECIAL':
                    state['tab'] = 'SPECIAL_SCROLLED'
            return ''

        dv = types.SimpleNamespace(serial='skip-line-login-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 85, dtype=self.np.uint8)
            if state['phase'] == 'passok_modal':
                self._paste(canvas, self.tpls['passok'], 480, 220)
                self._paste(canvas, self.tpls['ok1'], 480, 395)
            elif state['phase'] == 'reward_modal':
                self._paste(canvas, self.tpls['ok1'], 480, 380)
            elif state['phase'] == 'mission_screen':
                self._paste(canvas, self.tpls['pass3'], 178, 28)
                if state['tab'] in {'SPECIAL', 'SPECIAL_SCROLLED'}:
                    self._paste(canvas, self.tpls['SM'], 547, 80)
                if state['tab'] == 'SPECIAL':
                    # Row 1: Log in to LINE Rangers 3 times + red CLEAR seal -> NEVER click y=162
                    self._paste(canvas, self.tpls['pass_clear_badge'], 369, 167)
                    self._paste(canvas, self.tpls['pass_line_login'], 541, 140)
                    self._paste(canvas, self.tpls['get'], 785, 162)
                    if state['row2_valid']:
                        self._paste(canvas, self.tpls['get'], 785, 280)
                    # Row 3: stays visible as yellow GET even after clicking once (triggers passok)
                    self._paste(canvas, self.tpls['get'], 785, 399)
            helper.img = canvas
            return helper

        helper.snap = snap
        ok = self.bot._claim_main_mission_rewards(helper, 1, max_loop=30)
        self.assertTrue(ok)
        self.assertFalse(any(e[0] == 'tap' and 120 <= e[2] <= 210 and e[1] >= 700 for e in events))
        self.assertFalse(state['row2_valid'])
        self.assertEqual(state['row3_clicks'], 1)

    def test_loginR_play30_100_150_runs_full_sequence_end_to_end(self):
        dv = types.SimpleNamespace(serial='full-sequence-test', shell=lambda cmd: '')
        self.mock_adb_client.return_value.device.return_value = dv
        call_log = []

        def fake_goto(target_self, t, bot_num, stage_pics, area_pic=None, initial_area_selected=False, swipe_pattern=(), scale_thresh=0.88, **kwargs):
            call_log.append(('goto', stage_pics, area_pic, initial_area_selected, swipe_pattern, scale_thresh))
            return True

        def fake_play(target_self, t, bot_num, stage_pics, speed_pic=None, **kwargs):
            call_log.append(('play', stage_pics, speed_pic))
            return True

        def fake_mission(target_self, t, bot_num, **kwargs):
            call_log.append(('mission', bot_num))
            return True

        with mock.patch.object(type(self.bot), '_goto_main_stage_target', fake_goto), \
             mock.patch.object(type(self.bot), '_play_main_stage', fake_play), \
             mock.patch.object(type(self.bot), '_claim_main_mission_rewards', fake_mission):
            result = self.bot.loginR_play30_100_150('127.0.0.1:16416', 1)

        self.assertEqual(result, 'READY_DONE')
        self.assertEqual([(c[0], c[1], c[2]) if c[0] == 'goto' else c for c in call_log], [
            ('goto', ('bin/pic/30s.png', 'bin/pic/30s_map.png'), 'bin/pic/stagechange3.png'),
            ('play', ('bin/pic/30s.png', 'bin/pic/30s_map.png'), None),
            ('goto', ('bin/pic/100s.png',), 'bin/pic/stagechange2.png'),
            ('play', ('bin/pic/100s.png',), 'bin/pic/speedx23.png'),
            ('goto', ('bin/pic/150s.png',), 'bin/pic/stagechange2.png'),
            ('play', ('bin/pic/150s.png',), 'bin/pic/speedx22.png'),
            ('mission', 1),
        ])
        for idx in (0, 2, 4):
            self.assertFalse(call_log[idx][3])
        self.assertEqual([call_log[0][5], call_log[2][5], call_log[4][5]], [0.88, 0.88, 0.90])
        # Serpentine pattern for 150 climbs upward with left/right coverage and zero horizontal drift
        swipe_150 = call_log[4][4]
        self.assertEqual(sum(x1 - x2 for x1, _, x2, _ in swipe_150), 0)
        self.assertLessEqual(sum(y1 - y2 for _, y1, _, y2 in swipe_150), -600)
        self.assertTrue(any(x2 > x1 for x1, _, x2, _ in swipe_150))
        self.assertTrue(any(x2 < x1 for x1, _, x2, _ in swipe_150))
        self.assertEqual(self.stages[-1], 'เสร็จสิ้น: เล่นด่าน 30 100 150 และรับของ MISSION ครบแล้ว')

    def test_find_stage_node_150_rejects_stage_100_coin_and_matches_stage_150(self):
        canvas_100 = self.np.full((540, 960, 3), 80, dtype=self.np.uint8)
        self._paste(canvas_100, self.tpls['100s'], 298, 265)
        helper = self.tool.tooladb(types.SimpleNamespace(serial='thresh-150', shell=lambda c: ''))
        helper.img = canvas_100
        self.assertIsNone(
            self.bot._find_stage_node(
                helper, ('bin/pic/150s.png',),
                scale_tpl='bin/pic/150s.png', scales=(0.50, 0.72, 0.85, 1.15), scale_thresh=0.90,
            )
        )
        canvas_150 = self.np.full((540, 960, 3), 80, dtype=self.np.uint8)
        self._paste(canvas_150, self.tpls['150s'], 154, 265)
        helper.img = canvas_150
        self.assertEqual(
            self.bot._find_stage_node(
                helper, ('bin/pic/150s.png',),
                scale_tpl='bin/pic/150s.png', scales=(0.50, 0.72, 0.85, 1.15), scale_thresh=0.90,
            ),
            (154, 265),
        )

    def test_loginfast_play30_100_150_combines_login_play_mission_and_loops_queue(self):
        import tempfile
        dv = types.SimpleNamespace(serial='fast-combo-test', shell=mock.Mock(return_value=''))
        self.mock_adb_client.return_value.device.return_value = dv

        with tempfile.TemporaryDirectory() as tmp:
            self.ns['QUEUE_ROOT'] = os.path.join(tmp, 'queue')
            self.ns['OUTPUT_DIR'] = os.path.join(tmp, 'output')
            self.ns['INPUT_DIR'] = os.path.join(tmp, 'input')

            queue_items = [
                ('acct1.xml', 0, False, False),
                ('acct2.xml', 0, False, False),
                ('acct3.xml', 0, False, False),
                (None, 1, False, True),
            ]
            login_outcomes = ['ok', 'fail', 'ok']
            play_outcomes = [True, False]  # acct1 succeeds, acct3 times out mid-stage -> retry INPUT_DIR
            call_trace = []

            def fake_setup(target_self, dv_arg, dev_arg, bot_num, stop_program, process_dir):
                return queue_items.pop(0)

            def fake_login(target_self, t, dv_arg, bot_num, next_file, move_on_login=True, max_loop=150):
                call_trace.append(('login', next_file, move_on_login))
                return login_outcomes.pop(0)

            def fake_play_seq(target_self, t, bot_num):
                call_trace.append(('play_seq', bot_num))
                return play_outcomes.pop(0)

            with mock.patch.object(type(self.bot), '_setup_next_file', fake_setup), \
                 mock.patch.object(type(self.bot), '_run_loginfast_login', fake_login), \
                 mock.patch.object(type(self.bot), '_run_play30_100_150_sequence', fake_play_seq):
                result = self.bot.loginfast_play30_100_150('127.0.0.1:16416', 1)

        self.assertEqual(result, 'READY_DONE')
        self.assertEqual(call_trace, [
            ('login', 'acct1.xml', False),
            ('play_seq', 1),
            ('login', 'acct2.xml', False),
            ('login', 'acct3.xml', False),
            ('play_seq', 1),
        ])
        self.assertEqual(self.moved_files, [
            ('acct1.xml', os.path.join(self.ns['OUTPUT_DIR'], 'login_success')),
            ('acct2.xml', os.path.join(self.ns['OUTPUT_DIR'], 'login_fail')),
            ('acct3.xml', self.ns['INPUT_DIR']),
        ])
        self.assertEqual(len(self.notifications), 1)
        # Must use check_retry_play2 so watchdog does not match main.png and kick back to lobby
        self.ns['start_bot_watchdog'].assert_called_once_with(
            self.ns['checkretry'].check_retry_play2, dv, name="BOT"
        )

    def test_run_loginfast_login_dismisses_unlock_advent_popup_and_succeeds(self):
        state = {'phase': 'unlock_advent'}
        events = []

        def shell(cmd):
            parts = cmd.split()
            if len(parts) >= 4 and parts[0] == 'input' and parts[1] == 'tap':
                x, y = int(parts[2]), int(parts[3])
                events.append(('tap', x, y))
                if state['phase'] == 'unlock_advent' and 735 <= x <= 760 and 105 <= y <= 130:
                    state['phase'] = 'lobby'
            return ''

        dv = types.SimpleNamespace(serial='unlock-advent-test', shell=shell)
        helper = self.tool.tooladb(dv)

        def snap():
            canvas = self.np.full((540, 960, 3), 80, dtype=self.np.uint8)
            if state['phase'] == 'unlock_advent':
                self._paste(canvas, self.tpls['unlock_advent'], 479, 273)
            elif state['phase'] == 'lobby':
                self._paste(canvas, self.tpls['mainstate'], 477, 158)
            helper.img = canvas
            return helper

        helper.snap = snap
        result = self.bot._run_loginfast_login(
            helper, dv, 1, 'acct_adv.xml', move_on_login=False, max_loop=5
        )
        self.assertEqual(result, 'ok')
        self.assertEqual(state['phase'], 'lobby')
        self.assertEqual(events, [('tap', 747, 116)])

        cr = load_source('src/automation/checkretry.py', {
            'tooladb': self.tool,
            'cv2': self.cv2,
            '_get_template': self.imaging._get_template,
            'bot_sleep': mock.Mock(),
        })
        self.assertIn(('tap', 'bin/pic/unlock_advent.png', 747, 116), cr.checkretry._ACTIONS_NORMAL)
        self.assertIn(('tap', 'bin/pic/unlock_advent.png', 747, 116), cr.checkretry._ACTIONS_2)


class ProxyBridgeTests(unittest.TestCase):
    def _load_proxy_bridge(self, tmp_dir):
        cfg = types.SimpleNamespace(
            IN_BOT_PROCESS=False,
            _ADB_PATH='adb',
            PROXY_CONFIG_PATH=os.path.join(tmp_dir, 'proxy.ini'),
            PROXY_LIST_PATH=os.path.join(tmp_dir, 'proxy.txt'),
            PROXY_RUNTIME_PATH=os.path.join(tmp_dir, 'proxy_runtime.json'),
            INTERNAL_SERVER_URL='http://127.0.0.1:0/devices',
            _no_window=lambda: None,
        )
        pb = load_source('src/automation/proxy_bridge.py', {'src.config': cfg})
        pb.config = cfg
        return pb, cfg

    def test_parse_proxy_formats_and_credential_masking(self):
        with tempfile.TemporaryDirectory() as tmp:
            pb, _ = self._load_proxy_bridge(tmp)
            text = (
                "# comment\n"
                "; semicolon comment\n"
                "1.2.3.4:8080\n"
                "5.6.7.8:3128:usr1:p:ss1\n"
                "http://alice:sec%40ret@9.9.9.9:8000\n"
                "https://10.0.0.1:8443\n"
                "socks5://bob:pw@11.22.33.44:1080\n"
                "socks5h://12.12.12.12:1081\n"
                "invalid_line\n"
                "1.2.3.4:99999\n"
            )
            specs = pb.parse_proxy_list(text)
            self.assertEqual(len(specs), 6)
            self.assertEqual((specs[0].scheme, specs[0].host, specs[0].port, specs[0].user), ('http', '1.2.3.4', 8080, ''))
            self.assertEqual((specs[1].scheme, specs[1].host, specs[1].port, specs[1].user, specs[1].password),
                             ('http', '5.6.7.8', 3128, 'usr1', 'p:ss1'))
            self.assertEqual((specs[2].scheme, specs[2].user, specs[2].password), ('http', 'alice', 'sec@ret'))
            self.assertEqual(specs[3].scheme, 'https')
            self.assertEqual((specs[4].scheme, specs[4].user, specs[4].password), ('socks5', 'bob', 'pw'))
            self.assertEqual(specs[5].scheme, 'socks5')
            self.assertNotIn('sec@ret', specs[2].display())
            self.assertIn('***@9.9.9.9:8000', specs[2].display())

    def test_device_bridge_forwards_http_connect_and_socks5_and_sni_tls(self):
        import base64
        import select
        import socket
        import struct

        with tempfile.TemporaryDirectory() as tmp:
            pb, _ = self._load_proxy_bridge(tmp)

            # 1) Loopback echo server acting as target destination
            echo_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            echo_srv.bind(('127.0.0.1', 0))
            echo_srv.listen(8)
            echo_port = echo_srv.getsockname()[1]
            stop_ev = threading.Event()

            def _pump_pair(a, b):
                try:
                    while not stop_ev.is_set():
                        r, _, _ = select.select([a, b], [], [], 0.2)
                        for s in r:
                            data = s.recv(4096)
                            if not data:
                                return
                            (b if s is a else a).sendall(data)
                except OSError:
                    pass
                finally:
                    for s in (a, b):
                        try:
                            s.close()
                        except OSError:
                            pass

            def _echo_loop():
                while not stop_ev.is_set():
                    try:
                        echo_srv.settimeout(0.2)
                        c, _ = echo_srv.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    def _serve(conn):
                        try:
                            while True:
                                d = conn.recv(4096)
                                if not d:
                                    break
                                conn.sendall(b'ECHO:' + d)
                        except OSError:
                            pass
                        finally:
                            conn.close()
                    threading.Thread(target=_serve, args=(c,), daemon=True).start()

            # 2) Loopback authenticated HTTP CONNECT upstream proxy
            http_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            http_srv.bind(('127.0.0.1', 0))
            http_srv.listen(8)
            http_port = http_srv.getsockname()[1]
            http_seen_targets = []
            want_auth = base64.b64encode(b'u1:p1').decode('ascii')

            def _http_proxy_loop():
                while not stop_ev.is_set():
                    try:
                        http_srv.settimeout(0.2)
                        c, _ = http_srv.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    def _h(conn):
                        hdr = b''
                        while b'\r\n\r\n' not in hdr:
                            hdr += conn.recv(4096)
                        txt = hdr.decode('latin-1')
                        if f'Proxy-Authorization: Basic {want_auth}' not in txt:
                            conn.sendall(b'HTTP/1.1 407 Proxy Auth Required\r\n\r\n')
                            conn.close()
                            return
                        target = txt.splitlines()[0].split(' ')[1]
                        http_seen_targets.append(target)
                        up = socket.create_connection(('127.0.0.1', echo_port), timeout=5)
                        conn.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
                        _pump_pair(conn, up)
                    threading.Thread(target=_h, args=(c,), daemon=True).start()

            # 3) Loopback authenticated SOCKS5 upstream proxy
            s5_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s5_srv.bind(('127.0.0.1', 0))
            s5_srv.listen(8)
            s5_port = s5_srv.getsockname()[1]
            s5_seen_targets = []

            def _s5_loop():
                while not stop_ev.is_set():
                    try:
                        s5_srv.settimeout(0.2)
                        c, _ = s5_srv.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    def _h(conn):
                        ver, nmeth = conn.recv(2)
                        conn.recv(nmeth)
                        conn.sendall(b'\x05\x02')  # username/password
                        aver, ul = conn.recv(2)
                        usr = conn.recv(ul).decode('utf-8')
                        pl = conn.recv(1)[0]
                        pwd = conn.recv(pl).decode('utf-8')
                        if (usr, pwd) != ('suser', 'spass'):
                            conn.sendall(b'\x01\x01')
                            conn.close()
                            return
                        conn.sendall(b'\x01\x00')
                        hdr = conn.recv(4)
                        atyp = hdr[3]
                        if atyp == 0x01:
                            host = socket.inet_ntoa(conn.recv(4))
                        else:
                            ln = conn.recv(1)[0]
                            host = conn.recv(ln).decode('utf-8')
                        port = struct.unpack('!H', conn.recv(2))[0]
                        s5_seen_targets.append((host, port))
                        up = socket.create_connection(('127.0.0.1', echo_port), timeout=5)
                        conn.sendall(b'\x05\x00\x00\x01\x7f\x00\x00\x01' + struct.pack('!H', echo_port))
                        _pump_pair(conn, up)
                    threading.Thread(target=_h, args=(c,), daemon=True).start()

            for fn in (_echo_loop, _http_proxy_loop, _s5_loop):
                threading.Thread(target=fn, daemon=True).start()

            active_proxy = [pb.ProxySpec('http', '127.0.0.1', http_port, 'u1', 'p1')]
            bridge = pb._DeviceBridge('127.0.0.1:16416', 0, lambda: active_proxy[0])
            bport = bridge.start()

            def _cleanup():
                stop_ev.set()
                bridge.stop()
                for s in (echo_srv, http_srv, s5_srv):
                    try:
                        s.close()
                    except OSError:
                        pass
            self.addCleanup(_cleanup)

            # Case A: Android CONNECT -> HTTP upstream proxy
            with socket.create_connection(('127.0.0.1', bport), timeout=5) as cli:
                cli.sendall(f'CONNECT game.line.example:{echo_port} HTTP/1.1\r\nHost: x\r\n\r\n'.encode('ascii'))
                resp = cli.recv(4096)
                self.assertIn(b'200 Connection Established', resp)
                cli.sendall(b'ping-http')
                self.assertEqual(cli.recv(4096), b'ECHO:ping-http')

            # Case B: Rotate to SOCKS5 upstream -> domain ATYP=0x03 remote DNS
            active_proxy[0] = pb.ProxySpec('socks5', '127.0.0.1', s5_port, 'suser', 'spass')
            with socket.create_connection(('127.0.0.1', bport), timeout=5) as cli:
                cli.sendall(f'CONNECT api.line.example:{echo_port} HTTP/1.1\r\nHost: x\r\n\r\n'.encode('ascii'))
                resp = cli.recv(4096)
                self.assertIn(b'200 Connection Established', resp)
                cli.sendall(b'ping-socks5')
                self.assertEqual(cli.recv(4096), b'ECHO:ping-socks5')

            # Case C: Transparent TLS ClientHello with SNI extension (type 0x0000) -> extracts SNI
            sni_name = b'sni.line-apps.example'
            sni_entry = b'\x00' + struct.pack('!H', len(sni_name)) + sni_name
            sni_ext = struct.pack('!HH', 0, len(sni_entry) + 2) + struct.pack('!H', len(sni_entry)) + sni_entry
            hs_body = b'\x03\x03' + (b'\x11' * 32) + b'\x00' + b'\x00\x02\x13\x01' + b'\x01\x00' + struct.pack('!H', len(sni_ext)) + sni_ext
            hs = b'\x01' + len(hs_body).to_bytes(3, 'big') + hs_body
            client_hello = b'\x16\x03\x01' + struct.pack('!H', len(hs)) + hs
            with socket.create_connection(('127.0.0.1', bport), timeout=5) as cli:
                cli.sendall(client_hello)
                got = cli.recv(4096)
                self.assertTrue(got.startswith(b'ECHO:\x16\x03\x01'))

            self.assertEqual(http_seen_targets, [f'game.line.example:{echo_port}'])
            self.assertIn(('api.line.example', echo_port), s5_seen_targets)
            self.assertIn(('sni.line-apps.example', 443), s5_seen_targets)

    def test_rotation_modes_and_bot_reroll_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            pb, _ = self._load_proxy_bridge(tmp)
            pb.save_proxy_settings(
                {'enabled': '1', 'rotation': 'per_reroll', 'route': 'hybrid', 'rotate_url': '0'},
                proxy_list_text='1.1.1.1:8080\nsocks5://2.2.2.2:1080\n3.3.3.3:8080:u:p\n',
            )
            mgr = pb.ProxyManager()
            self.addCleanup(lambda: mgr._ctrl_server and mgr._ctrl_server.shutdown())

            p1 = mgr.rotate_device('127.0.0.1:16416', reason='reroll')
            p2 = mgr.rotate_device('127.0.0.1:16416', reason='reroll')
            p3 = mgr.rotate_device('127.0.0.1:16416', reason='reroll')
            p4 = mgr.rotate_device('127.0.0.1:16416', reason='reroll')
            self.assertEqual([p1.host, p2.host, p3.host, p4.host], ['1.1.1.1', '2.2.2.2', '3.3.3.3', '1.1.1.1'])

            pb.save_proxy_settings({'enabled': '1', 'rotation': 'per_device'})
            d1 = mgr.get_active_proxy('127.0.0.1:16448')
            d2 = mgr.get_active_proxy('127.0.0.1:16480')
            self.assertNotEqual(d1.host, d2.host)

        # Verify bot.py reroll loops invoke _rotate_proxy_step & theme defines tab_proxy
        theme = load_source('src/gui/theme.py', {})
        self.assertEqual(theme.STRINGS['th'].get('tab_proxy'), 'Proxy')
        self.assertEqual(theme.STRINGS['en'].get('tab_proxy'), 'PROXY')
        bot_text = (ROOT / 'src/automation/bot.py').read_text(encoding='utf-8')
        tree = ast.parse(bot_text)
        fn_calls = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in {'_setup_next_file', 'autostart2', 'bot_gen2', 'bot_re_gen'}:
                fn_calls[node.name] = [
                    c.func.attr for c in ast.walk(node)
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                ]
        for fn_name in ('_setup_next_file', 'autostart2', 'bot_gen2', 'bot_re_gen'):
            self.assertIn('_rotate_proxy_step', fn_calls[fn_name])


class GachaReserveTests(unittest.TestCase):
    """104404 must not kill the guest.

    The reroll loop treated every unhandled errorCode as fatal, so a banner that
    answered ``104404`` on ``/gacha/group/reserve`` ended the account after one
    attempt with the wallet untouched (20 -> 20 ruby, 0 pulls). The code is
    either a stale ``gachaId`` or a banner this account cannot use — neither is
    a reason to throw the guest away.
    """

    @staticmethod
    def _resolver():
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('def _resolve_gacha_id')
        end = src.index('\n\n\n', start)
        ns = {}
        exec(src[start:end], ns)          # noqa: S102 - test-local, no I/O
        return ns['_resolve_gacha_id']

    def test_matches_group_and_exact_index(self):
        resolve = self._resolver()
        rows = [
            {"group": "gA", "index": 1, "gacha_id": "idA1"},
            {"group": "gA", "index": 10, "gacha_id": "idA10"},
            {"group": "gB", "index": 1, "gacha_id": "idB1"},
        ]
        self.assertEqual(resolve(rows, "gA", 1), "idA1")
        # index 10 must not be shadowed by index 1
        self.assertEqual(resolve(rows, "gA", 10), "idA10")
        self.assertEqual(resolve(rows, "gB", 1), "idB1")

    def test_unknown_banner_returns_empty(self):
        resolve = self._resolver()
        rows = [{"group": "gA", "index": 1, "gacha_id": "idA1"}]
        self.assertEqual(resolve(rows, "gZ", 1), "")
        self.assertEqual(resolve(rows, "gA", 99), "")
        self.assertEqual(resolve(None, "gA", 1), "")

    def test_pull_loop_handles_104404_without_stopping_guest(self):
        """The reserve branch must refresh once, then skip the banner."""
        text = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        self.assertIn('104404', text, 'the 104404 branch went missing')
        # the two-strike refresh/skip must not set stop_guest
        start = text.index('if "104404" in msg:')
        branch = text[start:start + 1400]
        self.assertIn('banner_dead[0] += 1', branch)
        self.assertIn('continue', branch)
        self.assertNotIn('stop_guest = True', branch)
        # and the "banner dead" path must explicitly keep the guest
        out_none = text[text.index('if out is None:'):]
        gate = out_none[:out_none.index('pulls_done += 1')]
        skip = gate[gate.index('elif banner_dead[0] >= 2:'):gate.index('else:')]
        self.assertNotIn('stop_guest = True', skip)
        # The skip path must also clear final_error, otherwise a single-banner
        # chain ends with 0 pulls and untouched rubies but is still marked error.
        self.assertIn('final_error = None', skip)

    def test_ticket_probe_falls_back_to_ruby_on_104404(self):
        """If tickets are available, probe the banner; a 104404 switches to ruby.

        Hard-disabling tickets for every banner whose catalogue says needTicket=0
        made the 7-day P_GACHA ticket unusable.  The real signal is the server's
        answer: 104404 while paying by ticket means "this banner doesn't take
        tickets", so we should try rubies once instead of skipping the banner.
        """
        text = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = text.index('if ticket_exhausted or bal_tk is None or bal_tk <= 0:')
        end = text.index('can_ruby = (price_rb == 0', start)
        block = text[start:end]
        # No longer hard-block ticket probes for ruby-only catalogue rows.
        self.assertNotIn('price_known and price_tk == 0', block)
        # 104404 branch must switch from ticket to ruby and keep looping.
        branch_start = text.index('if "104404" in msg:')
        branch_end = text.index('if out is None:', branch_start)
        branch = text[branch_start:branch_end]
        self.assertIn('want_ticket = False', branch)
        self.assertIn('ticket_exhausted = True', branch)
        self.assertIn('continue', branch)
        # Explicit ticket-only mode should still refuse the fallback.
        self.assertIn('b_pay != "ticket"', branch)


class SevendaysClaimTests(unittest.TestCase):
    """The 7-day quest claim must address rewards by day, not by list index.

    Live traffic proved `/attendance/0` answers 120901 "condition 0" while
    `/attendance/1` pays day 1, so a 0-based index silently claimed nothing
    and every guest finished the quest with an empty reward list.
    """

    def _fake_api(self, event):
        calls = []

        class Fake:
            def login(self):
                return None

            def sevendays_list(self):
                return [event]

            def sevendays_claim_attendance(self, seq, day):
                calls.append(("attendance", seq, day))
                return {"missionType": "attendant", "missionCondition": day,
                        "missionRewards": [{"rewardType": "P_GACHA",
                                            "code": "ni-06", "amount": 5}]}

            def sevendays_claim_daily(self, seq, mday, mtype, sn):
                calls.append(("daily", seq, mday, mtype, sn))
                return {"missionType": mtype,
                        "missionRewards": [{"rewardType": "COIN",
                                            "code": "ni-01", "amount": 100}]}

            def sevendays_claim_final(self, seq):
                calls.append(("final", seq))
                return {"missionRewards": [{"rewardType": "UNIT",
                                            "code": "u2034u-sally", "amount": 20}]}

        return Fake(), calls

    def _event(self, **over):
        ev = {
            "seq": 18,
            "currentContinuousDay": 1,
            "finalMissionComplete": False,
            "receiveFinalReward": False,
            "allMissionRewardReceived": False,
            "playerAttendanceMissions": [
                {"missionType": "attendant", "missionCondition": 1,
                 "missionComplete": True, "receiveReward": False},
                {"missionType": "attendant", "missionCondition": 2,
                 "missionComplete": False, "receiveReward": False},
            ],
            "playerDailyMissions": [
                {"day": 1, "detail": [
                    {"missionType": "daily_complete", "missionObject": "1",
                     "missionComplete": False, "receiveReward": False},
                    {"missionType": "user_level", "missionObject": None,
                     "missionComplete": True, "receiveReward": False},
                ]},
            ],
        }
        ev.update(over)
        return ev

    def _run(self, event):
        from lgrgs_api.flows import runner
        fake, calls = self._fake_api(event)
        out = runner.sevendays.__wrapped__(fake) if hasattr(
            runner.sevendays, "__wrapped__") else None
        return out, calls

    def test_attendance_uses_day_number_not_index(self):
        from lgrgs_api.flows import runner
        event = self._event()
        fake, calls = self._fake_api(event)
        orig_run = runner._run
        runner._run = lambda name, fn, directory=None, proxy=None: fn(fake)
        try:
            out = runner.sevendays("x", claim=True)
        finally:
            runner._run = orig_run
        att = [c for c in calls if c[0] == "attendance"]
        # day 1 is complete -> claimed as day 1; day 2 is not complete -> skipped
        self.assertEqual(att, [("attendance", 18, 1)])
        self.assertEqual(out["claimed_ok"], 2)  # attendance + one daily
        codes = {(r["type"], r["code"]) for r in out["rewards"]}
        self.assertIn(("P_GACHA", "ni-06"), codes)
        self.assertIn(("COIN", "ni-01"), codes)

    def test_daily_uses_mission_object_as_sn(self):
        from lgrgs_api.flows import runner
        event = self._event()
        fake, calls = self._fake_api(event)
        orig_run = runner._run
        runner._run = lambda name, fn, directory=None, proxy=None: fn(fake)
        try:
            runner.sevendays("x", claim=True)
        finally:
            runner._run = orig_run
        daily = [c for c in calls if c[0] == "daily"]
        # only the completed row is sent, and missionObject=None becomes "0"
        self.assertEqual(daily, [("daily", 18, 1, "user_level", "0")])

    def test_final_only_claimed_when_complete(self):
        from lgrgs_api.flows import runner
        orig_run = runner._run
        for ready, expect in ((False, 0), (True, 1)):
            event = self._event(finalMissionComplete=ready)
            fake, calls = self._fake_api(event)
            runner._run = lambda name, fn, directory=None, proxy=None: fn(fake)
            try:
                runner.sevendays("x", claim=True)
            finally:
                runner._run = orig_run
            self.assertEqual(len([c for c in calls if c[0] == "final"]), expect)


class StatusTicketTests(unittest.TestCase):
    """`/player/item` must be asked for premium tickets, or the total is short."""

    def test_playerditem_requests_premium_tickets(self):
        text = (ROOT / 'lgrgs_api' / 'client' / 'api.py').read_text(encoding='utf-8')
        start = text.index('def player_item(')
        block = text[start:text.index('def player_units_equip(', start)]
        self.assertIn('"pGacha": "true"', block,
                      'pGacha=false hides premiumGachaTicketItems from status()')

    def test_status_sums_tickets_by_item_type(self):
        """The ticket total must survive weird key names without double-counting amount + freeAmount."""
        from lgrgs_api.flows import runner
        item = {
            "premiumGachaTicketItems": [
                {"itemType": "P_GACHA", "amount": 5, "freeAmount": 5, "paidAmount": 0},
            ],
            "someOtherBucket": [
                {"itemType": "CLS_GACHA", "freeAmount": 6, "paidAmount": 4},
                {"itemType": "ET_GACHA", "amount": 7, "freeAmount": 7},
            ],
            "notAList": "ignore",
        }
        totals = runner._ticket_totals(item)
        self.assertEqual(totals, {"premium": 5, "classic": 10, "event": 7})

    def test_gacha_info_prices_reads_display_and_payable_fields(self):
        """Live /gacha/info puts ticket prices in display*/ticketPayableCost, not needTicket."""
        from lgrgs_api.flows import runner
        ultra = runner._gacha_info_prices({
            "gachaType": "RUBY", "needRuby": 50, "displayRubyPrice": 50,
            "needTicket": 0, "ticketPayableType": "TICKET", "ticketPayableCost": 5,
            "displayTicketPrice": 5,
        })
        self.assertEqual(ultra, {"gacha_type": "RUBY", "ruby": 50, "ticket": 5, "ticket_kind": "premium"})

        multi = runner._gacha_info_prices({
            "gachaType": "RUBY", "needRuby": 50, "displayRubyPrice": 300,
            "needTicket": 0, "ticketPayableType": "NONE", "displayTicketPrice": 0,
        })
        self.assertEqual(multi, {"gacha_type": "RUBY", "ruby": 300, "ticket": 0, "ticket_kind": ""})

        event = runner._gacha_info_prices({
            "gachaType": "EVENT_TICKET", "needRuby": 0, "displayRubyPrice": 0,
            "needEventTicket": 1, "displayEventTicketPrice": 1,
        })
        self.assertEqual(event, {"gacha_type": "EVENT_TICKET", "ruby": 0, "ticket": 1, "ticket_kind": "event"})


class ResourceTimestampRecoveryTests(unittest.TestCase):
    """HTTP 513 (stale resource-timestamp) must auto-advance and retry immediately."""

    def test_default_resource_timestamp_is_fresh_and_513_retries_with_server_ts(self):
        from lgrgs_api.client.api import LgrgsApi, DEFAULT_RESOURCE_TIMESTAMP
        api = LgrgsApi(resource_timestamp=DEFAULT_RESOURCE_TIMESTAMP, min_interval=0)
        seen_headers = []

        class FakeResp:
            def __init__(self, status_code, body, headers=None):
                self.status_code = status_code
                self._body = body
                self.headers = headers or {}
                self.text = str(body)

            def json(self):
                return self._body

        future_ts = max(DEFAULT_RESOURCE_TIMESTAMP, int(time.time() * 1000)) + 50000
        responses = [
            FakeResp(513, {"errorCode": 513, "timestamp": future_ts}, {"timestamp": str(future_ts)}),
            FakeResp(200, {"result": {"ok": True}}, {"timestamp": str(future_ts)}),
        ]

        def fake_request(method, url, **kwargs):
            seen_headers.append(dict(kwargs.get("headers") or {}))
            return responses.pop(0)

        api.session.request = fake_request
        res = api.call("POST", "/giftbox/gift/receive/all", json_body={})
        self.assertEqual(res, {"ok": True})
        self.assertEqual(len(seen_headers), 2)
        self.assertEqual(int(seen_headers[0]["resource-timestamp"]), DEFAULT_RESOURCE_TIMESTAMP)
        self.assertGreaterEqual(int(seen_headers[1]["resource-timestamp"]), future_ts)

    def test_persist_preserves_refresh_token_and_device_id(self):
        from lgrgs_api.flows import runner, session as store
        from lgrgs_api.client.api import LgrgsApi, LoginResult
        with tempfile.TemporaryDirectory() as tmp:
            acc = store.Account(
                name="tok_keep",
                cookies={"LF_AC": "old", "cc": "cc1"},
                refresh_user_token="ref-secret-123",
                device_id="dev-abc-456",
            )
            api = LgrgsApi()
            api.load_cookies({"LF_AC": "rotated", "cc": "cc1"})
            api.login_result = LoginResult(
                user_key="u1", mid="m1", rsn="r1", user_type="GUEST",
                level=3, ruby=26, coin=500, token="t1",
            )
            runner._PERSISTED.pop("tok_keep", None)
            runner._persist("tok_keep", api, acc, tmp)
            loaded = store.load("tok_keep", tmp)
            self.assertEqual(loaded.refresh_user_token, "ref-secret-123")
            self.assertEqual(loaded.device_id, "dev-abc-456")
            self.assertEqual(loaded.cookies.get("LF_AC"), "rotated")

    def test_reroll_order_lv3_then_7day_then_giftbox(self):
        text = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = text.index('if claim_first:')
        end = text.index('# pull loop per guest', start)
        block = text[start:end]
        i_grind = block.index('runner.grind_to_level')
        i_st01 = block.index('stage_code="st01"')
        i_7day = block.index('runner.sevendays(name, claim=True')
        i_first = block.index('runner.trigger_first_login(name, claim_box=False')
        i_gift = block.index('runner.claim_giftbox(name, box_type="gift"')
        self.assertLess(i_grind, i_st01)
        self.assertLess(i_st01, i_7day)
        self.assertLess(i_7day, i_first)
        self.assertLess(i_first, i_gift)

    def test_auto_event_banners_spends_event_tickets_in_all_in_mode(self):
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('def _auto_event_banners')
        end = src.index('\n\n_GACHA_OVERVIEW_LOCK', start)
        ns = {}
        exec(src[start:end], ns)
        fn = ns['_auto_event_banners']

        rows = [
            {"group": "grp_gacha_10", "gacha_id": "g1521", "index": 1, "gacha_type": "RUBY", "ticket": 5},
            {"group": "grp_gacha_16", "gacha_id": "g1515", "index": 1, "gacha_type": "EVENT_TICKET", "ticket": 1},
            {"group": "grp_gacha_16", "gacha_id": "g1516", "index": 2, "gacha_type": "EVENT_TICKET", "ticket": 10},
        ]
        chain = [{"group": "grp_gacha_10", "gacha": "g1521", "index": 1}]
        # All-in with 6 event tickets -> appends grp_gacha_16 idx=1 only (cost 10 unaffordable)
        got = fn(rows, chain, {"premium": 5, "event": 6}, "all", ["u1651e-al"])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["group"], "grp_gacha_16")
        self.assertEqual(got[0]["gacha"], "g1515")
        self.assertEqual(got[0]["index"], 1)
        # All-in with 16 event tickets -> 10-pull (idx=2) first, then 1-pull (idx=1)
        got16 = fn(rows, chain, {"premium": 5, "event": 16}, "all", ["u1651e-al"])
        self.assertEqual([(b["gacha"], b["index"]) for b in got16], [("g1516", 2), ("g1515", 1)])
        # Ruby-only mode -> does not auto-append
        self.assertEqual(fn(rows, chain, {"premium": 5, "event": 6}, "ruby", ["u1651e-al"]), [])
        # Already has grp_gacha_16 -> does not duplicate
        chain2 = chain + [{"group": "grp_gacha_16", "gacha": "g1515", "index": 1}]
        self.assertEqual(fn(rows, chain2, {"premium": 5, "event": 6}, "all", ["u1651e-al"]), [])

    def test_vpn_service_down_detection_and_restart(self):
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('_ROTATE_COOLOFF =')
        end = src.index('\ndef _is_ipban(', start)
        ns = {
            'os': os,
            'threading': __import__('threading'),
            '_random': __import__('random'),
            '_sp': None,
            '_rotate_lock': __import__('threading').Lock(),
            '_last_rotate': [0.0],
            '_recent_locs': [],
            'VPN_CLI': 'expressvpnctl.exe',
            'VPN_LOCATIONS': ['fiji', 'chile', 'iceland'],
            '_vpn_fetch_locations': lambda: None,
            '_pick_next_location': lambda: 'fiji',
        }
        exec(src[start:end], ns)
        self.assertTrue(ns['_vpn_is_service_down']('Timed out after 5 sec'))
        self.assertTrue(ns['_vpn_is_service_down']('Service unavailable'))
        self.assertFalse(ns['_vpn_is_service_down']('server full'))

        calls = []
        restarts = []

        def fake_run(args, timeout=60):
            calls.append(tuple(args))
            if args[0] == 'disconnect':
                return 0, 'Disconnected'
            if args[0] == 'connect' and not restarts:
                return 1, 'Timed out after 5 sec'
            return 0, 'Connected to fiji'

        def fake_restart(log=None):
            restarts.append(True)
            return True

        ns['_vpn_run'] = fake_run
        ns['_vpn_is_connected'] = lambda: True
        ns['_vpn_restart_service'] = fake_restart
        logs = []
        ok = ns['_rotate_ip']('test', wait_sec=0, log=logs.append)
        self.assertTrue(ok)
        self.assertEqual(len(restarts), 1)
        # Should retry same location after service restart, not burn 4 regions
        connect_calls = [c for c in calls if c[0] == 'connect']
        self.assertEqual(connect_calls, [('connect', 'fiji'), ('connect', 'fiji')])

        # Case 2: All 4 connect attempts fail with 'Unable to connect' -> auto deep reset + protocol cycle + retry
        calls2, restarts2, protos2 = [], [], []
        def fake_run2(args, timeout=60):
            calls2.append(tuple(args))
            if args[0] == 'set' and len(args) >= 3 and args[1] == 'protocol':
                protos2.append(args[2])
                return 0, ''
            if args[0] == 'connect':
                if not restarts2:
                    return 1, 'Unable to connect.'
                return 0, 'Connected'
            return 0, ''

        ns['_last_rotate'][0] = 0.0
        ns['_vpn_consecutive_fails'][0] = 0
        ns['_vpn_run'] = fake_run2
        ns['_vpn_is_connected'] = lambda: bool(restarts2)
        ns['_vpn_restart_service'] = lambda log=None, force=False: (restarts2.append(True) or True)
        ok2 = ns['_rotate_ip']('wedged', wait_sec=0, log=logs.append)
        self.assertTrue(ok2)
        self.assertEqual(len(restarts2), 1)
        self.assertEqual(len(protos2), 1)
        self.assertEqual(ns['_vpn_consecutive_fails'][0], 0)

    def test_list_accounts_reads_renamed_hit_files_and_hero_history(self):
        import json, re
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('_ACC_FILE_CACHE:')
        end = src.index('\n# ---------- jobs ----------', start)
        with tempfile.TemporaryDirectory() as tmp:
            hit_dir = os.path.join(tmp, 'HIT')
            norand_dir = os.path.join(tmp, 'NORANDOM')
            checked_dir = os.path.join(tmp, 'CHECKED')
            os.makedirs(hit_dir, exist_ok=True)
            os.makedirs(norand_dir, exist_ok=True)
            # 1) New enriched HIT file with 2 matched heroes (Izuku + Katsuki)
            stem1 = 'Izuku+Katsuki+[20f5d515]+'
            with open(os.path.join(hit_dir, f'{stem1}.json'), 'w', encoding='utf-8') as f:
                json.dump({
                    'name': 'rr_100_001',
                    'uid': '20f5d515',
                    'hit': True,
                    'hit_count': 2,
                    'matched_heroes': [
                        {'code': 'u1794e-iz', 'name': 'Izuku', 'grade': 8},
                        {'code': 'u1795e-ka', 'name': 'Katsuki', 'grade': 8},
                    ],
                    'xml_file': f'{stem1}_LINE_COCOS_PREF_KEY.xml',
                    'level': 3,
                }, f)
            with open(os.path.join(hit_dir, f'{stem1}_LINE_COCOS_PREF_KEY.xml'), 'w', encoding='utf-8') as f:
                f.write('<map/>')
            # 2) Legacy renamed HIT file without matched_heroes in JSON
            stem2 = 'AllMight+Izuku+[abcd1234]+'
            with open(os.path.join(hit_dir, f'{stem2}.json'), 'w', encoding='utf-8') as f:
                json.dump({'name': 'rr_100_002', 'rsn': 'abcd1234', 'level': 3}, f)
            with open(os.path.join(hit_dir, f'{stem2}_LINE_COCOS_PREF_KEY.xml'), 'w', encoding='utf-8') as f:
                f.write('<map/>')
            # 3) Non-HIT account in NORANDOM
            with open(os.path.join(norand_dir, 'rr_100_003.json'), 'w', encoding='utf-8') as f:
                json.dump({'name': 'rr_100_003', 'hit': False, 'level': 3}, f)

            ns = {
                'os': os, 're': re, 'json': json, 'time': __import__('time'),
                'threading': __import__('threading'),
                'ACCOUNTS_DIR': tmp, 'HIT_DIR': hit_dir,
                'NORAND_DIR': norand_dir, 'CHECKED_DIR': checked_dir,
                '_xml_path': lambda n: os.path.join(tmp, f'{n}_LINE_COCOS_PREF_KEY.xml'),
            }
            exec(src[start:end], ns)
            rows = ns['_list_accounts']()
            by_name = {r['name']: r for r in rows}
            self.assertEqual(len(rows), 3)
            self.assertTrue(by_name['rr_100_001']['hit'])
            self.assertEqual(by_name['rr_100_001']['hit_count'], 2)
            self.assertTrue(by_name['rr_100_001']['xml_exists'])
            self.assertEqual(by_name['rr_100_001']['xml_rel'], f'HIT/{stem1}_LINE_COCOS_PREF_KEY.xml')
            # Legacy HIT file parsed from stem
            self.assertTrue(by_name['rr_100_002']['hit'])
            self.assertEqual(by_name['rr_100_002']['hit_count'], 2)
            self.assertEqual([h['name'] for h in by_name['rr_100_002']['matched_heroes']], ['AllMight', 'Izuku'])
            # Miss account
            self.assertFalse(by_name['rr_100_003']['hit'])
            self.assertEqual(by_name['rr_100_003']['hit_count'], 0)

    def test_login_batch_filename_zip_and_missions(self):
        import io, re, zipfile
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('_TK_RB_PREFIX_RE =')
        end = src.index('\ndef _login_run_one(', start)
        ns = {'os': os, 're': re, 'io': io, 'zipfile': zipfile, 'json': __import__('json'),
              'time': __import__('time'), 'uuid': __import__('uuid'),
              'threading': __import__('threading'), 'LOGIN_LOCK': __import__('threading').Lock(),
              'LOGIN_DIR': '', 'LOGIN_DB': '', '_parse_pref_xml': lambda s: None}
        exec(src[start:end], ns)
        fmt = ns['_format_login_xml_name']
        self.assertEqual(fmt('Izuku_[911c282a].xml', 25, 300), '25Tk_300Rb_Izuku_[911c282a].xml')
        # Re-running updates prefix cleanly instead of stacking
        self.assertEqual(fmt('25Tk_300Rb_Izuku_[911c282a].xml', 40, 500), '40Tk_500Rb_Izuku_[911c282a].xml')
        # rename=False keeps original filename
        self.assertEqual(fmt('Izuku.xml', 25, 300, rename=False), 'Izuku.xml')

        # ZIP extraction skips __MACOSX and non-XML files
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, 'w') as zf:
            zf.writestr('a/acc1.xml', '<map/>')
            zf.writestr('__MACOSX/._acc1.xml', 'junk')
            zf.writestr('readme.txt', 'ignore')
        extracted = ns['_login_extract_zip'](zbuf.getvalue())
        self.assertEqual(extracted, [('acc1.xml', '<map/>')])

        # Mission collector picks only completed & unreceived missions
        nos = ns['_collect_claimable_missions']({
            'daily': [
                {'missionNo': 101, 'missionComplete': True, 'receiveReward': False},
                {'missionNo': 102, 'missionComplete': True, 'receiveReward': True},
                {'missionNo': 103, 'missionComplete': False, 'receiveReward': False},
            ]
        })
        self.assertEqual(nos, ['101'])

    def test_team_plan_slots_center_out_and_skips_missing(self):
        import re
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('_SHOWCASE_SLOT_ORDER =')
        end = src.index('\ndef _team_run_one(', start)
        ns = {'os': os, 're': re, 'json': __import__('json'), 'time': __import__('time'),
              'uuid': __import__('uuid'), 'threading': __import__('threading'),
              'TEAM_LOCK': __import__('threading').Lock(), 'TEAM_DIR': '', 'TEAM_DB': '',
              '_parse_pref_xml': lambda s: None}
        exec(src[start:end], ns)
        plan = ns['_team_plan_slots']
        owned = [
            {'invenId': 10, 'unitCode': 'u1794e-iz', 'unitLevel': 1},
            {'invenId': 11, 'unitCode': 'u1794e-iz', 'unitLevel': 80},  # stronger copy
            {'invenId': 12, 'unitCode': 'u1795e-ka', 'unitLevel': 20},
            {'invenId': 13, 'unitCode': 'u1651e-al', 'unitLevel': 10},
        ]
        # Request 4 targets where 'u9999e-missing' does not exist in inventory
        slots, placed, skipped = plan(owned, ['u1794e-iz', 'u9999e-missing', 'u1795e-ka', 'u1651e-al'])
        # 1st matched -> slot 2 (center, strongest copy invenId=11), 2nd -> slot 1, 3rd -> slot 3
        self.assertEqual(slots, {2: '11', 1: '12', 3: '13'})
        self.assertEqual(skipped, ['u9999e-missing'])
        self.assertEqual([(p['slot'], p['invenId']) for p in placed], [(1, '12'), (2, '11'), (3, '13')])
        # Zero matches -> empty slots (account skipped untouched)
        slots0, placed0, skipped0 = plan(owned, ['u9999e-missing'])
        self.assertEqual(slots0, {})
        self.assertEqual(placed0, [])
        self.assertEqual(skipped0, ['u9999e-missing'])

    def test_xml_gacha_splits_hit_and_norandom_and_stops_on_hit(self):
        import json, re, shutil, sys, tempfile, threading, time, types, uuid
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('# ---------- XML Gacha')
        end = src.index('\n# ---------- HTTP ----------', start)

        with tempfile.TemporaryDirectory() as tmp:
            hit_dir = os.path.join(tmp, 'HIT')
            norand_dir = os.path.join(tmp, 'NORANDOM')
            db_path = os.path.join(tmp, '_xml_gacha.json')
            pull_log = []

            class _FakeApi:
                def __init__(self, proxy=None):
                    self.mode = 'hit'
                def load_cookies(self, c):
                    self.mode = 'hit' if c.get('LF_AC') == 'LF_HIT' else 'miss'
                def call(self, method, path):
                    return {'player': {'rsn': 'aa11bb22', 'mid': 'm1', 'level': 3},
                            'rubyBalance': {'total': 600}}
                def player_item(self, **kw):
                    return {}
                def gacha_info(self):
                    return {'gachaGroupResponseList': [{
                        'gachaGroup': {
                            'groupId': 'G1', 'gachaName': 'Banner1',
                            'gachaGroupInfos': [
                                {'gachaId': 'ga1', 'gachaIndex': 1, 'gachaCount': 6, 'gachaType': 'RUBY', 'displayRubyPrice': 300},
                            ],
                        }
                    }, {
                        'gachaGroup': {
                            'groupId': 'G2', 'gachaName': 'Banner2',
                            'gachaGroupInfos': [
                                {'gachaId': 'ga2', 'gachaIndex': 1, 'gachaCount': 6, 'gachaType': 'RUBY', 'displayRubyPrice': 300},
                            ],
                        }
                    }]}
                def gacha_pull(self, gacha_id, group_id, **kw):
                    pull_log.append((self.mode, group_id, gacha_id))
                    units = ['u1794e-iz'] if self.mode == 'hit' else ['u0001e-junk']
                    return types.SimpleNamespace(units=units, used_tickets=0, used_rubies=300)

            fake_api_mod = types.SimpleNamespace(LgrgsApi=_FakeApi, ApiError=RuntimeError)
            fake_cat_mod = types.SimpleNamespace(
                resolve_name=lambda c: {'en': 'Izuku' if c == 'u1794e-iz' else c},
                match_items=lambda units, targets=None, presets=None, min_grade=0: {
                    'checked': [{'code': u, 'name': 'Izuku' if u == 'u1794e-iz' else u} for u in units],
                    'matched': [{'code': 'u1794e-iz', 'name': 'Izuku'}] if 'u1794e-iz' in units else [],
                    'keep': 'u1794e-iz' in units,
                },
            )
            fake_runner = types.SimpleNamespace(
                FAST_POPUP_CODES=(),
                _ticket_totals=lambda item: {'premium': 5, 'classic': 0, 'event': 0},
                _gacha_info_prices=lambda info: {
                    'gacha_type': info.get('gachaType', ''),
                    'ruby': info.get('displayRubyPrice', 0),
                    'ticket': 0, 'ticket_kind': '',
                },
            )

            ns = {
                'os': os, 're': re, 'json': json, 'shutil': shutil, 'time': time,
                'uuid': uuid, 'threading': threading,
                'XML_GACHA_DIR': tmp, 'XML_GACHA_HIT_DIR': hit_dir,
                'XML_GACHA_NORAND_DIR': norand_dir, 'XML_GACHA_DB': db_path,
                '_GACHA_OVERVIEW_CACHE': {'rows': None, 'at': 0.0}, '_GACHA_OVERVIEW_LOCK': threading.Lock(),
                'runner': fake_runner,
                '_parse_pref_xml': lambda txt: {'udid': 'u1', 'nation': 'TH', 'LF_AC': 'LF_HIT' if 'HIT_TOKEN' in txt else 'LF_MISS'},
                '_extract_ruby_balance': lambda h: int((h.get('rubyBalance') or {}).get('total', 0)),
                '_auto_event_banners': lambda *a, **k: [],
                '_resolve_gacha_id': lambda *a, **k: None,
                '_is_ipban': lambda e: False,
                '_is_transient': lambda e: False,
                '_rotate_ip': lambda r: None,
            }
            exec(src[start:end], ns)

            with mock.patch.dict(sys.modules, {
                'lgrgs_api.client.api': fake_api_mod,
                'lgrgs_api.client.catalog': fake_cat_mod,
                'lgrgs_api.client': types.SimpleNamespace(api=fake_api_mod, catalog=fake_cat_mod),
            }):
                r_hit_staged = ns['_xg_stage_xml']('<map>HIT_TOKEN</map>', 'acc_hit.xml')
                r_miss_staged = ns['_xg_stage_xml']('<map>MISS_TOKEN</map>', 'acc_miss.xml')
                opts = {
                    'banners': [
                        {'group': 'G1', 'gacha': 'ga1', 'index': 1, 'targets': ['u1794e-iz'], 'pay': 'all'},
                        {'group': 'G2', 'gacha': 'ga2', 'index': 1, 'targets': ['u1794e-iz'], 'pay': 'all'},
                    ],
                    'targets': ['u1794e-iz'], 'presets': [], 'min_grade': 0,
                    'pay': 'all', 'per_guest': 0, 'keep_rolling': False, 'claim_first': False,
                }
                res_hit = ns['_xg_run_one'](r_hit_staged['id'], opts)
                res_miss = ns['_xg_run_one'](r_miss_staged['id'], opts)

            # HIT stops immediately on Banner 1 (does not roll Banner 2) and files into HIT/
            self.assertEqual([x for x in pull_log if x[0] == 'hit'], [('hit', 'G1', 'ga1')])
            self.assertTrue(res_hit['hit'])
            self.assertEqual(res_hit['bucket'], 'HIT')
            self.assertIn('Izuku+[aa11bb22]+', res_hit['out_filename'])
            self.assertTrue(os.path.isfile(os.path.join(hit_dir, res_hit['out_filename'])))

            # MISS rolls until ruby runs out (2 pulls of 300 = 600) and files into NORANDOM/
            self.assertFalse(res_miss['hit'])
            self.assertEqual(res_miss['bucket'], 'NORANDOM')
            self.assertEqual(res_miss['out_filename'], 'acc_miss.xml')
            self.assertTrue(os.path.isfile(os.path.join(norand_dir, 'acc_miss.xml')))

    def test_auto_discover_rewardable_popup_codes(self):
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from lgrgs_api.flows import runner as _rn

        # Live-like /home/raw payload containing mix of rewardable and non-rewardable popups
        codes, has_list = _rn.extract_rewardable_popup_codes({
            'popupsWOSales': [
                {'seq': 8297, 'rewardable': True, 'ableToReceive': False},
                {'seq': 8260, 'rewardable': False, 'ableToReceive': False},
                {'seq': 8243, 'rewardable': True, 'ableToReceive': False},
                {'seq': 8310, 'rewardable': False, 'ableToReceive': True},
                {'seq': 8297, 'rewardable': True},  # duplicate ignored
            ]
        })
        self.assertTrue(has_list)
        self.assertEqual(codes, [8297, 8243, 8310])

        # Already-claimed account returns empty list with has_list=True (no wasted fallback calls)
        codes_empty, has_list2 = _rn.extract_rewardable_popup_codes({'popupsWOSales': [
            {'seq': 8260, 'rewardable': False},
        ]})
        self.assertTrue(has_list2)
        self.assertEqual(codes_empty, [])

        # LV1 tutorial-incomplete payload omits popupsWOSales -> has_list=False
        codes_lv1, has_list3 = _rn.extract_rewardable_popup_codes({'player': {'level': 1}})
        self.assertFalse(has_list3)
        self.assertEqual(codes_lv1, [])

    def test_grind_st01_then_st02_and_finish_tutorial_skip(self):
        import sys, types
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from lgrgs_api.flows import runner as _rn

        played = []
        lr = types.SimpleNamespace(level=1, ruby=20, last_stage='st01', rsn='aa11bb22', uid='u1', raw={'tutorialStep': {}})

        class _FakeApi:
            login_result = lr
            def stage_win(self, code, **kw):
                played.append(code)
                lvl = 2 if code == 'st01' else 4
                return {'entry': types.SimpleNamespace(battle_sn=1, enemy_tower_hp=1000),
                        'wait_sec': 0,
                        'save': {'afterRewardPlayer': {'level': lvl, 'lastStageCode': code}}}
            def player_set_name(self, nick):
                self.nick = nick
                return {'availableName': True}
            def tutorial_confirm(self, key):
                return True
            def tutorial_units_save(self):
                raise AssertionError('tutorial_units_save must NOT auto-fill junk units')
            def player_units_equip(self, **kw):
                return {
                    'playerUnits': [
                        {'invenId': '100', 'unitCode': 'u021e-brown', 'unitLevel': 4},
                        {'invenId': '200', 'unitCode': 'u1649e-mi', 'unitLevel': 1},
                        {'invenId': '300', 'unitCode': 'u1653e-ba', 'unitLevel': 1},
                    ],
                    'playerUnitTeamGroupMap': {},
                }
            def save_unit_team(self, deck_slots, team_type='team1', represental_team_no=1):
                self.saved_team = (team_type, represental_team_no, dict(deck_slots))
                return {'ok': True}

        fake_api = _FakeApi()
        with mock.patch.object(_rn, '_run', side_effect=lambda name, fn, *a, **k: fn(fake_api)):
            g = _rn.grind_to_level('test_acc', target_level=3, stage_code='st01', stage_codes=('st01', 'st02'))
            self.assertEqual(played, ['st01', 'st02'])
            self.assertEqual(g['stages_played'], ['st01', 'st02'])
            self.assertEqual(g['final_level'], 4)
            self.assertEqual(lr.last_stage, 'st02')

            sk = _rn.finish_tutorial_skip('test_acc', showcase_codes=['u1649e-mi', 'u1653e-ba'])
            self.assertTrue(sk['nick_set'])
            self.assertEqual(fake_api.nick, 'aa11bb22')
            self.assertEqual(sk['showcase_placed'], ['u1649e-mi', 'u1653e-ba'])
            self.assertEqual(fake_api.saved_team, ('team1', 1, {2: '200', 1: '300'}))
            self.assertEqual(sk['confirmed'], len(_rn.DEFAULT_TUTORIAL_CONFIRMS))

        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        self.assertIn('stage_codes=("st01", "st02")', src)
        self.assertIn('runner.finish_tutorial_skip', src)

    def test_farm_ruby_team5_and_stage_progression(self):
        import json, re, tempfile, threading, time, types, uuid
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('# ---------- Farm Ruby / ไก่บี้')
        end = src.index('\n# ---------- HTTP ----------', start)

        ns = {
            'os': os, 're': re, 'json': json, 'time': time, 'uuid': uuid,
            'threading': threading, 'FARM_DIR': '', 'FARM_DB': '',
            '_parse_pref_xml': lambda s: None, '_extract_ruby_balance': lambda h: 0,
            '_is_ipban': lambda e: False, '_is_transient': lambda e: False,
            '_rotate_ip': lambda r: None, 'runner': None,
        }
        exec(src[start:end], ns)

        # 1) _farm_pick_team5 selects 5 unique unitCodes prioritizing starters / low-cost first
        owned = [
            {'invenId': '1', 'unitCode': 'u1649u-mi', 'unitLevel': 1, 'grade': 8},
            {'invenId': '2', 'unitCode': 'u32-brown', 'unitLevel': 6, 'grade': 1},
            {'invenId': '3', 'unitCode': 'u32-brown', 'unitLevel': 1, 'grade': 1},  # duplicate code
            {'invenId': '4', 'unitCode': 'u37-moon', 'unitLevel': 5, 'grade': 1},
            {'invenId': '5', 'unitCode': 'u38-cony', 'unitLevel': 4, 'grade': 1},
            {'invenId': '6', 'unitCode': 'u021e-brown', 'unitLevel': 4, 'grade': 5},
            {'invenId': '7', 'unitCode': 'u321e-cony', 'unitLevel': 1, 'grade': 6},
        ]
        slots, codes = ns['_farm_pick_team5'](owned)
        self.assertEqual(len(slots), 5)
        self.assertEqual(list(slots.keys()), [0, 1, 2, 3, 4])
        # Starters first (u32, u37, u38), then 5-6* 'e' units (u021e, u321e); skips duplicate u32 & 8* ultra
        self.assertEqual(codes, ['u32-brown', 'u37-moon', 'u38-cony', 'u021e-brown', 'u321e-cony'])
        self.assertEqual(slots[0], '2')  # stronger copy of u32-brown

        # 2) Stage number parser & filename formatter
        self.assertEqual(ns['_farm_stage_num']('st01'), 1)
        self.assertEqual(ns['_farm_stage_num']('st150'), 150)
        self.assertEqual(ns['_format_farm_xml_name']('acc.xml', 42, 185), '42Lv_185Rb_acc.xml')
        self.assertEqual(ns['_format_farm_xml_name']('10Lv_50Rb_acc.xml', 42, 185), '42Lv_185Rb_acc.xml')

        # 3) Test /stage/last auto-detection (clearCount=0 -> starts directly on st19 with
        #    zero 102201 errors!) AND full reward claiming after reaching target stage
        #    (missions + 7-day + popup + giftbox), PLUS fallback 102201 step-back when /stage/last is absent.
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from lgrgs_api.client import api as _api_mod
        from lgrgs_api.flows import runner as _rn

        # Load _collect_claimable_missions from web_app.py so Step 4 can use it in ns
        mc_start = src.index('def _collect_claimable_missions(')
        mc_end = src.index('\ndef _login_run_one(', mc_start)
        exec(src[mc_start:mc_end], ns)

        def _make_fake_cls(use_stage_last: bool):
            played = []
            unlocked = {'st19'}
            latest_stage = ['st19']
            claimed = {'missions': [], 'sevendays': 0, 'popups': [], 'giftbox': []}
            mission_pass = [0]

            class _FakeFarmApi:
                def __init__(self, proxy=None):
                    self.login_result = None
                def load_cookies(self, c):
                    pass
                def call(self, method, path, **kw):
                    if path == '/home':
                        return {'player': {'rsn': 'aa11bb22', 'uid': 'u1', 'level': 26, 'ruby': 95 + len(claimed['missions']) * 10,
                                           'lastStageCode': latest_stage[0], 'hearts': {'total': 160}}}
                    if path.startswith('/home/raw'):
                        return {'popupsWOSales': [{'seq': 8297, 'rewardable': True}]}
                    return {}
                def stage_last(self):
                    if not use_stage_last:
                        return {}
                    return {'lastStage': {'stageCode': 'st19', 'clearCount': 0}}
                def player_units_equip(self, **kw):
                    return {'playerUnits': owned, 'playerUnitTeamGroupMap': {}}
                def save_unit_team(self, deck_slots, **kw):
                    return {'ok': True}
                def popup_reward(self, code):
                    claimed['popups'].append(code)
                    return {'ok': True}
                def mission_list(self):
                    mission_pass[0] += 1
                    if mission_pass[0] == 1:
                        return {'normal': [{'missionNo': 'm101', 'missionComplete': True, 'receiveReward': False}]}
                    return {'normal': []}
                def mission_receive(self, mno):
                    claimed['missions'].append(mno)
                    return {'ok': True}
                def sevendays_list(self):
                    return [{'seq': 1, 'playerAttendanceMissions': [{'missionCondition': 1, 'missionComplete': True, 'receiveReward': False}]}]
                def sevendays_claim_attendance(self, seq, day):
                    claimed['sevendays'] += 1
                    return {'ok': True}
                def giftbox_receive_all(self, box):
                    claimed['giftbox'].append(box)
                    return {'received': {'g1': {}}}
                def stage_win(self, code, **kw):
                    played.append(code)
                    if code not in unlocked:
                        raise _api_mod.ApiError(102201, {'errorCode': 102201, 'extras': {'stageCode': code}}, f'/stage/enter/{code}')
                    num = int(code[2:])
                    latest_stage[0] = code
                    unlocked.add(f'st{num + 1:02d}')
                    return {'save': {'afterRewardPlayer': {'level': 26 + len(unlocked) - 1, 'lastStageCode': code}}}

            return _FakeFarmApi, played, claimed

        with tempfile.TemporaryDirectory() as td:
            ns['FARM_DIR'] = td
            ns['FARM_DB'] = os.path.join(td, '_db.json')
            ns['_FARM_DB_MEM'] = None
            ns['_FARM_DB_PATH_CACHE'] = ['']
            ns['_parse_pref_xml'] = lambda s: {'udid': 'u1', 'LF_AC': 'tok', 'nation': 'TH'}
            ns['_extract_ruby_balance'] = lambda h: (h.get('player') or {}).get('ruby', 95)
            ns['runner'] = _rn

            # Case A: /stage/last returns clearCount=0 -> starts directly at st19 + claims all rewards!
            FakeA, played_a, claimed_a = _make_fake_cls(use_stage_last=True)
            rec_a = ns['_farm_stage_xml']('<map/>', 'auto_detect.xml')
            with mock.patch.object(_api_mod, 'LgrgsApi', FakeA):
                out_a = ns['_farm_run_one'](rec_a['id'], {
                    'start_stage': 1, 'end_stage': 21, 'skip_cleared': True,
                    'fill_team5': True, 'auto_giftbox': True, 'rename_xml': True, 'wait_sec': 0,
                })
            self.assertEqual(out_a['status'], 'done')
            self.assertEqual(played_a, ['st19', 'st20', 'st21'])
            self.assertEqual(out_a['last_stage'], 'st21')
            self.assertEqual(out_a['stages_done'], 3)
            self.assertEqual(claimed_a['missions'], ['m101'])
            self.assertEqual(claimed_a['sevendays'], 1)
            self.assertEqual(claimed_a['popups'], [8297])
            self.assertEqual(claimed_a['giftbox'], ['gift', 'friendship'])
            self.assertEqual(out_a['claims'], {'missions': 1, 'sevendays': 1, 'popups': 1, 'giftbox': 2})

            # Case B: /stage/last empty -> 102201 step-back recovers cleanly st20->st19->st20->st21
            FakeB, played_b, _ = _make_fake_cls(use_stage_last=False)
            rec_b = ns['_farm_stage_xml']('<map/>', 'fallback.xml')
            with mock.patch.object(_api_mod, 'LgrgsApi', FakeB):
                out_b = ns['_farm_run_one'](rec_b['id'], {
                    'start_stage': 1, 'end_stage': 21, 'skip_cleared': True,
                    'fill_team5': True, 'auto_giftbox': False, 'rename_xml': True, 'wait_sec': 0,
                })
            self.assertEqual(out_b['status'], 'done')
            self.assertEqual(played_b, ['st20', 'st19', 'st20', 'st21'])
            self.assertEqual(out_b['last_stage'], 'st21')

    def test_hero_check_ruby_tickets_in_filename_and_hit_copy(self):
        import re, shutil, tempfile
        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        s1 = src.index('def _checked_tk_rb(')
        e1 = src.index('\ndef _export_checked_hits_folder(', s1)
        s2 = src.index('_TK_RB_PREFIX_RE =')
        e2 = src.index('\ndef _login_stage_xml(', s2)
        ns = {
            'os': os, 're': re, 'shutil': shutil,
            'json': __import__('json'), 'time': __import__('time'),
            'uuid': __import__('uuid'), 'threading': __import__('threading'),
            'LOGIN_LOCK': __import__('threading').Lock(),
            'LOGIN_DIR': '', 'LOGIN_DB': '',
            '_combo_folder_parts': lambda cc: ('ranger(1)', '+'.join(cc)),
            '_rec_hit_combo_codes': lambda rec: [h['code'] for h in (rec.get('hits') or []) if h.get('code')],
        }
        exec(src[s2:e2], ns)
        exec(src[s1:e1], ns)

        rec_done = {
            'id': 'chk_1',
            'name': 'chk_acct1_123456',
            'filename': 'acct1.xml',
            'status': 'done',
            'snapshot': {
                'user_key': 'u99887766',
                'ruby': 1250,
                'tickets': {'premium': 10, 'classic': 3, 'event': 5, 'total': 18},
            },
            'hits': [{'code': 'u1794e-iz', 'target': 'u1794e-iz'}],
        }
        tk, rb = ns['_checked_tk_rb'](rec_done)
        self.assertEqual((tk, rb), (18, 1250))
        self.assertEqual(ns['_format_checked_xml_name']('acct1.xml', tk, rb), '18Tk_1250Rb_acct1.xml')
        self.assertEqual(ns['_format_checked_xml_name']('5Tk_100Rb_acct1.xml', tk, rb), '18Tk_1250Rb_acct1.xml')
        self.assertEqual(
            ns['_format_checked_hit_xml_name'](rec_done, 'Izuku', '99887766'),
            '18Tk_1250Rb_Izuku+[99887766]+_LINE_COCOS_PREF_KEY.xml',
        )
        # Unchecked pending record does not get 0Tk_0Rb_ prefix
        self.assertEqual(ns['_checked_tk_rb']({'status': 'pending', 'snapshot': {}}), (None, None))
        self.assertEqual(
            ns['_format_checked_hit_xml_name']({'status': 'pending', 'snapshot': {}}, 'Izuku', '99887766'),
            'Izuku+[99887766]+_LINE_COCOS_PREF_KEY.xml',
        )

        with tempfile.TemporaryDirectory() as td:
            src_xml = os.path.join(td, 'src.xml')
            with open(src_xml, 'w', encoding='utf-8') as fh:
                fh.write('<map/>')
            rec_done['xml_path'] = src_xml
            dest_root = os.path.join(td, 'checked-hit')
            dest = ns['_write_checked_hit_copy'](rec_done, dest_root)
            self.assertTrue(os.path.isfile(dest))
            self.assertEqual(
                os.path.basename(dest),
                '18Tk_1250Rb_u1794e-iz+[99887766]+_LINE_COCOS_PREF_KEY.xml',
            )

    def test_farm_special_quests_finish_before_mineral_upgrade(self):
        import json, re, sys, tempfile, threading, time, uuid
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from lgrgs_api.client import api as _api_mod
        from lgrgs_api.flows import runner as _rn

        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('# ---------- Farm Ruby / ไก่บี้')
        end = src.index('\n# ---------- HIT Sync Hub', start)
        ns = {
            'os': os, 're': re, 'json': json, 'time': time, 'uuid': uuid,
            'threading': threading, 'FARM_DIR': '', 'FARM_DB': '',
            '_parse_pref_xml': lambda s: None, '_extract_ruby_balance': lambda h: 0,
            '_is_ipban': lambda e: False, '_is_transient': lambda e: False,
            '_rotate_ip': lambda r: None, 'runner': _rn,
        }
        exec(src[start:end], ns)
        mc_start = src.index('def _collect_claimable_missions(')
        mc_end = src.index('\ndef _login_run_one(', mc_start)
        exec(src[mc_start:mc_end], ns)

        def _run_scenario(unblock_after_giftbox: bool):
            events = []
            has_fodder = [False]
            quest13_done = [False]
            mineral_lv = [1]
            coins = [10_000]

            class _FakeQuestApi:
                def __init__(self, proxy=None, resource_timestamp=0, timeout=30.0, retries=1):
                    self.login_result = None
                    self.session = type('S', (), {'cookies': []})()
                def load_cookies(self, c):
                    pass
                def dump_cookies(self):
                    return {'LF_AC': 'tok'}
                def stage_last(self):
                    return {'lastStage': {'stageCode': 'st21', 'clearCount': 1}}
                def player_units_equip(self, **kw):
                    units = [
                        {'invenId': '10', 'unitCode': 'u1649u-mi', 'unitLevel': 86, 'maxLevel': 140, 'grade': 8},
                        {'invenId': '11', 'unitCode': 'u32-brown', 'unitLevel': 1, 'maxLevel': 20, 'grade': 1},
                    ]
                    if has_fodder[0]:
                        units.append({'invenId': '99', 'unitCode': 'u37-moon', 'unitLevel': 1, 'maxLevel': 20, 'grade': 1})
                    return {'playerUnits': units, 'playerUnitTeamGroupMap': {'team1': {'1': [units[0], units[1]]}}}
                def player_item(self, **kw):
                    return {}
                def save_unit_team(self, deck_slots, **kw):
                    return {'ok': True}
                def popup_reward(self, code):
                    return {'ok': True}
                def mission_list(self):
                    return {}
                def sevendays_list(self):
                    return []
                def giftbox_receive_all(self, box):
                    if box == 'gift' and unblock_after_giftbox and not has_fodder[0]:
                        has_fodder[0] = True
                        coins[0] += 100_000
                        events.append('giftbox_unlocked')
                    return {'received': {}}
                def stage_win(self, code, **kw):
                    events.append(f'stage:{code}')
                    return {'save': {'afterRewardPlayer': {'level': 86, 'lastStageCode': code}}}
                def call(self, method, path, **kw):
                    if path == '/home':
                        return {'player': {'rsn': 'aa11bb22', 'uid': 'u1', 'level': 86, 'ruby': 100, 'lastStageCode': 'st21', 'hearts': {'total': 50}}}
                    if path.startswith('/home/raw'):
                        return {}
                    if path == '/dailyquest':
                        if not quest13_done[0]:
                            return {'playerDailyQuest': {'questType': 'NEWBI', 'contents': [
                                {'index': 12, 'missionType': 'unit_reinforce', 'availableProgress': True, 'missionComplete': False, 'receiveReward': False},
                                {'index': 13, 'missionType': 'stage_special', 'availableProgress': False, 'missionComplete': False, 'receiveReward': False},
                            ]}}
                        return {'playerDailyQuest': {'questType': 'NEWBI', 'contents': [
                            {'index': 12, 'missionType': 'unit_reinforce', 'availableProgress': False, 'missionComplete': True, 'receiveReward': True},
                            {'index': 24, 'missionType': 'raid_play', 'availableProgress': True, 'missionComplete': False, 'receiveReward': False},
                        ]}}
                    if path.startswith('/dailyquest/receive/reward/'):
                        events.append('claim_q13')
                        return {'ok': True}
                    if path.startswith('/player/units/reinforce'):
                        jb = kw.get('json_body') or {}
                        events.append(('reinforce', jb.get('invenId'), len(jb.get('materialInvenIds') or [])))
                        # Quest #13 must use cheapest target (invenId '11') and 1 material!
                        assert jb.get('invenId') == '11', f"expected cheap target '11', got {jb}"
                        assert len(jb.get('materialInvenIds') or []) == 1
                        quest13_done[0] = True
                        return {'ok': True}
                    if path == '/player/upgrade/status':
                        return {'playerUpgradeLevelStatus': {'energyProductionLevel': mineral_lv[0], 'energyLimitLevel': mineral_lv[0]}}
                    if path == '/player/upgrade/':
                        if coins[0] < 5000:
                            raise RuntimeError('not enough coins')
                        coins[0] -= 5000
                        mineral_lv[0] += 1
                        events.append('upgrade_mineral')
                        return {'ok': True}
                    return {}

            with tempfile.TemporaryDirectory() as td:
                ns['FARM_DIR'] = td
                ns['FARM_DB'] = os.path.join(td, '_db.json')
                ns['_FARM_DB_MEM'] = None
                ns['_FARM_DB_PATH_CACHE'] = ['']
                ns['_parse_pref_xml'] = lambda s: {'udid': 'u1', 'LF_AC': 'tok', 'nation': 'TH'}
                ns['_extract_ruby_balance'] = lambda h: 100
                rec = ns['_farm_stage_xml']('<map/>', 'q_order.xml')
                with mock.patch.object(_api_mod, 'LgrgsApi', _FakeQuestApi):
                    ns['_farm_run_one'](rec['id'], {
                        'start_stage': 1, 'end_stage': 21, 'skip_cleared': True,
                        'fill_team5': False, 'do_special_quest': True, 'upgrade_mineral': True,
                        'auto_giftbox': True, 'max_level': 80, 'wait_sec': 0,
                    })
            return events

        # Case 1: Giftbox unlocks fodder -> Pass 2 finishes Quest #13 BEFORE mineral upgrades run!
        ev_ok = _run_scenario(unblock_after_giftbox=True)
        self.assertIn(('reinforce', '11', 1), ev_ok)
        self.assertIn('upgrade_mineral', ev_ok)
        self.assertLess(ev_ok.index(('reinforce', '11', 1)), ev_ok.index('upgrade_mineral'))

        # Case 2: Quest #13 remains unfinished -> mineral upgrade MUST NOT spend coins!
        ev_blocked = _run_scenario(unblock_after_giftbox=False)
        self.assertNotIn('upgrade_mineral', ev_blocked)

    def test_frog_sell_classification_safety_revive_and_sell(self):
        import json, re, sys, tempfile, threading, time, uuid
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from lgrgs_api.client import api as _api_mod
        from lgrgs_api.flows import runner as _rn

        src = (ROOT / 'web_app.py').read_text(encoding='utf-8')
        start = src.index('# ---------- Farm Ruby / ไก่บี้')
        end = src.index('\n# ---------- HIT Sync Hub', start)
        ns = {
            'os': os, 're': re, 'json': json, 'time': time, 'uuid': uuid,
            'threading': threading, 'FARM_DIR': '', 'FARM_DB': '',
            'FROG_DIR': '', 'FROG_DB': '',
            '_parse_pref_xml': lambda s: None, '_extract_ruby_balance': lambda h: 0,
            '_is_ipban': lambda e: False, '_is_transient': lambda e: False,
            '_rotate_ip': lambda r: None, 'runner': _rn,
        }
        exec(src[start:end], ns)

        cls_f = ns['_classify_frog_unit']
        cls_u = ns['_classify_sell_unit']
        self.assertEqual(cls_f('u001s-leonard'), (1, 'dr'))
        self.assertEqual(cls_f('u011s-leonard'), (6, 'dr'))
        self.assertEqual(cls_f('u012s-leonard'), (7, 'dr'))
        self.assertEqual(cls_f('u006s-leonard'), (3, 'super'))
        self.assertEqual(cls_f('u016s-leonard_agi'), (8, 'super'))
        self.assertEqual(cls_f('u0008u-leonard'), (8, 'ultra'))
        self.assertEqual(cls_f('u0008h-leonard_str'), (8, 'hyper'))
        self.assertEqual(cls_f('u0009t-leonard'), (9, 'talent'))
        self.assertIsNone(cls_f('u033e-leonard'))
        self.assertIsNone(cls_f('u1649u-mi'))
        self.assertEqual(cls_u('u021e-brown', {'unitCode': 'u021e-brown', 'maxLevel': 80}), (6, 'ranger'))
        self.assertEqual(cls_u('u1099e-james', {'unitCode': 'u1099e-james', 'maxLevel': 100}), (7, 'ranger'))
        self.assertEqual(cls_u('u1649e-mi', {'unitCode': 'u1649e-mi', 'maxLevel': 120}), (8, 'ranger'))
        self.assertEqual(cls_u('u1649u-mi', {'unitCode': 'u1649u-mi', 'maxLevel': 140}), (8, 'ranger'))

        ur_sample = {
            'playerUnitTeamGroupMap': {
                'team1': {'1': [{'invenId': '100', 'unitCode': 'u006s-leonard'}]},
                'team2': {'2': [{'invenId': '108', 'unitCode': 'u1099e-james', 'maxLevel': 100}]},
            },
            'playerUnits': [
                {'invenId': '100', 'unitCode': 'u006s-leonard'},  # in team1 -> protected
                {'invenId': '101', 'unitCode': 'u006s-leonard', 'lockYn': True},  # locked -> protected
                {'invenId': '102', 'unitCode': 'u006s-leonard', 'useLab': True},  # lab -> protected
                {'invenId': '103', 'unitCode': 'u006s-leonard'},  # 3* super -> SELL
                {'invenId': '104', 'unitCode': 'u011s-leonard'},  # 6* dr -> SELL
                {'invenId': '105', 'unitCode': 'u012s-leonard'},  # 7* dr -> SELL when 7* checked
                {'invenId': '106', 'unitCode': 'u0008u-leonard'},  # 8* ultra -> NOT in kinds/grades
                {'invenId': '107', 'unitCode': 'u1649e-mi', 'maxLevel': 120},  # 8* hero -> NOT in 1..7*
                {'invenId': '108', 'unitCode': 'u1099e-james', 'maxLevel': 100},  # 7* in team2 -> protected
                {'invenId': '109', 'unitCode': 'u1099e-james', 'maxLevel': 100},  # 7* regular ranger -> SELL
                {'invenId': '110', 'unitCode': 'u021e-brown', 'maxLevel': 80},  # 6* regular ranger -> SELL
            ],
        }
        to_sell, by_g, skipped = ns['_fs_pick_frogs_to_sell'](ur_sample, {1, 2, 3, 4, 5, 6, 7}, {'dr', 'super', 'ranger'})
        self.assertEqual([u['invenId'] for u in to_sell], ['103', '104', '105', '109', '110'])
        self.assertEqual(skipped, 4)
        self.assertEqual(by_g[3], 4)
        self.assertEqual(by_g[6], 1)
        self.assertEqual(by_g[7], 1)

        sold_batches = []
        home_calls = [0]

        class _FakeFrogApi:
            def __init__(self, proxy=None, resource_timestamp=0, timeout=30.0, retries=1):
                self.login_result = None
                self.cookies = {'LF_AC': 'old_lf'}
                self.session = type('S', (), {'cookies': []})()
            def load_cookies(self, c):
                self.cookies.update(c or {})
            def dump_cookies(self):
                return dict(self.cookies)
            def login(self):
                raise _api_mod.ApiError(401, {'errorCode': 401}, '/login')
            def player_units_equip(self, **kw):
                return ur_sample
            def call(self, method, path, **kw):
                if path == '/home':
                    if self.cookies.get('LF_AC') == 'old_lf':
                        raise _api_mod.ApiError(401, {'errorCode': 401}, '/home')
                    home_calls[0] += 1
                    coin = 23685 if home_calls[0] == 1 else 223685
                    return {
                        'player': {
                            'rsn': 'aa11bb22', 'uid': 'u1', 'level': 86, 'ruby': 905,
                            'coin': {'innerFree': coin, 'free': coin, 'total': coin, 'paid': 0},
                        },
                        'coinBalance': {'total': coin, 'free': coin, 'paid': 0},
                    }
                if path == '/player/units/sell':
                    ids = (kw.get('json_body') or {}).get('invenIds') or []
                    sold_batches.append(list(ids))
                    return {'player': {'coin': {'total': 223685, 'free': 223685, 'paid': 0}}}
                return {}

        with tempfile.TemporaryDirectory() as td:
            ns['FROG_DIR'] = td
            ns['FROG_DB'] = os.path.join(td, '_db.json')
            ns['_FROG_DB_MEM'] = None
            ns['_FROG_DB_PATH_CACHE'] = ['']
            ns['_parse_pref_xml'] = lambda s: {'udid': 'u1', 'LF_AC': 'old_lf', 'nation': 'TH'}
            ns['_extract_ruby_balance'] = lambda h: 905
            ns['_revive_guest_session'] = lambda api, udid, **kw: (api.load_cookies({'LF_AC': 'new_lf'}) or 'new_lf')
            ns['_write_pref_xml_atomic'] = lambda *a, **kw: True

            rec = ns['_fs_stage_xml']('<map/>', 'low_coin.xml')
            with mock.patch.object(_api_mod, 'LgrgsApi', _FakeFrogApi):
                out = ns['_fs_run_one'](rec['id'], {
                    'grades': [1, 2, 3, 4, 5, 6, 7],
                    'kinds': ['dr', 'super', 'ranger'],
                    'auto_revive': True,
                    'rename_xml': True,
                })
            self.assertEqual(out['status'], 'done')
            self.assertTrue(out['revived'])
            self.assertEqual(sold_batches, [['103', '104', '105', '109', '110']])
            self.assertEqual(out['sold_count'], 5)
            self.assertEqual(out['pre_coin'], 23685)
            self.assertEqual(out['coin'], 223685)
            self.assertEqual(out['coin_gained'], 200000)
            self.assertEqual(out['frogs_left'], 4)
            self.assertEqual(out['out_filename'], '86Lv_223685Coin_low_coin.xml')


if __name__ == '__main__':
    unittest.main()




