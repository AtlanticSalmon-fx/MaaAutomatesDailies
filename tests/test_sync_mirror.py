"""One part of the mirror sync that is not ready must not hold back the others."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock
from zipfile import ZipFile

import windows_stand_ins  # noqa: F401
import mirror_manifest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_mirror  # noqa: E402


class FakeBucket:
    def __init__(self):
        self.objects = {}

    def head_object(self, Bucket, Key):
        return {"Metadata": self.objects[Key][1]}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key][0])}

    def upload_file(self, path, _bucket, key, ExtraArgs):
        self.objects[key] = Path(path).read_bytes(), ExtraArgs["Metadata"]

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body, {}

    def list_objects_v2(self, **_kwargs):
        return {}


def archive():
    data = io.BytesIO()
    with ZipFile(data, "w") as z:
        z.writestr("resource/version.json", "{}")
    return data.getvalue()


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.bucket = FakeBucket()
        self.files = {}
        self.releases = {sync_mirror.MAD_REPO: self.release("v1.0.0", "MaaAutomatesDailies-windows-x64.exe",
                                                            "MaaAutomatesDailies-v1.0.0-windows-x64.zip"),
                         sync_mirror.MAA_REPO: self.release("v6.0.0", "MAA-v6.0.0-win-x64.zip")}
        commit = "c" * 40
        self.resources = f"https://codeload.github.com/{sync_mirror.RES_REPO}/zip/{commit}"
        self.files[self.resources] = archive()
        self.files[f"https://api.github.com/repos/{sync_mirror.RES_REPO}/commits/main"] = json.dumps({"sha": commit}).encode()
        self.files[f"https://raw.githubusercontent.com/{sync_mirror.RES_REPO}/{commit}/resource/version.json"] = \
            b'{"last_updated":"2026-12-01 00:00:00.000"}'
        env = {name: "x" for name in ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY",
                                      "MAD_MANIFEST_PRIVATE_KEY")}
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(sync_mirror, "r2_client", lambda: self.bucket),
                        mock.patch.object(sync_mirror, "sign_payload_rsa4096", lambda *_a: "signature"),
                        mock.patch.object(mirror_manifest, "verify_rsa_pkcs1v15_sha256", return_value=True),
                        mock.patch.object(sync_mirror, "urlopen", self.reply)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def release(self, tag, *names):
        assets = []
        for name in names:
            body = (tag + name).encode()
            url = "https://files/" + name
            self.files[url] = body
            assets.append({"name": name, "browser_download_url": url, "digest": "sha256:" + hashlib.sha256(body).hexdigest()})
        return {"tag_name": tag, "assets": assets}

    def reply(self, request, timeout):
        url = request.full_url
        for repo, release in self.releases.items():
            if url == f"https://api.github.com/repos/{repo}/releases/latest":
                return io.BytesIO(json.dumps(release).encode())
        body = io.BytesIO(self.files[url])
        body.headers = {"Content-Length": str(getattr(self, "declared", len(self.files[url])))}
        return body

    def sync(self):
        with contextlib.redirect_stdout(io.StringIO()):
            code = sync_mirror.sync_all()
        return code, json.loads(self.bucket.objects["public/manifest.json"][0])["payload"]

    def test_everything_in_sync(self):
        code, payload = self.sync()
        self.assertEqual(code, 0)
        self.assertTrue(mirror_manifest.is_fresh(payload))
        self.assertEqual((payload["launcher"]["version"], payload["maa"]["tag"]), ("1.0.0", "v6.0.0"))
        self.assertEqual(payload["maa_resource"]["commit"], "c" * 40)

    def test_release_without_its_files_keeps_the_old_part_and_syncs_the_rest(self):
        _, before = self.sync()
        self.releases[sync_mirror.MAA_REPO] = {"tag_name": "v7.0.0", "assets": []}
        self.releases[sync_mirror.MAD_REPO] = self.release("v1.1.0", "MaaAutomatesDailies-windows-x64.exe",
                                                           "MaaAutomatesDailies-v1.1.0-windows-x64.zip")
        with mock.patch.object(sync_mirror, "datetime") as clock:
            clock.now.side_effect = AssertionError("not in sync, so the time must not move")
            code, after = self.sync()
        self.assertEqual(code, 1)
        self.assertEqual(after["launcher"]["version"], "1.1.0")
        self.assertEqual((after["maa"], after["generated_at"]), (before["maa"], before["generated_at"]))

    def test_file_replaced_with_one_of_the_same_size_is_uploaded_again(self):
        self.sync()
        release = self.releases[sync_mirror.MAA_REPO]
        url = release["assets"][0]["browser_download_url"]
        self.files[url] = self.files[url][::-1]
        release["assets"][0]["digest"] = "sha256:" + hashlib.sha256(self.files[url]).hexdigest()
        _, payload = self.sync()
        stored = self.bucket.objects["public/dl/maa/v6.0.0/MAA-v6.0.0-win-x64.zip"][0]
        self.assertEqual(payload["maa"]["sha256"], hashlib.sha256(stored).hexdigest())

    def test_truncated_download_is_not_signed(self):
        self.declared = 10 ** 6
        code, payload = self.sync()
        self.assertEqual((code, set(payload)), (1, {"generated_at"}))
        self.assertFalse(mirror_manifest.is_fresh(payload))


if __name__ == "__main__":
    unittest.main()
