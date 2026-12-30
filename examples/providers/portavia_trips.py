"""Portavia trips provider — prints the personal Portavia board data as JSON (stdlib only).

Usage: python3 portavia_trips.py

Reads the Hermes OAuth token for the Portavia MCP server (~/.hermes/mcp-tokens/portavia.json,
refreshed under the same lock the Hermes MCP client uses) and calls list_trips + get_trip
for every trip. A board's `command` source runs this with "json": true (boards/portavia.json).
"""

from __future__ import annotations

import concurrent.futures
import fcntl
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MCP_URL = "https://my.portavia.app/mcp"
TOKEN_URL_DEFAULT = "https://my.portavia.app/oauth/token"
UA = "Hermes Portavia Monitor (desktop-plugin)"
CACHE_TTL = 60.0
HTTP_TIMEOUT = 25

_cache_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None, "force_running": False}


def _home() -> Path:
    env = os.environ.get("HERMES_HOME")
    return Path(env) if env else Path.home() / ".hermes"


def _tokens_path() -> Path:
    return _home() / "mcp-tokens" / "portavia.json"


def _client_path() -> Path:
    return _home() / "mcp-tokens" / "portavia.client.json"


def _meta_path() -> Path:
    return _home() / "mcp-tokens" / "portavia.meta.json"


def _lock_path() -> Path:
    return _home() / "mcp-tokens" / "portavia.json.refresh.lock"


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_tokens(data: dict) -> None:
    path = _tokens_path()
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _http_json(url: str, body: bytes, headers: dict, timeout: int = HTTP_TIMEOUT) -> tuple[int, str, dict]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), dict(exc.headers or {})


def _refresh_blocking(tokens: dict) -> dict:
    """Refresh the OAuth token. Caller holds the refresh lock."""
    client = _load_json(_client_path()) or {}
    meta = _load_json(_meta_path()) or {}
    token_url = meta.get("token_endpoint") or TOKEN_URL_DEFAULT
    client_id = client.get("client_id") or tokens.get("client_id") or ""
    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        return tokens
    form = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
    ).encode()
    status, text, _ = _http_json(
        token_url,
        form,
        {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": UA},
    )
    if status != 200:
        raise RuntimeError(f"token refresh failed ({status}): {text[:200]}")
    payload = json.loads(text)
    now = time.time()
    tokens["access_token"] = payload.get("access_token", tokens.get("access_token"))
    if payload.get("refresh_token"):
        tokens["refresh_token"] = payload["refresh_token"]
    if payload.get("expires_in"):
        tokens["expires_in"] = payload["expires_in"]
        tokens["expires_at"] = now + float(payload["expires_in"])
    tokens["token_type"] = payload.get("token_type", tokens.get("token_type", "Bearer"))
    _save_tokens(tokens)
    return tokens


def _valid_tokens(force_refresh: bool = False) -> dict:
    """Return tokens with a usable access token, refreshing under the shared lock if needed."""
    tokens = _load_json(_tokens_path())
    if not tokens.get("access_token"):
        raise RuntimeError("Portavia is not connected (no token file found)")
    expired = time.time() >= float(tokens.get("expires_at") or 0) - 120
    if not expired and not force_refresh:
        return tokens
    lock_file = _lock_path()
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_file, "a+") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        except OSError:
            pass
        # Another process (the Hermes MCP client) may have refreshed while we waited.
        fresh = _load_json(_tokens_path())
        if fresh.get("access_token"):
            tokens = fresh
        still_expired = time.time() >= float(tokens.get("expires_at") or 0) - 120
        if force_refresh or still_expired:
            try:
                tokens = _refresh_blocking(tokens)
            except Exception:
                if force_refresh or not tokens.get("access_token"):
                    raise
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
    return tokens


