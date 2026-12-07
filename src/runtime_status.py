# -*- coding: utf-8 -*-
"""Bounded, latest-value worker progress without log traffic or shared locks."""
import functools
import json
import os
import struct
import threading
import time
import types
import zlib

from src.automation.adb_state import WindowFocusCache, changes_window_focus

STATUS_BYTES = 8192
_HEADER = struct.Struct('<II')
_reporter = None
_local = threading.local()


def read_status(buffer):
    if buffer is None:
        return None
    # A killed writer cannot leave the GUI waiting on a multiprocessing lock.
    for _ in range(2):
        header = bytes(buffer[:_HEADER.size])
        size, checksum = _HEADER.unpack(header)
        if not 0 < size <= STATUS_BYTES - _HEADER.size:
            return None
        payload = bytes(buffer[_HEADER.size:_HEADER.size + size])
        if header != bytes(buffer[:_HEADER.size]) or zlib.crc32(payload) != checksum:
            continue
        try:
            value = json.loads(payload)
        except (ValueError, UnicodeError):
            continue
        return value if isinstance(value, dict) else None
    return None


class ProgressReporter:
    def __init__(self, buffer, mode):
        self.buffer = buffer
        self.owner = threading.get_ident()
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.closed = False
        self.state = dict(stage=str(mode)[:180], action='เริ่มโปรเซสบอท', watchdog='', updated=time.time(), terminal=False)
        self._publish()
        threading.Thread(target=self._flush_loop, daemon=True, name='BotProgress').start()

    def update(self, stage=None, action=None):
        with self.lock:
            if self.closed:
                return
            changes = {}
            if threading.get_ident() != self.owner:
                if action is not None:
                    changes['watchdog'] = str(action)[:240]
            else:
                if stage is not None:
                    changes['stage'] = str(stage)[:180]
                if action is not None:
                    changes['action'] = str(action)[:240]
            if not any(self.state.get(k) != v for k, v in changes.items()):
                return
            self.state.update(changes)
            if threading.get_ident() == self.owner:
                self.state['updated'] = time.time()
            self.wake.set()

    def _publish(self):
        payload = json.dumps(self.state, ensure_ascii=False).encode('utf-8')
        self.buffer[_HEADER.size:_HEADER.size + len(payload)] = payload
        self.buffer[:_HEADER.size] = _HEADER.pack(len(payload), zlib.crc32(payload))

    def _flush_loop(self):
        while True:
            self.wake.wait()
            time.sleep(0.25)
            with self.lock:
                if self.closed:
                    return
                self.wake.clear()
                self._publish()

    def finish(self, stage, action):
        with self.lock:
            self.closed = True
            self.state.update(last_stage=self.state['stage'], stage=str(stage)[:180],
                              action=str(action)[:240], watchdog='', updated=time.time(), terminal=True)
            self._publish()
            self.wake.set()


def configure_status(buffer, mode):
    global _reporter
    if buffer is not None:
        _reporter = ProgressReporter(buffer, mode)


def report_action(action):
    if _reporter is not None:
        _reporter.update(action=action)


def set_stage(stage):
    _local.stage = stage
    if _reporter is not None:
        _reporter.update(stage=stage, action='เริ่มขั้นตอน')


def finish_status(stage, action):
    if _reporter is not None:
        _reporter.finish(stage, action)


def tracked_step(label):
    def decorate(func):
        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            if _reporter is None:
                return func(*args, **kwargs)
            previous = getattr(_local, 'stage', '')
            # Keep the numbered workflow stage visible during OCR/helper calls.
            stage = f"{previous.split(' › ', 1)[0]} › {label}" if previous.startswith('Stage ') else label
            set_stage(stage)
            try:
                return func(*args, **kwargs)
            except Exception as exc:
                report_action(f'ขั้นตอนล้มเหลว: {type(exc).__name__}')
                raise
            finally:
                if previous:
                    _local.stage = previous
                    _reporter.update(stage=previous)
        return wrapped
    return decorate


