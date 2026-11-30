import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx

from release_ota.maaend_manifest import build_manifest, sign_manifest
from release_ota.manifest_release import github_url, read_release, select_target

TAG = "v3.4.0-beta.2"


def release(digest, size=200, state="uploaded"):
    return {
        "tag_name": TAG,
        "assets": [
            {
                "name": f"MaaEnd-win-x86_64-{TAG}.zip",
                "state": state,
                "size": size,
                "digest": f"sha256:{digest}",
            }
        ],
    }


class ReleaseTests(unittest.TestCase):
    def test_exact_asset_identity_changes_address_when_github_replaces_zip(self):
        old = select_target([release("a" * 64)], "", "x86_64", "beta")
        new = select_target([release("b" * 64)], TAG, "x86_64", "beta")
        self.assertNotEqual(github_url(old), github_url(new))
        self.assertTrue(
            github_url(old).endswith(f"{TAG}-x86_64-{'a' * 64}/maaend.manifest.zip")
        )
        self.assertIsNone(
            select_target([release("a" * 64, state="new")], "", "x86_64", "beta")
        )
        self.assertIsNone(select_target([release("a" * 64)], "", "aarch64", "beta"))

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL required")
    def test_public_release_reused_only_when_signed_and_matching(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, signing, bundle = (
                root / p for p in ("target.zip", "sign.pem", "bundle.zip")
            )
            with zipfile.ZipFile(target, "w") as z:
                z.writestr("MaaEnd.exe", b"fixture")
            size = target.stat().st_size
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            identity = select_target([release(digest, size)], "", "x86_64", "beta")
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(signing)],
                check=True,
            )
            public = subprocess.check_output(
                ["openssl", "pkey", "-in", str(signing), "-pubout"], text=True
            )
            manifest = root / "manifest.json"
            manifest.write_bytes(
                build_manifest(target, TAG, "x86_64", "beta", size, digest)
            )
            sign_manifest(manifest, bundle, signing.read_text())
            request = httpx.Request("GET", github_url(identity))
            with patch("httpx.stream") as stream:
                stream.return_value.__enter__.return_value = httpx.Response(
                    404, request=request
                )
                self.assertIsNone(read_release(identity, public))
                stream.return_value.__enter__.return_value = httpx.Response(
                    503, request=request
                )
                with self.assertRaises(httpx.HTTPStatusError):
                    read_release(identity, public)
                stream.return_value.__enter__.return_value = httpx.Response(
                    200, content=bundle.read_bytes(), request=request
                )
                self.assertEqual(read_release(identity, public), bundle.read_bytes())
                with self.assertRaisesRegex(ValueError, "目标 ZIP"):
                    read_release({**identity, "target_sha256": "0" * 64}, public)
                wrong = root / "bad.zip"
                payload = json.loads(manifest.read_bytes())
                payload["files"] = []
                with zipfile.ZipFile(bundle) as z, zipfile.ZipFile(wrong, "w") as bad:
                    bad.writestr("manifest.json", json.dumps(payload))
                    bad.writestr("manifest.ed25519", z.read("manifest.ed25519"))
                stream.return_value.__enter__.return_value = httpx.Response(
                    200, content=wrong.read_bytes(), request=request
                )
                with self.assertRaisesRegex(ValueError, "验签"):
                    read_release(identity, public)
