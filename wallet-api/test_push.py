"""Offline tests for web push alerts. Run: python3 -m pytest -q

No network: the push transport is replaced by a recorder. Payload encryption is checked by
decrypting with the independent http_ece library when it is installed (pip install http-ece).
"""
import base64
import json
import os
import stat
import tempfile

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from test_catalog import APP, H, make_seller  # noqa: F401  (sets up the test databases)

os.environ["VAPID_KEY_FILE"] = os.path.join(tempfile.mkdtemp(), "vapid.pem")
import catalog  # noqa: E402
import push  # noqa: E402

ORIGIN = {"Origin": "http://localhost"}
SENT = []
REPLY = {"status": 201}


def fake_transport(endpoint, headers, body):
    SENT.append((endpoint, headers, body))
    return REPLY["status"], ""


push.transport = fake_transport


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class Phone:
    """A pretend browser push subscription with its own private key, like a real phone has."""
    n = 0

    def __init__(self, host="web.push.apple.com"):
        Phone.n += 1
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)
        self.endpoint = "https://%s/QG%d-%s" % (host, Phone.n, os.urandom(6).hex())

    def sub(self):
        pub = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return {"endpoint": self.endpoint, "keys": {"p256dh": b64u(pub), "auth": b64u(self.auth)}}

    def decrypt(self, body):
        http_ece = pytest.importorskip("http_ece")
        return json.loads(http_ece.decrypt(body, private_key=self.key, auth_secret=self.auth, version="aes128gcm"))


def sent_to(phone):
    return [s for s in SENT if s[0] == phone.endpoint]


def subscribe(c, phone, headers=ORIGIN):
    return c.post("/api/push/subscribe", headers=headers, json={"subscription": phone.sub()})


@pytest.fixture(autouse=True)
def _reset():
    SENT.clear()
    REPLY["status"] = 201
    c = catalog.connect()
    push_tables = c.execute("SELECT name FROM sqlite_master WHERE name LIKE 'push_%'").fetchall()
    if push_tables:
        c.execute("DELETE FROM push_subscriptions")
    c.execute("DELETE FROM failures WHERE k LIKE 'push-%'")
    yield


def seller_client(email):
    c = APP.test_client()
    csrf, _s, _r = make_seller(c, email=email)
    return c, csrf


# ---------------------------------------------------------------- crypto
def test_encryption_decrypts_with_independent_library():
    p = Phone()
    sub = p.sub()
    body = push.encrypt(b'{"title":"hi"}', push.unb64u(sub["keys"]["p256dh"]), p.auth)
    assert p.decrypt(body) == {"title": "hi"}
    # header: 16-byte salt, record size 4096, 65-byte sender key
    assert int.from_bytes(body[16:20], "big") == 4096 and body[20] == 65 and body[21] == 4


def test_vapid_header_is_signed_by_served_public_key():
    c = APP.test_client()
    pub = c.get("/api/push/key").json["publicKey"]
    hdr = push.vapid_header("https://web.push.apple.com/abc")
    t = hdr.split("t=")[1].split(",")[0]
    k = hdr.split("k=")[1]
    assert k == pub
    h, cl, sig = t.split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    claims = json.loads(pad(cl))
    assert claims["aud"] == "https://web.push.apple.com" and claims["sub"].startswith(("https://", "mailto:"))
    raw = pad(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pad(pub))
    key.verify(der, (h + "." + cl).encode(), ec.ECDSA(hashes.SHA256()))  # raises if wrong


def test_private_key_file_is_private_and_never_served():
    c = APP.test_client()
    r = c.get("/api/push/key")
    assert set(r.json) == {"publicKey"}
    mode = stat.S_IMODE(os.stat(os.environ["VAPID_KEY_FILE"]).st_mode)
    assert mode == 0o600
    pem = open(os.environ["VAPID_KEY_FILE"]).read()
    secret_b64 = pem.split("-----")[2].strip().replace("\n", "")[:40]
    for path in ("/api/push/key", "/api/catalog", "/sales/index.html", "/sales/sw.js"):
        assert secret_b64 not in c.get(path).get_data(as_text=True)


