"""Accounts that sign in with a provider: two loopback providers (OpenID Connect and GitHub's own protocol), the app
in the reference interpreter and built by each compiler."""
import base64
from email import message_from_bytes, policy
import hashlib
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
import urllib.error
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
RUST = Path(os.environ.get("PLAIN_TRANSPORT_BIN", ROOT / "compiler-rs/target/release/plain"))
REFERENCE = [sys.executable, str(ROOT / "engc.py")]
CLIENT, SECRET = "client-1", "secret+/1"

APP = """the app is called "Team".
the app has accounts with the roles "admin" and "member", signing in {only}with "Acme" at "{acme}" and "GitHub" at "{hub}"{where}.
only someone signed in can open the "Private" screen.

on the "Home" screen
  say "Welcome".
  show a link "Private" to the "Private" screen.
that's all.

on the "Private" screen
  say "You are" and then their email and then "as" and then their role.
that's all.
"""


def token(claims):
    part = lambda v: base64.urlsafe_b64encode(json.dumps(v).encode()).decode().rstrip("=")
    return part({"alg": "RS256"}) + "." + part(claims) + "." + base64.urlsafe_b64encode(b"signed").decode().rstrip("=")


class Provider(BaseHTTPRequestHandler):
    """Both protocols. server.person is who signs in; server.break_ changes one thing in the answers."""
    def log_message(self, *args):
        pass

    def answer(self, value, status=200):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        site, at, who = self.server, urlsplit(self.path), self.server.person
        query = dict(parse_qsl(at.query))
        if at.path == "/.well-known/openid-configuration":
            self.answer({"issuer": site.url + ("/other" if site.break_ == "issuer" else ""),
                         "authorization_endpoint": site.url + "/authorize", "token_endpoint": site.url + "/token",
                         "userinfo_endpoint": site.url + "/userinfo",
                         "token_endpoint_auth_methods_supported": ["client_secret_post"] if site.post else ["client_secret_basic"]})
        elif at.path in ("/authorize", "/login/oauth/authorize"):
            code = f"code-{len(site.codes)}"
            site.codes[code] = query
            back = {"error": "access_denied"} if site.break_ == "denied" else {"code": code}
            self.send_response(302)
            self.send_header("Location", query["redirect_uri"] + "?" + urlencode({**back, "state": query["state"]}))
            self.end_headers()
        elif self.headers.get("Authorization") != "Bearer access-1" or self.headers.get("User-Agent") != "Plain":
            self.answer({"error": "not allowed"}, 401)
        elif at.path == "/userinfo":
            self.answer({"sub": who["id"], "email": who["email"], "email_verified": who["sure"]})
        elif at.path == "/api/v3/user":
            self.answer({"id": who["number"], "login": "someone"})
        elif at.path == "/api/v3/user/emails":
            self.answer([{"email": "old@example.com", "primary": False, "verified": True},
                         {"email": who["email"], "primary": True, "verified": who["sure"]}])
        else:
            self.answer({}, 404)

    def do_POST(self):
        site, who = self.server, self.server.person
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        asked = site.codes.pop(form.get("code"), None)
        basic = "Basic " + base64.b64encode(f"{CLIENT}:secret%2B%2F1".encode()).decode()
        known = (self.headers.get("Authorization") == basic if self.path == "/token" and not site.post
                 else (form.get("client_id"), form.get("client_secret")) == (CLIENT, SECRET))
        proof = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
        if (not known or not asked or asked["redirect_uri"] != form.get("redirect_uri") or asked["client_id"] != CLIENT
                or asked["code_challenge"] != proof or asked["code_challenge_method"] != "S256"
                or form["grant_type"] != "authorization_code" or site.break_ == "token"):
            return self.answer({"error": "invalid_grant"}, 400)
        if self.path == "/login/oauth/access_token":
            return self.answer({"access_token": "access-1", "token_type": "bearer"})
        claims = {"iss": site.url, "aud": CLIENT, "sub": who["id"], "nonce": asked["nonce"], "exp": int(time.time()) + 300}
        if who.get("in token"):
            claims.update(email=who["email"], email_verified=who["sure"])
        claims.update({"nonce": {"nonce": "another"}, "audience": {"aud": "someone-else"}, "late": {"exp": 1000},
                       "party": {"aud": [CLIENT, "x"]}}.get(site.break_, {}))
        self.answer({"access_token": "access-1", "id_token": token(claims)})


