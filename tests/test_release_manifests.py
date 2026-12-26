"""Exercise the offline generator with genuine executable-format fixture bytes."""
import hashlib
import io
import json
import os
import stat
import struct
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from test_release_set import gc_archive

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools/release_manifests.py"
TAG = "v900.12.6"
TARGETS = {"aarch64-macos": ("arm64", ".tar.gz"),
           "x86_64-macos": ("x86_64", ".tar.gz"),
           "x86_64-windows": ("windows.exe", ".zip"), "aarch64-windows": ("windows-arm64.exe", ".zip")}


def toolchain_fixture_files(target):
    # Presence controls, not real compiler resources or a functioning GC.
    relative = ["gc/include/gc.h", "gc/include/gc_config_macros.h", "gc/include/gc_version.h",
                "gc/include/gc_pthread_redirects.h", "zig/lib/std/std.zig", "zig/lib/compiler_rt.zig",
                "zig/lib/include/stdint.h"]
    if target.endswith("windows"):
        relative += ["zig/lib/libc/include/any-windows-any/windows.h", "zig/lib/libc/mingw/crt/crtexe.c"]
    else:
        relative += ["zig/lib/libc/include/any-macos-any/stdio.h", "zig/lib/libc/darwin/libSystem.tbd"]
    return {"lib/plain/"+name:b"fixture only: not a toolchain resource\n" for name in relative}


def fixture_gc(target):
    # Optional genuine cross-built COFF archive fixtures. The default is a
    # structural header fixture, not a functioning GC implementation.
    real = os.environ.get("PLAIN_MANIFEST_GC_FIXTURES")
    if real:
        return (Path(real) / (target + ".a")).read_bytes()
    return gc_archive(target)


def pack_fixture(directory, tag, target, executable_directory, *, omit=None, empty=None, nonexec=None, binaries=None):
    binary, suffix = TARGETS[target]
    folder = f"plain-{tag}-{target}"
    path = directory / (folder + suffix)
    binary_bytes = (executable_directory / binary).read_bytes()
    extension = ".exe" if target.endswith("windows") else ""
    files = {f"bin/plain{extension}": binary_bytes,
             f"lib/plain/zig/zig{extension}": binary_bytes,
             "lib/plain/gc/lib/libgc.a": (fixture_gc(target) if target.endswith("windows")
                                         else b"fixture only: not Boehm GC\n"),
             **toolchain_fixture_files(target)}
    if binaries:
        files.update(binaries)
    if omit:
        del files[omit]
    if empty:
        files[empty]=b""
    if suffix == ".zip":
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, payload in files.items():
                archive.writestr(f"{folder}/{name}", payload)
    else:
        with tarfile.open(path, "w:gz") as archive:
            for name, payload in files.items():
                entry = tarfile.TarInfo(f"{folder}/{name}")
                entry.size = len(payload)
                entry.mode = 0o644 if name==nonexec else 0o755
                archive.addfile(entry, io.BytesIO(payload))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_fixture(directory, tag, executable_directory):
    hashes = {target:pack_fixture(directory, tag,target,executable_directory) for target in TARGETS}
    return {"schema": 1, "tag": tag, "download_base": "https://packages.example.invalid/test/releases",
            "sha256": hashes}


