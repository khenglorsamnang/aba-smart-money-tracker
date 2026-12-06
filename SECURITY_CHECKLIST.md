# Security Checklist

- [ ] Replace `SESSION_SECRET`, `TRANSACTION_API_KEY`, and webhook secrets.
- [ ] Restrict CORS to HTTPS storefront/admin origins.
- [ ] Configure MongoDB authentication/TLS and encrypted backups.
- [ ] Keep Telegram bot and merchant secrets server-side.
- [ ] Reject stale or malformed Telegram `initData`.
- [ ] Verify every customer order is isolated by customer ID.
- [ ] Require Idempotency-Key on checkout.
- [ ] Never trust frontend prices, stock, delivery fees, or totals.
- [ ] Require official callback verification before paid status.
- [ ] Never store card numbers, PINs, passwords, or OTPs.
- [ ] Restrict Telegram admin IDs and every callback.
- [ ] Log admin order and inventory actions.
- [ ] Add rate limiting at proxy/application level in production.
- [ ] Configure HTTPS, CSP, monitoring, and alerting.
