# QC Monitoring – Flask starter

A Flask web app starter for the QC Speed & Attendance dashboard.

## Features included
- Password-hashed login, ADMIN and QC roles.
- QC project scoping is checked server-side in routes.
- Admin can create accounts and maintain a separate QC roster.
- CSV performance import (QC NAME, MANHOURS, WORKLOAD, PROJECT, DATE).
- SPEED calculated as WORKLOAD / MANHOURS at display time.
- Attendance PRESENT / ABSENT / UNDERTIME and multiple supplemental cut-time sessions.
- Audit entries for attendance, cut-time, CSV import, user creation and roster additions.
- Office IP allowlist middleware.
- PostgreSQL-ready through `DATABASE_URL`.

## Run locally
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
flask --app app init-db
flask --app app create-admin
flask --app app run
```
Open http://127.0.0.1:5000

For local development, leave `OFFICE_IP_ALLOWLIST` empty. Do not use the Flask development server in production.

## Database
Use the Supabase Postgres connection string (Session pooler recommended for hosted app if direct IPv6 is unavailable). Put it in `DATABASE_URL` as a Render environment variable. Never put database passwords or service-role keys in browser code or GitHub.

## Hosting
This app needs a Python-capable host. Cloudflare Pages is static hosting and does not directly host a conventional Flask/Gunicorn server. `render.yaml` is a deployment starting point. Free web services may sleep, have ephemeral filesystem, and quotas; use Supabase Postgres so data is not stored on the host disk.

## Office IP security
Set `OFFICE_IP_ALLOWLIST=113.19.12.34` only after verifying it is the stable public egress IP. Behind a reverse proxy, `request.remote_addr` may be the proxy IP. Configure a trusted proxy and parse forwarded headers safely, or enforce the allowlist at Cloudflare Access/WAF. Never blindly trust client-supplied `X-Forwarded-For`.
For production, use HTTPS, secure cookie settings, CSRF protection, login rate limiting, password reset, and test project isolation with separate QC accounts before using real records.

## Known next steps before production
- Add CSRF protection and rate limiting.
- Use a secure admin-only account creation workflow and password reset.
- Add edit/deactivate controls for accounts and roster.
- Add a cut-time session listing/deletion/edit view and duration totals.
- Add CSV preview/duplicate-mode confirmation and import history.
- Add server-side audit actor display and robust transaction tests.
- Review IP allowlist behavior with the actual hosting proxy.
- Configure secure cookies and production logging.
- Run automated authorization tests and security review.
