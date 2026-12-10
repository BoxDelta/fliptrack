"""Testing (fork plan phase 3): a checklist per category, test results per item, and the bench API.

Results come from the checklist page (manual) or from the fliptest bench script, which POSTs JSON to
/api/items/{id}/tests with the bench token (Settings → FlipTrack). Each result sets the item's stage:
passed → ready, failed → repair (or parts, if the result asks for it).
"""
from __future__ import annotations

import hmac
import json
import secrets
from dataclasses import dataclass

from sqlalchemy.orm import Session

from .. import config, settings
from ..models import Item
from ..util import utcnow
from .models import ItemDetail, ItemStage, TestRun

LOG_DIR_NAME = "test_logs"
MAX_LOG_BYTES = 2_000_000
STAGES = {"testing": "Testing", "ready": "Ready", "repair": "Repair", "parts": "Parts only"}
FAIL_STAGES = ("repair", "parts")


@dataclass(frozen=True)
class Check:
    key: str
    label: str
    type: str = "bool"  # bool: must be ticked to pass | num: a reading (number) | text: a note
    unit: str = ""


# Design doc "Testing workflow" table. "tools" is shown on the page; fliptest covers the starred kinds.
CHECKLISTS: dict[str, dict] = {
    "gpu": {"label": "GPU", "tools": "fliptest gpu (Linux: nvidia-smi / amdgpu sensors + gpu-burn or glmark2); Windows: FurMark, OCCT", "checks": [
        Check("boots", "Boots with it installed"),
        Check("driver", "Driver loads"),
        Check("stress", "20-minute stress test completed"),
        Check("no_artifacts", "No artifacts on screen"),
        Check("fans", "Fans spin, no grinding or rattle"),
        Check("vram", "VRAM test passes"),
        Check("max_temp_c", "Max temperature", "num", "°C"),
        Check("vram_gb", "VRAM", "num", "GB"),
    ]},
    "ram": {"label": "RAM", "tools": "fliptest ram (memtester), or memtest86+ from a boot USB", "checks": [
        Check("detected", "Detected at full size"),
        Check("memtest", "memtest passes"),
        Check("size_gb", "Size", "num", "GB"),
        Check("speed_mts", "Speed", "num", "MT/s"),
    ]},
    "storage": {"label": "SSD / HDD", "tools": "fliptest storage --device /dev/sdX (smartctl; fio or dd for read speed)", "checks": [
        Check("smart_ok", "SMART health passes"),
        Check("no_realloc", "No reallocated or pending sectors"),
        Check("power_on_hours", "Power-on hours", "num", "h"),
        Check("read_mbs", "Read speed", "num", "MB/s"),
    ]},
    "cpu": {"label": "CPU", "tools": "fliptest cpu (stress-ng + lm_sensors)", "checks": [
        Check("boots", "Boots"),
        Check("all_cores", "All cores and threads seen"),
        Check("stress", "Stress test completed"),
        Check("max_temp_c", "Max temperature", "num", "°C"),
    ]},
    "psu": {"label": "PSU", "tools": "PSU tester, or a known-good bench PC", "checks": [
        Check("rails", "Rails in spec under load"),
        Check("quiet", "No coil whine or fan noise"),
        Check("no_smell", "No burning smell"),
    ]},
    "pc": {"label": "Whole PC", "tools": "Run the part tests above on it, then the checks here", "checks": [
        Check("post", "POSTs"),
        Check("os", "OS installs and boots"),
        Check("ports", "USB, audio and display ports work"),
        Check("network", "Wi-Fi / Ethernet works"),
        Check("parts", "Part tests above pass"),
        Check("max_temp_c", "Max temperature under load", "num", "°C"),
    ]},
}
KINDS = tuple(CHECKLISTS)