def _mcp_call(name: str, args: dict, access_token: str) -> dict:
    """One MCP tools/call over streamable HTTP. Returns structuredContent (or parsed text)."""
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
    ).encode()
    status, text, _ = _http_json(
        MCP_URL,
        body,
        {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": UA,
        },
    )
    if status == 401:
        raise PermissionError("unauthorized")
    if status != 200:
        raise RuntimeError(f"MCP HTTP {status}: {text[:200]}")
    payload = None
    if text.lstrip().startswith("{"):
        payload = json.loads(text)
    else:
        for line in text.splitlines():
            if line.startswith("data:"):
                chunk = line[5:].strip()
                if chunk:
                    try:
                        payload = json.loads(chunk)
                    except Exception:
                        continue
                    break
    if not payload:
        raise RuntimeError("MCP returned an empty response")
    if payload.get("error"):
        raise RuntimeError(str(payload["error"].get("message") or payload["error"]))
    result = payload.get("result") or {}
    if result.get("isError"):
        parts = [c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict)]
        raise RuntimeError("; ".join(p for p in parts if p) or "Portavia tool returned an error")
    sc = result.get("structuredContent")
    if sc is not None:
        return sc
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text":
            txt = c.get("text", "")
            start = txt.find("{")
            if start >= 0:
                try:
                    return json.loads(txt[start:])
                except Exception:
                    pass
    return {}


def _call_with_retry(name: str, args: dict) -> dict:
    tokens = _valid_tokens()
    try:
        return _mcp_call(name, args, tokens["access_token"])
    except PermissionError:
        tokens = _valid_tokens(force_refresh=True)
        return _mcp_call(name, args, tokens["access_token"])


def _money(value: dict | str | None) -> float:
    if isinstance(value, dict):
        value = value.get("amount")
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _days_between(a: str, b: str) -> int:
    from datetime import date

    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except Exception:
        return 0


def _today_iso() -> str:
    from datetime import date

    return date.today().isoformat()


