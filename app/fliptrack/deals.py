"""Deal inbox (phase 4): leads from ads, matched to catalog models by title regex, scored for buy-or-skip.

profit = R(1 - f) - P - T - travel - R·b
  R      resale: median of your own sales of that model (3+ = good confidence), else the model's manual value
  f      selling fees (FLIPTRACK_DEAL_FEE_PCT)          P  asking price (or what you'd pay)
  T      hours for that category × your hourly value   b  risk buffer for that category
  travel round-trip km × cost per km + driving time (50 km/h) × hourly value
The floor is max(FLIPTRACK_DEAL_FLOOR, ROI × P). Walk-away price = the most you can pay and still clear it.

Nothing is guessed: a title that matches no model, more than one model, or looks like a bundle / whole PC /
wanted ad goes to Needs review, where you pick the model (or skip it).
"""
from __future__ import annotations

import math
import re
import secrets
import hmac
import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy.orm import Session

from .. import settings
from ..models import Item, Sale
from ..util import utcnow
from .models import CatalogModel, Lead

STATUSES = {"lead": "New", "negotiating": "Negotiating", "bought": "Bought", "skipped": "Skipped"}
OPEN = ("lead", "negotiating")
GOOD_COMPS = 3
DRIVE_KMH = 50.0

# Titles with these words are never matched to a single part: whole PCs, laptops, bundles, wanted ads.
EXCLUDE_RE = re.compile(
    r"\b(?:laptop|notebook|gaming\s*pc|pc\s*build|computer|desktop|tower|prebuilt|pre-built|combo|bundle|lot\s+of|"
    r"wtb|wanted|looking\s+for|iso|in\s+search\s+of|trade\s+for|broken|for\s+parts|parts\s+only)\b", re.I)


# ---------- seed catalog

def _gpu(num: str, suffix: str = "", not_after: str = "") -> str:
    """GPU model number with an optional brand prefix; base models refuse a following Ti/Super/XT."""
    pre = r"\b(?:(?:geforce\s*)?(?:rtx|gtx)|(?:radeon\s*)?rx)?\s*-?"
    if suffix:
        tail = rf"\s*-?\s*{suffix}\b" + (rf"(?!\s*-?\s*(?:{not_after}))" if not_after else "")
        return pre + num + tail
    return pre + num + r"\b(?!\s*-?\s*(?:ti|super|xtx|xt|mhz|w\b|watt))"


