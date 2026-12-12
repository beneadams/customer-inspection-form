"""Web push notifications for the MMM Sales shop (standard Web Push: RFC 8030 / 8291 / 8292).

What it does
- Shoppers who tap "Turn on" in the shop (Home Screen app on iPhone) get a push subscription.
  The browser's push service (Apple, Google, Mozilla, Microsoft) gives us an endpoint URL and
  two public keys; we keep those in the catalog database and nothing else about the person.
- When a seller publishes an item for the first time, every subscribed device gets one alert.
  Each item alerts once, ever (push_sent table): edits, drafts, archiving and re-publishing
  never send again.
- A signed-in seller can link their own phone and send a "TEST:" alert to their linked
  devices only. There is no way to send a test to customers.

Safety rules
- The VAPID private key lives in a 0600 file on the server (VAPID_KEY_FILE), is made on first
  use, and is never returned by any route or logged. Only the public key is served.
- Subscription endpoints must be https on a known push service host (no ports, no user info),
  and redirects are never followed, so the server can't be pointed at anything else.
- No route lists subscriptions. Sellers see a count and their own linked devices only.
- Endpoints the push service reports as gone (404/410) are deleted at once.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import Blueprint, jsonify, request

import catalog

bp = Blueprint("push", __name__)

PUSH_HOSTS = ("web.push.apple.com", "fcm.googleapis.com", "updates.push.services.mozilla.com",
              "push.services.mozilla.com", "android.googleapis.com")
PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com", ".push.services.mozilla.com")
MAX_ENDPOINT = 1024
MAX_SUBSCRIPTIONS = 5000
SUB_PER_IP_HOUR = 30
TEST_EVERY = 10  # seconds between seller test sends
TYPE_TITLE = {"preorder": "New preorder", "regular": "New in the shop", "clearance": "Closet clearance",
              "news": "Magic Mouse Memories"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions(
  id TEXT PRIMARY KEY, endpoint_hash TEXT UNIQUE NOT NULL, endpoint TEXT NOT NULL,
  p256dh TEXT NOT NULL, auth TEXT NOT NULL, admin_id TEXT, device TEXT,
  created INTEGER NOT NULL, last_seen INTEGER NOT NULL, last_ok INTEGER, last_error TEXT,
  failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS push_sent(
  product_id TEXT PRIMARY KEY, sent_at INTEGER NOT NULL, devices INTEGER, accepted INTEGER);
"""


def cfg(name, default=None):
    return os.environ.get(name, default)


def now():
    return int(time.time())


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    if not isinstance(s, str) or not re.fullmatch(r"[A-Za-z0-9_\-]+=*", s or ""):
        raise ValueError("bad base64url")
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def db():
    c = catalog.cdb()
    c.executescript(SCHEMA)
    return c


# ---------------------------------------------------------------- VAPID key (server only)
_key_cache = {}


def key_file():
    return cfg("VAPID_KEY_FILE", "vapid_private.pem")


def private_key():
    path = key_file()
    if path in _key_cache:
        return _key_cache[path]
    if not os.path.exists(path):
        k = ec.generate_private_key(ec.SECP256R1())
        pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption())
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
        except FileExistsError:
            pass  # another worker made it first; use theirs
    with open(path, "rb") as f:
        k = serialization.load_pem_private_key(f.read(), None)
    _key_cache[path] = k
    return k


def public_key_b64():
    pub = private_key().public_key().public_bytes(serialization.Encoding.X962,
                                                  serialization.PublicFormat.UncompressedPoint)
    return b64u(pub)


def vapid_header(endpoint):
    u = urlsplit(endpoint)
    claims = {"aud": "%s://%s" % (u.scheme, u.hostname), "exp": now() + 12 * 3600,
              "sub": cfg("VAPID_SUBJECT", "https://mmmsales.pythonanywhere.com")}
    signing = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode()) + "." + \
        b64u(json.dumps(claims, separators=(",", ":")).encode())
    r, s = decode_dss_signature(private_key().sign(signing.encode(), ec.ECDSA(hashes.SHA256())))
    jwt = signing + "." + b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return "vapid t=%s, k=%s" % (jwt, public_key_b64())


