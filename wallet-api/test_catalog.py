"""Offline tests for the product catalog and seller admin. Run: python3 -m pytest -q"""
import io
import os
import re
import tempfile

os.environ.setdefault("SQUARE_ENV", "mock")
os.environ.setdefault("WALLET_DB", tempfile.mktemp(suffix=".sqlite3"))
os.environ.update(CATALOG_DB=tempfile.mktemp(suffix=".sqlite3"), MEDIA_DIR=tempfile.mkdtemp(),
                  COOKIE_SECURE="no", REQUIRE_2FA="yes",
                  SERVE_STATIC=os.path.join(os.path.dirname(__file__), "..", "sales"))
import app as wallet  # noqa: E402
import catalog  # noqa: E402
import totp  # noqa: E402
from PIL import Image  # noqa: E402

APP = wallet.app
PW = "correct horse battery"


def client():
    return APP.test_client()


def invite():
    return catalog.make_invite(catalog.connect(), "test", 1)


def photo_bytes(fmt="JPEG", size=(900, 600), exif_gps=False):
    img = Image.new("RGB", size, (200, 40, 120))
    buf = io.BytesIO()
    kw = {}
    if exif_gps:
        ex = Image.Exif()
        ex[0x010F] = "TestPhoneMaker"
        ex[0x8825] = {1: "N", 2: (28.0, 33.0, 0.0)}
        kw["exif"] = ex
    img.save(buf, fmt, **kw)
    return buf.getvalue()


