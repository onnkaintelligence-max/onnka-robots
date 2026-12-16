"""Command line: python -m onnka <task>

Tasks: jobs · news · opportunities · events · videos · alerts · barometer · housekeeping · all · sync-sources
       editorial · editorial-learn · editorial-gallery · newsletter
"""
from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .db import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("onnka")
SOURCES = yaml.safe_load((Path(__file__).resolve().parent.parent / "sources.yaml").read_text(encoding="utf-8"))


def sync_sources() -> dict:
    """Copies sources.yaml into the `sources` table (status page, foreign keys)."""
    rows = []
    for kind in ("jobs", "news", "opportunities", "events"):
        for s in SOURCES.get(kind) or []:
            rows.append({"id": s["id"], "name": s["name"], "kind": kind, "method": s["method"] if "method" in s else "jsonld",
                         "url": s.get("url") or s.get("listing") or s.get("sitemap") or "", "reliability": s.get("reliability", "B"),
                         "language": s.get("language", "fr"), "active": s.get("active", True), "terms_checked": s.get("terms_checked", False),
                         "notes": s.get("notes")})
    db.insert("sources", rows, upsert_on="id")
    return {"sources": len(rows)}


def _editorial(what: str) -> dict:
    from .editorial import planner

    return getattr(planner, what)()


def run(task: str) -> dict:
    from . import images, pipeline_jobs, pipeline_more, pipeline_news

    tasks = {
        "sync-sources": sync_sources,
        "jobs": lambda: pipeline_jobs.collect(SOURCES.get("jobs") or []),
        "news": lambda: pipeline_news.run(SOURCES.get("news") or []),
        "images": lambda: images.backfill(),
        "opportunities": lambda: pipeline_more.opportunities(SOURCES.get("opportunities") or []),
        "events": lambda: pipeline_more.events(SOURCES.get("events") or []),
        "videos": lambda: pipeline_more.videos(SOURCES.get("videos") or []),
        "alerts": pipeline_more.alerts,
        "barometer": pipeline_more.barometer,
        "housekeeping": pipeline_more.housekeeping,
        "editorial": lambda: _editorial("plan"),
        "editorial-learn": lambda: _editorial("learn"),
        "editorial-gallery": lambda: _editorial("gallery"),
        "newsletter": lambda: _editorial("newsletter"),
    }
    if task == "all" or "," in task:
        out, failed = {}, []
        todo = ("sync-sources", "jobs", "news", "opportunities", "events", "videos", "housekeeping") if task == "all" else [t.strip() for t in task.split(",") if t.strip()]
        for t in todo:
            try:
                out[t] = run(t)
            except SystemExit:  # one failing task must not stop the others
                failed.append(t)
        if failed:
            log.error("failed tasks: %s", ", ".join(failed))
            raise SystemExit(1)
        return out
    if task not in tasks:
        raise SystemExit(__doc__)
    started = time.time()
    run_id = None
    if db.enabled and task in ("jobs", "news", "opportunities", "events"):
        sync_sources()  # new entries in sources.yaml must exist before items reference them
    if db.enabled:
        rows = db.insert("robot_runs", {"job": task})
        run_id = rows[0]["id"] if rows else None
    try:
        stats = tasks[task]()
        ok, err = True, None
    except Exception as e:  # noqa: BLE001
        log.exception("task %s failed", task)
        stats, ok, err = {}, False, str(e)[:1000]
    if run_id:
        db.update("robot_runs", f"id=eq.{run_id}", {"finished_at": datetime.now(timezone.utc), "ok": ok, "stats": stats, "error": err})
    log.info("%s done in %.1fs: %s", task, time.time() - started, json.dumps(stats, default=str))
    if not ok:
        raise SystemExit(1)
    return stats


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "")
