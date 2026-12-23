# Horreum Roadmap

## v1 Milestones

### Milestone 1 — Project Scaffold, Auth & Docker (Done)
- Python `>=3.15` (Docker `python:3.15.3-slim`) and Django `6.1.4`
- Vendored HTMX 2 and Alpine.js 3 with custom mobile-first CSS (light/dark mode, zero Node.js dependency)
- SQLite WAL mode by default (`/data/db.sqlite3`) with optional `DATABASE_URL` support for PostgreSQL
- Auto-generated and persisted `SECRET_KEY` in `/data/.secret_key`
- First-run `/setup/` wizard to create the initial household admin account
- Shared household login and member management (HTMX add/remove)
- Installable PWA (`manifest.webmanifest`, service worker, SVG/PNG icons)
- Single-container `Dockerfile`, `docker-compose.yml`, and `/health/` endpoint

### Milestone 2 — Locations, QR Scanner & Printable Labels (Done)
- Flexible `Location` tree (`parent` self-FK, `kind`: room/unit/shelf/spot/container, optional `row`/`column`, unique short `code`)
- Bulk shelf-grid creator (e.g. `3 rows × 4 positions`)
- `/q/<code>/` direct URL landing screen (works from native phone camera)
- In-app QR camera scanner (`html5-qrcode`) for continuous scanning sessions
- Print-ready SVG QR label sheets powered by `segno`

### Milestone 3 — Inventory, Stock Lots & Dashboard (Done)
- `Category`, `Product`, `StockLot`, and `StockEvent` models
  - Note: `default_shelf_life_days` on `Product` is **optional/nullable** — batches can have explicit `expires_at` dates entered when placed, and non-perishable items (e.g. toilet paper) don't need expiry tracking.
- Business logic isolated in `services.py` modules for reuse by future API/AI layers
- Take / Place / Move workflows on `/q/<code>/` and `/inventory/` with instant one-tap `-1` and Undo toast
- Live HTMX search and filters (`Category`, `Location`, `Low Stock`, `Expiring`, `Expired`)
- Dashboard cards populated with real expiring/low-stock/total/location counts

### Milestone 4 — Shopping List, Tests & Open-Source Polish
- `ShoppingListItem` model (linked `Product` or ad-hoc text, `source`: manual / low_stock / expiring)
- Live suggestion panel based on `min_quantity` and expiring/expired stock
- Mobile check-off and "Put checked items away" flow directly into inventory
- Comprehensive test suite across all apps and open-source `LICENSE` / polish

---

## Post-v1 Backlog (Unscheduled)
- **Alternative products:** Link substitute brands/suppliers (e.g. alternate oat milk when the primary one is out of stock).
- **Price tracking:** Record purchase prices on products/lots and track price changes over time.
- **Usage statistics:** Monthly consumption metrics (e.g. milk per month), item turnover rate, and price trend charts.
- **Barcode scanning:** EAN/UPC scanning with OpenFoodFacts auto-fill.
- **Expiration notifications:** Alerts via `ntfy`, webhooks, or email.
- **REST API & external integrations:** Django Ninja API with OpenAPI docs for external shopping-list apps.
- **AI agent integrations:** Recipe and meal suggestions based on available and soon-to-expire stock.
- **Top-level / hierarchical categories:** Group categories under top-level parent categories (e.g. `Tools` → `Hand Tools`, `Power Tools`), supporting parent/child category organization and filtering by either top-level or subcategory.
- **Multilanguage support (i18n):** Internationalize UI strings and date/number formatting (Django i18n/l10n) with a selectable household or per-user language.
