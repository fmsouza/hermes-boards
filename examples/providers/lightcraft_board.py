#!/usr/bin/env python3
"""LightCraft Mobile development board provider (stdlib only).

Usage:
  python3 lightcraft_board.py overview
  python3 lightcraft_board.py initiative <key>
  python3 lightcraft_board.py epic <milestone-id>
  python3 lightcraft_board.py issue <owner/repo> <number>

Reads fred/lightcraft-mobile from Gitea, using the same `gaialab` login as
`tea` (~/.config/tea/config.yml). Results are cached in
<hermes home>/cache/lightcraft_board_snapshot.json so the board polls cheaply:
open issues refresh every 2 min, closed issue history every 10 min.

The Roadmap tab mirrors the fleets-roadmap board: burn-up chart, open tickets
by epic, an initiative card per initiative label (`redesign`) and a card per
milestone epic (`Redesign: ...`).
"""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

UA = "Mozilla/5.0 Hermes Board"
REPO_DEFAULT = "fred/lightcraft-mobile"
WEB_DEFAULT = "https://gitea.gaialab.space"
SNAPSHOT_VERSION = 1

OPEN_TTL = int(os.environ.get("LIGHTCRAFT_BOARD_OPEN_TTL", "120"))
CLOSED_TTL = int(os.environ.get("LIGHTCRAFT_BOARD_CLOSED_TTL", "600"))

INITIATIVE_LABELS = {"redesign"}
INITIATIVE_TITLES = {"redesign": "Redesign"}


# ───────────────────────────── helpers ─────────────────────────────

def _hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    return Path(env) if env else Path.home() / ".hermes"


def _cache_path() -> Path:
    return _hermes_home() / "cache" / "lightcraft_board_snapshot.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def _age_sec(ts: str | None, now: datetime | None = None) -> float:
    d = _parse(ts)
    if not d:
        return 0.0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return max(0.0, ((now or _now()) - d).total_seconds())


def _fmt(sec: float) -> str:
    if sec < 60:
        return f"{int(sec)}s"
    if sec < 3600:
        return f"{int(sec // 60)}m"
    if sec < 86400:
        return f"{sec / 3600:.1f}h"
    return f"{sec / 86400:.1f}d"


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _clean_labels(it: dict) -> list[str]:
    return [l.get("name") for l in (it.get("labels") or []) if l.get("name")]


def _initiative_of(names: list[str], milestone_title: str) -> str:
    low = {n.lower() for n in names}
    for key in INITIATIVE_LABELS:
        if key in low:
            return key
    # Tickets in a "Redesign: ..." epic belong to the redesign initiative even
    # when the label is missing.
    if (milestone_title or "").lower().startswith("redesign:"):
        return "redesign"
    return ""


def _slim(it: dict, repo: str) -> dict:
    names = _clean_labels(it)
    low = {n.lower() for n in names}
    m = it.get("milestone") or {}
    mt = m.get("title") or ""
    return {
        "number": it.get("number"),
        "title": it.get("title") or "",
        "labels": names,
        "initiative": _initiative_of(names, mt),
        "milestone_id": m.get("id"),
        "milestone_title": mt,
        "created_at": it.get("created_at") or "",
        "updated_at": it.get("updated_at") or "",
        "closed_at": it.get("closed_at") or "",
        "comments": it.get("comments") or 0,
        "doing": "doing" in low,
        "needs_fred": "needs fred" in low,
        "is_epic": "epic" in low,
        "url": it.get("html_url") or f"{WEB_DEFAULT}/{repo}/issues/{it.get('number')}",
        "repo": repo,
    }


# ───────────────────────────── gitea client ─────────────────────────────

