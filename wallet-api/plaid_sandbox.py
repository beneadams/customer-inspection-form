"""Plaid **Sandbox** bank feed for the MMM Sales seller admin (read-only, server-side only).

Purpose: let a signed-in seller see incoming bank transactions (e.g. Zelle credits) so a pending
Zelle entry can be checked against the bank feed. It NEVER moves money and NEVER credits a wallet
on its own: a seller still taps "Mark received" on the Zelle screen.

Safety rules built in:
- Sandbox only. The API host is fixed to https://sandbox.plaid.com; PLAID_ENV must be "sandbox".
  There is no code path that talks to Plaid production or development.
- PLAID_CLIENT_ID / PLAID_SECRET come from the server environment only. They are never returned
  by any route, never logged, and never sent to the browser. Access tokens stay in PLAID_DB.
- Every route needs a fully signed-in seller (password + authenticator) and, for changes, the
  CSRF token, except /api/plaid/health which needs the staff key and returns only ok/not ok.

Environment: PLAID_ENV=sandbox, PLAID_CLIENT_ID, PLAID_SECRET, PLAID_DB (default plaid.sqlite3).
"""
import hmac
import json
import os
import sqlite3
import time
import urllib.error
import urllib.request

from flask import Blueprint, g, jsonify, request

import catalog

bp = Blueprint("plaid_sandbox", __name__)

SANDBOX_HOST = "https://sandbox.plaid.com"
SANDBOX_INSTITUTION = "ins_109508"  # Plaid's "First Platypus Bank" test bank
SECRET_FIELDS = ("secret", "client_id", "access_token", "public_token")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plaid_items(
  item_id TEXT PRIMARY KEY, access_token TEXT NOT NULL, institution TEXT, cursor TEXT,
  created INTEGER NOT NULL, created_by INTEGER, last_sync INTEGER, removed INTEGER);
CREATE TABLE IF NOT EXISTS plaid_transactions(
  transaction_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, account_id TEXT,
  amount_cents INTEGER NOT NULL, iso_currency TEXT, date TEXT, name TEXT, merchant TEXT,
  pending INTEGER, raw_category TEXT, updated INTEGER NOT NULL);
"""


class PlaidError(Exception):
    def __init__(self, status, code, message=""):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


def cfg(name, default=None):
    return os.environ.get(name, default)


def configured():
    return cfg("PLAID_ENV") == "sandbox" and bool(cfg("PLAID_CLIENT_ID")) and bool(cfg("PLAID_SECRET"))


def _http_post(url, body):
    """Real HTTP transport. Tests replace `transport`."""
    req = urllib.request.Request(url, method="POST", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Plaid-Version": "2020-09-14"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return 200, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


transport = _http_post


def call(path, body=None, client_id=None, secret=None):
    """POST to Plaid Sandbox. Errors carry only Plaid's error code, never request bodies."""
    if cfg("PLAID_ENV", "sandbox") != "sandbox":
        raise PlaidError(403, "NOT_SANDBOX", "This build only talks to Plaid Sandbox.")
    cid = client_id or cfg("PLAID_CLIENT_ID")
    sec = secret or cfg("PLAID_SECRET")
    if not cid or not sec:
        raise PlaidError(503, "NOT_CONFIGURED", "Plaid Sandbox keys are not set on the server.")
    payload = dict(body or {}, client_id=cid, secret=sec)
    try:
        status, data = transport(SANDBOX_HOST + path, payload)
    except (urllib.error.URLError, OSError, TimeoutError):
        raise PlaidError(502, "UNREACHABLE", "Could not reach Plaid Sandbox.")
    if status != 200 or "error_code" in data and data.get("error_code"):
        raise PlaidError(status if status != 200 else 400, str(data.get("error_code") or "HTTP_%d" % status),
                         str(data.get("display_message") or data.get("error_message") or "")[:200])
    return data


# ---------------------------------------------------------------- storage
def pdb():
    if "plaid_db" not in g:
        g.plaid_db = sqlite3.connect(cfg("PLAID_DB", "plaid.sqlite3"), isolation_level=None, timeout=10)
        g.plaid_db.row_factory = sqlite3.Row
        g.plaid_db.executescript(SCHEMA)
    return g.plaid_db


@bp.teardown_app_request
def _close(_e):
    c = g.pop("plaid_db", None)
    if c is not None:
        c.close()


def err(msg, status=400, **extra):
    return jsonify(dict(error=msg, **extra)), status


def plaid_err(e):
    return err(e.message or "Plaid Sandbox request failed", e.status if e.status >= 400 else 502, code=e.code)


def seller():
    s, e = catalog.require()
    if e:
        return None, e
    if not configured():
        return None, err("The Plaid Sandbox bank feed isn't set up on this server yet.", 503, code="NOT_CONFIGURED")
    return s, None


def to_cents(amount):
    return int(round(float(amount) * 100))


