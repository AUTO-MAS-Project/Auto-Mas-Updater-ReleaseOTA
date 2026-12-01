"""为无旧 ZIP 的客户端生成 MaaEnd 官方目标文件清单。"""

import argparse
import hashlib
import json
import os
import re
import stat
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path

from .maaend_delta import download_release, release_catalog, release_version

ARCHES = ("x86_64", "aarch64")
CHANNELS = ("stable", "beta")
MAX_MANIFEST = 4 * 1024**2
MAX_EXPANDED = 4 * 1024**3
MAX_ENTRIES = 20_000
FILE_HEADER = struct.Struct("<4s5H3I2H")
BLOCK = 1024**2
DOS_NAMES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    f"{prefix}{i}" for prefix in ("com", "lpt") for i in "123456789¹²³"
}


def safe_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.removesuffix("/").split("/"))
    if any(
        not part
        or part[-1] in " ."
        or part.split(".")[0].rstrip().casefold() in DOS_NAMES
        or any(char in '<>:"\\|?*' or ord(char) < 32 for char in part)
        for part in parts
    ):
        raise ValueError("ZIP 包含不安全的 Windows 路径")
    return parts


def build_manifest(
    source: Path, tag: str, arch: str, channel: str, size: int, digest: str
) -> bytes:
    if (
        arch not in ARCHES
        or channel not in CHANNELS
        or bool(release_version(tag)[1]) != (channel == "beta")
        or not re.fullmatch(r"[a-f0-9]{64}", digest)
    ):
        raise ValueError("发行包标识无效")
    files = []
    paths: dict[str, tuple[str, bool]] = {}
    declared: set[str] = set()
    ranges = []
    with source.open("rb") as stream:
        if not 0 < size < 1024**3 or os.fstat(stream.fileno()).st_size != size:
            raise ValueError("发行包大小不符")
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("发行包官方 SHA256 不符")
        with zipfile.ZipFile(stream) as archive:
            infos = archive.infolist()
            if (
                len(infos) > MAX_ENTRIES
                or sum(i.file_size for i in infos) > MAX_EXPANDED
            ):
                raise ValueError("发行包解包范围超限")
            for info in infos:
                name = info.orig_filename
                parts = safe_parts(name)
                directory = info.is_dir()
                kind = stat.S_IFMT(info.external_attr >> 16)
                if (
                    name != info.filename
                    or kind not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                    or info.external_attr & 0x400
                    or info.flag_bits & 1
                ):
                    raise ValueError("ZIP 包含不支持的条目")
                canonical = "/".join(parts)
                key = canonical.casefold()
                if key in declared:
                    raise ValueError("ZIP 包含重复路径")
                declared.add(key)
                for i in range(1, len(parts) + 1):
                    relative = "/".join(parts[:i])
                    node = (relative, i < len(parts) or directory)
                    if paths.setdefault(relative.casefold(), node) != node:
                        raise ValueError("ZIP 路径在 Windows 下冲突")
                if directory:
                    if info.file_size != 0:
                        raise ValueError("ZIP 目录包含文件数据")
                    continue
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError("ZIP 压缩方式不受支持")
                stream.seek(info.header_offset)
                header = stream.read(FILE_HEADER.size)
                if len(header) != FILE_HEADER.size:
                    raise ValueError("ZIP 本地头不完整")
                fields = FILE_HEADER.unpack(header)
                offset = info.header_offset + FILE_HEADER.size + fields[-2] + fields[-1]
                end = offset + info.compress_size
                if (
                    fields[0] != b"PK\x03\x04"
                    or fields[2] != info.flag_bits
                    or fields[3] != info.compress_type
                    or not 0 <= info.header_offset < offset <= end <= archive.start_dir
                    or (
                        info.compress_type == zipfile.ZIP_STORED
                        and info.compress_size != info.file_size
                    )
                ):
                    raise ValueError("ZIP 数据区间无效")
                ranges.append((info.header_offset, end))
                with archive.open(info) as payload:
                    checksum = hashlib.sha256()
                    while chunk := payload.read(BLOCK):
                        checksum.update(chunk)
                files.append(
                    {
                        "path": canonical,
                        "size": info.file_size,
                        "sha256": checksum.hexdigest(),
                        "offset": offset,
                        "compressed_size": info.compress_size,
                        "method": info.compress_type,
                    }
                )
    ranges.sort()
    if not files or any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
        raise ValueError("ZIP 文件数据为空或区间重叠")
    result = json.dumps(
        {
            "version": 1,
            "mode": "file-range",
            "target_tag": tag,
            "arch": arch,
            "channel": channel,
            "asset_name": f"MaaEnd-win-{arch}-{tag}.zip",
            "target_size": size,
            "target_sha256": digest,
            "files": sorted(files, key=lambda item: item["path"]),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    if len(result) > MAX_MANIFEST:
        raise ValueError("文件清单超过 4 MiB")
    return result


def _openssl(*args: str) -> bytes:
    # 错误不打印子进程诊断或密钥内容；调用方只得到固定错误文本。
    result = subprocess.run(
        ["openssl", *args], capture_output=True, check=False, timeout=30
    )
    if result.returncode:
        raise ValueError("无法使用配置的 Ed25519 密钥签名或验签")
    return result.stdout


def sign_manifest(source: Path, destination: Path, private_key: str) -> None:
    if not private_key or not 0 < source.stat().st_size <= MAX_MANIFEST:
        raise ValueError("需要 Ed25519 私钥和合法大小的文件清单")
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        key, public, signature = (
            directory / "key.pem",
            directory / "public.pem",
            directory / "manifest.sig",
        )
        with os.fdopen(
            os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as f:
            f.write(private_key.strip() + "\n")
        # Ed25519 的标准 SubjectPublicKeyInfo 前缀；拒绝其他签名算法。
        der = _openssl("pkey", "-in", str(key), "-pubout", "-outform", "DER")
        if len(der) != 44 or not der.startswith(
            bytes.fromhex("302a300506032b6570032100")
        ):
            raise ValueError("清单签名密钥必须是 Ed25519")
        public.write_bytes(_openssl("pkey", "-in", str(key), "-pubout"))
        signature.write_bytes(
            _openssl(
                "pkeyutl", "-sign", "-rawin", "-inkey", str(key), "-in", str(source)
            )
        )
        if signature.stat().st_size != 64:
            raise ValueError("清单签名长度无效")
        _openssl(
            "pkeyutl",
            "-verify",
            "-rawin",
            "-pubin",
            "-inkey",
            str(public),
            "-in",
            str(source),
            "-sigfile",
            str(signature),
        )
        with zipfile.ZipFile(destination, "x") as output:
            for name, content in (
                ("manifest.json", source.read_bytes()),
                ("manifest.ed25519", signature.read_bytes()),
            ):
                output.writestr(zipfile.ZipInfo(name), content, zipfile.ZIP_DEFLATED)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate")
    generate.add_argument("--target-tag", default="")
    generate.add_argument("--channel", required=True, choices=CHANNELS)
    generate.add_argument("--arch", required=True, choices=ARCHES)
    generate.add_argument("--output", required=True, type=Path)
    sign = commands.add_parser("sign")
    sign.add_argument("--input", required=True, type=Path)
    sign.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "sign":
        sign_manifest(
            args.input, args.output, os.environ.pop("MAAEND_MANIFEST_PRIVATE_KEY", "")
        )
        return

    target = args.target_tag
    if not target:
        candidates = [
            release["tag_name"]
            for release in release_catalog()
            if bool(release_version(release["tag_name"])[1]) == (args.channel == "beta")
        ]
        target = max(candidates, key=release_version)
    if bool(release_version(target)[1]) != (args.channel == "beta"):
        raise ValueError("官方版本与发布通道不符")
    with tempfile.TemporaryDirectory() as temp:
        archive = Path(temp) / "target.zip"
        size, digest = download_release(target, args.arch, archive)
        manifest = build_manifest(
            archive, target, args.arch, args.channel, size, digest
        )
        with args.output.open("xb") as output:
            output.write(manifest)
    print(f"{target} / {args.arch}: {len(manifest)} bytes, ZIP SHA256 {digest}")


if __name__ == "__main__":
    main()
