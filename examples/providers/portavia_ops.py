"""Portavia Ops provider — prints the Ops board data as JSON (stdlib only).

Usage:
  python3 portavia_ops.py overview      combined snapshot (mail, gitea, escalations, report)
  python3 portavia_ops.py message <uid> one support-inbox message (text, links, attachments)

A board's `command` source runs this with `"json": true`: see boards/portavia-ops.json.
Reads per-instance config the same way the old portavia-ops plugin did (Portavia
profile .env / env vars / tea config / workspace), degrading to empty values with
an error string when a source is missing on this host.
"""

from __future__ import annotations

import email
import glob
import hashlib
import imaplib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
CACHE_TTL = 60.0
TIMEOUT = 12

PROBES = [
    ("Site", "https://portavia.app"),
    ("App", "https://my.portavia.app"),
]


def _hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    return Path(env) if env else Path.home() / ".hermes"


def _settings() -> dict:
    """Optional overrides: config.yaml -> portavia_ops: {...}. Never required."""
    for path in (_hermes_home() / "config.yaml", _hermes_home() / "profiles" / "portavia" / "config.yaml"):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            import yaml  # present inside Hermes
            cfg = yaml.safe_load(text) or {}
        except Exception:
            cfg = {}
        entry = cfg.get("portavia_ops") if isinstance(cfg, dict) else None
        if isinstance(entry, dict):
            return entry
    return {}


def _env_override(name: str, settings_key: str):
    val = os.environ.get(name)
    if val:
        return val
    return _settings().get(settings_key)


def _workspace() -> Path | None:
    """The Portavia agent workspace on this instance, if any."""
    cands = []
    ws = _env_override("PORTAVIA_OPS_WORKSPACE", "workspace")
    if ws:
        cands.append(Path(os.path.expanduser(str(ws))))
    cands += [_hermes_home() / "workspace", _hermes_home() / "profiles" / "portavia" / "workspace"]
    for cand in cands:
        if (cand / "escalations.md").exists() or (cand / "reports").is_dir():
            return cand
    return None


def _env_file_value(path: Path, key: str) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _mail_settings() -> dict:
    """user / host / password for the support mailbox (password may be empty = not configured)."""
    user = _env_override("PORTAVIA_OPS_MAIL_USER", "mail_user") or "support@portavia.app"
    host = _env_override("PORTAVIA_OPS_IMAP_HOST", "imap_host") or "imap.purelymail.com"
    password = _env_override("PORTAVIA_OPS_MAIL_PASSWORD", "mail_password") or ""
    if not password:
        # Profile .env: the Portavia profile's own .env, or the nested profile under the default home.
        env_candidates = [_hermes_home() / "profiles" / "portavia" / ".env"]
        if _hermes_home().name == "portavia":
            env_candidates.append(_hermes_home() / ".env")
        for env_path in env_candidates:
            val = _env_file_value(env_path, "EMAIL_PASSWORD")
            if val:
                password = val
                break
    if not password:
        cmds = []
        cfg_cmd = _env_override("PORTAVIA_OPS_PASSWORD_CMD", "password_cmd")
        if cfg_cmd:
            cmds.append(str(cfg_cmd))
        cmds += [
            str(_hermes_home() / ".." / ".local" / "bin" / "portavia-mail-password"),
            str(Path.home() / ".local" / "bin" / "portavia-mail-password"),
        ]
        which = shutil.which("portavia-mail-password")
        if which:
            cmds.append(which)
        for cmd in cmds:
            cand = Path(os.path.expanduser(cmd))
            if not cand.exists() or not os.access(cand, os.X_OK):
                continue
            try:
                out = subprocess.run([str(cand)], capture_output=True, text=True, timeout=15).stdout.strip()
                if out:
                    password = out
                    break
            except Exception:
                continue
    return {"user": user, "host": host, "password": password}


def _tea_config_path() -> Path:
    val = _env_override("PORTAVIA_OPS_TEA_CONFIG", "tea_config")
    if val:
        return Path(os.path.expanduser(str(val)))
    return Path.home() / ".config" / "tea" / "config.yml"


def _gitea_repo() -> str:
    return _env_override("PORTAVIA_OPS_GITEA_REPO", "gitea_repo") or "portavia/portavia-app"

_cache_lock = threading.Lock()
_cache: dict = {"at": 0.0, "data": None}