def store_item(access_token, item_id, admin_id, institution):
    pdb().execute("INSERT OR REPLACE INTO plaid_items(item_id,access_token,institution,cursor,created,created_by) "
                  "VALUES(?,?,?,NULL,?,?)", (item_id, access_token, institution, int(time.time()), admin_id))


def item_json(r):
    n = pdb().execute("SELECT COUNT(*) FROM plaid_transactions WHERE item_id=?", (r["item_id"],)).fetchone()[0]
    return dict(itemId=r["item_id"], institution=r["institution"] or "", lastSync=r["last_sync"], transactions=n)


def sync_item(r, max_pages=10):
    """Pull new/changed/removed transactions with /transactions/sync. Returns counts."""
    cursor, added, modified, removed = r["cursor"], 0, 0, 0
    for _ in range(max_pages):
        body = {"access_token": r["access_token"], "count": 250}
        if cursor:
            body["cursor"] = cursor
        d = call("/transactions/sync", body)
        c = pdb()
        for t in d.get("added", []) + d.get("modified", []):
            c.execute("INSERT OR REPLACE INTO plaid_transactions(transaction_id,item_id,account_id,amount_cents,"
                      "iso_currency,date,name,merchant,pending,raw_category,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (t["transaction_id"], r["item_id"], t.get("account_id"), to_cents(t.get("amount", 0)),
                       t.get("iso_currency_code"), t.get("date"), (t.get("name") or "")[:200],
                       (t.get("merchant_name") or "")[:200], 1 if t.get("pending") else 0,
                       json.dumps((t.get("personal_finance_category") or {}).get("primary") or ""), int(time.time())))
        for t in d.get("removed", []):
            c.execute("DELETE FROM plaid_transactions WHERE transaction_id=?", (t.get("transaction_id"),))
        added += len(d.get("added", []))
        modified += len(d.get("modified", []))
        removed += len(d.get("removed", []))
        cursor = d.get("next_cursor") or cursor
        if not d.get("has_more"):
            break
    pdb().execute("UPDATE plaid_items SET cursor=?, last_sync=? WHERE item_id=?", (cursor, int(time.time()), r["item_id"]))
    return dict(added=added, modified=modified, removed=removed)


def incoming(days=30, limit=100):
    """Money IN (Plaid uses negative amounts for credits), newest first. Amounts as positive cents."""
    since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
    rows = pdb().execute("SELECT * FROM plaid_transactions WHERE amount_cents < 0 AND date >= ? "
                         "ORDER BY date DESC, transaction_id LIMIT ?", (since, limit)).fetchall()
    return [dict(id=r["transaction_id"], amountCents=-r["amount_cents"], date=r["date"], name=r["name"],
                 merchant=r["merchant"], pending=bool(r["pending"])) for r in rows]


# ---------------------------------------------------------------- routes (seller only)
@bp.get("/api/admin/plaid/status")
def status():
    s, e = catalog.require()
    if e:
        return e
    items = []
    if configured():
        items = [item_json(r) for r in pdb().execute("SELECT * FROM plaid_items WHERE removed IS NULL ORDER BY created")]
    return jsonify(configured=configured(), environment="sandbox", items=items,
                   note="Sandbox test data only. Not connected to any real bank. Never adds store credit by itself.")


@bp.post("/api/admin/plaid/link-token")
def link_token():
    """Short-lived Link token for opening Plaid Link (Sandbox) in the seller's browser."""
    s, e = seller()
    if e:
        return e
    try:
        d = call("/link/token/create", {"client_name": "MMM Sales", "language": "en", "country_codes": ["US"],
                                        "products": ["transactions"],
                                        "user": {"client_user_id": "seller-%s" % s["admin_id"]}})
    except PlaidError as x:
        return plaid_err(x)
    return jsonify(linkToken=d["link_token"], expiration=d.get("expiration"))


@bp.post("/api/admin/plaid/exchange")
def exchange():
    """Trade the public_token from Plaid Link for an access token kept on the server."""
    s, e = seller()
    if e:
        return e
    b = request.get_json(silent=True) or {}
    pt = str(b.get("publicToken") or "")
    if not pt.startswith("public-sandbox-"):
        return err("That isn't a Plaid Sandbox token.", 400)
    try:
        d = call("/item/public_token/exchange", {"public_token": pt})
    except PlaidError as x:
        return plaid_err(x)
    store_item(d["access_token"], d["item_id"], s["admin_id"], str(b.get("institution") or "")[:80] or None)
    catalog.audit(s["admin_id"], "plaid_link", d["item_id"])
    return jsonify(item=item_json(pdb().execute("SELECT * FROM plaid_items WHERE item_id=?", (d["item_id"],)).fetchone())), 201