SEED: list[tuple[str, str, str]] = [
    # NVIDIA
    ("GTX 1060 6GB", "GPU", _gpu("1060")), ("GTX 1070", "GPU", _gpu("1070")), ("GTX 1070 Ti", "GPU", _gpu("1070", "ti")),
    ("GTX 1080", "GPU", _gpu("1080")), ("GTX 1080 Ti", "GPU", _gpu("1080", "ti")),
    ("GTX 1650", "GPU", _gpu("1650")), ("GTX 1660", "GPU", _gpu("1660")),
    ("GTX 1660 Super", "GPU", _gpu("1660", "super")), ("GTX 1660 Ti", "GPU", _gpu("1660", "ti")),
    ("RTX 2060", "GPU", _gpu("2060")), ("RTX 2060 Super", "GPU", _gpu("2060", "super")),
    ("RTX 2070", "GPU", _gpu("2070")), ("RTX 2070 Super", "GPU", _gpu("2070", "super")),
    ("RTX 2080", "GPU", _gpu("2080")), ("RTX 2080 Super", "GPU", _gpu("2080", "super")), ("RTX 2080 Ti", "GPU", _gpu("2080", "ti")),
    ("RTX 3050", "GPU", _gpu("3050")),
    ("RTX 3060 12GB", "GPU", _gpu("3060") + r"(?!.*\b8\s*gb)"),
    ("RTX 3060 8GB", "GPU", _gpu("3060") + r"(?=.*\b8\s*gb)"),
    ("RTX 3060 Ti", "GPU", _gpu("3060", "ti")), ("RTX 3070", "GPU", _gpu("3070")), ("RTX 3070 Ti", "GPU", _gpu("3070", "ti")),
    ("RTX 3080", "GPU", _gpu("3080")), ("RTX 3080 Ti", "GPU", _gpu("3080", "ti")), ("RTX 3090", "GPU", _gpu("3090")),
    ("RTX 4060", "GPU", _gpu("4060")), ("RTX 4060 Ti", "GPU", _gpu("4060", "ti")),
    ("RTX 4070", "GPU", _gpu("4070")), ("RTX 4070 Super", "GPU", _gpu("4070", "super")),
    ("RTX 4070 Ti", "GPU", _gpu("4070", "ti", "super")), ("RTX 4070 Ti Super", "GPU", _gpu("4070", r"ti\s*-?\s*super")),
    ("RTX 4080", "GPU", _gpu("4080")), ("RTX 4090", "GPU", _gpu("4090")),
    # AMD
    ("RX 580", "GPU", r"\brx\s*-?580\b"), ("RX 5600 XT", "GPU", _gpu("5600", "xt")), ("RX 5700 XT", "GPU", _gpu("5700", "xt")),
    ("RX 6600", "GPU", _gpu("6600")), ("RX 6600 XT", "GPU", _gpu("6600", "xt")), ("RX 6650 XT", "GPU", _gpu("6650", "xt")),
    ("RX 6700 XT", "GPU", _gpu("6700", "xt")), ("RX 6750 XT", "GPU", _gpu("6750", "xt")),
    ("RX 6800", "GPU", _gpu("6800")), ("RX 6800 XT", "GPU", _gpu("6800", "xt")), ("RX 6900 XT", "GPU", _gpu("6900", "xt")),
    ("RX 7600", "GPU", r"\brx\s*-?7600\b(?!\s*-?xt)"), ("RX 7700 XT", "GPU", _gpu("7700", "xt")),
    ("RX 7800 XT", "GPU", _gpu("7800", "xt")), ("RX 7900 XT", "GPU", _gpu("7900", "xt")), ("RX 7900 XTX", "GPU", _gpu("7900", "xtx")),
    # CPUs (a brand word is required, so RAM speeds like 3600MHz never match)
    ("Ryzen 5 3600", "CPU", r"\b(?:ryzen\s*5\s*|r5\s*-?\s*)3600\b(?!\s*mhz)"),
    ("Ryzen 5 5600", "CPU", r"\b(?:ryzen\s*5\s*|r5\s*-?\s*)5600\b"),
    ("Ryzen 5 5600X", "CPU", r"\b(?:ryzen\s*5\s*|r5\s*-?\s*)5600x\b"),
    ("Ryzen 7 5700X3D", "CPU", r"\b(?:ryzen\s*7\s*|r7\s*-?\s*)5700x3d\b"),
    ("Ryzen 7 5800X", "CPU", r"\b(?:ryzen\s*7\s*|r7\s*-?\s*)5800x\b"),
    ("Ryzen 7 5800X3D", "CPU", r"\b(?:ryzen\s*7\s*|r7\s*-?\s*)5800x3d\b"),
    ("Ryzen 9 5900X", "CPU", r"\b(?:ryzen\s*9\s*|r9\s*-?\s*)5900x\b"),
    ("Ryzen 5 7600", "CPU", r"\b(?:ryzen\s*5\s*|r5\s*-?\s*)7600x?\b"),
    ("Ryzen 7 7800X3D", "CPU", r"\b(?:ryzen\s*7\s*|r7\s*-?\s*)7800x3d\b"),
    ("Core i5-10400", "CPU", r"\b(?:core\s*)?i5\s*-?\s*10400f?\b"),
    ("Core i5-12400", "CPU", r"\b(?:core\s*)?i5\s*-?\s*12400f?\b"),
    ("Core i5-13600K", "CPU", r"\b(?:core\s*)?i5\s*-?\s*13600kf?\b"),
    ("Core i7-12700K", "CPU", r"\b(?:core\s*)?i7\s*-?\s*12700kf?\b"),
    ("Core i9-9900K", "CPU", r"\b(?:core\s*)?i9\s*-?\s*9900kf?\b"),
    # RAM kits (zero-width: every condition is a lookahead)
    ("DDR4 16GB kit", "RAM", r"^(?=.*\bddr4\b)(?!.*\b(?:32|64)\s*gb\b)(?=.*(?<![\w.])(?:16\s*gb|2\s*x\s*8\s*gb?)\b)"),
    ("DDR4 32GB kit", "RAM", r"^(?=.*\bddr4\b)(?!.*\b64\s*gb\b)(?=.*(?<![\w.])(?:32\s*gb|2\s*x\s*16\s*gb?)\b)"),
    ("DDR5 32GB kit", "RAM", r"^(?=.*\bddr5\b)(?!.*\b64\s*gb\b)(?=.*(?<![\w.])(?:32\s*gb|2\s*x\s*16\s*gb?)\b)"),
]


