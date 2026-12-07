# Vintage Cafe Website

## Files
- `index.html`: responsive single-page website (`/`) including a live `#menu` section powered by `/api/menu`.
- `admin.html`: staff admin panel (`/admin` or `/admin.html`) to view/manage reservations, cafe orders, cafe menu items, and full database backups/restores.
- `server.py`: Python HTTP server + SQLite backend (`/api/reservations`, `/api/orders`, `/api/menu`, `/api/availability`, `/api/backup/*`, `/api/backups`, `/api/health`).
- `reservations.db`: SQLite database storing reservations, orders, and menu items (auto-created on startup).
- `backups/`: directory storing saved `.db` and `.json` full-data snapshots.
- `business.json`: structured business details for future integrations.

## Run locally
Start the server with `python server.py` and open `http://127.0.0.1:8000/` in a modern browser. Internet is required for Google Fonts and Google Maps.

## Before publishing
1. Replace the illustrative food/interior photos with the cafe's own approved photos.
2. Add the real menu, item descriptions and prices when supplied.
3. Add a verified phone/WhatsApp number and social links if desired.
4. Confirm opening hours for each day.
5. Connect any reservation, ordering or contact form to a real backend before advertising it.

The current page uses only the supplied business details and customer review excerpts. It does not invent menu items, prices, phone numbers or daily opening hours.
