"""Testing pages (/testing), bench setup (/settings/fliptrack/bench, admin) and the bench results API.

POST /api/items/{id}/tests is public to the session check (a bench PC has no browser login) and
checks the bench token itself: `Authorization: Bearer <FLIPTRACK_BENCH_TOKEN>`.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from sqlalchemy.orm import Session

from ...db import get_db
from ...models import Item
from ...services import labels as L
from ...util import utcnow
from ...web import form, redirect, render
from .. import phone
from .. import testing as T
from ..local import get_serial

router = APIRouter()
SCRIPT = Path(__file__).resolve().parent.parent / "bench" / "fliptest.py"
LAYOUT_COOKIE = "ft_label_layout"


def _item(db: Session, iid: int) -> Item:
    it = db.get(Item, iid)
    if it is None:
        raise HTTPException(404, "Item not found")
    return it


@router.get("/testing")
def queue_page(request: Request, stage: str = "", db: Session = Depends(get_db)):
    stage = stage if stage in ("untested", *T.STAGES) else ""
    return render(request, "ft_testing.html", {
        "rows": T.queue(db, stage or None), "stage": stage, "counts": T.counts(db), "stages": T.STAGES,
        "labels": {k: v["label"] for k, v in T.CHECKLISTS.items()}, "summary": T.summary})


# ---------- scan to test, item QR labels (must come before /testing/{iid})

@router.get("/i/{iid}")
@router.get("/I/{iid}")  # labels upper-case the URL (compact QR)
def item_link(iid: int, db: Session = Depends(get_db)):
    """What a phone camera opens when it scans an item label: the item's page."""
    _item(db, iid)
    return redirect(f"/inventory/{iid}")


@router.get("/testing/scan")
def scan_page(request: Request):
    return render(request, "ft_testing_scan.html", {})


@router.get("/testing/go")
def scan_go(request: Request, q: str = "", db: Session = Depends(get_db)):
    """Scanned or typed code → that item's test page (label URL, item number or the part's serial)."""
    iid = T.item_from_code(db, q)
    if iid is None:
        return redirect("/testing/scan", request, f"No item found for “{q.strip()[:80]}”." if q.strip() else "Scan or type something first.", "err")
    return redirect(f"/testing/{iid}")


def _label_items(request: Request, db: Session) -> tuple[list[dict], dict, dict]:
    p = request.query_params
    raw = (p.get("ids") or "").replace(" ", "").split(",") + p.getlist("pick")  # ids=1,2 or ticked boxes (pick=1&pick=2)
    ids = list(dict.fromkeys(int(x) for x in raw if x.isdigit()))[:500]
    items = db.query(Item).filter(Item.id.in_(ids)).order_by(Item.id).all() if ids else []
    base = phone.label_base(request)
    labs = []
    for it in items:
        sn = get_serial(db, it.id)
        sub = " · ".join(x for x in (it.category or "", f"S/N {sn}" if sn else "") if x)
        labs.append({"name": (it.title or "Item")[:70], "code": f"#{it.id}", "sub": sub, "url": T.item_url(base, it.id)})
    try:
        copies = max(1, min(int(p.get("copies") or 1), 20))
        skip = max(0, min(int(p.get("skip") or 0), 29))
    except ValueError:
        copies, skip = 1, 0
    lay = next((x for x in (p.get("layout"), request.cookies.get(LAYOUT_COOKIE)) if x in L.LAYOUTS), "2x1-1")  # last size used
    opts = {"layout": lay, "copies": copies, "skip": skip,
            "ids": ",".join(str(i.id) for i in items)}
    return L.expand(labs, copies), L.layout(opts["layout"]), opts


@router.get("/testing/labels")
def labels_page(request: Request, db: Session = Depends(get_db)):
    labs, lay, opts = _label_items(request, db)
    if not labs:
        return redirect("/testing", request, "Tick at least one item to print labels for.", "err")
    first = labs[0]
    resp = render(request, "ft_item_labels.html", {"labs": labs, "lay": lay, "opts": opts, "layouts": L.LAYOUTS,
                                                    "preview": L.qr_svg(first["url"]), "first": first})
    if request.query_params.get("layout") in L.LAYOUTS:  # next "Label" click starts on the same size
        resp.set_cookie(LAYOUT_COOKIE, opts["layout"], max_age=365 * 86400, samesite="lax")
    return resp


