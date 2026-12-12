"""MMM Sales wallet API (sandbox test build).

Customers top up a store-credit balance by ACH bank transfer through Square
(Web Payments SDK -> Plaid bank login -> one-time token -> CreatePayment here).
Credit becomes spendable only after Square reports the payment COMPLETED.

All secrets come from environment variables; nothing secret is in this file
or in the front end. See README.md.
"""
import base64
import hashlib
import hmac
import json
import re
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager

from flask import Flask, g, jsonify, request

SQUARE_VERSION = "2026-11-18"
TERMS_VERSION = "2026-12-11-test"


def cfg(name, default=None):
    return os.environ.get(name, default)


def env():
    # 'sandbox' (default), 'mock' (offline tests) or 'production'.
    return cfg("SQUARE_ENV", "sandbox")


def min_cents():
    return int(cfg("TOPUP_MIN_CENTS", "500"))


def max_cents():
    return int(cfg("TOPUP_MAX_CENTS", "50000"))


# ---------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE IF NOT EXISTS customers(
  id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  email TEXT, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS topups(
  id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id),
  amount_cents INTEGER NOT NULL CHECK(amount_cents > 0), method TEXT NOT NULL,
  idempotency_key TEXT UNIQUE NOT NULL, square_payment_id TEXT UNIQUE,
  status TEXT NOT NULL, error TEXT, terms_version TEXT NOT NULL,
  terms_accepted_at INTEGER NOT NULL, client_ip TEXT,
  created INTEGER NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id TEXT NOT NULL REFERENCES customers(id),
  delta_cents INTEGER NOT NULL, kind TEXT NOT NULL, ref TEXT UNIQUE NOT NULL,
  note TEXT, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS webhook_events(
  event_id TEXT PRIMARY KEY, type TEXT, received INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS manual_payments(
  id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id),
  method TEXT NOT NULL CHECK(method IN ('zelle')),
  amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
  reference TEXT, reference_key TEXT, sender_name TEXT, note TEXT,
  status TEXT NOT NULL CHECK(status IN ('REPORTED','RECEIVED','NOT_RECEIVED')),
  idempotency_key TEXT UNIQUE NOT NULL,
  reported_by INTEGER, reported_at INTEGER NOT NULL,
  decided_by INTEGER, decided_at INTEGER, decision_note TEXT, updated INTEGER NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS manual_payments_ref ON manual_payments(method, reference_key)
  WHERE reference_key IS NOT NULL;
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(cfg("WALLET_DB", "wallet.sqlite3"), isolation_level=None, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
        g.db.executescript(SCHEMA)
        _migrate(g.db)
    return g.db


_MIGRATED = set()


def _migrate(c):
    """Add optional profile columns to customers (first/last name, business name) once per database."""
    key = cfg("WALLET_DB", "wallet.sqlite3")
    if key in _MIGRATED:
        return
    have = {r[1] for r in c.execute("PRAGMA table_info(customers)")}
    for col in ("first_name", "last_name", "business_name"):
        if col not in have:
            try:
                c.execute("ALTER TABLE customers ADD COLUMN %s TEXT" % col)
            except sqlite3.OperationalError:
                pass  # another worker added it first
    _MIGRATED.add(key)


@contextmanager
def tx():
    c = db()
    c.execute("BEGIN IMMEDIATE")  # serialises writers: no double credit / overspend races
    try:
        yield c
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise


def now():
    return int(time.time())


def hash_token(t):
    return hashlib.sha256(t.encode()).hexdigest()


def balances(customer_id):
    c = db()
    avail = c.execute("SELECT COALESCE(SUM(delta_cents),0) FROM ledger WHERE customer_id=?", (customer_id,)).fetchone()[0]
    pending = c.execute("SELECT COALESCE(SUM(amount_cents),0) FROM topups WHERE customer_id=? AND status IN ('PENDING','APPROVED','CREATING')", (customer_id,)).fetchone()[0]
    # Zelle payments a seller logged but hasn't yet marked received: shown as pending, never spendable.
    pending += c.execute("SELECT COALESCE(SUM(amount_cents),0) FROM manual_payments WHERE customer_id=? AND status='REPORTED'", (customer_id,)).fetchone()[0]
    return avail, pending


# ---------------------------------------------------------------- Square client
class SquareError(Exception):
    def __init__(self, status, errors):
        super().__init__(json.dumps(errors))
        self.status = status
        self.errors = errors


def square_base():
    return {"sandbox": "https://connect.squareupsandbox.com",
            "production": "https://connect.squareup.com"}[env()]


def square_call(method, path, body=None):
    if env() == "mock":
        return MOCK.call(method, path, body)
    if env() == "production" and cfg("ALLOW_LIVE_PAYMENTS") != "yes":
        raise SquareError(403, [{"code": "LIVE_DISABLED", "detail": "Live payments are switched off in this build."}])
    req = urllib.request.Request(
        square_base() + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + cfg("SQUARE_ACCESS_TOKEN", ""),
                 "Square-Version": SQUARE_VERSION, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            errs = json.loads(e.read()).get("errors", [])
        except Exception:
            errs = [{"code": "HTTP_%d" % e.code}]
        raise SquareError(e.code, errs)


class MockSquare:
    """Offline stand-in that mirrors Square's documented sandbox test tokens."""

    FAIL = {"bnon:bank-nonce-failure": "GENERIC_DECLINE",
            "bnon:bank-nonce-account-unusable": "ACCOUNT_UNUSABLE",
            "bnon:bank-nonce-insufficient-funds": "INSUFFICIENT_FUNDS",
            "bnon:bank-nonce-invalid-account": "INVALID_ACCOUNT",
            "bnon:bank-nonce-buyer-refused-payment": "BUYER_REFUSED_PAYMENT"}

    def __init__(self):
        self.payments, self.by_key, self.settle_after = {}, {}, 60

    def call(self, method, path, body):
        if method == "POST" and path == "/v2/payments":
            if body["idempotency_key"] in self.by_key:
                return {"payment": self.payments[self.by_key[body["idempotency_key"]]]}
            src = body["source_id"]
            if src in self.FAIL:
                raise SquareError(400, [{"category": "PAYMENT_METHOD_ERROR", "code": self.FAIL[src]}])
            pid = "mock_" + uuid.uuid4().hex[:12]
            p = {"id": pid, "status": "PENDING", "amount_money": body["amount_money"],
                 "source_type": "BANK_ACCOUNT", "reference_id": body.get("reference_id"), "_t": time.time()}
            self.payments[pid] = p
            self.by_key[body["idempotency_key"]] = pid
            return {"payment": p}
        if method == "GET" and path.startswith("/v2/payments/"):
            p = self.payments[path.rsplit("/", 1)[1]]
            if p["status"] == "PENDING" and time.time() - p["_t"] >= self.settle_after:
                p["status"] = "COMPLETED"
            return {"payment": p}
        if method == "GET" and path == "/v2/locations":
            return {"locations": [{"id": "MOCKLOC", "status": "ACTIVE"}]}
        raise SquareError(404, [{"code": "NOT_FOUND"}])


MOCK = MockSquare()


# ---------------------------------------------------------------- reconciliation
def apply_payment(payment):
    """Bring our records in line with a Square Payment object. Idempotent."""
    pid, status = payment["id"], payment["status"]
    with tx() as c:
        t = c.execute("SELECT * FROM topups WHERE square_payment_id=?", (pid,)).fetchone()
        if not t:
            return None
        paid = int(payment["amount_money"]["amount"])
        if paid != t["amount_cents"]:
            c.execute("UPDATE topups SET status='REVIEW', error=?, updated=? WHERE id=?",
                      ("amount mismatch %d" % paid, now(), t["id"]))
            return "REVIEW"
        if status == "COMPLETED":
            c.execute("INSERT OR IGNORE INTO ledger(customer_id,delta_cents,kind,ref,note,created) VALUES(?,?,?,?,?,?)",
                      (t["customer_id"], t["amount_cents"], "topup", "topup:" + pid, "ACH top-up", now()))
        elif status in ("FAILED", "CANCELED") and t["status"] == "COMPLETED":
            # Bank returned a transfer we had already credited: take the credit back.
            c.execute("INSERT OR IGNORE INTO ledger(customer_id,delta_cents,kind,ref,note,created) VALUES(?,?,?,?,?,?)",
                      (t["customer_id"], -t["amount_cents"], "reversal", "reversal:" + pid, "Bank transfer returned", now()))
        errs = (payment.get("bank_account_details") or {}).get("errors") or payment.get("errors") or []
        reason = errs[0].get("code") if (status in ("FAILED", "CANCELED") and errs) else t["error"]
        c.execute("UPDATE topups SET status=?, error=?, updated=? WHERE id=?", (status, reason, now(), t["id"]))
        return status


# ---------------------------------------------------------------- app
app = Flask(__name__)


@app.after_request
def cors(resp):
    origin = request.headers.get("Origin")
    allowed = [o.strip() for o in cfg("ALLOWED_ORIGINS", "http://localhost:8000").split(",")]
    if origin in allowed:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Staff-Key"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Vary"] = "Origin"
    return resp


@app.route("/api/<path:_p>", methods=["OPTIONS"])
def preflight(_p):
    return "", 204


@app.teardown_appcontext
def close_db(_e):
    d = g.pop("db", None)
    if d:
        d.close()


def err(msg, status=400, **extra):
    return jsonify(error=msg, **extra), status


def current_customer():
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    return db().execute("SELECT * FROM customers WHERE token_hash=?", (hash_token(auth[7:]),)).fetchone()


@app.get("/api/config")
def config():
    return jsonify(environment=env(), applicationId=cfg("SQUARE_APPLICATION_ID", ""),
                   locationId=cfg("SQUARE_LOCATION_ID", ""), minCents=min_cents(), maxCents=max_cents(),
                   termsVersion=TERMS_VERSION, cardTopups=False)


@app.post("/api/customers")
def create_customer():
    b = request.get_json(force=True, silent=True) or {}
    email = (b.get("email") or "").strip()[:120]
    first = " ".join((b.get("firstName") or "").split())[:40]
    last = " ".join((b.get("lastName") or "").split())[:40]
    business = " ".join((b.get("businessName") or "").split())[:80]
    if "firstName" in b or "lastName" in b:
        # Sign-up page: real first and last name, a working email, and a promise the name is real.
        if not first or not last:
            return err("Enter your first and last name")
        if any(ch.isdigit() for ch in first + last) or not any(ch.isalpha() for ch in first) or not any(ch.isalpha() for ch in last):
            return err("Use your real first and last name, letters only")
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return err("Enter a valid email address")
        if b.get("nameConfirmed") is not True:
            return err("Confirm that this is your real, legal name")
        name = (first + " " + last)[:80]
    else:
        name = (b.get("name") or "").strip()[:80]
        if not name:
            return err("Name is required")
    token = secrets.token_urlsafe(32)
    cid = "cus_" + uuid.uuid4().hex[:16]
    db().execute("INSERT INTO customers(id,token_hash,name,email,created,first_name,last_name,business_name) VALUES(?,?,?,?,?,?,?,?)",
                 (cid, hash_token(token), name, email, now(), first or None, last or None, business or None))
    return jsonify(id=cid, token=token, name=name, businessName=business), 201


def wallet_json(cust):
    avail, pending = balances(cust["id"])
    c = db()
    tops = [dict(r) for r in c.execute("SELECT id,amount_cents,method,status,error,created,updated FROM topups WHERE customer_id=? ORDER BY created DESC LIMIT 20", (cust["id"],))]
    hist = [dict(r) for r in c.execute("SELECT delta_cents,kind,note,created FROM ledger WHERE customer_id=? ORDER BY id DESC LIMIT 50", (cust["id"],))]
    zelle = [dict(r) for r in c.execute("SELECT amount_cents,status,reported_at AS created FROM manual_payments WHERE customer_id=? AND status<>'NOT_RECEIVED' ORDER BY reported_at DESC LIMIT 20", (cust["id"],))]
    return dict(customer={"id": cust["id"], "name": cust["name"], "businessName": cust["business_name"] or ""}, availableCents=avail,
                pendingCents=pending, topups=tops, history=hist, zelle=zelle)


@app.get("/api/wallet")
def wallet():
    cust = current_customer()
    if not cust:
        return err("Sign in again", 401)
    return jsonify(wallet_json(cust))


@app.post("/api/topups")
def create_topup():
    cust = current_customer()
    if not cust:
        return err("Sign in again", 401)
    b = request.get_json(force=True, silent=True) or {}
    src, key = str(b.get("sourceId") or ""), str(b.get("idempotencyKey") or "")
    try:
        amount = int(b.get("amountCents"))
    except (TypeError, ValueError):
        return err("Amount is missing")
    if not (min_cents() <= amount <= max_cents()):
        return err("Amount must be between $%.2f and $%.2f" % (min_cents() / 100, max_cents() / 100))
    if b.get("termsVersion") != TERMS_VERSION:
        return err("Please accept the store-credit terms first")
    if not (8 <= len(key) <= 45):
        return err("Bad request key")
    # Bank (ACH) tokens only. Card-funded balances stay off until Square confirms
    # they're allowed for this account (see README).
    if not (src.startswith("bauth:") or src.startswith("bnon:")):
        return err("Only bank transfers can add funds right now", 422)

    existing = db().execute("SELECT * FROM topups WHERE idempotency_key=?", (key,)).fetchone()
    if existing:
        if existing["customer_id"] != cust["id"]:
            return err("Bad request key")
        return jsonify(topup=dict(existing), wallet=wallet_json(cust))

    tid = "top_" + uuid.uuid4().hex[:16]
    db().execute("INSERT INTO topups(id,customer_id,amount_cents,method,idempotency_key,status,terms_version,terms_accepted_at,client_ip,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 (tid, cust["id"], amount, "ACH", key, "CREATING", TERMS_VERSION, now(), request.remote_addr, now(), now()))
    body = {"idempotency_key": key, "source_id": src, "autocomplete": True,
            "amount_money": {"amount": amount, "currency": "USD"},
            "reference_id": tid, "note": "MMM store credit top-up for %s" % cust["name"][:40]}
    if cfg("SQUARE_LOCATION_ID"):
        body["location_id"] = cfg("SQUARE_LOCATION_ID")
    try:
        payment = square_call("POST", "/v2/payments", body)["payment"]
    except SquareError as e:
        code = (e.errors[0].get("code") if e.errors else "ERROR") or "ERROR"
        db().execute("UPDATE topups SET status='FAILED', error=?, updated=? WHERE id=?", (code, now(), tid))
        return err("The bank transfer didn't go through (%s)" % code, 402, code=code, wallet=wallet_json(cust))
    db().execute("UPDATE topups SET square_payment_id=?, status=?, updated=? WHERE id=?",
                 (payment["id"], "PENDING", now(), tid))
    apply_payment(payment)
    t = db().execute("SELECT id,amount_cents,method,status,error,created FROM topups WHERE id=?", (tid,)).fetchone()
    return jsonify(topup=dict(t), wallet=wallet_json(cust)), 201


@app.post("/api/topups/<tid>/refresh")
def refresh_topup(tid):
    cust = current_customer()
    if not cust:
        return err("Sign in again", 401)
    t = db().execute("SELECT * FROM topups WHERE id=? AND customer_id=?", (tid, cust["id"])).fetchone()
    if not t:
        return err("Not found", 404)
    if t["square_payment_id"]:
        apply_payment(square_call("GET", "/v2/payments/" + t["square_payment_id"])["payment"])
    return jsonify(wallet_json(cust))


@app.post("/api/reconcile")
def reconcile_all():
    """Staff/cron: re-check every pending top-up with Square (backup for webhooks)."""
    if not staff_ok():
        return err("Staff only", 403)
    done = {}
    for r in db().execute("SELECT square_payment_id FROM topups WHERE status IN ('PENDING','APPROVED') AND square_payment_id IS NOT NULL").fetchall():
        done[r[0]] = apply_payment(square_call("GET", "/v2/payments/" + r[0])["payment"])
    return jsonify(checked=done)


def staff_ok():
    k = cfg("STAFF_KEY")
    return bool(k) and hmac.compare_digest(request.headers.get("X-Staff-Key", ""), k)


@app.post("/api/spend")
def spend():
    """Staff deducts a purchase from a customer's available credit (e.g. after a QR scan)."""
    if not staff_ok():
        return err("Staff only", 403)
    b = request.get_json(force=True, silent=True) or {}
    cid, key, note = b.get("customerId"), str(b.get("idempotencyKey") or ""), str(b.get("note") or "")[:200]
    try:
        amount = int(b.get("amountCents"))
    except (TypeError, ValueError):
        return err("Amount is missing")
    if amount <= 0 or len(key) < 8:
        return err("Bad amount or key")
    with tx() as c:
        if c.execute("SELECT 1 FROM ledger WHERE ref=?", ("spend:" + key,)).fetchone():
            dup = True
        else:
            dup = False
            avail = c.execute("SELECT COALESCE(SUM(delta_cents),0) FROM ledger WHERE customer_id=?", (cid,)).fetchone()[0]
            if avail < amount:  # pending top-ups are never counted here
                return err("Not enough available credit", 409, availableCents=avail)
            c.execute("INSERT INTO ledger(customer_id,delta_cents,kind,ref,note,created) VALUES(?,?,?,?,?,?)",
                      (cid, -amount, "spend", "spend:" + key, note, now()))
    avail, pending = balances(cid)
    return jsonify(duplicate=dup, availableCents=avail, pendingCents=pending)


@app.post("/webhooks/square")
def square_webhook():
    raw = request.get_data()
    key, url = cfg("SQUARE_WEBHOOK_SIGNATURE_KEY", ""), cfg("SQUARE_WEBHOOK_URL", "")
    sig = request.headers.get("x-square-hmacsha256-signature", "")
    expect = base64.b64encode(hmac.new(key.encode(), url.encode() + raw, hashlib.sha256).digest()).decode()
    if not key or not hmac.compare_digest(sig, expect):
        return err("bad signature", 403)
    ev = json.loads(raw)
    with tx() as c:
        if c.execute("SELECT 1 FROM webhook_events WHERE event_id=?", (ev.get("event_id"),)).fetchone():
            return jsonify(ok=True, duplicate=True)
        c.execute("INSERT INTO webhook_events VALUES(?,?,?)", (ev.get("event_id"), ev.get("type"), now()))
    if ev.get("type") in ("payment.created", "payment.updated"):
        pid = ev["data"]["object"]["payment"]["id"]
        # Never trust the webhook body for money: re-read the payment from Square.
        apply_payment(square_call("GET", "/v2/payments/" + pid)["payment"])
    return jsonify(ok=True)


# Product catalog + seller admin (separate database), and optionally the sales app itself.
import catalog  # noqa: E402

catalog.init_app(app, static_dir=cfg("SERVE_STATIC"))


# ---------------------------------------------------------------- manual Zelle payments (seller admin)
# MMM Sales has no connection to Zelle or any bank. A seller logs a Zelle transfer a customer
# says they sent; it shows as pending and is NOT spendable. Credit is added only when a signed-in
# seller checks their own bank/Zelle app and marks it received, and only once (ledger ref is unique).
ZELLE_STATES = {"pending": "REPORTED", "received": "RECEIVED", "not_received": "NOT_RECEIVED"}


def _seller():
    return catalog.require()


def _parse_cents(v):
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    try:
        s = str(v).strip().replace("$", "").replace(",", "")
        if not s or not all(ch.isdigit() or ch == "." for ch in s) or s.count(".") > 1:
            return None
        whole, _, frac = s.partition(".")
        if len(frac) > 2:
            return None
        return int(whole or "0") * 100 + int((frac + "00")[:2])
    except (TypeError, ValueError):
        return None


def _ref_key(ref):
    k = "".join(ch for ch in (ref or "").upper() if ch.isalnum())
    return k or None


def _customer_brief(cid):
    r = db().execute("SELECT id,name,email,business_name FROM customers WHERE id=?", (cid,)).fetchone()
    if not r:
        return None
    avail, pending = balances(cid)
    return dict(id=r["id"], name=r["name"], email=r["email"] or "", business=r["business_name"] or "",
                availableCents=avail, pendingCents=pending)


def _manual_json(r):
    names = {}
    for k in ("reported_by", "decided_by"):
        if r[k]:
            a = catalog.cdb().execute("SELECT name FROM admins WHERE id=?", (r[k],)).fetchone()
            names[k] = a["name"] if a else "?"
    cust = db().execute("SELECT name,email FROM customers WHERE id=?", (r["customer_id"],)).fetchone()
    return dict(id=r["id"], method="Zelle", customerId=r["customer_id"],
                customerName=cust["name"] if cust else "?", customerEmail=(cust["email"] if cust else "") or "",
                amountCents=r["amount_cents"], reference=r["reference"] or "", senderName=r["sender_name"] or "",
                note=r["note"] or "", status={v: k for k, v in ZELLE_STATES.items()}[r["status"]],
                reportedAt=r["reported_at"], reportedBy=names.get("reported_by", ""),
                decidedAt=r["decided_at"], decidedBy=names.get("decided_by", ""), decisionNote=r["decision_note"] or "")


@app.get("/api/admin/customers")
def admin_customers():
    s, e = _seller()
    if e:
        return e
    q = (request.args.get("q") or "").strip().lower()[:80]
    like = "%" + q.replace("%", "").replace("_", "") + "%"
    rows = db().execute("SELECT id FROM customers WHERE lower(name) LIKE ? OR lower(COALESCE(email,'')) LIKE ? OR lower(COALESCE(business_name,'')) LIKE ? OR id=? "
                        "ORDER BY name COLLATE NOCASE LIMIT 30", (like, like, like, q)).fetchall()
    return jsonify(customers=[_customer_brief(r["id"]) for r in rows], testMode=env() != "production")


@app.get("/api/admin/zelle")
def admin_zelle_list():
    s, e = _seller()
    if e:
        return e
    st = ZELLE_STATES.get(request.args.get("status", "pending"), "REPORTED")
    rows = db().execute("SELECT * FROM manual_payments WHERE status=? ORDER BY reported_at DESC LIMIT 100", (st,)).fetchall()
    counts = {k: db().execute("SELECT COUNT(*) FROM manual_payments WHERE status=?", (v,)).fetchone()[0]
              for k, v in ZELLE_STATES.items()}
    return jsonify(payments=[_manual_json(r) for r in rows], counts=counts, testMode=env() != "production")


@app.post("/api/admin/zelle")
def admin_zelle_log():
    """Log a Zelle payment as pending. This never adds spendable credit."""
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body()
    if b is None:
        return err("Bad request")
    cid = str(b.get("customerId") or "")
    if not db().execute("SELECT 1 FROM customers WHERE id=?", (cid,)).fetchone():
        return err("Pick the customer this payment is from.")
    amount = _parse_cents(b.get("amount", b.get("amountCents")))
    if amount is None or amount <= 0:
        return err("Enter the amount, like 25.00.")
    if amount > max_cents():
        return err("That's more than $%.2f. Split it or check the amount." % (max_cents() / 100))
    ref = str(b.get("reference") or "").strip()[:80]
    sender = str(b.get("senderName") or "").strip()[:80]
    note = str(b.get("note") or "").strip()[:300]
    key = str(b.get("idempotencyKey") or "")
    if not (8 <= len(key) <= 64):
        return err("This page is out of date. Reload and try again.")
    mid = "zel_" + uuid.uuid4().hex[:16]
    with tx() as c:
        same = c.execute("SELECT * FROM manual_payments WHERE idempotency_key=?", (key,)).fetchone()
        if same:  # double tap on "Log": return the one already saved
            return jsonify(payment=_manual_json(same), duplicate=True, customer=_customer_brief(same["customer_id"]))
        rk = _ref_key(ref)
        if rk:
            dup = c.execute("SELECT * FROM manual_payments WHERE method='zelle' AND reference_key=?", (rk,)).fetchone()
            if dup:
                d = _manual_json(dup)
                return err("Zelle reference %s is already logged for %s ($%.2f, %s)." % (
                    ref, d["customerName"], d["amountCents"] / 100, d["status"].replace("_", " ")), 409)
        c.execute("INSERT INTO manual_payments(id,customer_id,method,amount_cents,reference,reference_key,sender_name,note,"
                  "status,idempotency_key,reported_by,reported_at,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (mid, cid, "zelle", amount, ref or None, rk, sender or None, note or None, "REPORTED", key,
                   s["admin_id"], now(), now()))
    catalog.audit(s["admin_id"], "zelle_logged", "%s %s %d" % (mid, cid, amount))
    r = db().execute("SELECT * FROM manual_payments WHERE id=?", (mid,)).fetchone()
    return jsonify(payment=_manual_json(r), duplicate=False, customer=_customer_brief(cid)), 201


@app.post("/api/admin/zelle/<mid>/received")
def admin_zelle_received(mid):
    """Seller confirms they saw the money in their own bank/Zelle app. Credits once."""
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body() or {}
    if b.get("confirm") is not True:
        return err("Confirm that you saw this payment in your bank or Zelle app.")
    with tx() as c:
        r = c.execute("SELECT * FROM manual_payments WHERE id=?", (mid,)).fetchone()
        if not r:
            return err("Not found", 404)
        if _parse_cents(b.get("amountCents")) != r["amount_cents"]:
            return err("The amount changed. Reload and check it again.", 409)
        if r["status"] == "RECEIVED":
            dup = True
        elif r["status"] != "REPORTED":
            return err("This payment was marked not received. Log it again if it shows up.", 409)
        else:
            dup = False
            c.execute("INSERT OR IGNORE INTO ledger(customer_id,delta_cents,kind,ref,note,created) VALUES(?,?,?,?,?,?)",
                      (r["customer_id"], r["amount_cents"], "zelle", "zelle:" + mid,
                       "Zelle payment" + (" " + r["reference"] if r["reference"] else "") + ", checked by seller", now()))
            c.execute("UPDATE manual_payments SET status='RECEIVED', decided_by=?, decided_at=?, updated=? "
                      "WHERE id=? AND status='REPORTED'", (s["admin_id"], now(), now(), mid))
    if not dup:
        catalog.audit(s["admin_id"], "zelle_received", "%s %s %d" % (mid, r["customer_id"], r["amount_cents"]))
    r = db().execute("SELECT * FROM manual_payments WHERE id=?", (mid,)).fetchone()
    return jsonify(payment=_manual_json(r), duplicate=dup, customer=_customer_brief(r["customer_id"]))


@app.post("/api/admin/zelle/<mid>/not-received")
def admin_zelle_not_received(mid):
    """Close a pending Zelle entry that never arrived. Adds nothing."""
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body() or {}
    reason = str(b.get("reason") or "").strip()[:200]
    with tx() as c:
        r = c.execute("SELECT * FROM manual_payments WHERE id=?", (mid,)).fetchone()
        if not r:
            return err("Not found", 404)
        if r["status"] == "RECEIVED":
            return err("This one is already marked received and added to the customer's balance.", 409)
        changed = r["status"] == "REPORTED"
        if changed:
            c.execute("UPDATE manual_payments SET status='NOT_RECEIVED', reference_key=NULL, decided_by=?, decided_at=?, decision_note=?, updated=? "
                      "WHERE id=? AND status='REPORTED'", (s["admin_id"], now(), reason or None, now(), mid))
    if changed:
        catalog.audit(s["admin_id"], "zelle_not_received", "%s %s %d" % (mid, r["customer_id"], r["amount_cents"]))
    r = db().execute("SELECT * FROM manual_payments WHERE id=?", (mid,)).fetchone()
    return jsonify(payment=_manual_json(r), duplicate=not changed, customer=_customer_brief(r["customer_id"]))


# ---------------------------------------------------------------- Plaid Sandbox bank feed (read-only)
# Suggestions only: the seller still decides and taps "Mark received". Nothing here adds credit.
import plaid_sandbox  # noqa: E402

plaid_sandbox.init_app(app)

# Web push alerts for new items (shop) and seller-only test alerts.
import push  # noqa: E402

push.init_app(app)

# Estimated shipping (quotes only; never buys labels or moves money). See shipping.py.
import shipping  # noqa: E402

shipping.init_app(app, db, current_customer)


@app.get("/api/admin/zelle/<mid>/bank-matches")
def admin_zelle_bank_matches(mid):
    s, e = plaid_sandbox.seller()
    if e:
        return e
    r = db().execute("SELECT * FROM manual_payments WHERE id=?", (mid,)).fetchone()
    if not r:
        return err("Not found", 404)
    words = {w for w in "".join(ch if ch.isalnum() else " " for ch in (r["sender_name"] or "").lower()).split()
             if len(w) > 2}
    out = []
    for t in plaid_sandbox.incoming(days=30, limit=500):
        if t["amountCents"] != r["amount_cents"]:
            continue
        text = (t["name"] + " " + t["merchant"]).lower()
        key = r["reference_key"] or ""
        reasons = ["same amount"]
        if words and any(w in text for w in words):
            reasons.append("sender name appears")
        if key and key.lower() in "".join(ch for ch in text if ch.isalnum()):
            reasons.append("confirmation number appears")
        out.append(dict(t, reasons=reasons))
    out.sort(key=lambda m: -len(m["reasons"]))
    return jsonify(matches=out[:10], environment="sandbox",
                   note="Suggestions from Sandbox test data. Check your bank yourself before marking received.")


# Community: upcoming items/plans with hearts and comments (signed-up customers only), private
# questions and ideas with seller alerts, seller business links. See community.py.
import community  # noqa: E402

community.init_app(app, current_customer)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(cfg("PORT", "5005")))