def make_seller(c, email="seller@example.com", enroll=True):
    r = c.post("/api/admin/setup", json={"token": invite(), "name": "Ben", "email": email, "password": PW})
    assert r.status_code == 201, r.json
    assert r.json["stage"] == "enroll"
    csrf = r.json["csrf"]
    if not enroll:
        return csrf, None, None
    r = c.post("/api/admin/2fa/setup", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and r.json["qrSvg"].lstrip().startswith("<")
    secret = r.json["secret"]
    r = c.post("/api/admin/2fa/confirm", headers={"X-CSRF-Token": csrf},
               json={"code": totp.code_at(secret, totp.current_step())})
    assert r.status_code == 200 and r.json["stage"] == "full"
    assert len(r.json["recoveryCodes"]) == 10
    return r.json["csrf"], secret, r.json["recoveryCodes"]


def H(csrf):
    return {"X-CSRF-Token": csrf}


def test_totp_rfc6238_vectors():
    import base64
    s = base64.b32encode(b"12345678901234567890").decode()
    # RFC 6238 appendix B (SHA-1), last 6 digits
    assert totp.code_at(s, 59 // 30) == "287082"
    assert totp.code_at(s, 1111111109 // 30) == "081804"
    assert totp.code_at(s, 20000000000 // 30) == "353130"


def test_admin_routes_reject_anonymous():
    c = client()
    for method, path in [("get", "/api/admin/products"), ("post", "/api/admin/products"),
                         ("patch", "/api/admin/products/prd_x"), ("post", "/api/admin/products/prd_x/images"),
                         ("delete", "/api/admin/products/prd_x/images/img_x"), ("post", "/api/admin/2fa/setup"),
                         ("post", "/api/admin/password"), ("get", "/api/admin/me")]:
        r = getattr(c, method)(path, json={})
        assert r.status_code == 401, (method, path, r.status_code)
    # A made-up cookie doesn't help
    c.set_cookie(catalog.COOKIE, "forged-token")
    assert c.get("/api/admin/products").status_code == 401


def test_no_public_signup():
    c = client()
    r = c.post("/api/admin/setup", json={"name": "X", "email": "x@example.com", "password": PW})
    assert r.status_code == 400
    r = c.post("/api/admin/setup", json={"token": "guess", "name": "X", "email": "x@example.com", "password": PW})
    assert r.status_code == 400


def test_invite_works_once_and_rejects_weak_password():
    tok = invite()
    c = client()
    r = c.post("/api/admin/setup", json={"token": tok, "name": "A", "email": "a@example.com", "password": "short"})
    assert r.status_code == 400 and "10 characters" in r.json["error"]
    assert client().post("/api/admin/setup", json={"token": tok, "name": "A", "email": "a@example.com", "password": PW}).status_code == 201
    assert client().post("/api/admin/setup", json={"token": tok, "name": "B", "email": "b@example.com", "password": PW}).status_code == 400
    # password is stored hashed with scrypt, never in plain text
    row = catalog.connect().execute("SELECT pw_hash FROM admins WHERE email='a@example.com'").fetchone()
    assert row[0].startswith("scrypt:") and PW not in row[0]


def test_two_factor_is_required_before_managing():
    c = client()
    csrf, _, _ = make_seller(c, "pending2fa@example.com", enroll=False)
    r = c.post("/api/admin/products", headers=H(csrf), json={"type": "regular", "title": "X", "status": "draft"})
    assert r.status_code == 403 and r.json["stage"] == "enroll"
    # signing in again with the password alone still isn't enough
    c2 = client()
    r = c2.post("/api/admin/login", json={"email": "pending2fa@example.com", "password": PW})
    assert r.status_code == 200 and r.json["stage"] == "enroll"
    assert c2.get("/api/admin/products").status_code == 403


def test_login_with_password_then_code():
    c = client()
    _, secret, codes = make_seller(c, "login@example.com")
    c2 = client()
    assert c2.post("/api/admin/login", json={"email": "login@example.com", "password": "wrong password!!"}).status_code == 401
    assert c2.post("/api/admin/login", json={"email": "nobody@example.com", "password": PW}).status_code == 401
    r = c2.post("/api/admin/login", json={"email": "login@example.com", "password": PW})
    assert r.status_code == 200 and r.json["stage"] == "mfa"
    csrf = r.json["csrf"]
    assert c2.get("/api/admin/products").status_code == 403  # password alone: not in
    assert c2.post("/api/admin/login/verify", headers=H(csrf), json={"code": "000000"}).status_code == 401
    # the code that enrolment already used can't be used again
    used = totp.code_at(secret, totp.current_step())
    r = c2.post("/api/admin/login/verify", headers=H(csrf), json={"code": used})
    assert r.status_code == 401
    # a recovery code works once
    r = c2.post("/api/admin/login/verify", headers=H(csrf), json={"code": codes[0]})
    assert r.status_code == 200 and r.json["stage"] == "full" and r.json["usedRecoveryCode"]
    assert r.json["recoveryCodesLeft"] == 9
    assert c2.get("/api/admin/products").status_code == 200
    c3 = client()
    csrf3 = c3.post("/api/admin/login", json={"email": "login@example.com", "password": PW}).json["csrf"]
    assert c3.post("/api/admin/login/verify", headers=H(csrf3), json={"code": codes[0]}).status_code == 401
    # next time window's code works
    nxt = totp.code_at(secret, totp.current_step() + 1)
    assert c3.post("/api/admin/login/verify", headers=H(csrf3), json={"code": nxt}).status_code == 200


def test_wrong_codes_lock_out():
    c = client()
    make_seller(c, "lock@example.com")
    c2 = client()
    csrf = c2.post("/api/admin/login", json={"email": "lock@example.com", "password": PW}).json["csrf"]
    for _ in range(catalog.MAX_FAIL_ACCOUNT):
        assert c2.post("/api/admin/login/verify", headers=H(csrf), json={"code": "111111"}).status_code == 401
    assert c2.post("/api/admin/login/verify", headers=H(csrf), json={"code": "111111"}).status_code == 429


def test_password_guessing_locks_out():
    c = client()
    make_seller(c, "guess@example.com", enroll=False)
    for _ in range(catalog.MAX_FAIL_ACCOUNT):
        assert client().post("/api/admin/login", json={"email": "guess@example.com", "password": "nope nope nope"}).status_code == 401
    assert client().post("/api/admin/login", json={"email": "guess@example.com", "password": PW}).status_code == 429


def test_csrf_and_cross_site_requests_refused():
    c = client()
    csrf, _, _ = make_seller(c, "csrf@example.com")
    body = {"type": "regular", "title": "X", "status": "draft"}
    assert c.post("/api/admin/products", json=body).status_code == 403
    assert c.post("/api/admin/products", headers=H("wrong"), json=body).status_code == 403
    r = c.post("/api/admin/products", headers={**H(csrf), "Origin": "https://evil.example"}, json=body)
    assert r.status_code == 403
    assert c.post("/api/admin/products", headers={**H(csrf), "Origin": "http://localhost"}, json=body).status_code == 201


def test_create_upload_publish_and_public_catalog():
    c = client()
    csrf, _, _ = make_seller(c, "maker@example.com")
    r = c.post("/api/admin/products", headers=H(csrf), json={
        "type": "preorder", "title": "Castle night-light", "description": "6 inch, <b>pink</b>",
        "price": "24.99", "priceNote": "+ shipping", "options": "Pink, blue", "qty": "12",
        "closes": "2026-12-20", "status": "draft"})
    assert r.status_code == 201, r.json
    p = r.json
    assert p["priceCents"] == 2499 and p["status"] == "draft"
    pid = p["id"]
    # drafts aren't public
    assert all(i["id"] != pid for i in client().get("/api/catalog").json["items"])

    # upload a phone photo with GPS data: it's re-saved as a clean JPEG
    raw = photo_bytes(exif_gps=True, size=(3000, 2000))
    assert b"TestPhoneMaker" in raw
    r = c.post("/api/admin/products/%s/images" % pid, headers=H(csrf),
               data={"photo": (io.BytesIO(raw), "IMG_0001.jpg")}, content_type="multipart/form-data")
    assert r.status_code == 201, r.json
    img = r.json["images"][0]
    assert img["width"] == 1600 and img["height"] == 1067
    stored = open(os.path.join(os.environ["MEDIA_DIR"], img["url"].rsplit("/", 1)[1]), "rb").read()
    assert b"TestPhoneMaker" not in stored and Image.open(io.BytesIO(stored)).getexif().get(0x8825) is None
    # a PNG works too
    r = c.post("/api/admin/products/%s/images" % pid, headers=H(csrf),
               data={"photo": (io.BytesIO(photo_bytes("PNG")), "x.png")}, content_type="multipart/form-data")
    assert r.status_code == 201 and len(r.json["images"]) == 2

    # draft photo isn't visible to the public, but is to the signed-in seller
    assert client().get(img["url"]).status_code == 404
    assert c.get(img["url"]).status_code == 200

    r = c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"status": "published"})
    assert r.status_code == 200 and r.json["status"] == "published"
    pub = client().get("/api/catalog").json["items"]
    item = next(i for i in pub if i["id"] == pid)
    assert item["title"] == "Castle night-light" and item["price"] == "$24.99 + shipping"
    assert item["closes"] == "2026-12-20" and item["qty"] == 12 and len(item["images"]) == 2
    assert "status" not in item and "created_by" not in item
    r = client().get(img["url"])
    assert r.status_code == 200 and r.mimetype == "image/jpeg"

    # reorder (make the PNG the cover), remove one, archive hides it again
    imgs = next(i for i in c.get("/api/admin/products").json["items"] if i["id"] == pid)["images"]
    r = c.post("/api/admin/products/%s/images/order" % pid, headers=H(csrf), json={"ids": [imgs[1]["id"], imgs[0]["id"]]})
    assert r.status_code == 200 and r.json["images"][0]["id"] == imgs[1]["id"]
    r = c.delete("/api/admin/products/%s/images/%s" % (pid, imgs[0]["id"]), headers=H(csrf))
    assert r.status_code == 200 and len(r.json["images"]) == 1
    assert client().get(imgs[0]["url"]).status_code == 404
    c.patch("/api/admin/products/" + pid, headers=H(csrf), json={"status": "archived"})
    assert all(i["id"] != pid for i in client().get("/api/catalog").json["items"])


def r_json(r):
    return r.json


def test_bad_uploads_refused():
    c = client()
    csrf, _, _ = make_seller(c, "uploads@example.com")
    pid = c.post("/api/admin/products", headers=H(csrf), json={"type": "regular", "title": "Mug", "status": "draft"}).json["id"]
    up = lambda data, name: c.post("/api/admin/products/%s/images" % pid, headers=H(csrf),
                                   data={"photo": (io.BytesIO(data), name)}, content_type="multipart/form-data")
    assert up(b"<script>alert(1)</script>", "evil.jpg").status_code == 415
    assert up(b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "x.svg").status_code == 415
    assert up(b"%PDF-1.4 fake", "doc.pdf").status_code == 415
    assert up(photo_bytes()[:200], "broken.jpg").status_code == 415
    big = c.post("/api/admin/products/%s/images" % pid, headers=H(csrf),
                 data={"photo": (io.BytesIO(b"0" * (catalog.MAX_UPLOAD + 300 * 1024)), "big.jpg")},
                 content_type="multipart/form-data")
    assert big.status_code == 413
    # anonymous upload refused
    r = client().post("/api/admin/products/%s/images" % pid, data={"photo": (io.BytesIO(photo_bytes()), "a.jpg")},
                      content_type="multipart/form-data")
    assert r.status_code == 401
    for _ in range(catalog.MAX_PHOTOS):
        assert up(photo_bytes(size=(50, 50)), "ok.jpg").status_code == 201
    assert up(photo_bytes(size=(50, 50)), "ok.jpg").status_code == 400
    # path tricks on the media route
    assert client().get("/media/../catalog.py").status_code == 404
    assert client().get("/media/%2e%2e%2fapp.py").status_code == 404


def test_validation():
    c = client()
    csrf, _, _ = make_seller(c, "valid@example.com")
    post = lambda b: c.post("/api/admin/products", headers=H(csrf), json=b)
    assert post({"type": "weird", "title": "X"}).status_code == 400
    assert post({"type": "regular", "title": ""}).status_code == 400
    assert post({"type": "regular", "title": "X", "price": "abc"}).status_code == 400
    assert post({"type": "regular", "title": "X", "qty": "-3"}).status_code == 400
    assert post({"type": "regular", "title": "X", "closes": "2026-13-45"}).status_code == 400
    assert post({"type": "regular", "title": "X", "status": "published", "price": "$1,200.50"}).json["priceCents"] == 120050


def test_persists_across_restart():
    c = client()
    csrf, _, _ = make_seller(c, "persist@example.com")
    pid = c.post("/api/admin/products", headers=H(csrf), json={"type": "clearance", "title": "Closet tote", "status": "published"}).json["id"]
    # new connection to the same database file = what a server restart sees
    row = catalog.connect().execute("SELECT title,status FROM products WHERE id=?", (pid,)).fetchone()
    assert tuple(row) == ("Closet tote", "published")


def test_logout_and_disabled_account():
    c = client()
    csrf, _, _ = make_seller(c, "bye@example.com")
    assert c.post("/api/admin/logout").status_code == 200
    assert c.get("/api/admin/products").status_code == 401
    c2 = client()
    csrf2, _, _ = make_seller(c2, "disabled@example.com")
    db = catalog.connect()
    db.execute("UPDATE admins SET active=0 WHERE email='disabled@example.com'")
    assert c2.get("/api/admin/products").status_code == 401


def test_cookie_flags_and_headers():
    c = client()
    r = c.post("/api/admin/setup", json={"token": invite(), "name": "C", "email": "cookie@example.com", "password": PW})
    sc = r.headers.get("Set-Cookie")
    assert "HttpOnly" in sc and "SameSite=Strict" in sc
    assert r.headers["Cache-Control"] == "no-store"
    r = c.get("/sales/admin.html")
    assert r.status_code == 200 and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert c.get("/sales/index.html").status_code == 200
    assert c.get("/sales/../wallet-api/app.py").status_code == 404


def test_wallet_still_isolated():
    # catalog tables live in their own database file, not in the wallet ledger
    import sqlite3
    w = sqlite3.connect(os.environ["WALLET_DB"])
    names = {r[0] for r in w.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not names & {"admins", "products", "sessions", "images"}
    assert os.environ["WALLET_DB"] != os.environ["CATALOG_DB"]


def _mp4(seconds, brand=b"isom", timescale=1000):
    box = lambda t, p: (8 + len(p)).to_bytes(4, "big") + t + p
    mvhd = box(b"mvhd", b"\x00\x00\x00\x00" + b"\x00" * 8 + timescale.to_bytes(4, "big") + int(seconds * timescale).to_bytes(4, "big") + b"\x00" * 80)
    return box(b"ftyp", brand + b"\x00\x00\x02\x00" + brand) + box(b"moov", mvhd) + box(b"mdat", b"\x00" * 2048)


def test_video_upload_limits_and_access():
    c = client()
    csrf, _, _ = make_seller(c, email="video@example.com")
    pid = c.post("/api/admin/products", headers=H(csrf), json={"type": "regular", "title": "Vid item", "status": "draft"}).json["id"]
    up = lambda data, name="v.mp4": c.post("/api/admin/products/%s/video" % pid, headers=H(csrf),
                                          data={"video": (io.BytesIO(data), name)}, content_type="multipart/form-data")
    assert up(b"<script>alert(1)</script>").status_code == 415
    assert up(photo_bytes(), "x.jpg").status_code == 415
    assert up(_mp4(75)).status_code == 415
    assert up(b"\x00" * (catalog.MAX_VIDEO_BYTES + 10)).status_code == 413
    assert client().post("/api/admin/products/%s/video" % pid, data={"video": (io.BytesIO(_mp4(5)), "v.mp4")},
                         content_type="multipart/form-data").status_code == 401
    r = up(_mp4(12.5, brand=b"qt  "), "clip.mov")
    assert r.status_code == 201, r.json
    v = r.json["video"]
    assert v["type"] == "video/quicktime" and v["url"].endswith(".mov") and v["seconds"] == 12.5
    assert up(_mp4(5)).status_code == 400  # one per item
    # draft video hidden from the public, visible to the seller
    assert client().get(v["url"]).status_code == 404
    r = c.get(v["url"], headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and r.headers["Content-Type"] == "video/quicktime" and len(r.data) == 100
    c.patch("/api/admin/products/%s" % pid, headers=H(csrf), json={"status": "published"})
    item = next(i for i in client().get("/api/catalog").json["items"] if i["id"] == pid)
    assert item["video"]["url"] == v["url"]
    assert client().get(v["url"]).status_code == 200
    r = c.delete("/api/admin/products/%s/video/%s" % (pid, v["id"]), headers=H(csrf))
    assert r.status_code == 200 and r.json["video"] is None
    assert client().get(v["url"]).status_code == 404
