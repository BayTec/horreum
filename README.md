# Horreum

Self-hosted, mobile-first home inventory manager built with **Django 6.1.4**, **Python 3.15**, **HTMX 2**, **Alpine.js 3**, and **SQLite** (PostgreSQL-ready).

Track what you have, where it sits down to the exact shelf spot (with printable QR codes), when it expires, and what belongs on your shopping list — all in a single Docker container with zero Node.js build step.

## Features (v1)

- **Zero-config Docker setup:** Single container with SQLite (WAL mode) and auto-generated persistent `SECRET_KEY` in `/data/.secret_key`.
- **Shared household access:** First-run `/setup/` wizard creates the initial admin account, with household member management in **Settings**.
- **Flexible location hierarchy:** Organize `Room / Area → Storage Unit → Shelf → Spot / Container`, bulk-generate shelf grids (e.g. `3 × 4`), and assign short uppercase QR codes.
- **QR & barcode scanning with printable labels:** Direct `/q/<code>/` URLs for native phone cameras, unified built-in scanner (`html5-qrcode`) for both QR labels and EAN/UPC barcodes with optional OpenFoodFacts auto-fill (supporting variations and detected multi-pack units), and print-ready SVG QR label sheets (`segno`).
- **Price tracking & usage statistics:** Record purchase prices (per base unit or pack unit, variation, and store) across place, barcode, and shopping put-away flows with configurable household display currency. Inspect price history, monthly consumption, turnover rates, and estimated supply with zero-build inline SVG trend and bar charts on product pages and the `/inventory/stats/` dashboard.
- **Multilanguage support (i18n/l10n):** English and German UI translations with localized dates, numbers, quantities, and prices (including German EUR formatting). Set a household default language (admin), override it per user in **Settings**, or switch languages directly on the login and setup screens. Includes a pure-Python `compile_translations` command with zero GNU gettext dependency.
- **REST API & OpenAPI docs:** Django Ninja v1 REST API at `/api/v1/` with interactive OpenAPI docs (`/api/v1/docs`) and schema (`/api/v1/openapi.json`). Generate scoped (`read` or `read_write`), revocable Bearer API tokens (`hrm_...`) in **Settings** for shopping apps, Home Assistant, automations, and AI agents.
- **AI meal suggestions:** Dedicated **Meals** view (`/meals/`) and `/api/v1/ai/` endpoints that suggest recipes prioritizing soon-to-expire stock, save favorites, add missing ingredients straight to the shopping list, and expose a copyable pantry prompt. Works offline with the built-in bilingual (EN/DE) pantry matcher or with any configured OpenAI-compatible (OpenAI, Ollama, OpenRouter) or Anthropic Claude endpoint.
- **Expiration notifications:** Proactive alerts for expiring and expired stock lots via **ntfy**, signed **webhooks**, or **email (SMTP)** with configurable lead time, daily check hour, cooldown deduplication, test buttons, and a recent dispatch log in **Settings**.
- **Inventory, hierarchy & stock lots:** Hierarchical categories (`Tools → Hand Tools, Power Tools`), generic `Product` catalog with optional per-batch variations/brands (e.g. `Coffee` → `Dark Roast`, `Decaf`), optional purchase/pack unit conversions (e.g. `1 box = 24 bottle`), and `StockLot` batches across multiple locations and expiry dates. `default_shelf_life_days` is completely optional.
- **Instant mobile actions with Undo:** One-tap `−1` take, `+1` add, custom take, move (relocate, split, or merge), adjust, and reliable **Undo** directly on QR spot pages and product pages.
- **Live dashboard & filtering:** Home screen highlights expired, expiring soon, low-stock items, and recent activity. Live HTMX search and filters on `/inventory/`.
- **Smart shopping list:** Add ad-hoc items or catalog products, pull live suggestions from low-stock and expiring batches, check off items while shopping, and put purchased items straight back into inventory.
- **Installable PWA:** Mobile-first light/dark UI with web app manifest and service worker.

## Quick Start (Docker Compose)

1. Start Horreum:
   ```bash
   docker compose up -d --build
   ```
