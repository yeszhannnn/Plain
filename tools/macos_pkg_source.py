"""Prepare (do not build or sign) native macOS installer inputs from a checked release."""
import argparse
import gzip
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
from xml.etree import ElementTree as ET

from release_set import inspect, MAX_ARCHIVE, MAX_TAR
from release_version import demand, digest, from_tag

IDENTIFIER = "com.unindexed0.plain"
PREFIX = "usr/local/libexec/plain"
LINK = "usr/local/bin/plain"
ARCHES = {"x86_64-macos": "x86_64", "aarch64-macos": "arm64"}


def prepare(tag, target, archive, trusted_sha, identity, notary_profile, destination):
    version = from_tag(tag)
    demand(target in ARCHES, "only native macOS architectures are supported")
    demand(re.fullmatch(r"[0-9a-f]{64}", trusted_sha), "independent trusted digest is required")
    demand(identity.startswith("Developer ID Installer: ") and identity.strip() != "Developer ID Installer:"
           and notary_profile.strip(), "Developer ID Installer identity and notary profile are required")
    checksum, inventory = inspect(tag, target, archive, inventory=True)
    demand(checksum == trusted_sha, "archive does not match independent trusted digest")
    root = f"plain-{tag}-{target}"
    # Copy before extracting. Check again to bind staging to the inspected archive.
    with tempfile.TemporaryDirectory() as scratch:
        snapshot = Path(scratch) / archive.name
        demand(archive.stat().st_size <= MAX_ARCHIVE, "archive exceeds limit")
        with archive.open("rb") as src, snapshot.open("xb") as dst:
            total = 0
            while chunk := src.read(1 << 20):
                total += len(chunk)
                demand(total <= MAX_ARCHIVE, "archive exceeds limit")
                dst.write(chunk)
        with snapshot.open("rb") as f:
            demand(digest(f) == checksum, "archive changed while preparing")
        destination.mkdir(mode=0o700)
        try:
            payload = destination / "root"
            package_home = payload / PREFIX
            package_home.mkdir(parents=True)
            directories = {package_home}
            with gzip.open(snapshot, "rb") as source, tempfile.TemporaryFile() as decompressed:
                total = 0
                while chunk := source.read(1 << 20):
                    total += len(chunk)
                    demand(total <= MAX_TAR, "expanded archive exceeds limit")
                    decompressed.write(chunk)
                decompressed.seek(0)
                with tarfile.open(fileobj=decompressed, mode="r:") as tar:
                    for item in tar:
                        if item.name == root:
                            demand(item.isdir(), "invalid archive root")
                            continue
                        relative = item.name.removeprefix(root + "/")
                        path = package_home / relative
                        for parent in path.parents:
                            if parent == package_home:
                                break
                            directories.add(parent)
                        if item.isdir():
                            directories.add(path)
                            path.mkdir(parents=True, exist_ok=True)
                            continue
                        demand(item.isfile() and item.name in inventory, "unexpected payload member")
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with tar.extractfile(item) as src, path.open("xb") as out:
                            shutil.copyfileobj(src, out)
                        path.chmod(0o755 if item.mode & 0o111 else 0o644)
            actual = {}
            for path in package_home.rglob("*"):
                if path.is_file():
                    with path.open("rb") as f:
                        actual[root + "/" + path.relative_to(package_home).as_posix()] = digest(f)
            demand(actual == inventory, "staged payload inventory mismatch")
            demand({package_home, *(p for p in package_home.rglob("*") if p.is_dir())} == directories,
                   "staged directory inventory mismatch")
            for executable in ("bin/plain", "lib/plain/zig/zig"):
                demand((package_home / executable).stat().st_mode & 0o111, "missing executable mode")
            link = payload / LINK
            link.parent.mkdir(parents=True)
            link.symlink_to("../libexec/plain/bin/plain")
            # pkgbuild archives payload modes, so a release operator's umask
            # must not make system directories inaccessible to ordinary users.
            for directory in (payload, *payload.rglob("*")):
                if not directory.is_symlink() and directory.is_dir():
                    directory.chmod(0o755)
            distribution = ET.Element("installer-gui-script", {"minSpecVersion": "2"})
            ET.SubElement(distribution, "title").text = "Plain " + version
            ET.SubElement(distribution, "options", {"hostArchitectures": ARCHES[target], "customize": "never"})
            ET.SubElement(distribution, "domains", {"enable_anywhere": "false", "enable_currentUserHome": "false",
                                                   "enable_localSystem": "true"})
            outline = ET.SubElement(distribution, "choices-outline")
            ET.SubElement(outline, "line", {"choice": "plain"})
            choice = ET.SubElement(distribution, "choice", {"id": "plain", "visible": "false"})
            ET.SubElement(choice, "pkg-ref", {"id": IDENTIFIER})
            ET.SubElement(distribution, "pkg-ref", {"id": IDENTIFIER, "version": version}).text = "component.pkg"
            ET.ElementTree(distribution).write(destination / "Distribution.xml", encoding="utf-8", xml_declaration=True)
            name = f"plain-{tag}-{target}.pkg"
            plan = {"status": "source-only", "archive_sha256": checksum, "inventory": inventory,
                    "directories": sorted(root + ("/" + p.relative_to(package_home).as_posix()
                                                  if p != package_home else "") for p in directories),
                    "identifier": IDENTIFIER, "architecture": ARCHES[target], "version": version,
                    "install_prefix": "/" + PREFIX, "link": "/" + LINK,
                    "commands": [
                        ["pkgbuild", "--root", "root", "--install-location", "/", "--identifier", IDENTIFIER,
                         "--version", version, "--ownership", "recommended", "component.pkg"],
                        ["productbuild", "--distribution", "Distribution.xml", "--package-path", ".", "unsigned.pkg"],
                        ["productsign", "--sign", "${PLAIN_INSTALLER_IDENTITY}", "unsigned.pkg", name],
                        ["xcrun", "notarytool", "submit", name, "--keychain-profile", "${PLAIN_NOTARY_PROFILE}", "--wait"],
                        ["xcrun", "stapler", "staple", name],
                        ["xcrun", "stapler", "validate", name],
                        ["pkgutil", "--check-signature", name],
                        ["spctl", "--assess", "--type", "install", "--verbose=4", name]]}
            (destination / "plan.json").write_text(json.dumps(plan, sort_keys=True, indent=2) + "\n")
        except (OSError, ValueError):
            shutil.rmtree(destination)
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("target", choices=ARCHES)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--trusted-sha256", required=True)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--notary-profile", required=True)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    prepare(args.tag, args.target, args.archive, args.trusted_sha256, args.identity,
            args.notary_profile, args.destination)