# ---------------------------------------------------------------- endpoint validation (SSRF)
@pytest.mark.parametrize("ep", [
    "http://web.push.apple.com/x", "https://web.push.apple.com:8443/x", "https://user:pw@web.push.apple.com/x",
    "https://web.push.apple.com.evil.example/x", "https://evilpush.apple.com.example/x", "https://push.apple.com/x",
    "https://127.0.0.1/x", "https://localhost/x", "https://169.254.169.254/latest", "https://fcm.googleapis.com/",
    "https://mmmsales.pythonanywhere.com/api/admin/products", "file:///etc/passwd", "https://web.push.apple.com/a b",
    "https://fcm.googleapis.com/" + "x" * 1100, 42, None])
def test_bad_endpoints_refused(ep):
    assert not push.endpoint_ok(ep)


@pytest.mark.parametrize("ep", ["https://web.push.apple.com/QGabc", "https://fcm.googleapis.com/fcm/send/abc:def",
                                "https://updates.push.services.mozilla.com/wpush/v2/abc",
                                "https://wns2-par02p.notify.windows.com/w/?token=abc"])
def test_real_push_services_accepted(ep):
    assert push.endpoint_ok(ep)


def test_redirects_are_not_followed():
    assert any(isinstance(h, push._NoRedirect) for h in push._opener.handlers)


# ---------------------------------------------------------------- shop subscribe
def test_subscribe_checks_origin_keys_and_dedupes():
    c = APP.test_client()
    p = Phone()
    assert subscribe(c, p, {"Origin": "https://evil.example"}).status_code == 403
    bad = p.sub()
    bad["keys"]["p256dh"] = b64u(b"\x04" + b"\x01" * 64)  # not a point on the curve
    assert c.post("/api/push/subscribe", headers=ORIGIN, json={"subscription": bad}).status_code == 400
    bad = p.sub()
    bad["keys"]["auth"] = b64u(b"short")
    assert c.post("/api/push/subscribe", headers=ORIGIN, json={"subscription": bad}).status_code == 400
    bad = p.sub()
    bad["endpoint"] = "https://evil.example/x"
    assert c.post("/api/push/subscribe", headers=ORIGIN, json={"subscription": bad}).status_code == 400
    r = subscribe(c, p)
    assert r.status_code == 200 and r.json == {"ok": True, "created": True}
    r = subscribe(c, p)
    assert r.status_code == 200 and r.json["created"] is False
    assert catalog.connect().execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 1
    # the reply never echoes keys or endpoints
    assert p.endpoint not in r.get_data(as_text=True)


def test_subscribe_rate_limited_per_ip():
    c = APP.test_client()
    codes = [subscribe(c, Phone()).status_code for _ in range(push.SUB_PER_IP_HOUR + 2)]
    assert codes[:push.SUB_PER_IP_HOUR] == [200] * push.SUB_PER_IP_HOUR and codes[-1] == 429


def test_unsubscribe_removes():
    c = APP.test_client()
    p = Phone()
    subscribe(c, p)
    c.post("/api/push/unsubscribe", headers=ORIGIN, json={"endpoint": p.endpoint})
    assert catalog.connect().execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0] == 0


# ---------------------------------------------------------------- seller test alert
def test_seller_routes_need_full_sign_in_and_csrf():
    anon = APP.test_client()
    for path in ("/api/admin/push/test", "/api/admin/push/link", "/api/admin/push/unlink/sub_x"):
        assert anon.post(path, json={}).status_code == 401
    assert anon.get("/api/admin/push/status").status_code == 401
    c, csrf = seller_client("pushcsrf@example.com")
    assert c.post("/api/admin/push/test", json={}).status_code == 403
    assert c.post("/api/admin/push/test", headers={"Origin": "https://evil.example", **H(csrf)}, json={}).status_code == 403


