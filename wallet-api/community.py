"""Community area for the MMM Sales shop.

What it does
- Upcoming items and plans: the seller posts them (title, a few lines, an optional photo and an
  optional "when" like "Spring"). Anyone can look. Only signed-up customers (the wallet account
  token the shop already uses) can heart them or leave a short comment.
- Showcase: when a customer shares an idea or a photo of something they make and ticks "OK to
  feature", the seller can turn it into a showcase post. Nothing a customer sends is public until
  the seller chooses to publish it.
- Questions and ideas: signed-up customers send them privately to the shop. The seller reads them in
  the seller admin, can write a reply the customer sees in the shop, and gets an alert on the phones
  linked in the seller admin (Alerts) when a new one arrives.
- Business info: the seller adds a short "about" line and links (Whatnot, Instagram, and so on).
  The shop shows only what the seller typed; nothing is filled in automatically.

Safety rules
- Signing up is not proof of identity: the shop has no email check. Pages say "signed-up
  customers", never "verified".
- Public names are first name + last initial (plus the business name the customer gave), never emails.
- Every text is length-limited and stripped of control characters; the browser shows it as text only.
- Per-customer and per-device limits stop floods. Comments with more than one link are refused
  (the guidelines ask people not to use the community only to advertise).
- Seller routes use the seller admin sign-in (password + authenticator, CSRF token).
- Photos are re-saved as clean JPEGs (GPS and other metadata dropped) and served only when the post
  using them is published, or to a signed-in seller.
"""
import hashlib
import os
import re
import time
import uuid

from flask import Blueprint, jsonify, request, send_from_directory

import catalog

bp = Blueprint("community", __name__)
_wallet = {}

KINDS = {"item": "Upcoming item", "plan": "Plan", "showcase": "Community showcase"}
STATUSES = ("draft", "published", "archived")
TOPICS = {"idea": "Idea", "question": "Question", "make": "Something I make", "other": "Other"}
IDEA_STATES = ("new", "read", "answered", "archived")
MAX_COMMENT = 280
MAX_IDEA = 1000
MAX_LINKS = 20
MAX_POSTS = 300
MAX_PHOTO_UPLOAD = 12 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS community_posts(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('item','plan','showcase')),
  title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', when_text TEXT NOT NULL DEFAULT '',
  photo TEXT, credit TEXT NOT NULL DEFAULT '', idea_id TEXT,
  status TEXT NOT NULL CHECK(status IN ('draft','published','archived')),
  created INTEGER NOT NULL, updated INTEGER NOT NULL, published_at INTEGER, created_by TEXT);
CREATE TABLE IF NOT EXISTS community_hearts(
  post_id TEXT NOT NULL REFERENCES community_posts(id) ON DELETE CASCADE, customer_id TEXT NOT NULL,
  created INTEGER NOT NULL, PRIMARY KEY(post_id, customer_id));
