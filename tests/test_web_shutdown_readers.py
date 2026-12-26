"""Opt-in native Linux regression: SIGTERM drains admitted rules, not stalled input."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from bench.dispatch.measure import verified_port
from plainc.app_tests import Visitor, form_values, site_address

ROOT = Path(__file__).resolve().parents[1]
COMPILER = ([os.environ["PLAIN_SHUTDOWN_COMPILER"]] if os.environ.get("PLAIN_SHUTDOWN_COMPILER")
            else [sys.executable, str(ROOT / "engc.py")])


@contextmanager
def running(binary, volume):
    # Use the runtime's positive request cap for a child-owned IPv4 loopback
    # listener; the cap is never reached during this fixture.
    env = dict(os.environ, PORT="0", PLAIN_WEB_EXIT_AFTER="128", PLAIN_WEB_THREADS="2")
    with subprocess.Popen([binary], cwd=volume, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as child:
        ready, reader = site_address(child)
        try:
            port = verified_port(child, ready.get(timeout=6))
            yield child, port
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=4)
            reader.join(timeout=1)


def get(port, path):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
        conn.request("GET", path)
        with conn.getresponse() as response:
            return response.status, response.read().decode()


def held_readers(child, port, stack):
    """Prove these two partial inputs reached child-owned, accepted sockets."""
    header = stack.enter_context(socket.create_connection(("127.0.0.1", port), timeout=3))
    header.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\n")
    body = stack.enter_context(socket.create_connection(("127.0.0.1", port), timeout=3))
    body.sendall(b"POST /health HTTP/1.1\r\nHost: localhost\r\nContent-Length: 50\r\n\r\nx")
    wanted = {sock.getsockname()[1] for sock in [header, body]}
    proc = Path("/proc") / str(child.pid)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        inodes = set()
        for fd in (proc / "fd").iterdir():
            try:
                inodes.add(os.readlink(fd))
            except FileNotFoundError:
                pass
        accepted = set()
        for line in (proc / "net/tcp").read_text().splitlines():
            row = line.split()
            if len(row) > 9 and row[1] == f"0100007F:{port:04X}" and row[3] == "01" and f"socket:[{row[9]}]" in inodes:
                accepted.add(int(row[2].split(":")[1], 16))
        if wanted <= accepted:
            return header, body
        time.sleep(.01)
    raise AssertionError("The partial sockets were not accepted by the child.")


def shutdown(child, checkpoint=None):
    start = time.monotonic()
    child.terminate()
    if checkpoint:
        checkpoint()
    child.wait(timeout=4)
    return child.returncode, time.monotonic() - start


@unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("PLAIN_DOCKER_TEST_NATIVE") == "1",
                     "set PLAIN_DOCKER_TEST_NATIVE=1 with the Linux native toolchain")
class NativeShutdownReaders(unittest.TestCase):
    def build(self, source, binary, compiler=COMPILER):
        subprocess.run([*compiler, "build", str(source), "-o", str(binary)], cwd=ROOT,
                       check=True, capture_output=True, timeout=60)

    def assert_drained(self, child, elapsed):
        code, seconds = elapsed
        self.assertEqual(code, 0)
        self.assertLess(seconds, 4)
        self.assertIsNotNone(child.poll())
        print(f"native shutdown exit={code}, {seconds:.3f}s", flush=True)

    def test_dispatch_volume_survives_incomplete_header_and_body(self):
        with tempfile.TemporaryDirectory(prefix="plain-shutdown-") as tmp:
            root = Path(tmp)
            volume = root / "data"
            volume.mkdir()
            binary = root / "dispatch"
            self.build(ROOT / "examples/apps/dispatch.eng", binary)
            with running(binary, volume) as (child, port):
                self.assertEqual(get(port, "/health"), (200, "ok\n"))
                user = Visitor(port)
                user.open("/sign-up")
                fields = form_values(user.page)
                fields.update({"_back": "/sign-up", "f-newemail": "dispatcher@example.test",
                               "f-newpassword": "test-only-password"})
                user.open("/tap/create-account", fields)
                user.open("/delivery/DLV-1048")
                self.assertIn('formaction="/tap/assign-courier"', user.page)
                fields = form_values(user.page)
                fields.update({"_back": "/delivery/DLV-1048", "f-central": "Eli Novak"})
                user.open("/tap/assign-courier", fields)
                self.assertIn("Courier assigned", user.page)
                with ExitStack() as stack:
                    held_readers(child, port, stack)
                    self.assert_drained(child, shutdown(child))
            # Restart the same generated entrypoint with the same separate data
            # directory (not a Docker volume or container acceptance).
            with running(binary, volume) as (child, port):
                self.assertEqual(get(port, "/health"), (200, "ok\n"))
                user = Visitor(port)
                user.open("/sign-in")
                fields = form_values(user.page)
                fields.update({"_back": "/sign-in", "f-login": "dispatcher@example.test",
                               "f-password": "test-only-password"})
                user.open("/tap/sign-in", fields)
                user.open("/delivery/DLV-1048")
                self.assertIn("Eli Novak", user.page)
                with closing(sqlite3.connect((volume / "dispatch.db").as_uri()+"?mode=ro", uri=True)) as db:
                    self.assertEqual(db.execute("SELECT courier,status FROM deliveries WHERE reference='DLV-1048'").fetchone(),
                                     ("Eli Novak", "Assigned"))
                self.assert_drained(child, shutdown(child))

    def test_already_admitted_rule_drains_with_persistence(self):
        entered, finish = threading.Event(), threading.Event()

        class Slow(BaseHTTPRequestHandler):
            def do_GET(self):
                entered.set()
                if finish.wait(8):
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"ok")

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory(prefix="plain-shutdown-admitted-") as tmp:
                root = Path(tmp)
                volume = root / "data"
                volume.mkdir()
                source = root / "slow.eng"
                binary = root / "slow"
                source.write_text(
                    'set progress to "starting".\nremember everything in "state.json".\n'
                    'on the "Home" screen, say "Welcome".\n'
                    'when someone opens "/slow"\n'
                    f'  fetch "http://127.0.0.1:{server.server_port}/" into fetched.\n'
                    '  set progress to "finished".\n  reply fetched.\nthat\'s all.\n',
                    encoding="utf-8")
                self.build(source, binary)
                with running(binary, volume) as (child, port), ThreadPoolExecutor() as pool, ExitStack() as stack:
                    future = pool.submit(get, port, "/slow")
                    try:
                        self.assertTrue(entered.wait(5), "the complete request entered its rule")
                        held_readers(child, port, stack)
                        start = time.monotonic()
                        child.terminate()
                        time.sleep(.1)
                        self.assertIsNone(child.poll(), "an admitted rule is allowed to finish")
                        finish.set()
                        self.assertEqual(future.result(timeout=4), (200, "ok"))
                        child.wait(timeout=4)
                        self.assert_drained(child, (child.returncode, time.monotonic()-start))
                        self.assertEqual(json.loads((volume/"state.json").read_text())["globals"]["progress"], "finished")
                    finally:
                        finish.set()
        finally:
            finish.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=4)


if __name__ == "__main__":
    unittest.main()
