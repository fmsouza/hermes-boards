#!/usr/bin/env python3
"""Fleets development board provider (stdlib only).

Usage:
  python3 fleets_board.py overview
  python3 fleets_board.py issue <owner/repo> <number>
  python3 fleets_board.py initiative <name>
  python3 fleets_board.py epic <milestone-id>

Reads gaialab/fleets (and a little of gaialab/company) from Gitea, using the
same `gaialab` login as `tea` (~/.config/tea/config.yml). Results are cached
in <hermes home>/cache/fleets_board_snapshot.json so the board polls cheaply:
open issues refresh every 3 min, closed issue history every 10 min.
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
REPO_DEFAULT = "gaialab/fleets"
COMPANY_REPO = "gaialab/company"
WEB_DEFAULT = "https://gitea.gaialab.space"
SNAPSHOT_VERSION = 9

OPEN_TTL = int(os.environ.get("FLEETS_BOARD_OPEN_TTL", "120"))
CLOSED_TTL = int(os.environ.get("FLEETS_BOARD_CLOSED_TTL", "600"))
STALL_HOURS = float(os.environ.get("FLEETS_BOARD_STALL_HOURS", "2"))
LONG_TASK_HOURS = float(os.environ.get("FLEETS_BOARD_LONG_TASK_HOURS", "24"))

AGENTS = {
    "gaialab-agent", "gaialab-reviewer", "gaialab-security", "gaialab-qa",
    "gaialab-skeptic", "gaialab-planner", "gaialab-gatekeeper",
    "gaialab-dispatcher", "gaialab-bridge",
}

TERMINAL = {"done", "canceled", "declined", "request-done"}
GATE_STATES = ["gate-1", "gate-2", "gate-3", "gate-4"]
GATE_MEANING = {
    "gate-1": "approve the draft",
    "gate-2": "approve the build",
    "gate-3": "approve the release",
    "gate-4": "accept the result",
}
TASK_STATES = ["ready", "in-progress", "in-review", "security-review", "in-qa", "merging", "releasing"]
REQUEST_STATES = [
    "drafting", "research", "specifying", "ux-design", "architecture",
    "threat-model", "skeptic-review", "planning", "building", "rework",
]
AGENT_STATES = set(TASK_STATES + REQUEST_STATES)
PIPELINE_ORDER = [
    "queued", "drafting", "gate-1", "research", "specifying", "ux-design",
    "architecture", "threat-model", "skeptic-review", "planning", "gate-2",
    "building", "rework", "gate-3", "gate-4", "ready", "in-progress",
    "in-review", "security-review", "in-qa", "merging", "releasing", "blocked",
]
STATE_MEANING = {
    "queued": "waiting for a slot",
    "drafting": "agent drafting a Request",
    "research": "agent researching",
    "specifying": "agent writing the spec",
    "ux-design": "agent designing UX",
    "architecture": "agent writing architecture",
    "threat-model": "agent threat-modeling",
    "skeptic-review": "skeptic reviewing the plan",
    "planning": "agent planning the tasks",
    "gate-1": "waiting on you — approve the draft",
    "gate-2": "waiting on you — approve the build",
    "building": "agent building (Request)",
    "rework": "agent reworking",
    "gate-3": "waiting on you — approve the release",
    "gate-4": "waiting on you — accept the result",
    "ready": "ready for an agent",
    "in-progress": "developer agent working",
    "in-review": "code review agent",
    "security-review": "security reviewer agent",
    "in-qa": "QA agent",
    "merging": "bridge merging",
    "releasing": "release line",
    "blocked": "needs a person",
    "backlog": "not scheduled",
    "done": "closed state pending",
}
PRIORITY_RANK = {"urgent": 0, "critical": 0, "high": 1, "medium": 2, "low": 3, "": 4}
INITIATIVE_TITLES = {
    "untrusted-hosts": "Untrusted hosts",
    "data-moves-and-storage": "Data moves & storage",
    "fleets-runs-on-any-foundation": "Runs on any foundation",
    "workloads-sized-and-placed-right": "Workloads sized & placed right",
    "hostkeep-panel": "Hostkeep panel",
    "a-fleet-can-update-itself": "A fleet can update itself",
}


# ───────────────────────────── helpers ─────────────────────────────

def _hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    return Path(env) if env else Path.home() / ".hermes"


def _cache_path() -> Path:
    return _hermes_home() / "cache" / "fleets_board_snapshot.json"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception:
        return None


def _age_sec(ts: str | None, now: datetime | None = None) -> float:
    dt = _parse(ts)
    if dt is None:
        return 0.0
    now = now or _now()
    return max(0.0, (now - dt).total_seconds())


def _fmt(sec: float) -> str:
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m"
    if sec < 48 * 3600:
        return f"{sec // 3600}h"
    return f"{sec // 86400}d"


def _median(xs: list[float]) -> float:
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return 0.0
    m = n // 2
    return xs[m] if n % 2 else (xs[m - 1] + xs[m]) / 2.0


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _clean_labels(it: dict) -> list[str]:
    return [l.get("name") for l in (it.get("labels") or []) if l.get("name")]


def _first_label(names: list[str], prefix: str) -> str:
    for n in names:
        if n.startswith(prefix):
            return n[len(prefix):]
    return ""


def _slim(it: dict, repo: str) -> dict:
    names = _clean_labels(it)
    m = it.get("milestone") or {}
    low = [n.lower() for n in names]
    kind = ""
    for n in low:
        if n.startswith("kind/"):
            kind = n[5:]
            break
    prio = ""
    for n in low:
        if n.startswith("priority/"):
            prio = n[9:]
            break
    assignees = [(a.get("login") or "") for a in (it.get("assignees") or []) if a.get("login")]
    held = bool(assignees and any(a not in AGENTS for a in assignees)) or ("operator" in names)
    return {
        "number": it.get("number"),
        "title": it.get("title") or "",
        "state": _first_label(names, "state/"),
        "labels": names,
        "kind": kind,
        "priority": prio,
        "initiative": _first_label(names, "initiative/"),
        "milestone_id": m.get("id"),
        "milestone_title": m.get("title") or "",
        "created_at": it.get("created_at") or "",
        "updated_at": it.get("updated_at") or "",
        "closed_at": it.get("closed_at") or "",
        "comments": it.get("comments") or 0,
        "assignees": assignees,
        "working": "agent/working" in names,
        "operator": "operator" in names,
        "held": held,
        "url": it.get("html_url") or f"{WEB_DEFAULT}/{repo}/issues/{it.get('number')}",
        "repo": repo,
    }


# ───────────────────────────── gitea client ─────────────────────────────

class Gitea:
    def __init__(self) -> None:
        self.base, self.token, self.repo = self._creds()

    @staticmethod
    def _creds() -> tuple[str, str, str]:
        base = os.environ.get("FLEETS_BOARD_GITEA_URL", "").rstrip("/")
        token = os.environ.get("FLEETS_BOARD_TOKEN", "")
        repo = os.environ.get("FLEETS_BOARD_REPO", REPO_DEFAULT)
        if base and token:
            return base, token, repo
        path = Path(os.path.expanduser(os.environ.get("FLEETS_BOARD_TEA_CONFIG", "~/.config/tea/config.yml")))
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


def _timeline_moves(gitea: Gitea, repo: str, number: int) -> list[dict]:
    """State label additions from an issue's timeline, oldest first (trimmed)."""
    pages = gitea.all_pages(f"/repos/{repo}/issues/{number}/timeline", {}, workers=3, max_pages=25)
    moves = []
    for e in pages:
        if not isinstance(e, dict) or e.get("type") != "label" or e.get("body") != "1":
            continue
        nm = (e.get("label") or {}).get("name") or ""
        if not nm.startswith("state/"):
            continue
        moves.append({
            "at": e.get("created_at") or "",
            "state": nm[len("state/"):],
            "actor": (e.get("user") or {}).get("login") or "",
        })
    moves.sort(key=lambda m: m["at"])
    return moves[-30:]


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
    lock = _cache_path().with_name("fleets_board_refresh.lock")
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
    """Return the cached snapshot even if slightly stale, refreshing in the background."""
    cache = _load_cache()
    if cache and cache.get("version") == SNAPSHOT_VERSION and cache.get("derived"):
        if time.time() - float(cache.get("built_ts") or 0) >= OPEN_TTL:
            _spawn_refresh()
        return cache
    return _snapshot()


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
            "state": m.get("state") or "open",
            "open": m.get("open_issues") or 0,
            "closed": m.get("closed_issues") or 0,
            "due_on": m.get("due_on") or "",
            "updated_at": m.get("updated_at") or "",
            "url": m.get("html_url") or f"{gitea.base}/{repo}/milestone/{m.get('id')}",
        }
        for m in milestones_raw if isinstance(m, dict)
    ]

    labels_raw = _try("labels", lambda: gitea.all_pages(f"/repos/{repo}/labels", {}, workers=2, max_pages=4), errors) or []
    label_ids = {l.get("name"): l.get("id") for l in labels_raw if isinstance(l, dict) and l.get("name")}

    pulls_raw = _try("pulls", lambda: gitea.all_pages(f"/repos/{repo}/pulls", {"state": "open"}, workers=4, max_pages=2), errors) or []
    pulls = [
        {
            "number": p.get("number"),
            "title": p.get("title") or "",
            "body": p.get("body") or "",
            "branch": ((p.get("head") or {}).get("ref") or ""),
            "updated_at": p.get("updated_at") or "",
            "created_at": p.get("created_at") or "",
            "url": p.get("html_url") or "",
            "user": (p.get("user") or {}).get("login") or "",
        }
        for p in pulls_raw if isinstance(p, dict)
    ]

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

    company_raw = _try("company", lambda: gitea.api(f"/repos/{COMPANY_REPO}/issues", {"state": "open", "type": "issues", "limit": 50, "page": 1}), errors) or []
    company_issues = []
    for it in company_raw if isinstance(company_raw, list) else []:
        if not isinstance(it, dict):
            continue
        rec = _slim(it, COMPANY_REPO)
        if rec["kind"] or rec["priority"]:
            company_issues.append({
                "number": rec["number"],
                "title": rec["title"],
                "priority": rec["priority"],
                "kind": rec["kind"],
                "state": rec["state"],
                "updated_at": rec["updated_at"],
                "url": rec["url"],
                "repo": COMPANY_REPO,
            })

    # timelines for tickets that wait on a person (gates + blocked) — cached per state
    timeline_cache = cache.get("timeline_moves") if valid and isinstance(cache.get("timeline_moves"), dict) else {}
    need = [r for r in open_recs if r.get("state") in GATE_STATES or r.get("state") == "blocked"]
    to_fetch = []
    for r in need:
        ent = timeline_cache.get(str(r.get("number")))
        if not ent or ent.get("state") != r.get("state") or not ent.get("moves"):
            to_fetch.append(r)
    if to_fetch:
        def fetch_one(r):
            try:
                return r, _timeline_moves(gitea, repo, int(r["number"]))
            except Exception:
                return r, []
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            for r, moves in pool.map(fetch_one, to_fetch):
                if moves:
                    timeline_cache[str(r["number"])] = {"state": r.get("state"), "updated_at": r.get("updated_at"), "moves": moves}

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
        "pulls": pulls,
        "commit": commit,
        "company": company_issues,
        "timeline_moves": timeline_cache,
        "errors": errors,
    }
    snap["derived"] = _derive(snap)
    _save_cache(snap)
    return snap


