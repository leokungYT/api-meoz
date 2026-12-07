# -*- coding: utf-8 -*-
import time
import random

from colorama import Fore

from src.imaging import _tick_gc, is_black_screen_fullmatch, screenshots_are_identical
from src.automation.tooladb import tooladb
from src.runtime_status import track_device, report_action

class checkretry():

    @staticmethod
    def _watchdog_core(dv, action_defs, label="WATCHDOG", log_color=Fore.WHITE):
        """Core watchdog loop shared by all check_retry_play variants.

        action_defs: list of tuples
            ('click', img_path)
            ('tap',   img_path, x, y)
            ('back',  img_path)
        """
        dv = track_device(dv)
        t = tooladb(dv, label=label, log_color=log_color)

        def _run(spec):
            kind = spec[0]
            if kind == 'click':
                return t.click(spec[1], sleep=0.5, refresh=False)
            if kind == 'tap':
                return t.found_tap(spec[1], spec[2], spec[3], sleep=0.5, refresh=False)
            if kind == 'back':
                if t.found(spec[1]):
                    t.key("KEYCODE_BACK")
                    time.sleep(0.5)
                    return True
                return False
            return False

        BLACK_SCREEN_CHECK = 'bin/pic/black.png'
        _force_stop_counter = 0
        _FORCE_STOP_INTERVAL = 300

        while True:
            try:
                _tick_gc()

                _force_stop_counter += 1
                if _force_stop_counter >= _FORCE_STOP_INTERVAL:
                    _force_stop_counter = 0
                    dv.shell("am force-stop com.android.gallery3d")
                    dv.shell("am force-stop com.android.vending")
                    dv.shell("am force-stop com.android.settings")
                    dv.shell("am force-stop com.mumu.store")
                    dv.shell("am force-stop com.speedsoftware.rootexplorer")
                    time.sleep(0.3)

                t.snap()

                if is_black_screen_fullmatch(t.img, BLACK_SCREEN_CHECK):
                    report_action('พบจอดำ — รอตรวจว่าหน้าจอค้างหรือไม่')
                    snapshot_img = t.img.copy()
                    time.sleep(random.uniform(20, 30))
                    t.snap()
                    if screenshots_are_identical(snapshot_img, t.img):
                        report_action('หน้าจอค้าง — กำลังปิดเกม')
                        dv.shell("am force-stop com.linecorp.LGRGS")
                    del snapshot_img
                    continue

                action_taken = False
                for spec in action_defs:
                    time.sleep(0.05)          # CPU breathing between each template check
                    if _run(spec):
                        action_taken = True
                        break

                sleep_time = 0.5 if action_taken else random.uniform(1, 3)
                time.sleep(sleep_time)

            except Exception as e:
                report_action(f'Watchdog พบข้อผิดพลาด: {type(e).__name__}')
                print(f"[{label}] Retry check failed: {e}")
                if any(word in str(e).lower() for word in
                       ('connection', 'disconnected', 'closed', 'broken', 'reset', 'refused')):
                    raise
                time.sleep(5)

    _ACTIONS_REID = [
        ('click', 'bin/pic/accept2.png'),
        ('click', 'bin/pic/Xdowload.png'),
        ('tap',   'bin/pic/unknow_error.png', 476, 356),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/treasure.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/purchase.png', 384, 492),
        ('tap',   'bin/pic/masterlevel.png', 477, 404),
        ('tap',   'bin/pic/bonus_ok2.png', 475, 468),
        ('click', 'bin/pic/retry.png'),
        ('tap',   'bin/pic/lose.png', 631, 454),
        ('click', 'bin/pic/X2.png'),
        ('click', 'bin/pic/play.png'),
        ('tap',   'bin/pic/shop.png', 27, 27),
        ('tap',   'bin/pic/moveto.png', 474, 362),
        ('tap',   'bin/pic/Puzzle.png', 744, 105),
        ('tap',   'bin/pic/belevel.png', 474, 360),
        ('back',  'bin/pic/apple3.png'),
        ('tap',   'bin/pic/CMS.png', 818, 37),
        ('click', 'bin/pic/allterm.png'),
        ('click', 'bin/pic/unless.png'),
        ('tap',   'bin/pic/Gold.png', 824, 48),
        ('tap',   'bin/pic/Gold2.png', 824, 48),
        ('tap',   'bin/pic/exit_note.png', 923, 35),
        ('tap',   'bin/pic/authfail.png', 474, 358),
        ('tap',   'bin/pic/bonus_ok.png', 475, 459),
        ('tap',   'bin/pic/sale.png', 821, 47),
        ('click', 'bin/pic/accept.png'),
        ('tap',   'bin/pic/Puzzleok.png', 477, 431),
    ]

    _ACTIONS_NORMAL = [
        ('tap',   'bin/pic/unknow_error.png', 476, 356),
        ('click', 'bin/pic/Xdowload.png'),
        ('tap',   'bin/pic/event_raid1.png', 175, 134),
        ('tap',   'bin/pic/event_raid3.png', 685, 378),
        ('tap',   'bin/pic/event_raid5.png', 755, 224),
        ('tap',   'bin/pic/event_raid7.png', 30, 25),
        ('click', 'bin/pic/event_raid2.png'),
        ('click', 'bin/pic/event_raid4.png'),
        ('click', 'bin/pic/event_raid6.png'),
        ('tap',   'bin/pic/bingo01.png', 41, 235),
        ('tap',   'bin/pic/bingo03.png', 39, 163),
        ('tap',   'bin/pic/bingo03.png', 41, 235),
        ('click', 'bin/pic/accept2.png'),
        ('click', 'bin/pic/r11.png'),
        ('click', 'bin/pic/event_space1.png'),
        ('back',  'bin/pic/event_space2.png'),
        ('tap',   'bin/pic/comeback.png', 841, 47),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice11.png', 42, 158),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('click', 'bin/pic/r4.png'),
        ('click', 'bin/pic/special_stage.png'),
        ('back',  'bin/pic/special_stage1.png'),
        ('back',  'bin/pic/special_stage2.png'),
        ('tap',   'bin/pic/r1.png', 322, 454),
        ('tap',   'bin/pic/r2.png', 625, 460),
        ('tap',   'bin/pic/r3.png', 673, 475),
        ('tap',   'bin/pic/r5.png', 764, 473),
        ('tap',   'bin/pic/r6.png', 321, 435),
        ('tap',   'bin/pic/r7.png', 746, 109),
        ('tap',   'bin/pic/r8.png', 740, 123),
        ('tap',   'bin/pic/r10.png', 879, 491),
        ('click', 'bin/pic/r9.png'),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/labskip.png', 875, 488),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/purchase.png', 384, 492),
        ('tap',   'bin/pic/masterlevel.png', 477, 404),
        ('tap',   'bin/pic/bonus_ok2.png', 475, 468),
        ('tap',   'bin/pic/Puzzleok.png', 477, 431),
        ('click', 'bin/pic/retry.png'),
        ('tap',   'bin/pic/lose.png', 631, 454),
        ('click', 'bin/pic/X2.png'),
        ('click', 'bin/pic/play.png'),
        ('tap',   'bin/pic/shop.png', 27, 27),
        ('tap',   'bin/pic/level!.png', 509, 132),
        ('back',  'bin/pic/apple3.png'),
        ('click', 'bin/pic/allterm.png'),
        ('click', 'bin/pic/unless.png'),
        ('tap',   'bin/pic/Gold.png', 824, 48),
        ('tap',   'bin/pic/Gold2.png', 824, 48),
        ('tap',   'bin/pic/main.png', 29, 25),
        ('tap',   'bin/pic/exit_note.png', 923, 35),
        ('tap',   'bin/pic/authfail.png', 474, 358),
        ('tap',   'bin/pic/bonus_ok.png', 475, 459),
        ('back',  'bin/pic/bingo02.png'),
        ('tap',   'bin/pic/infinitower.png', 41, 235),
        ('tap',   'bin/pic/sale.png', 821, 47),
        ('tap',   'bin/pic/joinguild.png', 649, 146),
        ('back',  'bin/pic/joinguild2.png'),
        ('click', 'bin/pic/accept.png'),
        ('tap',   'bin/pic/event_wheel.png', 29, 25),
        ('tap',   'bin/pic/swapshop1.png', 677, 158),
        ('tap',   'bin/pic/swapshop2.png', 677, 158),
        ('tap',   'bin/pic/unlock_advent.png', 747, 116),
    ]

    _ACTIONS_2 = [
        ('tap',   'bin/pic/unknow_error.png', 476, 356),
        ('click', 'bin/pic/Xdowload.png'),
        ('tap',   'bin/pic/event_raid1.png', 175, 134),
        ('tap',   'bin/pic/event_raid3.png', 685, 378),
        ('tap',   'bin/pic/event_raid5.png', 755, 224),
        ('tap',   'bin/pic/event_raid7.png', 30, 25),
        ('click', 'bin/pic/event_raid2.png'),
        ('click', 'bin/pic/event_raid4.png'),
        ('click', 'bin/pic/event_raid6.png'),
        ('tap',   'bin/pic/bingo01.png', 41, 235),
        ('tap',   'bin/pic/bingo03.png', 39, 163),
        ('tap',   'bin/pic/bingo03.png', 41, 235),
        ('click', 'bin/pic/accept2.png'),
        ('click', 'bin/pic/r11.png'),
        ('back',  'bin/pic/event_space2.png'),
        ('tap',   'bin/pic/comeback.png', 841, 47),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice11.png', 42, 158),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('click', 'bin/pic/r4.png'),
        ('click', 'bin/pic/special_stage.png'),
        ('back',  'bin/pic/special_stage1.png'),
        ('back',  'bin/pic/special_stage2.png'),
        ('tap',   'bin/pic/r1.png', 322, 454),
        ('tap',   'bin/pic/r2.png', 625, 460),
        ('tap',   'bin/pic/r3.png', 673, 475),
        ('tap',   'bin/pic/r5.png', 764, 473),
        ('tap',   'bin/pic/r6.png', 321, 435),
        ('tap',   'bin/pic/r7.png', 746, 109),
        ('tap',   'bin/pic/r8.png', 740, 123),
        ('click', 'bin/pic/r9.png'),
        ('tap',   'bin/pic/r10.png', 879, 491),
        ('tap',   'bin/pic/collection.png', 27, 27),
        ('tap',   'bin/pic/endgame.png', 407, 358),
        ('tap',   'bin/pic/event_dice1.png', 42, 235),
        ('back',  'bin/pic/event_dice2.png'),
        ('back',  'bin/pic/event_spacetrain.png'),
        ('tap',   'bin/pic/labskip.png', 875, 488),
        ('tap',   'bin/pic/purchase.png', 384, 492),
        ('tap',   'bin/pic/masterlevel.png', 477, 404),
        ('tap',   'bin/pic/bonus_ok2.png', 475, 468),
        ('tap',   'bin/pic/Puzzleok.png', 477, 431),
        ('click', 'bin/pic/retry.png'),
        ('tap',   'bin/pic/lose.png', 631, 454),
        ('click', 'bin/pic/X2.png'),
        ('click', 'bin/pic/play.png'),
        ('tap',   'bin/pic/shop.png', 27, 27),
        ('tap',   'bin/pic/level!.png', 509, 132),
        ('back',  'bin/pic/apple3.png'),
        ('click', 'bin/pic/allterm.png'),
        ('click', 'bin/pic/unless.png'),
        ('tap',   'bin/pic/Gold.png', 824, 48),
        ('tap',   'bin/pic/Gold2.png', 824, 48),
        ('tap',   'bin/pic/exit_note.png', 923, 35),
        ('tap',   'bin/pic/authfail.png', 474, 358),
        ('tap',   'bin/pic/bonus_ok.png', 475, 459),
        ('tap',   'bin/pic/bingo01.png', 41, 235),
        ('tap',   'bin/pic/bingo03.png', 39, 163),
        ('tap',   'bin/pic/bingo03.png', 41, 235),
        ('back',  'bin/pic/bingo02.png'),
        ('tap',   'bin/pic/infinitower.png', 41, 235),
        ('tap',   'bin/pic/sale.png', 821, 47),
        ('tap',   'bin/pic/joinguild.png', 649, 146),
        ('back',  'bin/pic/joinguild2.png'),
        ('click', 'bin/pic/accept.png'),
        ('tap',   'bin/pic/event_wheel.png', 29, 25),
        ('tap',   'bin/pic/swapshop1.png', 677, 158),
        ('tap',   'bin/pic/swapshop2.png', 677, 158),
        ('tap',   'bin/pic/unlock_advent.png', 747, 116),
    ]

    # ── public entry points (names preserved for getattr dispatch) ────────────

    def check_retry_play_REID(dv):
        checkretry._watchdog_core(dv, checkretry._ACTIONS_REID,
                                  label="RETRY-REID", log_color=Fore.MAGENTA)

    def check_retry_play(dv):
        checkretry._watchdog_core(dv, checkretry._ACTIONS_NORMAL,
                                  label="RETRY", log_color=Fore.LIGHTBLUE_EX)

    def check_retry_play2(dv):
        checkretry._watchdog_core(dv, checkretry._ACTIONS_2)