class Visitor:
    def __init__(self, site):
        self.site = site
        self.jar = CookieJar()
        self.web = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def open(self, path, form=None):
        data = urlencode(form).encode() if form else None
        try:
            with self.web.open(self.site + path, data, timeout=20) as r:
                return r.geturl()[len(self.site):], r.read().decode()
        except urllib.error.HTTPError as err:
            with err:
                return err.geturl()[len(self.site):], err.read().decode()

    def tap(self, screen, label, **fields):
        _, page = self.open(screen)
        csrf = re.search(r'name="_csrf" value="([^"]+)"', page)[1]
        found = dict(re.findall(r'<input[^>]*name="(f-[^"]+)"', page) and [(n, "") for n in re.findall(r'name="(f-[^"]+)"', page)])
        found.update({"f-" + k: v for k, v in fields.items()})
        return self.open("/tap/" + label, {**found, "_csrf": csrf, "_back": screen})


class SignIn(unittest.TestCase):
    def providers(self):
        made = []
        for _ in range(2):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
            server.url, server.codes, server.break_, server.post = f"http://127.0.0.1:{server.server_port}", {}, "", False
            Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            made.append(server)
        return made

    def start(self, folder, compiler, source, **settings):
        path = Path(folder) / "team.eng"
        path.write_text(source, encoding="utf-8")
        env = dict(os.environ, PORT="0", PLAIN_RATE_LIMIT="0", PLAIN_NO_UPDATE_CHECK="1", NO_PROXY="*", no_proxy="*",
                   ACME_CLIENT_ID=CLIENT, ACME_CLIENT_SECRET=SECRET, GITHUB_CLIENT_ID=CLIENT, GITHUB_CLIENT_SECRET=SECRET)
        env.update(settings)
        if compiler == "interpreter":
            command = [*REFERENCE, "run", str(path)]
        else:
            command = [str(Path(folder) / "team")]
            subprocess.run([*compiler, "build", str(path), "-o", command[0]], env=env, check=True, capture_output=True, timeout=120)
        log = open(Path(folder) / "log", "w+", encoding="utf-8")
        self.addCleanup(log.close)
        proc = subprocess.Popen(command, cwd=folder, env=env, stderr=log, stdout=log)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        for _ in range(200):
            found = re.search(r"running at (http://localhost:\d+)", (Path(folder) / "log").read_text(encoding="utf-8"))
            if found:
                return found[1], proc, Path(folder) / "log"
            self.assertIsNone(proc.poll(), (Path(folder) / "log").read_text(encoding="utf-8"))
            time.sleep(0.05)
        self.fail("the app did not start")

    def ways(self):
        yield "interpreter"
        if shutil.which("clang"):
            yield REFERENCE
        if RUST.is_file():
            yield [str(RUST)]

    def test_people_sign_in(self):
        for way in self.ways():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                self.people(folder, way)

    def people(self, folder, way):
        acme, hub = self.providers()
        site, proc, log = self.start(folder, way, APP.format(only="", acme=acme.url, hub=hub.url, where=""))
        ana, bob, eve = Visitor(site), Visitor(site), Visitor(site)

        # A screen for someone signed in: after the provider, back to it. The first account is the admin.
        self.assertEqual(ana.open("/private")[0], "/sign-in")
        acme.person = {"id": "a/1 é", "email": " Ana@Example.com", "sure": True}
        before = {c.value for c in ana.jar if c.name == "plain_id"}
        where, page = ana.open("/sign-in/acme")
        self.assertEqual(where, "/private")
        self.assertIn("You are ana@example.com as admin", page)
        self.assertNotEqual(before, {c.value for c in ana.jar if c.name == "plain_id"})

        # The last step alone, without a provider's answer, signs nobody in.
        self.assertEqual(eve.open("/sign-in/done")[0], "/sign-in")
        self.assertEqual(eve.open("/private")[0], "/sign-in")

        # Another person at the other provider is a member, and a second visit finds the same account.
        hub.person = {"number": 42, "email": "bob@example.com", "sure": True}
        self.assertEqual(bob.open("/sign-in/github")[0], "/home")
        self.assertIn("You are bob@example.com as member", bob.open("/private")[1])
        hub.person["email"] = "bob@new.example.com"        # their email there may change: the account is the same
        again = Visitor(site)
        again.open("/sign-in/github")
        self.assertIn("You are bob@example.com as member", again.open("/private")[1])

        # An email that has an account here already is not enough to get into it.
        hub.person = {"number": 66, "email": "ana@example.com", "sure": True}
        where, page = eve.open("/sign-in/github")
        self.assertEqual(where, "/sign-in")
        self.assertIn("There is already an account with the email of your account at GitHub", page)
        self.assertEqual(eve.open("/private")[0], "/sign-in")

        # The one who is signed in connects it, and then it works from anywhere, once for one account.
        where, page = ana.open("/sign-in/github")
        self.assertIn("Now you can also sign in with GitHub.", page)
        where, page = eve.open("/sign-in/github")
        self.assertIn("You are ana@example.com as admin", eve.open("/private")[1])
        self.assertIn("belongs to another account here", bob.open("/sign-in/github")[1])
        self.assertIn("You are bob@example.com as member", bob.open("/private")[1])

        # An account with a password is connected the same way; a provider's account has no password to guess.
        carl = Visitor(site)
        carl.tap("/sign-up", "create-account", newemail="carl@example.com", newpassword="long enough")
        self.assertIn("You are carl@example.com as member", carl.open("/private")[1])
        acme.person = {"id": "c3", "email": "carl@example.com", "sure": "true", "in token": True}
        acme.post = True
        self.assertIn("Now you can also sign in with Acme.", carl.open("/sign-in/acme")[1])
        other = Visitor(site)
        other.open("/sign-in/acme")
        self.assertIn("You are carl@example.com as member", other.open("/private")[1])
        guess = Visitor(site)
        self.assertIn("The email or the password is wrong.", guess.tap("/sign-in", "sign-in", login="bob@example.com", password=" ")[1])

        # What must not work: no confirmed email, a refusal, wrong answers, and an answer used twice or by someone else.
        nobody = Visitor(site)
        acme.person = {"id": "n1", "email": "no@example.com", "sure": False}
        self.assertIn("has no confirmed email address", nobody.open("/sign-in/acme")[1])
        acme.person = {"id": "n1", "email": "no@example.com", "sure": True}
        for wrong in ("denied", "token", "nonce", "audience", "party", "late", "issuer"):
            acme.break_ = wrong
            where, page = nobody.open("/sign-in/acme")
            self.assertEqual(where, "/sign-in", wrong)
            self.assertRegex(page, "was not finished|work right now", wrong)
            self.assertEqual(nobody.open("/private")[0], "/sign-in", wrong)
        acme.break_ = ""

        class Stop(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                self.last = newurl
                return super().redirect_request(req, fp, code, msg, headers, newurl) if "/back?" not in newurl else None
        stop = Stop()
        first = urllib.request.build_opener(stop, urllib.request.HTTPCookieProcessor(nobody.jar))
        with self.assertRaises(urllib.error.HTTPError) as got:
            first.open(site + "/sign-in/acme", timeout=20)
        got.exception.close()
        back = stop.last[len(site):]
        self.assertEqual(Visitor(site).open(back)[0], "/sign-in")                    # someone else's browser
        self.assertEqual(nobody.open(back.replace("state=", "state=x"))[0], "/sign-in")
        self.assertEqual(nobody.open(back)[0], "/private")
        self.assertIn("You are no@example.com as member", nobody.open("/private")[1])
        nobody.tap("/sign-in", "sign-out")
        self.assertEqual(nobody.open(back)[0], "/sign-in")                           # used already
        self.assertEqual(nobody.open("/sign-in/done")[0], "/sign-in")
        self.assertEqual(nobody.open("/private")[0], "/sign-in")

        text = log.read_text(encoding="utf-8")
        self.assertIn("Signing in with Acme stopped: the ID token is for something else.", text)
        for secret in (SECRET, "access-1", "code-"):
            self.assertNotIn(secret, text)

    def test_only_providers_with_stored_accounts(self):
        for way in self.ways():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                acme, hub = self.providers()
                source = APP.format(only="only ", acme=acme.url, hub=hub.url, where=', in the database "team.db"')
                acme.person = {"id": "one", "email": "ana@example.com", "sure": True}
                hub.person = {"number": 2, "email": "bob@example.com", "sure": True}
                site, proc, _ = self.start(folder, way, source)
                page = Visitor(site).open("/sign-in")[1]
                self.assertIn("Continue with Acme", page)
                self.assertNotIn("Password", page)
                self.assertNotIn("You are", Visitor(site).open("/sign-up")[1])
                Visitor(site).open("/sign-in/acme")
                proc.terminate()
                proc.wait(timeout=20)
                (Path(folder) / "log").unlink()
                site, proc, _ = self.start(folder, way, source)
                bob, ana = Visitor(site), Visitor(site)
                bob.open("/sign-in/github")
                self.assertIn("You are bob@example.com as member", bob.open("/private")[1])
                ana.open("/sign-in/acme")
                self.assertIn("You are ana@example.com as admin", ana.open("/private")[1])

    def test_with_email_links(self):
        for way in self.ways():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                self.email_links(folder, way)

    def email_links(self, folder, way):
        """An app that gets email links and providers later: its stored accounts stay, and their owners confirm them once."""
        acme, hub = self.providers()
        source = APP.format(only="", acme=acme.url, hub=hub.url, where=', in the database "team.db"')
        ordinary = source.split(", signing in", 1)[0] + ' in the database "team.db"' + source.split('in the database "team.db"', 1)[1]
        site, proc, log = self.start(folder, way, ordinary, SMTP_URL="")
        for who in ("boss", "bob", "eve"):
            Visitor(site).tap("/sign-up", "create-account", newemail=who + "@example.com", newpassword=who + " long enough")
        proc.terminate()
        proc.wait(timeout=20)
        log.unlink()
        source = source.replace("has accounts with", "has accounts with email links with")
        source += """on the "People" screen
  for every account in the accounts, show a card with the email of account and the role of account.
that's all.
"""
        site, proc, _ = self.start(folder, way, source, SMTP_URL="")
        outbox = Path(folder) / ".plain-outbox"

        def link():
            files = sorted(outbox.glob("*.eml")) if outbox.exists() else []
            self.assertEqual(len(files), 1)
            said = message_from_bytes(files[0].read_bytes(), policy=policy.default)
            files[0].unlink()
            found = re.search(re.escape(site) + r"(/receive-\S+)", said.get_content())
            return said["To"], found[1]

        # A new person can't become the admin of an app that has one, and the old password alone opens nothing yet.
        ana, boss, bob, eve = (Visitor(site) for _ in range(4))
        ana.tap("/sign-up", "create-account", newemail="ana@example.com")
        to, address = link()
        self.assertEqual(to, "ana@example.com")
        ana.open(address)
        ana.tap("/confirm-email", "confirm-address", confirmationpassword="ana long enough")
        ana.tap("/sign-in", "sign-in", login="ana@example.com", password="ana long enough")
        self.assertIn("You are ana@example.com as member", ana.open("/private")[1])

        where, page = boss.tap("/sign-in", "sign-in", login="boss@example.com", password="boss long enough")
        self.assertEqual(where, "/email-links")
        self.assertIn("Confirm your email first", page)
        self.assertIn('value="boss@example.com"', page)
        self.assertEqual(boss.open("/private")[0], "/sign-in")
        boss.tap("/email-links", "send-confirmation", linkemail="boss@example.com")
        boss.open(link()[1])
        boss.tap("/confirm-email", "confirm-address", confirmationpassword="another long one")
        boss.tap("/sign-in", "sign-in", login="boss@example.com", password="another long one")
        self.assertIn("You are boss@example.com as admin", boss.open("/private")[1])

        # A provider confirms an address too: its owner gets the account, and the password someone chose for it is gone.
        acme.person = {"id": "b", "email": "bob@example.com", "sure": True}
        self.assertEqual(bob.open("/sign-in/acme")[0], "/home")
        self.assertIn("You are bob@example.com as member", bob.open("/private")[1])
        self.assertIn("The email or the password is wrong.",
                      eve.tap("/sign-in", "sign-in", login="bob@example.com", password="bob long enough")[1])
        hub.person = {"number": 7, "email": "new@example.com", "sure": True}
        eve.open("/sign-in/github")
        self.assertIn("You are new@example.com as member", eve.open("/private")[1])

        # A confirmed address is not opened by a provider, only connected by the one who is signed in.
        hub.person = {"number": 8, "email": "boss@example.com", "sure": True}
        thief = Visitor(site)
        self.assertIn("There is already an account", thief.open("/sign-in/github")[1])
        self.assertEqual(thief.open("/private")[0], "/sign-in")
        self.assertIn("Now you can also sign in with GitHub.", boss.open("/sign-in/github")[1])

        # A provider's account gets a password by a reset link, which signs its other visits out; all of it is stored.
        other = Visitor(site)
        other.tap("/email-links", "send-reset", linkemail="bob@example.com")
        self.assertFalse(sorted(outbox.glob("*.eml"))[1:])
        other.open(link()[1])
        other.tap("/reset-password", "change-password", replacement="bob has one now")
        self.assertEqual(bob.open("/private")[0], "/sign-in")
        proc.terminate()
        proc.wait(timeout=20)
        (Path(folder) / "log").unlink()
        site, proc, _ = self.start(folder, way, source, SMTP_URL="")
        bob = Visitor(site)
        bob.tap("/sign-in", "sign-in", login="bob@example.com", password="bob has one now")
        self.assertIn("You are bob@example.com as member", bob.open("/private")[1])
        page = bob.open("/people")[1]
        for who, role in (("boss", "admin"), ("bob", "member"), ("eve", "member"), ("ana", "member"), ("new", "member")):
            self.assertRegex(page, rf"{who}@example\.com</b><small>{role}|{who}@example\.com.{{0,60}}{role}")

    def test_without_settings_the_visitor_hears_no_details(self):
        for way in self.ways():
            with self.subTest(way=way), tempfile.TemporaryDirectory() as folder:
                acme, hub = self.providers()
                site, _, log = self.start(folder, way, APP.format(only="", acme=acme.url, hub=hub.url, where=""), ACME_CLIENT_ID="")
                where, page = Visitor(site).open("/sign-in/acme")
                self.assertEqual(where, "/sign-in")
                self.assertRegex(page, "Signing in with Acme doesn(&#39;|&#x27;|')t work right now")
                self.assertNotIn("ACME_CLIENT_ID", page)
                self.assertIn("Signing in with Acme stopped: set ACME_CLIENT_ID in the environment.", log.read_text(encoding="utf-8"))

    def test_sentences(self):
        cases = {'signing in with "Foo"': 'Say where "Foo" signs people in',
                 'signing in with "Google" and "google"': '"google" is named twice.',
                 'signing in with "Foo" at "http://example.com"': "The address of a way to sign in is its issuer",
                 'signing in with "../x" at "https://example.com"': "has letters, digits and spaces",
                 "signing in": 'signing in with "Google" and "GitHub"'}
        app = 'the app is called "T".\nthe app has accounts, {}.\non the "Home" screen\n  say "x".\nthat\'s all.\n'
        compilers = [REFERENCE] + ([[str(RUST)]] if RUST.is_file() else [])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.eng"
            for compiler in compilers:
                for sentence, message in cases.items():
                    path.write_text(app.format(sentence), encoding="utf-8")
                    result = subprocess.run([*compiler, "check", path], capture_output=True, text=True, timeout=30)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(message, result.stderr + result.stdout, compiler)
            for sentence in ('signing in with "Google"', 'signing in only with "Google", "GitHub" and "GitLab"',
                             'signing in with "Acme Login" at "https://login.example.com/x", in the database "a.db"'):
                path.write_text(app.format(sentence), encoding="utf-8")
                both = [subprocess.run([*c, "ir", path], check=True, capture_output=True, timeout=30).stdout for c in compilers]
                self.assertEqual(both[0], both[-1])


if __name__ == "__main__":
    unittest.main()
