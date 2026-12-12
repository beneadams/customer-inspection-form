"""MMM Sales product catalog and seller admin.

Public:  GET /api/catalog (published products only), GET /media/<file> (photos and
         the optional short video of published products).
Sellers: /api/admin/* - email + password, then a 6-digit authenticator code (TOTP).
         Two-factor is required by default (REQUIRE_2FA=yes). Accounts are created only
         from a one-time invite link minted on the server (manage_admin.py invite);
         there is no public sign-up.

Kept in its own database (CATALOG_DB), separate from the wallet ledger (WALLET_DB).
"""
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import date, datetime, timezone

from flask import Blueprint, current_app, g, jsonify, make_response, request, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

import totp

bp = Blueprint("catalog", __name__)

COOKIE = "mmm_admin"
TYPES = ("preorder", "regular", "clearance", "news")
STATUSES = ("draft", "published", "archived")
MAX_PHOTOS = 8
MAX_UPLOAD = 12 * 1024 * 1024
# One short video per item. Kept small on purpose: the free hosting plan has little disk space.
MAX_VIDEOS = 1
MAX_VIDEO_BYTES = 20 * 1024 * 1024
MAX_VIDEO_SECONDS = 60
VIDEO_TYPES = {"mp4": "video/mp4", "mov": "video/quicktime"}
PRE_MFA_TTL = 10 * 60
SESSION_TTL = 7 * 24 * 3600
IDLE_TTL = 3 * 24 * 3600
FAIL_WINDOW = 15 * 60
MAX_FAIL_ACCOUNT = 5
MAX_FAIL_IP = 30
MIN_PASSWORD = 10
# Called with the product row when an item is published for the first time (push.py sends alerts).
PUBLISH_HOOKS = []
DUMMY_HASH = generate_password_hash("not-a-real-password-" + secrets.token_hex(8))


def cfg(name, default=None):
    return os.environ.get(name, default)


def yes(name, default):
    return cfg(name, default).lower() in ("1", "yes", "true", "on")


def now():
    return int(time.time())


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def media_dir():
    d = cfg("MEDIA_DIR", "media")
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS admins(
  id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL COLLATE NOCASE, name TEXT NOT NULL,
  pw_hash TEXT NOT NULL, totp_secret TEXT, totp_pending TEXT, totp_last_step INTEGER,
  active INTEGER NOT NULL DEFAULT 1, created INTEGER NOT NULL, last_login INTEGER);
CREATE TABLE IF NOT EXISTS recovery_codes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id TEXT NOT NULL REFERENCES admins(id),
  code_hash TEXT NOT NULL, used_at INTEGER);