def _summarize_trip(raw: dict) -> dict:
    trip = raw.get("trip") or {}
    budget = raw.get("budget") or {}
    places = raw.get("places") or []
    lists = raw.get("lists") or []
    notes = raw.get("notes") or []
    itinerary = raw.get("itinerary") or {}
    days = itinerary.get("days") or []
    members = raw.get("members") or []
    to_book = raw.get("toBook") or []
    place_by_id = {p.get("id"): p for p in places}
    list_by_id = {l.get("id"): l for l in lists}

    start, end = trip.get("start") or "", trip.get("end") or ""
    today = _today_iso()
    phase = trip.get("phase") or ""
    days_to_start = _days_between(today, start) if start else None
    days_to_end = _days_between(today, end) if end else None
    duration = (_days_between(start, end) + 1) if start and end else 0

    unscheduled = itinerary.get("unscheduled") or [p.get("id") for p in places if not p.get("day")]
    day_place_ids = [d.get("placeIds") or [] for d in days]
    scheduled_days = sum(1 for ids in day_place_ids if ids)
    empty_days = sum(1 for ids in day_place_ids if not ids)
    days_without_stay = 0
    for d in days:
        if d.get("staying") or d.get("nights"):
            continue
        # the last day needs no bed
        if d.get("day") and end and d.get("day") >= end:
            continue
        days_without_stay += 1

    counts: dict[str, int] = {}
    for p in places:
        status = p.get("status") or "unknown"
        counts[status] = counts.get(status, 0) + 1

    list_counts = []
    for l in lists:
        n = sum(1 for p in places if p.get("listId") == l.get("id"))
        list_counts.append({"name": l.get("name") or "", "kind": l.get("kind") or "", "count": n})

    currency = budget.get("currency") or (trip.get("brief") or {}).get("budgetCurrency") or ""
    brief = trip.get("brief") or {}
    paid = _money(budget.get("paid"))
    total = _money(budget.get("total"))
    due = _money(budget.get("due"))
    estimate = _money(budget.get("estimate"))
    budget_amount = _money(brief.get("budgetAmount"))

    expenses = []
    for e in budget.get("expenses") or []:
        amount = e.get("amount") or {}
        expenses.append(
            {
                "title": e.get("title") or "",
                "amount": _money(amount),
                "currency": amount.get("currency") or currency,
                "status": e.get("status") or "",
                "kind": e.get("kind") or "",
                "paidOn": e.get("paidOn") or "",
            }
        )
    expenses.sort(key=lambda x: (0 if x["status"] == "due" else 1, -x["amount"]))

    to_book_items = []
    for b in to_book:
        pid = b.get("placeId")
        to_book_items.append(
            {
                "kind": b.get("kind") or "",
                "day": b.get("day") or "",
                "placeId": pid or "",
                "name": (place_by_id.get(pid) or {}).get("name") or "",
            }
        )

    signals: list[dict] = []
    if phase == "upcoming" and days_to_start is not None:
        if days_to_start < 0:
            signals.append({"level": "info", "text": "In progress" if (days_to_end or 0) >= 0 else "Upcoming"})
        elif days_to_start == 0:
            signals.append({"level": "info", "text": "Starts today"})
        elif days_to_start <= 30:
            signals.append({"level": "info", "text": f"Starts in {days_to_start} day{'s' if days_to_start != 1 else ''}"})
    if to_book_items:
        names = ", ".join(sorted({i["name"] for i in to_book_items if i["name"]}))
        signals.append(
            {
                "level": "warn",
                "text": f"{len(to_book_items)} booking{'s' if len(to_book_items) != 1 else ''} to make" + (f" — {names}" if names else ""),
            }
        )
    if due > 0:
        signals.append({"level": "warn", "text": f"{due:,.2f} {currency} due".strip()})
    if unscheduled and phase == "upcoming":
        signals.append(
            {
                "level": "info",
                "text": f"{len(unscheduled)} place{'s' if len(unscheduled) != 1 else ''} not on a day yet",
            }
        )
    if phase == "upcoming" and days_without_stay > 0:
        signals.append(
            {
                "level": "warn",
                "text": f"{days_without_stay} night{'s' if days_without_stay != 1 else ''} without a stay",
            }
        )
    if unscheduled and phase == "upcoming" and days_to_start is not None and 0 <= days_to_start <= 14 and len(unscheduled) >= 3:
        signals.append({"level": "warn", "text": f"{len(unscheduled)} unscheduled places close to departure"})

    return {
        "id": trip.get("id") or "",
        "title": trip.get("title") or "",
        "emoji": trip.get("emoji") or "",
        "destination": trip.get("destination") or "",
        "description": trip.get("description") or "",
        "start": start,
        "end": end,
        "phase": phase,
        "role": raw.get("role") or trip.get("role") or "",
        "version": trip.get("version") or 0,
        "durationDays": duration,
        "daysToStart": days_to_start,
        "daysToEnd": days_to_end,
        "places": {
            "total": len(places),
            "scheduled": max(len(places) - len(unscheduled), 0),
            "unscheduled": len(unscheduled),
            "byStatus": counts,
            "lists": list_counts,
            "unscheduledNames": [
                (place_by_id.get(pid) or {}).get("name") or "" for pid in unscheduled if place_by_id.get(pid)
            ],
        },
        "itinerary": {
            "days": len(days),
            "scheduledDays": scheduled_days,
            "emptyDays": empty_days,
            "daysWithoutStay": days_without_stay,
        },
        "budget": {
            "currency": currency,
            "total": total,
            "paid": paid,
            "due": due,
            "estimate": estimate,
            "budgetAmount": budget_amount,
            "budgetFirmness": brief.get("budgetFirmness") or "",
            "counted": budget.get("counted") or 0,
            "costs": budget.get("costs") or 0,
        },
        "expenses": expenses[:8],
        "expenseCount": len(expenses),
        "notes": {"count": len(notes), "pinned": sum(1 for n in notes if n.get("pinned"))},
        "documents": len(raw.get("documents") or []),
        "images": len(raw.get("images") or []),
        "connections": len(raw.get("connections") or []),
        "members": [{"name": m.get("name") or "", "role": m.get("role") or ""} for m in members],
        "toBook": to_book_items,
        "signals": signals,
        "brief": {
            "adults": brief.get("adults"),
            "children": brief.get("children"),
            "baby": brief.get("baby"),
            "gettingThere": brief.get("gettingThere") or "",
            "leavingFrom": brief.get("leavingFrom") or "",
            "sleeping": brief.get("sleeping") or "",
        },
    }


