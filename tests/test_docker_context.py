import hashlib
import importlib.util
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "docker_context", Path(__file__).resolve().parents[1] / "deploy/docker/context.py")
context = importlib.util.module_from_spec(spec)
spec.loader.exec_module(context)

BASE = "debian:bookworm-slim@sha256:" + "a"*64
SQLITE = "3.40.1-2+deb12u2"

@unittest.skipUnless(sys.platform.startswith("linux"), "requires the Linux release build host")
class DockerContext(unittest.TestCase):
    def fixture(self, folder, machine):
        # Synthetic ELF header and executable load segment; no code execution.
        data = bytearray(121)
        data[:7] = b"\x7fELF\x02\x01\x01"
        struct.pack_into("<HHIQQ", data, 16, 2, machine, 1, 0x400078, 64)
        struct.pack_into("<HHH", data, 52, 64, 56, 1)
        struct.pack_into("<IIQQQQQQ", data, 64, 1, 5, 0, 0x400000, 0, len(data), len(data), 4096)
        app = Path(folder) / "app"
        app.write_bytes(data)
        return app, hashlib.sha256(data).hexdigest()

    def test_architecture_and_hash(self):
        for name, machine in context.MACHINES.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                app, sha = self.fixture(tmp, machine)
                self.assertEqual(context.checked_app(app, name, sha), app.read_bytes())
                other = "arm64" if name == "amd64" else "amd64"
                with self.assertRaisesRegex(ValueError, "architecture"):
                    context.checked_app(app, other, sha)
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    context.checked_app(app, name, "0"*64)

    def test_reject_nonlaunchable_elf_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.fixture(tmp, 62)
            original = app.read_bytes()
            for offset, fmt, value in ((20, "<I", 0), (24, "<Q", 0), (24, "<Q", 0x500000),
                                       (32, "<Q", len(original)), (56, "<H", 0), (68, "<I", 4),
                                       (96, "<Q", len(original) + 1)):
                with self.subTest(offset=offset, value=value):
                    data = bytearray(original)
                    struct.pack_into(fmt, data, offset, value)
                    app.write_bytes(data)
                    digest = hashlib.sha256(data).hexdigest()
                    with self.assertRaisesRegex(ValueError, "ELF"):
                        context.prepare(app, "amd64", digest, BASE, SQLITE, Path(tmp) / "context")
                    self.assertFalse((Path(tmp) / "context").exists())

    def test_context_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, sha = self.fixture(tmp, 62)
            out = Path(tmp) / "context"
            context.prepare(app, "amd64", sha, BASE, SQLITE, out)
            self.assertEqual((out / "dispatch").read_bytes(), app.read_bytes())
            dockerfile = (out / "Dockerfile").read_text()
            for line in ('FROM '+BASE, 'libsqlite3-0='+SQLITE, 'USER 10001:10001', 'WORKDIR /data', 'VOLUME ["/data"]',
                         'STOPSIGNAL SIGTERM', 'ENTRYPOINT ["/opt/plain/dispatch"]',
                         'chown 10001:10001 /data', 'sha256sum -c -',
                         'test "$TARGETARCH" = "$APP_ARCH"'):
                self.assertIn(line, dockerfile)
            with self.assertRaises(FileExistsError):
                context.prepare(app, "amd64", sha, BASE, SQLITE, out)

    def test_invalid_base_and_untrusted_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, sha = self.fixture(tmp, 62)
            out = Path(tmp) / "context"
            for base in ("debian:bookworm-slim", BASE+"\nRUN bad", BASE+";bad", ""):
                with self.assertRaisesRegex(ValueError, "base must"):
                    context.prepare(app, "amd64", sha, base, SQLITE, out)
                self.assertFalse(out.exists())
            for version in ("", "latest", SQLITE+";bad", SQLITE+"\nRUN bad"):
                with self.assertRaisesRegex(ValueError, "SQLite"):
                    context.prepare(app, "amd64", sha, BASE, version, out)
                self.assertFalse(out.exists())
            link = Path(tmp) / "link"
            link.symlink_to(app)
            with self.assertRaisesRegex(ValueError, "regular"):
                context.prepare(link, "amd64", sha, BASE, SQLITE, out)
            with self.assertRaisesRegex(ValueError, "regular"):
                context.prepare(Path(tmp), "amd64", sha, BASE, SQLITE, out)
            with mock.patch.object(context, "MAX_APP_BYTES", 63):
                with self.assertRaisesRegex(ValueError, "size bounds"):
                    context.prepare(app, "amd64", sha, BASE, SQLITE, out)
            self.assertFalse(out.exists())

    def test_copy_verification_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, sha = self.fixture(tmp, 62)
            out = Path(tmp) / "context"
            with mock.patch.object(Path, "read_bytes", return_value=b"corrupt"):
                with self.assertRaisesRegex(ValueError, "copied app"):
                    context.prepare(app, "amd64", sha, BASE, SQLITE, out)
            self.assertFalse(out.exists())
            original_open = Path.open
            def bad_open(path, *args, **kwargs):
                if path.name == "Dockerfile":
                    raise OSError("simulated write error")
                return original_open(path, *args, **kwargs)
            with mock.patch.object(Path, "open", bad_open):
                with self.assertRaisesRegex(OSError, "simulated"):
                    context.prepare(app, "amd64", sha, BASE, SQLITE, out)
            self.assertFalse(out.exists())

if __name__ == "__main__":
    unittest.main()