CREATE TABLE IF NOT EXISTS invites(
  token_hash TEXT PRIMARY KEY, note TEXT, created INTEGER NOT NULL, expires INTEGER NOT NULL,
  used_at INTEGER, used_by TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, admin_id TEXT NOT NULL REFERENCES admins(id), csrf TEXT NOT NULL,
  stage TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL, last_seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS failures(k TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS failures_k ON failures(k, at);
CREATE TABLE IF NOT EXISTS products(
  id TEXT PRIMARY KEY, type TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  price_cents INTEGER, price_note TEXT NOT NULL DEFAULT '', options TEXT NOT NULL DEFAULT '',
  qty INTEGER, closes TEXT, status TEXT NOT NULL, posted INTEGER,
  created INTEGER NOT NULL, updated INTEGER NOT NULL, created_by TEXT, updated_by TEXT);
CREATE TABLE IF NOT EXISTS images(
  id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id), file TEXT UNIQUE NOT NULL,
  width INTEGER, height INTEGER, sort INTEGER NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS videos(
  id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id), file TEXT UNIQUE NOT NULL,
  mime TEXT NOT NULL, bytes INTEGER NOT NULL, seconds REAL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id TEXT, action TEXT NOT NULL, ref TEXT, at INTEGER NOT NULL);
"""


def connect(path=None):
    c = sqlite3.connect(path or cfg("CATALOG_DB", "catalog.sqlite3"), isolation_level=None, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(SCHEMA)
    return c


def cdb():
    if "catdb" not in g:
        g.catdb = connect()
    return g.catdb


@bp.teardown_app_request
def _close(_e):
    d = g.pop("catdb", None)
    if d:
        d.close()


def run_publish_hooks(row):
    out = None
    for hook in PUBLISH_HOOKS:
        try:
            out = hook(row) or out
        except Exception as x:  # an alert problem must never stop a publish
            current_app.logger.warning("publish hook failed: %s", type(x).__name__)
    return out


def audit(admin_id, action, ref=None):
    cdb().execute("INSERT INTO audit(admin_id,action,ref,at) VALUES(?,?,?,?)", (admin_id, action, ref, now()))


# ---------------------------------------------------------------- invites (used by manage_admin.py)
def make_invite(conn, note="", hours=24):
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO invites(token_hash,note,created,expires) VALUES(?,?,?,?)",
                 (sha(token), note, now(), now() + int(hours * 3600)))
    return token


# ---------------------------------------------------------------- helpers
def err(msg, status=400, **extra):
    return jsonify(error=msg, **extra), status


def client_ip():
    if cfg("TRUST_PROXY") == "cloudflare" and request.headers.get("CF-Connecting-IP"):
        return request.headers["CF-Connecting-IP"][:64]
    return request.remote_addr or "?"


def failed_recently(k):
    return cdb().execute("SELECT COUNT(*) FROM failures WHERE k=? AND at>?", (k, now() - FAIL_WINDOW)).fetchone()[0]


def note_failure(*keys):
    for k in keys:
        cdb().execute("INSERT INTO failures(k,at) VALUES(?,?)", (k, now()))
    cdb().execute("DELETE FROM failures WHERE at<?", (now() - 24 * 3600,))


def same_origin():
    """Refuse state-changing requests sent from other sites."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True  # non-browser clients; cookies are SameSite=Strict and CSRF token is still required
    return origin == request.host_url.rstrip("/") or origin in [
        o.strip() for o in cfg("ADMIN_ORIGINS", "").split(",") if o.strip()]


def json_body():
    if not request.is_json:
        return None
    b = request.get_json(silent=True)
    return b if isinstance(b, dict) else None


def set_cookie(resp, token, max_age):
    resp.set_cookie(COOKIE, token, max_age=max_age, httponly=True, samesite="Strict",
                    secure=yes("COOKIE_SECURE", "yes"), path="/")
    return resp


def new_session(admin_id, stage):
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    ttl = SESSION_TTL if stage == "full" else PRE_MFA_TTL
    cdb().execute("INSERT INTO sessions(token_hash,admin_id,csrf,stage,created,expires,last_seen) VALUES(?,?,?,?,?,?,?)",
                  (sha(token), admin_id, csrf, stage, now(), now() + ttl, now()))
    return token, csrf, ttl


def drop_current_session():
    t = request.cookies.get(COOKIE)
    if t:
        cdb().execute("DELETE FROM sessions WHERE token_hash=?", (sha(t),))


def load_session():
    t = request.cookies.get(COOKIE)
    if not t:
        return None
    c = cdb()
    s = c.execute("SELECT s.*, a.email, a.name, a.active, a.totp_secret FROM sessions s JOIN admins a ON a.id=s.admin_id "
                  "WHERE s.token_hash=?", (sha(t),)).fetchone()
    if not s:
        return None
    if s["expires"] < now() or not s["active"] or (s["stage"] == "full" and s["last_seen"] < now() - IDLE_TTL):
        c.execute("DELETE FROM sessions WHERE token_hash=?", (s["token_hash"],))
        return None
    if now() - s["last_seen"] > 60:
        c.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now(), s["token_hash"]))
    return s


def require(stage="full", csrf=True):
    """Return (session, None) or (None, error response)."""
    s = load_session()
    if not s:
        return None, err("Please sign in", 401)
    allowed = (stage,) if isinstance(stage, str) else stage
    if s["stage"] not in allowed:
        return None, err("Finish signing in first", 403, stage=s["stage"])
    if csrf and request.method not in ("GET", "HEAD"):
        if not same_origin() or not hmac.compare_digest(request.headers.get("X-CSRF-Token", ""), s["csrf"]):
            return None, err("This page is out of date. Reload and try again.", 403)
    return s, None


def me_json(s, csrf=None):
    a = cdb().execute("SELECT * FROM admins WHERE id=?", (s["admin_id"],)).fetchone()
    left = cdb().execute("SELECT COUNT(*) FROM recovery_codes WHERE admin_id=? AND used_at IS NULL", (a["id"],)).fetchone()[0]
    return dict(stage=s["stage"], email=a["email"], name=a["name"], csrf=csrf or s["csrf"],
                twoFactor=bool(a["totp_secret"]), recoveryCodesLeft=left, require2fa=yes("REQUIRE_2FA", "yes"))


def stage_after_password(admin):
    if admin["totp_secret"]:
        return "mfa"
    return "enroll" if yes("REQUIRE_2FA", "yes") else "full"


