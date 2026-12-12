"""Estimated shipping for MMM Sales (quotes only: never buys a label, never moves money).

How an estimate is built, all on the server:
  item subtotal   = product price x quantity                       (from the catalog)
  packaging       = base packaging fee per order (seller sets it, $1.00 to start)
                    + any extra fee on the box(es) the seller picked
  est. postage    = carrier rate for the packed parcel(s), from the shipping provider,
                    to the address saved on the customer's own account,
                    from the seller's ship-from address (server config, never sent to browsers)
  total           = item subtotal + packaging + est. postage

The parcel is never guessed: each product needs the seller's packed weight per item and a
box (inner size + empty weight). If anything is missing, the quote says exactly what, and no
total is shown, so shipping is never silently free.

Provider: Shippo (POST /shipments with async=false returns rates). Configure with env vars:
  SHIPPING_PROVIDER=shippo, SHIPPO_API_TOKEN=shippo_test_... or shippo_live_...
  SHIP_FROM_NAME, SHIP_FROM_STREET1, SHIP_FROM_STREET2 (optional), SHIP_FROM_CITY,
  SHIP_FROM_STATE, SHIP_FROM_ZIP, SHIP_FROM_PHONE (optional)
  SHIPPING_CARRIERS (optional, e.g. "USPS" to only use USPS rates)
SHIPPING_PROVIDER=mock exists for the offline tests only; its rates are fake and labeled so.

Privacy: addresses go only to the provider over HTTPS; logs carry status codes, never addresses
or keys. Quotes store a hash of the address, not the address.
"""
import hashlib
import json
import math
import os
import re
import secrets
import time
import urllib.error
import urllib.request

from flask import Blueprint, current_app, jsonify, request

import catalog

bp = Blueprint("shipping", __name__)

KINDS = {"bag": "Bag", "gift_box": "Gift box", "gift_wrap": "Gift wrap", "shipping_box": "Shipping box"}
BUYABLE = ("preorder", "regular", "clearance")
DEFAULT_BASE_PACKAGING_CENTS = 100  # seller's starting packaging fee per order ($1.00)
MAX_QTY = 20
QUOTE_TTL = 30 * 60
QUOTE_LIMIT = 20            # provider quotes per customer per window
QUOTE_WINDOW = 10 * 60
SHIPPO_URL = "https://api.goshippo.com/shipments/"

STATES = set("""AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM
NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU AS MP AA AE AP""".split())

# Wallet-side hooks (set by init_app so this module doesn't import app.py).
_wallet = {"db": None, "customer": None}

CATALOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS ship_boxes(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL,
  length_in REAL NOT NULL, width_in REAL NOT NULL, height_in REAL NOT NULL,
  empty_weight_oz REAL NOT NULL, extra_fee_cents INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1, created INTEGER NOT NULL, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS product_shipping(
  product_id TEXT PRIMARY KEY, packed_weight_oz REAL, box_id TEXT, multi_box_id TEXT,
  max_per_box INTEGER, local_only INTEGER NOT NULL DEFAULT 0,
  updated INTEGER NOT NULL, updated_by TEXT);
CREATE TABLE IF NOT EXISTS ship_settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
"""

WALLET_SCHEMA = """
CREATE TABLE IF NOT EXISTS customer_addresses(
  customer_id TEXT PRIMARY KEY REFERENCES customers(id), name TEXT NOT NULL,
  street1 TEXT NOT NULL, street2 TEXT NOT NULL DEFAULT '', city TEXT NOT NULL,
  state TEXT NOT NULL, zip TEXT NOT NULL, country TEXT NOT NULL DEFAULT 'US', updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS shipping_quotes(
  id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id), product_id TEXT NOT NULL,
  qty INTEGER NOT NULL, item_cents INTEGER NOT NULL, packaging_cents INTEGER NOT NULL,
  postage_cents INTEGER NOT NULL, total_cents INTEGER NOT NULL, provider TEXT NOT NULL,
  test_mode INTEGER NOT NULL, carrier TEXT, service TEXT, est_days INTEGER, boxes TEXT NOT NULL,
  address_hash TEXT NOT NULL, shipping_hash TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS shipping_quotes_cust ON shipping_quotes(customer_id, created);
"""


def cfg(name, default=None):
    return os.environ.get(name, default)


def now():
    return int(time.time())


def err(msg, status=400, **extra):
    return jsonify(error=msg, **extra), status


def cdb():
    c = catalog.cdb()
    c.executescript(CATALOG_SCHEMA)
    return c


def wdb():
    c = _wallet["db"]()
    c.executescript(WALLET_SCHEMA)
    return c


def money(c):
    return "$%d.%02d" % divmod(int(c), 100)


# ---------------------------------------------------------------- settings / config
def base_packaging_cents():
    r = cdb().execute("SELECT v FROM ship_settings WHERE k='packaging_base_cents'").fetchone()
    return int(r[0]) if r else DEFAULT_BASE_PACKAGING_CENTS


def provider():
    return (cfg("SHIPPING_PROVIDER") or "").strip().lower()


def origin():
    o = {k: (cfg("SHIP_FROM_" + k.upper()) or "").strip() for k in
         ("name", "street1", "street2", "city", "state", "zip", "phone")}
    o["country"] = "US"
    return o


def missing_config():
    """Plain-words list of what stops live quotes (no values, only what's missing)."""
    out = []
    p = provider()
    if p not in ("shippo", "mock") or (p == "mock" and cfg("SHIPPING_ALLOW_MOCK") != "1"):
        out.append("No shipping-rate service is connected (SHIPPING_PROVIDER).")
    if p == "shippo" and not (cfg("SHIPPO_API_TOKEN") or "").strip():
        out.append("The Shippo API key isn't on the server (SHIPPO_API_TOKEN).")
    o = origin()
    if not all(o[k] for k in ("name", "street1", "city", "state", "zip")):
        out.append("The ship-from address isn't set on the server (SHIP_FROM_...).")
    return out


def test_mode():
    p = provider()
    return p == "mock" or (p == "shippo" and (cfg("SHIPPO_API_TOKEN") or "").startswith("shippo_test_"))


# ---------------------------------------------------------------- address checks
def clean_address(b):
    a, problems = {}, []
    for k, label, lim, req in (("name", "name", 60, True), ("street1", "street address", 35, True),
                               ("street2", "apartment or unit", 35, False), ("city", "city", 40, True)):
        v = re.sub(r"\s+", " ", str(b.get(k) or "")).strip()
        if req and not v:
            problems.append("Add your %s." % label)
        elif len(v) > lim:
            problems.append("Keep the %s under %d characters." % (label, lim))
        a[k] = v
    st = str(b.get("state") or "").strip().upper()
    if st not in STATES:
        problems.append("Pick your state (2 letters, like FL).")
    a["state"] = st
    z = str(b.get("zip") or "").strip()
    if not re.fullmatch(r"\d{5}(-\d{4})?", z):
        problems.append("Enter a 5-digit ZIP code.")
    a["zip"] = z
    country = str(b.get("country") or "US").strip().upper()
    if country != "US":
        problems.append("Shipping estimates are for U.S. addresses only for now.")
    a["country"] = "US"
    return a, problems


def address_hash(a):
    raw = "|".join(a.get(k, "").lower() for k in ("name", "street1", "street2", "city", "state", "zip", "country"))
    return hashlib.sha256(raw.encode()).hexdigest()


def saved_address(customer_id):
    r = wdb().execute("SELECT * FROM customer_addresses WHERE customer_id=?", (customer_id,)).fetchone()
    if not r:
        return None
    return {k: r[k] for k in ("name", "street1", "street2", "city", "state", "zip", "country")}


# ---------------------------------------------------------------- boxes / parcels
def box_json(r):
    return dict(id=r["id"], name=r["name"], kind=r["kind"], kindLabel=KINDS.get(r["kind"], r["kind"]),
                lengthIn=r["length_in"], widthIn=r["width_in"], heightIn=r["height_in"],
                emptyWeightOz=r["empty_weight_oz"], extraFeeCents=r["extra_fee_cents"], active=bool(r["active"]))


def _num(v, label, lo, hi, problems, required=True):
    if v is None or str(v).strip() == "":
        if required:
            problems.append("Add the %s." % label)
        return None
    try:
        x = float(str(v).strip())
    except ValueError:
        problems.append("The %s should be a number." % label)
        return None
    if not (lo <= x <= hi) or math.isnan(x):
        problems.append("The %s should be between %g and %g." % (label, lo, hi))
        return None
    return round(x, 2)


def _fee(v, problems, label="extra fee"):
    if v is None or str(v).strip() == "":
        return 0
    t = str(v).strip().replace("$", "")
    if not re.fullmatch(r"\d{1,3}(\.\d{1,2})?", t):
        problems.append("Enter the %s like 1.00." % label)
        return None
    return int(round(float(t) * 100))


def clean_box(b):
    p = []
    name = str(b.get("name") or "").strip()
    if not name or len(name) > 60:
        p.append("Give the packaging a short name.")
    kind = str(b.get("kind") or "")
    if kind not in KINDS:
        p.append("Pick bag, gift box, gift wrap or shipping box.")
    out = dict(name=name, kind=kind,
               length_in=_num(b.get("lengthIn"), "length (inches)", 0.1, 108, p),
               width_in=_num(b.get("widthIn"), "width (inches)", 0.1, 108, p),
               height_in=_num(b.get("heightIn"), "height (inches)", 0.1, 108, p),
               empty_weight_oz=_num(b.get("emptyWeightOz"), "empty weight (ounces)", 0, 1120, p),
               extra_fee_cents=_fee(b.get("extraFee"), p),
               active=0 if b.get("active") is False else 1)
    return out, p


def product_ship_row(pid):
    return cdb().execute("SELECT * FROM product_shipping WHERE product_id=?", (pid,)).fetchone()


def product_ship_json(r):
    if not r:
        return dict(packedWeightOz=None, boxId=None, multiBoxId=None, maxPerBox=None, localOnly=False)
    return dict(packedWeightOz=r["packed_weight_oz"], boxId=r["box_id"], multiBoxId=r["multi_box_id"],
                maxPerBox=r["max_per_box"], localOnly=bool(r["local_only"]))


def plan_parcels(ps, qty):
    """Return (parcels, boxes_used, problems). Each parcel = dims + weight for one box."""
    problems = []
    if not ps or ps["packed_weight_oz"] is None:
        problems.append("The seller hasn't added this item's packed weight yet.")
    box_id = ps["box_id"] if ps else None
    if qty > 1 and ps and ps["multi_box_id"]:
        box_id = ps["multi_box_id"]
    box = cdb().execute("SELECT * FROM ship_boxes WHERE id=? AND active=1", (box_id,)).fetchone() if box_id else None
    if not box:
        problems.append("The seller hasn't picked the packaging for this item yet.")
    if problems:
        return [], [], problems
    per = ps["max_per_box"] or qty
    per = max(1, min(per, qty))
    full, rest = divmod(qty, per)
    counts = [per] * full + ([rest] if rest else [])
    parcels = []
    for n in counts:
        parcels.append(dict(length=box["length_in"], width=box["width_in"], height=box["height_in"],
                            weight_oz=round(box["empty_weight_oz"] + n * ps["packed_weight_oz"], 2), items=n))
    if any(p["weight_oz"] > 1120 for p in parcels):
        return [], [], ["That many items is over 70 lb per box. Ask the seller for a quote."]
    used = [dict(id=box["id"], name=box["name"], kind=KINDS.get(box["kind"]), items=p["items"],
                 weightOz=p["weight_oz"], extraFeeCents=box["extra_fee_cents"]) for p in parcels]
    return parcels, used, []


# ---------------------------------------------------------------- providers
class RateError(Exception):
    pass


def _shippo_rates(dest, parcel):
    o = origin()
    addr_from = {k: o[k] for k in ("name", "street1", "street2", "city", "state", "zip", "country") if o[k]}
    if o["phone"]:
        addr_from["phone"] = o["phone"]
    addr_to = {k: dest[k] for k in ("name", "street1", "street2", "city", "state", "zip", "country") if dest.get(k)}
    body = {"address_from": addr_from, "address_to": addr_to, "async": False,
            "parcels": [{"length": str(parcel["length"]), "width": str(parcel["width"]),
                         "height": str(parcel["height"]), "distance_unit": "in",
                         "weight": str(parcel["weight_oz"]), "mass_unit": "oz"}]}
    req = urllib.request.Request(SHIPPO_URL, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": "ShippoToken " + cfg("SHIPPO_API_TOKEN", ""), "Content-Type": "application/json",
        "User-Agent": "MMM-Sales/1"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        current_app.logger.warning("shipping provider HTTP %s", e.code)  # no body: it can echo the address
        raise RateError("http_%s" % e.code)
    except Exception as e:
        current_app.logger.warning("shipping provider unreachable: %s", type(e).__name__)
        raise RateError("unreachable")
    out = []
    for r in data.get("rates") or []:
        try:
            if (r.get("currency") or "USD") != "USD":
                continue
            out.append(dict(cents=int(round(float(r["amount"]) * 100)), carrier=r.get("provider") or "",
                            service=(r.get("servicelevel") or {}).get("name") or "",
                            days=r.get("estimated_days")))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _mock_rates(dest, parcel):
    # Offline tests only. Deterministic fake numbers, never shown as real.
    lb = max(1, math.ceil(parcel["weight_oz"] / 16))
    return [dict(cents=500 + 75 * lb, carrier="TEST", service="Fake ground", days=5),
            dict(cents=900 + 100 * lb, carrier="TEST", service="Fake priority", days=2)]


def rate_parcel(dest, parcel):
    p = provider()
    rates = _mock_rates(dest, parcel) if p == "mock" else _shippo_rates(dest, parcel)
    allow = {c.strip().upper() for c in (cfg("SHIPPING_CARRIERS") or "").split(",") if c.strip()}
    if allow:
        rates = [r for r in rates if r["carrier"].upper() in allow]
    rates = [r for r in rates if r["cents"] > 0]
    if not rates:
        raise RateError("no_rates")
    return min(rates, key=lambda r: r["cents"])


# ---------------------------------------------------------------- customer routes
def _customer():
    c = _wallet["customer"]()
    return c


@bp.get("/api/account/address")
def get_address():
    cust = _customer()
    if not cust:
        return err("Sign in again", 401)
    resp = jsonify(address=saved_address(cust["id"]))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.put("/api/account/address")
def put_address():
    cust = _customer()
    if not cust:
        return err("Sign in again", 401)
    a, problems = clean_address(request.get_json(force=True, silent=True) or {})
    if problems:
        return err(" ".join(problems), 422, problems=problems)
    wdb().execute("""INSERT INTO customer_addresses(customer_id,name,street1,street2,city,state,zip,country,updated)
                     VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(customer_id) DO UPDATE SET name=excluded.name,
                     street1=excluded.street1, street2=excluded.street2, city=excluded.city, state=excluded.state,
                     zip=excluded.zip, country=excluded.country, updated=excluded.updated""",
                  (cust["id"], a["name"], a["street1"], a["street2"], a["city"], a["state"], a["zip"], a["country"], now()))
    resp = jsonify(address=saved_address(cust["id"]))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/api/shipping/info")
def public_info():
    return jsonify(available=not missing_config(), testMode=test_mode() if not missing_config() else None,
                   packagingBaseCents=base_packaging_cents())


@bp.post("/api/shipping/quote")
def quote():
    """Estimate for one item to the signed-in customer's own saved address. Read-only: no money moves."""
    cust = _customer()
    if not cust:
        return err("Sign in to your store-credit account to see shipping to your address.", 401, code="SIGN_IN")
    b = request.get_json(force=True, silent=True) or {}
    # The address always comes from the customer's own account, never from the request body.
    pid = str(b.get("productId") or "")
    try:
        qty = int(b.get("qty", 1))
    except (TypeError, ValueError):
        return err("Pick how many.")
    if not (1 <= qty <= MAX_QTY):
        return err("Pick between 1 and %d." % MAX_QTY)
    prod = catalog.cdb().execute("SELECT * FROM products WHERE id=? AND status='published'", (pid,)).fetchone()
    if not prod or prod["type"] not in BUYABLE:
        return err("That item isn't available.", 404)
    if prod["qty"] is not None and qty > prod["qty"]:
        return err("Only %d available." % prod["qty"], 409)

    out = dict(productId=pid, qty=qty, itemCents=None, packagingCents=None, shippingCents=None, totalCents=None,
               boxes=[], estimate=True, testMode=False)
    problems = []
    if prod["price_cents"] is None:
        problems.append("This item doesn't have a price yet.")
    else:
        out["itemCents"] = prod["price_cents"] * qty
    ps = product_ship_row(pid)
    if ps and ps["local_only"]:
        return jsonify(dict(out, ok=False, code="LOCAL_ONLY",
                            reason="This item is pickup or market only, so it isn't shipped."))
    parcels, used, pp = plan_parcels(ps, qty)
    problems += pp
    if used:
        out["boxes"] = used
        out["packagingCents"] = base_packaging_cents() + sum(u["extraFeeCents"] for u in used)
    addr = saved_address(cust["id"])
    if not addr:
        return jsonify(dict(out, ok=False, code="NO_ADDRESS",
                            reason="Add your shipping address to your account to see shipping and the total."))
    out["shipTo"] = "%s, %s %s" % (addr["city"], addr["state"], addr["zip"])
    if problems:
        return jsonify(dict(out, ok=False, code="NOT_READY", reason=" ".join(problems)))
    miss = missing_config()
    if miss:
        return jsonify(dict(out, ok=False, code="NOT_CONFIGURED",
                            reason="Shipping estimates aren't switched on yet, so shipping isn't included and this isn't the final total."))

    ahash = address_hash(addr)
    shash = hashlib.sha256(json.dumps([parcels, out["packagingCents"], out["itemCents"], provider(),
                                       cfg("SHIPPING_CARRIERS") or ""], sort_keys=True).encode()).hexdigest()
    c = wdb()
    hit = c.execute("""SELECT * FROM shipping_quotes WHERE customer_id=? AND product_id=? AND qty=? AND address_hash=?
                       AND shipping_hash=? AND expires>? ORDER BY created DESC LIMIT 1""",
                    (cust["id"], pid, qty, ahash, shash, now())).fetchone()
    if hit:
        return jsonify(_quote_json(out, hit, cached=True))
    recent = c.execute("SELECT COUNT(*) FROM shipping_quotes WHERE customer_id=? AND created>?",
                       (cust["id"], now() - QUOTE_WINDOW)).fetchone()[0]
    if recent >= QUOTE_LIMIT:
        return err("Too many shipping checks. Try again in a few minutes.", 429)
    try:
        picks = []
        cache = {}
        for p in parcels:
            k = json.dumps(p, sort_keys=True)
            if k not in cache:
                cache[k] = rate_parcel(addr, p)
            picks.append(cache[k])
    except RateError as e:
        code = str(e)
        why = ("No carrier rates came back for this address. Check the address on your account." if code == "no_rates"
               else "The shipping-rate service didn't answer, so shipping isn't included yet. Try again in a bit.")
        return jsonify(dict(out, ok=False, code="RATE_FAILED", reason=why))
    postage = sum(r["cents"] for r in picks)
    qid = "shq_" + secrets.token_hex(8)
    c.execute("""INSERT INTO shipping_quotes(id,customer_id,product_id,qty,item_cents,packaging_cents,postage_cents,
                 total_cents,provider,test_mode,carrier,service,est_days,boxes,address_hash,shipping_hash,created,expires)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
              (qid, cust["id"], pid, qty, out["itemCents"], out["packagingCents"], postage,
               out["itemCents"] + out["packagingCents"] + postage, provider(), 1 if test_mode() else 0,
               picks[0]["carrier"], picks[0]["service"],
               max((r["days"] or 0) for r in picks) or None, json.dumps(used), ahash, shash, now(), now() + QUOTE_TTL))
    return jsonify(_quote_json(out, c.execute("SELECT * FROM shipping_quotes WHERE id=?", (qid,)).fetchone(), cached=False))


def _quote_json(out, q, cached):
    return dict(out, ok=True, quoteId=q["id"], itemCents=q["item_cents"], packagingCents=q["packaging_cents"],
                shippingCents=q["postage_cents"], totalCents=q["total_cents"], carrier=q["carrier"],
                service=q["service"], estDays=q["est_days"], testMode=bool(q["test_mode"]),
                expires=q["expires"], cached=cached,
                note=("Shipping is an estimate. When your order ships, it's settled against the real label cost: "
                      "if shipping costs less, the difference goes back to your store credit."))


# ---------------------------------------------------------------- seller routes
def _seller():
    return catalog.require()


@bp.get("/api/admin/shipping")
def admin_status():
    s, e = _seller()
    if e:
        return e
    c = cdb()
    boxes = [box_json(r) for r in c.execute("SELECT * FROM ship_boxes ORDER BY active DESC, name")]
    prods = {r["product_id"]: product_ship_json(r) for r in c.execute("SELECT * FROM product_shipping")}
    o = origin()
    return jsonify(boxes=boxes, products=prods, packagingBaseCents=base_packaging_cents(), kinds=KINDS,
                   provider=provider() or None, testMode=test_mode(), missing=missing_config(),
                   shipFrom=("%s, %s %s" % (o["city"], o["state"], o["zip"])) if o["zip"] else None)


@bp.put("/api/admin/shipping/settings")
def admin_settings():
    s, e = _seller()
    if e:
        return e
    p = []
    cents = _fee((request.get_json(force=True, silent=True) or {}).get("packagingBase"), p, "packaging fee")
    if p or cents is None:
        return err(" ".join(p) or "Enter the packaging fee like 1.00.", 422)
    cdb().execute("INSERT INTO ship_settings(k,v) VALUES('packaging_base_cents',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (str(cents),))
    catalog.audit(s["admin_id"], "shipping_packaging_base", str(cents))
    return jsonify(packagingBaseCents=cents)


@bp.post("/api/admin/shipping/boxes")
def admin_add_box():
    s, e = _seller()
    if e:
        return e
    d, p = clean_box(request.get_json(force=True, silent=True) or {})
    if p:
        return err(" ".join(p), 422, problems=p)
    bid = "box_" + secrets.token_hex(6)
    cdb().execute("""INSERT INTO ship_boxes(id,name,kind,length_in,width_in,height_in,empty_weight_oz,extra_fee_cents,
                     active,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (bid, d["name"], d["kind"], d["length_in"], d["width_in"], d["height_in"], d["empty_weight_oz"],
                   d["extra_fee_cents"], d["active"], now(), now()))
    catalog.audit(s["admin_id"], "shipping_box_added", bid)
    return jsonify(box_json(cdb().execute("SELECT * FROM ship_boxes WHERE id=?", (bid,)).fetchone())), 201


@bp.put("/api/admin/shipping/boxes/<bid>")
def admin_edit_box(bid):
    s, e = _seller()
    if e:
        return e
    if not cdb().execute("SELECT 1 FROM ship_boxes WHERE id=?", (bid,)).fetchone():
        return err("Not found", 404)
    d, p = clean_box(request.get_json(force=True, silent=True) or {})
    if p:
        return err(" ".join(p), 422, problems=p)
    cdb().execute("""UPDATE ship_boxes SET name=?,kind=?,length_in=?,width_in=?,height_in=?,empty_weight_oz=?,
                     extra_fee_cents=?,active=?,updated=? WHERE id=?""",
                  (d["name"], d["kind"], d["length_in"], d["width_in"], d["height_in"], d["empty_weight_oz"],
                   d["extra_fee_cents"], d["active"], now(), bid))
    catalog.audit(s["admin_id"], "shipping_box_updated", bid)
    return jsonify(box_json(cdb().execute("SELECT * FROM ship_boxes WHERE id=?", (bid,)).fetchone()))


@bp.put("/api/admin/shipping/products/<pid>")
def admin_product_shipping(pid):
    s, e = _seller()
    if e:
        return e
    if not catalog.cdb().execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone():
        return err("Save the item first.", 404)
    b = request.get_json(force=True, silent=True) or {}
    p = []
    local = bool(b.get("localOnly"))
    w = _num(b.get("packedWeightOz"), "packed weight per item (ounces)", 0.1, 1120, p, required=False)
    boxes = {r[0] for r in cdb().execute("SELECT id FROM ship_boxes")}
    box_id = str(b.get("boxId") or "") or None
    multi = str(b.get("multiBoxId") or "") or None
    for v in (box_id, multi):
        if v and v not in boxes:
            p.append("Pick packaging from your list.")
    mpb = b.get("maxPerBox")
    if mpb in (None, ""):
        mpb = None
    else:
        try:
            mpb = int(mpb)
            if not 1 <= mpb <= 100:
                raise ValueError
        except (TypeError, ValueError):
            p.append("Items per box should be a whole number from 1 to 100.")
    if p:
        return err(" ".join(p), 422, problems=p)
    cdb().execute("""INSERT INTO product_shipping(product_id,packed_weight_oz,box_id,multi_box_id,max_per_box,local_only,
                     updated,updated_by) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(product_id) DO UPDATE SET
                     packed_weight_oz=excluded.packed_weight_oz, box_id=excluded.box_id, multi_box_id=excluded.multi_box_id,
                     max_per_box=excluded.max_per_box, local_only=excluded.local_only, updated=excluded.updated,
                     updated_by=excluded.updated_by""",
                  (pid, w, box_id, multi, mpb, 1 if local else 0, now(), s["admin_id"]))
    catalog.audit(s["admin_id"], "product_shipping_updated", pid)
    return jsonify(product_ship_json(product_ship_row(pid)))


@bp.get("/api/admin/shipping/products/<pid>")
def admin_get_product_shipping(pid):
    s, e = _seller()
    if e:
        return e
    return jsonify(product_ship_json(product_ship_row(pid)))


# ---------------------------------------------------------------- wiring
def init_app(app, get_db, get_customer):
    _wallet["db"] = get_db
    _wallet["customer"] = get_customer
    app.register_blueprint(bp)

    @app.after_request
    def _no_store_quotes(resp):
        if request.path.startswith(("/api/shipping/quote", "/api/account/")):
            resp.headers["Cache-Control"] = "no-store"
        return resp
