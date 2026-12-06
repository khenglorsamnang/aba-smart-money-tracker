# Deployment Guide

## FastAPI

1. Deploy a Python 3.14-compatible service with MongoDB network access.
2. Start with `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
3. Set every secret through the hosting platform; do not commit `.env`.
4. Configure HTTPS and public CORS origins.
5. Set `TELEGRAM_WEBHOOK_URL` to the deployed `/telegram/webhook` HTTPS endpoint.

## MongoDB

Use MongoDB Atlas or an existing authenticated MongoDB deployment. Confirm that app credentials have read/write access and backups. The service creates indexes at startup; failed index creation must be corrected before launch.

## Customer Mini App

Build `frontend` with `npm run build`, host `frontend/dist` behind HTTPS, set `VITE_API_BASE_URL`, and configure the Mini App URL in BotFather.

The browser must send Telegram `initData` to `POST /api/v1/auth/telegram`. The backend verifies it and returns a signed bearer session.

## Telegram Bot

- Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_URL`, and `TELEGRAM_WEBHOOK_SECRET`.
- Set `TELEGRAM_ADMIN_IDS` to an explicit comma-separated list of Telegram user IDs.
- Configure `/setmenubutton` or BotFather menu data for the deployed HTTPS Mini App URL.

## Required external setup

ABA/PayWay production access remains blocked until the merchant provides:

- Approved merchant and API credentials.
- Official sandbox and production base URLs.
- Official callback verification fields and signature algorithm.
- QR/payment creation request contract.
- Refund and status query contracts.

No production payment endpoint is claimed live until this approved contract is tested.