def _http(url: str, headers: dict | None = None, method: str = "GET") -> tuple[int, bytes, float]:
    started = time.time()
    h = {"User-Agent": UA, "Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(200_000), (time.time() - started) * 1000
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(20_000)
        except Exception:
            body = b""
        return exc.code, body, (time.time() - started) * 1000


def _probe(name: str, url: str) -> dict:
    try:
        status, _body, ms = _http(url)
        return {"name": name, "url": url, "ok": status < 400, "status": status, "ms": int(ms)}
    except Exception as exc:
        return {"name": name, "url": url, "ok": False, "status": 0, "ms": 0, "error": f"{type(exc).__name__}: {exc}"}


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _is_system_mail(frm: str, subj: str) -> bool:
    lf = (frm or "").lower()
    return (
        "no-reply@portavia.app" in lf
        or "support@portavia.app" in lf
        or "mailer-daemon" in lf
        or (subj or "").lower().startswith("delivery probe")
    )


def _msg_header(m, num) -> dict | None:
    try:
        typ, msg = m.fetch(num, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
    except Exception:
        return None
    if not msg:
        return None
    meta, raw = "", ""
    for item in msg:
        if isinstance(item, tuple) and len(item) > 1:
            if isinstance(item[0], (bytes, bytearray)):
                meta += item[0].decode("utf-8", "replace")
            if isinstance(item[1], (bytes, bytearray)):
                raw += item[1].decode("utf-8", "replace")
        elif isinstance(item, (bytes, bytearray)):
            meta += item.decode("utf-8", "replace")
    if not raw:
        return None
    parsed = email.message_from_string(raw)
    frm = _decode(parsed.get("From"))
    subj = _decode(parsed.get("Subject"))
    try:
        dt = parsedate_to_datetime(parsed.get("Date"))
        iso = dt.astimezone(timezone.utc).isoformat()
    except Exception:
        iso = ""
    try:
        uid_val = int(num)
    except Exception:
        uid_val = str(num)
    return {
        "uid": uid_val,
        "from": frm,
        "subject": subj,
        "date": iso,
        "system": _is_system_mail(frm, subj),
        "unseen": "\\Seen" not in meta,
    }


def _mail() -> dict:
    out: dict = {"ok": False, "inbox": None, "unseen": None, "recent": [], "unseenMsgs": [], "signIns7d": None, "audience24h": None}
    try:
        ms = _mail_settings()
        if not ms["password"]:
            out["error"] = "Support mailbox is not configured on this instance"
            return out
        m = imaplib.IMAP4_SSL(ms["host"], 993, timeout=20)
        m.login(ms["user"], ms["password"])
        m.select("INBOX", readonly=True)
        typ, all_ids = m.search(None, "ALL")
        ids = (all_ids[0].split() if all_ids and all_ids[0] else [])
        out["inbox"] = len(ids)
        typ, unseen = m.search(None, "UNSEEN")
        out["unseen"] = len(unseen[0].split()) if unseen and unseen[0] else 0
        since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%d-%b-%Y")
        typ, signins = m.search(None, 'SUBJECT', '"New sign-in to Portavia"', "SINCE", since)
        out["signIns7d"] = len(signins[0].split()) if signins and signins[0] else 0
        recent = []
        for num in reversed(ids[-9:]):
            h = _msg_header(m, num)
            if h:
                recent.append(h)
        out["recent"] = recent
        un_ids = unseen[0].split() if unseen and unseen[0] else []
        un_msgs = []
        for num in un_ids[:20]:
            h = _msg_header(m, num)
            if h:
                h["unseen"] = True
                un_msgs.append(h)
        out["unseenMsgs"] = un_msgs
        # audience mail in the last 24 h: SEARCH SINCE yesterday, exclude system senders by header scan
        yday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%d-%b-%Y")
        typ, day_ids = m.search(None, "SINCE", yday)
        audience = 0
        for num in (day_ids[0].split() if day_ids and day_ids[0] else []):
            typ, msg = m.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM)])")
            if not msg or not msg[0]:
                continue
            raw = msg[0][1].decode("utf-8", "replace") if isinstance(msg[0][1], bytes) else str(msg[0][1])
            frm = _decode(email.message_from_string(raw).get("From")).lower()
            if "portavia.app" not in frm and "mailer-daemon" not in frm:
                audience += 1
        out["audience24h"] = audience
        m.logout()
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _gitea() -> dict:
    repo = _gitea_repo()
    out: dict = {"ok": False, "repo": repo, "url": f"https://gitea.gaialab.space/{repo}/issues", "open": [], "error": None}
    try:
        tea_path = _tea_config_path()
        if not tea_path.exists():
            out["error"] = "Gitea is not configured on this instance"
            return out
        text = tea_path.read_text(encoding="utf-8")
        m = re.search(r"name:\s*gaialab\s*\n\s+url:\s*(\S+)\s*\n\s+token:\s*(\S+)", text)
        if not m:
            raise RuntimeError("no gaialab login in tea config")
        base, token = m.group(1).rstrip("/"), m.group(2)
        status, body, _ms = _http(
            f"{base}/api/v1/repos/{repo}/issues?state=open&type=issues&limit=50",
            headers={"Authorization": f"token {token}"},
        )
        payload = json.loads(body.decode("utf-8", "replace") or "{}")
        if status != 200:
            out["error"] = payload.get("message") or f"Gitea HTTP {status}"
            return out
        issues = []
        now = datetime.now(timezone.utc)
        for it in payload if isinstance(payload, list) else []:
            created = it.get("created_at") or ""
            try:
                age = (now - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
            except Exception:
                age = None
            issues.append(
                {
                    "number": it.get("number"),
                    "title": it.get("title") or "",
                    "labels": [l.get("name") for l in (it.get("labels") or [])],
                    "ageDays": age,
                    "comments": it.get("comments") or 0,
                    "updatedAt": it.get("updated_at") or "",
                    "url": it.get("html_url") or out["url"],
                }
            )
        out["open"] = issues
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _escalations() -> dict:
    out: dict = {"ok": False, "open": [], "total": 0, "answered": 0, "error": None}
    ws = _workspace()
    if ws is None or not (ws / "escalations.md").exists():
        out["error"] = "Portavia workspace not found on this instance"
        return out
    try:
        text = (ws / "escalations.md").read_text(encoding="utf-8")
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip().startswith("**Needs you:**")]
        out["total"] = len(blocks)
        for b in blocks:
            flat = re.sub(r"\s+", " ", b)
            status_m = re.search(r"Status:\s*(.+?)(?:\.\s|$)", flat)
            status = (status_m.group(1).strip() if status_m else "").rstrip(".")
            body = flat[len("**Needs you:**"):].strip()
            # title = first segment before an em dash separator
            title = re.split(r"\s[—–]\s", body, maxsplit=1)[0].strip()
            if status.lower().startswith("open"):
                out["open"].append({"title": title[:140], "status": status[:120], "detail": body[:400]})
            else:
                out["answered"] += 1
        out["ok"] = True
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


