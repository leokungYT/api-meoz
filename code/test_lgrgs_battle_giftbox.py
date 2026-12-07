# -*- coding: utf-8 -*-
"""Unit tests for battle encryption, battleLog builder, tutorial, and giftbox flows."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
import zlib
from unittest import mock

from Crypto.Cipher import AES
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import unpad

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lgrgs_api.client import catalog
from lgrgs_api.client.api import GachaPull, LgrgsApi, LoginResult, StageEntry
from lgrgs_api.client.battle_crypto import (
    BattleCipher,
    build_battle_log,
    compute_icu,
    decrypt_battle_value,
    encode_bt,
    encrypt_battle_value,
    rsa_encrypt_value,
)
from lgrgs_api.flows import runner, session as store


def _md5_16_upper(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:16].upper()


class BattleCryptoTests(unittest.TestCase):
    def test_symmetric_roundtrip(self):
        uid = "reqk5a9t9q4yr118m6gw736glp1nzfc"
        bsn = 1532997492
        token = encrypt_battle_value("true", uid, bsn, iv=b"\x01" * 16)
        self.assertEqual(decrypt_battle_value(token, uid, bsn), "true")
        self.assertEqual(
            BattleCipher(bsn).derive_key(uid),
            BattleCipher(bsn).derive_key(uid),
        )

    def test_rsa_encrypt_no_padding_512_length_and_decrypt(self):
        # Test raw RSA_NO_PADDING behavior with a deterministic 1024-bit key
        # (PyCryptodome generate minimum is 1024, math works identically for 512).
        key = RSA.generate(1024)
        pt = "true"
        b64_full = rsa_encrypt_value(pt, key.n, key.e, strip_last_char=False)
        b64_cut = rsa_encrypt_value(pt, key.n, key.e, strip_last_char=True)
        self.assertEqual(len(b64_cut), len(b64_full) - 1)
        ct = base64.b64decode(b64_full)
        dec = pow(int.from_bytes(ct, "big"), key.d, key.n).to_bytes(key.size_in_bytes(), "big")
        self.assertEqual(dec.rstrip(b" ").decode("utf-8"), pt)

    def test_compute_icu_decrypts_modulus_digest(self):
        rsn = "60f54ac5"
        bsn = 1532997492
        modulus = "123456789012345678901234567890"
        iv = b"\x02" * 16
        icu = compute_icu(rsn, bsn, modulus, iv=iv)
        raw = base64.b64decode(icu)
        self.assertEqual(raw[:16], iv)
        key = _md5_16_upper(_md5_16_upper(rsn) + _md5_16_upper(str(bsn))).encode("ascii")
        pt = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(raw[16:]), 16).decode("ascii")
        self.assertEqual(pt, _md5_16_upper(modulus))

    def test_encode_bt_roundtrip(self):
        encoded = encode_bt()
        raw = zlib.decompress(base64.b64decode(encoded)).decode("utf-8")
        self.assertTrue(raw.endswith("\n"))
        parsed = json.loads(raw)
        self.assertEqual(parsed, ["0" * 26] * 16)

    def test_build_battle_log_rsa_and_symmetric(self):
        key = RSA.generate(1024)
        entry = StageEntry.from_payload(
            {
                "battleSn": 99887766,
                "enemyTowerHp": 4000,
                "isEnterable": True,
                "machine": {"machineCode": "twr01", "attack": 600, "hp": 15000},
                "playerUnitTeams": {"team1": [{"unitLevel": 6}, {"unitLevel": 4}]},
                "rsaKeyBase": {"modulus": str(key.n), "exponent": str(key.e)},
            },
            stage_code="st04",
        )
        log = build_battle_log("st04", 99887766, entry, rsn="abcd1234", duration_sec=12)
        self.assertEqual(log["bm"], 0)
        self.assertEqual(log["stc"], "st04")
        self.assertEqual(log["pt"], 12)
        self.assertEqual(log["atw"], "4000")
        self.assertEqual(log["us"]["uls"], [6, 4])
        self.assertIn("icu", log)
        self.assertEqual(log["e"][0]["et"], "TOWER_DMG_HP")
        self.assertEqual(log["e"][1]["v"], "4000/0")
        self.assertEqual(log["e"][2]["et"], "END")

        sym_log = build_battle_log(
            "st04", 99887766, entry,
            rsn="abcd1234", uid="uid-test-1", symmetric=True, duration_sec=3,
        )
        self.assertEqual(decrypt_battle_value(sym_log["win_e"], "uid-test-1", 99887766), "true")
        self.assertEqual(decrypt_battle_value(sym_log["sn_e"], "uid-test-1", 99887766), "99887766")


class ApiAndRunnerTests(unittest.TestCase):
    def test_api_giftbox_tutorial_and_stage_win(self):
        api = LgrgsApi(min_interval=0.0)
        api.login_result = LoginResult.from_payload({
            "id": "uid-1", "mid": "MID1", "rsn": "rsn1", "userType": "GUEST",
            "level": 4, "ruby": {"total": 29}, "coin": {"total": 14500},
            "token": "tok", "lastStageCode": "st02",
        })
        key = RSA.generate(1024)
        calls = []

        def fake_call(method, path, **kwargs):
            calls.append((method, path, kwargs))
            if path.startswith("/stage/enter/"):
                return {
                    "battleSn": 123456,
                    "enemyTowerHp": 3000,
                    "isEnterable": True,
                    "machine": {"machineCode": "twr01", "attack": 600, "hp": 15000},
                    "rsaKeyBase": {"modulus": str(key.n), "exponent": str(key.e)},
                }
            if path.startswith("/stage/save/"):
                return {"battleResult": {"rewardedCoin": 7000, "afterRewardStage": {"complete": True}}}
            return {"ok": True}

        with mock.patch.object(api, "call", side_effect=fake_call):
            with self.assertRaises(ValueError):
                api.giftbox_receive_all("invalid")
            api.giftbox_receive("gift", 777)
            api.giftbox_receive_all("friendship")
            api.giftbox_ad_receive(56111656, 2)
            api.tutorial_confirm("HOME_INTRO")
            api.tutorial_units_save()
            api.tutorial_units_reinforce(111, [222, 333])
            api.tutorial_gacha_play("grp_gacha_tuto_12.4", 1)
            api.player_set_name("TestNick")
            with mock.patch("lgrgs_api.client.api.time.sleep") as m_sleep:
                win = api.stage_win("st03", wait_sec=5)
                m_sleep.assert_called_once_with(5)
                self.assertEqual(win["battle_sn"], 123456)
                self.assertEqual(win["enemy_tower_hp"], 3000)

        paths = [c[1] for c in calls]
        self.assertIn("/giftbox/gift/receive/777", paths)
        self.assertIn("/giftbox/friendship/receive/all", paths)
        self.assertIn("/giftbox/ad/receive/56111656/2", paths)
        self.assertIn("/tutorial/confirm/HOME_INTRO", paths)
        self.assertIn("/tutorial/player/units/save", paths)
        self.assertIn("/tutorial/player/units/reinforce", paths)
        self.assertIn("/tutorial/gachagroup/play", paths)
        self.assertIn("/player/name", paths)
        self.assertIn("/stage/save/123456/st03", paths)

    def test_runner_proxy_claim_and_tutorial(self):
        with tempfile.TemporaryDirectory() as tmp:
            acct = store.Account(
                name="demo",
                cookies={"LF_AC": "tok", "udid": "u1", "cc": "c1"},
                user_key="uid-1",
                rsn="rsn-1",
                last_stage="st02",
            )
            store.save(acct, tmp)
            api_with_proxy = runner.open_session(acct, proxy="http://127.0.0.1:8888")
            self.assertEqual(api_with_proxy.session.proxies["http"], "http://127.0.0.1:8888")

            prefs_path = runner.export_cocos_prefs("demo", directory=tmp)
            with open(prefs_path, encoding="utf-8") as fh:
                prefs_xml = fh.read()
            uid_md5 = hashlib.md5(b"uid-1").hexdigest().upper()
            self.assertIn(f"COMPLETE_SEASON3_HOME_TUTORIAL{uid_md5}", prefs_xml)

            fake_login = LoginResult.from_payload({
                "id": "uid-1", "mid": "M1", "rsn": "rsn-1", "userType": "GUEST",
                "level": 4, "ruby": {"total": 29}, "coin": {"total": 14500},
                "token": "t", "lastStageCode": "st02",
                "tutorialStep": {"START": True, "HOME_INTRO": False},
            })

            def _fake_api(account, proxy=None):
                m = mock.MagicMock(spec=LgrgsApi)
                m.login_result = fake_login
                m.login.return_value = fake_login
                m.dump_cookies.return_value = dict(account.cookies)
                m.player_units_equip.return_value = {"player": {"availableName": False, "userName": "rsn-1"}}
                m.player_set_name.return_value = {"availableName": True, "userName": "rsn-1"}
                m.giftbox_receive_all.return_value = {"received": {}, "giftBox": {}}
                m.tutorial_confirm.return_value = True
                m.tutorial_units_save.return_value = {"playerUnitTeamGroupMap": {}}
                m.stage_win.return_value = {
                    "stage_code": "st02", "battle_sn": 555, "enemy_tower_hp": 2000,
                    "wait_sec": 3,
                    "save": {"battleResult": {"rewardedCoin": 7000, "afterRewardPlayer": {"level": 4, "lastStageCode": "st02"}, "afterRewardStage": {"clearCount": 1, "complete": True}}},
                }
                return m

            with mock.patch("lgrgs_api.flows.runner.open_session", side_effect=_fake_api):
                gb = runner.claim_giftbox("demo", box_type="all", directory=tmp, proxy="http://p:1")
                self.assertEqual(gb["mode"], "all")
                self.assertIn("gift", gb["claimed"])
                self.assertIn("friendship", gb["claimed"])

                clr = runner.stage_clear("demo", stage_code="st02", wait_sec=3, directory=tmp)
                self.assertEqual(clr["clears"], 1)
                self.assertEqual(clr["results"][0]["rewarded_coin"], 7000)

                tut = runner.run_tutorial("demo", steps=["SET_NAME", "HOME_INTRO", "UNITS_SAVE"], directory=tmp)
                self.assertEqual(len(tut["actions"]), 3)
                tut_all = runner.run_tutorial("demo", directory=tmp)
                self.assertTrue(any(a["step"] == "SET_NAME" for a in tut_all["actions"]))

    def test_catalog_match_gacha_pull_and_check_account(self):
        self.assertEqual(catalog.resolve_name("u1649u-mi")["en"], "UA High 1-A Izuku")
        self.assertEqual(catalog.resolve_name("eq_2612_wpn_07")["en"], "[MHA] Grenade Bracer")

        unit_pull = GachaPull.from_payload({
            "reserveSeq": 42,
            "usedTickets": 1,
            "gachaResults": [{
                "rewards": [
                    {"rewarded": True, "rewardUnit": {"unitCode": "u1649u-mi", "unitLevel": 1, "invenId": 1001, "grade": 8}},
                    {"rewarded": True, "rewardUnit": {"unitCode": "u32-brown", "unitLevel": 1, "invenId": 1002, "grade": 3}},
                ],
            }],
        }, group_id="grp_gacha_3", gacha_id="gacha_grp_1521", gacha_index=1)
        self.assertEqual(unit_pull.units[0]["type"], "UNIT")
        self.assertEqual(unit_pull.units[0]["code"], "u1649u-mi")

        equip_pull = GachaPull.from_payload({
            "reserveSeq": 43,
            "usedRubies": 40,
            "gachaResults": [{"rewards": [{"rewarded": True, "rewardEquip": {"equipCode": "eq_2612_amr_18", "equipLevel": 1, "invenId": 2001, "grade": 8}}]}],
        }, group_id="g_grp_gacha_9", gacha_id="g_gacha_grp_1042", gacha_index=1)
        self.assertEqual(equip_pull.units[0]["type"], "EQUIP")
        self.assertEqual(equip_pull.units[0]["code"], "eq_2612_amr_18")

        v_hit = catalog.match_items(unit_pull.units, presets=["mha"])
        self.assertTrue(v_hit["keep"])
        self.assertEqual([m["code"] for m in v_hit["matched"]], ["u1649u-mi"])

        v_name = catalog.match_items([{"code": "u1591u-hr"}], targets=["Sharp-Tongued"])
        self.assertTrue(v_name["keep"])

        v_miss = catalog.match_items([{"code": "u32-brown", "grade": 3}], presets=["mha"], ignore_codes=catalog.STARTER_UNIT_CODES)
        self.assertFalse(v_miss["keep"])

        with tempfile.TemporaryDirectory() as tmp:
            export_dir = os.path.join(tmp, "kept")
            acct = store.Account(
                name="reroll_1",
                cookies={"LF_AC": "tok", "udid": "0123456789abcdef0123456789abcdef", "cc": "c1"},
                user_key="uid-reroll-1",
                rsn="hero1234",
                device_id="0123456789abcdef0123456789abcdef",
            )
            store.save(acct, tmp)
            fake_login = LoginResult.from_payload({
                "id": "uid-reroll-1", "mid": "M9", "rsn": "hero1234", "userType": "GUEST",
                "level": 3, "ruby": {"total": 26}, "coin": {"total": 14500}, "token": "t",
            })

            def _fake_api(account, proxy=None):
                m = mock.MagicMock(spec=LgrgsApi)
                m.login_result = fake_login
                m.login.return_value = fake_login
                m.dump_cookies.return_value = dict(account.cookies)
                m.player_units_equip.return_value = {
                    "playerUnits": [
                        {"unitCode": "u32-brown", "grade": 3, "unitLevel": 6, "invenId": 1},
                        {"unitCode": "u1651u-al", "grade": 8, "unitLevel": 1, "invenId": 2},
                    ]
                }
                m.gacha_info.return_value = {
                    "gachaGroupResponseList": [{"gachaGroup": {"groupId": "grp_gacha_8", "gachaGroupInfos": [{"gachaId": "gacha_grp_1519", "gachaIndex": 1}]}}]
                }
                m.gacha_pull.return_value = unit_pull
                return m

            with mock.patch("lgrgs_api.flows.runner.open_session", side_effect=_fake_api):
                chk = runner.check_account("reroll_1", presets=["mha"], export_dir=export_dir, directory=tmp)
                self.assertTrue(chk["keep"])
                self.assertEqual([m["code"] for m in chk["matched"]], ["u1651u-al"])
                self.assertTrue(os.path.exists(chk["exported"]["pref_xml"]))
                self.assertTrue(os.path.exists(chk["exported"]["cocos_xml"]))

                pulled = runner.gacha_pull_and_check(
                    "reroll_1", group_id="grp_gacha_8", gacha_index=1, presets=["heros"], directory=tmp,
                )
                self.assertFalse(pulled["keep"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