CREATE TABLE IF NOT EXISTS community_comments(
  id TEXT PRIMARY KEY, post_id TEXT NOT NULL REFERENCES community_posts(id) ON DELETE CASCADE,
  customer_id TEXT NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL, created INTEGER NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS community_comments_post ON community_comments(post_id, created);
CREATE TABLE IF NOT EXISTS community_ideas(
  id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, author TEXT NOT NULL, author_name TEXT NOT NULL,
  author_email TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL,
  photo TEXT, may_feature INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK(status IN ('new','read','answered','archived')),
  reply TEXT, replied_at INTEGER, created INTEGER NOT NULL, alerted INTEGER);
CREATE INDEX IF NOT EXISTS community_ideas_customer ON community_ideas(customer_id, created);
CREATE TABLE IF NOT EXISTS business_profile(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS business_links(
  id TEXT PRIMARY KEY, label TEXT NOT NULL, url TEXT NOT NULL, sort INTEGER NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS community_rate(k TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS community_rate_k ON community_rate(k, at);
"""

# Only used to choose an icon for a link the seller typed. Never used to make up a link.
PLATFORMS = (("whatnot.com", "whatnot", "Whatnot"), ("instagram.com", "instagram", "Instagram"),
             ("facebook.com", "facebook", "Facebook"), ("fb.com", "facebook", "Facebook"),
             ("tiktok.com", "tiktok", "TikTok"), ("etsy.com", "etsy", "Etsy"),
             ("youtube.com", "youtube", "YouTube"), ("youtu.be", "youtube", "YouTube"),
             ("pinterest.com", "pinterest", "Pinterest"), ("x.com", "x", "X"), ("twitter.com", "x", "X"),
             ("threads.net", "threads", "Threads"))


def now():
    return int(time.time())


def db():
    c = catalog.cdb()
    if not getattr(c, "_community_ready", False):
        c.executescript(SCHEMA)
        try:
            c._community_ready = True
        except AttributeError:
            pass
    return c


err = catalog.err


# ---------------------------------------------------------------- helpers
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")


def clean_text(v, limit, multiline=True):
    if not isinstance(v, str):
        return ""
    s = _CTRL.sub("", v.replace("\r\n", "\n").replace("\r", "\n"))
    if multiline:
        s = "\n".join(" ".join(line.split()) for line in s.split("\n"))
        s = re.sub(r"\n{3,}", "\n\n", s).strip()
    else:
        s = " ".join(s.split())
    return s[:limit]


def link_count(s):
    return len(re.findall(r"(https?://|www\.|\b[a-z0-9-]+\.(com|net|org|shop|store|co|io|me|ly)\b)", s, re.I))


def clean_url(v):
    """Accept only a full https link the seller typed. Returns (url, error)."""
    from urllib.parse import urlsplit
    s = (v or "").strip() if isinstance(v, str) else ""
    if not s:
        return None, "Paste the full link, starting with https://"
    if len(s) > 300 or any(ch.isspace() for ch in s) or _CTRL.search(s):
        return None, "That link doesn't look right."
    try:
        u = urlsplit(s)
    except ValueError:
        return None, "That link doesn't look right."
    host = (u.hostname or "").lower()
    if u.scheme != "https":
        return None, "Use the full link, starting with https://"
    if not host or "." not in host or u.username or u.password or u.port not in (None, 443):
        return None, "That link doesn't look right."
    return s, None


def platform_of(url):
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    for dom, key, name in PLATFORMS:
        if host == dom or host.endswith("." + dom):
            return key, name
    return "web", "Website"


def rate_hit(k, limit, window):
    """True when the limit is already reached; otherwise records one use."""
    c = db()
    n = c.execute("SELECT COUNT(*) FROM community_rate WHERE k=? AND at>?", (k, now() - window)).fetchone()[0]
    if n >= limit:
        return True
    c.execute("INSERT INTO community_rate(k,at) VALUES(?,?)", (k, now()))
    if secrets_roll():
        c.execute("DELETE FROM community_rate WHERE at<?", (now() - 2 * 86400,))
    return False


def secrets_roll():
    return uuid.uuid4().int % 50 == 0


def ip_key():
    return hashlib.sha256(("mmm-community:" + catalog.client_ip()).encode()).hexdigest()[:24]


def customer():
    get = _wallet.get("customer")
    return get() if get else None


def _col(row, k):
    try:
        return row[k]
    except (IndexError, KeyError):
        return None


def public_name(cust):
    first = (_col(cust, "first_name") or "").strip()
    last = (_col(cust, "last_name") or "").strip()
    if not first:
        parts = (cust["name"] or "").split()
        first = parts[0] if parts else "Customer"
        last = parts[-1] if len(parts) > 1 else ""
    name = first[:30] + (" " + last[0].upper() + "." if last else "")
    biz = (_col(cust, "business_name") or "").strip()
    return (name + (" \u00b7 " + biz[:60] if biz else ""))[:100]


def save_photo(field="photo"):
    """Returns (file name or None, error response or None)."""
    f = request.files.get(field)
    if not f or not f.filename:
        return None, None
    raw = f.read(MAX_PHOTO_UPLOAD + 1)
    if len(raw) > MAX_PHOTO_UPLOAD:
        return None, err("That photo is too big (12 MB at most).", 413)
    try:
        data, _size = catalog.process_image(raw)
    except ValueError as x:
        return None, err(str(x), 415)
    name = uuid.uuid4().hex + ".jpg"
    path = os.path.join(catalog.media_dir(), "community")
    os.makedirs(path, exist_ok=True)
    full = os.path.join(path, name)
    with open(full + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(full + ".tmp", full)
    return name, None


def photo_url(name):
    return ("/community-media/" + name) if name else ""


def form_or_json():
    if request.is_json:
        b = request.get_json(silent=True)
        return b if isinstance(b, dict) else None
    return request.form.to_dict()


def truthy(v):
    return v is True or (isinstance(v, str) and v.lower() in ("1", "true", "yes", "on"))


# ---------------------------------------------------------------- JSON shapes
def post_json(r, me_id=None, admin=False):
    c = db()
    hearts = c.execute("SELECT COUNT(*) FROM community_hearts WHERE post_id=?", (r["id"],)).fetchone()[0]
    q = "SELECT * FROM community_comments WHERE post_id=?" + ("" if admin else " AND hidden=0") + " ORDER BY created DESC LIMIT 60"
    comments = []
    for m in reversed(c.execute(q, (r["id"],)).fetchall()):
        d = dict(id=m["id"], author=m["author"], body=m["body"], created=m["created"], mine=bool(me_id and m["customer_id"] == me_id))
        if admin:
            d.update(hidden=bool(m["hidden"]), customerId=m["customer_id"])
        comments.append(d)
    out = dict(id=r["id"], kind=r["kind"], kindLabel=KINDS[r["kind"]], title=r["title"], body=r["body"],
               when=r["when_text"], photo=photo_url(r["photo"]), credit=r["credit"], hearts=hearts,
               hearted=bool(me_id and c.execute("SELECT 1 FROM community_hearts WHERE post_id=? AND customer_id=?",
                                                (r["id"], me_id)).fetchone()),
               comments=comments, published=r["published_at"])
    if admin:
        out.update(status=r["status"], created=r["created"], updated=r["updated"], ideaId=r["idea_id"] or "")
    return out


def business_json():
    c = db()
    prof = {r["k"]: r["v"] for r in c.execute("SELECT k,v FROM business_profile")}
    links = []
    for r in c.execute("SELECT * FROM business_links ORDER BY sort, created"):
        key, name = platform_of(r["url"])
        links.append(dict(id=r["id"], label=r["label"], url=r["url"], platform=key, platformName=name))
    return dict(about=prof.get("about", ""), links=links)


def idea_json(r, admin=False):
    d = dict(id=r["id"], topic=r["topic"], topicLabel=TOPICS.get(r["topic"], "Other"), title=r["title"], body=r["body"],
             photo=photo_url(r["photo"]) if admin else bool(r["photo"]), mayFeature=bool(r["may_feature"]),
             created=r["created"], reply=r["reply"] or "", repliedAt=r["replied_at"],
             status=r["status"] if admin else ("answered" if r["reply"] else "sent"))
    if admin:
        featured = db().execute("SELECT id,status FROM community_posts WHERE idea_id=?", (r["id"],)).fetchone()
        d.update(author=r["author"], name=r["author_name"], email=r["author_email"], customerId=r["customer_id"],
                 alerted=r["alerted"], featuredPost=(dict(featured) if featured else None))
    return d


# ---------------------------------------------------------------- public routes
@bp.get("/api/community")
def community_home():
    cust = customer()
    me_id = cust["id"] if cust else None
    rows = db().execute("SELECT * FROM community_posts WHERE status='published' ORDER BY COALESCE(published_at,created) DESC LIMIT 100").fetchall()
    me = dict(signedIn=bool(cust), name=public_name(cust) if cust else "")
    resp = jsonify(posts=[post_json(r, me_id) for r in rows], business=business_json(), me=me,
                   limits=dict(comment=MAX_COMMENT, idea=MAX_IDEA))
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _need_customer():
    cust = customer()
    if not cust:
        return None, err("Sign up or sign in first. Only signed-up customers can do this.", 401, code="SIGN_IN")
    return cust, None


def _published_post(pid):
    return db().execute("SELECT * FROM community_posts WHERE id=? AND status='published'", (pid,)).fetchone()


@bp.post("/api/community/posts/<pid>/heart")
def heart(pid):
    cust, e = _need_customer()
    if e:
        return e
    p = _published_post(pid)
    if not p:
        return err("That post isn't available.", 404)
    b = catalog.json_body() or {}
    if rate_hit("heart:" + cust["id"], 120, 3600):
        return err("That's a lot of hearts. Try again in a little while.", 429)
    c = db()
    if b.get("on", True):
        c.execute("INSERT OR IGNORE INTO community_hearts(post_id,customer_id,created) VALUES(?,?,?)", (pid, cust["id"], now()))
    else:
        c.execute("DELETE FROM community_hearts WHERE post_id=? AND customer_id=?", (pid, cust["id"]))
    n = c.execute("SELECT COUNT(*) FROM community_hearts WHERE post_id=?", (pid,)).fetchone()[0]
    on = bool(c.execute("SELECT 1 FROM community_hearts WHERE post_id=? AND customer_id=?", (pid, cust["id"])).fetchone())
    return jsonify(hearted=on, hearts=n)


@bp.post("/api/community/posts/<pid>/comments")
def add_comment(pid):
    cust, e = _need_customer()
    if e:
        return e
    p = _published_post(pid)
    if not p:
        return err("That post isn't available.", 404)
    b = catalog.json_body()
    if b is None:
        return err("Bad request")
    if b.get("agree") is not True:
        return err("Please agree to the community guidelines first.")
    body = clean_text(b.get("body"), MAX_COMMENT + 1)
    if len(body) < 2:
        return err("Write a short comment first.")
    if len(body) > MAX_COMMENT:
        return err("Keep comments to %d characters." % MAX_COMMENT)
    if link_count(body) > 1:
        return err("Comments can have one link at most. The community is for sharing, not advertising.")
    c = db()
    if c.execute("SELECT 1 FROM community_comments WHERE post_id=? AND customer_id=? AND body=? AND created>?",
                 (pid, cust["id"], body, now() - 600)).fetchone():
        return err("You already posted that comment.", 409)
    if rate_hit("comment:" + cust["id"], 10, 3600) or rate_hit("comment-day:" + cust["id"], 40, 86400):
        return err("You've commented a lot. Try again later.", 429)
    if rate_hit("comment-ip:" + ip_key(), 30, 3600):
        return err("Too many comments from this device. Try again later.", 429)
    if c.execute("SELECT COUNT(*) FROM community_comments WHERE post_id=?", (pid,)).fetchone()[0] >= 2000:
        return err("Comments are full on this post.", 409)
    cid = "cm_" + uuid.uuid4().hex[:16]
    c.execute("INSERT INTO community_comments(id,post_id,customer_id,author,body,created) VALUES(?,?,?,?,?,?)",
              (cid, pid, cust["id"], public_name(cust), body, now()))
    return jsonify(post=post_json(_published_post(pid), cust["id"])), 201


@bp.delete("/api/community/comments/<cid>")
def delete_own_comment(cid):
    cust, e = _need_customer()
    if e:
        return e
    c = db()
    r = c.execute("SELECT post_id FROM community_comments WHERE id=? AND customer_id=?", (cid, cust["id"])).fetchone()
    if not r:
        return err("Not found", 404)
    c.execute("DELETE FROM community_comments WHERE id=?", (cid,))
    p = _published_post(r["post_id"])
    return jsonify(ok=True, post=post_json(p, cust["id"]) if p else None)


@bp.post("/api/community/ideas")
def add_idea():
    cust, e = _need_customer()
    if e:
        return e
    b = form_or_json()
    if b is None:
        return err("Bad request")
    if (b.get("website") or "").strip():  # hidden field people never see; bots fill it
        return err("Bad request")
    if not truthy(b.get("agree")):
        return err("Please agree to the community guidelines first.")
    topic = b.get("topic") if b.get("topic") in TOPICS else "idea"
    title = clean_text(b.get("title"), 80, multiline=False)
    body = clean_text(b.get("body"), MAX_IDEA + 1)
    if len(body) < 5:
        return err("Tell us a little more (a sentence is fine).")
    if len(body) > MAX_IDEA:
        return err("Keep it to %d characters." % MAX_IDEA)
    if link_count(body + " " + title) > 2:
        return err("Please include two links at most.")
    c = db()
    if c.execute("SELECT 1 FROM community_ideas WHERE customer_id=? AND body=? AND created>?",
                 (cust["id"], body, now() - 3600)).fetchone():
        return err("You already sent that one. We have it.", 409)
    if rate_hit("idea:" + cust["id"], 5, 3600) or rate_hit("idea-day:" + cust["id"], 15, 86400):
        return err("You've sent a lot today. Try again later.", 429)
    if rate_hit("idea-ip:" + ip_key(), 20, 3600):
        return err("Too many messages from this device. Try again later.", 429)
    photo, pe = save_photo()
    if pe:
        return pe
    iid = "idea_" + uuid.uuid4().hex[:16]
    c.execute("INSERT INTO community_ideas(id,customer_id,author,author_name,author_email,topic,title,body,photo,may_feature,status,created) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (iid, cust["id"], public_name(cust), (cust["name"] or "")[:80], (cust["email"] or "")[:120], topic, title, body,
               photo, 1 if truthy(b.get("mayFeature")) else 0, "new", now()))
    alerted = alert_seller(c.execute("SELECT * FROM community_ideas WHERE id=?", (iid,)).fetchone())
    return jsonify(ok=True, id=iid, idea=idea_json(c.execute("SELECT * FROM community_ideas WHERE id=?", (iid,)).fetchone()),
                   sellerAlerted=alerted), 201


@bp.get("/api/community/mine")
def my_ideas():
    cust, e = _need_customer()
    if e:
        return e
    rows = db().execute("SELECT * FROM community_ideas WHERE customer_id=? ORDER BY created DESC LIMIT 30", (cust["id"],)).fetchall()
    resp = jsonify(ideas=[idea_json(r) for r in rows])
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/community-media/<name>")
def media(name):
    if not re.fullmatch(r"[0-9a-f]{32}\.jpg", name):
        return err("Not found", 404)
    c = db()
    public = bool(c.execute("SELECT 1 FROM community_posts WHERE photo=? AND status='published'", (name,)).fetchone())
    if not public:
        s = catalog.load_session()
        if not s or s["stage"] != "full":
            return err("Not found", 404)
        known = c.execute("SELECT 1 FROM community_posts WHERE photo=? UNION SELECT 1 FROM community_ideas WHERE photo=?", (name, name)).fetchone()
        if not known:
            return err("Not found", 404)
    d = os.path.abspath(os.path.join(catalog.media_dir(), "community"))
    if not os.path.exists(os.path.join(d, name)):
        return err("Not found", 404)
    resp = send_from_directory(d, name, mimetype="image/jpeg", conditional=True)
    resp.headers["Cache-Control"] = "public, max-age=86400" if public else "private, no-store"
    return resp


# ---------------------------------------------------------------- seller alerts
def alert_seller(idea_row):
    """Alert the phones a seller linked in seller admin (Alerts). Never customers' phones.
    Returns how many alerts the push service accepted (0 when none are linked or alerts aren't set up)."""
    try:
        import push
        if not push.private_key_ready():
            return 0
        c = db()
        rows = c.execute("SELECT p.* FROM push_subscriptions p JOIN admins a ON a.id=p.admin_id WHERE a.active=1").fetchall()
        if not rows:
            return 0
        kind = "New question" if idea_row["topic"] == "question" else "New idea" if idea_row["topic"] == "idea" else "New message"
        text = (idea_row["title"] or idea_row["body"]).replace("\n", " ")
        if len(text) > 110:
            text = text[:107].rstrip() + "..."
        msg = {"title": (kind + " from " + idea_row["author"])[:120], "body": text, "tag": "mmm-idea-" + idea_row["id"],
               "url": "./admin.html#community"}
        ok = sum(1 for r in rows if push.send_one(r, msg, ttl=3 * 86400)["accepted"])
        c.execute("UPDATE community_ideas SET alerted=? WHERE id=?", (ok, idea_row["id"]))
        return ok
    except Exception:  # an alert problem must never lose the customer's message
        return 0


# ---------------------------------------------------------------- seller routes
def _seller():
    return catalog.require()


@bp.get("/api/admin/community")
def admin_home():
    s, e = _seller()
    if e:
        return e
    c = db()
    posts = [post_json(r, admin=True) for r in c.execute("SELECT * FROM community_posts ORDER BY updated DESC LIMIT 300")]
    ideas = [idea_json(r, admin=True) for r in c.execute("SELECT * FROM community_ideas ORDER BY created DESC LIMIT 300")]
    linked = c.execute("SELECT COUNT(*) FROM push_subscriptions p JOIN admins a ON a.id=p.admin_id WHERE a.active=1").fetchone()[0] \
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='push_subscriptions'").fetchone() else 0
    return jsonify(posts=posts, ideas=ideas, business=business_json(), linkedPhones=linked,
                   counts=dict(newIdeas=sum(1 for i in ideas if i["status"] == "new")))


def _post_fields(b, partial=False):
    out = {}
    if not partial or "kind" in b:
        if b.get("kind") not in KINDS:
            return None, "Pick upcoming item, plan or showcase."
        out["kind"] = b["kind"]
    if not partial or "title" in b:
        t = clean_text(b.get("title"), 80, multiline=False)
        if len(t) < 2:
            return None, "Give it a title."
        out["title"] = t
    if not partial or "body" in b:
        out["body"] = clean_text(b.get("body"), 1200)
    if not partial or "when" in b:
        out["when_text"] = clean_text(b.get("when"), 40, multiline=False)
    if "credit" in b:
        out["credit"] = clean_text(b.get("credit"), 100, multiline=False)
    if not partial or "status" in b:
        st = b.get("status", "draft")
        if st not in STATUSES:
            return None, "Bad status"
        out["status"] = st
    return out, None


@bp.post("/api/admin/community/posts")
def admin_create_post():
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body()
    if b is None:
        return err("Bad request")
    f, problem = _post_fields(b)
    if problem:
        return err(problem)
    c = db()
    if c.execute("SELECT COUNT(*) FROM community_posts").fetchone()[0] >= MAX_POSTS:
        return err("You have a lot of posts. Archive or delete some first.", 409)
    pid = "cp_" + uuid.uuid4().hex[:16]
    t = now()
    c.execute("INSERT INTO community_posts(id,kind,title,body,when_text,credit,status,created,updated,published_at,created_by) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              (pid, f["kind"], f["title"], f["body"], f["when_text"], f.get("credit", ""), f["status"], t, t,
               t if f["status"] == "published" else None, s["admin_id"]))
    catalog.audit(s["admin_id"], "community_post_created", pid)
    return jsonify(post=post_json(c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone(), admin=True)), 201


@bp.put("/api/admin/community/posts/<pid>")
def admin_update_post(pid):
    s, e = _seller()
    if e:
        return e
    c = db()
    r = c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone()
    if not r:
        return err("Not found", 404)
    b = catalog.json_body()
    if b is None:
        return err("Bad request")
    f, problem = _post_fields(b, partial=True)
    if problem:
        return err(problem)
    if f.get("status") == "published" and not r["published_at"]:
        f["published_at"] = now()
    f["updated"] = now()
    c.execute("UPDATE community_posts SET " + ",".join(k + "=?" for k in f) + " WHERE id=?", (*f.values(), pid))
    catalog.audit(s["admin_id"], "community_post_updated", pid)
    return jsonify(post=post_json(c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone(), admin=True))


@bp.delete("/api/admin/community/posts/<pid>")
def admin_delete_post(pid):
    s, e = _seller()
    if e:
        return e
    c = db()
    r = c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone()
    if not r:
        return err("Not found", 404)
    c.execute("DELETE FROM community_comments WHERE post_id=?", (pid,))
    c.execute("DELETE FROM community_hearts WHERE post_id=?", (pid,))
    c.execute("DELETE FROM community_posts WHERE id=?", (pid,))
    _drop_photo_if_unused(r["photo"])
    catalog.audit(s["admin_id"], "community_post_deleted", pid)
    return jsonify(ok=True)


def _drop_photo_if_unused(name):
    if not name:
        return
    c = db()
    if c.execute("SELECT 1 FROM community_posts WHERE photo=? UNION SELECT 1 FROM community_ideas WHERE photo=?", (name, name)).fetchone():
        return
    try:
        os.remove(os.path.join(catalog.media_dir(), "community", name))
    except OSError:
        pass


@bp.post("/api/admin/community/posts/<pid>/photo")
def admin_post_photo(pid):
    s, e = _seller()
    if e:
        return e
    c = db()
    r = c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone()
    if not r:
        return err("Not found", 404)
    name, pe = save_photo()
    if pe:
        return pe
    if not name:
        return err("Choose a photo first.")
    c.execute("UPDATE community_posts SET photo=?, updated=? WHERE id=?", (name, now(), pid))
    _drop_photo_if_unused(r["photo"])
    return jsonify(post=post_json(c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone(), admin=True))


@bp.delete("/api/admin/community/posts/<pid>/photo")
def admin_post_photo_remove(pid):
    s, e = _seller()
    if e:
        return e
    c = db()
    r = c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone()
    if not r:
        return err("Not found", 404)
    c.execute("UPDATE community_posts SET photo=NULL, updated=? WHERE id=?", (now(), pid))
    _drop_photo_if_unused(r["photo"])
    return jsonify(post=post_json(c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone(), admin=True))


@bp.post("/api/admin/community/comments/<cid>")
def admin_comment(cid):
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body() or {}
    c = db()
    if not c.execute("SELECT 1 FROM community_comments WHERE id=?", (cid,)).fetchone():
        return err("Not found", 404)
    c.execute("UPDATE community_comments SET hidden=? WHERE id=?", (1 if b.get("hidden") else 0, cid))
    catalog.audit(s["admin_id"], "community_comment_hidden" if b.get("hidden") else "community_comment_shown", cid)
    return jsonify(ok=True)


@bp.delete("/api/admin/community/comments/<cid>")
def admin_comment_delete(cid):
    s, e = _seller()
    if e:
        return e
    db().execute("DELETE FROM community_comments WHERE id=?", (cid,))
    catalog.audit(s["admin_id"], "community_comment_deleted", cid)
    return jsonify(ok=True)


@bp.post("/api/admin/community/ideas/<iid>")
def admin_idea(iid):
    s, e = _seller()
    if e:
        return e
    c = db()
    r = c.execute("SELECT * FROM community_ideas WHERE id=?", (iid,)).fetchone()
    if not r:
        return err("Not found", 404)
    b = catalog.json_body() or {}
    if "reply" in b:
        reply = clean_text(b.get("reply"), 1000)
        if not reply:
            c.execute("UPDATE community_ideas SET reply=NULL, replied_at=NULL WHERE id=?", (iid,))
        else:
            c.execute("UPDATE community_ideas SET reply=?, replied_at=?, status='answered' WHERE id=?", (reply, now(), iid))
        catalog.audit(s["admin_id"], "community_idea_reply", iid)
    if "status" in b:
        if b["status"] not in IDEA_STATES:
            return err("Bad status")
        c.execute("UPDATE community_ideas SET status=? WHERE id=?", (b["status"], iid))
    return jsonify(idea=idea_json(c.execute("SELECT * FROM community_ideas WHERE id=?", (iid,)).fetchone(), admin=True))


@bp.post("/api/admin/community/ideas/<iid>/feature")
def admin_feature_idea(iid):
    """Make a DRAFT showcase post from a customer's idea. Only when they ticked "OK to feature"."""
    s, e = _seller()
    if e:
        return e
    c = db()
    r = c.execute("SELECT * FROM community_ideas WHERE id=?", (iid,)).fetchone()
    if not r:
        return err("Not found", 404)
    if not r["may_feature"]:
        return err("This customer didn't say it was OK to feature this, so it stays private.", 403)
    old = c.execute("SELECT id FROM community_posts WHERE idea_id=?", (iid,)).fetchone()
    if old:
        return err("You already made a showcase post from this one.", 409, postId=old["id"])
    pid = "cp_" + uuid.uuid4().hex[:16]
    t = now()
    title = r["title"] or (r["body"][:60].rstrip() + ("..." if len(r["body"]) > 60 else ""))
    c.execute("INSERT INTO community_posts(id,kind,title,body,when_text,photo,credit,idea_id,status,created,updated,created_by) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
              (pid, "showcase", title[:80], r["body"][:1200], "", r["photo"], r["author"], iid, "draft", t, t, s["admin_id"]))
    catalog.audit(s["admin_id"], "community_idea_featured", iid)
    return jsonify(post=post_json(c.execute("SELECT * FROM community_posts WHERE id=?", (pid,)).fetchone(), admin=True)), 201


@bp.put("/api/admin/community/business")
def admin_business():
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body()
    if b is None:
        return err("Bad request")
    about = clean_text(b.get("about"), 600)
    db().execute("INSERT INTO business_profile(k,v) VALUES('about',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (about,))
    catalog.audit(s["admin_id"], "business_about_saved")
    return jsonify(business=business_json())


@bp.post("/api/admin/community/links")
def admin_add_link():
    s, e = _seller()
    if e:
        return e
    b = catalog.json_body()
    if b is None:
        return err("Bad request")
    url, problem = clean_url(b.get("url"))
    if problem:
        return err(problem)
    label = clean_text(b.get("label"), 40, multiline=False) or platform_of(url)[1]
    c = db()
    n = c.execute("SELECT COUNT(*) FROM business_links").fetchone()[0]
    if n >= MAX_LINKS:
        return err("You can add up to %d links." % MAX_LINKS, 409)
    if c.execute("SELECT 1 FROM business_links WHERE url=?", (url,)).fetchone():
        return err("That link is already there.", 409)
    c.execute("INSERT INTO business_links(id,label,url,sort,created) VALUES(?,?,?,?,?)",
              ("bl_" + uuid.uuid4().hex[:12], label, url, n, now()))
    catalog.audit(s["admin_id"], "business_link_added")
    return jsonify(business=business_json()), 201


@bp.delete("/api/admin/community/links/<lid>")
def admin_remove_link(lid):
    s, e = _seller()
    if e:
        return e
    db().execute("DELETE FROM business_links WHERE id=?", (lid,))
    catalog.audit(s["admin_id"], "business_link_removed", lid)
    return jsonify(business=business_json())


def init_app(app, get_customer):
    _wallet["customer"] = get_customer
    app.register_blueprint(bp)