class Gitea:
    def __init__(self) -> None:
        self.base, self.token, self.repo = self._creds()

    @staticmethod
    def _creds() -> tuple[str, str, str]:
        base = os.environ.get("LIGHTCRAFT_BOARD_GITEA_URL", "").rstrip("/")
        token = os.environ.get("LIGHTCRAFT_BOARD_TOKEN", "")
        repo = os.environ.get("LIGHTCRAFT_BOARD_REPO", REPO_DEFAULT)
        if base and token:
            return base, token, repo
        path = Path(os.path.expanduser(os.environ.get("LIGHTCRAFT_BOARD_TEA_CONFIG", "~/.config/tea/config.yml")))
        text = path.read_text(encoding="utf-8")
        m = re.search(r"name:\s*gaialab\s*\n\s+url:\s*(\S+)\s*\n\s+token:\s*(\S+)", text)
        if not m:
            raise RuntimeError("no gaialab login in tea config (~/.config/tea/config.yml)")
        return m.group(1).rstrip("/"), m.group(2), repo

    def api(self, path: str, params: dict | None = None, timeout: float = 45) -> object:
        url = self.base + "/api/v1" + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        last = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    url,
                    headers={
                        "Authorization": f"token {self.token}",
                        "User-Agent": UA,
                        "Accept": "application/json",
                    },
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                return json.loads(raw.decode("utf-8", "replace")) if raw else None
            except urllib.error.HTTPError as exc:
                try:
                    body = exc.read(300).decode("utf-8", "replace")
                except Exception:
                    body = ""
                last = RuntimeError(f"Gitea HTTP {exc.code} on {path}: {body[:180]}")
                if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                raise last
            except Exception as exc:  # URLError, timeout, JSON error
                last = RuntimeError(f"{type(exc).__name__} on {path}: {exc}")
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise last
        raise last or RuntimeError("request failed")

    def all_pages(self, path: str, params: dict | None = None, workers: int = 10, max_pages: int = 80) -> list:
        params = dict(params or {})
        first = self.api(path, {**params, "limit": 50, "page": 1})
        if not isinstance(first, list):
            return []
        out = list(first)
        if len(first) < 50:
            return out
        page = 2
        while page <= max_pages:
            batch = list(range(page, min(page + 10, max_pages + 1)))
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(batch))) as pool:
                res = list(pool.map(lambda p: self.api(path, {**params, "limit": 50, "page": p}), batch))
            done = False
            for got in res:
                if isinstance(got, list) and got:
                    out.extend(got)
                if not isinstance(got, list) or len(got) < 50:
                    done = True
            if done:
                break
            page += len(batch)
        return out


# ───────────────────────────── snapshot ─────────────────────────────

def _load_cache() -> dict | None:
    p = _cache_path()
    try:
        if p.exists() and p.stat().st_size < 30_000_000:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return None


def _save_cache(data: dict) -> None:
    p = _cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _spawn_refresh() -> None:
    """Kick a detached rebuild so board polls never block on a stale snapshot."""
    lock = _cache_path().with_name("lightcraft_board_refresh.lock")
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 150:
            return
        lock.write_text(str(time.time()), encoding="utf-8")
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "refresh"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            cwd=str(Path.home()),
        )
    except Exception:
        pass


def _cached_snapshot() -> dict:
    """Return the cached snapshot, or fetch synchronously when it is stale."""
    cache = _load_cache()
    if cache and cache.get("version") == SNAPSHOT_VERSION and cache.get("derived"):
        if time.time() - float(cache.get("built_ts") or 0) < OPEN_TTL:
            return cache
    return _snapshot(force=True)


def _try(label: str, fn, errors: list[str]):
    try:
        return fn()
    except Exception as exc:
        errors.append(f"{label}: {exc}")
        return None