def ensure_catalog(db: Session) -> None:
    """Seed the catalog the first time it's used (only when it's empty, so your edits stay)."""
    if db.query(CatalogModel.id).first() is None:
        db.add_all([CatalogModel(name=n, category=c, pattern=p) for n, c, p in SEED])
        db.commit()


# ---------- matching

@dataclass
class Match:
    model: CatalogModel | None
    reason: str  # why it needs review ("" when matched)


class Matcher:
    """Compiled catalog patterns; build once per request."""

    def __init__(self, db: Session):
        self.models = db.query(CatalogModel).filter(CatalogModel.active.is_(True)).order_by(CatalogModel.name).all()
        self.compiled = []
        for m in self.models:
            try:
                self.compiled.append((m, re.compile(m.pattern, re.I)))
            except re.error:
                continue

    def match(self, title: str) -> Match:
        t = " ".join((title or "").split())
        if not t:
            return Match(None, "No title")
        ex = EXCLUDE_RE.search(t)
        if ex:
            return Match(None, f"Looks like a bundle, whole PC or wanted ad (“{ex.group(0)}”)")
        hits = [m for m, rx in self.compiled if rx.search(t)]
        if not hits:
            return Match(None, "No catalog model matches the title")
        if len(hits) > 1:
            return Match(None, "Matches more than one model: " + ", ".join(m.name for m in hits))
        return Match(hits[0], "")


def check_pattern(pattern: str) -> str:
    """'' if the regex compiles, else the error."""
    try:
        re.compile(pattern, re.I)
        return ""
    except re.error as e:
        return str(e)


# ---------- parsing ad text

PRICE_RES = [
    re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?"),
    re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?\s*(?:\$|cad\b|dollars\b|bucks\b)", re.I),
    re.compile(r"\b(?:asking|price|prix|selling\s+for|for)\s*[:\-]?\s*(\d{1,3}(?:,\d{3})+|\d{2,5})(?:\.(\d{2}))?\b(?!\s*(?:gb|tb|mhz|w\b|hz|mm))", re.I),
]
CITY_RE = re.compile(r"\b(?:location|city|pick\s*-?\s*up(?:\s+in)?|located\s+in)\s*[:\-]?\s*([A-Za-z][A-Za-z .'-]{1,40}?)(?:[,\n(]|$|\s{2})", re.I)


def parse_price(text: str) -> float | None:
    for rx in PRICE_RES:
        m = rx.search(text or "")
        if m:
            v = float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
            if 1 <= v <= 50000:
                return v
    return None


def travel_map() -> dict[str, float]:
    return _kv(settings.get("FLIPTRACK_DEAL_TRAVEL") or "")


def parse_city(text: str) -> str | None:
    """A city from your travel list if the text names one, else an explicit "Location: X"."""
    t = text or ""
    for city in sorted(travel_map(), key=len, reverse=True):
        if re.search(rf"\b{re.escape(city)}\b", t, re.I):
            return city.title() if city.islower() else city
    m = CITY_RE.search(t)
    return m.group(1).strip().rstrip(".").title() if m else None


def place_key(city: str | None) -> str:
    """'St. Catharines', 'Saint-Catharines' and 'st catharines' are the same place."""
    words = re.findall(r"[a-z0-9]+", (city or "").lower())
    return " ".join("st" if w == "saint" else w for w in words)


def title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))[:500]


def url_key(url: str | None) -> str | None:
    u = (url or "").strip()
    if not u:
        return None
    if "://" not in u:
        u = "https://" + u
    s = urlsplit(u)
    host = s.netloc.lower().removeprefix("www.").removeprefix("m.")
    path = s.path.rstrip("/").lower()
    if path == "/v-view-details.html":  # Kijiji: the query says which ad it is
        path += "".join(f"?adid={v}" for k, v in parse_qsl(s.query) if k.lower() == "adid")
    return (host + path)[:1000] or None


