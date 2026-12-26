"""Inspect release layout and digest without executing binaries or claiming signature verification."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile

from release_version import TARGETS, demand, digest, exe_name, from_tag, metadata
from windows_release_zip import MAX_ARCHIVE, MAX_TAR, MAX_ENTRIES, check_zip_directory, check_member_name, check_member_tree


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        demand(key not in result, "duplicate metadata JSON key")
        result[key] = value
    return result


def check_binary(f, target):
    prefix = f.read(64)
    arch, system = target.split("-")
    if system == "linux":
        machine = 62 if arch == "x86_64" else 183
        ok = prefix[:6] == b"\x7fELF\x02\x01" and len(prefix) >= 20 and int.from_bytes(prefix[18:20], "little") == machine
    elif system == "macos":
        cpu = 0x01000007 if arch == "x86_64" else 0x0100000C
        ok = prefix[:4] == b"\xcf\xfa\xed\xfe" and int.from_bytes(prefix[4:8], "little") == cpu
    else:
        machine = 0x8664 if arch == "x86_64" else 0xAA64
        ok = False
        if len(prefix) == 64 and prefix[:2] == b"MZ":
            offset = int.from_bytes(prefix[60:64], "little")
            if 64 <= offset <= 1 << 20:
                f.read(offset-64)
                pe = f.read(26)
                ok = (len(pe) == 26 and pe[:4] == b"PE\0\0" and
                      int.from_bytes(pe[4:6], "little") == machine and pe[24:26] == b"\x0b\x02")
    demand(ok, "wrong executable format or architecture")


def check_windows_gc(f, target):
    """The Windows release builds one COFF object, gc.o, into libgc.a."""
    expected = 0xAA64 if target == "aarch64-windows" else 0x8664
    demand(f.read(8) == b"!<arch>\n", "wrong GC archive format")
    symbols = 0
    object_seen = False
    while True:
        header = f.read(60)
        if not header:
            break
        demand(len(header) == 60 and header[58:] == b"`\n", "invalid GC archive member")
        name = header[:16].rstrip(b" ")
        raw_size = header[48:58].strip()
        demand(raw_size.isdigit(), "invalid GC archive member size")
        size = int(raw_size)
        demand(0 < size <= MAX_ARCHIVE, "invalid GC archive member size")
        remaining = size
        if name == b"/":
            # GNU/COFF ar may emit one or two linker symbol tables.
            symbols += 1
            demand(not object_seen and symbols <= 2, "unexpected GC archive member")
        elif name == b"gc.o/":
            demand(not object_seen and size >= 20, "unexpected GC archive member")
            object_seen = True
            coff = f.read(20)
            remaining -= 20
            sections = int.from_bytes(coff[2:4], "little")
            demand(len(coff) == 20 and int.from_bytes(coff[:2], "little") == expected
                   and sections > 0 and size >= 20 + 40 * sections
                   and coff[16:18] == b"\0\0",
                   "wrong Windows GC object format or architecture")
        else:
            raise ValueError("unexpected GC archive member")
        while remaining:
            chunk = f.read(min(remaining, 1 << 20))
            demand(bool(chunk), "truncated GC archive member")
            remaining -= len(chunk)
        if size % 2:
            demand(f.read(1) == b"\n", "invalid GC archive member padding")
    demand(object_seen, "missing GC object")


def inspect_members(archive, tag, target, root, iszip, inventory=False):
    entries = {}
    size = 0
    for row in (archive.infolist() if iszip else archive):
        name = row.filename.removesuffix("/") if iszip else row.name
        directory = row.is_dir() if iszip else row.isdir()
        length = row.file_size if iszip else row.size
        kind = stat.S_IFMT(row.external_attr >> 16) if iszip else None
        regular = (kind in (0, stat.S_IFDIR if directory else stat.S_IFREG) and row.orig_filename == row.filename and not (row.flag_bits & 1)) if iszip else row.isfile() or directory
        check_member_name(name, root, target.endswith("-windows"))
        demand(len(entries) < MAX_ENTRIES and name.lower() not in entries and regular and
               0 <= length <= MAX_TAR, "duplicate, unsupported or oversized archive entry")
        if directory:
            demand(length == 0, "archive directory carries file data")
            if iszip:
                # Inventory comparisons omit empty directories, but their local
                # ZIP headers must agree with the validated central names.
                check_zip_directory(archive, row)
        size += length
        demand(size <= MAX_TAR, "expanded archive exceeds limit")
        entries[name.lower()] = (name, directory, length, row)
    check_member_tree((x[0], x[1]) for x in entries.values())
    def entry(relative, limit):
        name = f"{root}/{relative}"
        item = entries.get(name.lower())
        demand(item and item[0] == name and not item[1] and 0 < item[2] <= limit,
               f"missing or invalid packaged file: {name}")
        return archive.open(item[3]) if iszip else archive.extractfile(item[3])
    with entry("release.json", 4096) as f:
        observed = json.load(f, object_pairs_hook=unique_json)
    binary = exe_name(target)
    with entry(binary, 128 << 20) as f:
        check_binary(f, target)
    with entry(binary, 128 << 20) as f:
        expected = metadata(tag, target, digest(f))
    with entry("lib/plain/zig/zig" + (".exe" if target.endswith("-windows") else ""), MAX_ARCHIVE) as f:
        check_binary(f, target)
    with entry("lib/plain/gc/lib/libgc.a", MAX_ARCHIVE) as f:
        if target.endswith("-windows"):
            check_windows_gc(f, target)
        else:
            demand(f.read(8) == b"!<arch>\n", "wrong GC archive format")
    with entry("lib/plain/gc/include/gc.h", MAX_ARCHIVE):
        pass
    demand(type(observed) is dict and type(observed.get("schema")) is int and observed == expected,
           "wrong packaged target, version, edition or binary digest")
    if inventory:
        contents = {}
        for name, directory, _, row in entries.values():
            if directory:
                continue
            with (archive.open(row) if iszip else archive.extractfile(row)) as member:
                contents[name] = digest(member)
        return contents


def verified_sidecar(path, checksum):
    sidecar = path.with_name(path.name + ".sha256")
    demand(sidecar.is_file() and not sidecar.is_symlink(), "expected ordinary SHA-256 sidecar")
    with sidecar.open("rb") as record:
        raw = record.read(512)
    match = re.fullmatch(rb"([0-9a-fA-F]{64}) [ *]([^\r\n]+)\r?\n", raw)
    demand(len(raw) < 512 and match and match[2] == path.name.encode("ascii") and
           match[1].decode().lower() == checksum, "wrong archive checksum or name")
    return raw


def inspect(tag, target, path, inventory=False):
    from_tag(tag)
    root = f"plain-{tag}-{target}"
    iszip = path.name.endswith(".zip")
    demand(target in TARGETS and (not iszip or target.endswith("-windows")), "unexpected platform or format")
    demand(path.name == root + (".zip" if iszip else ".tar.gz"), "wrong archive name")
    demand(path.is_file() and not path.is_symlink(), "expected ordinary archive")
    # Hash and parse the same open file, never a replacement at its path.
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        demand(stat.S_ISREG(before.st_mode) and before.st_size <= MAX_ARCHIVE,
               "expected bounded ordinary archive")
        checksum = digest(source)
        verified_sidecar(path, checksum)
        source.seek(0)
        if iszip:
            with zipfile.ZipFile(source) as archive:
                contents = inspect_members(archive, tag, target, root, True, inventory)
                if not inventory:
                    demand(archive.testzip() is None, "ZIP member CRC mismatch")
        else:
            with gzip.GzipFile(fileobj=source, mode="rb") as compressed, tempfile.TemporaryFile() as plain:
                total = 0
                for chunk in iter(lambda: compressed.read(1 << 20), b""):
                    total += len(chunk)
                    demand(total <= MAX_TAR, "expanded archive exceeds limit")
                    plain.write(chunk)
                plain.seek(0)
                with tarfile.open(fileobj=plain, mode="r:") as archive:
                    contents = inspect_members(archive, tag, target, root, False, inventory)
        after = os.fstat(source.fileno())
        demand(not path.is_symlink() and os.path.samestat(after, path.stat()) and
               (before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
               (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
               "release artifact changed while inspecting")
    return (checksum, contents) if inventory else checksum


def stage(tag, inputs, destination):
    from_tag(tag)
    demand(inputs.is_dir() and not inputs.is_symlink() and
           {p.name for p in inputs.iterdir()} == set(TARGETS), "unexpected or missing target directory")
    paths = []
    for target in TARGETS:
        directory = inputs / target
        formats = ("tar.gz", "zip") if target.endswith("-windows") else ("tar.gz",)
        names = [f"plain-{tag}-{target}.{fmt}" for fmt in formats]
        demand(directory.is_dir() and not directory.is_symlink() and
               {p.name for p in directory.iterdir()} == set(names + [n + ".sha256" for n in names]),
               f"unexpected or missing archive for {target}")
        windows_contents = None
        for name in names:
            path = directory / name
            if target.endswith("-windows"):
                checksum, contents = inspect(tag, target, path, inventory=True)
                if windows_contents is None:
                    windows_contents = contents
                else:
                    demand(windows_contents == contents, "Windows ZIP and TAR payloads differ")
            else:
                checksum = inspect(tag, target, path)
            sidecar = path.with_name(path.name + ".sha256")
            # Re-check the exact record whose bytes will be copied. It may
            # have changed after the archive inspection.
            sidecar_checksum = hashlib.sha256(verified_sidecar(path, checksum)).hexdigest()
            paths.extend(((path, checksum), (sidecar, sidecar_checksum)))
    destination.mkdir()
    try:
        for path, expected in paths:
            target_path = destination / path.name
            shutil.copyfile(path, target_path)
            with target_path.open("rb") as written:
                demand(digest(written) == expected, "release artifact changed while staging")
    except (OSError, ValueError):
        shutil.rmtree(destination)
        raise


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("tag")
    p.add_argument("target", choices=(*TARGETS, "stage"))
    p.add_argument("archive", type=Path)
    args = p.parse_args()
    if args.target == "stage":
        stage(args.tag, args.archive, Path("dist"))
    else:
        print(inspect(args.tag, args.target, args.archive))
