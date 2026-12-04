"""The only way the assistant sees data: typed functions over the same database the site shows. Nothing is invented here.

Each tool returns a small dict (never raw tables) so the model sees few tokens and every figure it may quote is in the result.
"""
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import price_api as api
from ..models import Listing, ListingStatus, PriceObservation as P, utcnow

MAX_ROWS = 12
NO_PRODUCT = {"list_signals", "search_knowledge", "draft_inquiry"}
CURRENCY = {"US": "USD", "IN": "INR"}  # tools that do not take a product id


def _schema(name, description, props, required=()):
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": props, "required": list(required)}}


_C = {"type": "string", "description": "Product id exactly as in the product list, e.g. tomato"}
_M = {"type": "string", "description": "Market name exactly as returned by list_markets"}
_V = {"type": "string", "description": "Variety, only if list_markets or get_prices showed several"}
_U = {"type": "string", "description": "Package/unit, only if several were shown"}

TOOLS = [
    _schema("list_markets", "Markets (and states) that have reported prices for a product.", {"commodity": _C}, ["commodity"]),
    _schema("get_prices", "Latest reported price lines for a product, optionally for one market or state. Reported values only.",
            {"commodity": _C, "market": _M, "state": {"type": "string"}}, ["commodity"]),
    _schema("compare_markets", "Latest price per market for one product, sorted, with the spread between cheapest and dearest.",
            {"commodity": _C, "variety": _V, "unit": _U}, ["commodity"]),
    _schema("price_history", "Summary of how a price moved over recent days (first, last, low, high, change). Not a forecast.",
            {"commodity": _C, "market": _M, "variety": _V, "unit": _U, "days": {"type": "integer", "description": "7 to 365"}}, ["commodity"]),
    _schema("get_forecast", "7-day price forecast. Returns a number only if it beat 'same as the latest report' on past dates; otherwise says why there is none.",
            {"commodity": _C, "market": _M, "variety": _V, "unit": _U}, ["commodity", "market"]),
    _schema("get_signal", "Direction lean (chance the next 7-day move is up, if it moves 2%+) with held-out accuracy evidence. Absent for products that failed testing.",
            {"commodity": _C, "market": _M, "variety": _V, "unit": _U}, ["commodity", "market"]),
    _schema("search_knowledge", "Search the document library (organic farming guides and extension factsheets) for passages that answer a farming-practice or regulation question. Returns passages with document name and page. Not a source of prices.",
            {"query": {"type": "string", "description": "The question or key terms, in English"}}, ["query"]),
    _schema("draft_listing", "Prepare a draft produce listing for the farmer to approve. Saves NOTHING: a person approves it first. The price must be a figure from a price lookup (same unit as that lookup) or one the user stated.",
            {"commodity": _C, "quantity": {"type": "number"}, "unit": {"type": "string", "description": "lowercase unit id such as kg, lb, quintal, cwt"},
             "price": {"type": "number", "description": "price per unit"}, "place": {"type": "string", "description": "market or town"},
             "variety": _V, "grade": {"type": "string"}, "description": {"type": "string"}},
            ["commodity", "quantity", "unit", "price"]),
    _schema("find_listings", "Active produce listings for a product (optionally one place), with each listing_id. Use it to find the listing a buyer wants to contact.",
            {"commodity": _C, "place": {"type": "string", "description": "market or town, optional"}}, ["commodity"]),
    _schema("draft_inquiry", "Prepare a message from the buyer to the farmer of one listing, optionally with an offered price, for the buyer to approve. Saves and sends NOTHING: a person approves it first. offer_price must be a number the user stated.",
            {"listing_id": {"type": "string", "description": "listing_id exactly as returned by find_listings"},
             "message": {"type": "string", "description": "short, polite message to the farmer, in the user's words; no prices except ones the user stated or the listing shows"},
             "offer_price": {"type": "number", "description": "price per unit the user offers; omit if they gave none"},
             "offer_unit": {"type": "string", "description": "the unit the user gave for their offer (bushel, quintal, kg...), exactly as they said it; omit if they gave none"}},
            ["listing_id", "message"]),
    _schema("list_signals", "Products whose direction lean passed testing, with how many price lines lean up or down.", {}),
]


