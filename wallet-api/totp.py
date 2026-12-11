"""Time-based one-time passwords (RFC 6238, SHA-1, 6 digits, 30 s), as used by
Google Authenticator, Microsoft Authenticator, 1Password, Authy and others."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

STEP = 30
DIGITS = 6


def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret):
    s = secret.upper().replace(" ", "")
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret, step):
    mac = hmac.new(_key(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    n = struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF
    return str(n % 10 ** DIGITS).zfill(DIGITS)


def current_step(t=None):
    return int((time.time() if t is None else t) // STEP)


def verify(secret, code, last_step=None, window=1, t=None):
    """Return the matched time step, or None. Allows +/- one step of clock drift and
    refuses any step at or before last_step, so a code can't be used twice."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    now = current_step(t)
    for step in range(now - window, now + window + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def uri(secret, account, issuer="MMM Sales"):
    label = urllib.parse.quote("%s:%s" % (issuer, account))
    return "otpauth://totp/%s?%s" % (label, urllib.parse.urlencode(
        {"secret": secret, "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": STEP}))