class ReleaseManifests(unittest.TestCase):
    def setUp(self):
        fixture = os.environ.get("PLAIN_MANIFEST_FIXTURES")
        if not fixture:
            self.skipTest("set PLAIN_MANIFEST_FIXTURES to the cross-built format smoke binaries")
        self.fixture = Path(fixture)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="Plain test mirror ")))
        self.artifacts = self.root / "release artifacts"
        self.artifacts.mkdir()
        self.expected = build_fixture(self.artifacts, TAG, self.fixture)
        self.inventory = self.root / "release inventory.json"
        self.save()
        self.output = self.root / "generated manifests"

    def save(self):
        self.inventory.write_text(json.dumps(self.expected), encoding="utf-8")

    def run_manifest(self, status, *args):
        p = subprocess.run([sys.executable, str(GENERATOR), str(self.inventory), str(self.artifacts),
                            str(self.output), *args], capture_output=True, text=True, timeout=15)
        self.assertEqual((p.returncode, p.stderr), (status, ""), p)
        result = json.loads(p.stdout)
        self.assertEqual(result["ok"], status == 0)
        return result

    def test_dry_run_then_emit_same_hashes_validated_with_official_schemas(self):
        plan = self.run_manifest(0, "--dry-run")
        self.assertTrue(plan["dry_run"])
        self.assertFalse(self.output.exists())
        actual = self.run_manifest(0)
        self.assertFalse(actual["dry_run"])
        self.assertEqual(plan["files"], actual["files"])
        self.assertEqual(actual["asset_sha256"], self.expected["sha256"])
        for name, digest in plan["files"].items():
            self.assertEqual(hashlib.sha256((self.output / name).read_bytes()).hexdigest(), digest)
        winget_text = (self.output / "winget/unindexed0.Plain.installer.yaml").read_text()
        scoop = json.loads((self.output / "scoop/plain.json").read_bytes())
        formula = (self.output / "homebrew/plain.rb").read_text()
        digest = self.expected["sha256"]["x86_64-windows"]
        self.assertIn(digest, winget_text)
        self.assertEqual(scoop["architecture"]["64bit"]["hash"], digest)
        self.assertEqual(scoop["version"], actual["version"])
        self.assertEqual(scoop["architecture"]["arm64"]["hash"], self.expected["sha256"]["aarch64-windows"])
        self.assertIn(self.expected["sha256"]["aarch64-windows"], winget_text)
        for target in ("aarch64-macos", "x86_64-macos"):
            self.assertIn(self.expected["sha256"][target], formula)
        self.assertNotIn("env_add_path", scoop)
        self.assertNotIn("installer", scoop)
        self.assertNotIn("autoupdate", scoop)
        self.assertIn('bin.install_symlink libexec/"bin/plain"', formula)
        self.assertNotIn("shell_output", formula)
        self.assertNotIn("ArchiveBinariesDependOnPath", winget_text)
        schemas = os.environ.get("PLAIN_MANIFEST_SCHEMAS")
        if schemas:
            import jsonschema
            import yaml
            schema_paths = Path(schemas)
            for name, observed in (("winget-installer", yaml.safe_load(winget_text)),
                                   ("winget-version", yaml.safe_load((self.output / "winget/unindexed0.Plain.yaml").read_text())),
                                   ("winget-defaultLocale", yaml.safe_load((self.output / "winget/unindexed0.Plain.locale.en-US.yaml").read_text())),
                                   ("scoop", scoop)):
                schema = json.loads((schema_paths / f"{name}.json").read_bytes())
                # All refs in the pinned primary schemas are internal. Block schema retrieval.
                self.assertTrue(all(not isinstance(ref, str) or ref.startswith("#")
                                    for ref in _refs(schema)), name)
                jsonschema.Draft7Validator.check_schema(schema)
                jsonschema.Draft7Validator(schema).validate(observed)
        ruby = os.environ.get("PLAIN_TEST_RUBY")
        if ruby:
            check = subprocess.run([ruby, "--disable-gems", "-c", str(self.output / "homebrew/plain.rb")],
                                   capture_output=True, text=True, timeout=5)
            self.assertEqual((check.returncode, check.stdout.strip()), (0, "Syntax OK"), check)

    def test_release_change_regenerates_all_three(self):
        first = self.run_manifest(0, "--dry-run")
        self.expected = build_fixture(self.artifacts, "v900.12.7", self.fixture)
        self.save()
        second = self.run_manifest(0)
        self.assertEqual(second["version"], "900.12.7")
        self.assertTrue(all(first["files"][name] != value for name, value in second["files"].items()))

    def test_wrong_digest_and_unsafe_base_fail_before_any_write(self):
        archive = self.artifacts / f"plain-{TAG}-x86_64-windows.zip"
        with archive.open("ab") as f:
            f.write(b"controlled damage")
        self.assertIn("SHA-256 mismatch", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())
        self.expected["download_base"] = "http://packages.example.invalid/test/releases"
        self.save()
        self.assertIn("simple HTTPS URL", self.run_manifest(1, "--dry-run")["error"])
        self.assertFalse(self.output.exists())

    def test_digest_matching_incomplete_bundle_is_rejected(self):
        archive = self.artifacts / f"plain-{TAG}-x86_64-windows.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.write(self.fixture / "windows.exe", f"plain-{TAG}-x86_64-windows/bin/plain.exe")
        self.expected["sha256"]["x86_64-windows"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.save()
        self.assertIn("missing Plain or its bundled toolchain", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_misidentified_windows_architecture_fails(self):
        target="aarch64-windows"
        self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture,
            binaries={"bin/plain.exe":(self.fixture/"windows.exe").read_bytes()})
        self.save()
        self.assertIn("unexpected Windows executable architecture", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_misidentified_windows_gc_architecture_fails(self):
        member = "lib/plain/gc/lib/libgc.a"
        for target, wrong in (("aarch64-windows", "x86_64-windows"), ("x86_64-windows", "aarch64-windows")):
            with self.subTest(target=target):
                self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture,
                    binaries={member:fixture_gc(wrong)})
                self.save()
                self.assertIn("wrong Windows GC object format or architecture", self.run_manifest(1)["error"])
                self.assertFalse(self.output.exists())
                self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture)
                self.save()
        self.run_manifest(0, "--dry-run")
        self.assertFalse(self.output.exists())

    def test_misidentified_macos_architecture_fails(self):
        target="aarch64-macos"
        self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture,
            binaries={"bin/plain":(self.fixture/"x86_64").read_bytes()})
        self.save()
        self.assertIn("unexpected macOS executable architecture", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_digest_matching_missing_core_build_resource_is_rejected(self):
        for target in TARGETS:
            for member in sorted(toolchain_fixture_files(target)):
                with self.subTest(target=target,member=member):
                    self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture,omit=member)
                    self.save()
                    self.assertIn(member,self.run_manifest(1)["error"])
                    self.assertFalse(self.output.exists())
            self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture)
            self.save()

    def test_digest_matching_empty_toolchain_resource_is_rejected(self):
        target="x86_64-windows"
        member="lib/plain/gc/include/gc.h"
        self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture,empty=member)
        self.save()
        self.assertIn(member,self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_macos_binary_requires_execute_permission(self):
        target="aarch64-macos"
        for member in ("bin/plain","lib/plain/zig/zig"):
            with self.subTest(member=member):
                self.expected["sha256"][target] = pack_fixture(self.artifacts,TAG,target,self.fixture,nonexec=member)
                self.save()
                self.assertIn("execute permission",self.run_manifest(1)["error"])
                self.assertFalse(self.output.exists())

    def test_digest_matching_unsafe_zip_is_rejected(self):
        archive = self.artifacts / f"plain-{TAG}-x86_64-windows.zip"
        folder = f"plain-{TAG}-x86_64-windows"
        base = archive.read_bytes()
        for relative in ("../escape", "BIN/other.exe", "bin/plain.exe/child", "NUL.txt", "sym"):
            with self.subTest(relative=relative):
                archive.write_bytes(base)
                with zipfile.ZipFile(archive, "a") as z:
                    item = zipfile.ZipInfo(f"{folder}/{relative}")
                    if relative == "sym":
                        item.create_system = 3
                        item.external_attr = stat.S_IFLNK << 16
                    z.writestr(item, b"fixture")
                self.expected["sha256"]["x86_64-windows"] = hashlib.sha256(archive.read_bytes()).hexdigest()
                self.save()
                self.run_manifest(1)
                self.assertFalse(self.output.exists())

    def test_digest_matching_corrupt_resource_crc_is_rejected(self):
        target = "x86_64-windows"
        archive = self.artifacts / f"plain-{TAG}-{target}.zip"
        member = f"plain-{TAG}-{target}/lib/plain/gc/include/gc.h"
        with zipfile.ZipFile(archive) as z:
            row = z.getinfo(member)
            crc, local = row.CRC, row.header_offset
        raw = bytearray(archive.read_bytes())
        # Both local and central headers declare the same incorrect CRC.
        central = raw.index(b"PK\x01\x02")
        while raw[central+46:central+46+len(member)] != member.encode():
            central = raw.index(b"PK\x01\x02", central+4)
        self.assertEqual(struct.unpack_from("<I", raw, local+14)[0], crc)
        self.assertEqual(struct.unpack_from("<I", raw, central+16)[0], crc)
        struct.pack_into("<I", raw, local+14, crc^1)
        struct.pack_into("<I", raw, central+16, crc^1)
        archive.write_bytes(raw)
        self.expected["sha256"][target] = hashlib.sha256(raw).hexdigest()
        self.save()
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(z.testzip(), member)
        self.assertIn("ZIP member CRC", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_digest_matching_nul_zip_member_is_rejected(self):
        target = "x86_64-windows"
        archive = self.artifacts / f"plain-{TAG}-{target}.zip"
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr(f"plain-{TAG}-{target}/extraXsuffix", b"fixture")
        raw = archive.read_bytes()
        self.assertEqual(raw.count(b"extraXsuffix"), 2)
        archive.write_bytes(raw.replace(b"extraXsuffix", b"extra\0suffix"))
        self.expected["sha256"][target] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.save()
        self.assertIn("unsupported member", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_digest_matching_directory_zip_member(self):
        target="x86_64-windows"
        folder=f"plain-{TAG}-{target}"
        path=self.artifacts/(folder+".zip")
        original=path.read_bytes()
        for variant in ("valid","local-name","directory-data"):
            with self.subTest(variant=variant):
                path.write_bytes(original)
                name=folder+"/docs/"
                with zipfile.ZipFile(path,"a") as z:
                    z.writestr(name,b"hidden" if variant=="directory-data" else b"")
                if variant=="local-name":
                    raw=path.read_bytes()
                    self.assertEqual(raw.count(name.encode()),2)
                    path.write_bytes(raw.replace(name.encode(),(folder+"/../x/").encode(),1))
                self.expected["sha256"][target]=hashlib.sha256(path.read_bytes()).hexdigest()
                self.save()
                self.run_manifest(0 if variant=="valid" else 1,"--dry-run")
                self.assertFalse(self.output.exists())

    def test_never_replaces_an_existing_destination(self):
        self.output.mkdir()
        existing = self.output / "keep.txt"
        existing.write_text("preserve me")
        self.run_manifest(1)
        self.assertEqual(list(self.output.iterdir()), [existing])
        self.assertEqual(existing.read_text(), "preserve me")


class LegacyWindowsPackageLayout(unittest.TestCase):
    def test_real_legacy_zip_has_required_resources(self):
        fixture = os.environ.get("PLAIN_MANIFEST_LEGACY_WINDOWS_ZIP")
        if not fixture:
            self.skipTest("set PLAIN_MANIFEST_LEGACY_WINDOWS_ZIP to the verified legacy ZIP")
        path = Path(fixture)
        self.assertEqual(path.name, "plain-v0.4.3-x86_64-windows.zip")
        with path.open("rb") as stream:
            self.assertEqual(hashlib.file_digest(stream,"sha256").hexdigest(),
                "795c0fade1496efdd8f7246d99f547a692cbd68c5ceba11572595829bcf6c483")
            stream.seek(0)
            sys.path.insert(0,str(ROOT/"tools"))
            try:
                from release_manifests import check_layout
                from release_set import check_windows_gc
                check_layout(stream,path.stem,True)
                stream.seek(0)
                with zipfile.ZipFile(stream) as archive:
                    with archive.open(f"{path.stem}/lib/plain/gc/lib/libgc.a") as library:
                        check_windows_gc(library, "x86_64-windows")
            finally:
                sys.path.pop(0)



def _refs(node):
    if isinstance(node, dict):
        if "$ref" in node:
            yield node["$ref"]
        for child in node.values():
            yield from _refs(child)
    elif isinstance(node, list):
        for child in node:
            yield from _refs(child)
