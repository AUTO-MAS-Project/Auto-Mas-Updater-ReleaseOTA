"""为同一个签名清单协调 GitHub Release 与 Data 站镜像。"""

import argparse
import io
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path

import httpx

from .maaend_delta import release_catalog, release_version
from .maaend_manifest import ARCHES, CHANNELS, MAX_MANIFEST, _openssl

REPO = "AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA"
ASSET = "maaend.manifest.zip"


def select_target(
    releases: list[dict], tag: str, arch: str, channel: str
) -> dict | None:
    eligible = [
        item
        for item in releases
        if not item.get("draft")
        and bool(release_version(item["tag_name"])[1]) == (channel == "beta")
        and (not tag or item["tag_name"] == tag)
    ]
    if not eligible:
        if tag:
            raise ValueError("指定标签不存在或不属于目标通道")
        return None
    release = max(eligible, key=lambda item: release_version(item["tag_name"]))
    tag = release["tag_name"]
    name = f"MaaEnd-win-{arch}-{tag}.zip"
    for asset in release["assets"]:
        if asset.get("name") != name or asset.get("state") != "uploaded":
            continue
        size, digest = asset.get("size"), asset.get("digest")
        if (
            type(size) is int
            and 0 < size < 1024**3
            and isinstance(digest, str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        ):
            return {
                "version": 1,
                "mode": "file-range",
                "target_tag": tag,
                "channel": channel,
                "arch": arch,
                "asset_name": name,
                "target_size": size,
                "target_sha256": digest[7:],
            }
    return None


def release_tag(identity: dict) -> str:
    return (
        f"maaend-manifest-v1-{identity['target_tag']}-"
        f"{identity['arch']}-{identity['target_sha256']}"
    )


def github_url(identity: dict) -> str:
    return (
        f"https://github.com/{REPO}/releases/download/{release_tag(identity)}/{ASSET}"
    )


def verify_bundle(bundle: bytes, identity: dict, public_key: str) -> None:
    if not public_key.strip() or not 0 < len(bundle) <= MAX_MANIFEST:
        raise ValueError("签名清单大小或固定公钥无效")
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        if (
            sorted(archive.namelist()) != ["manifest.ed25519", "manifest.json"]
            or archive.getinfo("manifest.ed25519").file_size != 64
            or not 0 < archive.getinfo("manifest.json").file_size <= MAX_MANIFEST
        ):
            raise ValueError("签名清单封装无效")
        payload = archive.read("manifest.json")
        signature = archive.read("manifest.ed25519")
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        key, message, sig = (root / name for name in ("pub.pem", "manifest", "sig"))
        key.write_text(public_key)
        message.write_bytes(payload)
        sig.write_bytes(signature)
        der = _openssl("pkey", "-pubin", "-in", str(key), "-outform", "DER")
        if len(der) != 44 or not der.startswith(
            bytes.fromhex("302a300506032b6570032100")
        ):
            raise ValueError("固定公钥不是 Ed25519")
        _openssl(
            "pkeyutl",
            "-verify",
            "-rawin",
            "-pubin",
            "-inkey",
            str(key),
            "-in",
            str(message),
            "-sigfile",
            str(sig),
        )
    actual = json.loads(payload)
    if not isinstance(actual, dict) or any(
        actual.get(k) != v for k, v in identity.items()
    ):
        raise ValueError("签名清单不属于本轮官方目标 ZIP")


def read_release(identity: dict, public_key: str) -> bytes | None:
    with httpx.stream(
        "GET", github_url(identity), follow_redirects=True, timeout=20
    ) as r:
        if r.status_code == 404:
            return None
        r.raise_for_status()
        blob = bytearray()
        for chunk in r.iter_bytes():
            blob.extend(chunk)
            if len(blob) > MAX_MANIFEST:
                raise ValueError("GitHub 签名清单超过 4 MiB")
    payload = bytes(blob)
    verify_bundle(payload, identity, public_key)
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("--target-tag", default="")
    plan.add_argument("--arch", choices=ARCHES, required=True)
    plan.add_argument("--channel", choices=CHANNELS, required=True)
    for command in (
        plan,
        commands.add_parser("verify"),
        commands.add_parser("readback"),
    ):
        command.add_argument("--identity", type=Path, required=True)
        command.add_argument("--bundle", type=Path, required=True)
    args = parser.parse_args()
    public_key = os.environ.get("MAAEND_MANIFEST_PUBLIC_KEY", "")
    if not public_key.strip():
        raise ValueError("请配置固定 Ed25519 公钥 MAAEND_MANIFEST_PUBLIC_KEY")
    if args.command != "plan":
        identity = json.loads(args.identity.read_text(encoding="utf-8"))
        bundle = args.bundle.read_bytes()
        verify_bundle(bundle, identity, public_key)
        if args.command == "readback" and read_release(identity, public_key) != bundle:
            raise ValueError("GitHub Release 上的公开清单与待镜像文件不一致")
        return

    identity = select_target(
        release_catalog(), args.target_tag, args.arch, args.channel
    )
    if identity is None:
        if args.target_tag:
            raise ValueError("指定标签的目标 ZIP 尚未就绪")
        print("目标官方 ZIP 尚未就绪，等待下次轮询")
        outputs = {"ready": "false"}
    else:
        existing = read_release(identity, public_key)
        args.identity.write_text(json.dumps(identity), encoding="utf-8")
        if existing is not None:
            args.bundle.write_bytes(existing)
        outputs = {
            "ready": "true",
            "exists": str(existing is not None).lower(),
            "target_tag": identity["target_tag"],
            "release_tag": release_tag(identity),
        }
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.writelines(f"{key}={value}\n" for key, value in outputs.items())


if __name__ == "__main__":
    main()
