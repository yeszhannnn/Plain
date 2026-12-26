"""Render offline Homebrew/WinGet/Scoop candidates from one verified release inventory."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import stat
import tarfile
from urllib.parse import urlsplit
import zipfile
from windows_release_zip import check_zip_directory, check_member_name, check_member_tree
from release_set import check_windows_gc

MAX_ARCHIVE = 512 * 1024 * 1024
MAX_CONTENT = 1024 * 1024 * 1024
MAX_ENTRIES = 100_000
TARGETS = {"aarch64-macos": ".tar.gz", "x86_64-macos": ".tar.gz", "x86_64-windows": ".zip", "aarch64-windows": ".zip"}
TAG = r"v(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})"
HOME = "https://github.com/unindexed0/Plain"


class ManifestError(ValueError):
    pass


def demand(condition, message):
    if not condition:
        raise ManifestError(message)


def load_inventory(path):
    def distinct(pairs):
        value = {}
        for key, raw in pairs:
            demand(key not in value, "duplicate inventory field")
            value[key] = raw
        return value

    with path.open("rb") as f:
        encoded = f.read(65537)
    demand(len(encoded) <= 65536, "inventory exceeds 64 KiB")
    data = json.loads(encoded.decode("utf-8"), object_pairs_hook=distinct)
    demand(isinstance(data, dict) and set(data) == {"schema", "tag", "download_base", "sha256"}
           and type(data["schema"]) is int and data["schema"] == 1, "invalid inventory schema")
    tag, url, hashes = data["tag"], data["download_base"], data["sha256"]
    demand(isinstance(tag, str) and re.fullmatch(TAG, tag), "expected a stable release tag")
    demand(isinstance(url, str) and len(url) <= 500
           and re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*", url),
           "download_base must be a simple HTTPS URL")
    parsed = urlsplit(url)
    demand(parsed.hostname and "." in parsed.hostname and parsed.port != 0
           and not any(segment in (".", "..") for segment in parsed.path.split("/")),
           "invalid download_base host or directory")
    demand(isinstance(hashes, dict) and set(hashes) == TARGETS.keys()
           and all(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) for digest in hashes.values()),
           "inventory needs one lowercase SHA-256 per release target")
    return tag, url, hashes


def digest_file(stream):
    observed = hashlib.sha256()
    count = 0
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        count += len(block)
        demand(count <= MAX_ARCHIVE, "archive exceeds 512 MiB")
        observed.update(block)
    return observed.hexdigest()


def archive_entries(stream, windows):
    if windows:
        with zipfile.ZipFile(stream) as archive:
            for member in archive.infolist():
                kind = stat.S_IFMT(member.external_attr >> 16)
                permitted = (kind in (0, stat.S_IFDIR if member.is_dir() else stat.S_IFREG)
                             and member.orig_filename == member.filename
                             and not (member.flag_bits & 1))
                if permitted and member.is_dir():
                    check_zip_directory(archive, member)
                yield (member.filename.removesuffix("/"), member.is_dir(), permitted,
                       member.file_size, member.external_attr >> 16)
    else:
        with tarfile.open(fileobj=stream, mode="r:gz") as archive:
            for member in archive:
                yield member.name, member.isdir(), member.isfile() or member.isdir(), member.size, member.mode


def check_layout(stream, folder, windows):
    exe = ".exe" if windows else ""
    executables = {f"{folder}/bin/plain{exe}", f"{folder}/lib/plain/zig/zig{exe}"}
    # Toolchain::command adds gc/include, and the bundled Zig's cc driver
    # needs its own compiler and platform-library resources. Presence of
    # the two executables alone cannot establish a usable portable install.
    # These markers are present in the pinned release distribution, not an
    # exhaustive attempt to verify every header or object in the toolchain.
    common = ("gc/lib/libgc.a", "gc/include/gc.h", "gc/include/gc_config_macros.h",
              "gc/include/gc_version.h", "gc/include/gc_pthread_redirects.h",
              "zig/lib/std/std.zig", "zig/lib/compiler_rt.zig", "zig/lib/include/stdint.h")
    platform = (("zig/lib/libc/include/any-windows-any/windows.h", "zig/lib/libc/mingw/crt/crtexe.c")
                if windows else
                ("zig/lib/libc/include/any-macos-any/stdio.h", "zig/lib/libc/darwin/libSystem.tbd"))
    required = executables | {f"{folder}/lib/plain/{member}" for member in common + platform}
    entries, paths, total = {}, [], 0
    for i, (path, directory, permitted, size, mode) in enumerate(archive_entries(stream, windows), 1):
        total += size
        demand(i <= MAX_ENTRIES and total <= MAX_CONTENT, "archive member inventory exceeds bounded layout")
        demand(permitted, "archive contains an unsupported member or path")
        demand(not directory or size == 0, "archive directory carries file data")
        check_member_name(path, folder, windows)
        paths.append((path, directory))
        key = path.lower()
        demand(key not in entries, "archive has duplicate case-insensitive paths")
        entries[key] = directory
        if path in required:
            demand(not directory and size > 0, f"bundled member is not a nonempty file: {path}")
            if not windows and path in executables:
                demand(mode & stat.S_IXUSR, f"macOS bundled executable lacks owner execute permission: {path}")
            required.remove(path)
    demand(not required, "archive is missing Plain or its bundled toolchain: " + ", ".join(sorted(required)))
    check_member_tree(paths)


def assets(inventory, directory):
    tag, base, hashes = load_inventory(inventory)
    result = {}
    for target, suffix in TARGETS.items():
        folder = f"plain-{tag}-{target}"
        basename = folder + suffix
        candidate = directory / basename
        demand(candidate.is_file() and not candidate.is_symlink(), f"missing ordinary artifact: {basename}")
        with candidate.open("rb") as stream:
            digest = digest_file(stream)
            demand(digest == hashes[target], f"archive SHA-256 mismatch: {basename}")
            stream.seek(0)
            try:
                check_layout(stream, folder, suffix == ".zip")
                if suffix == ".zip":
                    stream.seek(0)
                    with zipfile.ZipFile(stream) as win:
                        # A matching artifact hash can describe a broken ZIP.
                        # Verify local headers and CRCs for every member before
                        # publishing manifest candidates, not just executable headers.
                        demand(win.testzip() is None, "ZIP member CRC or local header mismatch")
                        with win.open(f"{folder}/lib/plain/gc/lib/libgc.a") as library:
                            check_windows_gc(library, target)
                        for rel in ("bin/plain.exe", "lib/plain/zig/zig.exe"):
                            with win.open(f"{folder}/{rel}") as binary:
                                hdr = binary.read(64)
                                demand(len(hdr) == 64 and hdr[:2] == b"MZ", "expected Windows PE executable")
                                offset = int.from_bytes(hdr[60:64], "little")
                                demand(64 <= offset <= 1048576, "unsupported PE offset")
                                binary.read(offset - 64)
                                machine = 0xaa64 if target == "aarch64-windows" else 0x8664
                                demand(binary.read(6) == b"PE\0\0" + machine.to_bytes(2, "little"), "unexpected Windows executable architecture")
                else:
                    stream.seek(0)
                    cpu = 0x0100000c if target == "aarch64-macos" else 0x01000007
                    expected = {f"{folder}/bin/plain", f"{folder}/lib/plain/zig/zig"}
                    with tarfile.open(fileobj=stream, mode="r|gz") as mac:
                        for member in mac:
                            if member.name in expected:
                                with mac.extractfile(member) as binary:
                                    hdr = binary.read(8)
                                    demand(hdr == b"\xcf\xfa\xed\xfe" + cpu.to_bytes(4, "little"),
                                           "unexpected macOS executable architecture")
                                expected.remove(member.name)
                    demand(not expected, "missing macOS executable")
            except (tarfile.TarError, EOFError, zipfile.BadZipFile, OSError, RuntimeError) as error:
                raise ManifestError(f"cannot read the archive layout: {basename}") from error
        result[target] = (folder, f"{base}/{tag}/{basename}", digest)
    return tag[1:], result


def render(version, records):
    arm, intel, win, winarm = (records[key] for key in TARGETS)
    homebrew = f"""class Plain < Formula
  desc "Plain programming language and native compiler"
  homepage "{HOME}"
  version "{version}"
  license any_of: ["MIT", "Apache-2.0"]
  depends_on :macos

  on_arm do
    url "{arm[1]}"
    sha256 "{arm[2]}"
  end
  on_intel do
    url "{intel[1]}"
    sha256 "{intel[2]}"
  end

  def install
    libexec.install "bin", "lib"
    bin.install_symlink libexec/"bin/plain"
  end

  test do
    system bin/"plain", "--version"
  end
