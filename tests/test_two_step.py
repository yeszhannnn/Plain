"""the app has accounts with two-step sign-in: after the password (or a provider) comes a code from the phone, used once."""
import base64
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_sign_in as site_of  # noqa: E402
from plainc.two_step import code_at  # noqa: E402

APP, REFERENCE, RUST, Visitor = site_of.APP, site_of.REFERENCE, site_of.RUST, site_of.Visitor


class TwoStep(unittest.TestCase):
    start, ways, providers = site_of.SignIn.start, site_of.SignIn.ways, site_of.SignIn.providers

    def test_codes_of_the_standard(self):           # RFC 6238, appendix B
        secret = base64.b32encode(b"12345678901234567890").decode()
        for at, code in ((59, 287082), (1111111109, 81804), (1111111111, 50471), (1234567890, 5924), (20000000000, 353130)):
            self.assertEqual(code_at(secret, at // 30), code)

    def test_people_sign_in(self):
        for way in self.ways():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                self.people(folder, way)

    def people(self, folder, way):
        acme, hub = self.providers()
        source = APP.format(only="", acme=acme.url, hub=hub.url, where=', in the database "team.db"')
        ordinary = source.split(", signing in", 1)[0] + ' in the database "team.db"' + source.split('in the database "team.db"', 1)[1]
        site, proc, log = self.start(folder, way, ordinary)
        for who in ("boss", "bob"):                     # accounts from before the app had a second step
            Visitor(site).tap("/sign-up", "create-account", newemail=who + "@example.com", newpassword=who + " long enough")
        proc.terminate()
        proc.wait(timeout=20)
        log.unlink()
        site, proc, _ = self.start(folder, way, source.replace("has accounts with", "has accounts with two-step sign-in with"))

        boss = Visitor(site)
        password = {"login": "boss@example.com", "password": "boss long enough"}
        self.assertEqual(boss.open("/two-step-sign-in")[0], "/sign-in")
        boss.tap("/sign-in", "sign-in", **password)
        self.assertIn("You are boss@example.com as admin", boss.open("/private")[1])
        _, page = boss.open("/two-step-sign-in")
        key = re.search(r"type this key into the app: ([A-Z2-7]{32})", page)[1]
        self.assertRegex(page, r'data-qr="otpauth://totp/[^":]+:boss%40example\.com\?secret=' + key + r'&amp;issuer=[^"&]+"')
        turn = "turn-on-two-step-sign-in"
        self.assertIn("doesn&#39;t match this key", boss.tap("/two-step-sign-in", turn, stepcode="000 0a0")[1].replace("&#x27;", "&#39;"))
        self.assertIn(key, boss.open("/two-step-sign-in")[1])
        if time.time() % 30 > 24:
            time.sleep(7)                               # the codes below belong to this half minute and the next
        now = int(time.time()) // 30
        first, second = (f"{code_at(key, t):06d}" for t in (now, now + 1))
        _, page = boss.tap("/two-step-sign-in", turn, stepcode=first[:3] + " " + first[3:])
        codes = re.findall(r">([0-9a-f]{10})<", page)
        self.assertEqual(len(set(codes)), 8, page)
        self.assertNotIn(codes[0], boss.tap("/two-step-sign-in", "i-kept-the-codes")[1])
        db = sqlite3.connect(Path(folder) / "team.db")
        kept = db.execute("select * from accounts where email = 'boss@example.com'").fetchone()
        db.close()
        self.assertFalse([c for c in codes if c in str(kept)])

        phone = Visitor(site)
        where, page = phone.tap("/sign-in", "sign-in", **password)
        self.assertEqual(where, "/enter-code")
        self.assertEqual(phone.open("/private")[0], "/sign-in")
        self.assertIn("The code is wrong", phone.tap("/enter-code", "check-the-code", stepcode=first)[1])       # it was used
        self.assertEqual(phone.open("/private")[0], "/sign-in")
        phone.tap("/enter-code", "check-the-code", stepcode=second)
        self.assertIn("You are boss@example.com as admin", phone.open("/private")[1])
        thief = Visitor(site)
        thief.tap("/sign-in", "sign-in", **password)
        self.assertIn("The code is wrong", thief.tap("/enter-code", "check-the-code", stepcode=second)[1])
        self.assertIn("password is wrong", thief.tap("/sign-in", "sign-in", login=password["login"], password="not the password")[1])
        self.assertIn("The code is wrong", thief.tap("/enter-code", "check-the-code", stepcode=codes[1])[1])     # no password, no code
        self.assertEqual(thief.open("/private")[0], "/sign-in")

        # A recovery code signs in once.
        for good in (True, False):
            lost = Visitor(site)
            lost.tap("/sign-in", "sign-in", **password)
            lost.tap("/enter-code", "check-the-code", stepcode=codes[0][:5].upper() + "-" + codes[0][5:])
            self.assertEqual(lost.open("/private")[0], "/private" if good else "/sign-in")

        # Five wrong codes and the right one is refused too, though the password is right each time.
        for _ in range(6):
            thief.tap("/sign-in", "sign-in", **password)
            _, page = thief.tap("/enter-code", "check-the-code", stepcode="000000")
        self.assertIn("Too many codes were tried", page)
        thief.tap("/enter-code", "check-the-code", stepcode=codes[2])
        self.assertEqual(thief.open("/private")[0], "/sign-in")

        # Coming in through a provider asks for the code as well; turning it off needs a code.
        bob = Visitor(site)
        bob.tap("/sign-in", "sign-in", login="bob@example.com", password="bob long enough")
        hub.person = {"number": 7, "email": "bob@example.com", "sure": True}
        bob.open("/sign-in/github")
        key = re.search(r"type this key into the app: ([A-Z2-7]{32})", bob.open("/two-step-sign-in")[1])[1]
        _, page = bob.tap("/two-step-sign-in", turn, stepcode=f"{code_at(key, int(time.time()) // 30):06d}")
        codes = re.findall(r">([0-9a-f]{10})<", page)
        bob.tap("/two-step-sign-in", "i-kept-the-codes")
        again = Visitor(site)
        self.assertEqual(again.open("/sign-in/github")[0], "/enter-code")
        self.assertEqual(again.open("/private")[0], "/sign-in")
        again.tap("/enter-code", "check-the-code", stepcode=codes[0])
        self.assertIn("You are bob@example.com as member", again.open("/private")[1])
        off = "turn-off-two-step-sign-in"
        self.assertIn("The code is wrong", again.tap("/two-step-sign-in", off, stepcode="111111")[1])
        self.assertIn("Two-step sign-in is off.", again.tap("/two-step-sign-in", off, stepcode=codes[1])[1])
        self.assertEqual(Visitor(site).open("/sign-in/github")[0], "/home")
        proc.terminate()
        proc.wait(timeout=20)

    def test_sentences(self):
        app = '{}\non the "Home" screen\n  show a heading "Home".\n{}\nthat\'s all.\n'
        commands = [REFERENCE] + ([[str(RUST)]] if RUST.is_file() else [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.eng"
            for line, more, problem in (
                    ("the app has accounts with two-step sign-in.", "", ""),
                    ('the app has accounts with email links and two-step sign-in with the roles "admin" and "member".', "", ""),
                    ("the app has accounts with two-step sign-in and email links.", "", "Write it like: the app has accounts"),
                    ("the app has accounts with two-step sign-in.", '  set their stepemail to "ana@example.com".', "is set by signing in only")):
                path.write_text(app.format(line, more), encoding="utf-8")
                said = [subprocess.run([*c, "check", str(path)], capture_output=True, text=True, timeout=60) for c in commands]
                self.assertEqual(len({(s.returncode, s.stdout + s.stderr) for s in said}), 1, said)
                self.assertEqual(said[0].returncode, 1 if problem else 0, said)
                self.assertIn(problem, said[0].stdout + said[0].stderr)


if __name__ == "__main__":
    unittest.main()
