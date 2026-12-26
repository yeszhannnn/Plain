"""Two-step sign-in (runtime/account_two_step.eng): the codes an app on the phone shows (TOTP, RFC 6238: HMAC-SHA1, 30
seconds, 6 digits) and recovery codes, kept only as digests. The same as runtime/two_step.h."""
import base64
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import quote


def code_at(secret, counter):
    digest = hmac.new(base64.b32decode(secret), counter.to_bytes(8, "big"), hashlib.sha1).digest()
    at = digest[19] & 15
    return (int.from_bytes(digest[at:at + 4], "big") & 0x7FFFFFFF) % 1000000


def run(name, value, app):
    if name == "step_secret":
        return base64.b32encode(secrets.token_bytes(20)).decode()
    if name == "step_time":             # the secret, what was typed, the last code used
        secret, typed, used = value
        typed = typed.replace(" ", "")
        if not re.fullmatch(r"[A-Z2-7]{32}", secret) or not re.fullmatch(r"[0-9]{6}", typed, re.ASCII):
            return ""
        now = int(time.time()) // 30
        return next((str(t) for t in range(now - 1, now + 2) if t > int(used or 0) and code_at(secret, t) == int(typed)), "")
    if name == "step_digest":
        code = re.sub(r"[ -]", "", value)
        code = re.sub(r"[A-F]", lambda m: m[0].lower(), code)
        return hmac.new(b"Plain recovery codes v1", code.encode(), hashlib.sha256).hexdigest() if re.fullmatch(r"[0-9a-f]{10}", code) else ""
    email, secret = value          # step_link: what the QR code tells the app for codes
    return f"otpauth://totp/{quote(app, safe='')}:{quote(email, safe='')}?secret={secret}&issuer={quote(app, safe='')}"
