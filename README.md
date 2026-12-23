# Horreum

Self-hosted, mobile-first home inventory manager built with **Django 6.1.4**, **Python 3.15**, **HTMX**, **Alpine.js**, and **SQLite** (PostgreSQL-ready).

Track what you have, where it sits down to the exact shelf spot (with printable QR codes), when it expires, and what belongs on your shopping list — all in a single Docker container.

> **Status:** Milestone 1 complete (project scaffold, first-run setup, household auth, mobile PWA shell, and Docker Compose). See [ROADMAP.md](ROADMAP.md) for Milestones 2–4 and post-v1 ideas.

## Quick Start (Docker Compose)

1. Start Horreum:
   ```bash
   docker compose up -d --build
   ```
2. Open [http://localhost:8000](http://localhost:8000) in your browser.
3. On first launch, Horreum redirects you to `/setup/` to create your household admin account — no CLI commands required.

All persistent data (SQLite database and auto-generated `.secret_key`) lives in the `horreum_data` volume mounted at `/data`.

See [.env.example](.env.example) for optional configuration (`HORREUM_BASE_URL`, `CSRF_TRUSTED_ORIGINS`, `DATABASE_URL`, `TZ`, etc.).

## HTTPS Note for PWA & Camera QR Scanning

Modern mobile browsers require **HTTPS** (except on `localhost`) to:
- Install Horreum as a Progressive Web App (PWA)
- Grant camera permission for the in-app QR scanner

For home networks, run Horreum behind a reverse proxy with TLS (such as Caddy, Traefik, Nginx Proxy Manager, or Tailscale Serve) and set `HORREUM_BASE_URL` and `CSRF_TRUSTED_ORIGINS` to your `https://` origin.

## Local Development

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python manage.py migrate
DEBUG=true .venv/bin/python manage.py runserver
```

Run tests and system checks:
```bash
.venv/bin/python manage.py check
.venv/bin/python manage.py test
```