# ---------------------------------------------------------------- payload encryption (RFC 8291, aes128gcm)
def _hmac(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(payload, ua_public, auth_secret, salt=None, as_private=None):
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public = as_private.public_key().public_bytes(serialization.Encoding.X962,
                                                     serialization.PublicFormat.UncompressedPoint)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    shared = as_private.exchange(ec.ECDH(), ua_key)
    prk_key = _hmac(auth_secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    salt = salt or secrets.token_bytes(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack("!IB", 4096, len(as_public)) + as_public + body


# ---------------------------------------------------------------- validation
def endpoint_ok(ep):
    if not isinstance(ep, str) or len(ep) > MAX_ENDPOINT or any(ch.isspace() for ch in ep):
        return False
    try:
        u = urlsplit(ep)
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme != "https" or u.username or u.password or port not in (None, 443) or not u.path or u.path == "/":
        return False
    return host in PUSH_HOSTS or any(host.endswith(s) and len(host) > len(s) for s in PUSH_SUFFIXES)


def clean_subscription(sub):
    """Return (endpoint, p256dh, auth) or raise ValueError."""
    if not isinstance(sub, dict):
        raise ValueError("missing subscription")
    ep, keys = sub.get("endpoint"), sub.get("keys")
    if not endpoint_ok(ep):
        raise ValueError("That isn't a push address this shop can use.")
    if not isinstance(keys, dict):
        raise ValueError("missing keys")
    p, a = unb64u(keys.get("p256dh")), unb64u(keys.get("auth"))
    if len(p) != 65 or p[0] != 4 or len(a) != 16:
        raise ValueError("bad keys")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p)  # raises if not on the curve
    return ep, b64u(p), b64u(a)


def device_label():
    ua = request.headers.get("User-Agent", "")
    for word, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac OS", "Mac"),
                        ("Windows", "Windows")):
        if word in ua:
            return label
    return "Device"


def save_subscription(sub, admin_id=None):
    ep, p, a = clean_subscription(sub)
    c = db()
    h = hashlib.sha256(ep.encode()).hexdigest()
    row = c.execute("SELECT id, admin_id FROM push_subscriptions WHERE endpoint_hash=?", (h,)).fetchone()
    if row:
        c.execute("UPDATE push_subscriptions SET p256dh=?, auth=?, last_seen=?, device=?, admin_id=COALESCE(?, admin_id) "
                  "WHERE id=?", (p, a, now(), device_label(), admin_id, row["id"]))
        return row["id"], False
    if c.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] >= MAX_SUBSCRIPTIONS:
        raise OverflowError("full")
    sid = "sub_" + secrets.token_hex(8)
    c.execute("INSERT INTO push_subscriptions(id,endpoint_hash,endpoint,p256dh,auth,admin_id,device,created,last_seen) "
              "VALUES(?,?,?,?,?,?,?,?,?)", (sid, h, ep, p, a, admin_id, device_label(), now(), now()))
    return sid, True


# ---------------------------------------------------------------- sending
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)  # still uses https_proxy from the environment


def _http_send(endpoint, headers, body):
    req = urllib.request.Request(endpoint, data=body, method="POST", headers=headers)
    try:
        with _opener.open(req, timeout=10) as r:
            return r.status, r.read(300).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            txt = e.read(300).decode("utf-8", "replace")
        except Exception:
            txt = ""
        return e.code, txt
    except Exception as e:  # network trouble: keep the subscription, report it
        return 0, type(e).__name__


transport = _http_send  # tests replace this


