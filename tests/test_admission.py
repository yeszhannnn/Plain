"""Request limits belong to the visitor, also when every request arrives through one proxy."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TEST_BINARY", ROOT / "compiler-rs/target/release/plain"))
SITE = 'when someone opens "/"\n  reply "hello".\nthat\'s all.\n'


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Admission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.source = Path(cls.folder.name) / "site.eng"
        cls.source.write_text(SITE, encoding="utf-8")
        native = Path(cls.folder.name) / "site"
        subprocess.run([sys.executable, ROOT / "engc.py", "build", cls.source, "-o", native], check=True, capture_output=True)
        cls.modes = {"interpreter": [sys.executable, str(ROOT / "engc.py"), "run", str(cls.source)], "native": [str(native)]}
        if RUST.is_file():
            subprocess.run([RUST, "build", cls.source, "-o", f"{native}-rs"], check=True, capture_output=True)
            cls.modes["native, Rust"] = [f"{native}-rs"]

    def serve(self, command, **settings):
        port = free_port()
        env = {k: v for k, v in os.environ.items() if not k.startswith("PLAIN_")}
        env.update(PORT=str(port), PLAIN_WEB_EXIT_AFTER="1000", PLAIN_LOG_LEVEL="off", **settings)
        process = subprocess.Popen(command, cwd=self.folder.name, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

        def stop():
            process.kill()
            process.communicate()
        self.addCleanup(stop)
        for _ in range(200):
            if process.poll() is not None:
                return process, None
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.05)

        def ask(path="/", *headers):
            with socket.create_connection(("127.0.0.1", port), 5) as s:
                s.sendall("\r\n".join([f"GET {path} HTTP/1.1", "Host: x", "Connection: close", *headers, "", ""]).encode())
                return int(s.makefile("rb").readline().split()[1])
        return process, ask

    def test_visitors_behind_a_trusted_proxy_have_their_own_limits(self):
        for mode, command in self.modes.items():
            with self.subTest(mode):
                _, ask = self.serve(command, PLAIN_TRUSTED_PROXIES="127.0.0.0/8, 10.1.0.0/16", PLAIN_RATE_LIMIT="1")
                for visitor in ("203.0.113.5", "203.0.113.6:4431", "[2001:db8:1:2::3]:443", "2001:db8:1:3::3", "::ffff:203.0.113.7"):
                    codes = [ask("/", f"X-Forwarded-For: {visitor}") for _ in range(8)]
                    self.assertEqual(codes[:4], [200] * 4, visitor)
                    self.assertIn(429, codes, visitor)
                self.assertEqual(ask("/", "X-Forwarded-For: 203.0.113.99, 203.0.113.5, 10.1.2.3"), 429)
                self.assertEqual(ask("/", "X-Forwarded-For: 203.0.113.98", "X-Forwarded-For: 203.0.113.5"), 429)
                self.assertEqual(ask("/", "X-Forwarded-For: 2001:db8:1:2:ffff::1"), 429)     # the same IPv6 network
                self.assertEqual(ask("/", "X-Forwarded-For: 198.51.100.1"), 200)

    def test_a_header_from_anyone_else_changes_nothing(self):
        for mode, command in self.modes.items():
            with self.subTest(mode):
                _, ask = self.serve(command, PLAIN_RATE_LIMIT="1")
                codes = [ask("/", f"X-Forwarded-For: 203.0.113.{n}") for n in range(10)]
                self.assertIn(429, codes)

    def test_no_limit(self):
        for mode, command in self.modes.items():
            with self.subTest(mode):
                _, ask = self.serve(command, PLAIN_RATE_LIMIT="0")
                self.assertEqual({ask() for _ in range(200)}, {200})

    def test_metrics_stay_closed_to_forwarded_requests(self):
        for mode, command in self.modes.items():
            with self.subTest(mode):
                _, ask = self.serve(command)
                self.assertEqual(ask("/metrics"), 200)
                self.assertEqual(ask("/metrics", "X-Forwarded-For: 203.0.113.5"), 404)
                self.assertEqual(ask("/metrics", "X-Real-IP: 203.0.113.5"), 404)

    def test_wrong_settings_stop_the_site(self):
        for mode, command in self.modes.items():
            with self.subTest(mode):
                for name, value in (("PLAIN_RATE_LIMIT", "fast"), ("PLAIN_TRUSTED_PROXIES", "nginx"), ("PLAIN_TRUSTED_PROXIES", "10.0.0.0/40")):
                    process, _ = self.serve(command, **{name: value})
                    out = process.communicate(timeout=10)[0]
                    self.assertNotEqual(process.returncode, 0)
                    self.assertIn(name + " must", out)


if __name__ == "__main__":
    unittest.main()
