import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest.mock import patch

from release_ota.maaend_manifest import build_manifest, sign_manifest
from release_ota.publish import BASE, PublishError, target

TAG = "v3.4.0-beta.2"


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.directory / "target.zip"

    def build(self, digest=None):
        raw = self.archive.read_bytes()
        return build_manifest(
            self.archive,
            TAG,
            "x86_64",
            "beta",
            len(raw),
            digest or hashlib.sha256(raw).hexdigest(),
        )

    def test_offsets_yield_exact_files_and_manifest_is_reproducible(self):
        entries = {
            "resource/任务.json": (b'{"name":"hello"}' * 20, zipfile.ZIP_DEFLATED),
            "MaaEnd.exe": (b"sample", zipfile.ZIP_STORED),
            "empty": (b"", zipfile.ZIP_STORED),
        }
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("resource/", b"")
            for name, (data, method) in entries.items():
                archive.writestr(name, data, compress_type=method)
        raw = self.archive.read_bytes()
        payload = self.build()
        self.assertEqual(self.build(), payload)
        manifest = json.loads(payload)
        self.assertEqual(manifest["target_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(manifest["target_size"], len(raw))
        self.assertEqual(manifest["asset_name"], f"MaaEnd-win-x86_64-{TAG}.zip")
        self.assertEqual({f["path"] for f in manifest["files"]}, entries.keys())
        for file in manifest["files"]:
            start, length, method = (
                file["offset"],
                file["compressed_size"],
                file["method"],
            )
            chunk = raw[start : start + length]
            data = (
                zlib.decompress(chunk, -15) if method == zipfile.ZIP_DEFLATED else chunk
            )
            self.assertEqual(data, entries[file["path"]][0])
            self.assertEqual(len(data), file["size"])
            self.assertEqual(hashlib.sha256(data).hexdigest(), file["sha256"])

    def test_unverified_zip_cannot_generate_manifest(self):
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("MaaEnd.exe", b"sample")
        with self.assertRaisesRegex(ValueError, "SHA256"):
            self.build("0" * 64)

    def test_rejects_case_collision_and_unsafe_names(self):
        for names in [
            ("A/a.txt", "a/b.txt"),
            ("root/a", "root/a/file"),
            ("../outside",),
            ("C:/outside",),
            ("file:stream",),
            ("dir/COM1.txt",),
        ]:
            with self.subTest(names=names):
                with zipfile.ZipFile(self.archive, "w") as archive:
                    for name in names:
                        archive.writestr(name, b"sample")
                with self.assertRaises(ValueError):
                    self.build()

    def test_rejects_symlinks(self):
        entry = zipfile.ZipInfo("link")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr(entry, b"target")
        with self.assertRaisesRegex(ValueError, "不支持"):
            self.build()

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL required")
    def test_signing_verifies_exact_bytes_and_tampering_fails(self):
        key = self.directory / "fixture-key.pem"
        public = self.directory / "fixture-public.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(key)],
            check=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(public)],
            check=True,
        )
        source = self.directory / "manifest.json"
        source.write_bytes(b'{"version":1}')
        signed = self.directory / "manifest.zip"
        sign_manifest(source, signed, key.read_text())
        sig = self.directory / "signature"
        with zipfile.ZipFile(signed) as archive:
            self.assertEqual(
                set(archive.namelist()), {"manifest.json", "manifest.ed25519"}
            )
            self.assertEqual(archive.read("manifest.json"), source.read_bytes())
            sig.write_bytes(archive.read("manifest.ed25519"))
        command = [
            "openssl",
            "pkeyutl",
            "-verify",
            "-rawin",
            "-pubin",
            "-inkey",
            str(public),
            "-in",
            str(source),
            "-sigfile",
            str(sig),
        ]
        self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
        source.write_bytes(b'{"version":2}')
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)

    def test_manifest_destination_is_separate_from_existing_delta(self):
        manifest_url = (
            BASE + "/api/v1/files/maaend/ReleaseOTA/maaend-x64-beta-manifest/download"
        )
        with patch.dict(
            os.environ, AUTOMAS_PUBLIC_URL=manifest_url, AUTOMAS_MANIFEST_TOKEN="test"
        ):
            self.assertEqual(target(manifest=True), (manifest_url, "test"))
            with self.assertRaises(PublishError):
                target()
        with patch.dict(
            os.environ,
            AUTOMAS_PUBLIC_URL=manifest_url.replace("-manifest/", "-delta/"),
            AUTOMAS_MANIFEST_TOKEN="test",
        ):
            with self.assertRaises(PublishError):
                target(manifest=True)


