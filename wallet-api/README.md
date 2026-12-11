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
