# Offline tests for logging manual Zelle payments in the seller admin. Run: python3 -m pytest -q
import os
import uuid

os.environ.setdefault('STAFF_KEY', 'staff-test')
from test_catalog import APP, H, client, make_seller  # noqa: E402
import app as wallet  # noqa: E402
import catalog  # noqa: E402


def staff():
    return {'X-Staff-Key': os.environ['STAFF_KEY']}


def seller(email=None):
    c = client()
    csrf, _, _ = make_seller(c, email or 'z%s@example.com' % uuid.uuid4().hex[:8])
    return c, csrf


def customer(name='Zelle Buyer'):
    r = APP.test_client().post('/api/customers', json={'name': name, 'email': name.split()[0].lower() + '@example.com'})
    assert r.status_code == 201
    return r.json['id'], {'Authorization': 'Bearer ' + r.json['token']}


def log(c, csrf, cid, amount='40.00', ref=None, key=None):
    body = dict(customerId=cid, amount=amount, reference=ref if ref is not None else uuid.uuid4().hex[:10],
                senderName='Pat Buyer', note='preorder charms', idempotencyKey=key or uuid.uuid4().hex)
    return c.post('/api/admin/zelle', headers=H(csrf), json=body)


def spend(cid, cents):
    return APP.test_client().post('/api/spend', headers=staff(),
                                  json={'customerId': cid, 'amountCents': cents, 'idempotencyKey': uuid.uuid4().hex})


def test_zelle_routes_need_signed_in_seller_and_csrf():
    anon = client()
    for m, p in [('get', '/api/admin/customers'), ('get', '/api/admin/zelle'), ('post', '/api/admin/zelle'),
                 ('post', '/api/admin/zelle/zel_x/received'), ('post', '/api/admin/zelle/zel_x/not-received')]:
        assert getattr(anon, m)(p, json={}).status_code == 401, p
    c, csrf = seller()
    cid, _ = customer()
    assert log(c, 'wrong-token', cid).status_code == 403
    half = client()
    hcsrf, _, _ = make_seller(half, 'half%s@example.com' % uuid.uuid4().hex[:6], enroll=False)
    assert log(half, hcsrf, cid).status_code == 403


def test_logged_zelle_is_pending_and_not_spendable_until_marked_received():
    c, csrf = seller()
    cid, ch = customer()
    r = log(c, csrf, cid, amount='$40.00', ref='ZL-123 456')
    assert r.status_code == 201, r.json
    p = r.json['payment']
    assert p['method'] == 'Zelle' and p['status'] == 'pending' and p['amountCents'] == 4000
    assert p['customerName'] == 'Zelle Buyer' and p['reference'] == 'ZL-123 456' and p['reportedBy'] == 'Ben'
    assert r.json['customer']['availableCents'] == 0 and r.json['customer']['pendingCents'] == 4000
    w = APP.test_client().get('/api/wallet', headers=ch).json
    assert w['availableCents'] == 0 and w['pendingCents'] == 4000 and w['zelle'][0]['status'] == 'REPORTED'
    s = spend(cid, 100)
    assert s.status_code == 409 and s.json['availableCents'] == 0
    url = '/api/admin/zelle/%s/received' % p['id']
    assert c.post(url, headers=H(csrf), json={'amountCents': 4000}).status_code == 400
    assert c.post(url, headers=H(csrf), json={'confirm': True, 'amountCents': 400}).status_code == 409
    assert spend(cid, 100).status_code == 409
    ok = c.post(url, headers=H(csrf), json={'confirm': True, 'amountCents': 4000})
    assert ok.status_code == 200 and ok.json['duplicate'] is False
    assert ok.json['payment']['status'] == 'received' and ok.json['payment']['decidedBy'] == 'Ben'
    assert ok.json['customer']['availableCents'] == 4000 and ok.json['customer']['pendingCents'] == 0
    assert spend(cid, 4001).status_code == 409
    s = spend(cid, 1250)
    assert s.status_code == 200 and s.json['availableCents'] == 2750
    hist = APP.test_client().get('/api/wallet', headers=ch).json['history']
    assert [h['kind'] for h in hist] == ['spend', 'zelle'] and 'checked by seller' in hist[1]['note']


