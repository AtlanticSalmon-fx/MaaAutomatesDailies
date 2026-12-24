"""Fetch and verify the RSA-4096 signed mirror manifest from https://mad.kalts.it/manifest.json.

Uses only Python's standard library (pure-Python PKCS#1 v1.5 SHA-256 verification via pow(sig, e, n))
so the embeddable Windows runtime stays zero-dependency.
"""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from http.client import HTTPException
import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

MIRROR_HOST = "mad.kalts.it"
MANIFEST_URL = f"https://{MIRROR_HOST}/manifest.json"
MAX_MANIFEST_BYTES = 512 * 1024
MAX_MANIFEST_AGE = timedelta(hours=48)

# ASN.1 DER DigestInfo prefix for SHA-256 (RFC 8017 Section 9.2)
SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")

# Trusted RSA-4096 public keys (hex modulus n, public exponent e).
TRUSTED_KEYS = {
    "mad-release-rsa4096-v1": {
        "n": (
            "9035e88169ceb94005b03e02d1a7c16d604d2b2b066460dbe92d8171911cd1fa"
            "fa1c5d312fd2f3bb884872d1393e1a380b623e772bc24d43115612b2bca04e4e"
            "80f99313f29dc8fec349aa26053decdc3c2d8efd5f33069ffaffbc363227ac94"
            "8e7aefdb65d33167ceb65ebd1b4d9590a21d8dc4599849c678b6fb174ac4235b"
            "109f6e6755cf3caed63510966b702df21fd8f39b3b290c42429407ce4cf0ca32"
            "118acf22afd6ef0238a325191cc16c15a3ca6a45188664057f47df6d9caf8430"
            "d7d53a2ec40c458cb8e2a67fde058b9c5b958cd2514f3c741a30684c9cb8f509"
            "75d2df928a0caa61a61abf0f6ab613ad02a408e70e2e2425b043ad22d4b34544"
            "108aa92ab072d82c9bb3d96634d39a37684b8857e5d1987ec6091daa9ba37bc9"
            "cffa79bf611f91ecd070bf13e8e0d823678e6e6e5407197fba339896457299ec"
            "b1ca8b5157645983ab17bc824a5cd493ac68034e4753a4b0c0596b4837c60e73"
            "531725f28f7a80e2bdc938eb42ed7b431822b1dc3b6a5efe8e214c655d5f2329"
            "289fd2e5c2b6617234317b03b9f21316b83d0d4d0c8182f584a343f6163b0a94"
            "d76b927fec4749355eb96e978443f63029808ab90de75b1af6e9b7a5912ef5e9"
            "380172abb797a9d371c44f764f5691672910426e9e9d6eac29828da8c73ccd0a"
            "75fdb065da17351304a0216e825f95efbe837b8d2db799675a3840efc0b63fc1"
        ),
        "e": 65537,
    }
}


def canonical_payload_bytes(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_rsa_pkcs1v15_sha256(message_bytes, signature_b64, n_hex, e=65537):
    if not isinstance(signature_b64, str) or not signature_b64.strip():
        return False
    if not isinstance(n_hex, str) or not re.fullmatch(r"[0-9a-fA-F]+", n_hex):
        return False
    try:
        n = int(n_hex, 16)
        k = (n.bit_length() + 7) // 8
        if k < 256:  # Require at least 2048-bit (4096-bit = 512 bytes in production)
            return False
        sig_bytes = base64.b64decode(signature_b64, validate=True)
        if len(sig_bytes) != k:
            return False
        sig_int = int.from_bytes(sig_bytes, "big")
        if sig_int >= n:
            return False
        em = pow(sig_int, int(e), n).to_bytes(k, "big")
    except (ValueError, TypeError, OverflowError):
        return False

    digest_info = SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(message_bytes).digest()
    ps_len = k - len(digest_info) - 3
    if ps_len < 8:
        return False
    expected = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + digest_info
    return hmac.compare_digest(em, expected)


def is_trusted_mirror_url(url):
    if not isinstance(url, str) or not url:
        return False
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.netloc.lower() == MIRROR_HOST
        and parts.path.startswith("/dl/")
        and not parts.query
        and not parts.fragment
        and ".." not in parts.path
    )


def verify_manifest_document(doc, *, keys=None):
    """Verify signature and return validated payload dict, or None if invalid/untrusted."""
    if not isinstance(doc, dict):
        return None
    payload = doc.get("payload")
    key_id = doc.get("key_id")
    signature = doc.get("signature")
    if not isinstance(payload, dict) or not isinstance(key_id, str) or not isinstance(signature, str):
        return None
    key_map = TRUSTED_KEYS if keys is None else keys
    key = key_map.get(key_id)
    if not isinstance(key, dict) or not key.get("n"):
        return None
    canonical = canonical_payload_bytes(payload)
    if not verify_rsa_pkcs1v15_sha256(canonical, signature, key["n"], key.get("e", 65537)):
        return None
    return payload


def is_fresh(payload, *, now=None):
    """The mirror syncs several times a day. An old manifest may hide releases, so ask GitHub first then."""
    try:
        made = datetime.strptime(payload["generated_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return False
    return (now or datetime.now(timezone.utc)) - made <= MAX_MANIFEST_AGE


def fetch_verified_manifest(*, timeout=10, url=MANIFEST_URL, keys=None):
    """Fetch https://mad.kalts.it/manifest.json and return verified payload, or None on any error."""
    if os.environ.get("MAD_DISABLE_MIRROR") == "1":
        return None
    key_map = TRUSTED_KEYS if keys is None else keys
    if not key_map:
        return None
    try:
        req = Request(url, headers={"User-Agent": "MaaAutomatesDailies-MirrorClient/1"})
        with urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            raw = resp.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                return None
        return verify_manifest_document(json.loads(raw.decode("utf-8")), keys=key_map)
    except (OSError, ValueError, HTTPException, RecursionError):
        return None
