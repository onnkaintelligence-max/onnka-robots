"""Jobs: collect → normalise → keep data/AI jobs in Africa → dedupe → summarise and translate → publish."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

from . import ai
from .collectors import ats_jobs, careerjet_jobs, himalayas_jobs, jooble_jobs, jsonld_jobs, reliefweb_jobs, rss_jobs, talent_jobs
from .config import settings
from .db import db
from .normalize import normalize_job
from .publish import html_escape, revalidate, telegram

log = logging.getLogger("onnka.jobs")

READERS = {
    "rss": lambda src, known: rss_jobs(src),
    "jsonld": jsonld_jobs,
    "reliefweb": lambda src, known: reliefweb_jobs(src),
    "greenhouse": lambda src, known: ats_jobs(src),
    "lever": lambda src, known: ats_jobs(src),
    "ashby": lambda src, known: ats_jobs(src),
    "smartrecruiters": lambda src, known: ats_jobs(src),
    "workable": lambda src, known: ats_jobs(src),
    "careerjet": lambda src, known: careerjet_jobs(src),
    "jooble": lambda src, known: jooble_jobs(src),
    "himalayas": lambda src, known: himalayas_jobs(src),
    "talent": lambda src, known: talent_jobs(src),
}


def fallback_summary(text: str) -> list[str]:
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if 40 < len(s.strip()) < 260]
    return sentences[:3]


def collect(sources: list[dict]) -> dict:
    stats = {"seen": 0, "kept": 0, "new": 0, "published": 0, "rejected": 0}
    rows: dict[str, dict] = {}
    hour = datetime.now(timezone.utc).hour  # taken once, so a long run does not skip sources when the clock turns
    for src in sources:
        reader = READERS.get(src["method"])
        if not reader or not src.get("active", True):
            continue
        every = int(src.get("every_hours", 1))
        if every > 1 and hour % every:
            continue  # rate-limited sources (daily quotas) run only every few hours
        known = {r["source_url"] for r in db.select("jobs", f"select=source_url&source_id=eq.{src['id']}&order=collected_at.desc", limit=2000)}
        n = 0
        try:
            for raw in reader(src, known):
                stats["seen"] += 1
                row = normalize_job(raw)
                if row and row["fingerprint"] not in rows:
                    rows[row["fingerprint"]] = row
                    n += 1
        except Exception as e:  # noqa: BLE001 — one broken source must not stop the others
            log.exception("source %s failed", src["id"])
            db.update("sources", f"id=eq.{src['id']}", {"last_run_at": datetime.now(timezone.utc), "last_error": str(e)[:500]})
            continue
        db.update("sources", f"id=eq.{src['id']}", {"last_run_at": datetime.now(timezone.utc), "last_ok_at": datetime.now(timezone.utc), "last_error": None})
        log.info("%s: %d relevant jobs", src["id"], n)
    stats["kept"] = len(rows)

    existing = db.existing("jobs", "fingerprint", list(rows))
    new_rows = [r for fp, r in rows.items() if fp not in existing]
    stats["new"] = len(new_rows)
    for r in new_rows:
        text = r.pop("_text", "")
        inserted = db.insert("jobs", r, upsert_on="fingerprint", ignore_duplicates=True)
        if inserted and text and inserted[0].get("id"):
            db.insert("job_texts", {"job_id": inserted[0]["id"], "original_text": text}, upsert_on="job_id")
        r["_text"] = text
        r["id"] = inserted[0].get("id") if inserted else None

    link_only = {s["id"] for s in sources if s.get("link_only")}
    published = enrich_pending(new_rows, link_only=link_only)
    stats["published"], stats["rejected"] = published
    if stats["published"]:
        revalidate(["content", "jobs"])
    return stats


def enrich_pending(fresh: list[dict], limit: int = 120, link_only: set[str] | None = None) -> tuple[int, int]:
    """Summaries + translations with Claude. Jobs stay 'pending' (invisible) if the AI step fails, and are retried next run."""
    pending = fresh[:limit]
    if len(pending) < limit and db.enabled:
        older = db.select("jobs", "select=*&status=eq.pending&order=collected_at.asc", limit=limit - len(pending))
        texts = {t["job_id"]: t["original_text"] for t in db.select("job_texts", "select=job_id,original_text&job_id=in.(" + ",".join(o["id"] for o in older) + ")")} if older else {}
        for o in older:
            o["_text"] = texts.get(o["id"], "")
        pending += [o for o in older if o["fingerprint"] not in {p["fingerprint"] for p in pending}]

    ok = rejected = 0
    for job in pending:
        text = job.get("_text", "")
        values: dict
        if job.get("source_id") in (link_only or set()):
            # The source allows a search-style listing only (title + link): no text is copied or summarised.
            values = {"status": "published"}
        elif settings.ai_ready:
            e = ai.enrich_job(job, text)
            if e is None:
                continue
            if not e["relevant"] or e["suspicious"]:
                values = {"status": "rejected"}
                rejected += 1
            else:
                values = {
                    "status": "published", "title": e["title"], "summary": e["summary"], "missions": e["missions"], "profile": e["profile"],
                    "sector": e["sector"], "i18n": e["i18n"], **({"role": e["role"]} if e["role"] and job["role"] != "Stage" else {}),
                }
        else:
            values = {"status": "published", "summary": fallback_summary(text)}
        if job.get("id"):
            db.update("jobs", f"id=eq.{job['id']}", values)
        else:
            db.insert("jobs", {**{k: v for k, v in job.items() if not k.startswith("_")}, **values})
        if values["status"] == "published":
            ok += 1
            if job.get("featured"):
                telegram(f"💼 <b>{html_escape(values.get('title', job['title']))}</b>\n{html_escape(job.get('city') or '')} {html_escape(job['country'])}\n{settings.site_url}/fr/offres/{job['slug']}")
    return ok, rejected