def _snapshot(force: bool = False) -> dict:
    now_ts = time.time()
    cache = _load_cache()
    valid = bool(cache and cache.get("version") == SNAPSHOT_VERSION)
    if valid and not force and cache.get("derived") and now_ts - float(cache.get("built_ts") or 0) < OPEN_TTL:
        return cache

    gitea = Gitea()
    repo = gitea.repo
    errors: list[str] = []

    open_fresh = bool(valid and cache.get("open") is not None and now_ts - float(cache.get("open_fetched_ts") or 0) < OPEN_TTL)
    closed_fresh = bool(valid and cache.get("closed") is not None and now_ts - float(cache.get("closed_fetched_ts") or 0) < CLOSED_TTL)

    def fetch_open() -> list[dict]:
        raw = gitea.all_pages(f"/repos/{repo}/issues", {"state": "open", "type": "issues"}, workers=12)
        return [_slim(i, repo) for i in raw if isinstance(i, dict)]

    def fetch_closed() -> list[dict]:
        raw = gitea.all_pages(f"/repos/{repo}/issues", {"state": "closed", "type": "issues"}, workers=12)
        return [_slim(i, repo) for i in raw if isinstance(i, dict)]

    need_open = force or not open_fresh
    need_closed = force or not closed_fresh
    if need_open and need_closed:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fo, fc = pool.submit(fetch_open), pool.submit(fetch_closed)
            open_recs, closed_recs = fo.result(), fc.result()
        open_ts = closed_ts = now_ts
    else:
        open_recs = fetch_open() if need_open else cache["open"]
        open_ts = now_ts if need_open else float(cache.get("open_fetched_ts") or now_ts)
        closed_recs = fetch_closed() if need_closed else cache["closed"]
        closed_ts = now_ts if need_closed else float(cache.get("closed_fetched_ts") or now_ts)

    milestones_raw = _try("milestones", lambda: gitea.all_pages(f"/repos/{repo}/milestones", {"state": "all"}, workers=4, max_pages=4), errors) or []
    milestones = [
        {
            "id": m.get("id"),
            "title": m.get("title") or "",
            "description": m.get("description") or "",
            "state": m.get("state") or "open",
            "open": m.get("open_issues") or 0,
            "closed": m.get("closed_issues") or 0,
            "closed_at": m.get("closed_at") or "",
            "due_on": m.get("due_on") or "",
            "updated_at": m.get("updated_at") or "",
            "url": m.get("html_url") or f"{gitea.base}/{repo}/milestone/{m.get('id')}",
        }
        for m in milestones_raw if isinstance(m, dict)
    ]

    labels_raw = _try("labels", lambda: gitea.all_pages(f"/repos/{repo}/labels", {}, workers=2, max_pages=4), errors) or []
    label_ids = {l.get("name"): l.get("id") for l in labels_raw if isinstance(l, dict) and l.get("name")}

    latest_commit = _try("commits", lambda: gitea.api(f"/repos/{repo}/commits", {"limit": 1, "sha": "main"}), errors) or []
    commit = None
    if isinstance(latest_commit, list) and latest_commit:
        c = latest_commit[0]
        cm = c.get("commit") or {}
        commit = {
            "sha": c.get("sha") or "",
            "message": (cm.get("message") or "").split("\n")[0],
            "date": ((cm.get("author") or {}).get("date")) or ((cm.get("committer") or {}).get("date")) or "",
            "url": c.get("html_url") or "",
        }

    snap = {
        "version": SNAPSHOT_VERSION,
        "built_ts": now_ts,
        "open_fetched_ts": open_ts,
        "closed_fetched_ts": closed_ts,
        "web": gitea.base,
        "repo": repo,
        "open": open_recs,
        "closed": closed_recs,
        "milestones": milestones,
        "label_ids": label_ids,
        "commit": commit,
        "errors": errors,
    }
    snap["derived"] = _derive(snap)
    _save_cache(snap)
    return snap


# ───────────────────────────── derived board data ─────────────────────────────

