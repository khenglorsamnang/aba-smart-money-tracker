# Telegram Bot Setup

## Configuration

Copy `.env.example` to `.env` only if a local `.env` does not already exist. Never replace or commit an existing `.env`.

Required for bot access:

- `TELEGRAM_BOT_TOKEN`: token from BotFather.
- `TELEGRAM_ADMIN_IDS`: comma-separated positive Telegram user IDs for bootstrap Owner accounts.
- `TELEGRAM_WEBHOOK_ENABLED=false` for local polling, or `true` for webhook mode.
- `TIMEZONE=Asia/Phnom_Penh`.

## Local polling

Run MongoDB first, then start the combined service:

```powershell
.\run-local.ps1
```

In polling mode, startup removes a previous Telegram webhook without dropping pending updates by default. A renewable MongoDB lock prevents another app instance from becoming a poller. Do not start multiple local processes with a different MongoDB database if you expect the same lock to coordinate them.

To intentionally discard updates, set `TELEGRAM_DROP_PENDING_UPDATES=true`. This choice applies when deleting the prior webhook and when polling starts.

## Production webhook

Configure the externally reachable HTTPS URL and random secret:

```text
TELEGRAM_WEBHOOK_ENABLED=true
TELEGRAM_WEBHOOK_URL=https://your-domain.example/telegram/webhook
TELEGRAM_WEBHOOK_SECRET=<letters-numbers-underscore-hyphen>
```

The app validates `X-Telegram-Bot-Api-Secret-Token`, rejects malformed updates, and records update IDs before queuing them. Run one webhook deployment mode per bot token; never run polling and webhook consumers simultaneously.

## Current bot commands

- Finance commands remain available: `/today`, `/week`, `/month`, `/year`, `/balance`, `/history`, `/categories`, `/top_expenses`, and `/import_help`.
- `/start` and `/help` provide bot setup/help text.
- `/orders` lists recent orders and offers View, Confirm, Reject, Processing, Ship, and Complete actions where current status allows.
- `/products [search]`, `/stock`, `/lowstock`, `/customers`, and `/sales` provide restricted read-only store views.
- `/sales [today|week|month|all]` reports store revenue from paid, non-cancelled orders; date boundaries use the configured timezone.
- `/today`, `/week`, and `/month` preserve the existing finance reports and also append the matching store-sales report for admins with `reports.read`. `/year` remains a finance-only report.
- There is no interactive stock adjustment command, and cancellation stock-release failures require manual review.

The notification worker queues new orders, pending/confirmed/rejected payments, order status changes, and low/out-of-stock transitions for active admins. Telegram delivery retries are tracked separately and do not roll back store operations. Payment confirmation remains an authorized manual verification; no ABA provider API integration is claimed.

## Admin onboarding

1. Get the Owner's numeric Telegram ID from Telegram's account ID helper or bot update.
2. Set it in `TELEGRAM_ADMIN_IDS` and restart the API.
3. The bootstrap ID resolves to an active Owner without writing a database record.
4. An Owner can create Manager/Staff accounts through `POST /api/admin/admins` using a signed Mini App bearer session.

Telegram Bot API calls require network access. The pytest suite mocks bot startup/updates and does not require real Telegram credentials.
