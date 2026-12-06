# Fashion Store — Telegram Mini App

This repository now combines the existing FastAPI/MongoDB Telegram finance service with a premium dark clothing commerce backend and customer Mini App. Existing finance collections and routes remain unchanged; fashion collections use separate MongoDB collections.

Project audit, route coverage, setup, and role details are documented in [PROJECT_AUDIT.md](./PROJECT_AUDIT.md), [API_COMPATIBILITY_REPORT.md](./API_COMPATIBILITY_REPORT.md), [TELEGRAM_BOT_SETUP.md](./TELEGRAM_BOT_SETUP.md), and [ADMIN_RBAC.md](./ADMIN_RBAC.md). Current implementation status and outstanding work are in [IMPLEMENTATION_PLAN.md](./IMPLEMENTATION_PLAN.md).

## Implemented

- Telegram WebApp `initData` verification and signed application sessions.
- Fashion categories, products, variants, carts, coupons, wishlists, and server-calculated checkout.
- Idempotent checkout and atomic reserved-stock updates.
- Order lifecycle states and customer/user isolation.
- COD payment records and manual ABA/PayWay provider fallback.
- Modular FastAPI commerce routes under `/api/v1`.
- React + Vite JavaScript storefront (the existing project has no TypeScript configuration) with dark luxury styling, Khmer/English switching, Telegram safe-area hooks, and bottom navigation.
- A responsive role-aware React admin dashboard at `/admin`, backed by the existing Telegram bearer session and backend permission checks; includes catalog search/filter/sort, product editing, inventory metrics/history, order search/details/printing, customer spend/history, and report export.
- Admin catalog, category, inventory, order, payment, customer, coupon, shipping, report, staff, and settings APIs.
- Telegram admin order callbacks, product/inventory/customer views, and paid-sales summary.

Commerce APIs and Telegram workflows are a partial implementation, not a claim that every route or payment integration in the master prompt is production-ready. See the compatibility report for unsupported endpoints and the payment setup guide for required merchant-side work.

## Commerce API

- `POST /api/v1/auth/telegram`
- `GET /api/v1/categories`
- `GET /api/v1/products`
- `GET /api/v1/products/{product_id}`
- `GET /api/v1/cart`
- `PUT /api/v1/cart/items`
- `DELETE /api/v1/cart/items/{variant_id}`
- `POST /api/v1/checkout`
- `GET /api/v1/orders`
- `POST /api/v1/orders/{order_id}/cancel`
- `GET|POST|DELETE /api/v1/wishlist`
- `GET /api/v1/admin/orders`
- `GET /api/v1/admin/orders/{order_id}`
- `PATCH /api/v1/admin/orders/{order_id}/status`
- `POST /api/v1/inventory/variants/{variant_id}/adjust`
- `GET /api/v1/admin/reports/overview`

Cart and customer endpoints require `Authorization: Bearer <session>`. Checkout requires `Idempotency-Key`.

### Store admin dashboard

Open `/admin` in the React app or use the **Open store admin dashboard** entry on the profile screen. The dashboard authenticates with the same Telegram Mini App bearer session and calls `/api/admin/me` before rendering protected data. The API remains authoritative for all permissions; a customer session cannot gain admin access by changing the UI.

The dashboard uses `/api/admin/*` for catalog, category, collection, inventory, payment, customer history, report, coupon, shipping zone/method, staff, settings, and audit-log operations. Order listing, details, and status changes use the compatible `/api/v1/admin/orders` routes. Refund records are explicitly for external/manual refunds already processed; they do not call ABA or move funds. Products and categories are loaded from Mongo-backed APIs; an empty product list remains empty and offers a create action. Product/category images currently use public URLs because no upload endpoint exists. See [API_COMPATIBILITY_REPORT.md](./API_COMPATIBILITY_REPORT.md) for route names, schema differences, and remaining gaps.

A personal finance tracker for recording transaction data that you are authorized to provide, summarizing it, and sending Telegram alerts.

## Integration and security limits

This project does **not** connect to ABA Mobile, scrape bank data, access iPhone notifications, or request ABA passwords, PINs, or OTPs. Use an ABA-approved integration if one is available, or enter/import data from a statement you are authorized to use. No ABA account connection is implied.

Transaction creation is protected by `X-API-Key`. Keep `.env` private. Telegram reports are restricted to `TELEGRAM_CHAT_ID`; set `TELEGRAM_ALLOWED_USER_IDS` for group chats or whenever the chat may be used by more than one person.

## Requirements

