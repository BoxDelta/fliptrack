# CODEMAP — FlipTrack (fork of flipdesk 1.6.2)

Canonical build files are at the repo root (`Dockerfile`, `docker-compose*.yml`, `requirements.txt`).
`app/Dockerfile`, `app/docker-compose*.yml`, `app/requirements.txt` are stale older copies — ignore them.

## Request flow (template → database)

1. Browser hits a URL → `app/main.py` `auth_guard` middleware: public paths (`web.PUBLIC_PATHS`) pass; otherwise loads `User` from session, enforces MFA enrolment and admin-only paths (`web.ADMIN_PATHS`), counts unread `Notification`s into `request.state.unread`.
2. FastAPI routes to a handler in `app/routers/*.py`; handlers take `db: Session = Depends(db.get_db)` (one SQLAlchemy session per request).
3. GET: handler queries models (`app/models.py`) directly or via `app/services/*`, then `web.render(request, "x.html", ctx)` → Jinja2 template in `app/templates/` extending `base.html` (sidebar nav, `static/app.css`, `static/app.js`). `render` injects `user`, `csrf`, `flashes`, `admin`, `unread`; filters `money`, `pct`, `dt`.
4. POST: template form includes hidden `_csrf`; handler calls `await web.form(request)` (CSRF check) → mutates model objects → `db.commit()` → `web.redirect(url, request, "flash msg")` (303, PRG pattern).
5. DB: `app/db.py` engine (SQLite WAL by default, `/data/flipdesk.db`; Postgres/MariaDB via env). `init_db()` on startup runs `create_all` + auto-adds new nullable columns — no Alembic.
6. Settings: `settings.get(KEY)` reads env > `config.yml` > `settings` table > `REGISTRY` default (15 s cache). Edited in `/settings` grouped by REGISTRY group.
7. Background: `services/scheduler.py` (APScheduler, in-process, single worker) runs eBay sync, automations, backups, issue alerts.

Example: `ledger.html` form → `POST /ledger/save` (`routers/ledger.py`) → `web.form` → `Expense` row → commit → redirect `/ledger` → `GET /ledger` queries `Expense` → `render("ledger.html")`.

## Core modules

- `app/main.py` — FastAPI app, lifespan (init_db, backfills, scheduler), auth middleware, router registration list.
- `app/web.py` — Jinja env + filters, `render`, `form` (CSRF), `flash`, `redirect`, public/admin path lists.
- `app/db.py` — engine, `SessionLocal`, `get_db`, `init_db` (create tables + add-column migration).
- `app/config.py` — env/config.yml loading, `DATA_DIR`, `CONFIG_DIR`, `DATABASE_URL`, `APP_NAME`, `AUTH_MODE`.
- `app/settings.py` — `REGISTRY` of UI-editable settings (key → default, type, secret, group, label, help), `get`/`set_one`/`set_many`.
- `app/util.py` — dates, money formatting, password hashing, field encryption.
- `app/cli.py` — break-glass admin commands (`python -m app.cli`).

## Routers (`app/routers/`)

- `account.py` — `/account*`: profile, password, MFA/TOTP, recovery codes, passkeys.
- `auth.py` — `/setup`, `/login`, `/login/mfa`, `/logout`, OIDC login/callback, passkey sign-in.
- `data.py` — `/data*`: CSV/JSON export & import, restore, backups.
- `ebay_setup.py` — `/settings/ebay*`, `/ebay/connect|callback|manual-code|declined`, `/sync/{job}`, `/ebay/account-deletion`, `/privacy`. **eBay**
- `inventory.py` — `/inventory*` (list, new, detail, edit, delete, write-off, note, merge, quick-edit), `/bulk-buys*`, `/listings` (eBay), `/uploads/{path}`.
- `ledger.py` — `/ledger*` expenses, `/mileage*`.
- `linking.py` — `/api/search/listings|items`, link listing ⇄ item. **eBay**
- `locations.py` — `/locations*` shelf locations, QR labels (HTML/PDF), `/l/{code}`, `/scan`.
- `pwa.py` — manifest, service worker, offline page, favicons.
- `recon.py` — `/inventory/reconcile` shelf-count sheet (HTML/PDF).
- `reports.py` — `/` dashboard, `/reports/income`, `/reports/tax`.
- `sales.py` — `/sales*` list, manual sale, detail, edit, delete.
- `system.py` — `/settings` (+ per-group save), users, alerts test, OIDC test, `/automations`, `/issues`, `/notifications`, `/jobs`.