REPORT_HEADINGS = [
    "NUMBERS",
    "WHAT PEOPLE ARE THINKING",
    "QUESTIONS AND OBJECTIONS",
    "FEATURE REQUESTS",
    "OPINION",
    "NEEDS FRED",
]


def _section(text: str, title: str) -> str:
    """Body of a numbered report section (matched by its heading title) up to the next report heading."""
    heads = "|".join(re.escape(h) for h in REPORT_HEADINGS)
    m = re.search(
        rf"^\d+\.\s+{re.escape(title)}[^\n]*\n(.*?)(?=^\d+\.\s+(?:{heads})|\Z)",
        text,
        flags=re.M | re.S,
    )
    return m.group(1).strip() if m else ""


def _bullets(body: str) -> list[str]:
    return [re.sub(r"^[-*]\s*", "", ln).strip() for ln in body.splitlines() if re.match(r"^\s*[-*]\s+", ln)]


def _report() -> dict:
    out: dict = {"ok": False, "error": None}
    try:
        ws = _workspace()
        if ws is None:
            out["error"] = "Portavia workspace not found on this instance"
            return out
        files = sorted(glob.glob(str(ws / "reports" / "*.md")))
        if not files:
            raise RuntimeError("no weekly reports found")
        path = files[-1]
        text = Path(path).read_text(encoding="utf-8")
        title = ""
        m = re.search(r"^#\s+(.+)$", text, flags=re.M)
        if m:
            title = m.group(1).strip()
        numbers = _section(text, "NUMBERS") or text[:2000]

        def grab(pattern: str) -> int | None:
            mm = re.search(pattern, numbers)
            return int(mm.group(1)) if mm else None

        metrics = {
            "followers": grab(r"Followers:\s*(\d+)"),
            "followersDelta": None,
            "views": grab(r"Views\s+(\d+)"),
            "viewers": grab(r"viewers\s+(\d+)"),
            "interactions": grab(r"Interactions\s+(\d+)"),
            "posts": grab(r"Posts published:\s*(\d+)"),
            "dms": grab(r"DMs\s+(\d+)"),
            "comments": grab(r"Comments\s+(\d+)"),
            "audienceEmails": grab(r"E-mail:\s*(\d+)\s+audience"),
            "inbox": grab(r"INBOX\s+(\d+)"),
        }
        dm = re.search(r"Followers:\s*\d+\s*\(\+(\d+)\)", numbers)
        if dm:
            metrics["followersDelta"] = int(dm.group(1))
        sched = None
        for line in numbers.splitlines():
            if line.strip().lower().startswith("scheduled"):
                sched = line.strip()
                break
        out.update(
            {
                "ok": True,
                "file": os.path.basename(path),
                "path": path,
                "mtime": int(os.path.getmtime(path)),
                "title": title,
                "metrics": metrics,
                "needsFred": _bullets(_section(text, "NEEDS FRED")),
                "opinion": _bullets(_section(text, "OPINION")),
                "thinking": _bullets(_section(text, "WHAT PEOPLE ARE THINKING")),
                "scheduled": sched,
                "objections": _bullets(_section(text, "QUESTIONS AND OBJECTIONS")),
            }
        )
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _build_ops() -> dict:
    started = time.time()
    probes = [_probe(name, url) for name, url in PROBES]
    mail = _mail()
    gitea = _gitea()
    escal = _escalations()
    report = _report()

    metrics = report.get("metrics") or {}
    needs_fred = len(escal.get("open") or []) + len(report.get("needsFred") or [])
    totals = {
        "probesUp": sum(1 for p in probes if p["ok"]),
        "probesTotal": len(probes),
        "inbox": mail.get("inbox"),
        "unseen": mail.get("unseen"),
        "signIns7d": mail.get("signIns7d"),
        "openIssues": len(gitea.get("open") or []) if gitea.get("ok") else None,
        "needsFred": needs_fred,
        "followers": metrics.get("followers"),
        "views": metrics.get("views"),
    }
    return {
        "ok": True,
        "generatedAt": time.time(),
        "latencyMs": int((time.time() - started) * 1000),
        "cacheTtlSeconds": int(CACHE_TTL),
        "probes": probes,
        "mail": mail,
        "gitea": gitea,
        "escalations": escal,
        "report": report,
        "totals": totals,
    }