end
"""
    winget_locale = f"""# yaml-language-server: $schema=https://aka.ms/winget-manifest.defaultLocale.1.10.0.schema.json
PackageIdentifier: unindexed0.Plain
PackageVersion: "{version}"
PackageLocale: en-US
Publisher: unindexed0
PackageName: Plain
License: MIT OR Apache-2.0
ShortDescription: Plain programming language and native compiler
PackageUrl: {HOME}
ManifestType: defaultLocale
ManifestVersion: "1.10.0"
"""
    winget_version = f"""# yaml-language-server: $schema=https://aka.ms/winget-manifest.version.1.10.0.schema.json
PackageIdentifier: unindexed0.Plain
PackageVersion: "{version}"
DefaultLocale: en-US
ManifestType: version
ManifestVersion: "1.10.0"
"""
    winget_installer = f"""# yaml-language-server: $schema=https://aka.ms/winget-manifest.installer.1.10.0.schema.json
PackageIdentifier: unindexed0.Plain
PackageVersion: "{version}"
Installers:
  - Architecture: x64
    Scope: user
    InstallerType: zip
    NestedInstallerType: portable
    InstallerUrl: "{win[1]}"
    InstallerSha256: "{win[2]}"
    NestedInstallerFiles:
      - RelativeFilePath: {win[0]}\\bin\\plain.exe
        PortableCommandAlias: plain
  - Architecture: arm64
    Scope: user
    InstallerType: zip
    NestedInstallerType: portable
    InstallerUrl: "{winarm[1]}"
    InstallerSha256: "{winarm[2]}"
    NestedInstallerFiles:
      - RelativeFilePath: {winarm[0]}\\bin\\plain.exe
        PortableCommandAlias: plain