class ManifestPublishTests(unittest.IsolatedAsyncioTestCase):
    async def test_manifest_target_identity_is_bound_before_any_upload(self):
        import httpx

        from release_ota import publish as publisher

        key = "maaend-x64-beta-manifest"
        url = BASE + f"/api/v1/files/maaend/ReleaseOTA/{key}/download"
        preflight = publisher.UPLOAD_BASE + publisher.MANIFEST_UPLOAD_PREFIX + key
        detail = {
            "id": 51,
            "project_key": "maaend",
            "category_key": "ReleaseOTA",
            "file_key": key,
        }
        scenarios = {
            "correct": (200, detail, "test"),
            "delta key": (
                200,
                {**detail, "file_key": key.replace("-manifest", "-delta")},
                "test",
            ),
            "other channel": (
                200,
                {**detail, "file_key": key.replace("-beta-", "-stable-")},
                "test",
            ),
            "other project": (200, {**detail, "project_key": "other"}, "test"),
            "other category": (200, {**detail, "category_key": "other"}, "test"),
            "missing id": (200, {**detail, "id": None}, "test"),
            "denied credential": (403, detail, "test"),
            "legacy server or missing target": (404, detail, "test"),
            "redirect": (307, detail, "test"),
            "missing key cannot fall back to delta credential": (200, detail, ""),
        }
        with tempfile.TemporaryDirectory() as temp:
            bundle = Path(temp) / "manifest.zip"
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "version": 1,
                            "mode": "file-range",
                            "arch": "x86_64",
                            "channel": "beta",
                        }
                    ),
                )
                archive.writestr("manifest.ed25519", bytes(64))

            for label, (status, record, token) in scenarios.items():
                calls = []

                def respond(request):
                    calls.append(str(request.url))
                    self.assertEqual(request.method, "GET")
                    self.assertEqual(str(request.url), preflight)
                    self.assertEqual(request.headers["Authorization"], "Bearer test")
                    return httpx.Response(
                        status,
                        json={"code": 0, "data": record},
                        headers={"Location": "https://example.test/"},
                    )

                original = publisher.httpx.AsyncClient
                with (
                    self.subTest(case=label),
                    patch.dict(
                        os.environ,
                        AUTOMAS_PUBLIC_URL=url,
                        AUTOMAS_MANIFEST_TOKEN=token,
                        AUTOMAS_TOKEN="legacy-delta-key",
                        # Deliberately maps the public manifest name to a legacy delta ID.
                        AUTOMAS_FILE_IDS=json.dumps({key: 116}),
                    ),
                    patch.object(
                        publisher.httpx,
                        "AsyncClient",
                        side_effect=lambda **kw: original(
                            **kw, transport=httpx.MockTransport(respond)
                        ),
                    ),
                    patch.object(publisher, "matches", side_effect=[False, True]),
                    patch.object(publisher, "upload") as upload,
                    patch.object(publisher, "upload_chunks") as tus,
                ):
                    if label == "correct":
                        await publisher.publish(bundle, manifest=True)
                        upload.assert_called_once_with(
                            51,
                            "test",
                            bundle.read_bytes(),
                            filename=key + ".zip",
                            manifest=True,
                        )
                    else:
                        with self.assertRaises(PublishError):
                            await publisher.publish(bundle, manifest=True)
                        upload.assert_not_called()
                    self.assertEqual(calls, [preflight] if token else [])
                    tus.assert_not_called()

    def test_manifest_upload_posts_to_slug_path_not_numeric_id_or_create(self):
        from release_ota import publish as publisher

        key = "maaend-x64-beta-manifest"
        file_id = 51
        detail = {
            "version": {},
            "id": file_id,
            "project_key": "maaend",
            "category_key": "ReleaseOTA",
            "file_key": key,
        }

        def execute(command, **kwargs):
            self.assertEqual(
                command[-1],
                publisher.UPLOAD_BASE
                + publisher.MANIFEST_UPLOAD_PREFIX
                + key
                + "/versions",
            )
            self.assertNotIn("test-key", " ".join(command))
            self.assertIn("Authorization: Bearer test-key", kwargs["input"])
            Path(command[command.index("--output") + 1]).write_text(
                json.dumps({"code": 0, "data": detail}), encoding="utf-8"
            )
            return subprocess.CompletedProcess(command, 0, stdout="201")

        with patch.object(publisher.subprocess, "run", side_effect=execute) as run:
            self.assertEqual(
                publisher.upload(
                    file_id, "test-key", b"ZIP", filename=key + ".zip", manifest=True
                ),
                detail,
            )
            with self.assertRaises(PublishError):
                publisher.upload(
                    None, "test-key", b"ZIP", filename=key + ".zip", manifest=True
                )
            run.assert_called_once()