def send_one(row, message, ttl=86400, urgency="normal", topic=None):
    """Encrypt and post one message. Returns a small result dict; deletes gone subscriptions."""
    body = encrypt(json.dumps(message, separators=(",", ":")).encode(), unb64u(row["p256dh"]), unb64u(row["auth"]))
    headers = {"TTL": str(int(ttl)), "Urgency": urgency, "Content-Encoding": "aes128gcm",
               "Content-Type": "application/octet-stream", "Authorization": vapid_header(row["endpoint"])}
    if topic:
        headers["Topic"] = topic
    status, text = transport(row["endpoint"], headers, body)
    c = db()
    host = urlsplit(row["endpoint"]).hostname
    if 200 <= status < 300:
        c.execute("UPDATE push_subscriptions SET last_ok=?, last_error=NULL, failures=0 WHERE id=?", (now(), row["id"]))
        return dict(device=row["id"], service=host, accepted=True, status=status)
    if status in (404, 410):
        c.execute("DELETE FROM push_subscriptions WHERE id=?", (row["id"],))
        return dict(device=row["id"], service=host, accepted=False, status=status, removed=True,
                    error="This phone's alert sign-up has expired, so it was removed.")
    reason = re.sub(r"[^\w .:,{}\"-]", "", text)[:160]
    c.execute("UPDATE push_subscriptions SET last_error=?, failures=failures+1 WHERE id=?",
              ("%d %s" % (status, reason), row["id"]))
    return dict(device=row["id"], service=host, accepted=False, status=status, error=reason or "no answer")


def product_message(p):
    title = TYPE_TITLE.get(p["type"], "Magic Mouse Memories") + ": " + p["title"]
    body = (p["description"] or "").strip().replace("\n", " ")
    if len(body) > 140:
        body = body[:137].rstrip() + "..."
    return {"title": title[:120], "body": body or "Tap to see it in the shop.", "tag": p["id"], "url": "./#shop",
            "id": p["id"]}


def on_published(product_row):
    """Called after an item becomes published. Sends once per item, ever."""
    if not private_key_ready():
        return None
    c = db()
    cur = c.execute("INSERT OR IGNORE INTO push_sent(product_id,sent_at) VALUES(?,?)", (product_row["id"], now()))
    if cur.rowcount != 1:
        return None  # already alerted for this item
    rows = c.execute("SELECT * FROM push_subscriptions WHERE last_seen>? ORDER BY last_seen DESC",
                     (now() - 180 * 86400,)).fetchall()
    msg = product_message(product_row)
    results = [send_one(r, msg) for r in rows]
    ok = sum(1 for r in results if r["accepted"])
    c.execute("UPDATE push_sent SET devices=?, accepted=? WHERE product_id=?", (len(rows), ok, product_row["id"]))
    c.execute("DELETE FROM push_subscriptions WHERE last_seen<=?", (now() - 180 * 86400,))
    return dict(devices=len(rows), accepted=ok)


def private_key_ready():
    try:
        private_key()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- public routes (shop)
def _same_origin_or_403():
    o = request.headers.get("Origin")
    if o is not None and o != request.host_url.rstrip("/"):
        return catalog.err("Not allowed", 403)
    return None


@bp.get("/api/push/key")
def push_key():
    resp = jsonify(publicKey=public_key_b64())
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/api/push/subscribe")
def push_subscribe():
    e = _same_origin_or_403()
    if e:
        return e
    b = catalog.json_body()
    if b is None:
        return catalog.err("Bad request")
    k = "push-sub:" + catalog.client_ip()
    if catalog.cdb().execute("SELECT COUNT(*) FROM failures WHERE k=? AND at>?", (k, now() - 3600)).fetchone()[0] >= SUB_PER_IP_HOUR:
        return catalog.err("Too many tries. Wait a bit and try again.", 429)
    catalog.cdb().execute("INSERT INTO failures(k,at) VALUES(?,?)", (k, now()))
    try:
        _sid, created = save_subscription(b.get("subscription"))
    except OverflowError:
        return catalog.err("Alerts are full right now.", 503)
    except ValueError as x:
        return catalog.err(str(x) if "push address" in str(x) else "That alert sign-up isn't valid.")
    return jsonify(ok=True, created=created)