def commodities(db: Session, country: str) -> list[str]:
    return list(db.scalars(select(P.commodity).where(P.country == country).distinct().order_by(P.commodity)))


def _src(rows_or_source, as_of) -> dict:
    return {"source": api.SOURCES.get(rows_or_source, rows_or_source), "date": as_of}


def run(db: Session, country: str, name: str, args: dict) -> dict:
    """Execute one tool. Errors come back as {"error": ...} so the model can correct itself instead of crashing the chat."""
    try:
        fn = _IMPL.get(name)
        if fn is None:
            return {"error": f"unknown tool {name}"}
        c = args.get("commodity")
        if name not in NO_PRODUCT and c not in commodities(db, country):
            return {"error": f"no price data for '{c}' in this country; see the product list"}
        return fn(db, country, **{k: v for k, v in args.items() if v not in (None, "")})
    except TypeError as e:
        return {"error": f"bad arguments: {e}"}


def _list_markets(db, country, commodity):
    loc = api.locations(db, country, commodity)
    markets = [{"state": s["state"], "market": m} for s in loc["states"] for d in s["districts"] for m in d["markets"]]
    return {"commodity": commodity, "count": len(markets), "markets": markets[:40], "latest_report": loc["as_of"]}


def _get_prices(db, country, commodity, market=None, state=None):
    r = api.latest(db, country, commodity, state=state, market=market, limit=MAX_ROWS)
    items = [{k: i[k] for k in ("state", "market", "variety", "grade", "date", "min", "max", "modal", "unit", "currency", "source_label")} for i in r["items"]]
    return {"commodity": commodity, "total_lines": r["total"], "shown": len(items), "items": items,
            "sources": sorted({i["source_label"] for i in items})}


def _price_of(i):
    return i["modal"] if i["modal"] is not None else (i["min"] + i["max"]) / 2 if i["min"] is not None and i["max"] is not None else None


def _compare(db, country, commodity, variety=None, unit=None):
    r = api.latest(db, country, commodity, limit=500)
    best: dict[tuple, dict] = {}
    for i in r["items"]:
        if (variety and i["variety"] != variety) or (unit and i["unit"] != unit) or _price_of(i) is None:
            continue
        k = (i["market"], i["unit"], i["currency"])
        if k not in best or i["date"] > best[k]["date"]:
            best[k] = i
    units = {(i["unit"], i["currency"]) for i in best.values()}
    if len(units) > 1:
        return {"needs": "unit", "units": sorted(u for u, _ in units), "note": "prices are quoted per different packages; ask which one, or pass unit"}
    rows = sorted(({"market": i["market"], "state": i["state"], "price": round(_price_of(i), 2), "date": i["date"], "variety": i["variety"]}
                   for i in best.values()), key=lambda x: x["price"])
    if not rows:
        return {"commodity": commodity, "markets": []}
    u = next(iter(units))
    return {"commodity": commodity, "unit": u[0], "currency": u[1], "markets": rows[:MAX_ROWS], "market_count": len(rows),
            "cheapest": rows[0], "dearest": rows[-1], "spread": round(rows[-1]["price"] - rows[0]["price"], 2),
            "sources": sorted({i["source_label"] for i in best.values()})}