# ---------- settings helpers

def _kv(text: str) -> dict[str, float]:
    out = {}
    for part in (text or "").split(","):
        if "=" in part:
            k, v = part.rsplit("=", 1)
            try:
                out[k.strip()] = float(v.strip())
            except ValueError:
                continue
    return out


def _for_category(text: str, category: str | None, fallback: float) -> float:
    table = {k.lower(): v for k, v in _kv(text).items()}
    return table.get((category or "").lower(), table.get("other", fallback))


def _num(key: str, fallback: float) -> float:
    try:
        v = settings.get(key)
        return float(v) if v not in (None, "") else fallback
    except (TypeError, ValueError):
        return fallback


@dataclass
class Rules:
    floor: float
    min_roi: float  # fraction
    fee: float  # fraction
    cost_km: float
    hourly: float
    hours_text: str
    risk_text: str
    travel: dict[str, float]

    @classmethod
    def load(cls) -> "Rules":
        return cls(floor=_num("FLIPTRACK_DEAL_FLOOR", 40), min_roi=_num("FLIPTRACK_DEAL_MIN_ROI", 30) / 100,
                   fee=_num("FLIPTRACK_DEAL_FEE_PCT", 0) / 100, cost_km=_num("FLIPTRACK_DEAL_COST_KM", 0.30),
                   hourly=_num("FLIPTRACK_DEAL_HOURLY", 20), hours_text=settings.get("FLIPTRACK_DEAL_HOURS") or "",
                   risk_text=settings.get("FLIPTRACK_DEAL_RISK") or "", travel={place_key(k): v for k, v in travel_map().items()})

    def hours(self, category: str | None) -> float:
        return _for_category(self.hours_text, category, 1.0)

    def risk(self, category: str | None) -> float:
        return _for_category(self.risk_text, category, 10.0) / 100

    def km_for(self, lead: Lead) -> float | None:
        if lead.km is not None:
            return lead.km
        return self.travel.get(place_key(lead.city))


# ---------- comps from your own sales

class Comps:
    """Unit prices of your own completed sales, per catalog model (titles matched like leads)."""

    def __init__(self, db: Session, matcher: Matcher, days: int = 365):
        since = utcnow() - timedelta(days=days)
        rows = (db.query(Sale, Item.title).outerjoin(Item, Item.id == Sale.item_id)
                .filter(Sale.status != "cancelled", Sale.sale_date >= since).order_by(Sale.sale_date.desc()).all())
        self.by_model: dict[int, list[float]] = {}
        for sale, item_title in rows:
            if sale.refund_amount and sale.refund_amount >= sale.sale_price:
                continue
            m = matcher.match(item_title or sale.title or "")
            if m.model is None or not sale.sale_price:
                continue
            self.by_model.setdefault(m.model.id, []).append(sale.sale_price / max(sale.quantity or 1, 1))

    def of(self, model_id: int | None) -> list[float]:
        return self.by_model.get(model_id or 0, [])[:20]


# ---------- scoring

def _down5(x: float) -> float:
    return math.floor(x / 5) * 5