def test_marking_received_twice_credits_once():
    c, csrf = seller()
    cid, _ = customer()
    p = log(c, csrf, cid, amount='25').json['payment']
    url = '/api/admin/zelle/%s/received' % p['id']
    a = c.post(url, headers=H(csrf), json={'confirm': True, 'amountCents': 2500})
    b = c.post(url, headers=H(csrf), json={'confirm': True, 'amountCents': 2500})
    c2, csrf2 = seller()
    d = c2.post(url, headers=H(csrf2), json={'confirm': True, 'amountCents': 2500})
    assert a.json['duplicate'] is False and b.json['duplicate'] is True and d.json['duplicate'] is True
    assert d.json['customer']['availableCents'] == 2500
    with APP.app_context():
        rows = wallet.db().execute('SELECT COUNT(*) FROM ledger WHERE ref=?', ('zelle:' + p['id'],)).fetchone()[0]
    assert rows == 1
    assert c.post('/api/admin/zelle/%s/not-received' % p['id'], headers=H(csrf), json={}).status_code == 409


def test_double_tap_and_duplicate_reference_dont_make_two_entries():
    c, csrf = seller()
    cid, _ = customer()
    key = uuid.uuid4().hex
    a = log(c, csrf, cid, ref='abc-999', key=key)
    b = log(c, csrf, cid, ref='abc-999', key=key)
    assert a.status_code == 201 and b.status_code == 200 and b.json['duplicate'] is True
    assert a.json['payment']['id'] == b.json['payment']['id']
    other, _ = customer('Other Person')
    d = log(c, csrf, other, ref='ABC 999')
    assert d.status_code == 409 and 'already logged for Zelle Buyer' in d.json['error']
    assert b.json['customer']['pendingCents'] == 4000
    assert log(c, csrf, cid, ref='').status_code == 201


def test_not_received_adds_nothing_and_frees_the_reference():
    c, csrf = seller()
    cid, _ = customer()
    p = log(c, csrf, cid, amount='15.50', ref='NR-1').json['payment']
    r = c.post('/api/admin/zelle/%s/not-received' % p['id'], headers=H(csrf), json={'reason': 'never showed up'})
    assert r.status_code == 200 and r.json['payment']['status'] == 'not_received'
    assert r.json['customer']['availableCents'] == 0 and r.json['customer']['pendingCents'] == 0
    assert c.post('/api/admin/zelle/%s/received' % p['id'], headers=H(csrf),
                  json={'confirm': True, 'amountCents': 1550}).status_code == 409
    assert log(c, csrf, cid, amount='15.50', ref='NR-1').status_code == 201


def test_validation_and_lists_and_audit():
    c, csrf = seller()
    cid, _ = customer('Listy Buyer')
    assert log(c, csrf, 'cus_nope').status_code == 400
    for bad in ['', '0', '-5', 'abc', '1.234', '999999']:
        assert log(c, csrf, cid, amount=bad).status_code == 400, bad
    p = log(c, csrf, cid, amount='12.34').json['payment']
    assert p['amountCents'] == 1234
    found = c.get('/api/admin/customers?q=listy').json
    assert found['testMode'] is True and any(x['id'] == cid and x['pendingCents'] == 1234 for x in found['customers'])
    lst = c.get('/api/admin/zelle?status=pending').json
    assert any(x['id'] == p['id'] for x in lst['payments']) and lst['counts']['pending'] >= 1
    c.post('/api/admin/zelle/%s/received' % p['id'], headers=H(csrf), json={'confirm': True, 'amountCents': 1234})
    assert any(x['id'] == p['id'] for x in c.get('/api/admin/zelle?status=received').json['payments'])
    acts = [r[0] for r in catalog.connect().execute('SELECT action FROM audit WHERE ref LIKE ?', (p['id'] + '%',))]
    assert acts == ['zelle_logged', 'zelle_received']