ManifestType: installer
ManifestVersion: "1.10.0"
"""
    scoop = {
        "version": version, "description": "Plain programming language and native compiler",
        "homepage": HOME, "license": "MIT OR Apache-2.0",
        "architecture": {"64bit": {"url": win[1], "hash": win[2], "extract_dir": win[0]},
                         "arm64": {"url": winarm[1], "hash": winarm[2], "extract_dir": winarm[0]}},
        "bin": "bin\\plain.exe",
    }
    return {"homebrew/plain.rb": homebrew, "winget/unindexed0.Plain.yaml": winget_version,
            "winget/unindexed0.Plain.locale.en-US.yaml": winget_locale,
            "winget/unindexed0.Plain.installer.yaml": winget_installer,
            "scoop/plain.json": json.dumps(scoop, indent=2) + "\n"}


def generate(inventory, directory, destination, dry_run):
    version, records = assets(inventory, directory)
    files = render(version, records)
    if not dry_run:
        # Refuse overwriting anything, even an empty output directory.
        destination.mkdir()
        try:
            for name, content in files.items():
                path = destination / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(content.encode("utf-8"))
        except (OSError, ValueError):
            shutil.rmtree(destination)
            raise
    return {"version": version, "dry_run": dry_run,
            "files": {name: hashlib.sha256(content.encode("utf-8")).hexdigest()
                      for name, content in files.items()},
            "asset_sha256": {target: record[2] for target, record in records.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("artifact_directory", type=Path)
    parser.add_argument("output_directory", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="verify artifacts and report output hashes without writing")
    args = parser.parse_args()
    try:
        plan = generate(args.inventory, args.artifact_directory, args.output_directory, args.dry_run)
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(json.dumps({"ok": True, **plan}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
