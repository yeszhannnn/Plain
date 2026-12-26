"""Make a deterministic Windows ZIP from the existing release tarball."""
import argparse
import gzip
import hashlib
import re
import shutil
import tarfile
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

MAX_ARCHIVE = 512 * 1024 * 1024
MAX_TAR = 1024 * 1024 * 1024
MAX_ENTRIES = 100_000


def check_member_name(name: str, root: str, windows: bool) -> None:
    parts = name.split("/")
    if (len(name) > 2048 or parts[0] != root
            or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in parts)
            or any(c in name for c in '\\:*?"<>|') or any(not 32 <= ord(c) < 127 for c in name)):
        raise ValueError(f"unsupported archive entry: {name!r}")
    if windows:
        devices = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                   *(f"{base}{n}" for base in ("COM", "LPT") for n in range(1, 10))}
        if any(p.split(".")[0].rstrip(" ").upper() in devices for p in parts):
            raise ValueError(f"reserved Windows member name: {name!r}")


def check_zip_directory(archive, member) -> None:
    # Directory entries carry no content, but must still have a matching local
    # ZIP header. Opening checks the local name even when the inventory skips it.
    if member.file_size != 0 or member.CRC != 0:
        raise ValueError("ZIP directory carries file data or bad CRC")
    with archive.open(member) as stream:
        if stream.read(1):
            raise ValueError("ZIP directory carries file data")


def check_member_tree(entries) -> None:
    # Include implicit parent paths, not just explicitly listed directories.
    # Case-insensitive extraction must not alias differently spelled paths.
    seen = {}
    for name, directory in entries:
        parts = name.split("/")
        for end in range(1, len(parts) + 1):
            path = "/".join(parts[:end])
            kind = end < len(parts) or directory
            value = (path, kind)
            if seen.setdefault(path.lower(), value) != value:
                raise ValueError(f"archive has colliding paths: {path!r}")


def convert(source: Path) -> Path:
    if not re.fullmatch(r"plain-(?:dev|v[0-9]+\.[0-9]+\.[0-9]+)-(?:x86_64|aarch64)-windows\.tar\.gz", source.name):
        raise ValueError("expected a Windows release tarball")
    root = source.name.removesuffix(".tar.gz")
    dest = source.with_name(root + ".zip")
    checksum = dest.with_suffix(".zip.sha256")
    legacy_checksum = source.with_suffix(".gz.sha256")
    if (not source.is_file() or source.is_symlink() or not legacy_checksum.is_file()
            or legacy_checksum.is_symlink() or legacy_checksum.stat().st_size > 4096):
        raise ValueError("expected a release tarball and its ordinary SHA-256 sidecar")
    record = legacy_checksum.read_text(encoding="ascii").strip().split()
    if (len(record) != 2 or not re.fullmatch(r"[a-fA-F0-9]{64}", record[0])
            or record[1] not in (source.name, "*" + source.name)):
        raise ValueError("invalid release tarball SHA-256 sidecar")
    # Decompress once into a bounded, seekable temporary file. Sorting entries in
    # a compressed TAR otherwise requires repeated decompression on every backward seek.
    with source.open("rb") as compressed, tempfile.TemporaryFile() as plain_tar:
        if source.stat().st_size > MAX_ARCHIVE:
            raise ValueError("archive exceeds 512 MiB")
        if hashlib.file_digest(compressed, "sha256").hexdigest() != record[0].lower():
            raise ValueError("release tarball SHA-256 mismatch")
        compressed.seek(0)
        total = 0
        with gzip.GzipFile(fileobj=compressed) as gz:
            for chunk in iter(lambda: gz.read(1024 * 1024), b""):
                total += len(chunk)
                if total > MAX_TAR:
                    raise ValueError("expanded archive exceeds 1 GiB")
                plain_tar.write(chunk)
        plain_tar.seek(0)
        return convert_tar(plain_tar, root, dest, checksum)


def convert_tar(plain_tar, root: str, dest: Path, checksum: Path) -> Path:
    with tarfile.open(fileobj=plain_tar, mode="r:") as archive:
        entries = {}
        for item in archive:
            if len(entries) >= MAX_ENTRIES:
                raise ValueError("archive has more than 100000 entries")
            name = item.name
            check_member_name(name, root, True)
            if name.casefold() in entries or not (item.isfile() or item.isdir()):
                raise ValueError(f"unsupported archive entry: {name!r}")
            entries[name.casefold()] = item
        check_member_tree((item.name, item.isdir()) for item in entries.values())
        for name in (f"{root}/bin/plain.exe", f"{root}/lib/plain/zig/zig.exe", f"{root}/lib/plain/gc/lib/libgc.a"):
            item = entries.get(name.casefold())
            if item is None or not item.isfile() or item.size == 0 or item.name != name:
                raise ValueError(f"missing required file: {name}")
        created = []
        try:
            with dest.open("xb") as out:
                created.append(dest)
                with ZipFile(out, "w") as result:
                    for item in sorted(entries.values(), key=lambda item: item.name):
                        info = ZipInfo(item.name + ("/" if item.isdir() else ""))
                        info.create_system = 3
                        info.external_attr = ((0o40755 if item.isdir() else 0o100644) << 16)
                        if item.isdir():
                            info.external_attr |= 0x10
                            result.writestr(info, b"")
                        else:
                            info.compress_type = ZIP_DEFLATED
                            info.file_size = item.size
                            with archive.extractfile(item) as stream, result.open(info, "w") as z:
                                shutil.copyfileobj(stream, z)
            with dest.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            with checksum.open("x", encoding="ascii", newline="\n") as out:
                created.append(checksum)
                out.write(f"{digest}  {dest.name}\n")
        except BaseException:
            for path in reversed(created):
                path.unlink()
            raise
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        print(convert(args.source))
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.exit(1, f"{exc}\n")
