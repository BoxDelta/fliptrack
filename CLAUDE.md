# FlipTrack

Fork of flipdesk (MIT) — FastAPI, SQLAlchemy 2, Jinja2, SQLite, Docker. Read `CODEMAP.md` before exploring; it maps every router, model and service.

## Commands (run from repo root)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest ruff pypdf   # once
DATA_DIR=.dev/data CONFIG_DIR=.dev/config .venv/bin/uvicorn app.main:app --reload --port 8080   # dev server
for t in tests/test_{app,auth,adfees,linking,locations,recon}.py; do .venv/bin/python "$t" >/dev/null && echo "PASS $t" || echo "FAIL $t"; done  # tests
.venv/bin/ruff check --isolated --select E,F --ignore E501,E701,E702 app/fliptrack tests   # lint new code (must be clean)
docker compose up --build    # container on :8080, data in ./data and ./config
```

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

- `app/db.py` `init_db()` — import `app.fliptrack.models` so new tables are created.
- `app/main.py` — include FlipTrack routers; mount `/ft-static` for `app/fliptrack/static`.
- `app/web.py` — add `app/fliptrack/templates` to the Jinja loader search path.
- `app/settings.py` `REGISTRY` — add `FLIPTRACK_*` settings (theme, hide eBay).
- `app/templates/base.html` — Terminal stylesheet `<link>`, FlipTrack nav links, `{% if not hide_ebay %}` around eBay nav.
- `app/services/scheduler.py` — skip eBay jobs when `FLIPTRACK_HIDE_EBAY` is on.

(None of these are made yet — first session was documentation only.)