## Models (`app/models.py`)

- `User` (`users`) — local/OIDC accounts, admin flag, TOTP, session epoch.
- `Passkey` (`passkeys`) — WebAuthn credentials → users.
- `Setting` (`settings`) — key/value store behind `settings.py`.
- `EbayAccount` (`ebay_accounts`) — OAuth tokens for the connected seller. **eBay**
- `Location` (`locations`) — shelf/bin with QR code.
- `BulkBuy` (`bulk_buys`) — lot purchase whose cost is allocated across items.
- `Item` (`items`) — inventory item: cost, status, SKU → location, bulk_buy.
- `Listing` (`listings`) — eBay listing mirror → item. **eBay**
- `ItemEvent` (`item_events`) — per-item history log → item.
- `Sale` (`sales`) — sale/order with price, fees, shipping, profit → item.
- `FinanceTransaction` (`finance_transactions`) — raw eBay finances rows (fees, labels, ads). **eBay**
- `Expense` (`expenses`) — ledger expense with receipt → item/bulk_buy.
- `MileageEntry` (`mileage`) — business miles.
- `AutomationLog` (`automation_log`) — relist/reprice/promote actions. **eBay**
- `Notification` (`notifications`) — in-app alerts (unread badge).
- `JobRun` (`job_runs`) — scheduler run history.
- `DeletionNotice` (`deletion_notices`) — eBay marketplace account-deletion notices. **eBay**

## Services (`app/services/`)

- `authn.py` — sessions, login/MFA steps, TOTP, recovery codes, throttling.
- `automations.py` — end-and-relist, repricing, delayed promotion. **eBay**
- `data_io.py` — full JSON export/import, CSV import/export, backups.
- `ebay.py` — eBay OAuth + REST + Trading API client. **eBay**
- `issues.py` — error detection (unlinked, missing cost, etc.) + alerts.
- `labels.py` — QR label layouts, HTML + PDF.
- `linking.py` — listing ⇄ item linking, search, suggestions, merge. **eBay**
- `locations.py` — location codes, assignment, scan parsing, backfill.
- `notify.py` — notifications + ntfy/Discord/webhook/email push.
- `oidc.py` — OpenID Connect SSO client + user provisioning.
- `passkeys.py` — WebAuthn registration/authentication.
- `recon.py` — reconciliation rows + PDF.
- `reports.py` — profit summaries, insights, income statement, tax report, data checks.
- `scheduler.py` — APScheduler jobs: sync, automations, backups, alerts.
- `sync.py` — pull listings, orders, finances from eBay; fee attribution. **eBay**

## Front end

- `app/templates/base.html` — layout + sidebar `nav()` macro; every page extends it.
- `app/static/app.css`, `app/static/app.js` — single stylesheet and script; `chart.umd.min.js`, `jsQR.js` vendored.

## FlipTrack additions (`app/fliptrack/`)