def new_recovery_codes(admin_id):
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = ["-".join("".join(secrets.choice(alphabet) for _ in range(5)) for _ in range(2)) for _ in range(10)]
    c = cdb()
    c.execute("DELETE FROM recovery_codes WHERE admin_id=?", (admin_id,))
    for code in codes:
        c.execute("INSERT INTO recovery_codes(admin_id,code_hash) VALUES(?,?)", (admin_id, sha(code)))
    return codes


def password_problem(pw, email):
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        return "Use at least %d characters for the password." % MIN_PASSWORD
    if len(pw) > 200:
        return "That password is too long."
    if email and pw.lower() == email.lower():
        return "The password can't be your email address."
    return None


# ---------------------------------------------------------------- auth routes
@bp.post("/api/admin/setup")
def setup_account():
    """Redeem a one-time invite: the seller picks their own email and password."""
    if not same_origin():
        return err("Not allowed", 403)
    b = json_body()
    if b is None:
        return err("Bad request")
    ip = client_ip()
    if failed_recently("ip:" + ip) >= MAX_FAIL_IP:
        return err("Too many tries. Wait 15 minutes and try again.", 429)
    token = str(b.get("token") or "")
    email = str(b.get("email") or "").strip().lower()[:120]
    name = str(b.get("name") or "").strip()[:80]
    pw = b.get("password")
    c = cdb()
    inv = c.execute("SELECT * FROM invites WHERE token_hash=?", (sha(token),)).fetchone() if token else None
    if not inv or inv["used_at"] or inv["expires"] < now():
        note_failure("ip:" + ip)
        return err("This setup link is used up or expired. Ask for a new one.", 400)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return err("Enter a valid email address.")
    if not name:
        return err("Enter your name.")
    p = password_problem(pw, email)
    if p:
        return err(p)
    if c.execute("SELECT 1 FROM admins WHERE email=?", (email,)).fetchone():
        return err("There's already a seller account with that email.")
    aid = "adm_" + uuid.uuid4().hex[:16]
    c.execute("BEGIN IMMEDIATE")
    try:
        n = c.execute("UPDATE invites SET used_at=?, used_by=? WHERE token_hash=? AND used_at IS NULL",
                      (now(), aid, inv["token_hash"])).rowcount
        if n != 1:
            raise ValueError("used")
        c.execute("INSERT INTO admins(id,email,name,pw_hash,created) VALUES(?,?,?,?,?)",
                  (aid, email, name, generate_password_hash(pw, method="scrypt"), now()))
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        return err("This setup link is used up or expired. Ask for a new one.", 400)
    audit(aid, "account_created")
    admin = c.execute("SELECT * FROM admins WHERE id=?", (aid,)).fetchone()
    stage = stage_after_password(admin)
    tok, csrf, ttl = new_session(aid, stage)
    s = c.execute("SELECT * FROM sessions WHERE token_hash=?", (sha(tok),)).fetchone()
    return set_cookie(make_response(jsonify(me_json(s, csrf)), 201), tok, ttl)


@bp.post("/api/admin/login")
def login():
    if not same_origin():
        return err("Not allowed", 403)
    b = json_body()
    if b is None:
        return err("Bad request")
    email = str(b.get("email") or "").strip().lower()[:120]
    pw = str(b.get("password") or "")[:200]
    ip = client_ip()
    if failed_recently("ip:" + ip) >= MAX_FAIL_IP or failed_recently("email:" + email) >= MAX_FAIL_ACCOUNT:
        return err("Too many tries. Wait 15 minutes and try again.", 429)
    c = cdb()
    a = c.execute("SELECT * FROM admins WHERE email=? AND active=1", (email,)).fetchone()
    ok = check_password_hash(a["pw_hash"] if a else DUMMY_HASH, pw)
    if not (a and ok):
        note_failure("ip:" + ip, "email:" + email)
        return err("That email and password don't match.", 401)
    drop_current_session()
    stage = stage_after_password(a)
    if stage == "full":
        c.execute("UPDATE admins SET last_login=? WHERE id=?", (now(), a["id"]))
    tok, csrf, ttl = new_session(a["id"], stage)
    s = c.execute("SELECT * FROM sessions WHERE token_hash=?", (sha(tok),)).fetchone()
    return set_cookie(make_response(jsonify(me_json(s, csrf))), tok, ttl)


