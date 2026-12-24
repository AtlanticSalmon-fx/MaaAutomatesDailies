"""Updates must not stop silently, install unverified files or leave a broken folder behind."""

import contextlib
import hashlib
from http.client import BadStatusLine, IncompleteRead
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
from zipfile import ZipFile

import windows_stand_ins  # noqa: F401
import game_update
import launcher_update
import maa_update
import mirror_manifest


def stamp(hours_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours_ago * 3600))


def manifest(hours_ago):
    return {
        "generated_at": stamp(hours_ago),
        "launcher": {"version": "1.0.0", "installer_size": 9, "installer_sha256": "a" * 64,
                     "installer_url": "https://mad.kalts.it/dl/mad/v1.0.0/MaaAutomatesDailies-windows-x64.exe"},
        "maa": {"tag": "v6.0.0", "name": "MAA-v6.0.0-win-x64.zip", "size": 9, "sha256": "b" * 64,
                "url": "https://mad.kalts.it/dl/maa/v6.0.0/MAA-v6.0.0-win-x64.zip"},
        "maa_resource": {"commit": "c" * 40, "last_updated": "2026-12-01 00:00:00.000"},
    }


class ManifestAgeTests(unittest.TestCase):
    def test_age(self):
        self.assertTrue(mirror_manifest.is_fresh(manifest(47)))
        for payload in (manifest(49), {}, {"generated_at": None}, {"generated_at": "yesterday"}):
            self.assertFalse(mirror_manifest.is_fresh(payload))

    def test_broken_reply_counts_as_no_answer(self):
        for problem in (IncompleteRead(b"{"), BadStatusLine("x"), OSError("reset")):
            with self.subTest(problem=problem), mock.patch.object(mirror_manifest, "urlopen", side_effect=problem):
                self.assertIsNone(mirror_manifest.fetch_verified_manifest())
        reply = mock.MagicMock(status=200)
        reply.__enter__.return_value = reply
        reply.read.return_value = b'{"payload":{"a":"\\ud800"},"key_id":"mad-release-rsa4096-v1","signature":""}'
        with mock.patch.object(mirror_manifest, "urlopen", return_value=reply):
            self.assertIsNone(mirror_manifest.fetch_verified_manifest())

    def launcher(self, hours_ago, github):
        with mock.patch.object(launcher_update, "fetch_verified_manifest", return_value=manifest(hours_ago)), \
                mock.patch.object(launcher_update, "newer_asset_from_github", side_effect=github) as asked:
            return launcher_update.newer_asset("1.0.0", time.monotonic() + 30), asked.call_count

    def test_launcher_asks_github_when_the_mirror_is_old(self):
        newer = ("1.1.0", "url", 9, "d" * 64)
        self.assertEqual(self.launcher(1, [newer]), (None, 0))
        self.assertEqual(self.launcher(72, [newer]), (newer, 1))
        self.assertEqual(self.launcher(72, OSError("blocked")), (None, 1))

    def test_maa_asks_github_when_the_mirror_is_old(self):
        for hours, github, tag in ((1, [("v7.0.0", {})], "v6.0.0"), (72, [("v7.0.0", {})], "v7.0.0"),
                                   (72, OSError("blocked"), "v6.0.0")):
            with self.subTest(hours=hours, tag=tag), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(maa_update, "fetch_verified_manifest", return_value=manifest(hours)), \
                    mock.patch.object(maa_update, "release_from_github", side_effect=github):
                self.assertEqual(maa_update.release_info()[0], tag)


class MaaUpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_task_patch_source_down_keeps_the_installed_patch(self):
        with mock.patch.object(maa_update, "remote", side_effect=OSError("down")):
            with self.assertRaises(OSError):
                maa_update.official_patch(self.root)
            maa_update.save_patch(self.root, b'{"A":{}}')
            self.assertEqual(maa_update.official_patch(self.root), b'{"A":{}}')

    def release(self, bodies):
        good = b"official"
        urls = []

        def fetch(url, dest, **_kwargs):
            urls.append(url)
            Path(dest).write_bytes(bodies[len(urls) - 1])

        asset = {"name": "MAA-v6.0.0-win-x64.zip", "size": len(good), "browser_download_url": "mirror",
                 "fallback_url": "github", "digest": "sha256:" + hashlib.sha256(good).hexdigest()}
        with mock.patch.object(maa_update, "CACHE", self.root), mock.patch.object(maa_update, "fetch_file", side_effect=fetch):
            return maa_update.release_zip(asset), urls

    def test_altered_maa_download_is_refused_and_github_is_tried(self):
        old = self.root / "MAA-v5.0.0-win-x64.zip"
        old.touch()
        path, urls = self.release([b"tampered", b"official"])
        self.assertEqual((path.read_bytes(), urls), (b"official", ["mirror", "github"]))
        self.assertEqual([p.name for p in self.root.iterdir()], [path.name])
        path.unlink()
        with self.assertRaises(ValueError):
            self.release([b"tampered", b"modified"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_archive_cannot_write_outside_its_folder(self):
        for name in ("../evil", "a/../../evil", "/evil", "C:/evil", "a\\..\\evil"):
            with self.subTest(name=name):
                archive = self.root / "x.zip"
                with ZipFile(archive, "w") as z:
                    z.writestr("placeholder", "x")
                    z.infolist()[0].filename = name
                with self.assertRaises(ValueError):
                    maa_update.extract(archive, self.root / "out")
                self.assertFalse((self.root / "evil").exists())

    def install(self, name="MAA"):
        live = self.root / name
        live.mkdir()
        (live / "old").touch()
        return live, maa_update.rollback_folder(live) / "installation"

    def test_failed_swap_puts_the_old_maa_back(self):
        live, backup = self.install()
        with mock.patch.object(maa_update, "ensure_idle"), self.assertRaises(OSError):
            maa_update.promote(live, self.root / "missing", backup)
        self.assertTrue((live / "old").is_file())

    def test_interrupted_swap_is_undone_when_maa_is_looked_for(self):
        live, backup = self.install()
        backup.parent.mkdir()
        live.rename(backup)
        maa_update.restore_interrupted(live)
        self.assertTrue((live / "old").is_file())
        maa_update.restore_interrupted(self.root / "never installed")
        self.assertFalse((self.root / "never installed").exists())

    def test_only_old_work_folders_are_removed(self):
        for name, age in ((".maa-daily-stage-a", 48), (".maa-daily-stage-b", 1), ("MAA", 48)):
            folder = self.root / name
            folder.mkdir()
            (folder / "file").touch()
            os.utime(folder, (time.time() - age * 3600,) * 2)
        maa_update.clean_leftovers(self.root, ".maa-daily-stage-*")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".maa-daily-stage-b", "MAA"])

    def test_upgrade_never_moves_resources_back(self):
        live, _ = self.install()
        (live / "MAA.exe").touch()

        def resources(folder, date):
            (folder / "resource").mkdir(parents=True)
            (folder / "resource/version.json").write_text(json.dumps({"last_updated": date}), encoding="utf-8")

        resources(live, "2026-12-20")
        with mock.patch.object(maa_update, "core_version", side_effect=["v5.0.0", "v6.0.0"]), \
                mock.patch.object(maa_update, "release_info", return_value=("v6.0.0", {})), \
                mock.patch.object(maa_update, "official_resources", return_value=("c" * 40, "2026-12-15", b"{}")), \
                mock.patch.object(maa_update, "release_zip"), mock.patch.object(maa_update, "ensure_idle"), \
                mock.patch.object(maa_update, "extract", side_effect=lambda _a, stage, *_p: resources(stage, "2026-12-15")), \
                mock.patch.object(maa_update, "validate_resources"):
            maa_update.ensure_maa(live)
        self.assertEqual(maa_update.resource_version(live / "resource"), "2026-12-20")
        self.assertFalse((live / "old").exists())


class GamePackageTests(unittest.TestCase):
    def test_outdated_kept_package_is_dropped_so_that_a_retry_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "kept.apk"
            apk.touch()
            with mock.patch.object(game_update, "installed_version", side_effect=[None, "2.7.0"]), \
                    mock.patch.object(game_update, "latest_version", return_value=("2.8.0", "r")), \
                    mock.patch.object(game_update, "adb_command", return_value="Success"), \
                    self.assertRaises(RuntimeError):
                game_update.ensure_game("adb", "serial", work_dir=tmp, apk=apk)
            self.assertFalse(apk.exists())


if __name__ == "__main__":
    unittest.main()