# Category (as typed on the item) → checklist. Matched case-insensitively on whole words.
CATEGORY_KINDS = [
    (("gpu", "graphics", "video card"), "gpu"),
    (("ram", "memory"), "ram"),
    (("storage", "ssd", "hdd", "nvme", "hard drive"), "storage"),
    (("cpu", "processor"), "cpu"),
    (("psu", "power supply"), "psu"),
    (("whole pc", "pc", "desktop", "laptop", "computer"), "pc"),
]


def kind_for(category: str | None) -> str | None:
    words = f" {(category or '').lower().replace('/', ' ').replace(',', ' ')} "
    for names, kind in CATEGORY_KINDS:
        if any(f" {n} " in words for n in names):
            return kind
    return None


# ---------- bench token

def bench_token() -> str:
    return settings.get("FLIPTRACK_BENCH_TOKEN") or ""


def new_bench_token(db: Session) -> str:
    tok = "ftb_" + secrets.token_urlsafe(24)
    settings.set_one(db, "FLIPTRACK_BENCH_TOKEN", tok)
    settings.invalidate()
    return tok


def token_ok(header: str | None) -> bool:
    want = bench_token()
    if not want or not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), want.encode())


# ---------- results

class BadResult(ValueError):
    pass


def _num(v, name: str) -> float | None:
    if v is None or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise BadResult(f"{name} must be a number") from None
    if f != f or abs(f) > 1e7:
        raise BadResult(f"{name} is out of range")
    return round(f, 1)


def parse_bench(payload) -> dict:
    """Check a bench script's JSON and return the fields for record(). Raises BadResult."""
    if not isinstance(payload, dict):
        raise BadResult("body must be a JSON object")
    kind = str(payload.get("kind", "")).lower()
    if kind not in KINDS:
        raise BadResult(f"kind must be one of: {', '.join(KINDS)}")
    if not isinstance(payload.get("passed"), bool):
        raise BadResult("passed must be true or false")
    on_fail = payload.get("on_fail") or "repair"
    if on_fail not in FAIL_STAGES:
        raise BadResult("on_fail must be repair or parts")
    results = {}
    for key in ("checks", "readings"):
        v = payload.get(key) or {}
        if not isinstance(v, dict):
            raise BadResult(f"{key} must be an object")
        results[key] = v
    reasons = payload.get("fail_reasons") or []
    if not isinstance(reasons, list):
        raise BadResult("fail_reasons must be a list")
    results["fail_reasons"] = [str(r)[:300] for r in reasons][:50]
    for k in ("tool", "host", "device", "model"):
        if payload.get(k):
            results[k] = str(payload[k])[:200]
    log = payload.get("log") or ""
    if not isinstance(log, str):
        raise BadResult("log must be text")
    serial = str(payload.get("serial") or "").strip()[:120]
    if len(json.dumps(results)) > 100_000:
        raise BadResult("results are too large")
    return {"kind": kind, "passed": payload["passed"], "max_temp_c": _num(payload.get("max_temp_c"), "max_temp_c"),
            "results": results, "log": log.encode()[:MAX_LOG_BYTES].decode(errors="ignore"), "serial": serial,
            "on_fail": on_fail, "source": "bench"}


def parse_manual(kind: str, form) -> dict:
    """Checklist page form → fields for record(). Passed = every bool check ticked (or the override)."""
    if kind not in KINDS:
        raise BadResult("Pick what kind of part this is.")
    checks, readings, missing = {}, {}, []
    for c in CHECKLISTS[kind]["checks"]:
        raw = form.get(f"c_{c.key}")
        if c.type == "bool":
            checks[c.key] = raw == "on"
            if not checks[c.key]:
                missing.append(c.label)
        elif c.type == "num":
            v = _num(raw, c.label)
            if v is not None:
                readings[c.key] = v
    note = (form.get("note") or "").strip()[:2000]
    verdict = form.get("verdict") or "auto"
    passed = not missing if verdict == "auto" else verdict == "pass"
    results = {"checks": checks, "readings": readings, "fail_reasons": [f"Not ticked: {m}" for m in missing] if not passed else []}
    if note:
        results["note"] = note
    on_fail = form.get("on_fail") if form.get("on_fail") in FAIL_STAGES else "repair"
    return {"kind": kind, "passed": passed, "max_temp_c": readings.get("max_temp_c"), "results": results,
            "log": "", "serial": "", "on_fail": on_fail, "source": "manual"}


