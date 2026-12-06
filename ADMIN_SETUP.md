# Admin Setup

1. Set `TELEGRAM_ADMIN_IDS` to explicit Telegram numeric user IDs.
2. Optionally create an active `admins` document for richer role metadata.
3. Open `/admin` in the React app (or use the Profile screen's admin link) from the authenticated Telegram Mini App.
4. The dashboard fetches `/api/admin/me` before rendering and uses its returned permission list only for navigation; every API operation independently checks backend permissions.
5. Use the web admin API only through an authenticated store bearer session.
6. Every order status change and inventory adjustment creates an audit-log entry.
7. Separate owner, manager, and staff permissions before granting operational access.

No Telegram hidden button or customer role grants admin access. Telegram callbacks must match the explicit admin-ID or active-admin check on every request.