class _HtmlText(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "hr", "table", "section", "article"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
            return
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href.startswith("http") and href not in self.links:
                self.links.append(href)
        if tag == "img":
            alt = (dict(attrs).get("alt") or "").strip()
            if alt:
                self.parts.append(f"[{alt}]")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
            return
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t]+\n", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def _html_to_text(html: str) -> tuple[str, list[str]]:
    parser = _HtmlText()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        pass
    return parser.text(), parser.links


def _part_charset(part) -> str:
    try:
        return part.get_content_charset() or "utf-8"
    except Exception:
        return "utf-8"


def _extract_bodies(msg) -> tuple[str, list[str], list[dict]]:
    """Return (text, links, attachments) from a parsed email message."""
    plain: list[str] = []
    html: list[str] = []
    attachments: list[dict] = []
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart() and hasattr(part, "is_multipart") and part.is_multipart():
            continue
        ctype = part.get_content_type()
        filename = part.get_filename()
        disp = (part.get_content_disposition() or "").lower()
        try:
            payload = part.get_payload(decode=True) or b""
        except Exception:
            payload = b""
        if filename or disp == "attachment":
            attachments.append(
                {
                    "filename": _decode(filename) or "(unnamed)",
                    "size": len(payload),
                    "contentType": ctype,
                }
            )
            continue
        if ctype == "text/plain":
            plain.append(payload.decode(_part_charset(part), "replace"))
        elif ctype == "text/html":
            html.append(payload.decode(_part_charset(part), "replace"))
    links: list[str] = []
    if plain and "\n".join(plain).strip():
        text = "\n\n".join(t.strip() for t in plain if t.strip())
    else:
        combined = "\n".join(html)
        text, links = _html_to_text(combined)
    for url in re.findall(r"https?://[^\s<>\"')]+", text):
        if url not in links:
            links.append(url)
    return text, links[:40], attachments