@bp.post("/api/push/unsubscribe")
def push_unsubscribe():
    e = _same_origin_or_403()
    if e:
        return e
    b = catalog.json_body() or {}
    ep = b.get("endpoint")
    if isinstance(ep, str) and len(ep) <= MAX_ENDPOINT:
        db().execute("DELETE FROM push_subscriptions WHERE endpoint_hash=?", (hashlib.sha256(ep.encode()).hexdigest(),))
    return jsonify(ok=True)


# ---------------------------------------------------------------- seller routes
def _mine(admin_id):
    rows = db().execute("SELECT id, device, created, last_ok, last_error FROM push_subscriptions WHERE admin_id=? "
                        "ORDER BY last_seen DESC", (admin_id,)).fetchall()
    return [dict(id=r["id"], device=r["device"], linked=r["created"], lastAccepted=r["last_ok"],
                 lastError=r["last_error"]) for r in rows]


@bp.get("/api/admin/push/status")
def admin_push_status():
    s, e = catalog.require()
    if e:
        return e
    total = db().execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0]
    return jsonify(ready=private_key_ready(), subscribers=total, myDevices=_mine(s["admin_id"]))


@bp.post("/api/admin/push/link")
def admin_push_link():
    """Link the phone the seller is using now, so test alerts go to it (and only to it)."""
    s, e = catalog.require()
    if e:
        return e
    b = catalog.json_body()
    if b is None:
        return catalog.err("Bad request")
    try:
        sid, _ = save_subscription(b.get("subscription"), admin_id=s["admin_id"])
    except OverflowError:
        return catalog.err("Alerts are full right now.", 503)
    except ValueError as x:
        return catalog.err(str(x) if "push address" in str(x) else "That alert sign-up isn't valid.")
    catalog.audit(s["admin_id"], "push_device_linked", sid)
    return jsonify(ok=True, device=sid, myDevices=_mine(s["admin_id"]))


@bp.post("/api/admin/push/unlink/<sid>")
def admin_push_unlink(sid):
    s, e = catalog.require()
    if e:
        return e
    db().execute("UPDATE push_subscriptions SET admin_id=NULL WHERE id=? AND admin_id=?", (sid, s["admin_id"]))
    return jsonify(ok=True, myDevices=_mine(s["admin_id"]))


@bp.post("/api/admin/push/test")
def admin_push_test():
    """Send a clearly labelled TEST alert to the signed-in seller's own linked devices. Never to customers."""
    s, e = catalog.require()
    if e:
        return e
    c = db()
    rows = c.execute("SELECT * FROM push_subscriptions WHERE admin_id=?", (s["admin_id"],)).fetchall()
    if not rows:
        return catalog.err("No phone is linked yet. Tap \"Link this phone\" on the phone first.", 409, code="NO_DEVICE")
    k = "push-test:" + s["admin_id"]
    if c.execute("SELECT COUNT(*) FROM failures WHERE k=? AND at>?", (k, now() - TEST_EVERY)).fetchone()[0]:
        return catalog.err("Give it a few seconds before sending another test.", 429)
    c.execute("INSERT INTO failures(k,at) VALUES(?,?)", (k, now()))
    msg = {"title": "TEST: New preorder", "body": "This is only a test from your MMM Sales admin. Customers didn't get it.",
           "tag": "mmm-test", "url": "./#shop", "test": True}
    results = [send_one(r, msg, ttl=600, urgency="high") for r in rows]
    catalog.audit(s["admin_id"], "push_test", "%d/%d" % (sum(r["accepted"] for r in results), len(results)))
    return jsonify(results=results, accepted=sum(r["accepted"] for r in results), myDevices=_mine(s["admin_id"]))


def init_app(app):
    app.register_blueprint(bp)
    catalog.PUBLISH_HOOKS.append(on_published)
