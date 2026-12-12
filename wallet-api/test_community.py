"""Offline tests for the community area. Run: python3 -m pytest -q test_community.py"""
import io
import os
import tempfile

from test_catalog import APP, H, make_seller, photo_bytes  # noqa: F401  (sets up the test databases)

os.environ.setdefault("VAPID_KEY_FILE", os.path.join(tempfile.mkdtemp(), "vapid.pem"))
import community  # noqa: E402
import push  # noqa: E402

SENT = []


def fake_transport(endpoint, headers, body):
    SENT.append(endpoint)
    return 201, ""



def customer(c, first="Ana", last="Lopez", biz=""):
    r = c.post("/api/customers", json={"firstName": first, "lastName": last, "email": first.lower() + "@example.com",
                                        "businessName": biz, "nameConfirmed": True})
    assert r.status_code == 201
    return {"Authorization": "Bearer " + r.json["token"]}


def seller(c, email):
    csrf, _, _ = make_seller(c, email=email)
    return H(csrf)


def test_public_view_and_registered_only_actions():
    c = APP.test_client()
    s = seller(c, "comm1@example.com")
    # anonymous cannot use seller routes
    assert APP.test_client().get("/api/admin/community").status_code == 401
    assert APP.test_client().post("/api/admin/community/posts", json={"kind": "plan", "title": "x"}).status_code == 401
    # missing CSRF refused
    assert c.post("/api/admin/community/posts", json={"kind": "plan", "title": "x"}).status_code == 403
    r = c.post("/api/admin/community/posts", headers=s, json={"kind": "item", "title": "Castle ornament", "body": "Glow", "when": "Spring", "status": "draft"})
    assert r.status_code == 201
    pid = r.json["post"]["id"]
    anon = APP.test_client()
    assert anon.get("/api/community").json["posts"] == []  # drafts hidden
    assert c.put("/api/admin/community/posts/" + pid, headers=s, json={"status": "published"}).status_code == 200
    j = anon.get("/api/community").json
    assert [p["title"] for p in j["posts"]] == ["Castle ornament"] and j["me"]["signedIn"] is False
    # not signed up: no heart, no comment
    assert anon.post("/api/community/posts/%s/heart" % pid, json={"on": True}).status_code == 401
    assert anon.post("/api/community/posts/%s/comments" % pid, json={"body": "hi", "agree": True}).status_code == 401
    assert anon.post("/api/community/ideas", json={"body": "more castles", "agree": True}).status_code == 401
    assert anon.post("/api/community/posts/%s/heart" % pid, headers={"Authorization": "Bearer nope"}).status_code == 401
    a = customer(anon)
    r = anon.post("/api/community/posts/%s/heart" % pid, headers=a, json={"on": True})
    assert r.json == {"hearted": True, "hearts": 1}
    assert anon.post("/api/community/posts/%s/heart" % pid, headers=a, json={"on": True}).json["hearts"] == 1  # once per person
    b = customer(anon, "Bo", "Smith", "Bo's Bows")
    assert anon.post("/api/community/posts/%s/heart" % pid, headers=b, json={"on": True}).json["hearts"] == 2
    assert anon.post("/api/community/posts/%s/heart" % pid, headers=b, json={"on": False}).json == {"hearted": False, "hearts": 1}
    # comments: guidelines, length, links
    assert anon.post("/api/community/posts/%s/comments" % pid, headers=a, json={"body": "Love it"}).status_code == 400
    assert anon.post("/api/community/posts/%s/comments" % pid, headers=a, json={"body": "x" * 281, "agree": True}).status_code == 400
    assert anon.post("/api/community/posts/%s/comments" % pid, headers=a, json={"body": "buy https://a.com https://b.com", "agree": True}).status_code == 400
    r = anon.post("/api/community/posts/%s/comments" % pid, headers=a, json={"body": "<b>Love</b> it\u202e", "agree": True})
    assert r.status_code == 201
    cm = r.json["post"]["comments"][0]
    assert cm["author"] == "Ana L." and cm["body"] == "<b>Love</b> it" and cm["mine"] is True
    assert anon.post("/api/community/posts/%s/comments" % pid, headers=a, json={"body": "<b>Love</b> it", "agree": True}).status_code == 409
    r = anon.post("/api/community/posts/%s/comments" % pid, headers=b, json={"body": "Want two", "agree": True})
    assert r.json["post"]["comments"][1]["author"] == "Bo S. \u00b7 Bo's Bows"
    pub = APP.test_client().get("/api/community").json["posts"][0]
    assert "email" not in str(pub) and "example.com" not in str(pub) and pub["hearts"] == 1
    # someone else can't delete my comment; I can
    assert anon.delete("/api/community/comments/" + cm["id"], headers=b).status_code == 404
    assert anon.delete("/api/community/comments/" + cm["id"], headers=a).status_code == 200
    # seller hides a comment
    other = r.json["post"]["comments"][-1]["id"]
    assert c.post("/api/admin/community/comments/" + other, headers=s, json={"hidden": True}).status_code == 200
    assert APP.test_client().get("/api/community").json["posts"][0]["comments"] == []
    adm = c.get("/api/admin/community").json
    assert adm["posts"][0]["comments"][0]["hidden"] is True