def _read_message(seq: int) -> dict:
    ms = _mail_settings()
    if not ms["password"]:
        raise RuntimeError("Support mailbox is not configured on this instance")
    m = imaplib.IMAP4_SSL(ms["host"], 993, timeout=20)
    try:
        m.login(ms["user"], ms["password"])
        m.select("INBOX", readonly=True)
        typ, data = m.fetch(str(seq), "(BODY.PEEK[])")
        raw = None
        for item in data or []:
            if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], (bytes, bytearray)):
                raw = bytes(item[1])
                break
        if raw is None:
            raise RuntimeError(f"message {seq} not found")
        msg = email.message_from_bytes(raw)
        subject = _decode(msg.get("Subject"))
        frm = _decode(msg.get("From"))
        to = _decode(msg.get("To"))
        try:
            date = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).isoformat()
        except Exception:
            date = ""
        text, links, attachments = _extract_bodies(msg)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        truncated = len(text) > 20000
        return {
            "ok": True,
            "uid": seq,
            "subject": subject,
            "from": frm,
            "to": to,
            "date": date,
            "text": text[:20000],
            "truncated": truncated,
            "links": links,
            "attachments": attachments,
        }
    finally:
        try:
            m.logout()
        except Exception:
            pass



def _ago(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        return "?"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    sec = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds())
    if sec < 60:
        return f"{int(sec)}s"
    if sec < 3600:
        return f"{int(sec // 60)}m"
    if sec < 48 * 3600:
        return f"{int(sec // 3600)}h"
    return f"{int(sec // 86400)}d"


def _short_text(text: str, limit: int) -> str:
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "\u2026"


def _idle_days(iso: str):
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - dt).days)


def _feed_item(key, title, detail="", tone="muted", tag="", metric="", unit="", facts=(), body="", links=(), actions=(), done=True):
    return {
        "key": hashlib.sha1(str(key).encode("utf-8")).hexdigest()[:16],
        "title": title,
        "detail": detail,
        "tone": tone,
        "tag": tag,
        "metric": metric,
        "unit": unit,
        "dismissable": done,
        "facts": [[k, str(v)] for k, v in facts if v not in (None, "")],
        "body": body,
        "links": [{"label": l, "url": u} for l, u in links if u],
        "actions": [{"label": l, "prompt": p} for l, p in actions],
    }


