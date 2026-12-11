# Offline tests for the Plaid Sandbox bank feed (fake transport, no network). Run: python3 -m pytest -q
import os
import tempfile
import uuid

os.environ.setdefault('STAFF_KEY', 'staff-test')
os.environ['PLAID_DB'] = tempfile.mktemp(suffix='.sqlite3')
from test_catalog import APP, H, client, make_seller  # noqa: E402
import plaid_sandbox as P  # noqa: E402

FAKE_SECRET = 'fake-plaid-secret-0123456789abcdef'
FAKE_CID = 'fake-client-id-000'


class FakePlaid:
    def __init__(self):
        self.calls = []

    def __call__(self, url, body):
        self.calls.append((url, dict(body)))
        assert url.startswith('https://sandbox.plaid.com/'), url
        assert body['client_id'] == FAKE_CID and body['secret'] == FAKE_SECRET
        path = url[len('https://sandbox.plaid.com'):]
        if path == '/link/token/create':
            return 200, {'link_token': 'link-sandbox-abc', 'expiration': '2026-12-11T23:00:00Z'}
        if path == '/sandbox/public_token/create':
            return 200, {'public_token': 'public-sandbox-123'}
        if path == '/item/public_token/exchange':
            return 200, {'access_token': 'access-sandbox-SECRETTOKEN', 'item_id': 'item_%s' % uuid.uuid4().hex[:6]}
        if path == '/transactions/sync':
            if body.get('cursor'):
                return 200, {'added': [], 'modified': [], 'removed': [], 'next_cursor': 'c2', 'has_more': False}
            return 200, {'added': [
                {'transaction_id': 't1', 'account_id': 'a', 'amount': -40.0, 'iso_currency_code': 'USD',
                 'date': P.time.strftime('%Y-%m-%d'), 'name': 'Zelle from PAT BUYER PLD778899', 'pending': False},
                {'transaction_id': 't2', 'account_id': 'a', 'amount': 12.5, 'iso_currency_code': 'USD',
                 'date': P.time.strftime('%Y-%m-%d'), 'name': 'Coffee shop', 'pending': False},
                {'transaction_id': 't3', 'account_id': 'a', 'amount': -40.0, 'iso_currency_code': 'USD',
                 'date': P.time.strftime('%Y-%m-%d'), 'name': 'Deposit', 'pending': True},
            ], 'modified': [], 'removed': [], 'next_cursor': 'c1', 'has_more': False}
        if path == '/item/remove':
            return 200, {'request_id': 'r'}
        if path == '/institutions/get_by_id':
            return 200, {'institution': {'name': 'First Platypus Bank'}}
        return 400, {'error_code': 'UNKNOWN_PATH'}


def setup_function(_f):
    os.environ.update(PLAID_ENV='sandbox', PLAID_CLIENT_ID=FAKE_CID, PLAID_SECRET=FAKE_SECRET)
    P.transport = FakePlaid()


def teardown_function(_f):
    P.transport = P._http_post


def seller():
    c = client()
    csrf, _, _ = make_seller(c, 'p%s@example.com' % uuid.uuid4().hex[:8])
    return c, csrf


def no_secrets(resp):
    body = resp.get_data(as_text=True)
    for s in (FAKE_SECRET, FAKE_CID, 'access-sandbox-SECRETTOKEN'):
        assert s not in body


def test_routes_need_signed_in_seller_and_csrf():
    anon = client()
    for m, p in [('get', '/api/admin/plaid/status'), ('post', '/api/admin/plaid/link-token'),
                 ('post', '/api/admin/plaid/exchange'), ('post', '/api/admin/plaid/sandbox-item'),
                 ('post', '/api/admin/plaid/sync'), ('get', '/api/admin/plaid/incoming'),
                 ('post', '/api/admin/plaid/items/x/remove'), ('get', '/api/admin/zelle/x/bank-matches')]:
        assert getattr(anon, m)(p, json={}).status_code == 401, p
    c, csrf = seller()
    assert c.post('/api/admin/plaid/sandbox-item', headers=H('wrong')).status_code == 403
    assert P.transport.calls == []