@bp.post("/api/admin/login/verify")
def login_verify():
    """Second step: a 6-digit authenticator code or a one-time recovery code."""
    s, e = require("mfa")
    if e:
        return e
    b = json_body() or {}
    code = str(b.get("code") or "").strip().lower()
    c = cdb()
    a = c.execute("SELECT * FROM admins WHERE id=?", (s["admin_id"],)).fetchone()
    key = "mfa:" + a["id"]
    if failed_recently(key) >= MAX_FAIL_ACCOUNT:
        return err("Too many wrong codes. Wait 15 minutes and sign in again.", 429)
    used_recovery = False
    step = totp.verify(a["totp_secret"], code, last_step=a["totp_last_step"])
    if step is not None:
        # Conditional update: a code can only ever be accepted once, even with two requests at once.
        if c.execute("UPDATE admins SET totp_last_step=? WHERE id=? AND (totp_last_step IS NULL OR totp_last_step<?)",
                     (step, a["id"], step)).rowcount != 1:
            step = None
    if step is None and re.fullmatch(r"[a-z0-9]{5}-?[a-z0-9]{5}", code):
        norm = code if "-" in code else code[:5] + "-" + code[5:]
        r = c.execute("UPDATE recovery_codes SET used_at=? WHERE admin_id=? AND code_hash=? AND used_at IS NULL",
                      (now(), a["id"], sha(norm)))
        used_recovery = r.rowcount == 1
    if step is None and not used_recovery:
        note_failure(key, "ip:" + client_ip())
        return err("That code didn't work. Check the time on your phone and try the newest code.", 401)
    c.execute("DELETE FROM sessions WHERE token_hash=?", (s["token_hash"],))
    c.execute("UPDATE admins SET last_login=? WHERE id=?", (now(), a["id"]))
    audit(a["id"], "login_recovery_code" if used_recovery else "login")
    tok, csrf, ttl = new_session(a["id"], "full")
    s2 = c.execute("SELECT * FROM sessions WHERE token_hash=?", (sha(tok),)).fetchone()
    return set_cookie(make_response(jsonify({**me_json(s2, csrf), "usedRecoveryCode": used_recovery})), tok, ttl)


@bp.get("/api/admin/me")
def me():
    s = load_session()
    if not s:
        return err("Please sign in", 401)
    return jsonify(me_json(s))


@bp.post("/api/admin/logout")
def logout():
    if same_origin():
        drop_current_session()
    resp = make_response(jsonify(ok=True))
    resp.delete_cookie(COOKIE, path="/", samesite="Strict", secure=yes("COOKIE_SECURE", "yes"), httponly=True)
    return resp


@bp.post("/api/admin/2fa/setup")
def twofa_setup():
    s, e = require(("enroll", "full"))
    if e:
        return e
    a = cdb().execute("SELECT * FROM admins WHERE id=?", (s["admin_id"],)).fetchone()
    if a["totp_secret"]:
        return err("Two-step sign-in is already on for this account.", 409)
    secret = totp.new_secret()
    cdb().execute("UPDATE admins SET totp_pending=? WHERE id=?", (secret, a["id"]))
    link = totp.uri(secret, a["email"])
    return jsonify(secret=secret, uri=link, qrSvg=qr_svg(link))


@bp.post("/api/admin/2fa/confirm")
def twofa_confirm():
    s, e = require(("enroll", "full"))
    if e:
        return e
    c = cdb()
    a = c.execute("SELECT * FROM admins WHERE id=?", (s["admin_id"],)).fetchone()
    if not a["totp_pending"]:
        return err("Start the setup again.", 409)
    key = "mfa:" + a["id"]
    if failed_recently(key) >= MAX_FAIL_ACCOUNT:
        return err("Too many wrong codes. Wait 15 minutes and try again.", 429)
    step = totp.verify(a["totp_pending"], (json_body() or {}).get("code"))
    if step is None:
        note_failure(key)
        return err("That code didn't match. Type the 6 digits your authenticator app shows now.", 401)
    c.execute("UPDATE admins SET totp_secret=totp_pending, totp_pending=NULL, totp_last_step=? WHERE id=?", (step, a["id"]))
    codes = new_recovery_codes(a["id"])
    audit(a["id"], "2fa_enabled")
    # Sign out every other session and start a fresh, fully signed-in one.
    c.execute("DELETE FROM sessions WHERE admin_id=?", (a["id"],))
    tok, csrf, ttl = new_session(a["id"], "full")
    s2 = c.execute("SELECT * FROM sessions WHERE token_hash=?", (sha(tok),)).fetchone()
    return set_cookie(make_response(jsonify({**me_json(s2, csrf), "recoveryCodes": codes})), tok, ttl)