def log_dir():
    d = config.DATA_DIR / LOG_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def record(db: Session, item: Item, r: dict) -> TestRun:
    """Store one result, save its log, fill in a missing serial, and move the item's stage."""
    results = dict(r["results"])
    if r.get("serial"):
        det = db.get(ItemDetail, item.id)
        have = (det.serial if det else None) or ""
        if not have:
            if det is None:
                det = ItemDetail(item_id=item.id)
                db.add(det)
            det.serial = r["serial"]
        elif have.lower() != r["serial"].lower():
            results["serial_mismatch"] = f"Item has S/N {have}, the test read {r['serial']}"
        results["serial"] = r["serial"]
    run = TestRun(item_id=item.id, kind=r["kind"], passed=r["passed"], max_temp_c=r["max_temp_c"],
                  results_json=json.dumps(results), source=r["source"], run_at=utcnow())
    db.add(run)
    db.flush()
    if r.get("log"):
        name = f"item{item.id}-run{run.id}.log"
        (log_dir() / name).write_text(r["log"], encoding="utf-8")
        run.log_path = name
    set_stage(db, item.id, "ready" if r["passed"] else r.get("on_fail") or "repair")
    db.commit()
    return run


def set_stage(db: Session, item_id: int, stage: str | None) -> None:
    row = db.get(ItemStage, item_id)
    if not stage:
        if row:
            db.delete(row)
        return
    if stage not in STAGES:
        raise BadResult("unknown stage")
    if row is None:
        db.add(ItemStage(item_id=item_id, stage=stage))
    else:
        row.stage = stage
        row.updated_at = utcnow()


def stage_of(db: Session, item_id: int) -> str | None:
    row = db.get(ItemStage, item_id)
    return row.stage if row else None


def runs_for(db: Session, item_id: int) -> list[TestRun]:
    return db.query(TestRun).filter(TestRun.item_id == item_id).order_by(TestRun.run_at.desc(), TestRun.id.desc()).all()


def results_of(run: TestRun) -> dict:
    try:
        return json.loads(run.results_json or "{}")
    except ValueError:
        return {}


def summary(run: TestRun | None) -> str:
    """One line for listings and the item page, e.g. "GPU tested 2026-12-10: passed, 71°C max"."""
    if run is None:
        return ""
    s = f"{CHECKLISTS[run.kind]['label'] if run.kind in CHECKLISTS else run.kind} tested {run.run_at:%Y-%m-%d}: {'passed' if run.passed else 'failed'}"
    if run.max_temp_c is not None:
        s += f", {run.max_temp_c:g}°C max"
    return s


def queue(db: Session, stage: str | None = None) -> list[dict]:
    """Stock items that have a checklist (by category) or a test stage, newest first, with their last run."""
    items = db.query(Item).filter(Item.status.in_(("unlisted", "listed"))).order_by(Item.created_at.desc()).all()
    stages = {r.item_id: r.stage for r in db.query(ItemStage).all()}
    last: dict[int, TestRun] = {}
    for run in db.query(TestRun).order_by(TestRun.run_at, TestRun.id).all():
        last[run.item_id] = run
    rows = []
    for it in items:
        kind = kind_for(it.category)
        st = stages.get(it.id)
        if kind is None and st is None and it.id not in last:
            continue
        cur = st or ("untested" if it.id not in last else None)
        if stage and cur != stage:
            continue
        rows.append({"item": it, "kind": kind, "stage": cur, "last": last.get(it.id)})
    return rows