- `hooks.py` — `install(app)`: everything that wires FlipTrack in (see CLAUDE.md hook points); `EBAY_PATHS`, `hide_ebay()`.
- `models.py` — FlipTrack tables: `CatalogModel` (`ft_catalog_models`: name, category, pattern regex, manual resale, active); `Lead` (`ft_leads`: title, price, city, url, source, body, status lead|negotiating|bought|skipped, model_id (None = needs review), model_locked, km, resale_override, paid, item_id, notes); `ItemDetail` (`ft_item_details`: item_id PK/FK cascade, serial); `TestRun` (`ft_tests`: item_id, kind, passed, max_temp_c, results_json, log_path, source bench|manual, run_at); `ItemStage` (`ft_item_stage`: item_id PK, stage testing|ready|repair|parts — kept here, not in flipdesk's items.status).
- `local.py` — local selling: `categories()`, `sale_presets()` (FLIPTRACK_SALE_PRESETS "Name=fee%"), `sync_marketplaces()`, serial get/set/find.
- `routers/items.py` — wraps flipdesk's item create/edit POSTs to save the serial.
- `testing.py` — testing (phase 3): `CHECKLISTS` per kind (gpu, ram, storage, cpu, psu, pc), `kind_for(category)`, bench token (`FLIPTRACK_BENCH_TOKEN`, `token_ok`), `parse_bench` / `parse_manual` → `record()` (stores the run, log under `DATA_DIR/test_logs/`, fills a missing serial or flags a mismatch, sets the stage: passed → ready, failed → repair or parts), `queue()`; `listing_line(run)` ("Tested Dec 10, 2026: driver loads, …" from the latest run if it passed), `CHECK_LABELS`, `item_from_code()` (scan text → item id: label URL `/I/12`, item/test page URL, number, or serial).
- `deals.py` — deal inbox (phase 4): `SEED` catalog (GPUs, CPUs, RAM kits; `ensure_catalog` seeds once), `Matcher` (title → exactly one model, else a review reason; `EXCLUDE_RE` sends bundles/whole PCs/laptops/wanted ads to review), `parse_price` / `parse_city` (cities from `FLIPTRACK_DEAL_TRAVEL`) / `url_key` / `title_key`, `Comps` (your own non-cancelled sales in the last year, matched by item title), `Rules` (FLIPTRACK_DEAL_* settings), `score()` (profit = R(1−f) − P − T − travel − R·b; walk-away = most you can pay and clear max(floor, ROI·P), rounded down to $5; offer ≈ 85%; verdict buy/negotiate/skip/needs_value/review), `inbox()`, `add_lead()` (dedupe by link, or title within 30 days; price changes noted), `rematch()`, `buy()` (lead → Item with cost + event), leads token.
- `routers/deals.py` — `/deals` (tabs inbox/review/bought/skipped), `/deals/new` (quick add, paste an ad), `/deals/{id}` (score breakdown, pick model, edit, buy, status), `/deals/models` (catalog: try a title, add/edit/delete; re-matches open leads), `/settings/fliptrack/leads` (token, n8n setup steps, API docs; admin), `POST /api/leads` (one lead or `{"leads": [...]}`; leads token required; answers verdict/profit/offer/walk_away/confidence).
- `feeds/alerts.js` — lead feeds (phase 4b): `parseAlert({html, text})` → `[{title, price, city, url, source}]` for Kijiji / Craigslist saved-search alert emails (finds ad links, unwrapping tracking redirects; city from Kijiji's URL or Craigslist's "(place)"). Plain JS, no imports, so n8n's Code node runs it as-is. Tests: `tests/feeds/alerts.test.js` + `tests/feeds/fixtures/`.
- `serve.py` — the desktop service: http, plus https on `FLIPTRACK_HTTPS_PORT` with its own certificate authority (under `CONFIG_DIR/https`), one process. Tested by `desktop/test-install.sh`.
- `feeds/poll.js` — the lead feed that runs today, without n8n: AgentMail → `alerts.js` → `/api/leads` → label `fliptrack-seen`; desktop notice when it starts failing. Installed as a systemd user timer by `desktop/install-leads.sh`; keys in `~/.config/fliptrack/leads.env`, filled once by `desktop/leads-env-from-n8n.js`. Test: `tests/test_ft_leadpoll.py` (needs node).
- `feeds/build_workflow.py` — writes `feeds/n8n-lead-feeds.json` (every 5 min: list an AgentMail inbox → skip messages labelled `fliptrack-seen` → get each message's html/text → Code node = alerts.js + glue → POST `{"leads": [...]}` to `/api/leads` → label the message `fliptrack-seen`; inbox address and FlipTrack URL in a Settings node; AgentMail key and leads token are Header Auth credentials made in n8n). No credentials in the file; fixed workflow id. Served at `/settings/fliptrack/leads/n8n-workflow.json`.
- `routers/testing.py` — `/testing` (queue with stage filters), `/testing/{id}` (checklist form, results, stage), `/testing/runs/{id}/log`, `/settings/fliptrack/bench` (token, setup commands; admin via /settings), `/fliptest.py` (script download, public), `POST /api/items/{id}/tests` (public to the session check; bench token required); `/i/{id}` + `/I/{id}` (item QR label link → item page); `/testing/scan` (camera/USB scanner) → `/testing/go?q=` → `/testing/{id}`; `/testing/labels` + `/testing/labels.pdf` (item QR labels via `app.services.labels`; `ids=1,2` or ticked `pick` boxes; links use `phone.label_base`; the last size is kept in the `ft_label_layout` cookie; item pages link here via `ft_item_sub.html`). Scan/label routes are registered before `/testing/{iid}`.
- `bench/fliptest.py` — bench script for a Linux or Windows test PC, stdlib only. Windows (phase 3c, `WIN`): readings via `ps()` (PowerShell CIM → JSON) with pure parsers `parse_win_cpu/memory/gpus/inventory/disks`, `parse_lhm` (LibreHardwareMonitor WMI temps), `parse_smart_scan` (smartctl --scan), `win_physical_drive` (raw read speed); GPU stress is manual there (you run FurMark/Heaven while it samples temps). `builtin_cpu_stress` / `ram_pattern_test` replace stress-ng / memtester when missing (both OSes). Linux: `setup`, `gpu`, `cpu`, `ram`, `storage`, `pc` (whole PC: CPU stress, RAM size, SMART on every drive, GPU driver + optional stress, network, USB, audio, displays, port questions); `gpu` also runs memtest_vulkan for VRAM (`--vram-minutes`, skipped if not installed); `--item` takes a number or a scanned label URL (`--simulate`, `--dry-run`, `--on-fail parts`); parsers for nvidia-smi, `sensors -j`, `smartctl -j`, lscpu, lsblk, memtest_vulkan and label text are pure functions, and `pc_inventory(root)` reads a fakeable /sys + /proc (tested).
- `phone.py` — phase 3c: `https_url()` / `lan_http_url()` (env from `config/https/lan.env`, written by `tools/https-setup.sh`), `ca_pem()` (Caddy's local CA under `CONFIG_DIR/https/data`), `fingerprint()`, `label_base(request)` (FLIPTRACK_LABEL_URL → LAN https address → request base; item labels no longer use flipdesk's PUBLIC_URL), `qr_svg` (keeps case, unlike `labels.qr_svg`).
- `routers/phone.py` — `/settings/fliptrack/phone` (Phone & HTTPS: setup steps, CA download QR + fingerprint, Android/iPhone trust steps, https scan link QR; admin via /settings) and `/ft-https/fliptrack-ca.crt` (public: the phone fetches it before signing in).
- HTTPS deployment: `docker-compose.https.yml` (Caddy `https` service on :8443 as uid 1000, `tls internal`; passes `lan.env` to flipdesk), `tools/https/Caddyfile`, `tools/https-setup.sh` (LAN IP → `config/https/lan.env`, `COMPOSE_FILE=…` in `.env`, `--off`). Linux app launcher: `tools/install-linux.sh` + `tools/fliptrack-launcher.sh`.
- `routers/ft_settings.py` — `/settings/fliptrack` (theme, simple menu or desktop starfield, hide eBay, categories, sale presets); saving reschedules jobs.
- `routers/dashboard.py` — `/` FlipTrack dashboard when the simple menu is on (KPI tiles, stock aging, recent sales); else, or with `?period=`, falls through to flipdesk's `reports.dashboard`. flipdesk's dashboard is also at `/reports/overview`.
- `nav.py` — simple menu map: `SECTIONS` (sidebar section → tabs → flipdesk paths, with admin/ebay/account flags) and `menu(path, …)` which picks the current section/tab. Templates `ft_sidebar.html`, `ft_tabs.html`, `ft_bottombar.html` (phone).
- Desktop UI, only when `FLIPTRACK_UI=orbit` (set by `desktop/install.sh`'s unit and `desktop/run-trial.sh`): `orbit.py` (`ON`; `RAIL` map + `menu()` for the left rail and section tabs, `badges()`, `whole()` filter, `home_context()` / `ring()` for Home; `ONLY_ORBIT` / `ONLY_WEB` settings hidden in the other UI), `templates_orbit/` (searched first: `base.html` frame with rail, phone bottom bar and bare pages; `ft_dashboard.html` Home, always shown at `/` unless `?period=`; `ft_deals.html` list + side panel, selection by `/deals?tab=&sel=ID`); Stock screens override flipdesk's `inventory`, `item_detail` (tabs Overview/Tests/Sales/History: all panes server-rendered, a small script hides the others; data from `orbit.item_view` = `ot_item`), `item_form`, `quick_edit`, `bulk_buys`, `bulk_detail`, `locations`, `location_detail`, `reconcile`, `labels_print` (copy with screen-only styles; keep the sheet markup in step). Bench and Scan screens override `ft_testing`, `ft_testing_item`, `ft_item_labels`, `ft_bench`, `ft_testing_scan` and flipdesk's `scan` (the two scanner templates carry a copy of the scripts: keep them in step; with no camera they add `.nocam`, which puts the typed/USB-scanner box first); the rail names both scanners under Scan. Section tabs sit under each page's title bar (`orbit.under_title`, so flipdesk pages need no edit). Sales, Books, Alerts, Settings, sign-in pages, the full report and the Deals subpages keep their web templates and are restyled by CSS alone (flat ruled sections); the only copies are `ft_settings` and `recovery_codes` (emoji removed). `base.html` marks a webview without passkeys (`html.ot-nopk`: controls hidden, note reworded) and CSS hides the install-app bits. A change to one of the overridden templates must be repeated here; `tests/test_ft_orbit.py --parity` compares forms, fields, links and script hooks (every redesigned page) and fails on anything missing, and `--walk` checks that the feature map is reachable from Home (exceptions in its `allowed()`, `static/orbit.css` (restyles app.css variables and controls; CSS also hides links to hidden eBay pages), `static/sky.js` (starfield, `FLIPTRACK_STARS`), `static/fonts/Orbit*.woff` (`ORBIT-FONTS.txt`, OFL).
- `routers/branding.py` — FlipTrack manifest, favicon and apple-touch-icon (override flipdesk's pwa routes).
- `templates/ft_settings.html`; testing: `ft_testing.html`, `ft_testing_item.html`, `ft_testing_scan.html`, `ft_item_labels.html`, `ft_bench.html`; deals: `ft_deals.html`, `ft_deal.html`, `ft_deal_new.html`, `ft_deal_models.html`, `ft_deal_setup.html`; `ft_item_sub.html` also shows the test stage badge.
- `static/` (served at `/ft-static`) — `fliptrack.css` (logo mark, section tabs, phone bottom bar), `terminal.css` (Terminal theme), `logo.svg`, `icons/*.png`, `fonts/` JetBrains Mono woff2 (OFL, `fonts/OFL.txt`).
- Tests: `tests/test_fliptrack.py`, `tests/test_ft_local.py`, `tests/test_ft_testing.py` (incl. Windows bench, faked), `tests/test_ft_deals.py`, `tests/test_ft_feeds.py`, `tests/test_ft_phone.py`, `tests/test_ft_orbit.py` (desktop UI; reruns itself without `FLIPTRACK_UI`).