# ───────────────────────────── derived board data ─────────────────────────────

def _stage_since(rec: dict, timeline_cache: dict) -> tuple[str, str]:
    ent = timeline_cache.get(str(rec.get("number")))
    state = rec.get("state") or ""
    if ent and ent.get("state") == state:
        for m in reversed(ent.get("moves") or []):
            if m.get("state") == state and m.get("at"):
                return m["at"], m.get("actor") or ""
    return rec.get("updated_at") or rec.get("created_at") or "", ""


def _context(rec: dict) -> str:
    mt = rec.get("milestone_title") or ""
    if mt:
        return _short(re.sub(r"^(Epic( \(deferred\))?:\s*)", "", mt), 42)
    if rec.get("initiative"):
        return rec["initiative"]
    return ""


def _derive(snap: dict) -> dict:
    now = _now()
    web = snap.get("web") or WEB_DEFAULT
    repo = snap.get("repo") or REPO_DEFAULT
    open_recs = snap.get("open") or []
    closed_recs = snap.get("closed") or []
    milestones = snap.get("milestones") or []
    label_ids = snap.get("label_ids") or {}
    pulls = snap.get("pulls") or []
    timeline_cache = snap.get("timeline_moves") or {}
    commit = snap.get("commit") or None
    company = snap.get("company") or []
    errors = snap.get("errors") or []

    by_state = Counter(r.get("state") or "" for r in open_recs)
    backlog_n = by_state.get("backlog", 0)
    gates = [r for r in open_recs if r.get("state") in GATE_STATES]
    blocked = [r for r in open_recs if r.get("state") == "blocked"]
    agent_work = [r for r in open_recs if r.get("state") in AGENT_STATES]
    queued = [r for r in open_recs if r.get("state") == "queued"]
    working = [r for r in open_recs if r.get("working")]

    stalled = []
    for r in agent_work:
        if r.get("working"):
            continue
        idle_h = _age_sec(r.get("updated_at"), now) / 3600.0
        if idle_h >= STALL_HOURS:
            stalled.append(r)
    stalled.sort(key=lambda r: _age_sec(r.get("updated_at"), now), reverse=True)
    severe = sum(1 for r in stalled if _age_sec(r.get("updated_at"), now) >= 24 * 3600)

    # ── needs you (blocked + gates)
    def gate_wait(r):
        since, actor = _stage_since(r, timeline_cache)
        return since, actor

    needs = []
    for r in blocked:
        needs.append((0, PRIORITY_RANK.get(r.get("priority") or "", 4), -_age_sec(r.get("updated_at"), now), r))
    for r in gates:
        needs.append((1, PRIORITY_RANK.get(r.get("priority") or "", 4), -_age_sec(gate_wait(r)[0], now), r))
    needs.sort(key=lambda x: (x[0], x[1], x[2]))
    needs_rows = []
    for _grp, _pr, _neg, r in needs:
        st = r.get("state")
        if st == "blocked":
            sub = f"#{r['number']} · blocked · idle {_fmt(_age_sec(r.get('updated_at'), now))} · {r.get('priority') or 'no priority'}"
        else:
            since, _actor = gate_wait(r)
            sub = f"#{r['number']} · {st} · waiting {_fmt(_age_sec(since, now))} · {GATE_MEANING.get(st, st)}"
            if r.get("priority"):
                sub += f" · {r['priority']}"
        needs_rows.append({
            "number": r["number"],
            "repo": r.get("repo") or repo,
            "title": r.get("title") or "",
            "subtitle": sub,
            "badge": st,
            "priority": r.get("priority") or "",
            "state": st,
            "url": r.get("url") or "",
        })

    # ── stalled rows
    stalled_rows = []
    for r in stalled[:20]:
        idle = _fmt(_age_sec(r.get("updated_at"), now))
        ctx = _context(r)
        sub = f"#{r['number']} · {r.get('state')} · idle {idle} · {r.get('priority') or 'no priority'}"
        if ctx:
            sub += f" · {ctx}"
        stalled_rows.append({
            "number": r["number"],
            "repo": r.get("repo") or repo,
            "title": r.get("title") or "",
            "subtitle": sub,
            "badge": r.get("state") or "",
            "priority": r.get("priority") or "",
            "state": r.get("state") or "",
            "url": r.get("url") or "",
        })

    # ── in flight (agent-driven + queued)
    flight = agent_work + queued
    flight.sort(key=lambda r: (PRIORITY_RANK.get(r.get("priority") or "", 4), -_age_sec(r.get("updated_at"), now)))
    flight_rows = []
    for r in flight:
        ctx = _context(r)
        idle = _fmt(_age_sec(r.get("updated_at"), now))
        sub = f"#{r['number']} · {r.get('kind') or 'issue'} · {r.get('priority') or 'no priority'}"
        if ctx:
            sub += f" · {ctx}"
        sub += f" · idle {idle}"
        flight_rows.append({
            "number": r["number"],
            "repo": r.get("repo") or repo,
            "title": r.get("title") or "",
            "subtitle": sub,
            "badge": r.get("state") or "",
            "priority": r.get("priority") or "",
            "state": r.get("state") or "",
            "url": r.get("url") or "",
        })

    # ── initiatives
    init_open = defaultdict(list)
    init_closed = defaultdict(list)
    for r in open_recs:
        if r.get("initiative"):
            init_open[r["initiative"]].append(r)
    for r in closed_recs:
        if r.get("initiative"):
            init_closed[r["initiative"]].append(r)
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

    ms_due = {m.get("id"): (m.get("due_on") or "")[:10] for m in milestones
              if m.get("state") == "open" and (m.get("due_on") or "").strip()}
    init_keys = sorted(set(init_open) | set(init_closed), key=lambda k: (-len(init_open.get(k, [])), k))
    initiative_rows = []
    for key in init_keys:
        op = init_open.get(key, [])
        cl = init_closed.get(key, [])
        total = len(op) + len(cl)
        pct = round(100.0 * len(cl) / total) if total else 0
        active_n = sum(1 for r in op if r.get("state") in AGENT_STATES or r.get("state") == "queued")
        blocked_n = sum(1 for r in op if r.get("state") == "blocked")
        title = INITIATIVE_TITLES.get(key, key.replace("-", " ").capitalize())
        dues = sorted(ms_due[r["milestone_id"]] for r in op if r.get("milestone_id") in ms_due)
        eff_due = dues[0] if dues else ""
        due_day = _parse(eff_due) if eff_due else None
        if due_day:
            due_day = due_day.replace(tzinfo=timezone.utc)
        overdue_d = max(0, (now.date() - due_day.date()).days) if due_day else 0
        due_part = ""
        if due_day:
            due_part = f"due {due_day.day} {due_day.strftime('%b')}" + (f" · {overdue_d}d late" if overdue_d else "") + " · "
        sub = due_part + f"{len(op)} open · {len(cl)} done"
        if active_n:
            sub += f" · {active_n} active"
        if blocked_n:
            sub += f" · {blocked_n} blocked"
        pace7 = _pace7(cl)
        eta_txt = _eta_text(len(op), pace7)
        if overdue_d >= 14:
            tone = "danger"
        elif overdue_d > 0 or (len(op) and (blocked_n or pace7 == 0)):
            tone = "warn"
        else:
            tone = "default"
        initiative_rows.append({
            "name": key,
            "title": title,
            "subtitle": sub,
            "badge": f"{overdue_d}d late" if overdue_d else "",
            "open": len(op),
            "closed": len(cl),
            "pct": pct,
            "blocked": blocked_n,
            "due": eff_due,
            "overdue": overdue_d,
            "tone": tone,
            "metrics": [
                ["Open", str(len(op))],
                ["Done", str(len(cl))],
                ["Active", str(active_n)],
                ["Blocked", str(blocked_n)],
                ["Pace", f"{pace7:.1f}/d"],
                ["ETA", eta_txt],
            ],
            "spark": _cum_series(cl, 14) if cl else [],
            "spark_label": "done · last 14d",
        })
    initiative_rows.sort(key=lambda r: (0, r["due"], -r["open"]) if r.get("due") else (1, "", -r["open"]))

    # ── epics / roadmap (milestones with open tickets)
    open_in_ms = defaultdict(list)
    for r in open_recs:
        if r.get("milestone_id") is not None:
            open_in_ms[r["milestone_id"]].append(r)
    closed_in_ms = defaultdict(list)
    for r in closed_recs:
        if r.get("milestone_id") is not None:
            closed_in_ms[r["milestone_id"]].append(r)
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
        act = sum(1 for r in recs if r.get("state") in AGENT_STATES or r.get("state") == "queued")
        blk = sum(1 for r in recs if r.get("state") == "blocked")
        gates_n = sum(1 for r in recs if r.get("state") in GATE_STATES)
        due_raw = (m.get("due_on") or "")[:10]
        due_day = _parse(due_raw)
        if due_day:
            due_day = due_day.replace(tzinfo=timezone.utc)
        due = due_raw if due_day else ""
        overdue_d = max(0, (now.date() - due_day.date()).days) if due_day else 0
        if due_day:
            due_lbl = f"{due_day.day} {due_day.strftime('%b')}"
            sub = f"due {due_lbl}" + (f" · {overdue_d}d late" if overdue_d else "")
        else:
            sub = "no due date"
        if gates_n:
            sub += f" · {gates_n} at gates"
        pace7 = _pace7(cl_recs)
        eta_txt = _eta_text(op, pace7)
        if overdue_d >= 14:
            tone = "danger"
        elif overdue_d > 0 or (op > 0 and pace7 == 0):
            tone = "warn"
        else:
            tone = "default"
        epic_rows.append({
            "id": m.get("id"),
            "title": m.get("title") or "",
            "subtitle": sub,
            "badge": f"{overdue_d}d late" if overdue_d else "",
            "open": op,
            "closed": cl,
            "pct": pct,
            "blocked": blk,
            "due": due,
            "overdue": overdue_d,
            "tone": tone,
            "metrics": [
                ["Open", str(op)],
                ["Done", str(cl)],
                ["Active", str(act)],
                ["Blocked", str(blk)],
                ["Pace", f"{pace7:.1f}/d"],
                ["ETA", eta_txt],
            ],
            "spark": _cum_series(cl_recs, 14) if cl_recs else [],
            "spark_label": "done · last 14d",
        })
    epic_rows.sort(key=lambda e: (0, e["due"], -e["open"]) if e.get("due") else (1, "", -e["open"]))

    # ── roadmap forecast (active epics)
    active_epic_ids = {e["id"] for e in epic_rows}
    active_closed = [r for r in closed_recs if r.get("milestone_id") in active_epic_ids]
    roadmap_open = sum(e["open"] for e in epic_rows)
    roadmap_pace = _pace7(active_closed)
    if roadmap_open == 0:
        fc_text = f"all {len(epic_rows)} epics in flight are complete"
    elif roadmap_pace > 0:
        fc_text = (f"{roadmap_open} open across {len(epic_rows)} epics · "
                   f"closing {roadmap_pace:.1f}/day over 7d · all done ≈ {_eta_text(roadmap_open, roadmap_pace)}")
    else:
        fc_text = f"{roadmap_open} open across {len(epic_rows)} epics · no closes in the last 7d"
    roadmap_burnup = _cum_series(active_closed, 30)
    epic_open_chart = []
    by_open = sorted(epic_rows, key=lambda e: -e["open"])
    for e in by_open[:10]:
        t = re.sub(r"^Epic[^:]*:\s*", "", e["title"] or "")
        epic_open_chart.append({"label": _short(t or e["title"], 28), "value": e["open"]})
    if len(by_open) > 10:
        epic_open_chart.append({"label": "Other epics", "value": sum(e["open"] for e in by_open[10:])})

    # ── pipeline stages
    stage_rows = []
    stage_chart = []
    for st in PIPELINE_ORDER:
        recs = [r for r in open_recs if r.get("state") == st]
        if not recs:
            continue
        stalled_n = sum(1 for r in recs if r in stalled)
        oldest = 0.0
        for r in recs:
            since, _ = _stage_since(r, timeline_cache) if (st in GATE_STATES or st == "blocked") else (r.get("updated_at"), "")
            oldest = max(oldest, _age_sec(since, now))
        stage_rows.append({
            "stage": st,
            "meaning": STATE_MEANING.get(st, ""),
            "open": len(recs),
            "stalled": stalled_n,
            "oldest": _fmt(oldest),
        })
        stage_chart.append({"label": st, "value": len(recs)})

    # ── velocity (last 14 days)
    today = now.date()
    closed_by_day = Counter((r.get("closed_at") or "")[:10] for r in closed_recs if r.get("closed_at"))
    velocity_rows = []
    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        velocity_rows.append({"label": f"{d.strftime('%b')} {d.day}", "value": int(closed_by_day.get(d.isoformat(), 0))})

    cutoff7 = now - timedelta(days=7)
    closed7 = sum(1 for r in closed_recs if (_parse(r.get("closed_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= cutoff7)
    last_close_ts = max((r.get("closed_at") for r in closed_recs if r.get("closed_at")), default="")

    # ── recently closed
    recent_closed = sorted(closed_recs, key=lambda r: r.get("closed_at") or "", reverse=True)[:12]
    closed_rows = []
    for r in recent_closed:
        ctx = _context(r)
        sub = f"#{r['number']} · closed {_fmt(_age_sec(r.get('closed_at'), now))} ago"
        if ctx:
            sub += f" · {ctx}"
        closed_rows.append({
            "number": r["number"],
            "repo": r.get("repo") or repo,
            "title": r.get("title") or "",
            "subtitle": sub,
            "badge": r.get("kind") or "",
            "url": r.get("url") or "",
        })

    # ── open pull requests
    pr_rows = []
    pr_stale = 0
    pr_older_1d = 0
    pr_oldest_days = 0.0
    for p in sorted(pulls, key=lambda x: x.get("updated_at") or "", reverse=True)[:30]:
        body = p.get("body") or ""
        m = re.search(r"(?:Fixes|Closes|Resolves)\s+#(\d+)", body, re.I)
        issue_no = m.group(1) if m else ""
        if not issue_no:
            bm = re.search(r"(?:issue|flt)-(\d+)", p.get("branch") or "", re.I)
            if bm:
                issue_no = bm.group(1)
        ref = f"for #{issue_no}" if issue_no else (p.get("branch") or "")
        open_s = _age_sec(p.get("created_at"), now)
        idle_s = _age_sec(p.get("updated_at"), now)
        pr_oldest_days = max(pr_oldest_days, open_s / 86400.0)
        if open_s >= 86400:
            pr_older_1d += 1
        stale = idle_s >= 86400
        if stale:
            pr_stale += 1
        sub = f"#{p['number']} · {ref} · open {_fmt(open_s)} · updated {_fmt(idle_s)} ago"
        pr_rows.append({
            "number": p.get("number"),
            "title": p.get("title") or "",
            "subtitle": sub,
            "badge": "stale" if stale else "PR",
            "url": p.get("url") or "",
        })

    # ── project health: flow, backlog, gates, PRs, epics
    def _flow_count(recs, field, lo_days, hi_days):
        n = 0
        for r in recs:
            dt = _parse(r.get(field))
            if dt and lo_days <= (now - dt).total_seconds() / 86400.0 < hi_days:
                n += 1
        return n

    all_recs = open_recs + closed_recs
    created7 = _flow_count(all_recs, "created_at", 0, 7)
    created_prev7 = _flow_count(all_recs, "created_at", 7, 14)
    closed_prev7 = _flow_count(closed_recs, "closed_at", 7, 14)
    net7 = created7 - closed7

    def _lead_median(lo_days, hi_days):
        vals = []
        for r in closed_recs:
            ca, cr = _parse(r.get("closed_at")), _parse(r.get("created_at"))
            if not ca or not cr:
                continue
            age_d = (now - ca).total_seconds() / 86400.0
            if lo_days <= age_d < hi_days:
                vals.append(max(0.0, (ca - cr).total_seconds() / 86400.0))
        return _median(vals)

    lead7 = _lead_median(0, 7)
    lead_prev7 = _lead_median(7, 14)

    high_backlog = [r for r in open_recs if r.get("state") == "backlog" and r.get("priority") in ("urgent", "high")]
    urgent_backlog = sum(1 for r in high_backlog if r.get("priority") == "urgent")

    gate_oldest = 0.0
    for r in gates:
        since, _actor = gate_wait(r)
        gate_oldest = max(gate_oldest, _age_sec(since, now))
    blocked_oldest = max((_age_sec(r.get("updated_at"), now) for r in blocked), default=0.0)
    attention_oldest = max(gate_oldest, blocked_oldest)

    overdue_epics = [e for e in epic_rows if e.get("overdue")]
    worst_overdue = max((e["overdue"] for e in epic_rows), default=0)

    stalled_nums = {r["number"] for r in stalled}
    moving_rows = [row for row in flight_rows if row["number"] not in stalled_nums]
    gates_rows = [row for row in needs_rows if row["state"] in GATE_STATES]
    blocked_rows = [row for row in needs_rows if row["state"] == "blocked"]

    prio_chart = []
    for key, label in (("urgent", "Urgent"), ("high", "High"), ("medium", "Medium"), ("low", "Low"), ("", "No priority")):
        n = sum(1 for r in open_recs if (r.get("priority") or "") == key)
        if n:
            prio_chart.append({"label": label, "value": n})

    # ── health signals (ok / watch / act)
    vel7 = closed7 / 7.0
    vel_prev7 = closed_prev7 / 7.0
    if closed7 == 0:
        vel_status = "act"
    elif vel_prev7 and vel7 < vel_prev7 * 0.8:
        vel_status = "watch"
    else:
        vel_status = "ok"
    vel_reading = f"{closed7} closed in 7d · {vel7:.0f}/day"
    if closed_prev7:
        vel_reading += f" (prior week {vel_prev7:.0f}/day)"

    signals = []
    n_needs = len(gates) + len(blocked)
    if n_needs == 0:
        need_status = "ok"
    elif attention_oldest >= 14 * 86400:
        need_status = "act"
    else:
        need_status = "watch"
    signals.append({
        "title": "Needs you",
        "subtitle": (f"{len(gates)} gates · {len(blocked)} blocked · oldest waiting {_fmt(attention_oldest)}"
                     if n_needs else "nothing parked on a person"),
        "badge": need_status,
        "tab": "needs",
    })

    stall_ratio = (len(stalled) / len(agent_work)) if agent_work else 0.0
    if stall_ratio >= 0.5:
        agent_status = "act"
    elif stalled:
        agent_status = "watch"
    elif working:
        agent_status = "ok"
    else:
        agent_status = "watch"
    signals.append({
        "title": "Agent line",
        "subtitle": f"{len(working)} working · {len(stalled)} stalled ≥{STALL_HOURS:g}h ({severe} ≥1d) · {len(queued)} queued",
        "badge": agent_status,
        "tab": "flight",
    })

    if pr_oldest_days >= 14:
        pr_status = "act"
    elif pulls and (pr_oldest_days >= 3 or pr_stale):
        pr_status = "watch"
    else:
        pr_status = "ok"
    signals.append({
        "title": "PR queue",
        "subtitle": (f"{len(pulls)} open · {pr_older_1d} older than 1d · {pr_stale} idle ≥1d · oldest {pr_oldest_days:.0f}d"
                     if pulls else "no open pull requests"),
        "badge": pr_status,
        "tab": "flight",
    })

    if len(overdue_epics) >= 3 or worst_overdue >= 14:
        epic_status = "act"
    elif overdue_epics:
        epic_status = "watch"
    else:
        epic_status = "ok"
    signals.append({
        "title": "Roadmap",
        "subtitle": (f"{len(epic_rows)} epics in flight · {len(overdue_epics)} past due · worst {worst_overdue}d late"
                     if overdue_epics else f"{len(epic_rows)} epics in flight · none past due"),
        "badge": epic_status,
        "tab": "roadmap",
    })

    signals.append({"title": "Velocity", "subtitle": vel_reading, "badge": vel_status})

    signals.append({
        "title": "Backlog drift",
        "subtitle": f"{created7} opened vs {closed7} closed in 7d · net {'+' if net7 > 0 else ''}{net7}",
        "badge": "watch" if net7 > 0 else "ok",
    })

    if (lead_prev7 and lead7 > lead_prev7 * 1.25) or (lead7 == 0 and closed7 > 0):
        lead_status = "watch"
    else:
        lead_status = "ok"
    lead_reading = f"median {lead7:.1f}d from open to close (7d closes)" if lead7 else "no closes with usable dates in 7d"
    if lead_prev7 and lead7:
        lead_reading += f" · prior week {lead_prev7:.1f}d"
    signals.append({"title": "Cycle time", "subtitle": lead_reading, "badge": lead_status})

    signals.append({
        "title": "Backlog",
        "subtitle": f"{backlog_n} open backlog · {len(high_backlog)} high+ ({urgent_backlog} urgent)",
        "badge": "watch" if urgent_backlog else "ok",
    })

    if not commit:
        main_status, main_reading = "watch", "no commit data"
    else:
        commit_age = _age_sec(commit.get("date"), now)
        main_status = "ok" if commit_age < 12 * 3600 else ("watch" if commit_age < 48 * 3600 else "act")
        main_reading = f"last commit {_fmt(commit_age)} ago · {commit.get('sha', '')[:8]} {_short(commit.get('message') or '', 60)}"
    signals.append({"title": "Main branch", "subtitle": main_reading, "badge": main_status})

    tab_counts = {
        "health": 0,
        "needs": len(needs_rows),
        "flight": len(stalled),
        "roadmap": len(overdue_epics),
    }

    # ── company / agent-line issues
    company_rows = []
    c_sorted = sorted(company, key=lambda r: (PRIORITY_RANK.get(r.get("priority") or "", 4), -_age_sec(r.get("updated_at"), now)))
    for r in c_sorted[:14]:
        sub = f"#{r['number']} · {r.get('priority') or 'no priority'} · {r.get('kind') or 'issue'} · updated {_fmt(_age_sec(r.get('updated_at'), now))} ago"
        company_rows.append({
            "number": r["number"],
            "repo": r.get("repo") or COMPANY_REPO,
            "title": r.get("title") or "",
            "subtitle": sub,
            "badge": r.get("priority") or "open",
            "url": r.get("url") or "",
        })

    # ── pulse markdown
    pulse = []
    if working:
        pulse.append(f"- **Agent line** · {len(working)} ticket(s) carry `agent/working`; {len(stalled)} agent ticket(s) idle past {STALL_HOURS:g}h.")
    elif agent_work:
        max_idle = max(_age_sec(r.get("updated_at"), now) for r in agent_work)
        pulse.append(f"- **Agent line** · idle — no ticket carries `agent/working`; {len(stalled)} agent-driven ticket(s) idle ≥{STALL_HOURS:g}h (oldest quiet {_fmt(max_idle)}).")
    else:
        pulse.append("- **Agent line** · no tickets in an agent-driven state.")
    if commit:
        pulse.append(f"- **Main** · last commit `{commit.get('sha','')[:8]}` {_fmt(_age_sec(commit.get('date'), now))} ago — {_short(commit.get('message') or '', 80)}")
    if pulls:
        newest_pr = max((p.get("updated_at") or "" for p in pulls), default="")
        pulse.append(f"- **Open PRs** · {len(pulls)} open · newest activity {_fmt(_age_sec(newest_pr, now))} ago")
    gate_bits = ", ".join(f"{g} {by_state.get(g, 0)}" for g in GATE_STATES if by_state.get(g))
    pulse.append(f"- **Needs you** · {len(gates)} gate(s){(' (' + gate_bits + ')') if gate_bits else ''} · {len(blocked)} blocked")
    top_inits = sorted(initiative_rows, key=lambda x: -x["open"])[:3]
    if top_inits:
        pulse.append("- **Initiatives** · " + " · ".join(f"{i['title']} {i['pct']}%" for i in top_inits) + f" · {len(epic_rows)} epics in flight")
    if closed7:
        pulse.append(f"- **Closed** · {closed7} in the last 7 days ({closed7 / 7:.0f}/day) · last close {_fmt(_age_sec(last_close_ts, now))} ago")
    urgent_c = sum(1 for r in company if r.get("priority") in ("urgent", "critical"))
    high_c = sum(1 for r in company if r.get("priority") == "high")
    if company:
        pulse.append(f"- **Factory backlog** · {len(company)} open `{COMPANY_REPO}` issues ({urgent_c} urgent · {high_c} high)")
    if errors:
        pulse.append(f"- **Partial data** · {_short('; '.join(errors), 180)}")

    # ── stats
    active_total = sum(1 for r in open_recs if r.get("state") not in ("backlog",) and r.get("state") not in TERMINAL)
    if working:
        flight_tone = "accent"
    elif stalled:
        flight_tone = "warn"
    else:
        flight_tone = "default"
    stats = [
        {
            "label": "Needs you",
            "value": n_needs,
            "hint": f"{len(gates)} gates · {len(blocked)} blocked",
            "tone": "warn" if n_needs else "muted",
        },
        {
            "label": "Stalled",
            "value": len(stalled),
            "hint": f"≥{STALL_HOURS:g}h without an update · {severe} ≥1d",
            "tone": "danger" if stalled else "muted",
        },
        {
            "label": "In flight",
            "value": len(agent_work) + len(queued),
            "hint": f"{len(working)} working · {len(queued)} queued",
            "tone": flight_tone,
        },
        {
            "label": "Open",
            "value": len(open_recs),
            "hint": f"{backlog_n} backlog · {active_total} active",
            "tone": "default",
        },
        {
            "label": "Closed · 7d",
            "value": closed7,
            "hint": f"{closed7 / 7:.0f}/day · net {'+' if net7 > 0 else ''}{net7} open",
            "tone": "default",
        },
        {
            "label": "Epics overdue",
            "value": len(overdue_epics),
            "hint": f"of {len(epic_rows)} in flight · worst {worst_overdue}d late",
            "tone": "danger" if overdue_epics else "muted",
        },
    ]

    return {
        "stats": stats,
        "pulse_text": "\n".join(pulse),
        "signals_rows": signals,
        "priority_chart": prio_chart,
        "tab_counts": tab_counts,
        "initiative_rows": initiative_rows,
        "epic_rows": epic_rows,
        "roadmap_forecast": {"text": fc_text},
        "roadmap_burnup": roadmap_burnup,
        "epic_open_chart": epic_open_chart,
        "needs_rows": needs_rows,
        "gates_rows": gates_rows,
        "blocked_rows": blocked_rows,
        "stalled_rows": stalled_rows,
        "flight_rows": flight_rows,
        "moving_rows": moving_rows,
        "stage_rows": stage_rows,
        "stage_chart": stage_chart,
        "velocity_rows": velocity_rows,
        "closed_rows": closed_rows,
        "pr_rows": pr_rows,
        "company_rows": company_rows,
    }


# ───────────────────────────── detail commands ─────────────────────────────

def _cmd_initiative(name: str) -> dict:
    name = (name or "").strip()
    if not name or name.startswith("{"):
        raise RuntimeError("missing initiative name")
    if name.startswith("initiative/"):
        name = name[len("initiative/"):]
    snap = _cached_snapshot()
    web = snap.get("web") or WEB_DEFAULT
    repo = snap.get("repo") or REPO_DEFAULT
    op = [r for r in snap.get("open") or [] if r.get("initiative") == name]
    cl = [r for r in snap.get("closed") or [] if r.get("initiative") == name]
    total = len(op) + len(cl)
    pct = round(100.0 * len(cl) / total) if total else 0
    title = INITIATIVE_TITLES.get(name, name)
    by_state = Counter(r.get("state") or "" for r in op)
    by_prio = Counter(r.get("priority") or "none" for r in op)
    gates_n = sum(1 for r in op if r.get("state") in GATE_STATES)
    blocked_n = by_state.get("blocked", 0)
    active = [r for r in op if r.get("state") in AGENT_STATES or r.get("state") == "queued"]
    url = ""
    lid = (snap.get("label_ids") or {}).get(f"initiative/{name}")
    if lid:
        url = f"{web}/{repo}/issues?state=open&labels={lid}"
    else:
        url = f"{web}/{repo}/issues?state=open&q={urllib.parse.quote('label:' + 'initiative/' + name)}"
    lines = [f"## {title}", "", f"[Open its {len(op)} open tickets on Gitea ↗]({url})", ""]
    lines.append(
        f"**Progress** {len(cl)} / {total} done ({pct}%) · **Open** {len(op)} · **Active** {len(active)} · "
        f"**Blocked** {blocked_n} · **At gates** {gates_n}"
    )
    if by_prio:
        lines.append("**Open by priority** · " + " · ".join(f"{k} {v}" for k, v in sorted(by_prio.items(), key=lambda kv: PRIORITY_RANK.get(kv[0], 4))))
    lines.append("")
    lines.append("### Open by stage")
    for st in PIPELINE_ORDER + ["backlog"]:
        n = by_state.get(st, 0)
        if n:
            lines.append(f"- `{st}` — {n} — {STATE_MEANING.get(st, '')}")
    attention = [r for r in op if r.get("state") in GATE_STATES or r.get("state") == "blocked"]
    attention.sort(key=lambda r: (PRIORITY_RANK.get(r.get("priority") or "", 4), -_age_sec(r.get("updated_at"))))
    if attention:
        lines.append("")
        lines.append("### Needs a person")
        for r in attention[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('state')} · priority {r.get('priority') or 'none'} · idle {_fmt(_age_sec(r.get('updated_at')))}")
    if active:
        lines.append("")
        lines.append("### In flight")
        for r in sorted(active, key=lambda r: -_age_sec(r.get("updated_at")))[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('state')} · priority {r.get('priority') or 'none'} · idle {_fmt(_age_sec(r.get('updated_at')))}")
    high_backlog = [r for r in op if r.get("state") == "backlog" and r.get("priority") in ("urgent", "high")]
    if high_backlog:
        lines.append("")
        lines.append("### High-priority backlog")
        for r in high_backlog[:10]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('kind') or 'issue'} · priority {r.get('priority')}")
    links = [{"label": f"Open its {len(op)} open tickets on Gitea", "url": url}]
    return {"ok": True, "text": "\n".join(lines), "links": links, "from": f"{repo} · initiative/{name}"}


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
    total = (ms.get("open") or len(op)) + (ms.get("closed") or len(cl))
    open_n = ms.get("open") or len(op)
    closed_n = ms.get("closed") or len(cl)
    pct = round(100.0 * closed_n / total) if total else 0
    by_state = Counter(r.get("state") or "" for r in op)
    blocked = [r for r in op if r.get("state") == "blocked"]
    gates_n = sum(1 for r in op if r.get("state") in GATE_STATES)
    active = [r for r in op if r.get("state") in AGENT_STATES or r.get("state") == "queued"]
    ms_url = ms.get("url") or f"{web}/{repo}/milestone/{mid_s}"
    tickets_url = f"{web}/{repo}/issues?state=open&milestone={mid_s}"
    lines = [f"## {ms.get('title') or ''}", "", f"[Open milestone on Gitea ↗]({ms_url}) · [Open its {open_n} open tickets ↗]({tickets_url})", ""]
    lines.append(
        f"**Progress** {closed_n} / {total} done ({pct}%) · **Open** {open_n} · **Active** {len(active)} · "
        f"**Blocked** {len(blocked)} · **At gates** {gates_n}"
    )
    if ms.get("due_on"):
        lines.append(f"**Due** {str(ms.get('due_on'))[:10]} · **Milestone state** {ms.get('state')}")
    lines.append("")
    lines.append("### Open by stage")
    for st in PIPELINE_ORDER + ["backlog"]:
        n = by_state.get(st, 0)
        if n:
            lines.append(f"- `{st}` — {n} — {STATE_MEANING.get(st, '')}")
    if blocked or gates_n:
        lines.append("")
        lines.append("### Needs a person")
        att = sorted(blocked + [r for r in op if r.get("state") in GATE_STATES], key=lambda r: (PRIORITY_RANK.get(r.get("priority") or "", 4), -_age_sec(r.get("updated_at"))))
        for r in att[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('state')} · priority {r.get('priority') or 'none'} · idle {_fmt(_age_sec(r.get('updated_at')))}")
    if active:
        lines.append("")
        lines.append("### In flight")
        for r in sorted(active, key=lambda r: -_age_sec(r.get("updated_at")))[:12]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — {r.get('state')} · priority {r.get('priority') or 'none'} · idle {_fmt(_age_sec(r.get('updated_at')))}")
    if cl:
        lines.append("")
        lines.append("### Recently closed in this epic")
        for r in sorted(cl, key=lambda r: r.get("closed_at") or "", reverse=True)[:8]:
            lines.append(f"- #{r['number']} **{_short(r.get('title') or '', 90)}** — closed {_fmt(_age_sec(r.get('closed_at')))} ago")
    links = [
        {"label": "Open milestone on Gitea", "url": ms_url},
        {"label": f"Open its {open_n} open tickets on Gitea", "url": tickets_url},
    ]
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

    comments = []
    total_comments = int(it.get("comments") or 0)
    if total_comments > 0:
        last_page = max(1, math.ceil(min(total_comments, 1000) / 50))
        try:
            comments = gitea.api(f"/repos/{repo}/issues/{num}/comments", {"limit": 50, "page": last_page}) or []
        except Exception:
            comments = []
        if not comments and last_page > 1:
            try:
                comments = gitea.api(f"/repos/{repo}/issues/{num}/comments", {"limit": 50, "page": 1}) or []
            except Exception:
                comments = []

    moves = []
    try:
        moves = _timeline_moves(gitea, repo, num)
    except Exception:
        moves = []

    pr = None
    if repo == gitea.repo:
        try:
            pulls = gitea.api(f"/repos/{repo}/pulls", {"state": "open", "limit": 50, "page": 1}) or []
            for p in pulls if isinstance(pulls, list) else []:
                pbody = p.get("body") or ""
                branch = ((p.get("head") or {}).get("ref") or "")
                if re.search(rf"(?:Fixes|Closes|Resolves)\s+#{num}\b", pbody, re.I) or branch in (f"issue-{num}",):
                    pr = p
                    break
        except Exception:
            pr = None

    issue_url = it.get("html_url") or f"{web}/{repo}/issues/{num}"
    lines = []
    lines.append(f"**State** `{rec['state'] or 'none'}` · **Priority** {rec['priority'] or 'none'} · **Kind** {rec['kind'] or 'none'}")
    if rec["state"] in GATE_STATES:
        lines.append(f"**Waiting on you** · {rec['state']} — {GATE_MEANING.get(rec['state'], '')}. Check the PR and the ticket, then move it on.")
    elif rec["state"] == "blocked":
        lines.append("**Blocked** · the agent line cannot continue until someone unblocks this.")
    lines.append(f"[Open #{num} on Gitea ↗]({issue_url})")
    meta_bits = []
    if rec.get("initiative"):
        meta_bits.append(f"**Initiative** {INITIATIVE_TITLES.get(rec['initiative'], rec['initiative'])}")
    if rec.get("milestone_title"):
        meta_bits.append(f"**Epic** {rec['milestone_title']}")
    if rec.get("assignees"):
        meta_bits.append(f"**Assignees** {', '.join(rec['assignees'])}")
    if meta_bits:
        lines.append(" · ".join(meta_bits))
    since, actor = _stage_since(rec, {str(num): {"state": rec["state"], "moves": moves}})
    age = _age_sec(rec.get("created_at"))
    idle = _age_sec(rec.get("updated_at"))
    in_stage = _age_sec(since) if since else None
    lines.append(
        f"**Age** {_fmt(age)} · **Last update** {_fmt(idle)} ago · **Comments** {total_comments}"
        + (f" · **In stage** {_fmt(in_stage)}" + (f" ({actor})" if actor else "") if in_stage is not None else "")
    )
    if rec.get("working"):
        lines.append("**Run** `agent/working` is set on this ticket now.")
    if names:
        lines.append("**Labels** · " + " ".join(f"`{n}`" for n in names))
    if pr:
        lines.append(f"**Open PR** · #{pr.get('number')} {pr.get('title') or ''}")
    lines.append("")
    lines.append("### Body")
    lines.append(body[:3500] + ("\n\n*(body truncated)*" if len(body) > 3500 else "") if body.strip() else "*(no description)*")
    if moves:
        lines.append("")
        lines.append("### State history")
        for m in moves[-10:]:
            when = _parse(m.get("at"))
            stamp = when.strftime("%Y-%m-%d %H:%M") if when else m.get("at")
            lines.append(f"- {stamp} → `{m.get('state')}`" + (f" by {m.get('actor')}" if m.get("actor") else ""))
    recent_comments = [c for c in comments if isinstance(c, dict) and (c.get("body") or "").strip()]
    if recent_comments:
        lines.append("")
        lines.append("### Recent comments")
        for c in recent_comments[-6:]:
            who = (c.get("user") or {}).get("login") or "unknown"
            when = _parse(c.get("created_at"))
            stamp = when.strftime("%Y-%m-%d %H:%M") if when else ""
            text = _short(c.get("body") or "", 450)
            lines.append(f"- **{who}** · {stamp} — {text}")
    links = [{"label": f"Open #{num} on Gitea", "url": issue_url}]
    if pr and pr.get("html_url"):
        links.append({"label": f"Open PR #{pr.get('number')} on Gitea", "url": pr["html_url"]})
    if (it.get("milestone") or {}).get("html_url"):
        links.append({"label": "Open its epic on Gitea", "url": it["milestone"]["html_url"]})
    return {
        "ok": True,
        "text": "\n".join(lines),
        "links": links,
        "from": f"{repo}#{num}",
        "date": it.get("updated_at") or "",
    }


# ───────────────────────────── cli ─────────────────────────────

def _overview() -> dict:
    snap = _cached_snapshot()
    return {
        "ok": True,
        "generated_at": _now().isoformat(),
        "repo": snap.get("repo"),
        "derived": snap.get("derived") or {},
    }


def _refresh() -> dict:
    lock = _cache_path().with_name("fleets_board_refresh.lock")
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
                raise RuntimeError("usage: fleets_board.py issue <owner/repo> <number>")
            out = _cmd_issue(argv[2], argv[3])
        elif cmd == "initiative":
            if len(argv) < 3:
                raise RuntimeError("usage: fleets_board.py initiative <name>")
            out = _cmd_initiative(argv[2])
        elif cmd == "epic":
            if len(argv) < 3:
                raise RuntimeError("usage: fleets_board.py epic <milestone-id>")
            out = _cmd_epic(argv[2])
        else:
            raise RuntimeError(f"unknown command: {cmd}")
    except Exception as exc:
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