def _history(db, country, commodity, market=None, variety=None, unit=None, days=30):
    days = max(7, min(int(days), 365))
    s = api._series(db, country, commodity, None, None, market, variety, unit, days)
    if s["needs"]:
        return {"needs": s["needs"], "note": f"several {s['needs']}s are reported; pass {s['needs']} to get one series"}
    pts = s["points"]
    if len(pts) < 2:
        return {"commodity": commodity, "days": days, "points": len(pts), "note": "too few reports in this window"}
    first, last = pts[0], pts[-1]
    prices = [p["price"] for p in pts]
    return {"commodity": commodity, "market": market, "unit": s["unit"], "basis": s["basis"], "days": days, "report_days": len(pts),
            "first": first, "last": last, "low": min(prices), "high": max(prices),
            "change": round(last["price"] - first["price"], 2), "change_pct": round((last["price"] / first["price"] - 1) * 100, 1)}


def _forecast(db, country, commodity, market, variety=None, unit=None):
    f = api.forecast(db, country, commodity, market=market, variety=variety, unit=unit)
    return {"commodity": commodity, "market": market, **f}


def _signal(db, country, commodity, market, variety=None, unit=None):
    return {"commodity": commodity, "market": market, **api.signal(db, country, commodity, market=market, variety=variety, unit=unit)}


def _signals(db, country, commodity=None):
    r = api.signals(db, country)
    return {"products_tested_and_passed": len(r["items"]), "items": r["items"][:MAX_ROWS], "evaluated_through": r["evaluated_through"]}


def _search_knowledge(db, country, query, question=None):
    """question is the user's own words (added by the agent runner). The model's query is a paraphrase that changes from run to run,
    so cards are tried with both, and passages are searched with both sets of words."""
    from . import cards, knowledge
    asked = [str(x) for x in dict.fromkeys([question, query]) if x]
    for text in asked:
        card = cards.find(db, text)   # a reviewed card answers first: far fewer tokens than five passages
        if card:
            return {"query": query, "reviewed_answer": card, "sources": [card["source"]]}
    hits = knowledge.search(db, " ".join(asked), k=5)
    if not hits:
        return {"query": query, "passages": [], "note": "nothing relevant in the document library"}
    cite = lambda h: f"{h['doc']}, p. {h['page']}"  # noqa: E731
    return {"query": query, "passages": [{"text": h["text"][:1200], "source": cite(h)} for h in hits],
            "sources": list(dict.fromkeys(cite(h) for h in hits))}