def test_comment_rate_limit():
    c = APP.test_client()
    s = seller(c, "comm2@example.com")
    pid = c.post("/api/admin/community/posts", headers=s, json={"kind": "plan", "title": "Market day", "status": "published"}).json["post"]["id"]
    a = customer(c, "Cy", "Ray")
    codes = [c.post("/api/community/posts/%s/comments" % pid, headers=a, json={"body": "note %d" % i, "agree": True}).status_code for i in range(12)]
    assert codes[:10] == [201] * 10 and codes[10] == 429


def test_ideas_private_reply_feature_and_seller_alert(monkeypatch):
    c = APP.test_client()
    s = seller(c, "comm3@example.com")
    # link the seller's phone the same way the Alerts screen does
    from test_push import Phone
    ph = Phone()
    assert c.post("/api/admin/push/link", headers=s, json={"subscription": ph.sub()}).status_code == 200
    # a shopper's phone (not linked) must not get seller alerts
    shopper = Phone()
    monkeypatch.setattr(push, "transport", fake_transport)
    assert APP.test_client().post("/api/push/subscribe", json={"subscription": shopper.sub()}).status_code == 200
    cust = APP.test_client()
    a = customer(cust, "Dee", "Fox")
    assert cust.post("/api/community/ideas", headers=a, json={"body": "More castles"}).status_code == 400  # guidelines
    assert cust.post("/api/community/ideas", headers=a, json={"body": "More castles", "agree": True, "website": "spam"}).status_code == 400
    SENT.clear()
    r = cust.post("/api/community/ideas", headers=a, data={"topic": "make", "title": "My bows", "body": "I make hair bows", "agree": "true",
                                                            "mayFeature": "true", "photo": (io.BytesIO(photo_bytes(exif_gps=True)), "b.jpg")},
                  content_type="multipart/form-data")
    assert r.status_code == 201, r.json
    assert r.json["sellerAlerted"] == 1 and SENT == [ph.endpoint]
    iid = r.json["id"]
    r = cust.post("/api/community/ideas", headers=a, json={"topic": "question", "body": "Do you ship to Canada?", "agree": True})
    assert r.status_code == 201
    qid = r.json["id"]
    # private: not in the public feed
    assert "hair bows" not in str(APP.test_client().get("/api/community").json)
    # other customer can't read it
    b = customer(cust, "Eve", "Gray")
    assert cust.get("/api/community/mine", headers=b).json["ideas"] == []
    adm = c.get("/api/admin/community").json
    mine = {i["id"]: i for i in adm["ideas"]}
    assert mine[iid]["email"] == "dee@example.com" and mine[iid]["photo"].startswith("/community-media/")
    photo = mine[iid]["photo"]
    assert APP.test_client().get(photo).status_code == 404  # private until featured and published
    assert c.get(photo).status_code == 200
    # reply shows to the customer
    assert c.post("/api/admin/community/ideas/" + qid, headers=s, json={"reply": "Yes, we do."}).json["idea"]["status"] == "answered"
    got = {i["id"]: i for i in cust.get("/api/community/mine", headers=a).json["ideas"]}
    assert got[qid]["reply"] == "Yes, we do." and got[qid]["status"] == "answered"
    # feature: only with consent, as a draft first
    assert c.post("/api/admin/community/ideas/%s/feature" % qid, headers=s).status_code == 403
    r = c.post("/api/admin/community/ideas/%s/feature" % iid, headers=s)
    assert r.status_code == 201 and r.json["post"]["status"] == "draft" and r.json["post"]["credit"] == "Dee F."
    pid = r.json["post"]["id"]
    assert c.put("/api/admin/community/posts/" + pid, headers=s, json={"status": "published"}).status_code == 200
    assert APP.test_client().get(photo).status_code == 200


def test_business_links_validation():
    c = APP.test_client()
    s = seller(c, "comm4@example.com")
    for bad in ("javascript:alert(1)", "http://whatnot.com/x", "https://user:pw@x.com", "whatnot.com/user", "https://x"):
        assert c.post("/api/admin/community/links", headers=s, json={"url": bad}).status_code == 400, bad
    r = c.post("/api/admin/community/links", headers=s, json={"url": "https://www.whatnot.com/user/example", "label": ""})
    assert r.status_code == 201
    link = r.json["business"]["links"][0]
    assert link["label"] == "Whatnot" and link["platform"] == "whatnot"
    assert c.post("/api/admin/community/links", headers=s, json={"url": "https://www.whatnot.com/user/example"}).status_code == 409
    assert c.put("/api/admin/community/business", headers=s, json={"about": "Family run"}).json["business"]["about"] == "Family run"
    pub = APP.test_client().get("/api/community").json["business"]
    assert pub["about"] == "Family run" and pub["links"][0]["url"] == "https://www.whatnot.com/user/example"
    assert c.delete("/api/admin/community/links/" + link["id"], headers=s).json["business"]["links"] == []
