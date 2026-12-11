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
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(cfg("WALLET_DB", "wallet.sqlite3"), isolation_level=None, timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
        g.db.executescript(SCHEMA)
    return g.db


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
    name = (b.get("name") or "").strip()[:80]
    if not name:
        return err("Name is required")
    token = secrets.token_urlsafe(32)
    cid = "cus_" + uuid.uuid4().hex[:16]
    db().execute("INSERT INTO customers(id,token_hash,name,email,created) VALUES(?,?,?,?,?)",
                 (cid, hash_token(token), name, (b.get("email") or "").strip()[:120], now()))
    return jsonify(id=cid, token=token, name=name), 201


def wallet_json(cust):
    avail, pending = balances(cust["id"])
    c = db()
    tops = [dict(r) for r in c.execute("SELECT id,amount_cents,method,status,error,created,updated FROM topups WHERE customer_id=? ORDER BY created DESC LIMIT 20", (cust["id"],))]
    hist = [dict(r) for r in c.execute("SELECT delta_cents,kind,note,created FROM ledger WHERE customer_id=? ORDER BY id DESC LIMIT 50", (cust["id"],))]
    return dict(customer={"id": cust["id"], "name": cust["name"]}, availableCents=avail,
                pendingCents=pending, topups=tops, history=hist)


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


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(cfg("PORT", "5005")))
