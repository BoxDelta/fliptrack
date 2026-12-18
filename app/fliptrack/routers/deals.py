"""Deal inbox (/deals), catalog models (/deals/models), intake setup (/settings/fliptrack/leads, admin)
and the intake API.

POST /api/leads is public to the session check (n8n has no browser login) and checks the leads token
itself: `Authorization: Bearer <FLIPTRACK_LEADS_TOKEN>`.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from ...db import get_db
from ...web import form, redirect, render
from .. import deals as D
from ..local import categories
from ..models import CatalogModel, Lead

router = APIRouter()
TABS = {"inbox": "Inbox", "review": "Needs review", "bought": "Bought", "skipped": "Skipped"}


def _lead(db: Session, lid: int) -> Lead:
    lead = db.get(Lead, lid)
    if lead is None:
        raise HTTPException(404, "Lead not found")
    return lead


@router.get("/deals")
def inbox_page(request: Request, tab: str = "inbox", sel: str = "", db: Session = Depends(get_db)):
    tab = tab if tab in TABS else "inbox"
    rows = D.inbox(db, tab)
    # Desktop UI: the row shown in the side panel (?sel=ID, else the first one).
    picked = next((r for r in rows if str(r["lead"].id) == sel), None)
    return render(request, "ft_deals.html", {"rows": rows, "sel": picked or (rows[0] if rows else None), "picked": picked is not None, "tab": tab, "tabs": TABS, "counts": D.counts(db),
                                             "verdicts": D.VERDICTS, "statuses": D.STATUSES, "rules": D.Rules.load()})


@router.get("/deals/new")
def new_page(request: Request):
    return render(request, "ft_deal_new.html", {"cities": sorted(D.travel_map())})


@router.post("/deals/new")
async def new_save(request: Request, db: Session = Depends(get_db)):
    f = await form(request)
    try:
        lead, created = D.add_lead(db, {k: f.get(k) for k in ("title", "price", "city", "url", "source", "body", "km", "notes")})
    except D.BadLead as e:
        return redirect("/deals/new", request, str(e), "err")
    if not created:
        return redirect(f"/deals/{lead.id}", request, "Already in the inbox (same link or title): opened that lead.", "err")
    if f.get("again"):
        return redirect("/deals/new", request, f"Added “{lead.title}”. Add another.")
    return redirect(f"/deals/{lead.id}", request, "Lead added." if lead.model_id else "Lead added. It needs a model: pick one below.")


@router.get("/deals/{lid:int}")
def lead_page(request: Request, lid: int, db: Session = Depends(get_db)):
    lead = _lead(db, lid)
    D.ensure_catalog(db)
    matcher = D.Matcher(db)
    return render(request, "ft_deal.html", {
        "lead": lead, "s": D.score_one(db, lead), "why": matcher.match(lead.title).reason if not lead.model_id else "",
        "models": db.query(CatalogModel).order_by(CatalogModel.category, CatalogModel.name).all(),
        "verdicts": D.VERDICTS, "statuses": D.STATUSES, "rules": D.Rules.load()})


@router.post("/deals/{lid:int}")
async def lead_save(request: Request, lid: int, db: Session = Depends(get_db)):
    f = await form(request)
    lead = _lead(db, lid)
    try:
        lead.price = D._f(f.get("price"))
        lead.km = D._f(f.get("km"))
        lead.resale_override = D._f(f.get("resale_override"))
    except D.BadLead as e:
        return redirect(f"/deals/{lid}", request, str(e), "err")
    lead.city = (f.get("city") or "").strip()[:120] or None
    lead.source = (f.get("source") or "").strip()[:60] or None
    lead.notes = (f.get("notes") or "").strip() or None
    url = (f.get("url") or "").strip()[:1000]
    lead.url, lead.url_key = (url or None), D.url_key(url)
    mid = f.get("model_id") or ""
    if mid == "auto":
        lead.model_locked = False
        m = D.Matcher(db).match(lead.title)
        lead.model_id = m.model.id if m.model else None
    elif mid.isdigit() and db.get(CatalogModel, int(mid)):
        lead.model_id, lead.model_locked = int(mid), True
    elif mid == "":
        lead.model_id, lead.model_locked = None, True
    db.commit()
    return redirect(f"/deals/{lid}", request, "Saved.")


@router.post("/deals/{lid:int}/status")
async def lead_status(request: Request, lid: int, db: Session = Depends(get_db)):
    f = await form(request)
    lead = _lead(db, lid)
    st = f.get("status") or ""
    if st not in ("lead", "negotiating", "skipped") or lead.status == "bought":
        return redirect(f"/deals/{lid}", request, "Can't change that lead's status.", "err")
    lead.status = st
    db.commit()
    back = f.get("back") or f"/deals/{lid}"
    return redirect(back if back.startswith("/deals") else "/deals", request,
                    {"skipped": "Skipped.", "negotiating": "Marked as negotiating.", "lead": "Back in the inbox."}[st])


@router.post("/deals/{lid:int}/buy")
async def lead_buy(request: Request, lid: int, db: Session = Depends(get_db)):
    f = await form(request)
    lead = _lead(db, lid)
    if lead.status == "bought":
        return redirect(f"/inventory/{lead.item_id}" if lead.item_id else f"/deals/{lid}", request, "Already bought.", "err")
    try:
        paid = D._f(f.get("paid"))
    except D.BadLead as e:
        return redirect(f"/deals/{lid}", request, str(e), "err")
    if paid is None:
        return redirect(f"/deals/{lid}", request, "Enter what you paid.", "err")
    it = D.buy(db, lead, paid)
    return redirect(f"/inventory/{it.id}", request, f"Bought for ${paid:g}: added to inventory.")


# ---------- catalog models

@router.get("/deals/models")
def models_page(request: Request, test: str = "", db: Session = Depends(get_db)):
    D.ensure_catalog(db)
    matcher = D.Matcher(db)
    comps = D.Comps(db, matcher)
    models = db.query(CatalogModel).order_by(CatalogModel.category, CatalogModel.name).all()
    rows = [{"m": m, "sold": comps.of(m.id), "bad": D.check_pattern(m.pattern)} for m in models]
    tested = matcher.match(test) if test.strip() else None
    return render(request, "ft_deal_models.html", {"rows": rows, "test": test, "tested": tested, "categories": categories(),
                                                   "good": D.GOOD_COMPS})


async def _model_form(request: Request) -> tuple[dict, str]:
    f = await form(request)
    data = {"name": " ".join((f.get("name") or "").split())[:120], "category": (f.get("category") or "Other").strip()[:60] or "Other",
            "pattern": (f.get("pattern") or "").strip()[:500]}
    err = "" if data["name"] and data["pattern"] else "A model needs a name and a pattern."
    err = err or D.check_pattern(data["pattern"]) and f"Pattern error: {D.check_pattern(data['pattern'])}"
    try:
        data["resale"] = D._f(f.get("resale"))
    except D.BadLead as e:
        err = err or str(e)
    data["active"] = f.get("active") != "0"
    data["delete"] = f.get("delete") == "1"
    return data, err


@router.post("/deals/models")
async def model_add(request: Request, db: Session = Depends(get_db)):
    data, err = await _model_form(request)
    if not err and db.query(CatalogModel).filter(CatalogModel.name == data["name"]).first():
        err = f"There's already a model called “{data['name']}”."
    if err:
        return redirect("/deals/models", request, err, "err")
    db.add(CatalogModel(name=data["name"], category=data["category"], pattern=data["pattern"], resale=data["resale"]))
    db.commit()
    n = D.rematch(db)
    return redirect("/deals/models", request, f"Added {data['name']}." + (f" {n} lead(s) re-matched." if n else ""))


@router.post("/deals/models/{mid}")
async def model_save(request: Request, mid: int, db: Session = Depends(get_db)):
    m = db.get(CatalogModel, mid)
    if m is None:
        raise HTTPException(404)
    data, err = await _model_form(request)
    if data["delete"]:
        db.query(Lead).filter(Lead.model_id == mid).update({"model_id": None, "model_locked": False})
        db.delete(m)
        db.commit()
        n = D.rematch(db)
        return redirect("/deals/models", request, f"Deleted {m.name}." + (f" {n} lead(s) re-matched." if n else ""))
    if not err and db.query(CatalogModel).filter(CatalogModel.name == data["name"], CatalogModel.id != mid).first():
        err = f"There's already a model called “{data['name']}”."
    if err:
        return redirect(f"/deals/models#m{mid}", request, err, "err")
    m.name, m.category, m.pattern, m.resale, m.active = data["name"], data["category"], data["pattern"], data["resale"], data["active"]
    db.commit()
    n = D.rematch(db)
    return redirect(f"/deals/models#m{mid}", request, f"Saved {m.name}." + (f" {n} lead(s) re-matched." if n else ""))


# ---------- intake setup + API

@router.get("/settings/fliptrack/leads")
def leads_setup(request: Request):
    base = str(request.base_url).rstrip("/")
    from ..feeds.build_workflow import NAME
    return render(request, "ft_deal_setup.html", {"token": D.leads_token(), "base": base, "workflow_name": NAME})


@router.get("/settings/fliptrack/leads/n8n-workflow.json")
def leads_workflow():
    """The n8n workflow that feeds Kijiji / Craigslist alert emails in (no credentials in it)."""
    from ..feeds.build_workflow import OUT
    return FileResponse(OUT, media_type="application/json", filename="fliptrack-lead-feeds.json")


@router.post("/settings/fliptrack/leads/token")
async def leads_new_token(request: Request, db: Session = Depends(get_db)):
    await form(request)
    D.new_leads_token(db)
    return redirect("/settings/fliptrack/leads", request, "New leads token made. Update it wherever you use it (n8n).")


@router.post("/api/leads")
async def api_leads(request: Request, db: Session = Depends(get_db)):
    """One lead ({title, price, city, url, source, body, km, notes}) or {"leads": [...]} (up to 200)."""
    if not D.token_ok(request.headers.get("authorization")):
        return JSONResponse({"error": "Missing or wrong leads token (Authorization: Bearer …)"}, status_code=401)
    try:
        data = await request.json()
    except ValueError:
        return JSONResponse({"error": "Send JSON"}, status_code=400)
    many = isinstance(data, dict) and isinstance(data.get("leads"), list)
    items = data["leads"] if many else [data]
    if not items or len(items) > 200 or not all(isinstance(x, dict) for x in items):
        return JSONResponse({"error": "Send a lead object, or {\"leads\": [...]} with 1 to 200 of them"}, status_code=400)
    base = str(request.base_url).rstrip("/")
    D.ensure_catalog(db)
    matcher = D.Matcher(db)
    out = []
    for x in items:
        try:
            lead, created = D.add_lead(db, x, matcher)
        except D.BadLead as e:
            out.append({"error": str(e), "title": str(x.get("title") or "")[:120]})
            continue
        s = D.score_one(db, lead)
        out.append({"id": lead.id, "created": created, "title": lead.title, "price": lead.price, "city": lead.city,
                    "model": s["model"].name if s["model"] else None, "verdict": s["verdict"],
                    "profit": round(s["profit"], 2) if s["profit"] is not None else None,
                    "offer": s["offer"], "walk_away": s["walk"], "confidence": s["confidence"], "url": f"{base}/deals/{lead.id}"})
    if not many:
        r = out[0]
        return JSONResponse(r, status_code=400 if "error" in r else (201 if r["created"] else 200))
    return JSONResponse({"results": out, "created": sum(1 for r in out if r.get("created"))}, status_code=200)