@bp.post("/api/admin/2fa/recovery-codes")
def twofa_new_codes():
    s, e = require()
    if e:
        return e
    c = cdb()
    a = c.execute("SELECT * FROM admins WHERE id=?", (s["admin_id"],)).fetchone()
    if not a["totp_secret"]:
        return err("Turn on two-step sign-in first.", 409)
    key = "mfa:" + a["id"]
    if failed_recently(key) >= MAX_FAIL_ACCOUNT:
        return err("Too many wrong codes. Wait 15 minutes and try again.", 429)
    step = totp.verify(a["totp_secret"], (json_body() or {}).get("code"), last_step=a["totp_last_step"])
    if step is None or c.execute("UPDATE admins SET totp_last_step=? WHERE id=? AND (totp_last_step IS NULL OR totp_last_step<?)",
                                 (step, a["id"], step)).rowcount != 1:
        note_failure(key)
        return err("That code didn't work.", 401)
    audit(a["id"], "recovery_codes_replaced")
    return jsonify(recoveryCodes=new_recovery_codes(a["id"]))


@bp.post("/api/admin/password")
def change_password():
    s, e = require()
    if e:
        return e
    b = json_body() or {}
    c = cdb()
    a = c.execute("SELECT * FROM admins WHERE id=?", (s["admin_id"],)).fetchone()
    key = "email:" + a["email"].lower()
    if failed_recently(key) >= MAX_FAIL_ACCOUNT:
        return err("Too many tries. Wait 15 minutes and try again.", 429)
    if not check_password_hash(a["pw_hash"], str(b.get("current") or "")):
        note_failure(key)
        return err("Your current password isn't right.", 401)
    p = password_problem(b.get("new"), a["email"])
    if p:
        return err(p)
    c.execute("UPDATE admins SET pw_hash=? WHERE id=?", (generate_password_hash(b["new"], method="scrypt"), a["id"]))
    c.execute("DELETE FROM sessions WHERE admin_id=? AND token_hash<>?", (a["id"], s["token_hash"]))
    audit(a["id"], "password_changed")
    return jsonify(ok=True)


def qr_svg(text):
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return None
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


# ---------------------------------------------------------------- products
def parse_price(v):
    if v is None or str(v).strip() == "":
        return None, None
    t = str(v).strip().replace("$", "").replace(",", "")
    if not re.fullmatch(r"\d{1,6}(\.\d{1,2})?", t):
        return None, "Enter the price as a number, like 24.99."
    cents = int(round(float(t) * 100))
    if cents > 1_000_000:
        return None, "That price looks too high."
    return cents, None


def clean_product(b, partial=False):
    out, problems = {}, []

    def has(k):
        return k in b or not partial

    if has("type"):
        t = str(b.get("type") or "")
        if t not in TYPES:
            problems.append("Pick what kind of post this is.")
        out["type"] = t
    if has("title"):
        t = str(b.get("title") or "").strip()
        if not t:
            problems.append("Give the item a name.")
        elif len(t) > 120:
            problems.append("Keep the name under 120 characters.")
        out["title"] = t
    for k, lim, label in (("description", 4000, "description"), ("priceNote", 120, "price note"),
                          ("options", 1000, "options")):
        if has(k):
            v = str(b.get(k) or "").strip()
            if len(v) > lim:
                problems.append("Keep the %s under %d characters." % (label, lim))
            out[k] = v
    if has("price"):
        cents, p = parse_price(b.get("price"))
        if p:
            problems.append(p)
        out["price"] = cents
    if has("qty"):
        q = b.get("qty")
        if q is None or str(q).strip() == "":
            out["qty"] = None
        elif re.fullmatch(r"\d{1,5}", str(q).strip()):
            out["qty"] = int(str(q).strip())
        else:
            problems.append("Quantity should be a whole number.")
    if has("closes"):
        v = str(b.get("closes") or "").strip()
        if v:
            try:
                date.fromisoformat(v)
            except ValueError:
                problems.append("Pick a valid date for when preorders close.")
        out["closes"] = v or None
    if has("status"):
        st = str(b.get("status") or "draft")
        if st not in STATUSES:
            problems.append("Unknown status.")
        out["status"] = st
    return out, problems


COLS = {"type": "type", "title": "title", "description": "description", "price": "price_cents",
        "priceNote": "price_note", "options": "options", "qty": "qty", "closes": "closes", "status": "status"}


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z") if ts else None


def money_str(cents):
    return "" if cents is None else "$%d.%02d" % divmod(cents, 100)


def images_for(pid):
    return [dict(id=r["id"], url="/media/" + r["file"], width=r["width"], height=r["height"])
            for r in cdb().execute("SELECT * FROM images WHERE product_id=? ORDER BY sort, created", (pid,))]


def video_for(pid):
    r = cdb().execute("SELECT * FROM videos WHERE product_id=? ORDER BY created LIMIT 1", (pid,)).fetchone()
    if not r:
        return None
    return dict(id=r["id"], url="/media/" + r["file"], type=r["mime"], seconds=r["seconds"], bytes=r["bytes"])


