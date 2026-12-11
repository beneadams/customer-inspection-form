"""Offline tests (SQUARE_ENV=mock) for the wallet ledger rules. Run: python3 -m pytest -q"""
import base64, hashlib, hmac, json, os, tempfile, uuid

os.environ.update(SQUARE_ENV="mock", STAFF_KEY="staff-test", SQUARE_WEBHOOK_SIGNATURE_KEY="whkey",
                  SQUARE_WEBHOOK_URL="https://example.test/webhooks/square",
                  WALLET_DB=tempfile.mktemp(suffix=".sqlite3"))
import app as wallet  # noqa: E402

C = wallet.app.test_client()
STAFF = {"X-Staff-Key": "staff-test"}
TERMS = wallet.TERMS_VERSION


def new_customer():
    r = C.post("/api/customers", json={"name": "Test Buyer", "email": "t@example.com"})
    assert r.status_code == 201
    return r.json["id"], {"Authorization": "Bearer " + r.json["token"]}


def topup(h, src="bnon:bank-nonce-ok", amount=2500, key=None):
    return C.post("/api/topups", headers=h, json={"sourceId": src, "amountCents": amount,
                  "idempotencyKey": key or uuid.uuid4().hex, "termsVersion": TERMS})


def settle_all():
    for p in wallet.MOCK.payments.values():
        p["_t"] -= 3600


def test_rules_before_paying():
    _, h = new_customer()
    assert C.get("/api/wallet").status_code == 401
    r = C.post("/api/topups", headers=h, json={"sourceId": "bnon:bank-nonce-ok", "amountCents": 2500,
               "idempotencyKey": uuid.uuid4().hex, "termsVersion": "old"})
    assert r.status_code == 400 and "terms" in r.json["error"]
    assert topup(h, amount=100).status_code == 400
    assert topup(h, amount=10_000_000).status_code == 400
    r = topup(h, src="cnon:card-nonce-ok")
    assert r.status_code == 422, "card-funded top-ups must stay off"


def test_ach_pending_is_not_spendable_then_credits_once():
    cid, h = new_customer()
    key = uuid.uuid4().hex
    r = topup(h, key=key)
    assert r.status_code == 201 and r.json["topup"]["status"] == "PENDING"
    assert r.json["wallet"]["availableCents"] == 0 and r.json["wallet"]["pendingCents"] == 2500
    # same request retried (double tap / network retry): no second payment
    r2 = topup(h, key=key)
    assert r2.json["topup"]["id"] == r.json["topup"]["id"]
    assert len([p for p in wallet.MOCK.payments.values() if p["reference_id"] == r.json["topup"]["id"]]) == 1
    # pending money can't be spent
    s = C.post("/api/spend", headers=STAFF, json={"customerId": cid, "amountCents": 500, "idempotencyKey": uuid.uuid4().hex})
    assert s.status_code == 409
    tid = r.json["topup"]["id"]
    assert C.post(f"/api/topups/{tid}/refresh", headers=h).json["availableCents"] == 0
    settle_all()
    w = C.post(f"/api/topups/{tid}/refresh", headers=h).json
    assert w["availableCents"] == 2500 and w["pendingCents"] == 0
    w = C.post(f"/api/topups/{tid}/refresh", headers=h).json
    assert w["availableCents"] == 2500, "refreshing twice must not credit twice"


def test_spend_idempotent_and_no_overspend():
    cid, h = new_customer()
    tid = topup(h, amount=2000).json["topup"]["id"]
    settle_all()
    C.post(f"/api/topups/{tid}/refresh", headers=h)
    assert C.post("/api/spend", json={"customerId": cid, "amountCents": 100, "idempotencyKey": "x" * 10}).status_code == 403
    key = uuid.uuid4().hex
    a = C.post("/api/spend", headers=STAFF, json={"customerId": cid, "amountCents": 1500, "idempotencyKey": key, "note": "Market sale"})
    b = C.post("/api/spend", headers=STAFF, json={"customerId": cid, "amountCents": 1500, "idempotencyKey": key})
    assert a.json["availableCents"] == 500 and b.json["duplicate"] and b.json["availableCents"] == 500
    c = C.post("/api/spend", headers=STAFF, json={"customerId": cid, "amountCents": 501, "idempotencyKey": uuid.uuid4().hex})
    assert c.status_code == 409 and c.json["availableCents"] == 500


def test_failed_bank_tokens_never_credit():
    _, h = new_customer()
    for src, code in wallet.MockSquare.FAIL.items():
        r = topup(h, src=src)
        assert r.status_code == 402 and r.json["code"] == code
    w = C.get("/api/wallet", headers=h).json
    assert w["availableCents"] == 0 and w["pendingCents"] == 0
    assert {t["status"] for t in w["topups"]} == {"FAILED"}


def sign(body):
    return base64.b64encode(hmac.new(b"whkey", b"https://example.test/webhooks/square" + body, hashlib.sha256).digest()).decode()


def test_webhook_signature_dedupe_and_return_reversal():
    cid, h = new_customer()
    r = topup(h, amount=3000)
    pid = wallet.db_pid = [p for p in wallet.MOCK.payments.values() if p["reference_id"] == r.json["topup"]["id"]][0]["id"]
    settle_all()
    body = json.dumps({"event_id": "ev1", "type": "payment.updated",
                       "data": {"object": {"payment": {"id": pid, "status": "COMPLETED"}}}}).encode()
    assert C.post("/webhooks/square", data=body, headers={"x-square-hmacsha256-signature": "forged"}).status_code == 403
    ok = C.post("/webhooks/square", data=body, headers={"x-square-hmacsha256-signature": sign(body)})
    assert ok.status_code == 200
    again = C.post("/webhooks/square", data=body, headers={"x-square-hmacsha256-signature": sign(body)})
    assert again.json["duplicate"]
    assert C.get("/api/wallet", headers=h).json["availableCents"] == 3000
    # bank returns the transfer after it was credited
    wallet.MOCK.payments[pid]["status"] = "FAILED"
    body2 = json.dumps({"event_id": "ev2", "type": "payment.updated",
                        "data": {"object": {"payment": {"id": pid}}}}).encode()
    C.post("/webhooks/square", data=body2, headers={"x-square-hmacsha256-signature": sign(body2)})
    w = C.get("/api/wallet", headers=h).json
    assert w["availableCents"] == 0 and w["history"][0]["kind"] == "reversal"


def test_reconcile_job():
    _, h = new_customer()
    topup(h, amount=1200)
    assert C.post("/api/reconcile").status_code == 403
    settle_all()
    r = C.post("/api/reconcile", headers=STAFF)
    assert "COMPLETED" in r.json["checked"].values()
    assert C.get("/api/wallet", headers=h).json["availableCents"] == 1200
