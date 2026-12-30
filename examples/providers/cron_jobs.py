#!/usr/bin/env python3
"""Scheduled-jobs (cron) provider for the Boards plugin.

Reads a Hermes profile's cron store (jobs.json + per-run output .md files) and
returns board data: a jobs list, what needs attention, recent runs, and the
response text of any run (for the detail modal).

Usage:
  cron_jobs.py overview --profile <profile|default>
  cron_jobs.py response --profile <profile> --job <job-id> [--run <YYYY-MM-DD_HH-MM-SS>]
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()


def cron_dir(profile: str) -> Path:
    if not profile or profile in ("default", "main"):
        return HOME / ".hermes" / "cron"
    return HOME / ".hermes" / "profiles" / profile / "cron"


def load_jobs(profile: str):
    d = cron_dir(profile)
    p = d / "jobs.json"
    if not p.exists():
        return [], f"no scheduled jobs for profile '{profile or 'default'}'"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], f"could not read {p}: {exc}"
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return [j for j in (jobs or []) if isinstance(j, dict) and j.get("id")], None


def run_files(profile: str, job_id: str) -> list[Path]:
    d = cron_dir(profile) / "output" / job_id
    if not d.is_dir():
        return []
    return sorted(d.glob("*.md"))


def run_time(path: Path):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})", path.stem)
    if not m:
        return None
    try:
        return datetime(*[int(x) for x in m.groups()], tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_iso(value):
    if not value:
        return None
    try:
        s = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def ago(iso, now):
    dt = parse_iso(iso)
    if not dt:
        return ""
    sec = max(0, (now - dt).total_seconds())
    if sec < 90:
        return "just now"
    if sec < 3600:
        return f"{int(sec // 60)}m ago"
    if sec < 86400:
        return f"{int(sec // 3600)}h ago"
    days = int(sec // 86400)
    return f"{days}d ago"


def fmt_when(dt):
    if not dt:
        return ""
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    lt = dt.astimezone()
    return f"{days[lt.weekday()]} {lt.day} {months[lt.month - 1]} {lt:%H:%M}"


def parse_run_file(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    marker = "\n## Response\n"
    if marker in raw:
        return raw.rsplit(marker, 1)[1].strip()
    if raw.startswith("## Response\n"):
        return raw[len("## Response\n"):].strip()
    # monitor runs / short outputs: drop the leading cron header, keep the rest
    lines = raw.splitlines()
    out = []
    started = False
    for line in lines:
        if not started and (line.startswith("# Cron Job:") or not line.strip() or line.startswith("**")):
            if line.startswith("**Status:**") or line.startswith("**Mode:**") or line.startswith("**Run"):
                out.append(line)
            continue
        started = True
        out.append(line)
    text = "\n".join(out).strip() or raw
    return text[:20000]


def overview(profile: str) -> dict:
    jobs, err = load_jobs(profile)
    now = datetime.now(timezone.utc)
    if err:
        return {
            "ok": True,
            "profile": profile or "default",
            "derived": {
                "stats": [
                    {"label": "Jobs", "value": 0, "hint": err, "tone": "muted"},
                    {"label": "Healthy", "value": 0, "hint": "last run ok", "tone": "default"},
                    {"label": "Attention", "value": 0, "hint": "failing · paused · stuck", "tone": "muted"},
                    {"label": "Next run", "value": "—", "hint": "upcoming", "tone": "default"},
                ],
                "jobs_rows": [],
                "needs_rows": [],
                "runs_rows": [],
                "jobs": [],
            },
        }

    jobs_rows = []
    needs_rows = []
    runs = []
    healthy = 0
    attention = 0
    nexts = []
    scheduled = 0
    completed = 0

    for j in jobs:
        jid = j.get("id")
        name = j.get("name") or jid
        state = str(j.get("state") or ("enabled" if j.get("enabled") else "disabled"))
        last_status = j.get("last_status")
        last_at = j.get("last_run_at")
        nxt = j.get("next_run_at")
        delivery = str(j.get("deliver") or "")
        sched = j.get("schedule_display") or str((j.get("schedule") or {}).get("display") or "")
        fs = run_files(profile, jid)
        completed_runs = (j.get("repeat") or {}).get("completed")

        if state == "scheduled":
            scheduled += 1
        elif state == "completed":
            completed += 1

        bits = []
        if sched:
            bits.append(sched)
        if delivery:
            bits.append(f"delivers to {delivery}")
        if nxt and state == "scheduled":
            bits.append(f"next {fmt_when(parse_iso(nxt))}")

        meta_bits = []
        if last_at:
            meta_bits.append(ago(last_at, now))
        if last_status:
            meta_bits.append("last run " + str(last_status))
        elif completed_runs:
            meta_bits.append("no status recorded")
        else:
            meta_bits.append("never ran")

        jobs_rows.append(
            {
                "id": jid,
                "title": name,
                "subtitle": " · ".join(bits),
                "badge": state,
                "meta": " · ".join(meta_bits),
                "status": last_status or "new",
                "state": state,
            }
        )

        if state == "scheduled" and nxt:
            ndt = parse_iso(nxt)
            if ndt:
                nexts.append(ndt)

        if last_status == "ok":
            healthy += 1
        reason = None
        if last_status and last_status != "ok":
            reason = f"last run {last_status}"
        elif int(j.get("failure_streak") or 0) > 0:
            reason = f"{j.get('failure_streak')} consecutive failures"
        elif state == "paused":
            reason = "paused"
        elif state == "error":
            reason = j.get("last_error") or "error state"
        if reason:
            attention += 1
            needs_rows.append({"title": name, "subtitle": reason, "job": jid})

        for f in fs[-3:]:
            t = run_time(f)
            size_kb = f.stat().st_size / 1024
            runs.append(
                {
                    "at": t,
                    "title": name,
                    "subtitle": f"{fmt_when(t)} · {size_kb:.1f} KB".strip(" ·"),
                    "job": jid,
                    "run": f.stem,
                }
            )

    runs.sort(key=lambda r: (r.get("at") or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    runs_rows = [
        {"title": r["title"], "subtitle": r["subtitle"], "job": r["job"], "run": r["run"]}
        for r in runs[:20]
    ]

    soonest = min(nexts) if nexts else None
    stats = [
        {"label": "Jobs", "value": len(jobs), "hint": f"{scheduled} scheduled · {completed} completed", "tone": "default"},
        {"label": "Healthy", "value": healthy, "hint": "last run ok", "tone": "default"},
        {"label": "Attention", "value": attention, "hint": "failing · paused · stuck", "tone": "warn" if attention else "muted"},
        {"label": "Next run", "value": fmt_when(soonest) if soonest else "—", "hint": "upcoming", "tone": "accent"},
    ]
    return {
        "ok": True,
        "profile": profile or "default",
        "derived": {"stats": stats, "jobs_rows": jobs_rows, "needs_rows": needs_rows, "runs_rows": runs_rows},
    }


def response_cmd(profile: str, job_id: str, run: str | None) -> dict:
    jobs, err = load_jobs(profile)
    if err:
        return {"ok": False, "error": err}
    job = next((j for j in jobs if j.get("id") == job_id), None)
    if not job:
        return {"ok": False, "error": f"job '{job_id}' not found"}
    fs = run_files(profile, job_id)
    if not fs:
        return {"ok": False, "error": "no runs recorded yet"}
    if run and run.startswith("{") and run.endswith("}"):
        run = None  # unresolved optional placeholder
    chosen = None
    if run:
        chosen = next((f for f in fs if f.stem == run), None)
        if not chosen:
            return {"ok": False, "error": f"run '{run}' not found (keeping the last 50 runs)"}
    else:
        chosen = fs[-1]
    text = parse_run_file(chosen)
    t = run_time(chosen)
    return {
        "ok": True,
        "data": {
            "text": text,
            "markdown": True,
            "job": job_id,
            "job_name": job.get("name") or job_id,
            "run": chosen.stem,
            "at": t.isoformat() if t else None,
            "when": fmt_when(t) if t else chosen.stem,
            "status": job.get("last_status") or "",
            "delivery": job.get("deliver") or "",
        },
    }


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    ov = sub.add_parser("overview")
    ov.add_argument("--profile", default="default")
    rp = sub.add_parser("response")
    rp.add_argument("--profile", default="default")
    rp.add_argument("--job", required=True)
    rp.add_argument("--run", default=None)
    args = ap.parse_args()
    if args.cmd == "overview":
        print(json.dumps(overview(args.profile), ensure_ascii=False))
    else:
        print(json.dumps(response_cmd(args.profile, args.job, args.run), ensure_ascii=False))


if __name__ == "__main__":
    main()