2. Open [http://localhost:8000](http://localhost:8000) in your browser.
3. On first launch, Horreum redirects you to `/setup/` to create your household admin account — no CLI commands required.

All persistent data (SQLite database and auto-generated `.secret_key`) lives in the `horreum_data` volume mounted at `/data`.

## Configuration

Copy `.env.example` to `.env` if you want to customize defaults:

| Variable | Default | Description |
| --- | --- | --- |
| `HORREUM_BASE_URL` | *(empty — uses request host)* | Public base URL encoded into printed QR codes (e.g. `https://horreum.home`). |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` | Comma-separated allowed hostnames (`*` when `DEBUG=true`). |
| `CSRF_TRUSTED_ORIGINS` | *(empty)* | Comma-separated HTTPS origins for reverse-proxy deployments. |
| `SECRET_KEY` | *(auto-generated in `/data/.secret_key`)* | Optional fixed Django secret key. |
| `DATABASE_URL` | *(empty — SQLite in `/data/db.sqlite3`)* | Optional PostgreSQL connection URL via `dj-database-url`. |
| `HORREUM_AI_PROVIDER` | *(empty — local matcher)* | Optional AI provider fallback: `disabled`, `openai_compatible`, or `anthropic` (also configurable in **Settings**). |
| `HORREUM_AI_BASE_URL` | *(provider default)* | Optional base URL for OpenAI-compatible (e.g. `http://ollama:11434/v1`) or Anthropic endpoints. |
| `HORREUM_AI_API_KEY` | *(empty)* | Optional API key fallback for configured AI providers (not required for local Ollama). |
| `HORREUM_AI_MODEL` | *(provider default)* | Optional model name override (e.g. `gpt-4o-mini`, `llama3.2`, `claude-3-5-haiku-latest`). |
| `TZ` | `UTC` | Default timezone for dates and expiry calculations (can also be changed anytime in **Settings**). |
| `DEBUG` | `false` | Set `true` only for local development. |

## HTTPS Note for PWA & Camera QR Scanning

Modern mobile browsers require **HTTPS** (except on `localhost`) to:
- Install Horreum as a Progressive Web App (PWA)
- Grant camera permission for the in-app QR scanner

For home networks, run Horreum behind a reverse proxy with TLS (such as Caddy, Traefik, Nginx Proxy Manager, or Tailscale Serve) and set `HORREUM_BASE_URL` and `CSRF_TRUSTED_ORIGINS` to your `https://` origin.

## Architecture

- **Backend:** Django `6.1.4` on Python `>=3.15` (`gunicorn` + `whitenoise`)
- **Frontend:** Django Templates + vendored HTMX `2.0.4`, Alpine.js `3.14.9`, and `html5-qrcode` `2.3.8` in `static/vendor/` + custom CSS (`static/css/horreum.css`)
- **Apps:**
  - `core` — First-run setup, auth, household members, dashboard, PWA manifest/service worker, `/health/`
  - `locations` — Location hierarchy, bulk grid creator, `/q/<code>/`, QR scanner, SVG label sheets
  - `inventory` — `Category`, `Product`, `StockLot`, `StockEvent`, `PriceRecord` with domain logic in `inventory/services.py` and analytics/SVG chart builders in `inventory/stats_services.py`
  - `shopping` — `ShoppingListItem`, low-stock/expiring suggestions, put-away flow in `shopping/services.py`
  - `api` — Django Ninja REST API (`/api/v1/`) with Bearer token auth (`core/api_tokens.py`), OpenAPI docs, and AI meal endpoints (`core/ai_services.py`)

Domain logic is intentionally isolated in per-app `services.py` modules so future REST API (e.g. Django Ninja) and AI agent integrations can reuse it directly.

## Local Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python manage.py migrate
DEBUG=true .venv/bin/python manage.py runserver
```

Run checks and tests:
```bash
.venv/bin/python manage.py compile_translations --check
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py test -v 2
```

## Roadmap

See [ROADMAP.md](ROADMAP.md) for completed v1 milestones and planned post-v1 ideas (alternative products, price tracking, usage statistics, barcode scanning, notifications, REST API, and AI recipe suggestions).

## License

Horreum is open-source software licensed under the [MIT License](LICENSE).
