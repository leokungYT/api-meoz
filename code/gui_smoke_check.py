# -*- coding: utf-8 -*-
"""GUI smoke check: build the dashboard and exercise the selectors.

Not part of the shipped app. Run from the project root with a Tk-enabled Python:
    python code/gui_smoke_check.py

It builds the real dashboard against temporary settings/proxy files, so it never
touches the operator's saved preferences. Exit code 0 means every menu entry
resolved to its mode value in both languages and the schedule roundtrip held.
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import tkinter as tk

from src import settings as settings_mod
from src.automation import proxy_bridge
from src.gui.main_window import BotGUI
from src.gui.theme import BOT_MENU, _cat_display, _mode_display


def main():
    # Never touch the operator's real settings/proxy files while smoke-testing.
    tmp = tempfile.mkdtemp(prefix="gui-smoke-")
    original = (settings_mod.SETTINGS_PATH,
                proxy_bridge.config.PROXY_CONFIG_PATH,
                proxy_bridge.config.PROXY_LIST_PATH)
    settings_mod.SETTINGS_PATH = os.path.join(tmp, "settings.json")
    proxy_bridge.config.PROXY_CONFIG_PATH = os.path.join(tmp, "proxy.ini")
    proxy_bridge.config.PROXY_LIST_PATH = os.path.join(tmp, "proxy.txt")

    root = tk.Tk()
    root.withdraw()
    try:
        app = BotGUI(root)
        root.update_idletasks()
        failures = _run_checks(app, root)
    finally:
        root.destroy()
        (settings_mod.SETTINGS_PATH,
         proxy_bridge.config.PROXY_CONFIG_PATH,
         proxy_bridge.config.PROXY_LIST_PATH) = original

    if failures:
        print("FAIL")
        for item in failures:
            print(" -", item)
        return 1
    print("OK: dashboard selectors, i18n and schedule roundtrip")
    return 0


def _run_checks(app, root):
    failures = []

    # 1. Every category is selectable and every menu entry resolves to its value.
    for i, cat in enumerate(BOT_MENU):
        app._cb_cat.current(i)
        app._on_cat_change()
        assert app._cat_key == cat, (app._cat_key, cat)
        values = [v for _, v in app._mode_items]
        expected = [v for _, v in BOT_MENU[cat]]
        if values != expected:
            failures.append(f"category {cat}: {values} != {expected}")
        for j, (label, value) in enumerate(app._mode_items):
            app._cb_mode.current(j)
            got = app._get_selected_mode_value()
            if got != value:
                failures.append(f"{cat}/{label}: selected {got!r} expected {value!r}")

    # 2. Language toggle keeps the selected mode and localizes labels.
    app._cb_cat.current(0)
    app._on_cat_change()
    app._cb_mode.current(1)
    before = app._get_selected_mode_value()
    app._toggle_lang()
    root.update_idletasks()
    after = app._get_selected_mode_value()
    if before != after:
        failures.append(f"language toggle changed mode {before!r} -> {after!r}")
    if app._lang != "en":
        failures.append("language did not switch to en")
    en_labels = [label for label, _ in app._mode_items]
    if any(label.startswith(("ล็อคอิน", "สุ่ม", "สร้าง", "รีไอดี")) for label in en_labels):
        failures.append(f"english mode labels still Thai: {en_labels[:3]}")
    app._toggle_lang()
    root.update_idletasks()
    if app._lang != "th":
        failures.append("language did not switch back to th")

    # 3. Schedule selector roundtrip stores a stable value, not a localized label.
    app._cb_sched_mode.current(2)
    value = app._sched_mode_value()
    app._save_schedule()
    saved = app._settings.value("schedule") or {}
    if saved.get("mode_value") != value:
        failures.append(f"schedule stored {saved.get('mode_value')!r} expected {value!r}")
    app._rebuild_schedule_modes(value)
    if app._sched_mode_value() != value:
        failures.append("schedule mode not restored by value")
    app._toggle_lang()
    root.update_idletasks()
    if app._sched_mode_value() != value:
        failures.append("schedule mode changed after language toggle")
    app._toggle_lang()

    # 4. Device table / card view render without devices.
    app._refresh_devices()
    app._toggle_view_mode()
    root.update_idletasks()
    app._toggle_view_mode()

    # 5. Helper labels stay sane.
    for cat in BOT_MENU:
        if not _cat_display(cat, "en"):
            failures.append(f"no english name for {cat}")
    for _, items in BOT_MENU.items():
        for _label, value in items:
            if _mode_display(value, "en") == value:
                failures.append(f"no english label for mode {value}")

    return failures


if __name__ == "__main__":
    sys.exit(main())