@bp.post("/api/admin/plaid/sandbox-item")
def sandbox_item():
    """Create a Plaid test bank (First Platypus Bank) without the Link screen."""
    s, e = seller()
    if e:
        return e
    try:
        pt = call("/sandbox/public_token/create", {"institution_id": SANDBOX_INSTITUTION,
                                                    "initial_products": ["transactions"]})["public_token"]
        d = call("/item/public_token/exchange", {"public_token": pt})
    except PlaidError as x:
        return plaid_err(x)
    store_item(d["access_token"], d["item_id"], s["admin_id"], "First Platypus Bank (Plaid test bank)")
    catalog.audit(s["admin_id"], "plaid_sandbox_item", d["item_id"])
    return jsonify(item=item_json(pdb().execute("SELECT * FROM plaid_items WHERE item_id=?", (d["item_id"],)).fetchone())), 201


@bp.post("/api/admin/plaid/sync")
def sync():
    s, e = seller()
    if e:
        return e
    out = []
    for r in pdb().execute("SELECT * FROM plaid_items WHERE removed IS NULL").fetchall():
        try:
            out.append(dict(itemId=r["item_id"], **sync_item(r)))
        except PlaidError as x:
            out.append(dict(itemId=r["item_id"], error=x.code))
    return jsonify(results=out)


@bp.get("/api/admin/plaid/incoming")
def incoming_route():
    s, e = seller()
    if e:
        return e
    try:
        days = max(1, min(int(request.args.get("days", 30)), 90))
    except ValueError:
        days = 30
    return jsonify(transactions=incoming(days), environment="sandbox")


@bp.post("/api/admin/plaid/items/<item_id>/remove")
def remove_item(item_id):
    s, e = seller()
    if e:
        return e
    r = pdb().execute("SELECT * FROM plaid_items WHERE item_id=? AND removed IS NULL", (item_id,)).fetchone()
    if not r:
        return err("Not found", 404)
    try:
        call("/item/remove", {"access_token": r["access_token"]})
    except PlaidError as x:
        if x.code != "ITEM_NOT_FOUND":
            return plaid_err(x)
    c = pdb()
    c.execute("UPDATE plaid_items SET removed=?, access_token='' WHERE item_id=?", (int(time.time()), item_id))
    c.execute("DELETE FROM plaid_transactions WHERE item_id=?", (item_id,))
    catalog.audit(s["admin_id"], "plaid_remove", item_id)
    return jsonify(ok=True)


@bp.get("/api/plaid/health")
def health():
    """Staff-key check that the server can reach Plaid Sandbox with its keys. Returns ok/code only."""
    key = cfg("STAFF_KEY")
    if not key or not hmac.compare_digest(request.headers.get("X-Staff-Key", ""), key):
        return err("Forbidden", 403)
    if not configured():
        return jsonify(ok=False, code="NOT_CONFIGURED", environment="sandbox")
    try:
        d = call("/institutions/get_by_id", {"institution_id": SANDBOX_INSTITUTION, "country_codes": ["US"]})
    except PlaidError as x:
        return jsonify(ok=False, code=x.code, environment="sandbox")
    return jsonify(ok=True, environment="sandbox", institution=(d.get("institution") or {}).get("name", ""))


def init_app(app):
    app.register_blueprint(bp)


# ---------------------------------------------------------------- command-line Sandbox check (CI)
def sandbox_check(wait_seconds=90):
    """End-to-end check against the real Plaid Sandbox using env keys. Prints counts only.

    Creates a test item at First Platypus Bank, exchanges it, syncs transactions, then removes it.
    """
    if not configured():
        print("Plaid Sandbox check: keys missing (need PLAID_ENV=sandbox, PLAID_CLIENT_ID, PLAID_SECRET)")
        return 2
    access = None
    try:
        inst = call("/institutions/get_by_id", {"institution_id": SANDBOX_INSTITUTION, "country_codes": ["US"]})
        print("1/4 keys accepted by Plaid Sandbox; test bank:", (inst.get("institution") or {}).get("name"))
        pt = call("/sandbox/public_token/create", {"institution_id": SANDBOX_INSTITUTION,
                                                    "initial_products": ["transactions"]})["public_token"]
        access = call("/item/public_token/exchange", {"public_token": pt})["access_token"]
        print("2/4 test bank item created and exchanged (token kept in memory only)")
        cursor, total, credits, deadline = None, 0, 0, time.time() + wait_seconds
        while True:
            body = {"access_token": access, "count": 250}
            if cursor:
                body["cursor"] = cursor
            d = call("/transactions/sync", body)
            total += len(d.get("added", []))
            credits += sum(1 for t in d.get("added", []) if float(t.get("amount", 0)) < 0)
            cursor = d.get("next_cursor") or cursor
            if d.get("has_more"):
                continue
            if total or time.time() > deadline:
                break
            time.sleep(5)
        print("3/4 transactions synced: %d total, %d incoming credits" % (total, credits))
        return 0 if total else 1
    except PlaidError as x:
        print("Plaid Sandbox check failed: %s (HTTP %s)" % (x.code, x.status))
        return 1
    finally:
        if access:
            try:
                call("/item/remove", {"access_token": access})
                print("4/4 test bank item removed")
            except PlaidError as x:
                print("4/4 could not remove test item: %s" % x.code)


if __name__ == "__main__":
    import sys
    sys.exit(sandbox_check())