def _overview_cli() -> dict:
    mail = _mail()
    gitea = _gitea()
    escal = _escalations()
    report = _report()
    probes = [_probe(name, url) for name, url in PROBES]
    metrics = (report.get("metrics") or {}) if report.get("ok") else {}
    recent = (mail.get("recent") or []) if mail.get("ok") else []
    all_mail = {}
    for m in recent:
        all_mail[m.get("uid")] = m
    for m in ((mail.get("unseenMsgs") or []) if mail.get("ok") else []):
        all_mail.setdefault(m.get("uid"), m)
    all_msgs = list(all_mail.values())
    issues = (gitea.get("open") or []) if gitea.get("ok") else []
    escal_open = (escal.get("open") or []) if escal.get("ok") else []
    report_needs = [t for t in (report.get("needsFred") or []) if not re.search(r"\b(resolved|closed|done)\b", t, flags=re.I)] if report.get("ok") else []
    for it in issues:
        it["idleDays"] = _idle_days(it.get("updatedAt"))
    stale_issues = sorted([it for it in issues if (it.get("idleDays") or 0) >= 7], key=lambda it: -(it.get("idleDays") or 0))
    max_age = max([it.get("ageDays") or 0 for it in issues], default=0)
    down = [p for p in probes if not p.get("ok")]
    unseen_audience = [m for m in all_msgs if m.get("unseen") and not m.get("system")]
    recent_unread_audience = [m for m in unseen_audience if (_idle_days(m.get("date")) or 99) <= 14]

    # ---- Today: what needs a person ----------------------------------------
    today_items = []
    for e in escal_open:
        today_items.append(_feed_item(
            f"esc|{e.get('title')}", e.get("title") or "", f"escalation \u00b7 {e.get('status') or ''}", "warn", "Escalation",
            facts=[("Status", e.get("status") or "")], body=e.get("detail") or "",
            actions=[
                ("What do I do?", f"Portavia escalation: {e.get('title')}. {e.get('status') or ''}. Tell me what I need to do and prepare what you can (do not send anything)."),
                ("Draft the answer", f"Draft a reply for this Portavia escalation for my approval: {e.get('title')} \u2014 {e.get('detail') or ''}"),
            ]))
    for t in report_needs:
        today_items.append(_feed_item(
            f"rep|{t}", _short_text(t, 120), f"weekly report \u00b7 {report.get('file') or ''}", "warn", "Weekly ask", body=t,
            actions=[
                ("What do I need to do?", f"In the latest Portavia weekly report ({report.get('file')}), this needs Fred: {t}. Tell me exactly what to do and prepare what you can."),
                ("Draft it", f"Draft what Fred should send or decide for this weekly-report ask: {t}"),
            ]))
    for m in recent_unread_audience:
        today_items.append(_feed_item(
            f"mail|{m.get('uid')}", m.get("subject") or "(no subject)", f"{m.get('from') or ''} \u00b7 {_ago(m.get('date'))} ago", "warn", "Mail",
            facts=[("From", m.get("from") or ""), ("Received", _ago(m.get("date")) + " ago")],
            body="Press the button to have Hermes read the message and draft a reply for your approval.",
            actions=[("Read & draft reply", f"Read the Portavia support inbox message uid {m.get('uid')} from {m.get('from')} (subject: {m.get('subject')}) and draft a reply for my approval. Do not send it.")]))
    for it in stale_issues[:5]:
        today_items.append(_feed_item(
            f"issue|{it.get('number')}", f"#{it.get('number')} {_short_text(it.get('title') or '', 110)}",
            f"quiet {it.get('idleDays')}d \u00b7 opened {it.get('ageDays')}d \u00b7 {it.get('comments') or 0} comments",
            "warn" if (it.get("idleDays") or 0) >= 14 else "muted", "Issue",
            links=[("Open on Gitea", it.get("url") or "")],
            actions=[("Triage it", f"Look at Gitea issue #{it.get('number')} in {gitea.get('repo')} ({it.get('url')}). It has been quiet for {it.get('idleDays')} days. Tell me what it needs and draft a comment or next step (do not post).")]))

    # ---- Support: the inbox, audience mail first ---------------------------
    def _mail_row(m):
        badge = "unseen" if m.get("unseen") else ("system" if m.get("system") else "read")
        return {
            "title": m.get("subject") or "(no subject)",
            "subtitle": " \u00b7 ".join(x for x in [m.get("from") or "", _ago(m.get("date")) + " ago"] if x),
            "badge": badge,
            "uid": m.get("uid"),
            "date": m.get("date") or "",
            "unseen": bool(m.get("unseen")),
            "system": bool(m.get("system")),
        }
    msg_sorted = sorted(all_msgs, key=lambda m: str(m.get("date") or ""), reverse=True)
    audience_rows = [_mail_row(m) for m in msg_sorted if not m.get("system")]
    recent_sorted = sorted(recent, key=lambda m: str(m.get("date") or ""), reverse=True)
    system_rows = [_mail_row(m) for m in recent_sorted if m.get("system")]

    # ---- Product: open issues, stalest first -------------------------------
    prod_sorted = sorted(issues, key=lambda it: (-(it.get("idleDays") or 0), -(it.get("ageDays") or 0)))
    product_rows = []
    for it in prod_sorted:
        bits = []
        if it.get("idleDays") is not None:
            bits.append(f"quiet {it['idleDays']}d")
        if it.get("ageDays") is not None:
            bits.append(f"opened {it['ageDays']}d ago")
        if it.get("comments"):
            bits.append(f"{it['comments']} comments")
        if it.get("labels"):
            bits.append(", ".join(it["labels"]))
        product_rows.append({
            "title": f"#{it.get('number')} {it.get('title') or ''}".strip(),
            "subtitle": " \u00b7 ".join(bits),
            "badge": "stale" if (it.get("idleDays") or 0) >= 7 else "",
            "url": it.get("url") or "",
        })
    label_counts = {}
    for it in issues:
        labels = [str(l) for l in (it.get("labels") or []) if l] or ["unlabeled"]
        for lb in labels:
            label_counts[lb] = label_counts.get(lb, 0) + 1
    issue_labels = [{"label": k, "value": v} for k, v in sorted(label_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]]

    # ---- Weekly: report bullets as clickable cards -------------------------
    thinking_items = [
        _feed_item(f"think|{t}", _short_text(t, 110), "what people are thinking", "muted", "Audience", body=t,
                   actions=[("Tell me more", f"From the Portavia weekly report (What people are thinking): {t}. Explain what this means for Portavia and what to do about it.")])
        for t in (report.get("thinking") or [])
    ]
    objection_items = [
        _feed_item(f"obj|{t}", _short_text(t, 110), "question or objection", "warn", "Objection", body=t,
                   actions=[("How do I answer?", f"From the Portavia weekly report (Questions and objections): {t}. Draft an answer for Portavia.")])
        for t in (report.get("objections") or [])
    ]
    opinion_items = [
        _feed_item(f"op|{t}", _short_text(t, 110), "weekly recommendation", "muted", "Opinion", body=t,
                   actions=[("Plan this", f"From the Portavia weekly report (Opinion): {t}. Tell me what this means for this week and draft concrete steps.")])
        for t in (report.get("opinion") or [])
    ]

    report_lines = []
    if report.get("ok"):
        report_lines.append(f"## {report.get('title') or report.get('file') or 'Weekly report'}")
        if metrics:
            bits = []
            for key, label in (
                ("followers", "Followers"), ("views", "Views"), ("viewers", "Viewers"),
                ("interactions", "Interactions"), ("posts", "Posts"), ("dms", "DMs"),
                ("comments", "Comments"), ("audienceEmails", "Audience mail"),
            ):
                if metrics.get(key) is not None:
                    val = metrics[key]
                    if key == "followers" and metrics.get("followersDelta"):
                        val = f"{val} (+{metrics['followersDelta']})"
                    bits.append(f"**{label}** {val}")
            report_lines.append(" \u00b7 ".join(bits))
        if report.get("scheduled"):
            report_lines.append("")
            report_lines.append("### Scheduled")
            report_lines.append(re.sub(r"^Scheduled[^:]*:\s*", "", report["scheduled"], flags=re.I))
        if report.get("file"):
            report_lines.append("")
            report_lines.append(f"*Report file: `{report['file']}`*")
    else:
        report_lines.append(report.get("error") or "No weekly report available on this instance.")

    # ---- Health signals (ok / watch / act) ---------------------------------
    signals = []
    if escal_open:
        need_status = "act"
    elif report_needs:
        need_status = "watch"
    else:
        need_status = "ok"
    signals.append({
        "title": "Needs you",
        "subtitle": (f"{len(escal_open)} open escalations \u00b7 {len(report_needs)} asks from the weekly report"
                     if (escal_open or report_needs) else "nothing waiting on you"),
        "badge": need_status, "tab": "today",
    })
    if mail.get("ok"):
        signals.append({
            "title": "Support inbox",
            "subtitle": f"{len(recent_unread_audience)} audience mail unread (14d) \u00b7 {mail.get('inbox')} in inbox \u00b7 {mail.get('audience24h')} in 24h \u00b7 {mail.get('signIns7d')} sign-ins 7d",
            "badge": "watch" if recent_unread_audience else "ok", "tab": "support",
        })
    else:
        signals.append({"title": "Support inbox", "subtitle": mail.get("error") or "mailbox not configured", "badge": "watch", "tab": "support"})
    if gitea.get("ok"):
        signals.append({
            "title": "Product issues",
            "subtitle": f"{len(issues)} open \u00b7 {len(stale_issues)} quiet over 7d \u00b7 oldest {max_age}d",
            "badge": "watch" if stale_issues else "ok", "tab": "product",
        })
    else:
        signals.append({"title": "Product issues", "subtitle": gitea.get("error") or "not configured", "badge": "watch", "tab": "product"})
    signals.append({
        "title": "Uptime",
        "subtitle": ("down: " + ", ".join(p.get("name") or "?" for p in down)) if down else "site and app both answer",
        "badge": "act" if down else "ok", "tab": "product",
    })
    if report.get("ok"):
        mtime = float(report.get("mtime") or 0)
        age_d = int(max(0, (time.time() - mtime) // 86400)) if mtime else 0
        wsub = f"{report.get('file') or 'report'} \u00b7 {metrics.get('views')} views \u00b7 {metrics.get('followers')} followers"
        if metrics.get("followersDelta"):
            wsub += f" (+{metrics['followersDelta']})"
        if age_d >= 8:
            wsub += f" \u00b7 {age_d}d old"
        signals.append({"title": "Weekly report", "subtitle": wsub, "badge": "watch" if age_d >= 8 else "ok", "tab": "weekly"})
    else:
        signals.append({"title": "Weekly report", "subtitle": report.get("error") or "no report yet", "badge": "watch", "tab": "weekly"})
    errors = []
    if mail.get("error"):
        errors.append(f"mail: {mail['error']}")
    if gitea.get("error"):
        errors.append(f"gitea: {gitea['error']}")
    if escal.get("error"):
        errors.append(f"escalations: {escal['error']}")
    if report.get("error"):
        errors.append(f"report: {report['error']}")
    if errors:
        signals.append({"title": "Data sources", "subtitle": _short_text("; ".join(errors), 160), "badge": "watch"})

    # ---- Top stats ----------------------------------------------------------
    stats = [
        {"label": "Needs you", "value": len(escal_open) + len(report_needs),
         "hint": f"{len(escal_open)} escalations \u00b7 {len(report_needs)} report asks",
         "tone": "warn" if (escal_open or report_needs) else "muted"},
        {"label": "Support inbox", "value": len(recent_unread_audience) if mail.get("ok") else None,
         "hint": ((f"{mail.get('inbox')} in inbox \u00b7 {mail.get('audience24h')} in 24h \u00b7 {mail.get('signIns7d')} sign-ins 7d") if mail.get("ok") else (mail.get("error") or "not configured")),
         "tone": "warn" if recent_unread_audience else "default"},
        {"label": "Open issues", "value": len(issues) if gitea.get("ok") else None,
         "hint": (f"{len(stale_issues)} quiet over 7d \u00b7 oldest {max_age}d" if gitea.get("ok") else (gitea.get("error") or "not configured")),
         "tone": "warn" if stale_issues else "default"},
        {"label": "Uptime", "value": f"{len(probes) - len(down)}/{len(probes)}",
         "hint": (", ".join(p.get("name") or "?" for p in down) + " down") if down else "site and app answer",
         "tone": "danger" if down else "default"},
        {"label": "Weekly reach", "value": f"{metrics.get('views')} views" if (report.get("ok") and metrics.get("views") is not None) else None,
         "hint": (f"{metrics.get('followers')} followers" + (f" (+{metrics.get('followersDelta')})" if metrics.get("followersDelta") else "") + f" \u00b7 {report.get('file') or ''}") if report.get("ok") else (report.get("error") or "no report yet"),
         "tone": "accent"},
    ]

    tab_counts = {"today": len(today_items), "support": len(recent_unread_audience), "product": len(stale_issues)}

    return {
        "ok": True,
        "generatedAt": time.time(),
        "mail": {"ok": mail.get("ok"), "inbox": mail.get("inbox"), "unseen": mail.get("unseen"), "signIns7d": mail.get("signIns7d"), "audience24h": mail.get("audience24h"), "error": mail.get("error")},
        "gitea": {"ok": gitea.get("ok"), "repo": gitea.get("repo"), "url": gitea.get("url"), "openCount": len(issues) if gitea.get("ok") else None, "error": gitea.get("error")},
        "escalations": {"ok": escal.get("ok"), "openCount": len(escal_open), "total": escal.get("total"), "error": escal.get("error")},
        "report": {"ok": report.get("ok"), "file": report.get("file"), "title": report.get("title"), "metrics": metrics, "error": report.get("error")},
        "derived": {
            "stats": stats,
            "signals_rows": signals,
            "tab_counts": tab_counts,
            "today_items": today_items,
            "audience_rows": audience_rows,
            "system_rows": system_rows,
            "product_rows": product_rows,
            "issue_labels": issue_labels,
            "report_text": "\n".join(report_lines),
            "thinking_items": thinking_items,
            "objection_items": objection_items,
            "opinion_items": opinion_items,
        },
    }


def _main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "overview"
    try:
        if cmd == "message":
            if len(argv) < 3:
                raise SystemExit("usage: portavia_ops.py message <uid>")
            out = _read_message(int(argv[2]))
        else:
            out = _overview_cli()
    except Exception as exc:
        out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(out, default=str))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    import sys

    raise SystemExit(_main(sys.argv))
