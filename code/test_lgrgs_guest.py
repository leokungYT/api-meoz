# -*- coding: utf-8 -*-
"""Unit tests for headless ReID signing, pref XML crypto, and batch creation."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lgrgs_api.client.api import LgrgsApi
from lgrgs_api.client.guest import (
    GUEST_SIGNUP_HMAC_KEY,
    GUEST_SIGNUP_KEY_ID,
    GUEST_SIGNUP_VERSION,
    build_pref_xml,
    decrypt_pref,
    encrypt_pref,
    export_pref_xml,
    load_pref_xml,
    sign_guest_signup,
)
from lgrgs_api.flows import runner, session as store


class GuestSignerTests(unittest.TestCase):
    def test_sign_guest_signup_canonical_hmac(self):
        headers = sign_guest_signup(
            path="/v12.4/signup/guest",
            access_token="c" * 128,
            device_uuid="0123456789abcdef0123456789abcdef",
            app_version="LGRGS/12.4.4;android/12",
            country="TH",
            language="en",
            timestamp=1796525000,
            nonce="nonce-123",
        )
        self.assertEqual(headers["x-guest-timestamp"], "1796525000")
        self.assertEqual(headers["x-guest-nonce"], "nonce-123")

        def h(val: str) -> str:
            return hashlib.sha256(val.encode("utf-8")).hexdigest()

        canonical = "\n".join([
            GUEST_SIGNUP_VERSION,
            GUEST_SIGNUP_KEY_ID,
            "GET",
            "/v12.4/signup/guest",
            "-",
            "1796525000",
            "nonce-123",
            h(""),
            h("c" * 128),
            h("0123456789abcdef0123456789abcdef"),
            h("LGRGS/12.4.4;android/12"),
            h("TH"),
            h("en"),
        ])
        expected = base64.urlsafe_b64encode(
            hmac.new(GUEST_SIGNUP_HMAC_KEY, canonical.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        self.assertEqual(headers["x-guest-signature"], expected)


class PrefXmlCryptoTests(unittest.TestCase):
    def test_encrypt_decrypt_roundtrip_and_xml_export(self):
        device_id = "388e90d29c7432a45cfcf6ec24578978"
        lf_ac = "A" * 280
        blob = encrypt_pref(device_id, lf_ac)
        self.assertEqual(decrypt_pref(device_id, blob), lf_ac)

        xml_text = build_pref_xml(device_id, lf_ac, nation_code="TH", language="en")
        self.assertIn("&#10;", xml_text)
        self.assertIn(f'<string name="_DEVICE_UUID_KEY">{device_id}</string>', xml_text)

        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "out", "test.xml")
            written = export_pref_xml(out_path, device_id, lf_ac, nation_code="TH", language="th")
            self.assertEqual(written, out_path)
            loaded = load_pref_xml(out_path)
            self.assertEqual(loaded["device_id"], device_id)
            self.assertEqual(loaded["lf_ac"], lf_ac)
            self.assertEqual(loaded["nation_code"], "TH")
            self.assertEqual(loaded["language"], "th")
            self.assertEqual(loaded["user_type"], "GUEST")


class ApiProxyTests(unittest.TestCase):
    def test_lgrgs_api_accepts_proxy(self):
        api = LgrgsApi(proxy="http://user:pass@1.2.3.4:8080")
        self.assertFalse(api.session.trust_env)
        self.assertEqual(
            api.session.proxies,
            {"http": "http://user:pass@1.2.3.4:8080", "https": "http://user:pass@1.2.3.4:8080"},
        )


class BatchCreateGuestsTests(unittest.TestCase):
    def test_batch_auto_increment_proxy_retry_and_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            acc_dir = os.path.join(tmp, "accounts")
            xml_dir = os.path.join(tmp, "xmls")
            existing = store.Account(
                name="api_guest_002",
                cookies={"LF_AC": "L" * 280, "udid": "1" * 32, "cc": "C" * 128},
                user_key="u2",
                mid="T0FF00000002",
                rsn="00000002",
                device_id="1" * 32,
            )
            store.save(existing, acc_dir)

            calls = []

            def fake_create_guest_account(name, country="TH", device_id=None, directory=acc_dir, proxy=None, **kwargs):
                calls.append((name, proxy))
                if proxy == "http://bad:1111":
                    raise RuntimeError("proxy timeout")
                acc = store.Account(
                    name=name,
                    cookies={"LF_AC": "Z" * 280, "udid": "2" * 32, "cc": "Y" * 128},
                    user_key="uk_" + name,
                    mid="T0FF00000003",
                    rsn="abcd1234",
                    user_type="GUEST",
                    level=1,
                    device_id="2" * 32,
                )
                store.save(acc, directory)
                return acc

            with mock.patch.object(runner, "create_guest_account", side_effect=fake_create_guest_account):
                rows = runner.batch_create_guests(
                    count=1,
                    prefix="api_guest",
                    proxies=["http://bad:1111", "http://good:2222"],
                    xml_dir=xml_dir,
                    delay=0.0,
                    directory=acc_dir,
                )

            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["ok"])
            self.assertEqual(rows[0]["name"], "api_guest_003")
            self.assertEqual(rows[0]["proxy"], "http://good:2222")
            self.assertEqual(calls, [("api_guest_003", "http://bad:1111"), ("api_guest_003", "http://good:2222")])
            self.assertTrue(os.path.isfile(rows[0]["xml"]))
            loaded = load_pref_xml(rows[0]["xml"])
            self.assertEqual(loaded["lf_ac"], "Z" * 280)


if __name__ == "__main__":
    unittest.main()