- Python 3.14 (supported by the current dependency ranges and Render's Python runtime)
- MongoDB local or Atlas
- Telegram bot token from BotFather
- Node.js and npm (for the optional dashboard)

## Windows PowerShell setup

### Quick start

```powershell
# Run from the repository folder. Creates .env only if it does not exist.
.\run-local.ps1
```

First make sure MongoDB is running. On the first run, `run-local.ps1` creates `.env` if needed, creates `.venv`, installs backend packages if missing, and starts the API with Telegram polling. It never replaces an existing `.env`.

Open `http://127.0.0.1:8081/docs` to check the API. Press **Ctrl+C** to stop it.

To run the storefront, open a **second** PowerShell window:

```powershell
Set-Location .\frontend
npm install # first run only
npm run dev
```

Then open `http://127.0.0.1:5173`. Telegram-only features require opening the app through your configured Telegram Mini App.

### Optional configuration

Edit `.env` without pasting its contents into chat, tickets, or logs:

- `MONGODB_URI`: MongoDB connection string.
- `MONGODB_DATABASE`: existing database name; startup does not drop collections.
- `TRANSACTION_API_KEY` and `SESSION_SECRET`: use different random secrets, at least 32 characters for production.
- `API_BASE_URL`: local FastAPI URL; use `http://127.0.0.1:8081`.
- `TELEGRAM_BOT_TOKEN`: token from BotFather. Leave blank to run the API without the bot.
- `TELEGRAM_WEBHOOK_ENABLED`: `false` for local polling; `true` for a deployed HTTPS webhook.
- `TELEGRAM_WEBHOOK_URL`: production HTTPS URL ending in `/telegram/webhook`; not required for polling.
- `TELEGRAM_WEBHOOK_SECRET`: production webhook secret, 1-256 letters, numbers, `_`, or `-`.
- `TELEGRAM_ADMIN_IDS`: comma-separated positive Telegram user IDs authorized as bootstrap store owners.
- `TELEGRAM_CHAT_ID`: your numeric Telegram chat ID (get it from `/start`).
- `TELEGRAM_ALLOWED_USER_IDS`: optional comma-separated numeric Telegram user IDs.
- `TELEGRAM_POLL_INTERVAL_SECONDS`: polling wait interval, greater than zero.
- `TELEGRAM_DROP_PENDING_UPDATES`: default `false`; set `true` only when intentionally discarding queued updates.
- `TELEGRAM_WEEKLY_REPORT_HOUR` and `TELEGRAM_MONTHLY_REPORT_HOUR`: local Cambodia time, 0-23; both default to 08:00.
- `TESSERACT_CMD` and `OCR_LANGUAGES`: optional OCR executable path and installed language packs. Scanned PDFs require the Tesseract executable and matching language data in addition to the Python package.
- `TIMEZONE`: defaults to `Asia/Phnom_Penh`.

Do not paste tokens, credentials, or `.env` contents into logs, source control, or support requests.

Generate secret values locally in PowerShell (copy each output directly into the matching `.env` value):

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

## Start the project manually

Start MongoDB first. For local development, set `TELEGRAM_WEBHOOK_ENABLED=false` and `TELEGRAM_BOT_TOKEN` in `.env`, then run:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8081 --reload
```

The API is at `http://127.0.0.1:8081`; interactive API documentation is at `http://127.0.0.1:8081/docs`. With polling mode, the application initializes once, removes any previously registered webhook, and starts long polling. A public HTTPS tunnel is not required. Run exactly one application worker/process for this bot token; simultaneous polling processes conflict at Telegram.

Open the bot in Telegram and send `/start`. The bot replies with setup guidance and available commands. For the existing finance reporting commands, set `TELEGRAM_CHAT_ID`; restrict users with `TELEGRAM_ALLOWED_USER_IDS`. Store admin commands additionally require an active admin or a configured `TELEGRAM_ADMIN_IDS` entry.

If you change from production webhook to local polling, polling startup calls Telegram `deleteWebhook`; it does not call `setWebhook`. Use a separate bot token for development when possible.

### Polling startup says another instance owns the bot

Only one polling process may use a given bot and MongoDB deployment. Press **Ctrl+C** in other terminals running `run-local.ps1` or Uvicorn, including a reloader left behind after startup failed. If the previous process crashed, allow its 90-second MongoDB lease to expire before retrying. If another machine or deployment is still polling, stop it first; do not clear a live polling lease manually. The local script enables Uvicorn reload, so stop the whole script with Ctrl+C rather than terminating only its worker process.

## Telegram commands

- `/start`, `/help`
- `/today`, `/week`, `/month`, `/year`
- `/balance` — only displays MongoDB balance records explicitly marked `verified: true`; no balance is inferred from transactions.
- `/history` — recent transactions

If FastAPI or MongoDB is temporarily unavailable, the bot reports that gracefully and remains running. API requests use a timeout and retry connection/server failures.

The bot also supports `/categories`, `/top_expenses`, and `/import_help`. It sends scheduled weekly reports on Monday and monthly reports on the first day of each month; set each report hour separately with the environment variables above.

### Verified transaction alerts

The backend persists notification jobs in MongoDB and a background worker sends them; transaction creation and statement confirmation do not wait for Telegram. Transaction alerts are queued only for records with `verification_status` of `reviewed` or `statement_confirmed`. Regular `POST /api/v1/transactions` records start as `unverified`; a verified source or explicit review is required before an alert is enqueued. Test events, deleted records, and unverified statement previews never generate transaction alerts.

Money-in messages use 🟢 and a `+` amount; money-out messages use 🔴 and a `-` amount. They show amount, currency, Cambodia-local date/time, description, and a reference when present. Currency values remain independent; there is no conversion. Telegram supports HTML emphasis but not arbitrary text colors.

ABA description parsing extracts a counterparty, a `REF#` reference, a short known transaction label, and an embedded date/time when present. The complete statement description is retained as `original_description`; extraction does not replace the source text. An explicit transaction timestamp is preferred. When the statement date has date-only precision, a matching timestamp in the description supplies the time; if no exact time is available, the alert shows only the date instead of `00:00`. Dynamic text is HTML-escaped.

The queue has a unique `(transaction_id, notification_type)` index, delivery status, attempt count, timestamps, and a credential-safe error type. It retries Telegram failures with exponential backoff up to `NOTIFICATION_MAX_ATTEMPTS`, then marks the job `dead_letter`. When Telegram credentials are absent, jobs remain pending rather than being discarded. Delivery is at-least-once: a process crash after Telegram accepts a message but before success is recorded can result in a duplicate message.

For production notifications, configure `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and optionally `TELEGRAM_ALLOWED_USER_IDS`. Transaction alerts are sent only to the configured chat. A verified statement import will enqueue alerts automatically. Do not mark invented or unverified transactions reviewed just to test Telegram. For a real Telegram connectivity check, the API-key-protected `POST /api/v1/notifications/test` sends a generic system test message (not a financial transaction); inspect delivery status with `GET /api/v1/notifications/status`. Automated tests mock Telegram and never send messages to a real chat.

## Deploy one web service to Render

Create one **Web Service** from this repository and select the **Free** instance type. Do not create a Background Worker. Configure:

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check path: `/health`

Set these environment variables in Render (use the actual `onrender.com` URL assigned to the service):

| Variable | Value |
| --- | --- |
| `MONGODB_URI` | MongoDB Atlas connection URI for the tracker database |
| `MONGODB_DATABASE` | `aba_money_tracker` (or your chosen database name) |
| `APP_ENVIRONMENT` | `production` |
| `TRANSACTION_API_KEY` | A long random secret for the existing API |
| `SESSION_SECRET` | A separate random secret, at least 32 characters |
| `API_BASE_URL` | The service URL, for example `https://your-service.onrender.com` |
| `TELEGRAM_BOT_TOKEN` | Token from BotFather |
| `TELEGRAM_WEBHOOK_ENABLED` | `true` |
| `TELEGRAM_WEBHOOK_URL` | `https://your-service.onrender.com/telegram/webhook` |
| `TELEGRAM_WEBHOOK_SECRET` | Random 1-256 character string containing only letters, numbers, `_`, or `-` |
| `TELEGRAM_CHAT_ID` | Numeric private chat or group ID authorized for scheduled reports |
| `TELEGRAM_ALLOWED_USER_IDS` | Optional comma-separated numeric user IDs |
| `TIMEZONE` | `Asia/Phnom_Penh` |

Render supplies `PORT`; do not hardcode a port in the Render start command. Set a strong `SESSION_SECRET` and `TRANSACTION_API_KEY`, both at least 32 characters. The app registers the configured webhook at startup only when `TELEGRAM_WEBHOOK_ENABLED=true`. It validates Telegram's `X-Telegram-Bot-Api-Secret-Token` header and deduplicates update IDs in MongoDB before queuing updates. `GET /health` checks MongoDB and returns only service status and name.

After deployment, open the bot in Telegram and send `/start`. The bot replies with the chat ID; configure that value and redeploy. Send `/help`, then test `/today`, `/week`, `/month`, `/year`, `/balance`, `/history`, `/categories`, `/top_expenses`, and `/import_help`. Verify the service reports healthy at `https://your-service.onrender.com/health`. Never share or log the bot token, webhook secret, database URI, or API key.

Render's Free Web Service can sleep after inactivity. Telegram may need to wait for the service to wake before webhook updates are processed, and scheduled reports can be delayed or missed while the service is asleep. The free instance does not provide guaranteed 24/7 availability; no paid worker or polling fallback is used. Atlas and Vercel free-tier availability, quotas, and terms can change, so confirm current plans and usage limits before relying on a $0/month deployment.

### Local verification commands

Run unit tests without a live Telegram token or MongoDB connection:

```powershell
python -m pytest -q
```

For local HTTP checks, run the app in one PowerShell terminal:

```powershell
$env:PORT = "8081"
python -m uvicorn app.main:app --host 127.0.0.1 --port $env:PORT
```

In a second PowerShell terminal, check health:

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8081/health"
```

For local API-only runs, leave `TELEGRAM_BOT_TOKEN` unset. For local bot testing, set `TELEGRAM_WEBHOOK_ENABLED=false`; no webhook URL or webhook secret is required. For production, set it to `true` and configure the public HTTPS webhook URL and secret.

### Telegram run modes

Local polling:

```powershell
$env:TELEGRAM_WEBHOOK_ENABLED = "false"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8081
```

In Telegram, send `/start` to the bot. This is a live integration test and requires a valid token, network access, and MongoDB. Automated tests do not contact Telegram.

Production webhook:

```text
APP_ENVIRONMENT=production
TELEGRAM_WEBHOOK_ENABLED=true
TELEGRAM_WEBHOOK_URL=https://your-domain.example/telegram/webhook
TELEGRAM_WEBHOOK_SECRET=<random letters, numbers, underscore, hyphen>
```

Set these in the hosting provider's secret environment configuration. Never run webhook and polling consumers concurrently for the same bot. If using polling in production, run one instance/worker only.

PowerShell connectivity check (use the value configured as `TRANSACTION_API_KEY` without printing it):

```powershell
$headers = @{ "X-API-Key" = "your-local-transaction-api-key" }
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8081/api/v1/notifications/test" -Headers $headers
Start-Sleep -Seconds 3
Invoke-RestMethod -Uri "http://127.0.0.1:8081/api/v1/notifications/status" -Headers $headers
```

The test alert is queued and delivered by the backend worker. The combined FastAPI service handles interactive commands through Telegram webhooks; no separate bot process is needed. Backend transaction notifications use the configured Bot API token directly.

## Normalized event ingestion and live updates

There is no ABA Mobile API client or ABA-native webhook adapter in this project. The optional `POST /api/v1/integrations/aba/webhook` endpoint accepts only this application's normalized transaction-event schema; it is disabled by default with `ABA_INTEGRATION_ENABLED=false`. Do not enable it or describe it as an ABA connection unless you have an authorized provider integration and a reviewed adapter that maps its documented payload to this contract. `ABA_API_BASE_URL` and `ABA_API_KEY` are placeholders and are not used to connect to ABA.

When an authorized upstream system is configured, it must send `X-ABA-Event-ID`, `X-ABA-Timestamp` (Unix seconds), and `X-ABA-Signature`. The signature is `HMAC-SHA256(WEBHOOK_SECRET, timestamp + "." + exact_raw_request_body)` and may be prefixed with `sha256=`. This is a project-defined signing contract, not an ABA protocol. The signed JSON body must match `RealtimeTransactionEvent` in `app/schemas.py`; its required fields include a unique `event_id`, provider account ID, event type, direction, positive decimal amount, USD/KHR currency, timezone-aware occurrence time, and description. Replays outside the configured timestamp window are rejected. Event IDs and provider/account/reference pairs are deduplicated.

`GET /api/v1/integrations/aba/status` requires `X-API-Key` and reports whether the optional endpoint is enabled; `authorized_adapter_configured: false` means no actual ABA adapter is present. `POST /api/v1/transactions/test-event` is separately gated by `TRANSACTION_TEST_EVENTS_ENABLED=true`, `APP_ENVIRONMENT=development`, and the API key. These simulated events are unverified, excluded from financial totals, and must never be treated as bank records.

Verified transactions create durable Telegram notification jobs. Failed deliveries retry with exponential delay up to `NOTIFICATION_MAX_ATTEMPTS`; exhausted jobs are marked `dead_letter` and can be inspected through the API-key-protected `/api/v1/notifications` and `/api/v1/notifications/status` endpoints. The queue is at-least-once: if Telegram accepts a message but the process crashes before recording success, a retry can send a duplicate. No software-side status can guarantee exactly-once delivery across that boundary.

The dashboard uses authenticated Server-Sent Events at `GET /api/v1/dashboard/events` (`X-API-Key`) to refresh after transactions arrive, and reconnects with bounded backoff. It combines an in-process event signal with MongoDB polling so other API workers can be observed too. Keep this authenticated endpoint private; deployments must support streaming responses and should disable proxy buffering for it. No bank credentials, ABA passwords, PINs, or OTPs belong in this integration.

## Dashboard

In another PowerShell terminal:

```powershell
Set-Location .\frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173` and enter the API key configured in `TRANSACTION_API_KEY`. The dashboard defaults to All Time, keeps KHR and USD separate, and supports period and custom date filtering, server-side transaction search/filter/sort/pagination, CSV export, analytics charts, and statement preview/confirmation. To create a production build, run `npm run build` in `frontend`. The frontend uses Rollup's official WebAssembly build so Windows Application Control does not need to be weakened to permit the native add-on.

Statement PDFs are processed in memory and the original file is not retained. Parsed preview rows and statement metadata remain in MongoDB until an administrator removes them; protect the database with authentication, TLS, and encrypted disks/backups. Uploads are limited to 10 MiB and 100 pages by default (`MAX_STATEMENT_SIZE_BYTES` and `MAX_STATEMENT_PAGES`).

## Create a transaction

Example in PowerShell (replace the API key with the value configured in `.env`):

```powershell
$headers = @{ "X-API-Key" = "replace-with-your-secret"; "Content-Type" = "application/json" }
$body = @{
    transaction_id = "demo-0001"
    direction = "income"
    amount = 25.50
    currency = "USD"
    occurred_at = "2026-12-04T10:30:00+07:00"
    description = "Transfer received"
    category = "Transfer"
    source = "manual"
} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8081/api/v1/transactions" -Headers $headers -Body $body
```

Transactions are stored in UTC as MongoDB Decimal128 amounts. API money values are returned as decimal strings to preserve cents exactly. A unique transaction reference prevents duplicate records and repeat alerts. If Telegram delivery fails, the transaction remains saved and its notification job is retried in the background.

## Analytics and currency handling

- `GET /api/v1/analytics/today`
- `GET /api/v1/analytics/week`
- `GET /api/v1/analytics/month`
- `GET /api/v1/analytics/year`
- `GET /api/v1/transactions`
- `GET /api/v1/balance`
- `GET /api/v1/analytics/categories`
- `GET /api/v1/analytics/top-expenses`
- `POST /api/v1/statements/upload` (PDF preview only; explicit confirmation is required to import)

PDF previews extract embedded text and detected tables; unruled ABA statement layouts are also read using their column positions. Scanned pages use OCR when configured. Parser output and reconciliation are shown for review; a transaction is only included in financial summaries after explicit statement confirmation (or a separate review action).

### Confirming a statement preview

Confirmation requires the API key and a transaction list taken from the saved preview. The dashboard sends reviewed descriptions, category overrides, and an optional local account label; transaction IDs, amount, direction, currency, dates, references, balances, and OCR confidence are taken from the saved preview on the server. Descriptions are bounded to 10,000 characters and are not truncated. The preview keeps the original extracted rows after confirmation. Confirmation is idempotent: retrying a completed confirmation returns `already_confirmed` without inserting transactions again.

An account label is optional and is not a bank credential. A confirmed statement updates a verified balance only when opening and closing balances are present, currencies match, reconciliation succeeds, and an account label is supplied. The verified-balance record retains its account, currency, opening/closing values, date, and source statement. A consecutive-statement opening-balance mismatch does not overwrite the previous verified balance. No balance is inferred from transaction totals. This local label is not independently authenticated against ABA.

Example request (replace the ID and values with rows from the preview; this example is synthetic):

```http
POST /api/v1/statements/{statement_id}/confirm
X-API-Key: <TRANSACTION_API_KEY>
Content-Type: application/json
```

```json
{
  "transactions": [
    {
      "transaction_id": "stmt-example",
      "reference_number": "example-reference",
      "direction": "expense",
      "amount": "12.50",
      "currency": "USD",
      "occurred_at": "2026-12-04T10:00:00+07:00",
      "description": "Reviewed description",
      "category": "Food",
      "balance_after": "0.00",
      "source": "aba_statement"
    }
  ],
  "account_id": "ABA checking"
}
```

Successful confirmation returns `status`, `statement_id`, `imported_count`, `duplicate_count`, and `balance_verification_status` (`verified` only when reconciliation and account/date checks pass). Invalid fields return FastAPI validation details; the dashboard formats those into field-specific messages. Every row in the saved preview must be included exactly once; the endpoint rejects missing or duplicate rows instead of silently omitting transactions. This personal tracker has one shared API-key security boundary, not per-user accounts or per-statement user ownership.

## Dashboard and transaction APIs

- `GET /api/v1/dashboard/summary?period=all&currency=USD&start_date=2026-01-01&end_date=2026-12-31`
- `GET /api/v1/dashboard/cashflow?period=all&currency=USD`
- `GET /api/v1/dashboard/categories?period=all&currency=USD`
- `GET /api/v1/transactions?page=1&limit=25&currency=USD&category=Food&direction=expense&search=cafe&sort_by=occurred_at&sort_order=desc`
- `GET /api/v1/statements`

Dashboard summaries and charts include only `reviewed` and `statement_confirmed` transactions; deleted, internal-transfer, unverified, pending, and rejected records do not affect financial totals. The transaction-management table can still show unverified records for review. MongoDB’s unique `transaction_id` index prevents duplicate transaction records. The legacy `/api/v1/analytics/{period}` and `/api/v1/transactions` array response remain supported; adding `page` to the transaction request opts into the paginated `{items,page,limit,total,total_pages}` response.

The summary returns separate currency entries with income, expense, net cash flow, income/expense counts, transaction count, and spending categories. The fixed spending categories are Food, Shopping, Transportation, Bills, Healthcare, Education, Transfer, and Other Expenses. All Time cashflow is bucketed monthly; daily/weekly periods remain date-bucketed. A verified balance is returned only from explicitly verified, account-associated statement data. Different currencies are never converted or added together. The tracker does not infer a starting or closing balance from income and expenses.

PowerShell API check (run locally; use the key from `.env` without printing it):

```powershell
$headers = @{ "X-API-Key" = "your-local-transaction-api-key" }
Invoke-RestMethod -Uri "http://127.0.0.1:8081/api/v1/dashboard/summary?period=all&currency=USD" -Headers $headers
```

Reports include income, expenses, net cash flow, transaction counts, expense categories, and savings rate (net divided by income). USD and KHR are calculated separately using `Decimal`/MongoDB Decimal128 for financial totals. Calendar periods use the configured timezone and are stored/queried in UTC.

## Operations, backups, and recovery

- `GET /health` checks FastAPI and MongoDB connectivity. A `503` means MongoDB is unavailable; restore connectivity before retrying writes.
- Application and bot logs are JSON lines. They include timestamp, level, logger, and message; do not add tokens, API keys, MongoDB URIs, statement contents, or full transaction payloads to log messages.
- Install MongoDB Database Tools and back up the database on a schedule. Keep the `mongodump` configuration (including its URI) outside the project, restrict its Windows ACL to the service/operator account, and encrypt backup storage. Example PowerShell commands:

```powershell
$backup = Join-Path "$env:USERPROFILE\aba-backups" (Get-Date -Format "yyyyMMdd-HHmmss")
New-Item -ItemType Directory -Force -Path $backup | Out-Null
mongodump --config "$env:USERPROFILE\aba-backups\mongodump.yaml" --db aba_money_tracker --out $backup
if ($LASTEXITCODE -ne 0) { throw "MongoDB backup failed" }
```

The private `mongodump.yaml` should contain the MongoDB URI and must not be committed or printed. Periodically restore a backup to a separate verification database using `mongorestore --config ... --nsFrom "aba_money_tracker.*" --nsTo "aba_money_tracker_restore_check.*" <backup-folder>`, then verify `/health`, indexes, and representative records against that isolated database. For production recovery, stop writes, preserve the failed database for investigation, restore only after selecting the intended backup, and verify data before reopening the service. Never use `--drop` against a live database without an approved recovery plan.

## Run tests

```powershell
python -m pytest -q
```

MongoDB and Telegram are mocked in tests; no live bank or Telegram integration is used.

Run the frontend request-contract tests and production build from `frontend`:

```powershell
npm test
npm run build
```
