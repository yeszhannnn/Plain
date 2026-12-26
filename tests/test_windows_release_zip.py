"""Offline conversion checks with controlled Windows release-layout tarballs."""
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

CONVERTER = Path(__file__).resolve().parents[1] / "tools/windows_release_zip.py"


class WindowsReleaseZip(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.set_target("x86_64")

    def set_target(self, arch):
        self.folder = f"plain-v900.12.6-{arch}-windows"
        self.source = self.root / (self.folder + ".tar.gz")
        self.zip = self.root / (self.folder + ".zip")
        self.sha = self.root / (self.folder + ".zip.sha256")
        self.old_sha = self.root / (self.folder + ".tar.gz.sha256")
        self.payload = {"bin/plain.exe": b"plain", "lib/plain/zig/zig.exe": b"zig",
                        "lib/plain/gc/lib/libgc.a": b"gc"}

    def pack(self, extra=(), reverse=False):
        with tarfile.open(self.source, "w:gz") as tf:
            files = list(self.payload.items())
            for name, data in reversed(files) if reverse else files:
                self.member(tf, name, data, mtime=99 if reverse else 1)
            for name, data in extra:
                self.member(tf, name, data)
        marker = "*" if reverse else " "
        self.old_sha.write_text(f"{hashlib.sha256(self.source.read_bytes()).hexdigest()} {marker}{self.source.name}\n")

    def member(self, tf, name, data, mtime=0):
        item = tarfile.TarInfo(f"{self.folder}/{name}")
        item.mtime = mtime
        if data is None:
            item.type = tarfile.SYMTYPE
            item.linkname = "bin/plain.exe"
            tf.addfile(item)
        else:
            item.size = len(data)
            tf.addfile(item, io.BytesIO(data))

    def convert(self, status):
        result = subprocess.run([sys.executable, str(CONVERTER), str(self.source)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, status, result)
        return result

    def test_deterministic_metadata_and_payload_both_architectures(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                self.set_target(arch)
                observed = []
                for reverse in (False, True):
                    self.pack(reverse=reverse)
                    original = self.source.read_bytes(), self.old_sha.read_bytes()
                    self.convert(0)
                    self.assertEqual(original, (self.source.read_bytes(), self.old_sha.read_bytes()))
                    observed.append(self.zip.read_bytes())
                    expected_sha = hashlib.sha256(observed[-1]).hexdigest()
                    self.assertEqual(self.sha.read_text(), f"{expected_sha}  {self.zip.name}\n")
                    with zipfile.ZipFile(self.zip) as z:
                        self.assertEqual(z.namelist(), sorted(f"{self.folder}/{name}" for name in self.payload))
                        for item in z.infolist():
                            self.assertEqual(item.date_time, (1980, 1, 1, 0, 0, 0))
                            self.assertEqual(item.create_system, 3)
                            self.assertEqual(item.external_attr >> 16, 0o100644)
                            self.assertEqual(z.read(item), self.payload[item.filename.removeprefix(self.folder + "/")])
                    self.zip.unlink()
                    self.sha.unlink()
                self.assertEqual(observed[0], observed[1])

    def test_invalid_members_fail_without_writes(self):
        for extra in (
            [("symlink", None)], [("../escape", b"x")], [("bin/plain.exe", b"x")],
            [("BIN/plain.exe", b"x")], [("BIN/another.exe", b"x")],
            [("bin/plain.exe/child", b"x")], [("CON.txt", b"x")],
            [("bin/trailing. ", b"x")], [("bin/name:stream", b"x")],
        ):
            with self.subTest(extra=extra):
                self.pack(extra)
                original = self.source.read_bytes(), self.old_sha.read_bytes()
                self.convert(1)
                self.assertFalse(self.zip.exists())
                self.assertFalse(self.sha.exists())
                self.assertEqual(original, (self.source.read_bytes(), self.old_sha.read_bytes()))

    def test_corrupt_or_missing_legacy_checksum_is_rejected(self):
        self.pack()
        original = self.source.read_bytes()
        current = self.old_sha.read_bytes()
        self.old_sha.unlink()
        self.convert(1)
        self.assertFalse(self.zip.exists())
        self.old_sha.write_bytes(current)
        self.source.write_bytes(original + b"controlled damage")
        self.assertIn("SHA-256 mismatch", self.convert(1).stderr)
        self.assertFalse(self.zip.exists())
        self.assertEqual(self.old_sha.read_bytes(), current)
        self.source.write_bytes(original)
        self.old_sha.write_text("0" * 64 + "  wrong.tar.gz\n")
        self.assertIn("invalid release tarball SHA-256", self.convert(1).stderr)
        self.assertFalse(self.sha.exists())

    def test_existing_zip_checksum_and_legacy_sidecar_preserved(self):
        self.pack()
        old = self.old_sha.read_bytes()
        self.sha.write_bytes(b"existing checksum\n")
        self.convert(1)
        self.assertFalse(self.zip.exists())
        self.assertEqual(self.sha.read_bytes(), b"existing checksum\n")
        self.assertEqual(self.old_sha.read_bytes(), old)
        self.zip.write_bytes(b"existing ZIP")
        self.convert(1)
        self.assertEqual(self.zip.read_bytes(), b"existing ZIP")
        self.assertEqual(self.sha.read_bytes(), b"existing checksum\n")
        self.assertEqual(self.old_sha.read_bytes(), old)