def _derive(snap: dict) -> dict:
    now = _now()
    web = snap.get("web") or WEB_DEFAULT
    repo = snap.get("repo") or REPO_DEFAULT
    open_recs = snap.get("open") or []
    closed_recs = snap.get("closed") or []
    milestones = snap.get("milestones") or []
    label_ids = snap.get("label_ids") or {}
    errors = snap.get("errors") or []

    def _closed_dates(recs):
        return sorted(d for d in (_parse(r.get("closed_at")) for r in recs) if d)

    def _pace7(recs):
        cut = now - timedelta(days=7)
        return sum(1 for d in _closed_dates(recs) if d >= cut) / 7.0

    def _eta_text(open_n, pace):
        if open_n <= 0:
            return "done"
        if pace <= 0:
            return "—"
        days = open_n / pace
        if days < 1:
            return "today"
        when = now + timedelta(days=days)
        if days >= 365:
            return f"{days / 365:.1f}y · {when.strftime('%b %Y')}"
        return f"{int(round(days))}d · {when.strftime('%d %b').lstrip('0')}"

    def _cum_series(recs, days=14):
        ds = _closed_dates(recs)
        out = []
        for i in range(days - 1, -1, -1):
            day = now - timedelta(days=i)
            end = day.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            out.append({"label": f"{day.strftime('%b')} {day.day}", "value": sum(1 for x in ds if x < end)})
        return out

    # ── initiatives (labels like `redesign`)
    init_open = defaultdict(list)
    init_closed = defaultdict(list)
    for r in open_recs:
        if r.get("initiative"):
            init_open[r["initiative"]].append(r)
    for r in closed_recs:
        if r.get("initiative"):
            init_closed[r["initiative"]].append(r)

    init_keys = sorted(set(init_open) | set(init_closed), key=lambda k: (-len(init_open.get(k, [])), k))
    initiative_rows = []
    for key in init_keys:
        op = init_open.get(key, [])
        cl = init_closed.get(key, [])
        total = len(op) + len(cl)
        pct = round(100.0 * len(cl) / total) if total else 0
        doing_n = sum(1 for r in op if r.get("doing"))
        needs_n = sum(1 for r in op if r.get("needs_fred"))
        title = INITIATIVE_TITLES.get(key, key.replace("-", " ").capitalize())
        sub = f"{len(op)} open · {len(cl)} done"
        if doing_n:
            sub += f" · {doing_n} doing"
        if needs_n:
            sub += f" · {needs_n} needs Fred"
        pace7 = _pace7(cl)
        eta_txt = _eta_text(len(op), pace7)
        tone = "warn" if needs_n else "default"
        initiative_rows.append({
            "name": key,
            "title": title,
            "subtitle": sub,
            "badge": f"{doing_n} doing" if doing_n else "",
            "open": len(op),
            "closed": len(cl),
            "pct": pct,
            "doing": doing_n,
            "needs": needs_n,
            "tone": tone,
            "metrics": [
                ["Open", str(len(op))],
                ["Done", str(len(cl))],
                ["Doing", str(doing_n)],
                ["Needs Fred", str(needs_n)],
                ["Pace", f"{pace7:.1f}/d"],
                ["ETA", eta_txt],
            ],
            "spark": _cum_series(cl, 14) if cl else [],
            "spark_label": "done · last 14d",
        })
    initiative_rows.sort(key=lambda r: (-r["open"], r["name"]))

    # ── epics / roadmap (milestones with open tickets)
    open_in_ms = defaultdict(list)
    for r in open_recs:
        if r.get("milestone_id") is not None:
            open_in_ms[r["milestone_id"]].append(r)
    closed_in_ms = defaultdict(list)
    for r in closed_recs:
        if r.get("milestone_id") is not None:
            closed_in_ms[r["milestone_id"]].append(r)

    def _epic_order(m: dict, recs: list[dict]) -> int:
        nums = []
        for r in recs:
            mm = re.match(r"R(\d+)\.", r.get("title") or "")
            if mm:
                nums.append(int(mm.group(1)))
        if nums:
            return min(nums)
        try:
            return int(m.get("id") or 0)
        except Exception:
            return 0

    epic_rows = []
    for m in milestones:
        if m.get("state") != "open":
            continue
        op = m.get("open") or 0
        cl = m.get("closed") or 0
        if op <= 0:
            continue
        total = op + cl
        pct = round(100.0 * cl / total) if total else 0
        recs = open_in_ms.get(m.get("id"), [])
        cl_recs = closed_in_ms.get(m.get("id"), [])
        doing_n = sum(1 for r in recs if r.get("doing"))
        needs_n = sum(1 for r in recs if r.get("needs_fred"))
        order = _epic_order(m, recs)
        sub = f"{op} open · {cl} done"
        if doing_n:
            sub += f" · {doing_n} doing"
        if needs_n:
            sub += f" · {needs_n} needs Fred"
        pace7 = _pace7(cl_recs)
        eta_txt = _eta_text(op, pace7)
        tone = "warn" if needs_n else "default"
        epic_rows.append({
            "id": m.get("id"),
            "order": order,
            "title": m.get("title") or "",
            "subtitle": sub,
            "badge": f"{doing_n} doing" if doing_n else "",
            "open": op,
            "closed": cl,
            "pct": pct,
            "doing": doing_n,
            "needs": needs_n,
            "tone": tone,
            "metrics": [
                ["Open", str(op)],
                ["Done", str(cl)],
                ["Doing", str(doing_n)],
                ["Needs Fred", str(needs_n)],
                ["Pace", f"{pace7:.1f}/d"],
                ["ETA", eta_txt],
            ],
            "spark": _cum_series(cl_recs, 14) if cl_recs else [],
            "spark_label": "done · last 14d",
        })
    epic_rows.sort(key=lambda e: (e.get("order") or 0, -e["open"]))

    # ── finished epics (closed milestones, or milestones with every ticket done)
    closed_epic_rows = []
    for m in milestones:
        op = m.get("open") or 0
        cl = m.get("closed") or 0
        state = m.get("state") or "open"
        if state == "open" and op > 0:
            continue
        if op + cl <= 0:
            continue
        recs = open_in_ms.get(m.get("id"), [])
        cl_recs = closed_in_ms.get(m.get("id"), [])
        total = op + cl
        pct = round(100.0 * cl / total) if total else 100
        last_closed = max((r.get("closed_at") or "" for r in cl_recs), default="")
        closed_at = m.get("closed_at") or last_closed
        age_txt = f" · closed {_fmt(_age_sec(closed_at))} ago" if closed_at else " · complete"
        order = _epic_order(m, recs + cl_recs)
        sub = f"{cl} done" + (f" · {op} still open" if op else "") + age_txt
        closed_epic_rows.append({
            "id": m.get("id"),
            "order": order,
            "title": m.get("title") or "",
            "subtitle": sub,
            "badge": "done",
            "open": op,
            "closed": cl,
            "pct": pct,
            "doing": 0,
            "needs": 0,
            "tone": "muted",
            "state": state,
            "closed_at": closed_at,
            "metrics": [
                ["Done", str(cl)],
                ["Open", str(op)],
                ["State", "closed" if state != "open" else "complete"],
                ["Closed", f"{_fmt(_age_sec(closed_at))} ago" if closed_at else "—"],
            ],
            "spark": _cum_series(cl_recs, 14) if cl_recs else [],
            "spark_label": "done · last 14d",
        })
    closed_epic_rows.sort(key=lambda e: (e.get("order") or 0, e.get("title") or ""))

    # ── roadmap forecast (active epics)
    active_epic_ids = {e["id"] for e in epic_rows}
    active_closed = [r for r in closed_recs if r.get("milestone_id") in active_epic_ids]
    roadmap_open = sum(e["open"] for e in epic_rows)
    roadmap_pace = _pace7(active_closed)
    if roadmap_open == 0:
        fc_text = f"all {len(epic_rows)} epics are complete"
    elif roadmap_pace > 0:
        fc_text = (f"{roadmap_open} open across {len(epic_rows)} epics · "
                   f"closing {roadmap_pace:.1f}/day over 7d · all done ≈ {_eta_text(roadmap_open, roadmap_pace)}")
    else:
        fc_text = f"{roadmap_open} open across {len(epic_rows)} epics · no closes in the last 7d"
    roadmap_burnup = _cum_series(active_closed, 30)

    epic_open_chart = []
    by_open = sorted(epic_rows, key=lambda e: -e["open"])
    for e in by_open[:10]:
        t = re.sub(r"^Redesign:\s*", "", e["title"] or "")
        epic_open_chart.append({"label": _short(t or e["title"], 28), "value": e["open"]})
    if len(by_open) > 10:
        epic_open_chart.append({"label": "Other epics", "value": sum(e["open"] for e in by_open[10:])})

    # ── stats
    doing_total = sum(1 for r in open_recs if r.get("doing"))
    needs_total = sum(1 for r in open_recs if r.get("needs_fred"))
    cutoff7 = now - timedelta(days=7)
    closed7 = sum(1 for r in closed_recs if (_parse(r.get("closed_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= cutoff7)
    init_done = sum(len(v) for v in init_closed.values())
    init_total = init_done + sum(len(v) for v in init_open.values())
    init_pct = round(100.0 * init_done / init_total) if init_total else 0
    tickets_open = sum(1 for r in open_recs if not r.get("is_epic"))
    started_epics = sum(1 for e in epic_rows if e.get("doing"))

    stats = [
        {
            "label": "Open",
            "value": len(open_recs),
            "hint": f"{len(epic_rows)} epics · {tickets_open} tickets",
            "tone": "default",
        },
        {
            "label": "Doing",
            "value": doing_total,
            "hint": "started, not merged yet",
            "tone": "accent" if doing_total else "muted",
        },
        {
            "label": "Needs Fred",
            "value": needs_total,
            "hint": "waiting for an answer",
            "tone": "warn" if needs_total else "muted",
        },
        {
            "label": "Epics",
            "value": len(epic_rows),
            "hint": f"{started_epics} started · {len(epic_rows) - started_epics} not started",
            "tone": "default",
        },
        {
            "label": "Closed · 7d",
            "value": closed7,
            "hint": f"{closed7 / 7:.1f}/day",
            "tone": "default",
        },
        {
            "label": "Done",
            "value": f"{init_pct}%",
            "hint": f"{init_done} / {init_total} tickets",
            "tone": "default",
        },
    ]

    tab_counts = {"roadmap": len(epic_rows)}

    return {
        "stats": stats,
        "tab_counts": tab_counts,
        "initiative_rows": initiative_rows,
        "epic_rows": epic_rows,
        "epic_closed_rows": closed_epic_rows,
        "roadmap_forecast": {"text": fc_text},
        "roadmap_burnup": roadmap_burnup,
        "epic_open_chart": epic_open_chart,
        "errors": errors,
    }


# ───────────────────────────── detail commands ─────────────────────────────

def _cmd_initiative(name: str) -> dict:
    name = (name or "").strip()
    if not name or name.startswith("{"):
        raise RuntimeError("missing initiative name")
    snap = _cached_snapshot()
    web = snap.get("web") or WEB_DEFAULT
    repo = snap.get("repo") or REPO_DEFAULT
    op = [r for r in snap.get("open") or [] if r.get("initiative") == name]
    cl = [r for r in snap.get("closed") or [] if r.get("initiative") == name]
    total = len(op) + len(cl)
    pct = round(100.0 * len(cl) / total) if total else 0
    title = INITIATIVE_TITLES.get(name, name)
    doing = [r for r in op if r.get("doing")]
    needs = [r for r in op if r.get("needs_fred")]
    url = ""
    lid = (snap.get("label_ids") or {}).get(name)
    if lid:
        url = f"{web}/{repo}/issues?state=open&labels={lid}"
    else:
        url = f"{web}/{repo}/issues?state=open&q={urllib.parse.quote('label:' + name)}"
    lines = [f"## {title}", "", f"[Open its {len(op)} open tickets on Gitea ↗]({url})", ""]
    lines.append(
        f"**Progress** {len(cl)} / {total} done ({pct}%) · **Open** {len(op)} · "
        f"**Doing** {len(doing)} · **Needs Fred** {len(needs)}"
    )
    lines.append("")
    lines.append("### Epics")
    epics = sorted(
        (m for m in snap.get("milestones") or []
         if m.get("state") == "open" and (m.get("title") or "").lower().startswith("redesign:")),
        key=lambda m: int(m.get("id") or 0),
    )
    for ms in epics:
        mop = ms.get("open") or 0
        mcl = ms.get("closed") or 0
        mpct = round(100.0 * mcl / (mop + mcl)) if (mop + mcl) else 0
        recs = [r for r in op if r.get("milestone_id") == ms.get("id")]
        mdoing = sum(1 for r in recs if r.get("doing"))
        bit = f"- **{_short(ms.get('title') or '', 70)}** — {mop} open · {mcl} done ({mpct}%)"
        if mdoing:
            bit += f" · {mdoing} doing"
        lines.append(bit)
    if doing:
        lines.append("")
        lines.append("### Doing")
        for r in sorted(doing, key=lambda r: -_age_sec(r.get("updated_at")))[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('milestone_title') or 'no epic'} · updated {_fmt(_age_sec(r.get('updated_at')))} ago")
    if needs:
        lines.append("")
        lines.append("### Needs Fred")
        for r in sorted(needs, key=lambda r: -_age_sec(r.get("updated_at")))[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('milestone_title') or 'no epic'} · updated {_fmt(_age_sec(r.get('updated_at')))} ago")
    links = [{"label": f"Open its {len(op)} open tickets on Gitea", "url": url}]
    return {"ok": True, "text": "\n".join(lines), "links": links, "from": f"{repo} · {name}"}


def _cmd_epic(mid: str) -> dict:
    mid_s = str(mid or "").strip()
    if not mid_s or mid_s.startswith("{"):
        raise RuntimeError("missing milestone id")
    snap = _cached_snapshot()
    web = snap.get("web") or WEB_DEFAULT
    repo = snap.get("repo") or REPO_DEFAULT
    ms = next((m for m in snap.get("milestones") or [] if str(m.get("id")) == mid_s), None)
    if ms is None:
        raise RuntimeError(f"milestone {mid_s} not found")
    try:
        mid_int = int(mid_s)
    except Exception:
        mid_int = -1
    op = [r for r in snap.get("open") or [] if r.get("milestone_id") == mid_int]
    cl = [r for r in snap.get("closed") or [] if r.get("milestone_id") == mid_int]
    open_n = ms.get("open") or len(op)
    closed_n = ms.get("closed") or len(cl)
    total = open_n + closed_n
    pct = round(100.0 * closed_n / total) if total else 0
    doing = [r for r in op if r.get("doing")]
    needs = [r for r in op if r.get("needs_fred")]
    epic_issue = next((r for r in op if r.get("is_epic")), None)
    nums = [int(mm.group(1)) for r in op if (mm := re.match(r"R(\d+)\.", r.get("title") or ""))]
    r_step = f"R{min(nums):02d}" if nums else ""
    ms_url = ms.get("url") or f"{web}/{repo}/milestone/{mid_s}"
    ticket_state = "open" if open_n else "closed"
    ticket_n = open_n if open_n else closed_n
    tickets_url = f"{web}/{repo}/issues?state={ticket_state}&milestone={mid_s}"
    links = [
        {"label": "Open milestone on Gitea", "url": ms_url},
        {"label": f"Open its {ticket_n} {ticket_state} tickets on Gitea", "url": tickets_url},
    ]
    head_links = [f"[Open milestone on Gitea ↗]({ms_url})",
                  f"[Open its {ticket_n} {ticket_state} tickets ↗]({tickets_url})"]
    if epic_issue:
        head_links.append(f"[Open epic issue #{epic_issue['number']} ↗]({epic_issue['url']})")
    lines = [f"## {ms.get('title') or ''}", "", " · ".join(head_links), ""]
    lines.append(
        f"**Progress** {closed_n} / {total} done ({pct}%) · **Open** {open_n} · "
        f"**Doing** {len(doing)} · **Needs Fred** {len(needs)}"
    )
    if r_step:
        lines.append(f"**Roadmap step** {r_step}")
    if ms.get("description"):
        lines.append("")
        lines.append(ms["description"])
    if op:
        lines.append("")
        lines.append("### Open tickets")
        for r in sorted(op, key=lambda r: (0 if r.get("doing") else 1, r.get("number") or 0)):
            tags = []
            if r.get("doing"):
                tags.append("doing")
            if r.get("needs_fred"):
                tags.append("needs Fred")
            tag_txt = (" · `" + "`, `".join(tags) + "`") if tags else ""
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 95)}**{tag_txt}")
    if cl:
        lines.append("")
        lines.append("### Closed in this epic")
        for r in sorted(cl, key=lambda r: r.get("closed_at") or "", reverse=True)[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 95)}** — closed {_fmt(_age_sec(r.get('closed_at')))} ago")
    if epic_issue:
        links.append({"label": f"Open epic issue #{epic_issue['number']}", "url": epic_issue["url"]})
    return {"ok": True, "text": "\n".join(lines), "links": links, "from": f"{repo} · milestone #{mid_s}"}


def _cmd_issue(repo: str, number: str) -> dict:
    repo = (repo or "").strip()
    if not repo or repo.startswith("{"):
        repo = REPO_DEFAULT
    num_s = str(number or "").strip().lstrip("#")
    if not num_s or num_s.startswith("{"):
        raise RuntimeError("missing issue number")
    num = int(num_s)
    gitea = Gitea()
    web = gitea.base
    it = gitea.api(f"/repos/{repo}/issues/{num}")
    if not isinstance(it, dict):
        raise RuntimeError("issue not found")
    names = _clean_labels(it)
    rec = _slim(it, repo)
    body = it.get("body") or ""
    total_comments = int(it.get("comments") or 0)
    comments = []
    if total_comments > 0:
        last_page = max(1, math.ceil(min(total_comments, 1000) / 50))
        try:
            comments = gitea.api(f"/repos/{repo}/issues/{num}/comments", {"limit": 50, "page": last_page}) or []
        except Exception:
            comments = []
    issue_url = it.get("html_url") or f"{web}/{repo}/issues/{num}"
    state = "closed" if it.get("state") == "closed" else "open"
    lines = [f"**State** `{state}` · **Repo** `{repo}`"]
    if rec.get("milestone_title"):
        lines.append(f"**Epic** {rec['milestone_title']}")
    if rec.get("doing"):
        lines.append("**Doing** · somebody started this; read the last comment for where it stands.")
    if rec.get("needs_fred"):
        lines.append("**Needs Fred** · waiting for an answer from Fred.")
    lines.append(f"[Open #{num} on Gitea ↗]({issue_url})")
    if names:
        lines.append("**Labels** · " + " ".join(f"`{n}`" for n in names))
    lines.append("")
    lines.append("### Body")
    lines.append(body[:3500] + ("\n\n*(body truncated)*" if len(body) > 3500 else "") if body.strip() else "*(no description)*")
    recent_comments = [c for c in comments if isinstance(c, dict) and (c.get("body") or "").strip()]
    if recent_comments:
        lines.append("")
        lines.append("### Recent comments")
        for c in recent_comments[-6:]:
            who = (c.get("user") or {}).get("login") or "unknown"
            when = _parse(c.get("created_at"))
            stamp = when.strftime("%Y-%m-%d %H:%M") if when else ""
            lines.append(f"- **{who}** · {stamp} — {_short(c.get('body') or '', 450)}")
    links = [{"label": f"Open #{num} on Gitea", "url": issue_url}]
    if (it.get("milestone") or {}).get("html_url"):
        links.append({"label": "Open its epic on Gitea", "url": it["milestone"]["html_url"]})
    return {"ok": True, "text": "\n".join(lines), "links": links, "from": f"{repo}#{num}"}


# ───────────────────────────── cli ─────────────────────────────

def _overview() -> dict:
    # The board plugin caches this source for refreshSeconds and clears it on
    # the Refresh button, so every overview call must see Gitea as it is now.
    try:
        snap = _snapshot(force=True)
    except Exception:
        snap = _load_cache() or _snapshot(force=True)
    if snap.get("built_ts"):
        snap["built_ts"] = time.time()
        _save_cache(snap)
    return {
        "ok": True,
        "generated_at": _now().isoformat(),
        "repo": snap.get("repo"),
        "derived": snap.get("derived") or {},
    }


def _refresh() -> dict:
    lock = _cache_path().with_name("lightcraft_board_refresh.lock")
    try:
        snap = _snapshot(force=False)
        return {"ok": True, "built_ts": snap.get("built_ts"), "open": len(snap.get("open") or [])}
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "overview"
    try:
        if cmd == "overview":
            out = _overview()
        elif cmd == "refresh":
            out = _refresh()
        elif cmd == "issue":
            if len(argv) < 4:
                raise RuntimeError("usage: lightcraft_board.py issue <owner/repo> <number>")
            out = _cmd_issue(argv[2], argv[3])
        elif cmd == "initiative":
            if len(argv) < 3:
                raise RuntimeError("usage: lightcraft_board.py initiative <key>")
            out = _cmd_initiative(argv[2])
        elif cmd == "epic":
            if len(argv) < 3:
                raise RuntimeError("usage: lightcraft_board.py epic <milestone-id>")
            out = _cmd_epic(argv[2])
        else:
            raise RuntimeError(f"unknown command: {cmd}")
    except Exception as exc:
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