def _build_overview() -> dict:
    started = time.time()
    trips_raw = _call_with_retry("list_trips", {})
    trips = trips_raw.get("trips") or []
    ids = [t.get("id") for t in trips if t.get("id")]
    detailed: dict[str, dict] = {}
    if ids:
        def one(tid: str) -> tuple[str, dict]:
            return tid, _call_with_retry("get_trip", {"tripId": tid})

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(ids))) as pool:
            for tid, data in pool.map(one, ids):
                detailed[tid] = data
    summaries = []
    for t in trips:
        raw = detailed.get(t.get("id"))
        if raw:
            summaries.append(_summarize_trip(raw))
    summaries.sort(key=lambda s: (0 if s["phase"] == "upcoming" else 1, s.get("start") or ""))
    by_currency: dict[str, dict] = {}
    for s in summaries:
        cur = s["budget"]["currency"] or "—"
        slot = by_currency.setdefault(cur, {"paid": 0.0, "due": 0.0, "total": 0.0})
        slot["paid"] += s["budget"]["paid"]
        slot["due"] += s["budget"]["due"]
        slot["total"] += s["budget"]["total"]
    tokens = _load_json(_tokens_path())
    return {
        "ok": True,
        "generatedAt": time.time(),
        "latencyMs": int((time.time() - started) * 1000),
        "cacheTtlSeconds": int(CACHE_TTL),
        "service": {
            "name": "Portavia MCP",
            "url": "https://my.portavia.app",
            "tokenExpiresAt": tokens.get("expires_at"),
            "scope": tokens.get("scope") or "",
        },
        "totals": {
            "trips": len(summaries),
            "upcoming": sum(1 for s in summaries if s["phase"] == "upcoming"),
            "past": sum(1 for s in summaries if s["phase"] == "past"),
            "signals": sum(len(s["signals"]) for s in summaries),
            "money": [
                {"currency": cur, "paid": v["paid"], "due": v["due"], "total": v["total"]}
                for cur, v in by_currency.items()
            ],
        },
        "trips": summaries,
    }




def _cli() -> dict:
    try:
        data = _build_overview()
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    totals = data.get("totals") or {}
    trips = data.get("trips") or []
    money = (totals.get("money") or [{}])[0]

    def fmt(n):
        try:
            return f"{float(n):,.2f}"
        except Exception:
            return str(n)

    cur = money.get("currency") or ""
    stats = [
        {"label": "Trips", "value": totals.get("trips"), "hint": f"{totals.get('upcoming', 0)} upcoming · {totals.get('past', 0)} past"},
        {"label": "Spent", "value": f"{fmt(money.get('paid'))} {cur}".strip() if money else None,
         "hint": f"{fmt(money.get('total'))} {cur} total incl. estimates".strip() if money else ""},
        {"label": "Outstanding", "value": f"{fmt(money.get('due'))} {cur}".strip() if money else None,
         "hint": "marked as due" if (money.get("due") or 0) > 0 else "nothing due"},
        {"label": "Follow-ups", "value": totals.get("signals"), "hint": "bookings, unscheduled places, due costs"},
    ]

    trip_rows = []
    followups = []
    for t in trips:
        when = []
        if t.get("start"):
            when.append(f"{t.get('start')} → {t.get('end')}")
        if t.get("phase") == "upcoming" and isinstance(t.get("daysToStart"), int):
            d = t["daysToStart"]
            when.append("starts today" if d == 0 else (f"in {d} days" if d > 0 else "underway"))
        elif t.get("phase") == "past" and isinstance(t.get("daysToEnd"), int):
            when.append(f"{abs(t['daysToEnd'])} days ago")
        places = t.get("places") or {}
        subtitle_bits = [t.get("destination") or "", " · ".join(x for x in when if x)]
        if places.get("total") is not None:
            subtitle_bits.append(f"{places.get('total')} places")
        if (places.get("unscheduled") or 0) > 0:
            subtitle_bits.append(f"{places['unscheduled']} unscheduled")
        b = t.get("budget") or {}
        if b.get("total"):
            subtitle_bits.append(f"paid {fmt(b.get('paid'))} {b.get('currency') or ''}".strip())
        if (b.get("due") or 0) > 0:
            subtitle_bits.append(f"{fmt(b.get('due'))} {b.get('currency') or ''} due".strip())
        trip_rows.append(
            {
                "title": f"{(t.get('emoji') or '')} {t.get('title') or ''}".strip(),
                "subtitle": " · ".join([x for x in subtitle_bits if x]),
                "badge": t.get("phase") or "",
                "signals": len(t.get("signals") or []),
            }
        )
        for s in t.get("signals") or []:
            followups.append({"title": s.get("text") or "", "subtitle": f"{t.get('title') or ''} · {s.get('level') or 'info'}"})

    return {
        "ok": True,
        "generatedAt": time.time(),
        "service": data.get("service") or {},
        "derived": {
            "stats": stats,
            "trip_rows": trip_rows,
            "followups": followups,
        },
    }


if __name__ == "__main__":
    import sys

    out = _cli()
    print(json.dumps(out, default=str))
    sys.exit(0 if out.get("ok") else 1)
