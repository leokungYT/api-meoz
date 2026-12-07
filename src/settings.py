# -*- coding: utf-8 -*-
import os
import json
import threading
import time
import tempfile
from contextlib import contextmanager
import configparser

from src.config import (
    SETTINGS_PATH, CONFIG_PATH, LINKURL_PATH, STATS_PATH,
)

class _SimpleSettings:
    def __init__(self):
        self._data = {}
        try:
            if os.path.exists(SETTINGS_PATH):
                with open(SETTINGS_PATH, 'r', encoding='utf-8') as f:
                    self._data = json.load(f)
        except: pass

    def _save(self):
        try:
            with open(SETTINGS_PATH, 'w', encoding='utf-8') as f:
                json.dump(self._data, f)
        except: pass

    def value(self, key, default=None, type=None):
        v = self._data.get(key, default)
        if type is not None and v is not None:
            try: return type(v)
            except: return default
        return v

    def setValue(self, key, value): self._data[key] = value; self._save()
    def remove(self, key):          self._data.pop(key, None); self._save()
    def sync(self):                 self._save()

_config_cached_obj: configparser.ConfigParser = None
_config_mtime_ini  = -1.0
_config_mtime_link = -1.0
_config_cache_lock = threading.Lock()

def _read_config_cached() -> configparser.ConfigParser:
    global _config_cached_obj, _config_mtime_ini, _config_mtime_link
    def _mtime(path):
        try:
            return os.stat(path).st_mtime_ns
        except FileNotFoundError:
            return None
    mt_ini, mt_link = _mtime(CONFIG_PATH), _mtime(LINKURL_PATH)
    with _config_cache_lock:
        if (_config_cached_obj is not None
                and mt_ini == _config_mtime_ini and mt_link == _config_mtime_link):
            return _config_cached_obj
        cfg = configparser.ConfigParser()
        cfg.read(CONFIG_PATH,  encoding='utf-8')
        cfg.read(LINKURL_PATH, encoding='utf-8')
        _config_cached_obj, _config_mtime_ini, _config_mtime_link = cfg, mt_ini, mt_link
        return cfg

_stats_json_lock = threading.Lock()

@contextmanager
def _file_transaction(lock_path, thread_lock, timeout=10.0):
    """Serialize short file operations across threads and spawned workers."""
    with thread_lock:
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        deadline = time.monotonic() + timeout
        # Windows can deny the open while another process is creating or
        # replacing the same lock file (several workers starting together).
        # Retry until the deadline instead of failing the caller's claim.
        while True:
            try:
                lock_file = open(lock_path, 'a+b')
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        with lock_file:
            if os.name == 'nt':
                import msvcrt
                lock = lambda: msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                unlock = lambda: msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                lock = lambda: fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                unlock = lambda: fcntl.flock(lock_file, fcntl.LOCK_UN)
            lock_file.seek(0)
            while True:
                try:
                    lock()
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Timed out acquiring a shared file lock')
                    time.sleep(0.01)
            try:
                yield
            finally:
                unlock()


def _stats_transaction():
    return _file_transaction(STATS_PATH + '.lock', _stats_json_lock)


def read_stats():
    """Read an atomic snapshot; never reset malformed data silently."""
    for attempt in range(50):
        try:
            with open(STATS_PATH, 'r', encoding='utf-8') as stats_file:
                data = json.load(stats_file)
            break
        except FileNotFoundError:
            return {"heroes": {}, "gears": {}}
        except PermissionError:
            # Replacement can briefly hold a Windows delete-sharing lock.
            if attempt == 49:
                raise
            time.sleep(0.005)
    if not isinstance(data, dict):
        raise ValueError('Statistics must contain an object')
    for category in ('heroes', 'gears'):
        values = data.setdefault(category, {})
        if not isinstance(values, dict) or any(
                type(count) is not int or count < 0 for count in values.values()):
            raise ValueError(f'Invalid statistics category: {category}')
    return data


def _write_stats_atomic(data):
    fd, temp_path = tempfile.mkstemp(prefix='stats-', suffix='.tmp',
                                     dir=os.path.dirname(STATS_PATH))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stats_file:
            json.dump(data, stats_file, ensure_ascii=False, indent=2)
        # Windows may deny replacement briefly while a reader has the file open.
        for attempt in range(50):
            try:
                os.replace(temp_path, STATS_PATH)
                break
            except PermissionError:
                if attempt == 49:
                    raise
                time.sleep(0.01)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def write_stats(data):
    with _stats_transaction():
        _write_stats_atomic(data)


def _increment_stats_json(category: str, name: str):
    try:
        if category not in ('heroes', 'gears'):
            raise ValueError(f'Unknown statistics category: {category}')
        with _stats_transaction():
            data = read_stats()
            data[category][name] = data[category].get(name, 0) + 1
            _write_stats_atomic(data)
        return True
    except Exception as exc:
        print(f'[STATS] Could not record {category}: {exc}')
        return False
