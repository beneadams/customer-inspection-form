# MMM Sales wallet API (sandbox test build)

Store-credit top-ups by ACH bank transfer through Square, for the MMM Sales app (`sales/wallet.html`).

## Flow
1. Customer opens `sales/wallet.html`, sets up a credit account, picks an amount, ticks the store-credit terms.
2. "Connect bank and add funds" opens Square's bank login (Plaid, run by Square) via the Web Payments SDK `payments.ach()`.
3. The SDK returns a one-time bank token; the page sends it to `POST /api/topups`.
4. The server calls Square `CreatePayment` with that token. ACH payments start as PENDING and show as "On the way" (not spendable).
5. When Square reports COMPLETED (webhook `payment.updated`, the page's refresh, or `POST /api/reconcile`), the server re-reads the payment from Square and adds one ledger credit. Repeats never double credit.
6. If a credited transfer is later returned (FAILED), a reversal entry takes the credit back.
7. Staff deduct purchases with `POST /api/spend` (X-Staff-Key), which only uses settled credit and is idempotent.

Card-funded top-ups are rejected (422) until Square confirms they're allowed for this account.

## Environment
`SQUARE_ENV` (sandbox | mock | production), `SQUARE_ACCESS_TOKEN`, `SQUARE_APPLICATION_ID`, `SQUARE_LOCATION_ID`,
`SQUARE_WEBHOOK_SIGNATURE_KEY`, `SQUARE_WEBHOOK_URL`, `STAFF_KEY`, `ALLOWED_ORIGINS`, `WALLET_DB`,
`TOPUP_MIN_CENTS` (500), `TOPUP_MAX_CENTS` (50000). Production also needs `ALLOW_LIVE_PAYMENTS=yes`.
Never commit these values.

## Sandbox results (Dec 11, 2026)
Run against Square's real Sandbox (connect.squareupsandbox.com) from a local server with the MMM Sales sandbox token:
- `bnon:bank-nonce-ok` $25: PENDING (not spendable), COMPLETED after about a minute, credited once; repeat reconcile/refresh added nothing.
- `account-unusable`, `insufficient-funds`, `invalid-account`, `buyer-refused-payment`: PENDING, then FAILED, no credit. The decline code (e.g. INSUFFICIENT_FUNDS) is in `bank_account_details.errors` and is now stored on the top-up.
- `bnon:bank-nonce-failure`: Square Sandbox answers 404 "Bank nonce not found", despite being in Square's docs; handled as a failed top-up.
- Not testable here: a return after COMPLETED (Sandbox has no trigger), webhooks (no public URL yet), the Plaid bank login in the page.

## Tests
`pip install flask pytest && python3 -m pytest -q test_wallet.py` (offline, mock Square).

## Product catalog and seller admin

`catalog.py` adds the shop's product list and a seller-only admin page (`sales/admin.html`).
It keeps its own database (`CATALOG_DB`, default `catalog.sqlite3`) and photo folder (`MEDIA_DIR`,
default `media/`), separate from the wallet ledger.

- Public: `GET /api/catalog` (published items only) and `GET /media/<file>` (photos of published items).
- Sellers: `/api/admin/*`. Email + password (scrypt hashes), then a 6-digit authenticator code (TOTP),
  required by default (`REQUIRE_2FA=yes`). Ten one-time recovery codes are issued at setup.
  Session cookie is HttpOnly, SameSite=Strict, Secure (`COOKIE_SECURE=yes`); every change also needs the
  CSRF token and a same-site Origin. Five wrong passwords or codes lock that account for 15 minutes.
- Photos: JPG/PNG/WebP/GIF up to 12 MB, checked with Pillow, turned upright, shrunk to 1600 px and
  re-saved as JPEG, which drops location and other metadata. Up to 8 per item.
- No public sign-up. Create a seller on the server:
  `python3 manage_admin.py invite --base https://YOUR-SITE` prints a one-time link (24 hours).
  Also `list`, `reset-2fa EMAIL`, `disable EMAIL`, `enable EMAIL`.
- `SERVE_STATIC=../sales` makes the same server host the sales app, so admin and shop share one origin.

Tests: `python3 -m pytest -q` (wallet + catalog).

## Plaid Sandbox bank feed (read-only, seller admin)

`plaid_sandbox.py` lets a signed-in seller pull **Plaid Sandbox** test transactions so a pending Zelle entry
can be compared with the bank feed. It never moves money and never adds store credit; the seller still taps
"Mark received". The API host is fixed to `https://sandbox.plaid.com`; nothing talks to Plaid production.

- Env (server only, never in the browser or git): `PLAID_ENV=sandbox`, `PLAID_CLIENT_ID`, `PLAID_SECRET`,
  `PLAID_DB` (default `plaid.sqlite3`; holds Sandbox access tokens and synced transactions).
- Seller routes (full sign-in + CSRF): `GET /api/admin/plaid/status`, `POST /api/admin/plaid/link-token`,
  `POST /api/admin/plaid/exchange`, `POST /api/admin/plaid/sandbox-item` (Plaid test bank, no Link screen),
  `POST /api/admin/plaid/sync`, `GET /api/admin/plaid/incoming`, `POST /api/admin/plaid/items/<id>/remove`,
  `GET /api/admin/zelle/<id>/bank-matches` (same-amount suggestions; adds nothing).
- `GET /api/plaid/health` (X-Staff-Key): ok / error code only.
- CLI check against real Sandbox: `PLAID_ENV=sandbox PLAID_CLIENT_ID=... PLAID_SECRET=... python3 plaid_sandbox.py`.

GitHub Actions workflow `.github/workflows/plaid-sandbox.yml` (manual "Run workflow" only, never on pull requests):
offline tests, then the live Sandbox check with repo secrets `PLAID_CLIENT_ID` and `PLAID_SANDBOX_SECRET`,
then, only if "deploy_keys" is ticked, writes the PLAID_* lines into the server's private env through the
PythonAnywhere API (environment `plaid-sandbox`, secret `PA_API_TOKEN`) and reloads the site. Logs show counts
and key names only.