def score(lead: Lead, model: CatalogModel | None, comps: Comps, rules: Rules) -> dict:
    """Everything the inbox shows for one lead. verdict: buy | negotiate | skip | needs_value | review."""
    out: dict = {"model": model, "comps": [], "confidence": "none", "resale": None, "resale_from": "",
                 "profit": None, "roi": None, "walk": None, "offer": None, "verdict": "review", "lines": [],
           "km": None, "net": None, "need": None}
    if model is None:
        return out
    sold = comps.of(model.id)
    out["comps"] = sold
    if lead.resale_override:
        r, src, conf = lead.resale_override, "your value for this lead", "set"
    elif len(sold) >= GOOD_COMPS:
        r, src, conf = statistics.median(sold), f"median of your {len(sold)} sales", "good"
    elif model.resale:
        r, src, conf = model.resale, f"manual value ({len(sold)} sale{'' if len(sold) == 1 else 's'} of your own)", "low"
    elif sold:
        r, src, conf = statistics.median(sold), f"only {len(sold)} sale{'' if len(sold) == 1 else 's'} of your own", "low"
    else:
        out.update(verdict="needs_value", confidence="none")
        return out
    cat = model.category
    km = rules.km_for(lead)
    hours = rules.hours(cat)
    drive_h = (km or 0) / DRIVE_KMH
    fees = r * rules.fee
    risk = r * rules.risk(cat)
    time_cost = hours * rules.hourly
    travel = (km or 0) * rules.cost_km + drive_h * rules.hourly
    net = r - fees - risk - time_cost - travel  # what's left before paying for it
    walk = _down5(min(net - rules.floor, net / (1 + rules.min_roi)))
    out.update(resale=r, resale_from=src, confidence=conf, km=km, hours=hours, fees=fees, risk=risk,
               time_cost=time_cost, travel=travel, net=net, walk=walk if walk > 0 else None)
    out["lines"] = [
        ("Resale (R)", r, src),
        (f"Fees ({rules.fee * 100:g}%)", -fees, ""),
        (f"Risk buffer ({rules.risk(cat) * 100:g}% for {cat})", -risk, ""),
        (f"Your time ({hours:g} h × ${rules.hourly:g})", -time_cost, ""),
        ("Travel", -travel, f"{km:g} km round trip" if km is not None else "distance unknown: add it on the lead"),
    ]
    if lead.price is not None:
        p = lead.price
        profit = net - p
        out["profit"] = profit
        out["roi"] = profit / p if p > 0 else None
        out["need"] = max(rules.floor, rules.min_roi * p)
    if out["walk"] is None:
        out["verdict"] = "skip"
    elif lead.price is None:
        out["verdict"] = "negotiate"
        out["offer"] = _down5(out["walk"] * 0.85)
    elif lead.price <= out["walk"]:
        out["verdict"] = "buy"
        out["offer"] = min(lead.price, max(_down5(lead.price * 0.85), 5))
    elif out["walk"] >= lead.price * 0.6:
        out["verdict"] = "negotiate"
        out["offer"] = _down5(out["walk"] * 0.85)
    else:
        out["verdict"] = "skip"
    return out


VERDICTS = {"buy": "Buy", "negotiate": "Negotiate", "skip": "Skip", "needs_value": "Needs a resale value", "review": "Needs review"}


def inbox(db: Session, tab: str = "inbox") -> list[dict]:
    """Rows for a tab: inbox (open, matched; buy → negotiate → needs a value → skip, best profit first in each), review (open, unmatched), bought, skipped."""
    ensure_catalog(db)
    q = db.query(Lead)
    if tab == "inbox":
        q = q.filter(Lead.status.in_(OPEN), Lead.model_id.isnot(None))
    elif tab == "review":
        q = q.filter(Lead.status.in_(OPEN), Lead.model_id.is_(None))
    else:
        q = q.filter(Lead.status == tab)
    leads = q.order_by(Lead.created_at.desc()).limit(500).all()
    matcher = Matcher(db)
    comps, rules = Comps(db, matcher), Rules.load()
    models = {m.id: m for m in matcher.models}
    rows = []
    for lead in leads:
        model = models.get(lead.model_id) or (db.get(CatalogModel, lead.model_id) if lead.model_id else None)
        row = {"lead": lead, "s": score(lead, model, comps, rules)}
        if model is None and lead.status in OPEN:
            row["why"] = matcher.match(lead.title).reason
        rows.append(row)
    if tab == "inbox":
        rank = {"buy": 0, "negotiate": 1, "needs_value": 2, "skip": 3}
        rows.sort(key=lambda r: (rank.get(r["s"]["verdict"], 4), r["s"]["profit"] is None, -(r["s"]["profit"] or 0)))
    return rows


def counts(db: Session) -> dict[str, int]:
    open_ = db.query(Lead).filter(Lead.status.in_(OPEN))
    return {"inbox": open_.filter(Lead.model_id.isnot(None)).count(), "review": open_.filter(Lead.model_id.is_(None)).count(),
            "bought": db.query(Lead).filter(Lead.status == "bought").count(),
            "skipped": db.query(Lead).filter(Lead.status == "skipped").count()}


def score_one(db: Session, lead: Lead) -> dict:
    matcher = Matcher(db)
    model = db.get(CatalogModel, lead.model_id) if lead.model_id else None
    return score(lead, model, Comps(db, matcher), Rules.load())


