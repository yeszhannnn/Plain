import hashlib
import io
import json
import pathlib
import os
import sys
import stat
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
from macos_pkg_source import prepare
from release_version import metadata

FIXTURES = os.environ.get("PLAIN_TEST_MACHO_FIXTURES")

def fixture(arch):
    if FIXTURES:
        return (pathlib.Path(FIXTURES) / arch).read_bytes()
    # Synthetic header for portable format checks; not an executable acceptance test.
    cpu = 0x01000007 if arch == "x86_64" else 0x0100000C
    return b"\xcf\xfa\xed\xfe" + cpu.to_bytes(4, "little") + bytes(56)


class PrepareTests(unittest.TestCase):
    def archive(self, directory, target, actual, extra=b"payload", empty_dirs=()):
        root = f"plain-v1.0.0-{target}"
        path = directory / (root + ".tar.gz")
        binary = fixture(actual)
        files = {"bin/plain": binary, "lib/plain/zig/zig": binary,
                 "lib/plain/gc/lib/libgc.a": b"!<arch>\n",
                 "lib/plain/gc/include/gc.h": b"test fixture",
                 "release.json": json.dumps(metadata("v1.0.0", target, hashlib.sha256(binary).hexdigest())).encode(),
                 "README.md": extra}
        with tarfile.open(path, "w:gz") as tar:
            for name, data in files.items():
                entry = tarfile.TarInfo(root + "/" + name)
                entry.size = len(data)
                entry.mode = 0o755 if name in ("bin/plain", "lib/plain/zig/zig") else 0o644
                tar.addfile(entry, io.BytesIO(data))
            for name in empty_dirs:
                entry = tarfile.TarInfo(root + "/" + name)
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o755
                tar.addfile(entry)
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
        path.with_name(path.name + ".sha256").write_text(f"{checksum}  {path.name}\n")
        return path, checksum

    def test_both_native_fixture_architectures(self):
        for target, actual in (("x86_64-macos", "x86_64"), ("aarch64-macos", "arm64")):
            with tempfile.TemporaryDirectory() as temp:
                d = pathlib.Path(temp)
                p, checksum = self.archive(d, target, actual)
                prepare("v1.0.0", target, p, checksum, "Developer ID Installer: TEST", "test", d/"stage")
                plan = json.loads((d/"stage/plan.json").read_text())
                self.assertEqual(plan["architecture"], actual)
                self.assertEqual(plan["identifier"], "com.unindexed0.plain")
                self.assertEqual(plan["status"], "source-only")
                self.assertEqual(plan["install_prefix"], "/usr/local/libexec/plain")
                self.assertEqual(plan["link"], "/usr/local/bin/plain")
                raw = (d/"stage/plan.json").read_text()
                self.assertNotIn("Developer ID Installer: TEST", raw)
                self.assertNotIn('"test"', raw)
                self.assertIn("${PLAIN_INSTALLER_IDENTITY}", raw)
                self.assertIn("${PLAIN_NOTARY_PROFILE}", raw)
                self.assertEqual(os.readlink(d/"stage/root/usr/local/bin/plain"), "../libexec/plain/bin/plain")
                with self.assertRaises(FileExistsError):
                    prepare("v1.0.0", target, p, checksum, "Developer ID Installer: TEST", "test", d/"stage")
                self.assertEqual((d/"stage/plan.json").read_text(), raw)
                self.assertEqual((d/"stage/root/usr/local/bin/plain").read_bytes(),
                                 fixture(actual))
                self.assertEqual(len(plan["inventory"]), 6)
                self.assertIn("hostArchitectures=\"" + actual + "\"", (d/"stage/Distribution.xml").read_text())

    @unittest.skipIf(os.name == "nt", "POSIX payload modes")
    def test_private_umask_does_not_affect_installed_directory_modes(self):
        for target, actual in (("x86_64-macos", "x86_64"), ("aarch64-macos", "arm64")):
            with tempfile.TemporaryDirectory() as temp:
                d = pathlib.Path(temp)
                p, checksum = self.archive(d, target, actual)
                previous = os.umask(0o077)
                try:
                    prepare("v1.0.0", target, p, checksum, "Developer ID Installer: TEST", "test", d/"stage")
                finally:
                    os.umask(previous)
                self.assertEqual(stat.S_IMODE((d/"stage").stat().st_mode), 0o700)
                payload = d/"stage/root"
                for directory in (payload, *payload.rglob("*")):
                    if not directory.is_symlink() and directory.is_dir():
                        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o755, str(directory))
                self.assertEqual(stat.S_IMODE((payload/"usr/local/bin/plain").stat().st_mode), 0o755)

    def test_empty_archive_directory_is_preserved(self):
        for target, actual in (("x86_64-macos", "x86_64"), ("aarch64-macos", "arm64")):
            with tempfile.TemporaryDirectory() as temp:
                d = pathlib.Path(temp)
                p, checksum = self.archive(d, target, actual, empty_dirs=("optional-empty/nested",))
                prepare("v1.0.0", target, p, checksum, "Developer ID Installer: TEST", "test", d/"stage")
                prefix = d/"stage/root/usr/local/libexec/plain"
                self.assertTrue((prefix/"optional-empty/nested").is_dir())
                self.assertEqual(list((prefix/"optional-empty/nested").iterdir()), [])
                plan = json.loads((d/"stage/plan.json").read_text())
                root = f"plain-v1.0.0-{target}"
                self.assertIn(root+"/optional-empty", plan["directories"])
                self.assertIn(root+"/optional-empty/nested", plan["directories"])
                self.assertEqual(len(plan["inventory"]), 6)

    def test_same_size_payload_change_rehashed_sidecar(self):
        with tempfile.TemporaryDirectory() as temp:
            d = pathlib.Path(temp)
            p, checksum = self.archive(d, "x86_64-macos", "x86_64")
            p, _ = self.archive(d, "x86_64-macos", "x86_64", b"PAYLOAD")
            with self.assertRaisesRegex(ValueError, "independent trusted"):
                prepare("v1.0.0", "x86_64-macos", p, checksum, "Developer ID Installer: TEST", "test", d/"stage")
            self.assertFalse((d/"stage").exists())

    def test_wrong_arch(self):
        with tempfile.TemporaryDirectory() as temp:
            d = pathlib.Path(temp)
            p, checksum = self.archive(d, "x86_64-macos", "arm64")
            with self.assertRaisesRegex(ValueError, "architecture"):
                prepare("v1.0.0", "x86_64-macos", p, checksum, "Developer ID Installer: TEST", "test", d/"stage")

    def test_missing_signer(self):
        with tempfile.TemporaryDirectory() as temp:
            d = pathlib.Path(temp)
            p, checksum = self.archive(d, "x86_64-macos", "x86_64")
            with self.assertRaisesRegex(ValueError, "identity and notary"):
                prepare("v1.0.0", "x86_64-macos", p, checksum, "", "", d/"stage")

if __name__ == "__main__":
    unittest.main()