def _draft_listing(db, country, commodity, quantity, unit, price, place="", variety="", grade="", description="", known_numbers=()):
    """Check a draft listing and hand it back. Nothing is written here; approval and the write happen later, in agents_backend.
    known_numbers: figures from price lookups this turn plus the user's own message. A price outside them is refused."""
    from pydantic import ValidationError
    from ..listings import ListingIn
    if not any(abs(float(price) - float(k)) < 0.005 for k in known_numbers):
        return {"error": "the price must be a figure from a price lookup (same unit) or one the user stated; look it up or ask the user for a price"}
    try:
        draft = ListingIn(region_code=country, commodity=commodity, unit=str(unit).lower(), quantity=quantity, price=price, place=place,
                          variety=variety, grade=grade, description=description, currency=CURRENCY.get(country, "USD"))
    except ValidationError as e:
        return {"error": "invalid listing: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())[:300]}
    return {"kind": "create_listing", "draft": draft.model_dump(mode="json"), "needs_approval": True}


def _find_listings(db, country, commodity, place=""):
    """Active listings the buyer could contact. Read-only. The place is matched by its words, so "Birmingham, alabama" finds "Birmingham/Alabama"."""
    import re
    rows = db.scalars(select(Listing).where(Listing.region_code == country, Listing.commodity == commodity, Listing.status == ListingStatus.active)
                      .order_by(Listing.created_at.desc()).limit(50)).all()
    words = [w for w in re.findall(r"[a-z0-9]+", place.lower()) if len(w) > 2]
    if words:
        every = [r for r in rows if all(w in r.place.lower() for w in words)]
        rows_hit = every or [r for r in rows if any(w in r.place.lower() for w in words)]   # all words first, else any word
    else:
        rows_hit = rows
    if not rows_hit:
        return {"commodity": commodity, "listings": [], "note": "no active listings match that place", "other_places": sorted({r.place for r in rows if r.place})[:8]}
    return {"commodity": commodity, "listings": [
        {"listing_id": str(r.id), "place": r.place, "quantity": float(r.quantity), "unit": r.unit, "price": float(r.price), "currency": r.currency,
         "variety": r.variety, "grade": r.grade} for r in rows_hit[:8]]}


_UNIT_WORDS = {"kg": "kg", "kgs": "kg", "kilo": "kg", "kilogram": "kg", "kilograms": "kg", "quintal": "quintal", "quintals": "quintal", "lb": "lb", "lbs": "lb",
               "pound": "lb", "pounds": "lb", "bushel": "bushel", "bushels": "bushel", "tonne": "tonne", "tonnes": "tonne", "ton": "short_ton", "tons": "short_ton", "cwt": "cwt"}


def units_the_user_named(text: str) -> set[str]:
    """Units written after "per" or "/" in the user's own message ("2100 per quintal", "30/bushel"), as our unit ids."""
    import re
    return {_UNIT_WORDS[w] for w in re.findall(r"(?:per|/)\s*([a-z]+)", text.lower()) if w in _UNIT_WORDS}


def _draft_inquiry(db, country, listing_id, message, offer_price=None, offer_unit="", known_numbers=(), user_text=""):
    """Check a buyer's message and hand it back. Nothing is written or sent here; that happens after approval, in agents_backend.
    known_numbers: figures the user typed. An offer price, or any figure in the message, must be one of them or one the listing itself shows."""
    import uuid as _uuid
    from pydantic import ValidationError
    from ..listings import InquiryIn
    from .grounding import numbers_in
    try:
        lid = _uuid.UUID(str(listing_id))
    except ValueError:
        return {"error": "listing_id must be one returned by find_listings"}
    l = db.get(Listing, lid)
    if l is None or l.status != ListingStatus.active or l.region_code != country:
        return {"error": "that listing was not found or is no longer active; use find_listings"}
    named = units_the_user_named(user_text)                 # read from the user's own words, so the model cannot talk its way past this
    if offer_price is not None and named and l.unit not in named:
        return {"error": f"the user's offer is per {'/'.join(sorted(named))} but this listing is priced per {l.unit}; ask the user to restate the offer per {l.unit}"}
    if offer_price is not None and offer_unit and str(offer_unit).lower() != l.unit:
        return {"error": f"the user's offer is per {offer_unit} but this listing is priced per {l.unit}; ask the user to restate the offer per {l.unit}"}
    allowed = [float(k) for k in known_numbers] + [float(l.price), float(l.quantity)]
    if offer_price is not None and not any(abs(float(offer_price) - float(k)) < 0.005 for k in known_numbers):
        return {"error": "the offer price must be a number the user stated; ask the user for it"}
    stray = [n for n in numbers_in(message) if not any(abs(n - a) < 0.005 for a in allowed)]
    if stray:
        return {"error": f"the message contains figures nobody gave ({stray[:3]}); remove them or use only the user's numbers"}
    try:
        InquiryIn(message=message)
    except ValidationError:
        return {"error": "the message must be 5 to 2000 characters"}
    summary = {"commodity": l.commodity, "place": l.place, "price": float(l.price), "unit": l.unit, "currency": l.currency}
    draft = {"listing_id": str(l.id), "message": message.strip(), "offer_price": float(offer_price) if offer_price is not None else None, "listing": summary}
    return {"kind": "send_inquiry", "draft": draft, "needs_approval": True}


_IMPL = {"find_listings": _find_listings, "draft_inquiry": _draft_inquiry, "draft_listing": _draft_listing, "search_knowledge": _search_knowledge, "list_markets": _list_markets, "get_prices": _get_prices, "compare_markets": _compare, "price_history": _history,
         "get_forecast": _forecast, "get_signal": _signal, "list_signals": _signals}