# ---------- intake

class BadLead(ValueError):
    pass


def _f(v) -> float | None:
    if v in (None, ""):
        return None
    try:
        x = float(str(v).replace("$", "").replace(",", "").strip())
    except ValueError:
        raise BadLead(f"Not a number: {v!r}")
    if x < 0 or x > 1_000_000:
        raise BadLead(f"Out of range: {v!r}")
    return x


def add_lead(db: Session, data: dict, matcher: Matcher | None = None) -> tuple[Lead, bool]:
    """Create a lead from a dict (title, price, city, url, source, body, km, notes). Returns (lead, created).
    A lead with the same link, or the same title in the last 30 days, is a duplicate: the existing one is
    returned (and its price updated, with a note, if the ad's price changed)."""
    ensure_catalog(db)
    body = (str(data.get("body") or "")).strip()[:20000]
    title = " ".join(str(data.get("title") or "").split())
    if not title and body:
        title = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    title = title[:500]
    if not title:
        raise BadLead("A lead needs a title (or ad text).")
    price = _f(data.get("price"))
    if price is None:
        price = parse_price(title) or parse_price(body)
    city = " ".join(str(data.get("city") or "").split())[:120] or parse_city(title + "\n" + body)
    url = str(data.get("url") or "").strip()[:1000] or None
    if url and not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    ukey, tkey = url_key(url), title_key(title)

    dup = db.query(Lead).filter(Lead.url_key == ukey).first() if ukey else None
    if dup is None:
        dup = (db.query(Lead).filter(Lead.title_key == tkey, Lead.created_at >= utcnow() - timedelta(days=30))
               .order_by(Lead.id.desc()).first())
    if dup is not None:
        if price is not None and dup.price != price and dup.status in OPEN:
            note = f"{date.today():%b %d}: price changed from ${dup.price or 0:g} to ${price:g}"
            dup.notes = (dup.notes + "\n" if dup.notes else "") + note
            dup.price = price
            db.commit()
        return dup, False

    m = (matcher or Matcher(db)).match(title)
    lead = Lead(title=title, title_key=tkey, price=price, city=city, url=url, url_key=ukey,
                source=(str(data.get("source") or "").strip()[:60] or None), body=body or None,
                km=_f(data.get("km")), notes=(str(data.get("notes") or "").strip() or None),
                model_id=m.model.id if m.model else None)
    db.add(lead)
    db.commit()
    return lead, True


def rematch(db: Session) -> int:
    """Re-run matching on open leads you haven't assigned by hand (after the catalog changes). Returns changes."""
    matcher = Matcher(db)
    n = 0
    for lead in db.query(Lead).filter(Lead.status.in_(OPEN), Lead.model_locked.is_(False)).all():
        m = matcher.match(lead.title)
        new = m.model.id if m.model else None
        if new != lead.model_id:
            lead.model_id = new
            n += 1
    db.commit()
    return n


def buy(db: Session, lead: Lead, paid: float) -> Item:
    """Turn a lead into an inventory item with its cost; the lead becomes "bought"."""
    from ..services.sync import add_event
    model = db.get(CatalogModel, lead.model_id) if lead.model_id else None
    notes = "\n".join(x for x in (f"From the deal inbox (lead #{lead.id})", lead.url or "", lead.notes or "") if x)
    it = Item(title=lead.title[:500], status="unlisted", quantity=1, cost=paid, source=lead.source or "Local",
              purchase_date=date.today(), category=model.category if model else None, notes=notes)
    db.add(it)
    db.flush()
    add_event(db, it, "created", f"Bought from the deal inbox for ${paid:g}")
    lead.status, lead.paid, lead.item_id = "bought", paid, it.id
    db.commit()
    return it


# ---------- intake token (n8n, scripts)

def leads_token() -> str:
    return settings.get("FLIPTRACK_LEADS_TOKEN") or ""


def new_leads_token(db: Session) -> str:
    tok = "ftl_" + secrets.token_urlsafe(24)
    settings.set_one(db, "FLIPTRACK_LEADS_TOKEN", tok)
    settings.invalidate()
    return tok


def token_ok(header: str | None) -> bool:
    want = leads_token()
    if not want or not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header.removeprefix("Bearer ").strip().encode(), want.encode())
