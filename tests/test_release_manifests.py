"""Exercise the offline generator with genuine executable-format fixture bytes."""
import hashlib
import io
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools/release_manifests.py"
TAG = "v900.12.6"
TARGETS = {"aarch64-macos": ("arm64", ".tar.gz"),
           "x86_64-macos": ("x86_64", ".tar.gz"),
           "x86_64-windows": ("windows.exe", ".zip"), "aarch64-windows": ("windows-arm64.exe", ".zip")}


def build_fixture(directory, tag, executable_directory):
    hashes = {}
    for target, (binary, suffix) in TARGETS.items():
        folder = f"plain-{tag}-{target}"
        path = directory / (folder + suffix)
        binary_bytes = (executable_directory / binary).read_bytes()
        extension = ".exe" if target.endswith("windows") else ""
        files = {f"{folder}/bin/plain{extension}": binary_bytes,
                 f"{folder}/lib/plain/zig/zig{extension}": binary_bytes,
                 f"{folder}/lib/plain/gc/lib/libgc.a": b"fixture only: not Boehm GC\n"}
        if suffix == ".zip":
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, payload in files.items():
                    archive.writestr(name, payload)
        else:
            with tarfile.open(path, "w:gz") as archive:
                for name, payload in files.items():
                    entry = tarfile.TarInfo(name)
                    entry.size = len(payload)
                    entry.mode = 0o755
                    archive.addfile(entry, io.BytesIO(payload))
        hashes[target] = hashlib.sha256(path.read_bytes()).hexdigest()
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
        archive = self.artifacts / f"plain-{TAG}-aarch64-windows.zip"
        folder = f"plain-{TAG}-aarch64-windows"
        with zipfile.ZipFile(archive, "w") as z:
            z.write(self.fixture / "windows.exe", f"{folder}/bin/plain.exe")
            z.write(self.fixture / "windows-arm64.exe", f"{folder}/lib/plain/zig/zig.exe")
            z.writestr(f"{folder}/lib/plain/gc/lib/libgc.a", b"fixture")
        self.expected["sha256"]["aarch64-windows"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.save()
        self.assertIn("unexpected Windows executable architecture", self.run_manifest(1)["error"])
        self.assertFalse(self.output.exists())

    def test_misidentified_macos_architecture_fails(self):
        archive = self.artifacts / f"plain-{TAG}-aarch64-macos.tar.gz"
        folder = f"plain-{TAG}-aarch64-macos"
        with tarfile.open(archive, "w:gz") as tf:
            for name, data in (("bin/plain", (self.fixture / "x86_64").read_bytes()),
                               ("lib/plain/zig/zig", (self.fixture / "arm64").read_bytes()),
                               ("lib/plain/gc/lib/libgc.a", b"fixture")):
                entry = tarfile.TarInfo(f"{folder}/{name}")
                entry.size = len(data)
                tf.addfile(entry, io.BytesIO(data))
        self.expected["sha256"]["aarch64-macos"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.save()
        self.assertIn("unexpected macOS executable architecture", self.run_manifest(1)["error"])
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

    def test_never_replaces_an_existing_destination(self):
        self.output.mkdir()
        existing = self.output / "keep.txt"
        existing.write_text("preserve me")
        self.run_manifest(1)
        self.assertEqual(list(self.output.iterdir()), [existing])
        self.assertEqual(existing.read_text(), "preserve me")


def _refs(node):
    if isinstance(node, dict):
        if "$ref" in node:
            yield node["$ref"]
        for child in node.values():
            yield from _refs(child)
    elif isinstance(node, list):
        for child in node:
            yield from _refs(child)