def product_json(r, admin=False):
    price = money_str(r["price_cents"])
    if r["price_note"]:
        price = (price + " " + r["price_note"]).strip()
    d = dict(id=r["id"], type=r["type"], title=r["title"], text=r["description"], price=price,
             priceCents=r["price_cents"], priceNote=r["price_note"], options=r["options"], qty=r["qty"],
             closes=r["closes"], posted=iso(r["posted"] or r["created"]), images=images_for(r["id"]), video=video_for(r["id"]))
    if admin:
        d.update(status=r["status"], created=iso(r["created"]), updated=iso(r["updated"]))
    return d


@bp.get("/api/catalog")
def public_catalog():
    rows = cdb().execute("SELECT * FROM products WHERE status='published' ORDER BY posted DESC, created DESC LIMIT 200").fetchall()
    last = cdb().execute("SELECT MAX(updated) FROM products WHERE status='published'").fetchone()[0]
    resp = jsonify(updated=iso(last), items=[product_json(r) for r in rows])
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/api/admin/products")
def admin_list():
    s, e = require()
    if e:
        return e
    archived = request.args.get("archived") == "1"
    rows = cdb().execute("SELECT * FROM products WHERE (status<>'archived' OR ?) ORDER BY updated DESC", (archived,)).fetchall()
    return jsonify(items=[product_json(r, admin=True) for r in rows])


@bp.post("/api/admin/products")
def admin_create():
    s, e = require()
    if e:
        return e
    b = json_body()
    if b is None:
        return err("Bad request")
    data, problems = clean_product(b)
    if problems:
        return err(problems[0], problems=problems)
    pid = "prd_" + uuid.uuid4().hex[:16]
    t = now()
    cdb().execute("INSERT INTO products(id,type,title,description,price_cents,price_note,options,qty,closes,status,posted,created,updated,created_by,updated_by) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, data["type"], data["title"], data["description"], data["price"], data["priceNote"], data["options"],
                   data["qty"], data["closes"], data["status"], t if data["status"] == "published" else None,
                   t, t, s["admin_id"], s["admin_id"]))
    audit(s["admin_id"], "product_created", pid)
    r = cdb().execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    out = product_json(r, admin=True)
    if r["status"] == "published":
        out["alerted"] = run_publish_hooks(r)
    return jsonify(out), 201


@bp.patch("/api/admin/products/<pid>")
def admin_update(pid):
    s, e = require()
    if e:
        return e
    b = json_body()
    if b is None:
        return err("Bad request")
    c = cdb()
    r = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not r:
        return err("Not found", 404)
    data, problems = clean_product(b, partial=True)
    if problems:
        return err(problems[0], problems=problems)
    sets, vals = [], []
    for k, v in data.items():
        sets.append(COLS[k] + "=?")
        vals.append(v)
    if data.get("status") == "published" and not r["posted"]:
        sets.append("posted=?")
        vals.append(now())
    sets += ["updated=?", "updated_by=?"]
    vals += [now(), s["admin_id"], pid]
    c.execute("UPDATE products SET %s WHERE id=?" % ",".join(sets), vals)
    audit(s["admin_id"], "product_updated:" + ",".join(sorted(data)), pid)
    r2 = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    out = product_json(r2, admin=True)
    if r2["status"] == "published" and r["status"] != "published":
        out["alerted"] = run_publish_hooks(r2)
    return jsonify(out)


def process_image(raw):
    """Check it's really a picture, turn it upright, shrink it, and re-save it as a clean JPEG.
    Re-saving drops everything but the pixels, including the phone's GPS location."""
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 50_000_000
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            if probe.format not in ("JPEG", "PNG", "WEBP", "GIF", "MPO"):
                raise ValueError("format")
            probe.verify()
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        raise ValueError("That file isn't a photo we can use. Choose a JPG or PNG picture.")
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    img.thumbnail((1600, 1600))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True, progressive=True)
    return out.getvalue(), img.size


