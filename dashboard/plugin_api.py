"""Boards — generic dashboard boards for Hermes.

A board is a JSON file in `<hermes home>/boards/<id>.json` (also read from the
default home's boards/ when this is a named profile). The plugin renders every
board it finds: stats on top, then sections of probes / lists / tables /
markdown / links, all fed by declarative named sources resolved here.

Board file shape (all fields optional unless noted):

{
  "id": "sites",                 # defaults to the file name
  "title": "Sites",
  "description": "uptime and links",
  "icon": "globe",               # a codicon name for the rail row
  "order": 40,
  "refreshSeconds": 60,
  "sources": {
    "sites":  {"type": "probe", "items": [{"name": "Site", "url": "https://example.com"}]},
    "stats":  {"type": "http_json", "url": "https://api.example.com/stats",
               "headers": {"Authorization": "Bearer ${MY_TOKEN}"}},
    "notes":  {"type": "file", "glob": "~/.hermes/notes/*.md"},
    "text":   {"type": "http_text", "url": "https://example.com/status"},
    "cmd":    {"type": "command", "command": "uptime", "timeout": 10}
  },
  "stats": [
    {"label": "Open issues", "source": "stats", "path": "open_issues",
     "hint": "on the tracker"},
    {"label": "Up", "source": "sites", "path": "0.ok", "hintSource": "sites", "hintPath": "0.status"}
  ],
  "sections": [
    {"title": "Probes", "type": "probes", "source": "sites"},
    {"title": "Issues", "type": "list", "source": "data", "path": "issues",
     "item": {"title": "title", "subtitle": ["number", "state"], "meta": "updated",
              "url": "url", "badge": "status"}},
    {"title": "Fleet", "type": "table", "source": "data", "path": "vms",
     "columns": [{"key": "name", "label": "VM"}, {"key": "state", "label": "State"}]},
    {"title": "Notes", "type": "markdown", "source": "notes", "path": "text", "maxHeight": 320},
    {"title": "Links", "type": "links", "items": [{"label": "Gitea", "url": "https://..."}]}
  ]
}

Source types: probe, http_json, http_text, file, command. Strings in source
config accept `${ENV_VAR}` expansion (missing variable -> empty string).

Routes (mounted at /api/plugins/boards/):
  GET  /boards          list of board summaries
  GET  /run?board=<id>  board definition + every named source resolved (cached refreshSeconds)
  POST /refresh         drop the cache
"""

from __future__ import annotations

import concurrent.futures
import glob
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import APIRouter, Request

router = APIRouter()

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
DEFAULT_TTL = 60.0
DEFAULT_TIMEOUT = 15
TEXT_LIMIT = 40000
BOARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}  # key "<board>/<source>" -> (ts, result)
_boards_lock = threading.Lock()


def _hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    return Path(env) if env else Path.home() / ".hermes"


def _board_dirs() -> list[Path]:
    dirs = [_hermes_home() / "boards"]
    default_boards = Path.home() / ".hermes" / "boards"
    if default_boards not in dirs:
        dirs.append(default_boards)
    return dirs


def _board_roots() -> list[tuple[Path, str | None]]:
    """(directory, implicit agent) for every place boards can live.
    Global dirs first, then per-profile dirs ~/.hermes/profiles/<name>/boards."""
    roots: list[tuple[Path, str | None]] = [(d, None) for d in _board_dirs()]
    profiles = Path.home() / ".hermes" / "profiles"
    try:
        for pdir in sorted(profiles.iterdir()):
            bdir = pdir / "boards"
            if pdir.is_dir() and bdir.is_dir():
                roots.append((bdir, pdir.name))
    except OSError:
        pass
    return roots


def _board_agents(board: dict) -> list[str]:
    """Agents a board is scoped to; [] means every agent."""
    a = board.get("agents")
    if a is None:
        a = board.get("agent")
    if not a:
        return []
    if isinstance(a, str):
        return [a]
    if isinstance(a, list):
        return [str(x) for x in a if x]
    return []


def _visible_to(board: dict, agent: str | None) -> bool:
    agents = _board_agents(board)
    if not agents or "*" in agents or not agent:
        return True
    return agent in agents