def test_not_configured_and_non_sandbox_refused():
    c, csrf = seller()
    del os.environ['PLAID_SECRET']
    r = c.post('/api/admin/plaid/sandbox-item', headers=H(csrf))
    assert r.status_code == 503 and r.json['code'] == 'NOT_CONFIGURED'
    assert c.get('/api/admin/plaid/status').json['configured'] is False
    os.environ.update(PLAID_SECRET=FAKE_SECRET, PLAID_ENV='production')
    assert c.post('/api/admin/plaid/sandbox-item', headers=H(csrf)).status_code == 503
    try:
        P.call('/item/get', {})
        assert False
    except P.PlaidError as e:
        assert e.code == 'NOT_SANDBOX'
    assert P.transport.calls == []


def test_sandbox_item_sync_incoming_and_no_secret_leaks():
    c, csrf = seller()
    r = c.post('/api/admin/plaid/sandbox-item', headers=H(csrf))
    assert r.status_code == 201, r.json
    no_secrets(r)
    r = c.post('/api/admin/plaid/sync', headers=H(csrf))
    assert r.status_code == 200 and r.json['results'][-1]['added'] == 3
    r = c.post('/api/admin/plaid/sync', headers=H(csrf))  # cursor reused, nothing new
    assert r.json['results'][-1]['added'] == 0
    sync_calls = [b for u, b in P.transport.calls if u.endswith('/transactions/sync')]
    assert sync_calls[-1].get('cursor') == 'c1'
    r = c.get('/api/admin/plaid/incoming')
    ids = [t['id'] for t in r.json['transactions']]
    assert 't1' in ids and 't3' in ids and 't2' not in ids  # only money in
    t1 = [t for t in r.json['transactions'] if t['id'] == 't1'][0]
    assert t1['amountCents'] == 4000
    for path in ('/api/admin/plaid/status', '/api/admin/plaid/incoming'):
        no_secrets(c.get(path))
    lt = c.post('/api/admin/plaid/link-token', headers=H(csrf))
    assert lt.status_code == 200 and lt.json['linkToken'] == 'link-sandbox-abc'
    no_secrets(lt)


def test_exchange_only_accepts_sandbox_public_tokens():
    c, csrf = seller()
    assert c.post('/api/admin/plaid/exchange', headers=H(csrf), json={'publicToken': 'public-production-x'}).status_code == 400
    r = c.post('/api/admin/plaid/exchange', headers=H(csrf), json={'publicToken': 'public-sandbox-9', 'institution': 'Test'})
    assert r.status_code == 201
    no_secrets(r)


def test_bank_matches_suggest_but_never_credit():
    from test_zelle import customer, log
    import app as wallet
    c, csrf = seller()
    c.post('/api/admin/plaid/sandbox-item', headers=H(csrf))
    c.post('/api/admin/plaid/sync', headers=H(csrf))
    cid, ch = customer('Match Buyer')
    p = log(c, csrf, cid, amount='40.00', ref='PLD-778899').json['payment']
    r = c.get('/api/admin/zelle/%s/bank-matches' % p['id'])
    assert r.status_code == 200
    top = r.json['matches'][0]
    assert top['id'] == 't1' and 'confirmation number appears' in top['reasons'] and 'sender name appears' in top['reasons']
    w = APP.test_client().get('/api/wallet', headers=ch).json
    assert w['availableCents'] == 0  # still pending: matching adds nothing


def test_plaid_errors_do_not_echo_request():
    def boom(url, body):
        return 400, {'error_code': 'INVALID_API_KEYS', 'error_message': 'invalid client_id or secret provided'}
    P.transport = boom
    c, csrf = seller()
    r = c.post('/api/admin/plaid/sandbox-item', headers=H(csrf))
    assert r.status_code == 400 and r.json['code'] == 'INVALID_API_KEYS'
    no_secrets(r)


def test_health_needs_staff_key_and_returns_only_status():
    a = APP.test_client()
    assert a.get('/api/plaid/health').status_code == 403
    r = a.get('/api/plaid/health', headers={'X-Staff-Key': os.environ['STAFF_KEY']})
    assert r.json['ok'] is True and r.json['environment'] == 'sandbox'
    no_secrets(r)


def test_cli_check_prints_no_secrets(capsys):
    assert P.sandbox_check(wait_seconds=0) == 0
    out = capsys.readouterr().out
    assert '3/4 transactions synced: 3 total, 2 incoming credits' in out and '4/4' in out
    for s in (FAKE_SECRET, FAKE_CID, 'access-sandbox-SECRETTOKEN', 'public-sandbox-123'):
        assert s not in out