_HELPER_LABELS = {
    'login_loop': 'ล็อกอินเข้าเกม',
    'take_item_gbox': 'รับของจากกล่องจดหมาย',
    '_setup_next_file': 'เตรียมบัญชีถัดไป',
    '_export_generated_account': 'สำรองบัญชีที่สร้าง',
    'safe_move_file': 'ย้ายไฟล์บัญชี',
    '_mark_login_success': 'บันทึกผลล็อกอินสำเร็จ',
    '_mark_play1s_success': 'บันทึกผลเล่นด่าน 1',
    '_save_result_and_notify': 'บันทึกผลตัวละครและแจ้งเตือน',
    '_save_gear_result_and_notify_gear': 'บันทึกผลเกียร์และแจ้งเตือน',
    '_save_hero_screenshot': 'บันทึกภาพตัวละคร',
    '_save_gear_screenshot': 'บันทึกภาพเกียร์',
    '_check_hero_in_ocr': 'ตรวจตัวละครที่ต้องการ',
    '_check_gear_in_ocr': 'ตรวจเกียร์ที่ต้องการ',
    'gacha_scan_loop': 'สุ่มและตรวจตัวละคร',
    'gear_scan_loop': 'สุ่มและตรวจเกียร์',
    '_login_random_core': 'ล็อกอินและสุ่มตัวละคร',
    '_login_gear_random_core': 'ล็อกอินและสุ่มเกียร์',
    'parse_and_display_rules': 'อ่านเงื่อนไขการค้นหา',
    'loginfastv2': 'ล็อกอินไวมาก',
    'checkRuby_Tricket': 'ตรวจจำนวนบี้และตั๋ว',
    'stopplay150': 'ตรวจด่าน 151–154 เพื่อหยุดออโต้คลิก',
    'login_to_main': 'ล็อกอินเข้าหน้าหลัก',
    '_handle_linegame_terms': 'ยืนยันข้อตกลง LINE GAME',
    '_find_unchecked_terms_boxes': 'ตรวจช่องยอมรับเงื่อนไข',
    '_tap_unchecked_terms_boxes': 'กดช่องยอมรับเงื่อนไข',
    '_find_lobby_gacha': 'ค้นหาปุ่มกาชาหน้าหลัก',
    '_click_lobby_gacha': 'กดปุ่มกาชาหน้าหลัก',
    '_is_patch_bright': 'ตรวจความสว่างปุ่มบนหน้าจอ',
    '_find_bright_button': 'ค้นหาปุ่มที่สว่างและกดได้',
    '_is_lobby_button_bright': 'ตรวจว่าปุ่มไม่ถูกบังระหว่างฝึกสอน',
    '_click_bright_any': 'กดปุ่มที่สว่างและกดได้',
    '_click_bright_lobby_gacha': 'กดปุ่มกาชาหน้าหลักที่สว่าง',
    '_find_bright_tutorial_gacha_button': 'ค้นหาปุ่มสุ่มกาชาฝึกสอน',
    '_click_tutorial_gacha_button': 'กดปุ่มสุ่มกาชาฝึกสอน',
    '_click_tutorial_popups': 'กดข้ามและยืนยันป๊อปอัปฝึกสอน',
    '_run_tutorial_myteam_step': 'จัดทีมฝึกสอน',
    '_exit_tutorial_gacha_to_lobby': 'ออกจากหน้ากาชาฝึกสอน',
    '_run_tutorial_gacha_stage6': 'ทำภารกิจฝึกสอนทีมและกาชา',
    '_run_tutorial_stage7': 'เก็บตกฝึกสอนก่อนเข้าด่านหลัก',
    '_run_tutorial_lobby_step': 'กดปุ่มหน้าหลักหรือฝึกสอนกาชา',
    '_find_stage_node': 'ค้นหาไอคอนด่านใน Main Stage',
    '_play_main_stage': 'เล่นด่าน Main Stage',
    '_goto_main_stage_target': 'ไปยังด่านเป้าหมายใน Main Stage',
    '_dismiss_mission_modals': 'ปิดหน้าต่างป๊อปอัปในหน้า MISSION',
    '_find_claimable_mission_get': 'ค้นหาปุ่ม GET ที่กดรับได้ในหน้า MISSION',
    '_claim_main_mission_rewards': 'ไปหน้า MISSION และกด GET รับของ',
    '_run_loginfast_login': 'ล็อกอินไวเข้าสู่เกม',
    '_run_play30_100_150_sequence': 'เล่นด่าน 30 100 150 และรับของ MISSION',
    'loginfast_play30_100_150': 'ล็อกอินไว + เล่นด่าน 30 100 150',
}


