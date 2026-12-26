"""Signing in with Google, GitHub or another OpenID Connect provider: the authorization code flow with PKCE.

The runtime (runtime/sign_in.h) does the same in a built program. The rules around it, with the accounts, are Plain
sentences in runtime/account_providers.eng. The ID token comes straight from the provider over HTTPS, so the connection
vouches for it (OpenID Connect Core, 3.1.3.7) and its claims are checked here."""
import base64
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# The providers with a name of their own: where their OpenID configuration is (GitHub has its own protocol).
KNOWN = {"google": "https://accounts.google.com", "gitlab": "https://gitlab.com", "github": "https://github.com"}
LIMIT = 256 * 1024


class Refused(Exception):
    """The sign-in can't go on; the reason goes to the program's log, never to the visitor."""


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def safe_address(url):
    """HTTPS, or a server on this computer while developing."""
    return isinstance(url, str) and re.fullmatch(
        r"(https://[A-Za-z0-9.-]+(:[0-9]{1,5})?|http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?)(/[!-~]*)?", url) is not None


def setting(name, what):
    key = slug(name).upper().replace("-", "_") + "_" + what
    value = os.environ.get(key, "")
    if not re.fullmatch(r"[!-~]{1,2048}", value):
        raise Refused(f"set {key} in the environment")
    return value


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def ask(url, form=None, headers=None):
    if not safe_address(url):
        raise Refused("the provider gave an address without HTTPS")
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    request = urllib.request.Request(url, data, {"Accept": "application/json", "User-Agent": "Plain", **(headers or {})})
    try:
        with urllib.request.build_opener(NoRedirects).open(request, timeout=10) as reply:
            body = reply.read(LIMIT + 1)
            if reply.status != 200 or len(body) > LIMIT:
                raise Refused("the provider's answer is not right")
    except urllib.error.HTTPError as err:
        err.close()
        raise Refused(f"the provider answered with status {err.code}") from None
    except OSError:
        raise Refused("the provider can't be reached") from None
    try:
        return json.loads(body)
    except ValueError:
        raise Refused("the provider's answer is not JSON") from None


def text_of(value, key):
    found = value.get(key) if isinstance(value, dict) else None
    if not isinstance(found, str) or not found:
        raise Refused(f'the provider\'s answer has no "{key}"')
    return found


def is_github(name):
    return slug(name) == "github"


def configuration(issuer):
    found = ask(issuer.rstrip("/") + "/.well-known/openid-configuration")
    if text_of(found, "issuer") != issuer:
        raise Refused("the provider's configuration is for another issuer")
    return found


def address(name, issuer, back, state, nonce, verifier):
    """Where the visitor's browser goes to sign in."""
    client = setting(name, "CLIENT_ID")
    setting(name, "CLIENT_SECRET")
    if is_github(name):
        where, scope = issuer.rstrip("/") + "/login/oauth/authorize", "read:user user:email"
    else:
        where, scope = text_of(configuration(issuer), "authorization_endpoint"), "openid email"
    if not safe_address(where):
        raise Refused("the provider gave an address without HTTPS")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = [("response_type", "code"), ("client_id", client), ("redirect_uri", back), ("scope", scope), ("state", state)]
    if not is_github(name):
        query.append(("nonce", nonce))
    query += [("code_challenge", challenge), ("code_challenge_method", "S256")]
    return where + ("&" if "?" in where else "?") + urllib.parse.urlencode(query, quote_via=urllib.parse.quote, safe="")


def claims_of(token):
    parts = token.split(".")
    if len(parts) != 3:
        raise Refused("the ID token is not right")
    try:
        found = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        raise Refused("the ID token is not right") from None
    if not isinstance(found, dict):
        raise Refused("the ID token is not right")
    return found


def confirmed(claims):
    email = claims.get("email")
    return email if isinstance(email, str) and claims.get("email_verified") in (True, "true") else ""


def person(name, issuer, back, code, nonce, verifier):
    """Who signed in: " provider:their id at the provider " and their confirmed email ("" without one)."""
    client, secret = setting(name, "CLIENT_ID"), setting(name, "CLIENT_SECRET")
    if not re.fullmatch(r"[!-~]{1,2048}", code):
        raise Refused("the provider sent no usable code")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": back, "code_verifier": verifier}
    if is_github(name):
        base = issuer.rstrip("/")
        api = "https://api.github.com" if base == "https://github.com" else base + "/api/v3"
        reply = ask(base + "/login/oauth/access_token", {**form, "client_id": client, "client_secret": secret})
        access = {"Authorization": "Bearer " + text_of(reply, "access_token")}
        number = ask(api + "/user", headers=access)
        number = number.get("id") if isinstance(number, dict) else None
        if type(number) is not int or number <= 0:
            raise Refused('the provider\'s answer has no "id"')
        emails = ask(api + "/user/emails", headers=access)
        email = next((e["email"] for e in emails if isinstance(e, dict) and e.get("primary") is True and
                      e.get("verified") is True and isinstance(e.get("email"), str)), "") if isinstance(emails, list) else ""
        subject = str(number)
    else:
        found = configuration(issuer)
        ways = found.get("token_endpoint_auth_methods_supported")
        headers = {}
        if isinstance(ways, list) and "client_secret_post" in ways:
            form.update(client_id=client, client_secret=secret)
        else:
            pair = urllib.parse.quote(client, safe="") + ":" + urllib.parse.quote(secret, safe="")
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        reply = ask(text_of(found, "token_endpoint"), form, headers)
        claims = claims_of(text_of(reply, "id_token"))
        audience = claims.get("aud")
        several = isinstance(audience, list)
        ends = claims.get("exp")
        if (text_of(claims, "iss") != issuer or client not in (audience if several else [audience])
                or (several and len(audience) > 1 and claims.get("azp") != client)
                or type(ends) not in (int, float) or ends < time.time() - 60 or text_of(claims, "nonce") != nonce):
            raise Refused("the ID token is for something else")
        subject, email = text_of(claims, "sub"), confirmed(claims)
        if not email and isinstance(found.get("userinfo_endpoint"), str):
            more = ask(found["userinfo_endpoint"], headers={"Authorization": "Bearer " + text_of(reply, "access_token")})
            if text_of(more, "sub") != subject:
                raise Refused("the provider's answer is about someone else")
            email = confirmed(more)
    if len(subject) > 255:
        raise Refused("the ID at the provider is too long")
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 254:
        email = ""
    return f" {slug(name)}:{urllib.parse.quote(subject, safe='')} \n{email}"


def run(which, values):
    """The two built-in steps, "" when the sign-in can't go on."""
    try:
        return (address if which == "signin_address" else person)(*values)
    except Refused as why:
        print(f"Signing in with {values[0]} stopped: {why}.", file=sys.stderr, flush=True)
        return ""