@router.get("/testing/labels.pdf")
def labels_pdf(request: Request, db: Session = Depends(get_db)):
    labs, lay, opts = _label_items(request, db)
    if not labs:
        raise HTTPException(400, "No items selected.")
    data = L.pdf(labs, lay["key"], opts["skip"], True)
    name = f"fliptrack-item-labels-{utcnow():%Y%m%d}.pdf"
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


@router.get("/testing/{iid}")
def item_page(request: Request, iid: int, kind: str = "", db: Session = Depends(get_db)):
    it = _item(db, iid)
    kind = kind if kind in T.KINDS else (T.kind_for(it.category) or "")
    runs = T.runs_for(db, iid)
    return render(request, "ft_testing_item.html", {
        "it": it, "kind": kind, "checklists": T.CHECKLISTS, "stage": T.stage_of(db, iid), "stages": T.STAGES,
        "runs": [{"run": r, "res": T.results_of(r), "summary": T.summary(r)} for r in runs],
        "listing": T.listing_line(runs[0]) if runs else "", "check_labels": T.CHECK_LABELS,
        "serial": get_serial(db, iid), "has_token": bool(T.bench_token())})


@router.post("/testing/{iid}")
async def save_manual(request: Request, iid: int, db: Session = Depends(get_db)):
    f = await form(request)
    it = _item(db, iid)
    try:
        run = T.record(db, it, T.parse_manual(f.get("kind") or "", f))
    except T.BadResult as e:
        return redirect(f"/testing/{iid}?kind={f.get('kind') or ''}", request, str(e), "err")
    where = T.STAGES[T.stage_of(db, iid) or "testing"]
    return redirect(f"/testing/{iid}", request, f"Saved: {'passed' if run.passed else 'failed'}. Item moved to {where}.")


@router.post("/testing/{iid}/stage")
async def save_stage(request: Request, iid: int, db: Session = Depends(get_db)):
    f = await form(request)
    _item(db, iid)
    st = f.get("stage") or ""
    try:
        T.set_stage(db, iid, st or None)
    except T.BadResult:
        raise HTTPException(400, "Unknown stage") from None
    db.commit()
    return redirect(f"/testing/{iid}", request, f"Stage set to {T.STAGES.get(st, 'not set')}.")


@router.get("/testing/runs/{rid}/log")
def run_log(rid: int, db: Session = Depends(get_db)):
    run = db.get(T.TestRun, rid)
    if run is None or not run.log_path:
        raise HTTPException(404, "No log for this test")
    path = (T.log_dir() / run.log_path).resolve()
    if path.parent != T.log_dir().resolve() or not path.is_file():
        raise HTTPException(404, "Log file is missing")
    return PlainTextResponse(path.read_text(encoding="utf-8", errors="replace"))


# ---------- bench (fliptest)

@router.get("/fliptest.py")
def script():
    """The bench script, so a test PC can fetch it with curl (no secrets in it)."""
    return FileResponse(SCRIPT, media_type="text/x-python", filename="fliptest.py")


@router.get("/settings/fliptrack/bench")
def bench_page(request: Request):
    base = str(request.base_url).rstrip("/")
    return render(request, "ft_bench.html", {"token": T.bench_token(), "base": base, "kinds": T.CHECKLISTS})


@router.post("/settings/fliptrack/bench/token")
async def bench_token(request: Request, db: Session = Depends(get_db)):
    await form(request)
    T.new_bench_token(db)
    return redirect("/settings/fliptrack/bench", request, "New bench token made. Update it on your test PC.")


@router.post("/api/items/{iid}/tests")
async def api_results(request: Request, iid: int, db: Session = Depends(get_db)):
    if not T.token_ok(request.headers.get("authorization")):
        return JSONResponse({"error": "bad or missing bench token (Settings → FlipTrack → Bench setup)"}, status_code=401)
    it = db.get(Item, iid)
    if it is None:
        return JSONResponse({"error": f"no item {iid}"}, status_code=404)
    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    try:
        run = T.record(db, it, T.parse_bench(payload))
    except T.BadResult as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    return JSONResponse({"id": run.id, "item": iid, "title": it.title, "passed": run.passed,
                         "stage": T.stage_of(db, iid), "url": f"/testing/{iid}"}, status_code=201)
