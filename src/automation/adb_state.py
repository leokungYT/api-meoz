# -*- coding: utf-8 -*-
"""Short-lived foreground checks scoped to one ADB device connection."""
import threading
import time

WINDOW_FOCUS_COMMAND = 'dumpsys window | grep mCurrentFocus'
WINDOW_FOCUS_INTERVAL = 5.0


def changes_window_focus(command):
    text = str(command).strip()
    if text.startswith(('am start ', 'am start-activity ', 'am force-stop ',
                        'am kill ', 'pm clear ', 'monkey ', 'reboot')):
        return True
    if text.startswith('input keyevent '):
        keys = set(text.split()[2:])
        return bool(keys & {'3', '4', '26', '187', 'HOME', 'BACK', 'POWER', 'APP_SWITCH',
                            'KEYCODE_HOME', 'KEYCODE_BACK', 'KEYCODE_POWER', 'KEYCODE_APP_SWITCH'})
    return False


class WindowFocusCache:
    def __init__(self, interval=WINDOW_FOCUS_INTERVAL):
        self.interval = interval
        self._value = None
        self._expires = 0.0
        self._generation = 0
        self._lock = threading.Lock()
        self._query_lock = threading.Lock()

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._value = None
            self._expires = 0.0

    def read(self, device, force=False):
        # Serialize readers, but never hold the state lock during ADB I/O:
        # another thread must remain able to invalidate while it changes apps.
        with self._query_lock:
            with self._lock:
                if not force and self._value is not None and time.monotonic() < self._expires:
                    return self._value
                generation = self._generation
            try:
                value = device.shell(WINDOW_FOCUS_COMMAND)
            except Exception:
                self.invalidate()
                raise
            # Transient focus and launcher results should not delay recovery.
            cacheable = (isinstance(value, str) and 'mCurrentFocus' in value
                         and 'Window{' in value and 'null' not in value.lower()
                         and 'launcher' not in value.lower())
            with self._lock:
                if generation == self._generation:
                    self._value = value if cacheable else None
                    self._expires = time.monotonic() + self.interval if cacheable else 0.0
            return value
