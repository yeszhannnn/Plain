"""HTTPS under load: the collector's signals cut TLS calls short, and no visitor may lose a connection to that."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))

SITE = """the site uses HTTPS with the certificate "cert.pem" and the key "key.pem".
when someone opens "/"
  set their words to an empty list.
  for every n from 1 to 400, add ("word" and then n) to their words.
  reply their words joined with " ".
that's all.
"""


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("openssl") and shutil.which("clang"), "needs Linux, OpenSSL and clang")
class HttpsLoad(unittest.TestCase):
    def test_no_connection_is_lost(self):
        compiler = [str(RUST)] if RUST.is_file() else [sys.executable, str(ROOT / "engc.py")]
        with tempfile.TemporaryDirectory() as folder:
            run = lambda *a: subprocess.run(a, cwd=folder, check=True, capture_output=True, timeout=120)
            (Path(folder) / "site.eng").write_text(SITE, encoding="utf-8")
            run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=127.0.0.1",
                "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", "key.pem", "-out", "cert.pem")
            run(*compiler, "build", "site.eng", "-o", "site")
            env = dict(os.environ, PORT="0", PLAIN_RATE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1")
            with open(Path(folder) / "log", "w+", encoding="utf-8") as log:
                site = subprocess.Popen([Path(folder) / "site"], cwd=folder, env=env, stdout=log, stderr=log)
                try:
                    for _ in range(200):
                        found = re.search(r"running at https://localhost:(\d+)", (Path(folder) / "log").read_text(encoding="utf-8"))
                        if found:
                            break
                        time.sleep(0.05)
                    trusted = ssl.create_default_context(cafile=str(Path(folder) / "cert.pem"))
                    until = time.monotonic() + 6

                    def visit(_):
                        count = 0
                        while time.monotonic() < until:
                            wire = http.client.HTTPSConnection("127.0.0.1", int(found[1]), timeout=20, context=trusted)
                            wire.request("GET", "/")
                            answer = wire.getresponse()
                            self.assertEqual((answer.status, answer.read()[-8:]), (200, b"word 400"))
                            wire.close()
                            count += 1
                        return count
                    with ThreadPoolExecutor(8) as pool:
                        self.assertGreater(sum(pool.map(visit, range(8))), 100)
                finally:
                    site.terminate()
                    site.wait(timeout=20)


if __name__ == "__main__":
    unittest.main()
