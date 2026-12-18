# FlipTrack

Fork of flipdesk (MIT) — FastAPI, SQLAlchemy 2, Jinja2, SQLite, Docker. Read `CODEMAP.md` before exploring; it maps every router, model and service.

## Commands (run from repo root)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest ruff pypdf   # once
DATA_DIR=.dev/data CONFIG_DIR=.dev/config AUTH_MODE=none .venv/bin/uvicorn app.main:app --reload --port 8091   # dev server (:8080 is often taken by a running flipdesk container)
for t in tests/test_{app,auth,adfees,linking,locations,recon}.py; do FLIPTRACK_HIDE_EBAY=false .venv/bin/python "$t" >/dev/null && echo "PASS $t" || echo "FAIL $t"; done  # upstream tests (they exercise eBay pages)
.venv/bin/python tests/test_fliptrack.py && .venv/bin/python tests/test_ft_local.py && .venv/bin/python tests/test_ft_testing.py && .venv/bin/python tests/test_ft_deals.py && .venv/bin/python tests/test_ft_feeds.py && .venv/bin/python tests/test_ft_phone.py && .venv/bin/python tests/test_ft_orbit.py   # FlipTrack tests (feeds: JS runs on node or in the n8n container)
.venv/bin/ruff check --isolated --select E,F --ignore E501,E701,E702 app/fliptrack tests   # lint new code (must be clean)
docker compose up --build    # container on :8080, data in ./data and ./config
```

Lead feed (box's laptop): a systemd user timer runs `app/fliptrack/feeds/poll.js`, which parses alert emails with `alerts.js` and posts to port 8092. After changing either, run `./desktop/install-leads.sh`. The n8n workflow is switched off; `tests/test_ft_feeds.py` still checks its file, so also run `build_workflow.py` after changing `alerts.js`. Never create n8n credentials or API keys yourself.

- Tests are plain scripts (`if __name__ == "__main__"`), not pytest functions; each makes its own temp DATA_DIR. `tests/test_passkeys_browser.py` needs Playwright — skip it.
- Upstream flipdesk code has ~19 pre-existing E/F lint hits; do not fix them (keeps upstream diffs small).
- `.dev/` and `.venv/` are local only; never commit them.

## Rules

1. Keep `LICENSE` untouched. README keeps the credit line: "Based on flipdesk by thecreativeone91 (MIT)."
2. New features go in new files under `app/fliptrack/` (routers, models, services, templates, static).
3. Edits to flipdesk files are tiny hook-ins only (an import, a router registration, a nav link, a `{% if %}`). Note each one in the "Hook points" list below.
4. New tables go in new model classes (`app/fliptrack/models.py`, subclassing `app.db.Base`). Never add columns to flipdesk tables; link with a foreign key from your own table instead.
5. The Terminal theme is its own stylesheet (`app/fliptrack/static/terminal.css`), loaded after `app.css`; never edit `app.css` for it.
6. eBay features are hidden by a setting (`FLIPTRACK_HIDE_EBAY` in `settings.REGISTRY`), not deleted. Hiding covers nav links, pages and scheduled eBay jobs.
7. Follow upstream patterns: `Depends(get_db)`, `await web.form(request)` for POSTs (CSRF), `web.render`, `web.redirect` with a flash message.
8. Schema changes: `init_db()` only creates tables and adds nullable columns. No renames/drops.

## Hook points (the only flipdesk edits allowed; keep this list current)

Most wiring happens in `app/fliptrack/hooks.py` `install(app)` (template loader, `ft` Jinja global, app name and PWA icons, `/ft-static` mount, eBay-path guard middleware, FlipTrack routers, and extending `web.PUBLIC_PATHS` at runtime with `/ft-static/`, `/fliptest.py`, `/api/items/` and `/api/leads` — the bench results route and the lead intake route, which check the bench / leads token themselves), so `web.py` and `config.py` are untouched.

- `app/main.py` — import and call `install(app)` just before the flipdesk router loop (FlipTrack's manifest/favicon routes must win).
- `app/settings.py` `REGISTRY` — `FLIPTRACK_THEME`, `FLIPTRACK_SIMPLE_NAV`, `FLIPTRACK_CATEGORIES`, `FLIPTRACK_SALE_PRESETS`, `FLIPTRACK_LABEL_URL`, `FLIPTRACK_BENCH_TOKEN` (secret), `FLIPTRACK_DEAL_*` (floor, min ROI, fee %, cost/km, hourly, hours and risk per category, city distances), `FLIPTRACK_LEADS_TOKEN` (secret), `FLIPTRACK_HIDE_EBAY`, `FLIPTRACK_STARS` (desktop UI starfield) (group `fliptrack`, edited at `/settings/fliptrack`; the bench token is made at `/settings/fliptrack/bench`, the leads token at `/settings/fliptrack/leads`).
- `app/templates/base.html` — icon links point at `/ft-static`; `fliptrack.css` always and `terminal.css` + `terminal.js` (green profit in charts) when `ft.theme == 'terminal'`; `{% if not ft.hide_ebay %}` around the eBay listings, automations and eBay connection nav links and the eBay footer line; FlipTrack settings nav link; `{% if ft.simple_nav %}` swaps the sidebar for `ft_sidebar.html` (flipdesk's links in the `{% else %}`), and includes `ft_tabs.html` at the top of `<main>` and `ft_bottombar.html` after it.
- `app/templates/dashboard.html` — `and not ft.hide_ebay` on the "eBay isn't connected" note.
- `{% if not ft.hide_ebay %}` around eBay-only text and controls in `inventory.html` (eBay # column, Link eBay, empty-state text), `item_detail.html` (eBay listings card), `item_form.html`, `quick_edit.html`, `sales.html`, `sale_form.html`, `ledger.html` (subtitle sentences).
- `app/services/scheduler.py` `reschedule()` — skip sync and relist/promote jobs when `FLIPTRACK_HIDE_EBAY` is on.
- `app/fliptrack/hooks.py` also adds `/ft-https/` to `web.PUBLIC_PATHS` (the CA certificate a phone downloads before signing in).
- `docker-compose.yml` — the upstream placeholder `PUBLIC_URL: https://flip.example.com` is commented out (it made label QR codes point there).
- `app/db.py` `init_db()` — imports `app.fliptrack.models` so FlipTrack tables (`ft_*`) are created.
- `app/templates/bulk_buys.html` — `r['items']` in the Items column (`r.items` printed the dict method; upstream bug).
- `app/templates/item_form.html` — `list="ft-categories"` on Category; `{% include "ft_item_fields.html" %}` (category datalist, serial field); `{% if ft.hide_ebay %}{% include "ft_item_auto_hidden.html" %}{% else %}` around the eBay automation card (hidden inputs keep the flags).
- `app/templates/item_detail.html` — `{% include "ft_item_sub.html" %}` in the subtitle (category, serial).
- `app/templates/sale_form.html` — `{% include "ft_sale_presets.html" %}` (quick-fill buttons) at the top of the form.
- Desktop UI (env `FLIPTRACK_UI=orbit`) adds no flipdesk hooks beyond the `FLIPTRACK_STARS` registry entry: `hooks.install` searches `app/fliptrack/templates_orbit/` first and `static/orbit.css` restyles flipdesk's pages. Without the variable every page renders as before. A new page must also be added to `app/fliptrack/orbit.py` `RAIL`.

Route overrides: `app/fliptrack/routers/items.py` registers POST `/inventory/new` and `/inventory/{iid}/edit` before flipdesk's, calls flipdesk's handler, then saves `ft_serial`. `hooks.install` rewrites `services.reports.MARKETPLACES` in place (local ones first: `local.sync_marketplaces`).

Hidden eBay paths are listed in `hooks.EBAY_PATHS` (404 while hidden). Templates use `ft.hide_ebay` / `ft.theme` / `ft.simple_nav` / `ft.menu(path, admin, auth_mode)`. A new flipdesk page must be added to a section in `app/fliptrack/nav.py` `SECTIONS`, or it is only reachable by URL while the simple menu is on.