def _strip_comments(text: str) -> str:
    """Allow // and /* */ comments in board files (JSON doesn't, humans do)."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"(^|\s)//[^\n]*", r"\1", text)
    return text


def _load_board_file(path: Path) -> dict | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        try:
            data = json.loads(_strip_comments(raw))
        except Exception:
            return None
    if not isinstance(data, dict):
        return None
    bid = str(data.get("id") or path.stem).strip()
    if not BOARD_ID_RE.match(bid):
        return None
    data["id"] = bid
    if not data.get("title"):
        data["title"] = bid.replace("-", " ").replace("_", " ").title()
    data.setdefault("icon", "dashboard")
    data.setdefault("order", 100)
    data.setdefault("sources", {})
    data.setdefault("sections", [])
    data.setdefault("stats", [])
    if "refreshSeconds" in data:
        try:
            data["refreshSeconds"] = max(5, int(data["refreshSeconds"]))
        except Exception:
            data["refreshSeconds"] = 60
    else:
        data["refreshSeconds"] = 60
    return data


def _all_boards() -> dict[str, dict]:
    """id -> board (a board in the home boards/ dir wins over the default-home copy)."""
    found: dict[str, dict] = {}
    with _boards_lock:
        roots = _board_roots()
        for directory, profile in reversed(roots):  # later roots win
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.json")):
                board = _load_board_file(path)
                if board:
                    if profile and not _board_agents(board):
                        board["agents"] = [profile]  # implicit scope from its folder
                    found[board["id"]] = board
    return found


def _summary(board: dict) -> dict:
    return {
        "id": board["id"],
        "title": board.get("title") or board["id"],
        "description": board.get("description") or "",
        "icon": board.get("icon") or "dashboard",
        "order": board.get("order", 100),
        "refreshSeconds": board.get("refreshSeconds", 60),
        "agents": _board_agents(board),
    }


def _expand_env(value):
    if isinstance(value, str):
        return re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}",
            lambda m: os.environ.get(m.group(1), m.group(2) or ""),
            value,
        )
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def _apply_params(cfg, params: dict):
    """Replace {name} placeholders in a source config with request params."""
    if not params:
        return cfg
    if isinstance(cfg, str):
        out = cfg
        for k, v in params.items():
            out = out.replace("{" + k + "}", str(v))
        return out
    if isinstance(cfg, dict):
        return {k: _apply_params(v, params) for k, v in cfg.items()}
    if isinstance(cfg, list):
        return [_apply_params(v, params) for v in cfg]
    return cfg


def _resolve_path(data, path: str | None):
    if path in (None, "", "."):
        return data
    cur = data
    for part in str(path).split("."):
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except Exception:
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
        if cur is None:
            return None
    return cur


def _http(url: str, headers: dict | None = None, method: str = "GET", timeout: float = DEFAULT_TIMEOUT, body: bytes | None = None):
    started = time.time()
    h = {"User-Agent": UA, "Accept": "application/json, text/plain;q=0.9, */*;q=0.8"}
    if headers:
        h.update({str(k): str(v) for k, v in headers.items()})
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(200_000), (time.time() - started) * 1000
    except urllib.error.HTTPError as exc:
        try:
            data = exc.read(20_000)
        except Exception:
            data = b""
        return exc.code, data, (time.time() - started) * 1000


def _probe_one(item: dict) -> dict:
    name = str(item.get("name") or item.get("url") or "probe")
    url = _expand_env(str(item.get("url") or ""))
    if not url:
        return {"name": name, "url": "", "ok": False, "status": 0, "ms": 0, "error": "no url"}
    try:
        timeout = float(item.get("timeout") or DEFAULT_TIMEOUT)
        status, _body, ms = _http(url, _expand_env(item.get("headers") or {}), "GET", timeout)
        return {"name": name, "url": url, "ok": status < 400, "status": status, "ms": int(ms)}
    except Exception as exc:
        return {"name": name, "url": url, "ok": False, "status": 0, "ms": 0, "error": f"{type(exc).__name__}: {exc}"}


def _resolve_source(cfg: dict, params: dict | None = None) -> dict:
    """Resolve one named source -> {ok, ms, data | error}. {name} placeholders take request params."""
    started = time.time()
    if not isinstance(cfg, dict):
        return {"ok": False, "ms": 0, "error": "source config must be an object"}
    cfg = _apply_params(cfg, params or {})
    if cfg.get("enabled") is False:
        return {"ok": False, "ms": 0, "error": "disabled"}
    stype = str(cfg.get("type") or "").lower()
    timeout = float(cfg.get("timeout") or DEFAULT_TIMEOUT)
    try:
        if stype == "probe":
            items = cfg.get("items")
            if isinstance(items, list) and items:
                data = [_probe_one(dict(it)) for it in items if isinstance(it, dict)]
            else:
                data = _probe_one(cfg)
            return {"ok": True, "ms": int((time.time() - started) * 1000), "data": data}

        if stype in ("http_json", "http_text"):
            url = _expand_env(str(cfg.get("url") or ""))
            method = str(cfg.get("method") or "GET").upper()
            body = cfg.get("body")
            payload = None
            if body is not None:
                payload = json.dumps(body).encode() if not isinstance(body, str) else body.encode()
            status, raw, ms = _http(url, _expand_env(cfg.get("headers") or {}), method, timeout, payload)
            text = raw.decode("utf-8", "replace")
            if status >= 400:
                return {"ok": False, "ms": int(ms), "error": f"HTTP {status}: {text[:200]}"}
            if stype == "http_text":
                return {"ok": True, "ms": int(ms), "data": {"text": text[:TEXT_LIMIT], "status": status}}
            return {"ok": True, "ms": int(ms), "data": json.loads(text)}

        if stype == "file":
            pattern = _expand_env(str(cfg.get("glob") or cfg.get("path") or ""))
            if not pattern:
                return {"ok": False, "ms": 0, "error": "no path/glob"}
            pattern = os.path.expanduser(pattern)
            matches = sorted(glob.glob(pattern), key=lambda p: os.path.getmtime(p), reverse=True)
            if not matches:
                return {"ok": False, "ms": 0, "error": f"no file matches {pattern}"}
            path = matches[0]
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            ms = int((time.time() - started) * 1000)
            mode = str(cfg.get("mode") or "").lower()
            if mode == "json" or path.endswith(".json"):
                try:
                    return {"ok": True, "ms": ms, "data": {"path": path, "text": text[:TEXT_LIMIT], "json": json.loads(text)}}
                except Exception:
                    pass
            return {"ok": True, "ms": ms, "data": {"path": path, "text": text[:TEXT_LIMIT]}}

        if stype == "command":
            command = _expand_env(str(cfg.get("command") or ""))
            if not command:
                return {"ok": False, "ms": 0, "error": "no command"}
            proc = subprocess.run(
                command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=os.path.expanduser(str(_expand_env(cfg.get("cwd") or ""))) or None,
            )
            ms = int((time.time() - started) * 1000)
            if cfg.get("json"):
                raw_out = (proc.stdout or "").strip()
                if proc.returncode != 0:
                    err = ((proc.stderr or raw_out or "")[:200]).strip()
                    return {"ok": False, "ms": ms, "error": f"exit {proc.returncode}: {err}"}
                try:
                    parsed = json.loads(raw_out)
                except Exception:
                    return {"ok": False, "ms": ms, "error": f"command output is not JSON: {raw_out[:120]}"}
                return {"ok": True, "ms": ms, "data": parsed}
            out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
            result = {"ok": proc.returncode == 0, "ms": ms, "data": {"text": out[:TEXT_LIMIT], "exit": proc.returncode}}
            if proc.returncode != 0:
                result["error"] = f"exit {proc.returncode}: {out.strip()[:200]}"
                result["data"] = {"text": out[:TEXT_LIMIT], "exit": proc.returncode}
            return result

        return {"ok": False, "ms": 0, "error": f"unknown source type: {stype or '?'}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "ms": int((time.time() - started) * 1000), "error": f"timed out after {timeout}s"}
    except Exception as exc:
        return {"ok": False, "ms": int((time.time() - started) * 1000), "error": f"{type(exc).__name__}: {exc}"}


@router.get("/boards")
async def boards(agent: str | None = None):
    allb = _all_boards()
    visible = [b for b in allb.values() if _visible_to(b, agent)]
    items = sorted((_summary(b) for b in visible), key=lambda b: (b.get("order", 100), b.get("title", "")))
    return {"ok": True, "boards": items, "agent": agent or None, "dirs": [str(d) for d in _board_dirs()]}


@router.get("/run")
async def run(board: str, force: int = 0, agent: str | None = None):
    allb = _all_boards()
    b = allb.get(board)
    if not b:
        return {"ok": False, "error": f"board '{board}' not found", "boards": [_summary(x) for x in allb.values()]}
    if not _visible_to(b, agent):
        return {"ok": False, "error": f"board '{board}' is scoped to other agents ({', '.join(_board_agents(b))})", "scoped": True}
    ttl = float(b.get("refreshSeconds") or DEFAULT_TTL)
    now = time.time()
    sources: dict[str, dict] = {}
    cfg_sources = b.get("sources") or {}
    pending: list[tuple[str, dict]] = []
    with _cache_lock:
        for name, cfg in cfg_sources.items():
            if isinstance(cfg, dict) and (cfg.get("onDemand") or cfg.get("on_demand")):
                continue  # detail sources are resolved by /source with request params
            key = f"{board}/{name}"
            cached = _cache.get(key)
            if not force and cached and now - cached[0] < ttl:
                sources[name] = cached[1]
            else:
                pending.append((name, cfg))
    if pending:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
            futs = {pool.submit(_resolve_source, cfg): name for name, cfg in pending}
            for fut in concurrent.futures.as_completed(futs):
                name = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:
                    res = {"ok": False, "ms": 0, "error": f"{type(exc).__name__}: {exc}"}
                sources[name] = res
                with _cache_lock:
                    _cache[f"{board}/{name}"] = (time.time(), res)
    return {
        "ok": True,
        "board": b,
        "sources": sources,
        "generatedAt": time.time(),
        "cacheTtlSeconds": int(ttl),
    }


@router.get("/source")
async def source(request: Request, board: str, name: str, force: int = 0, agent: str | None = None):
    """Resolve ONE named source on demand; extra query params fill {placeholders}.
    Used for detail views: /source?board=portavia-ops&name=message&uid=24."""
    allb = _all_boards()
    b = allb.get(board)
    if not b:
        return {"ok": False, "error": f"board '{board}' not found"}
    if not _visible_to(b, agent):
        return {"ok": False, "error": f"board '{board}' is scoped to other agents ({', '.join(_board_agents(b))})", "scoped": True}
    cfg = (b.get("sources") or {}).get(name)
    if not isinstance(cfg, dict):
        return {"ok": False, "error": f"source '{name}' not found in board '{board}'"}
    params = {k: v for k, v in dict(request.query_params).items() if k not in ("board", "name", "force", "agent")}
    key = f"{board}/{name}?" + ",".join(f"{k}={v}" for k, v in sorted(params.items())) if params else f"{board}/{name}"
    now = time.time()
    ttl = float(b.get("refreshSeconds") or DEFAULT_TTL)
    if not force:
        with _cache_lock:
            cached = _cache.get(key)
        if cached and now - cached[0] < ttl:
            res = dict(cached[1])
            res["cached"] = True
            return res
    res = await asyncio_to_thread_resolve(cfg, params)
    with _cache_lock:
        _cache[key] = (time.time(), res)
    res = dict(res)
    res["cached"] = False
    res["name"] = name
    return res


async def asyncio_to_thread_resolve(cfg: dict, params: dict) -> dict:
    import asyncio
    return await asyncio.to_thread(_resolve_source, cfg, params)


@router.post("/refresh")
async def refresh():
    with _cache_lock:
        _cache.clear()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Board CRUD — the in-app editor on the Boards screen
# ---------------------------------------------------------------------------

def _primary_boards_dir() -> Path:
    return _hermes_home() / "boards"


def _board_file(board_id: str) -> Path | None:
    for d, _profile in _board_roots():
        p = d / f"{board_id}.json"
        if p.exists():
            return p
    return None


def _drop_board_cache(board_id: str) -> None:
    with _cache_lock:
        for k in [k for k in _cache if k == board_id or k.startswith(board_id + "/")]:
            _cache.pop(k, None)


def _validate_board(data: dict) -> list[str]:
    warnings: list[str] = []
    ok_sources = {"probe", "http_json", "http_text", "file", "command"}
    ok_sections = {"probes", "list", "cards", "feed", "table", "markdown", "links", "chart"}
    sources = data.get("sources") or {}
    if not isinstance(sources, dict):
        warnings.append("sources must be an object")
        sources = {}
    for name, cfg in sources.items():
        t = str((cfg or {}).get("type") or "").lower() if isinstance(cfg, dict) else ""
        if t not in ok_sources:
            warnings.append(f"source '{name}': unknown type '{t or '?'}'")
    for i, sec in enumerate(data.get("sections") or []):
        if not isinstance(sec, dict):
            warnings.append(f"section {i + 1}: must be an object")
            continue
        t = str(sec.get("type") or "markdown").lower()
        if t not in ok_sections:
            warnings.append(f"section {i + 1} ('{sec.get('title') or ''}'): unknown type '{t}'")
        src = sec.get("source")
        if src and src not in sources:
            warnings.append(f"section {i + 1}: source '{src}' is not defined")
        if t == "table" and not sec.get("columns"):
            warnings.append(f"section {i + 1}: a table needs columns")
        detail = (sec.get("item") or {}).get("detail") if isinstance(sec.get("item"), dict) else None
        if isinstance(detail, dict):
            reserved = {"board", "name", "force", "agent"}
            names = []
            if isinstance(detail.get("params"), dict):
                names = list(detail["params"].keys())
            elif detail.get("param"):
                names = [str(detail["param"])]
            bad = [n for n in names if n in reserved]
            if bad:
                warnings.append(f"section {i + 1} ('{sec.get('title') or ''}'): detail param {', '.join(bad)} is reserved by the /source route and will be dropped (use another name, e.g. key)")
    for i, st in enumerate(data.get("stats") or []):
        src = st.get("source") if isinstance(st, dict) else None
        if src and src not in sources:
            warnings.append(f"stat {i + 1}: source '{src}' is not defined")
    return warnings


@router.get("/board")
async def get_board(id: str):
    """Raw JSON text of one board file (for the editor)."""
    if not BOARD_ID_RE.match(id or ""):
        return {"ok": False, "error": "invalid board id"}
    path = _board_file(id)
    if not path:
        return {"ok": False, "error": f"board '{id}' not found"}
    try:
        return {"ok": True, "id": id, "path": str(path), "text": path.read_text(encoding="utf-8")}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/board")
async def save_board(request: Request):
    """Create or update a board: body {id, text}. Validates and writes the JSON file."""
    try:
        body = await request.json()
    except Exception:
        return {"ok": False, "error": "invalid request body"}
    board_id = str(body.get("id") or "").strip()
    text = body.get("text")
    if not BOARD_ID_RE.match(board_id):
        return {"ok": False, "error": "board id must start with a letter/digit and use only letters, digits, dot, dash or underscore"}
    if not isinstance(text, str):
        return {"ok": False, "error": "text (the board JSON) is required"}
    try:
        data = json.loads(text)
    except Exception:
        try:
            data = json.loads(_strip_comments(text))
        except Exception as exc:
            return {"ok": False, "error": f"invalid JSON: {exc}"}
    if not isinstance(data, dict):
        return {"ok": False, "error": "the board must be a JSON object"}
    declared = str(data.get("id") or "").strip()
    existing = _board_file(board_id)
    if declared and declared != board_id:
        return {"ok": False, "error": f"the JSON says id '{declared}' but the board id is '{board_id}' — make them match"}
    data["id"] = board_id
    target = existing or (_primary_boards_dir() / f"{board_id}.json")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        normalized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        tmp = target.with_name(target.name + f".tmp.{os.getpid()}")
        tmp.write_text(normalized, encoding="utf-8")
        os.replace(tmp, target)
    except Exception as exc:
        return {"ok": False, "error": f"could not write {target}: {exc}"}
    _drop_board_cache(board_id)
    return {"ok": True, "id": board_id, "path": str(target), "created": existing is None, "warnings": _validate_board(data)}


@router.delete("/board")
async def delete_board(id: str):
    """Delete one board file."""
    if not BOARD_ID_RE.match(id or ""):
        return {"ok": False, "error": "invalid board id"}
    path = _board_file(id)
    if not path:
        return {"ok": False, "error": f"board '{id}' not found"}
    try:
        path.unlink()
    except Exception as exc:
        return {"ok": False, "error": f"could not delete {path}: {exc}"}
    _drop_board_cache(id)
    return {"ok": True, "id": id}
