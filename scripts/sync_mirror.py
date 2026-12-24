"""Sync official MAD, MAA, and MaaResource releases into Cloudflare R2 and sign public/manifest.json.

Usage:
  1. Generate an RSA-4096 signing keypair (requires `cryptography`):
       python scripts/sync_mirror.py --keygen
     Save the PEM private key as GitHub Actions Secret `MAD_MANIFEST_PRIVATE_KEY`,
     and copy the printed `TRUSTED_KEYS` entry into `mirror_manifest.py`.

  2. Sync latest releases to R2 and upload signed `public/manifest.json`:
       R2_ENDPOINT=... R2_BUCKET=mad-kalts-it R2_ACCESS_KEY_ID=... R2_SECRET_ACCESS_KEY=... \
       MAD_MANIFEST_PRIVATE_KEY="..." python scripts/sync_mirror.py
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mirror_manifest import canonical_payload_bytes, verify_manifest_document  # noqa: E402

MIRROR_BASE = "https://mad.kalts.it"
KEY_ID = "mad-release-rsa4096-v1"
MAD_REPO = "JohnSmith-dink/MaaAutomatesDailies"
MAA_REPO = "MaaAssistantArknights/MaaAssistantArknights"
RES_REPO = "MaaAssistantArknights/MaaResource"


def http_get_bytes(url, headers=None):
    hdrs = {"User-Agent": "MAD-Mirror-Sync/1"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and ("api.github.com" in url or "github.com" in url):
        hdrs["Authorization"] = f"Bearer {token}"
    if headers:
        hdrs.update(headers)
    with urlopen(Request(url, headers=hdrs), timeout=120) as resp:
        return resp.read()


def download_and_hash(url, dest):
    digest = hashlib.sha256()
    size = 0
    with urlopen(Request(url, headers={"User-Agent": "MAD-Mirror-Sync/1"}), timeout=300) as resp, dest.open("wb") as out:
        declared = resp.headers.get("Content-Length")
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    if declared is not None and int(declared) != size:
        raise RuntimeError(f"Incomplete download of {url}: {size} of {declared} bytes")
    return size, digest.hexdigest()


def sign_payload_rsa4096(payload, private_key_pem):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    sig = key.sign(canonical_payload_bytes(payload), padding.PKCS1v15(), hashes.SHA256())
    return base64.b64encode(sig).decode("ascii")


def generate_keypair():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_numbers = private_key.public_key().public_numbers()
    n_hex = format(pub_numbers.n, "x")
    print("=== Paste into mirror_manifest.py TRUSTED_KEYS ===")
    print(f'TRUSTED_KEYS = {{"{KEY_ID}": {{"n": "{n_hex}", "e": {pub_numbers.e}}}}}')
    print("\n=== Save as GitHub Secret MAD_MANIFEST_PRIVATE_KEY ===")
    print(pem)


def r2_client():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=os.environ["R2_ENDPOINT"],
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
    )


def object_matches(s3, bucket, key, sha256):
    """Objects stored before the digest was recorded count as different and are uploaded once more."""
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except Exception:
        return False
    return (head.get("Metadata") or {}).get("sha256") == sha256


def prune_old_versions(s3, bucket, prefix, current_version_dir, keep=2):
    """Keep the current version folder plus the most recent previous folder (max `keep`), delete older objects."""
    if not prefix.endswith("/"):
        prefix += "/"
    folders = {}
    token = None
    while True:
        params = {"Bucket": bucket, "Prefix": prefix}
        if token:
            params["ContinuationToken"] = token
        resp = s3.list_objects_v2(**params)
        for obj in resp.get("Contents", []):
            key = obj["Key"]
            rest = key[len(prefix):]
            if "/" not in rest:
                continue
            folder = rest.split("/", 1)[0]
            mtime = obj.get("LastModified")
            entry = folders.setdefault(folder, {"keys": [], "latest": mtime})
            entry["keys"].append(key)
            if mtime is not None and (entry["latest"] is None or mtime > entry["latest"]):
                entry["latest"] = mtime
        if not resp.get("IsTruncated"):
            break
        token = resp.get("NextContinuationToken")

    keep_set = {current_version_dir}
    others = [
        (f, info["latest"])
        for f, info in folders.items()
        if f != current_version_dir
    ]
    others.sort(key=lambda item: item[1] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    for folder, _ in others[:max(0, keep - 1)]:
        keep_set.add(folder)

    to_delete = []
    for folder, info in folders.items():
        if folder not in keep_set:
            to_delete.extend(info["keys"])

    for i in range(0, len(to_delete), 1000):
        batch = [{"Key": k} for k in to_delete[i:i + 1000]]
        s3.delete_objects(Bucket=bucket, Delete={"Objects": batch, "Quiet": True})
    return to_delete


def release_asset(release, name):
    asset = next((a for a in release["assets"] if a["name"] == name), None)
    if asset is None:
        raise RuntimeError(f"{release['tag_name']} has no {name} yet")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
        raise RuntimeError(f"GitHub gives no SHA-256 for {name}")
    return asset["browser_download_url"], asset["digest"][7:]


def latest_release(repo):
    return json.loads(http_get_bytes(f"https://api.github.com/repos/{repo}/releases/latest"))


# Each part returns its manifest section and the version folder to keep. upload(url, key, type, sha256)
# returns (public URL, size, sha256).
def sync_launcher(upload):
    release = latest_release(MAD_REPO)
    tag = release["tag_name"]
    exe_name, zip_name = "MaaAutomatesDailies-windows-x64.exe", f"MaaAutomatesDailies-{tag}-windows-x64.zip"
    (exe_src, exe_digest), (zip_src, zip_digest) = release_asset(release, exe_name), release_asset(release, zip_name)
    exe_url, exe_size, exe_sha = upload(exe_src, f"public/dl/mad/{tag}/{exe_name}",
                                        "application/vnd.microsoft.portable-executable", exe_digest)
    zip_url, zip_size, zip_sha = upload(zip_src, f"public/dl/mad/{tag}/{zip_name}", "application/zip", zip_digest)
    return {
        "version": tag.lstrip("v"),
        "installer_url": exe_url, "installer_size": exe_size, "installer_sha256": exe_sha,
        "portable_url": zip_url, "portable_size": zip_size, "portable_sha256": zip_sha,
    }, tag


def sync_maa(upload):
    release = latest_release(MAA_REPO)
    tag = release["tag_name"]
    name = f"MAA-{tag}-win-x64.zip"
    source, digest = release_asset(release, name)
    url, size, sha = upload(source, f"public/dl/maa/{tag}/{name}", "application/zip", digest)
    return {"tag": tag, "name": name, "url": url, "size": size, "sha256": sha,
            "source_url": f"https://github.com/{MAA_REPO}", "license": "AGPL-3.0"}, tag


def sync_resources(upload):
    commit = json.loads(http_get_bytes(f"https://api.github.com/repos/{RES_REPO}/commits/main"))["sha"]
    meta = json.loads(http_get_bytes(f"https://raw.githubusercontent.com/{RES_REPO}/{commit}/resource/version.json"))
    # GitHub publishes no digest for source archives, so upload() checks that the ZIP is whole.
    url, size, sha = upload(f"https://codeload.github.com/{RES_REPO}/zip/{commit}",
                            f"public/dl/maa-resource/{commit}/MaaResource-{commit}.zip", "application/zip", None)
    return {"commit": commit, "last_updated": meta["last_updated"], "url": url, "size": size, "sha256": sha,
            "source_url": f"https://github.com/{RES_REPO}"}, commit


PARTS = (("launcher", sync_launcher, "public/dl/mad/"), ("maa", sync_maa, "public/dl/maa/"),
         ("maa_resource", sync_resources, "public/dl/maa-resource/"))


def previous_payload(s3, bucket):
    try:
        raw = s3.get_object(Bucket=bucket, Key="public/manifest.json")["Body"].read()
        return verify_manifest_document(json.loads(raw)) or {}
    except Exception as exc:
        print(f"No usable previous manifest: {exc}")
        return {}


def sync_all():
    """Returns 0 when every part is up to date, else 1."""
    required_env = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "MAD_MANIFEST_PRIVATE_KEY")
    missing = [name for name in required_env if not os.environ.get(name, "").strip()]
    if missing:
        print(f"Mirror sync failed: missing environment variables {', '.join(missing)}.")
        return 1
    bucket = os.environ["R2_BUCKET"]
    s3 = r2_client()
    previous = previous_payload(s3, bucket)
    payload, keep = {}, {}
    with tempfile.TemporaryDirectory() as tmp:

        def upload(source, key, content_type, expected_sha):
            local = Path(tmp) / Path(key).name
            size, sha = download_and_hash(source, local)
            if expected_sha and sha != expected_sha:
                raise RuntimeError(f"SHA-256 mismatch for {key}: expected {expected_sha}, got {sha}")
            if expected_sha is None:
                with ZipFile(local) as archive:
                    if archive.testzip() is not None:
                        raise RuntimeError(f"Damaged archive from {source}")
            if not object_matches(s3, bucket, key, sha):
                s3.upload_file(str(local), bucket, key,
                               ExtraArgs={"ContentType": content_type, "Metadata": {"sha256": sha}})
            local.unlink()
            return f"{MIRROR_BASE}/{key.removeprefix('public/')}", size, sha

        # One part that is not ready, such as a release without its files yet, must not hold back the others.
        for name, sync, prefix in PARTS:
            try:
                payload[name], keep[prefix] = sync(upload)
            except Exception as exc:
                print(f"Could not sync {name}, keeping what the mirror has: {type(exc).__name__}: {exc}")
                if name in previous:
                    payload[name] = previous[name]

    complete = len(keep) == len(PARTS)
    # The time everything was last in sync: after two days without that, clients ask GitHub first.
    payload["generated_at"] = (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if complete
                               else previous.get("generated_at", "1970-01-01T00:00:00Z"))
    signed = {
        "payload": payload,
        "key_id": KEY_ID,
        "signature": sign_payload_rsa4096(payload, os.environ["MAD_MANIFEST_PRIVATE_KEY"]),
    }
    if verify_manifest_document(signed) is None:
        raise RuntimeError("The signing key does not match the public key in mirror_manifest.py")
    s3.put_object(
        Bucket=bucket,
        Key="public/manifest.json",
        Body=json.dumps(signed, ensure_ascii=False, indent=2).encode("utf-8"),
        ContentType="application/json; charset=utf-8",
    )
    pruned = [key for prefix, version in keep.items() for key in prune_old_versions(s3, bucket, prefix, version, keep=2)]
    print(f"Synced {', '.join(f'{prefix}{version}' for prefix, version in keep.items()) or 'nothing'}; "
          f"pruned {len(pruned)} old objects.")
    return 0 if complete else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keygen", action="store_true", help="Generate an RSA-4096 signing keypair")
    args = parser.parse_args()
    if args.keygen:
        generate_keypair()
        return 0
    return sync_all()


if __name__ == "__main__":
    sys.exit(main())