def test_test_alert_goes_only_to_sellers_own_phone():
    customer, mine, other_sellers = Phone(), Phone(), Phone("fcm.googleapis.com")
    subscribe(APP.test_client(), customer)
    c, csrf = seller_client("pushtest@example.com")
    r = c.post("/api/admin/push/test", headers=H(csrf), json={})
    assert r.status_code == 409 and r.json["code"] == "NO_DEVICE" and not SENT
    r = c.post("/api/admin/push/link", headers=H(csrf), json={"subscription": mine.sub()})
    assert r.status_code == 200 and len(r.json["myDevices"]) == 1
    c2, csrf2 = seller_client("pushother@example.com")
    c2.post("/api/admin/push/link", headers=H(csrf2), json={"subscription": other_sellers.sub()})
    r = c.post("/api/admin/push/test", headers=H(csrf), json={})
    assert r.status_code == 200 and r.json["accepted"] == 1
    assert len(SENT) == 1 and sent_to(mine) and not sent_to(customer) and not sent_to(other_sellers)
    ep, headers, body = SENT[0]
    assert headers["Content-Encoding"] == "aes128gcm" and headers["TTL"] == "600"
    assert headers["Authorization"].startswith("vapid t=")
    msg = mine.decrypt(body)
    assert msg["title"] == "TEST: New preorder" and msg["test"] is True
    # too soon for another
    assert c.post("/api/admin/push/test", headers=H(csrf), json={}).status_code == 429
    st = c.get("/api/admin/push/status").json
    assert st["subscribers"] == 3 and [d["id"] for d in st["myDevices"]] == [r.json["myDevices"][0]["id"]]
    assert "endpoint" not in json.dumps(st) and mine.endpoint not in json.dumps(st)


def test_gone_subscription_is_removed_other_errors_kept():
    c, csrf = seller_client("pushgone@example.com")
    p = Phone()
    c.post("/api/admin/push/link", headers=H(csrf), json={"subscription": p.sub()})
    REPLY["status"] = 500
    r = c.post("/api/admin/push/test", headers=H(csrf), json={})
    assert r.json["accepted"] == 0 and r.json["myDevices"][0]["lastError"].startswith("500")
    catalog.connect().execute("DELETE FROM failures WHERE k LIKE 'push-test:%'")
    REPLY["status"] = 410
    r = c.post("/api/admin/push/test", headers=H(csrf), json={})
    assert r.json["results"][0]["removed"] is True and r.json["myDevices"] == []


# ---------------------------------------------------------------- new item alerts
def test_publish_alerts_once_and_never_for_drafts_or_edits():
    a, b = Phone(), Phone("fcm.googleapis.com")
    subscribe(APP.test_client(), a)
    subscribe(APP.test_client(), b)
    c, csrf = seller_client("pushpub@example.com")
    # draft: nothing
    r = c.post("/api/admin/products", headers=H(csrf), json={"type": "preorder", "title": "Castle charm", "status": "draft",
                                                             "description": "Pink and gold"})
    pid = r.json["id"]
    c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"title": "Castle charm, May"})
    assert SENT == []
    # publish: one alert per phone
    r = c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"status": "published"})
    assert r.json["alerted"] == {"devices": 2, "accepted": 2}
    assert len(sent_to(a)) == 1 and len(sent_to(b)) == 1
    msg = a.decrypt(sent_to(a)[0][2])
    assert msg["title"] == "New preorder: Castle charm, May" and msg["tag"] == pid and msg["body"] == "Pink and gold"
    # edit a live item, publish again, archive and re-publish: no more alerts
    c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"price": "12.00"})
    c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"status": "published"})
    c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"status": "archived"})
    c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"status": "published"})
    assert len(SENT) == 2
    # created straight as published: alerts once
    r = c.post("/api/admin/products", headers=H(csrf), json={"type": "clearance", "title": "Closet ears", "status": "published"})
    assert r.status_code == 201 and r.json["alerted"]["devices"] == 2
    assert b.decrypt(sent_to(b)[-1][2])["title"] == "Closet clearance: Closet ears"
    assert len(SENT) == 4


def test_publish_still_works_when_push_service_fails():
    p = Phone()
    subscribe(APP.test_client(), p)
    c, csrf = seller_client("pushfail@example.com")
    REPLY["status"] = 0
    r = c.post("/api/admin/products", headers=H(csrf), json={"type": "regular", "title": "Lamp", "status": "published"})
    assert r.status_code == 201 and r.json["status"] == "published" and r.json["alerted"]["accepted"] == 0


def test_admin_shortcut_redirects():
    r = APP.test_client().get("/admin.html")
    assert r.status_code == 302 and r.headers["Location"] == "/sales/admin.html"