def track_adb_steps(cls):
    # Include every existing and future mode/helper, preserving call signatures.
    for name, value in list(vars(cls).items()):
        if isinstance(value, types.FunctionType) and not name.startswith('__'):
            setattr(cls, name, tracked_step(_HELPER_LABELS.get(name, name))(value))
    return cls


def bot_sleep(seconds, reason=None):
    if (seconds >= 0.3 or (reason and seconds > 0)) and _reporter is not None:
        key = 'action' if threading.get_ident() == _reporter.owner else 'watchdog'
        with _reporter.lock:
            previous = _reporter.state.get(key, '')
        context = f' ({reason})' if reason else ''
        report_action(f'กำลังรอ {seconds:g} วินาที{context} · {previous}')
        try:
            time.sleep(seconds)
        finally:
            report_action(previous)
    else:
        time.sleep(seconds)


def _shell_label(command):
    # Never send raw shell text: it can contain passwords, tokens or account XML.
    text = str(command).strip()
    for prefix, label in (
        ('input tap ', 'กดหน้าจอ'), ('input swipe ', 'เลื่อนหน้าจอ'),
        ('input keyevent ', 'กดปุ่มระบบ'), ('input text ', 'กรอกข้อความ'),
        ('am start ', 'เปิดแอป'), ('am force-stop ', 'ปิดแอป'),
        ('pm clear ', 'ล้างข้อมูลแอป'), ('dumpsys ', 'ตรวจสถานะหน้าจอ'),
    ):
        if text.startswith(prefix):
            return label
    if text.startswith('su '):
        return 'จัดการไฟล์และการตั้งค่าในเครื่องจำลอง'
    return 'ส่งคำสั่ง ADB'


class _StatusDevice:
    def __init__(self, device):
        self._device = device
        self._window_focus = WindowFocusCache()

    def __getattr__(self, name):
        return getattr(self._device, name)

    def shell(self, command, *args, **kwargs):
        report_action(_shell_label(command))
        changes_focus = changes_window_focus(command)
        if changes_focus:
            self._window_focus.invalidate()
        try:
            return self._device.shell(command, *args, **kwargs)
        except Exception:
            self._window_focus.invalidate()
            raise
        finally:
            if changes_focus:
                # Invalidate again if a focus read overlapped the command.
                self._window_focus.invalidate()

    def get_window_focus(self, force=False):
        return self._window_focus.read(self, force=force)

    def pull(self, *args, **kwargs):
        report_action('ดึงไฟล์จากเครื่องจำลอง')
        return self._device.pull(*args, **kwargs)

    def push(self, *args, **kwargs):
        report_action('ส่งไฟล์เข้าเครื่องจำลอง')
        return self._device.push(*args, **kwargs)

    def screencap(self, *args, **kwargs):
        report_action('จับภาพหน้าจอผ่าน ADB')
        return self._device.screencap(*args, **kwargs)


def track_device(device):
    if device is None or isinstance(device, _StatusDevice):
        return device
    report_action('เชื่อมต่อ ADB สำเร็จ')
    return _StatusDevice(device)


def report_template(path, found=False):
    report_action(('พบปุ่ม: ' if found else 'ค้นหาปุ่ม: ') + os.path.basename(path))
