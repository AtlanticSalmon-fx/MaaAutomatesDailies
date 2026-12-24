"""Unit tests for zero-dependency RSA PKCS#1 v1.5 manifest verification and mirror-first fallback."""

import base64
import hashlib
import math
import time
import unittest
from unittest import mock

import launcher_update
import maa_update
import mirror_manifest


def now_utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _make_test_rsa_key():
    # Two deterministic 1024-bit primes (product is 2048-bit) for fast pure-Python test signing.
    def is_probable_prime(n):
        if n < 2 or n % 2 == 0:
            return n == 2
        d, s = n - 1, 0
        while d % 2 == 0:
            d //= 2
            s += 1
        for a in (2, 3, 5, 7, 11, 13, 17):
            x = pow(a, d, n)
            if x == 1 or x == n - 1:
                continue
            for _ in range(s - 1):
                x = pow(x, 2, n)
                if x == n - 1:
                    break
            else:
                return False
        return True

    def next_prime(start):
        cand = start | 1
        while not is_probable_prime(cand):
            cand += 2
        return cand

    p = next_prime((1 << 1023) + 123456789)
    q = next_prime((1 << 1023) + 987654321)
    n = p * q
    phi = (p - 1) * (q - 1)
    e = 65537
    assert math.gcd(e, phi) == 1
    d = pow(e, -1, phi)
    return n, e, d


def _sign_pkcs1v15_sha256(payload, n, d):
    k = (n.bit_length() + 7) // 8
    msg = mirror_manifest.canonical_payload_bytes(payload)
    digest_info = mirror_manifest.SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(msg).digest()
    ps = b"\xff" * (k - len(digest_info) - 3)
    em = b"\x00\x01" + ps + b"\x00" + digest_info
    sig_int = pow(int.from_bytes(em, "big"), d, n)
    return base64.b64encode(sig_int.to_bytes(k, "big")).decode("ascii")


class MirrorManifestVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.n, cls.e, cls.d = _make_test_rsa_key()
        cls.keys = {"test-rsa-v1": {"n": format(cls.n, "x"), "e": cls.e}}

    def test_valid_signature_accepted_and_tampering_rejected(self):
        payload = {
            "generated_at": "2026-12-06T00:00:00Z",
            "launcher": {
                "version": "0.16.1",
                "installer_url": "https://mad.kalts.it/dl/mad/v0.16.1/MaaAutomatesDailies-windows-x64.exe",
                "installer_size": 12_000_000,
                "installer_sha256": "a" * 64,
            },
        }
        sig = _sign_pkcs1v15_sha256(payload, self.n, self.d)
        doc = {"payload": payload, "key_id": "test-rsa-v1", "signature": sig}

        verified = mirror_manifest.verify_manifest_document(doc, keys=self.keys)
        self.assertEqual(verified, payload)

        # Tamper payload -> must fail verification
        tampered = {"payload": dict(payload, generated_at="2099-01-01T00:00:00Z"), "key_id": "test-rsa-v1", "signature": sig}
        self.assertIsNone(mirror_manifest.verify_manifest_document(tampered, keys=self.keys))

        # Unknown key_id -> must fail verification
        wrong_key = {"payload": payload, "key_id": "unknown-key", "signature": sig}
        self.assertIsNone(mirror_manifest.verify_manifest_document(wrong_key, keys=self.keys))

    def test_trusted_mirror_url_validation(self):
        self.assertTrue(mirror_manifest.is_trusted_mirror_url("https://mad.kalts.it/dl/mad/v0.16.0/MaaAutomatesDailies-windows-x64.exe"))
        self.assertFalse(mirror_manifest.is_trusted_mirror_url("http://mad.kalts.it/dl/mad/v0.16.0/a.exe"))
        self.assertFalse(mirror_manifest.is_trusted_mirror_url("https://evil.example/dl/mad/a.exe"))
        self.assertFalse(mirror_manifest.is_trusted_mirror_url("https://mad.kalts.it/private/feedback/a.zip"))
        self.assertFalse(mirror_manifest.is_trusted_mirror_url("https://mad.kalts.it/dl/../private/a.zip"))

    def test_launcher_update_prefers_verified_mirror_and_skips_github(self):
        payload = {
            "generated_at": now_utc(),
            "launcher": {
                "version": "0.17.0",
                "installer_url": "https://mad.kalts.it/dl/mad/v0.17.0/MaaAutomatesDailies-windows-x64.exe",
                "installer_size": 12_150_000,
                "installer_sha256": "b" * 64,
            }
        }
        with mock.patch.object(launcher_update, "fetch_verified_manifest", return_value=payload), \
             mock.patch.object(launcher_update, "fetch") as gh_fetch:
            asset = launcher_update.newer_asset("0.16.0", time.monotonic() + 30)
        gh_fetch.assert_not_called()
        self.assertEqual(asset, ("0.17.0", payload["launcher"]["installer_url"], 12_150_000, "b" * 64))

        # Same or newer installed version -> returns None without hitting GitHub
        with mock.patch.object(launcher_update, "fetch_verified_manifest", return_value=payload), \
             mock.patch.object(launcher_update, "fetch") as gh_fetch2:
            self.assertIsNone(launcher_update.newer_asset("0.17.0", time.monotonic() + 30))
        gh_fetch2.assert_not_called()

    def test_maa_update_prefers_verified_mirror_with_github_fallback(self):
        payload = {
            "generated_at": now_utc(),
            "maa": {
                "tag": "v5.11.0",
                "name": "MAA-v5.11.0-win-x64.zip",
                "url": "https://mad.kalts.it/dl/maa/v5.11.0/MAA-v5.11.0-win-x64.zip",
                "size": 95_000_000,
                "sha256": "c" * 64,
            }
        }
        with mock.patch.object(maa_update, "fetch_verified_manifest", return_value=payload), \
             mock.patch.object(maa_update, "remote") as gh_remote:
            tag, asset = maa_update.release_info()
        gh_remote.assert_not_called()
        self.assertEqual(tag, "v5.11.0")
        self.assertEqual(asset["browser_download_url"], payload["maa"]["url"])
        self.assertIn("github.com/MaaAssistantArknights", asset["fallback_url"])
        self.assertEqual(asset["digest"], "sha256:" + "c" * 64)

    def test_official_and_apply_resources_work_without_github_when_mirror_valid(self):
        import json
        from pathlib import Path
        import tempfile
        from zipfile import ZipFile

        commit = "d" * 40
        expected_ts = "2026-12-06 01:00:00.000"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mirror_zip = root / "mirror-res.zip"
            with ZipFile(mirror_zip, "w") as zf:
                zf.writestr(f"MaaResource-{commit}/resource/version.json", json.dumps({"last_updated": expected_ts}))
            zip_bytes = mirror_zip.read_bytes()
            zip_sha = hashlib.sha256(zip_bytes).hexdigest()

            payload = {
                "generated_at": now_utc(),
                "maa_resource": {
                    "commit": commit,
                    "last_updated": expected_ts,
                    "url": f"https://mad.kalts.it/dl/maa-resource/{commit}/MaaResource-{commit}.zip",
                    "size": len(zip_bytes),
                    "sha256": zip_sha,
                }
            }

            def fake_remote(url):
                if "github.com" in url or "githubusercontent.com" in url:
                    raise OSError("GitHub blocked in China")
                if url == maa_update.PATCH:
                    return b'{"StartUp":{}}'
                raise AssertionError(f"Unexpected remote URL: {url}")

            def fake_fetch_file(url, dest, **_kwargs):
                if "github.com" in url:
                    raise OSError("GitHub blocked in China")
                self.assertEqual(url, payload["maa_resource"]["url"])
                Path(dest).write_bytes(zip_bytes)

            stage = root / "stage"
            stage.mkdir()
            (stage / "version.json").write_text(json.dumps({"last_updated": "2026-01-01 00:00:00.000"}), encoding="utf-8")
            work = root / "work"
            work.mkdir()

            with mock.patch.object(maa_update, "fetch_verified_manifest", return_value=payload), \
                 mock.patch.object(maa_update, "remote", side_effect=fake_remote), \
                 mock.patch.object(maa_update, "fetch_file", side_effect=fake_fetch_file):
                rev, ts, patch = maa_update.official_resources()
                self.assertEqual((rev, ts, patch), (commit, expected_ts, b'{"StartUp":{}}'))
                maa_update.apply_resources(stage, work, rev, ts)
            self.assertEqual(maa_update.resource_version(stage), expected_ts)

    def test_launcher_redirects_allow_mirror_dl_only(self):
        from urllib.request import Request

        handler = launcher_update.GitHubRedirects()
        req = Request("https://mad.kalts.it/dl/mad/v0.16.1/MaaAutomatesDailies-windows-x64.exe")
        allowed = handler.redirect_request(req, None, 302, "Found", {}, "https://mad.kalts.it/dl/mad/v0.16.1/file.exe")
        self.assertEqual(allowed.full_url, "https://mad.kalts.it/dl/mad/v0.16.1/file.exe")
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://mad.kalts.it/private/secret.zip")
        with self.assertRaises(ValueError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/dl/file.exe")

    def test_trusted_rsa4096_public_key_is_embedded_and_prune_keeps_latest_two(self):
        from datetime import datetime, timezone
        import os
        import sys
        from pathlib import Path

        key = mirror_manifest.TRUSTED_KEYS.get("mad-release-rsa4096-v1")
        self.assertIsNotNone(key)
        self.assertEqual(int(key["n"], 16).bit_length(), 4096)

        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        import sync_mirror

        class FakeS3:
            def __init__(self):
                self.deleted = []

            def list_objects_v2(self, **_kwargs):
                return {
                    "Contents": [
                        {"Key": "public/dl/mad/v0.14.0/a.exe", "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc)},
                        {"Key": "public/dl/mad/v0.15.0/a.exe", "LastModified": datetime(2026, 2, 1, tzinfo=timezone.utc)},
                        {"Key": "public/dl/mad/v0.16.0/a.exe", "LastModified": datetime(2026, 3, 1, tzinfo=timezone.utc)},
                        {"Key": "public/dl/mad/v0.16.1/a.exe", "LastModified": datetime(2026, 4, 1, tzinfo=timezone.utc)},
                    ],
                    "IsTruncated": False,
                }

            def delete_objects(self, Bucket, Delete):
                self.deleted.extend(o["Key"] for o in Delete["Objects"])

        s3 = FakeS3()
        pruned = sync_mirror.prune_old_versions(s3, "b", "public/dl/mad/", "v0.16.1", keep=2)
        self.assertEqual(set(pruned), {"public/dl/mad/v0.14.0/a.exe", "public/dl/mad/v0.15.0/a.exe"})
        self.assertEqual(set(s3.deleted), set(pruned))

        # Missing R2 env vars: the run must turn red, or the mirror goes stale unnoticed.
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("R2_", "MAD_MANIFEST_"))}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            self.assertEqual(sync_mirror.sync_all(), 1)


if __name__ == "__main__":
    unittest.main()