def counts(db: Session) -> dict:
    out = {"untested": 0, **{k: 0 for k in STAGES}}
    for r in queue(db):
        if r["stage"] in out:
            out[r["stage"]] += 1
    return out


# ---------- wording: check names, and a line to paste into a listing

CHECK_LABELS = {c.key: c.label for cl in CHECKLISTS.values() for c in cl["checks"]}
CHECK_LABELS.update({
    "os": "Boots to the OS", "drives_smart": "Drives pass SMART", "gpu_driver": "GPU driver loads", "gpu_stress": "GPU stress test",
    "wifi_seen": "Wi-Fi adapter found", "audio_seen": "Sound card found", "audio": "Audio plays", "display_ports": "Display outputs work",
    "ram_size": "Full RAM detected", "network": "Network works",
})

# Passed checks → short phrases for a listing, in this order.
LISTING_PHRASES = [
    ("post", "POSTs"), ("os", "boots to the OS"), ("boots", "boots"), ("driver", "driver loads"), ("gpu_driver", "GPU driver loads"),
    ("all_cores", "all cores working"), ("stress", "{stress}"), ("gpu_stress", "GPU stress tested"), ("no_artifacts", "no artifacts"),
    ("fans", "fans quiet"), ("vram", "VRAM test passed"), ("detected", "full capacity detected"), ("memtest", "memtest passed"),
    ("smart_ok", "SMART healthy"), ("no_realloc", "no bad sectors"), ("drives_smart", "drives pass SMART"), ("rails", "rails in spec"),
    ("quiet", "no coil whine"), ("no_smell", "no burnt smell"), ("ports", "all USB ports work"), ("network", "networking works"),
    ("audio", "audio works"), ("display_ports", "all display outputs work"),
]


def listing_line(run: TestRun | None) -> str:
    """e.g. "Tested Dec 10, 2026: driver loads, 20-min stress test, no artifacts, VRAM test passed, 71°C max." ("" unless passed)."""
    if run is None or not run.passed:
        return ""
    res = results_of(run)
    checks, rd = res.get("checks") or {}, res.get("readings") or {}
    mins = rd.get("stress_min")
    parts = [ph.format(stress=f"{mins:g}-min stress test" if isinstance(mins, (int, float)) and mins else "stress tested")
             for key, ph in LISTING_PHRASES if checks.get(key) is True]
    if run.max_temp_c is not None:
        parts.append(f"{run.max_temp_c:g}°C max")
    if isinstance(rd.get("power_on_hours"), (int, float)):
        parts.append(f"{rd['power_on_hours']:,.0f} power-on hours")
    if isinstance(rd.get("read_mbs"), (int, float)):
        parts.append(f"{rd['read_mbs']:g} MB/s read")
    if not parts:
        return ""
    at = run.run_at or utcnow()
    return f"Tested {at:%b} {at.day}, {at:%Y}: {', '.join(parts)}."


# ---------- scanning and labels

def item_from_code(db: Session, text: str) -> int | None:
    """Item id from a scan or typed text: a label URL (…/I/1042), an item/test page URL, 1042 or #1042,
    or the part's own serial number (exact match first, then a unique partial match)."""
    import re

    from .local import find_by_serial
    t = (text or "").strip()
    m = re.search(r"/(?:i|inventory|testing)/(\d+)\b", t, re.I) or re.fullmatch(r"#?\s*(\d{1,9})", t)
    if m:
        iid = int(m.group(1))
        return iid if db.get(Item, iid) else None
    if len(t) >= 3:
        exact = db.query(ItemDetail.item_id).filter(ItemDetail.serial.ilike(t)).all()
        if len(exact) == 1:
            return exact[0][0]
        found = find_by_serial(db, t)
        if len(found) == 1:
            return found[0]
    return None


def item_url(base: str, item_id: int) -> str:
    return f"{base}/i/{item_id}"
