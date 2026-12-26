"""Real native site socket lifecycle through both supported frontends."""
import http.client
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))


class WebSocketPortIntegration(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("clang"),
                         "requires a Linux native C compiler")
    def test_transport_loopback(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe"
            built = subprocess.run(["clang", "-std=c11", "-Wall", "-Wextra", "-Werror",
                                    str(ROOT / "tests/windows/web_socket_port.c"), "-o", str(probe)],
                                   capture_output=True, text=True, timeout=30)
            self.assertEqual(built.returncode, 0, built.stderr)
            run = subprocess.run([str(probe)], capture_output=True, text=True, timeout=5)
            self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "transport ok\n", ""))

    @unittest.skipUnless(sys.platform.startswith("linux") and RUST.is_file(),
                         "requires a Linux native Rust compiler and native toolchain")
    def test_collision_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "site.eng"
            source.write_text('set visits to 0.\nremember everything in "state.json".\n'
                              'when someone opens "/visit"\n'
                              '  add 1 to visits.\n  reply visits.\nthat\'s all.\n')
            for i, (name, compiler) in enumerate((("Python", [sys.executable, str(ROOT / "engc.py")]), ("Rust", [str(RUST)]))):
                with self.subTest(compiler=name):
                    cwd = folder / str(i)
                    cwd.mkdir()
                    executable = cwd / "site"
                    built = subprocess.run([*compiler, "build", str(source), "-o", str(executable)],
                                           capture_output=True, text=True, timeout=120)
                    self.assertEqual(built.returncode, 0, built.stderr)

                    def start(port=0):
                        env = dict(os.environ, PORT=str(port), PLAIN_WEB_EXIT_AFTER="100")
                        proc = subprocess.Popen([str(executable)], cwd=cwd, env=env,
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                        self.addCleanup(proc.stdout.close)
                        self.addCleanup(proc.stderr.close)
                        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
                        return proc

                    def ready(proc):
                        self.assertTrue(select.select([proc.stderr], [], [], 8)[0])
                        line = proc.stderr.readline().decode()
                        self.assertRegex(line, r"http://localhost:\d+")
                        return int(re.search(r"localhost:(\d+)", line)[1])

                    def request(port, path):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                        try:
                            conn.request("GET", path)
                            response = conn.getresponse()
                            return response.status, response.read()
                        finally:
                            conn.close()

                    first = start()
                    port = ready(first)
                    collision = start(port)
                    _, error = collision.communicate(timeout=8)
                    self.assertEqual(collision.returncode, 1)
                    self.assertIn(f"I can't open port {port}".encode(), error)
                    self.assertEqual(request(port, "/health"), (200, b"ok\n"))
                    self.assertEqual(request(port, "/visit"), (200, b"1"))
                    first.send_signal(signal.SIGTERM)
                    _, error = first.communicate(timeout=8)
                    self.assertEqual(first.returncode, 0, error)
                    second = start(port)
                    self.assertEqual(ready(second), port)
                    self.assertEqual(request(port, "/visit"), (200, b"2"))
                    second.send_signal(signal.SIGTERM)
                    _, error = second.communicate(timeout=8)
                    self.assertEqual(second.returncode, 0, error)


if __name__ == "__main__":
    unittest.main()
