"""show a QR code of …: the same part of the page in both compilers, and app.js draws the code the standard describes."""
import hashlib
from itertools import product
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
# letters of the text: its size in squares, and the code (the Python package qrcode 8 draws the same with the same mask)
KNOWN = {10: (21, '2df0f0e9f3de8c80'), 40: (29, '7d185af853c25fae'), 120: (49, 'fa4be5f284aef3de'), 300: (69, '7744d36b76bd5455'), 900: (117, '387b28b47c2c4a66'), 2000: (169, 'dea55be2106a3d2b')}
DRAW = r"""
var source = require("fs").readFileSync(process.argv[1], "utf8");
var from = source.indexOf("  var qrRows = "), to = source.indexOf("  var drawQr = ");
eval(source.slice(from, to).replace("var qrRows", "globalThis.qrRows"));
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(function (n) { return qrRows("https://example.com/caf\u00e9/".repeat(100).slice(0, n)); })));
"""


class QrCode(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_drawn_as_the_standard_says(self):
        out = subprocess.run(["node", "-e", DRAW, "--", str(ROOT / "runtime/app.js"), json.dumps([*KNOWN, 2700])], check=True,
                             capture_output=True, text=True, timeout=60).stdout
        *drawn, too_long = json.loads(out)
        self.assertIsNone(too_long)
        self.assertEqual({n: (len(rows), hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]) for n, rows in zip(KNOWN, drawn)}, KNOWN)

    def test_sentences(self):
        commands = [[sys.executable, str(ROOT / "engc.py")]] + ([[str(RUST)]] if RUST.is_file() else [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.eng"
            for extra, (said, good) in product(("", " and a code"), (('show a QR code of "https://example.com" described as "The shop"', True),
                               ('show a QR code of the address of ticket described as "Ticket" and then the address of ticket', True),
                               ('show a QR code of "https://example.com"', False), ('show a QR code of described as "x"', False))):
                path.write_text(f'a ticket has an address{extra}.\nset ticket to a new ticket with address "T-1".\n'
                                f'on the "Home" screen\n  show a heading "Home".\n  {said}.\nthat\'s all.\n', encoding="utf-8")
                runs = [subprocess.run([*c, "ir", str(path)], capture_output=True, text=True, timeout=60) for c in commands]
                self.assertEqual(len({(r.returncode, r.stdout, r.stderr) for r in runs}), 1)
                self.assertEqual(runs[0].returncode == 0, good, runs[0].stderr)
                if not good:
                    self.assertIn("show a QR code of", runs[0].stderr)


if __name__ == "__main__":
    unittest.main()