@bp.post("/api/admin/products/<pid>/images")
def admin_add_image(pid):
    s, e = require()
    if e:
        return e
    c = cdb()
    if not c.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
        return err("Not found", 404)
    count = c.execute("SELECT COUNT(*) FROM images WHERE product_id=?", (pid,)).fetchone()[0]
    if count >= MAX_PHOTOS:
        return err("You can add up to %d photos per item." % MAX_PHOTOS)
    f = request.files.get("photo")
    if not f:
        return err("Choose a photo first.")
    raw = f.read(MAX_UPLOAD + 1)
    if len(raw) > MAX_UPLOAD:
        return err("That photo is too big (12 MB at most).", 413)
    try:
        data, (w, h) = process_image(raw)
    except ValueError as x:
        return err(str(x), 415)
    name = uuid.uuid4().hex + ".jpg"
    path = os.path.join(media_dir(), name)
    with open(path + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(path + ".tmp", path)
    iid = "img_" + uuid.uuid4().hex[:16]
    c.execute("INSERT INTO images(id,product_id,file,width,height,sort,created) VALUES(?,?,?,?,?,?,?)",
              (iid, pid, name, w, h, count, now()))
    c.execute("UPDATE products SET updated=?, updated_by=? WHERE id=?", (now(), s["admin_id"], pid))
    audit(s["admin_id"], "image_added", pid)
    return jsonify(images=images_for(pid)), 201


@bp.delete("/api/admin/products/<pid>/images/<iid>")
def admin_remove_image(pid, iid):
    s, e = require()
    if e:
        return e
    c = cdb()
    r = c.execute("SELECT * FROM images WHERE id=? AND product_id=?", (iid, pid)).fetchone()
    if not r:
        return err("Not found", 404)
    c.execute("DELETE FROM images WHERE id=?", (iid,))
    try:
        os.remove(os.path.join(media_dir(), r["file"]))
    except FileNotFoundError:
        pass
    c.execute("UPDATE products SET updated=?, updated_by=? WHERE id=?", (now(), s["admin_id"], pid))
    audit(s["admin_id"], "image_removed", pid)
    return jsonify(images=images_for(pid))


@bp.post("/api/admin/products/<pid>/images/order")
def admin_order_images(pid):
    s, e = require()
    if e:
        return e
    ids = (json_body() or {}).get("ids") or []
    c = cdb()
    have = {r[0] for r in c.execute("SELECT id FROM images WHERE product_id=?", (pid,))}
    if not isinstance(ids, list) or set(ids) != have:
        return err("Reload and try again.")
    for i, iid in enumerate(ids):
        c.execute("UPDATE images SET sort=? WHERE id=? AND product_id=?", (i, iid, pid))
    c.execute("UPDATE products SET updated=? WHERE id=?", (now(), pid))
    return jsonify(images=images_for(pid))


def _boxes(buf, start, end):
    """Walk ISO base media (MP4/MOV) boxes: yields (type, payload_start, box_end)."""
    i = start
    while i + 8 <= end:
        size = int.from_bytes(buf[i:i + 4], "big")
        typ = buf[i + 4:i + 8]
        hdr = 8
        if size == 1:
            if i + 16 > end:
                return
            size = int.from_bytes(buf[i + 8:i + 16], "big")
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            return
        yield typ, i + hdr, i + size
        i += size


def check_video(raw):
    """Accept only a real MP4 or MOV file and read its length. Returns (ext, mime, seconds)."""
    bad = ValueError("That video can't be used. Choose an MP4 or MOV video (iPhone and Android videos work).")
    top = list(_boxes(raw, 0, len(raw)))
    if not top or top[0][0] != b"ftyp":
        raise bad
    ftyp = top[0]
    brand = raw[ftyp[1]:ftyp[1] + 4]
    ext = "mov" if brand == b"qt  " else "mp4"
    moov = next((b for b in top if b[0] == b"moov"), None)
    if not moov or not any(b[0] == b"mdat" for b in top):
        raise bad
    mvhd = next((b for b in _boxes(raw, moov[1], moov[2]) if b[0] == b"mvhd"), None)
    if not mvhd:
        raise bad
    p = mvhd[1]
    version = raw[p]
    if version == 1:
        timescale = int.from_bytes(raw[p + 20:p + 24], "big")
        duration = int.from_bytes(raw[p + 24:p + 32], "big")
    else:
        timescale = int.from_bytes(raw[p + 12:p + 16], "big")
        duration = int.from_bytes(raw[p + 16:p + 20], "big")
    if not timescale:
        raise bad
    seconds = duration / timescale
    if seconds > MAX_VIDEO_SECONDS + 0.5:
        raise ValueError("That video is %d seconds long. Videos can be %d seconds at most." % (round(seconds), MAX_VIDEO_SECONDS))
    return ext, VIDEO_TYPES[ext], round(seconds, 1)


@bp.post("/api/admin/products/<pid>/video")
def admin_add_video(pid):
    s, e = require()
    if e:
        return e
    c = cdb()
    if not c.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
        return err("Not found", 404)
    if c.execute("SELECT COUNT(*) FROM videos WHERE product_id=?", (pid,)).fetchone()[0] >= MAX_VIDEOS:
        return err("Each item can have one video. Remove the old one first.")
    f = request.files.get("video")
    if not f:
        return err("Choose a video first.")
    raw = f.read(MAX_VIDEO_BYTES + 1)
    if len(raw) > MAX_VIDEO_BYTES:
        return err("That video is too big (20 MB at most). Try a shorter clip.", 413)
    try:
        ext, mime, seconds = check_video(raw)
    except ValueError as x:
        return err(str(x), 415)
    name = uuid.uuid4().hex + "." + ext
    path = os.path.join(media_dir(), name)
    with open(path + ".tmp", "wb") as fh:
        fh.write(raw)
    os.replace(path + ".tmp", path)
    vid = "vid_" + uuid.uuid4().hex[:16]
    c.execute("INSERT INTO videos(id,product_id,file,mime,bytes,seconds,created) VALUES(?,?,?,?,?,?,?)",
              (vid, pid, name, mime, len(raw), seconds, now()))
    c.execute("UPDATE products SET updated=?, updated_by=? WHERE id=?", (now(), s["admin_id"], pid))
    audit(s["admin_id"], "video_added", pid)
    return jsonify(video=video_for(pid)), 201


@bp.delete("/api/admin/products/<pid>/video/<vid>")
def admin_remove_video(pid, vid):
    s, e = require()
    if e:
        return e
    c = cdb()
    r = c.execute("SELECT * FROM videos WHERE id=? AND product_id=?", (vid, pid)).fetchone()
    if not r:
        return err("Not found", 404)
    c.execute("DELETE FROM videos WHERE id=?", (vid,))
    try:
        os.remove(os.path.join(media_dir(), r["file"]))
    except FileNotFoundError:
        pass
    c.execute("UPDATE products SET updated=?, updated_by=? WHERE id=?", (now(), s["admin_id"], pid))
    audit(s["admin_id"], "video_removed", pid)
    return jsonify(video=video_for(pid))


@bp.get("/media/<name>")
def media(name):
    m = re.fullmatch(r"[0-9a-f]{32}\.(jpg|mp4|mov)", name)
    if not m:
        return err("Not found", 404)
    if m.group(1) == "jpg":
        mime = "image/jpeg"
        r = cdb().execute("SELECT p.status FROM images i JOIN products p ON p.id=i.product_id WHERE i.file=?", (name,)).fetchone()
    else:
        mime = VIDEO_TYPES[m.group(1)]
        r = cdb().execute("SELECT p.status FROM videos v JOIN products p ON p.id=v.product_id WHERE v.file=?", (name,)).fetchone()
    if not r:
        return err("Not found", 404)
    public = r["status"] == "published"
    if not public:
        s = load_session()
        if not s or s["stage"] != "full":
            return err("Not found", 404)
    resp = send_from_directory(os.path.abspath(media_dir()), name, mimetype=mime, conditional=True)
    resp.headers["Cache-Control"] = "public, max-age=86400" if public else "private, no-store"
    return resp


# ---------------------------------------------------------------- wiring
def init_app(app, static_dir=None):
    """Register the catalog routes; optionally serve the sales app from the same origin."""
    app.config["MAX_CONTENT_LENGTH"] = max(MAX_UPLOAD, MAX_VIDEO_BYTES) + 256 * 1024
    app.register_blueprint(bp)

    @app.errorhandler(RequestEntityTooLarge)
    def _too_big(_e):
        return err("That file is too big. Photos can be 12 MB and videos 20 MB at most.", 413)

    @app.after_request
    def _security_headers(resp):
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("X-Frame-Options", "DENY")
        if request.path.startswith("/api/admin"):
            h["Cache-Control"] = "no-store"
        if request.path.endswith("/admin.html") or request.path.endswith("/admin"):
            h["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; "
                                            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
            h["Cache-Control"] = "no-cache"
        if yes("COOKIE_SECURE", "yes") and request.headers.get("X-Forwarded-Proto", request.scheme) == "https":
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    if static_dir:
        static_dir = os.path.abspath(static_dir)

        @app.get("/")
        def _root():
            return "", 302, {"Location": "/sales/"}

        @app.get("/admin.html")
        @app.get("/admin")
        def _admin_root():
            return "", 302, {"Location": "/sales/admin.html"}

        @app.get("/sales")
        def _sales_noslash():
            return "", 302, {"Location": "/sales/"}

        @app.get("/sales/")
        @app.get("/sales/<path:p>")
        def _sales(p="index.html"):
            resp = send_from_directory(static_dir, p)
            if p.endswith((".html", ".js", ".json", ".css")):
                resp.headers["Cache-Control"] = "no-cache"
            return resp
