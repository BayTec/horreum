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

### Milestone 4 — Shopping List, Tests & Open-Source Polish (Done)
- `ShoppingListItem` model (linked `Product` or ad-hoc text, `source`: manual / low_stock / expiring)
- Live suggestion panel based on `min_quantity` and expiring/expired stock
- Mobile check-off and "Put checked items away" flow directly into inventory
- Comprehensive test suite across all apps and open-source `LICENSE` / polish

---

## Post-v1 Milestones

### Milestone 5 — Daily UX Polish & Timezone (v1.1) (Done)
- **Bottom overlay toasts:** Anchor toast notifications (such as Undo) as a floating overlay at the bottom of the viewport so they are easier to reach with a thumb on mobile and never cause the page layout to jump when appearing or disappearing.
- **Quantity selector for "+ Shop" on product detail:** Allow choosing a quantity (multiple pieces at once, not just 1) when adding a product to the shopping list from its product detail page.
- **Configurable display timezone:** Let the household (or individual users) select a timezone in Settings; keep stored timestamps unchanged (UTC) and convert all displayed dates/times in the UI to the selected timezone.

### Milestone 6 — Rich Inventory Model (Hierarchy, Variations & Units) (v1.2) (Done)
- **Top-level / hierarchical categories:** Group categories under top-level parent categories (e.g. `Tools` → `Hand Tools`, `Power Tools`), supporting parent/child category organization and filtering by either top-level or subcategory.
- **Product variations (per stock batch):** Attach specific brands or variations to individual `StockLot` batches under a generic `Product` (e.g. generic product `Coffee` with batches for `Dark Roast` or `Decaf`), so you can track overall stock for the base item while seeing exactly which variations are on hand.
- **Purchase units & base unit conversion:** Define one base tracking unit per `Product` alongside optional purchase/pack units with conversion factors (e.g. base unit `bottle`, purchase unit `box` = `24` bottles), so adding 1 box automatically adds 24 bottles to stock (integrated into Place and Shopping "Put away").

### Milestone 7 — Capture & Proactive Alerts (v1.3) (Done)
- **Barcode scanning:** EAN/UPC scanning with OpenFoodFacts auto-fill, leveraging product variations and purchase/pack units.
- **Expiration notifications:** Alerts via `ntfy`, webhooks, or email.

### Milestone 8 — Price Tracking & Usage Statistics (v1.4) (Done)
- **Price tracking:** Record purchase prices on products/lots (per purchase unit or base unit and per variation) and track price changes over time.
- **Usage statistics:** Monthly consumption metrics (e.g. milk per month), item turnover rate, and price trend charts.

### Milestone 9 — Multilanguage Support (i18n) (v1.5) (Done)
- **Multilanguage support (i18n):** Internationalize UI strings and date/number formatting (Django i18n/l10n) with a selectable household or per-user language.

### Milestone 10 — Platform & AI Ecosystem (v1.6) (Done)
- **REST API & external integrations:** Django Ninja API with OpenAPI docs for external shopping-list apps.
- **AI agent integrations:** Recipe and meal suggestions based on available and soon-to-expire stock.

---

## Backlog (Unscheduled)
- **Built-in metric unit conversions when stocking up:** Automatically offer standard compatible metric units in stock-in / put-away unit selectors without needing manual product conversion rules—e.g., if a product's base unit is `g`, always allow selecting `kg` (`1 kg = 1000 g`) (and symmetrically `kg` ↔ `g`, `ml` ↔ `L`).
