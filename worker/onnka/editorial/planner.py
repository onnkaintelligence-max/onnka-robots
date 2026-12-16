"""The editorial engine, run twice a day on GitHub Actions:

1. finds candidate subjects in the collected content (candidates.py) and records them,
2. selects the best ones per rubric (quota per week, minimum score, diversity),
3. checks that their sources still answer,
4. writes the post and its version for each network (writer.py),
5. renders the visuals (render.py) and stores them,
6. schedules one delivery per enabled network in the next free time slots.

Publishing itself is done by the site (/api/editorial/tick), woken up every 10 minutes by the database.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from ..db import db
from ..net import client
from . import candidates, writer
from .common import journal, now, parse_day, parse_dt, qt

log = logging.getLogger("onnka.editorial.planner")
ITEM_FIELDS = ("rubric", "source_table", "source_id", "fingerprint", "title", "summary", "url", "country", "topic",
               "published_at", "deadline", "score", "reasons", "data", "status", "reject_reason")
HORIZON_H = 30          # plan the next 30 hours
LLM_BUDGET = 4          # AI rewrites per run (free tiers allow ~20 a day on the best models)


def load_config() -> tuple[dict, dict[str, dict], list[dict]]:
    settings = (db.select("editorial_settings", "select=*") or [{}])[0]
    rubrics = {r["id"]: r for r in db.select("editorial_rubrics", "select=*")}
    channels = db.select("editorial_channels", "select=*&order=id")
    return settings, rubrics, channels


# ------------------------------------------------------------------ 1. candidates

def record_candidates(rubrics: dict[str, dict]) -> dict:
    rules = {k: (r.get("rules") or {}) for k, r in rubrics.items() if r.get("enabled")}
    cands = candidates.collect(rules)
    recent = db.select("editorial_items", "select=rubric,title,country,topic,created_at&status=in.(selected,used)"
                       f"&created_at=gte.{qt(now() - timedelta(days=14))}", limit=2000)
    cands = candidates.adjust(cands, recent)
    known_fp = db.existing("editorial_items", "fingerprint", [c["fingerprint"] for c in cands])
    known_src = {(r["source_table"], r["source_id"]) for r in db.select(
        "editorial_items", f"select=source_table,source_id&created_at=gte.{qt(now() - timedelta(days=120))}", limit=20000)}
    fresh, seen = [], set()
    for c in cands:
        key = (c["source_table"], str(c["source_id"]))
        if c["fingerprint"] in known_fp or key in known_src or c["fingerprint"] in seen:
            continue
        seen.add(c["fingerprint"])
        fresh.append({k: c.get(k) for k in ITEM_FIELDS} | {"source_id": str(c["source_id"])})
    for i in range(0, len(fresh), 100):
        db.insert("editorial_items", fresh[i:i + 100])
    # Subjects that went stale: deadline too close or news too old.
    today = now().date()
    db.update("editorial_items", f"status=eq.candidate&deadline=lt.{(today + timedelta(days=2)).isoformat()}", {"status": "expired"})
    db.update("editorial_items", f"status=eq.candidate&rubric=eq.actualites&source_table=eq.articles&published_at=lt.{qt(now() - timedelta(hours=96))}",
              {"status": "expired"})
    return {"found": len(cands), "new": len(fresh), "rejected": sum(1 for c in fresh if c["status"] == "rejected")}


# ------------------------------------------------------------------ 2. selection

def quotas(rubrics: dict[str, dict]) -> dict[str, int]:
    """Posts to create now per rubric: weekly target spread over the days, minus what was created in the last 24 h."""
    since = qt(now() - timedelta(hours=24))
    made = {}
    for p in db.select("editorial_posts", f"select=rubric&created_at=gte.{since}", limit=1000):
        made[p["rubric"]] = made.get(p["rubric"], 0) + 1
    out = {}
    for rid, r in rubrics.items():
        if not r.get("enabled"):
            continue
        per_day = r["per_week"] / 7 * float(r.get("weight") or 1)
        # weekly rubrics (per_week < 7) get a post when the 7-day count is below target
        if per_day < 1:
            week = len(db.select("editorial_posts", f"select=id&rubric=eq.{rid}&created_at=gte.{qt(now() - timedelta(days=7))}", limit=100))
            out[rid] = 1 if week < r["per_week"] else 0
        else:
            out[rid] = max(0, round(per_day) - made.get(rid, 0))
    return out


def source_ok(url: str | None) -> bool:
    if not url:
        return False
    try:
        r = client.head(url, timeout=12, follow_redirects=True)
        if r.status_code in (403, 405, 501):  # some sites refuse HEAD: one light GET
            r = client.get(url, timeout=15, follow_redirects=True, headers={"Range": "bytes=0-2048"})
        return r.status_code < 400
    except Exception:  # noqa: BLE001
        return False


def select(rubrics: dict[str, dict]) -> list[dict]:
    chosen = []
    for rid, n in quotas(rubrics).items():
        if n <= 0:
            continue
        rows = db.select("editorial_items", f"select=*&rubric=eq.{rid}&status=eq.candidate&score=gte.{rubrics[rid]['min_score']}"
                                            "&order=score.desc,created_at.desc", limit=n * 4)
        picked = 0
        for it in rows:
            if picked >= n:
                break
            if it.get("deadline") and parse_day(it["deadline"]) and (parse_day(it["deadline"]) - now().date()).days < 3:
                db.update("editorial_items", f"id=eq.{it['id']}", {"status": "expired"})
                continue
            first_source = next((s.get("url") for s in (it["data"].get("sources") or []) if s.get("url", "").startswith("http")), None)
            if first_source and "onnka" not in first_source and not source_ok(first_source):
                db.update("editorial_items", f"id=eq.{it['id']}", {"status": "rejected", "reject_reason": "Source inaccessible au moment de la vérification"})
                journal("engine", f"Sujet écarté, source inaccessible : {it['title'][:80]}", "warn", url=first_source)
                continue
            chosen.append(it)
            picked += 1
    return chosen


# ------------------------------------------------------------------ 3. scheduling

def _slots(channel: dict, settings: dict, start: datetime, end: datetime) -> list[datetime]:
    tz = ZoneInfo(settings.get("timezone") or "Africa/Abidjan")
    days = set(settings.get("active_days") or [1, 2, 3, 4, 5, 6, 7])
    quiet_from = time.fromisoformat(str(settings.get("quiet_from") or "21:30")[:5])
    quiet_to = time.fromisoformat(str(settings.get("quiet_to") or "07:00")[:5])
    out = []
    day = start.astimezone(tz).date()
    while datetime.combine(day, time(0), tz) < end:
        if day.isoweekday() in days:
            for s in channel.get("slots") or []:
                t = time.fromisoformat(s[:5])
                quiet = (t >= quiet_from or t < quiet_to) if quiet_from > quiet_to else (quiet_from <= t < quiet_to)
                at = datetime.combine(day, t, tz)
                if not quiet and start <= at < end:
                    out.append(at)
        day += timedelta(days=1)
    return sorted(out)


def schedule(post_row: dict, item: dict, post: dict, channels: list[dict], settings: dict, taken: dict[str, set], mode: str) -> int:
    start, end = now() + timedelta(minutes=20), now() + timedelta(hours=HORIZON_H)
    deadline = parse_day(item.get("deadline"))
    rows = []
    for ch in channels:
        if not ch.get("enabled") or ch["provider"] in ("none", "resend"):
            continue
        tz = ZoneInfo(settings.get("timezone") or "Africa/Abidjan")
        used_by_day: dict[date, int] = {}
        for t in taken[ch["id"]]:
            used_by_day[t.astimezone(tz).date()] = used_by_day.get(t.astimezone(tz).date(), 0) + 1
        slot = None
        for s in _slots(ch, settings, start, end):
            if any(abs((s - t).total_seconds()) < 1200 for t in taken[ch["id"]]):
                continue
            if used_by_day.get(s.astimezone(tz).date(), 0) >= ch.get("daily_limit", 3):
                continue
            if deadline and (deadline - s.date()).days < 2:
                continue
            slot = s
            break
        if not slot:
            continue
        fmt = (ch.get("formats") or ["square"])[0]
        media = [{"url": v["url"], "alt": v["alt"], "format": v["format"]} for v in post_row["visuals"] if v["format"] == fmt]
        if not media:
            media = [{"url": v["url"], "alt": v["alt"], "format": v["format"]} for v in post_row["visuals"] if v["slide"] == 1][:1]
        if ch["id"] in ("telegram", "facebook"):
            media = media[:1] if post["family"] not in ("analysis", "jobs_weekly") else media[:10]
        if ch["id"] == "x":
            media = media[:4]
        rows.append({"post_id": post_row["id"], "channel_id": ch["id"], "text": writer.adapt(post, item, ch), "media": media,
                     "scheduled_at": slot.isoformat(), "status": "held" if mode == "manual" else "scheduled"})
        taken[ch["id"]].add(slot)
    if rows:
        db.insert("editorial_deliveries", rows, upsert_on="post_id,channel_id", ignore_duplicates=True)
    return len(rows)


# ------------------------------------------------------------------ main task

def plan() -> dict:
    settings, rubrics, channels = load_config()
    if not rubrics:
        raise RuntimeError("editorial tables missing: run supabase/migrations/0004_editorial.sql")
    stats = record_candidates(rubrics)
    chosen = select(rubrics)
    mode = settings.get("mode", "review")
    formats = sorted({f for ch in channels if ch.get("enabled") for f in (ch.get("formats") or [])} | {"square", "portrait"})
    taken: dict[str, set] = {ch["id"]: set() for ch in channels}
    for d in db.select("editorial_deliveries", f"select=channel_id,scheduled_at&status=in.(held,scheduled,sending,confirming,sent)"
                                               f"&scheduled_at=gte.{qt(now() - timedelta(hours=24))}", limit=5000):
        taken.setdefault(d["channel_id"], set()).add(parse_dt(d["scheduled_at"]))
    made = scheduled = 0
    budget = [LLM_BUDGET]
    if chosen:
        from .render import Renderer, render_post

        with Renderer() as renderer:
            for it in chosen:
                try:
                    post = writer.compose(it)
                    hook = writer.polish(post, budget)
                    if hook:
                        post["hook"] = hook
                    row = db.insert("editorial_posts", {
                        "item_id": it["id"], "rubric": it["rubric"], "template": post["family"], "headline": post["headline"],
                        "body": "\n\n".join(post["body"] + [f"• {p}" for p in post["points"]]), "sources": post["sources"],
                        "link": post["link"], "writer": "templates+llm" if hook else "templates",
                        "status": {"manual": "draft", "review": "pending_review", "auto": "approved"}[mode]})[0]
                    row["visuals"] = render_post(renderer, row["id"], post, it, formats)
                    db.update("editorial_posts", f"id=eq.{row['id']}", {"visuals": row["visuals"]})
                    db.update("editorial_items", f"id=eq.{it['id']}", {"status": "used"})
                    scheduled += schedule(row, it, post, channels, settings, taken, mode)
                    made += 1
                except Exception as e:  # noqa: BLE001 — one bad subject must not stop the others
                    log.exception("post failed for %s", it.get("id"))
                    db.update("editorial_items", f"id=eq.{it['id']}", {"status": "rejected", "reject_reason": f"Erreur de production : {str(e)[:200]}"})
                    journal("engine", f"Échec de production : {it['title'][:80]} ({e})", "error")
    stats |= {"selected": len(chosen), "posts": made, "deliveries": scheduled, "mode": mode, "ai_rewrites": LLM_BUDGET - budget[0]}
    journal("engine", f"Passage terminé : {made} publication(s) préparée(s), {scheduled} envoi(s) programmé(s)", data=stats)
    return stats


def learn() -> dict:
    """Adjusts rubric weights from the engagement observed on each network (only with enough data), and cancels
    deliveries whose opportunity closes before they go out."""
    perf = db.select("editorial_performance", "select=*", limit=5000)
    by_rubric: dict[str, list[float]] = {}
    for p in perf:
        by_rubric.setdefault(p["rubric"], []).extend([float(p["avg_engagement"] or 0)] * int(p["posts"]))
    overall = [v for vs in by_rubric.values() for v in vs]
    changed = {}
    if len(overall) >= 20 and sum(overall) > 0:
        mean = sum(overall) / len(overall)
        for rid, vals in by_rubric.items():
            if len(vals) >= 5:
                w = max(0.6, min(1.4, 1 + 0.4 * ((sum(vals) / len(vals)) / mean - 1)))
                db.update("editorial_rubrics", f"id=eq.{rid}", {"weight": round(w, 2)})
                changed[rid] = round(w, 2)
    # Best hours per network, shown in the admin as suggestions (slots are never changed without a human).
    best: dict[str, list] = {}
    for p in perf:
        if int(p["posts"]) >= 3 and p.get("hour") is not None:
            best.setdefault(p["channel_id"], []).append((float(p["avg_engagement"] or 0), int(p["hour"])))
    for cid, hours in best.items():
        top = sorted(hours, reverse=True)[:3]
        ch = (db.select("editorial_channels", f"select=config&id=eq.{cid}") or [{}])[0]
        db.update("editorial_channels", f"id=eq.{cid}", {"config": (ch.get("config") or {}) | {"suggested_hours": [h for _, h in top]}})
    # Opportunities that close before their scheduled post: cancel.
    cancelled = 0
    for d in db.select("editorial_deliveries", "select=id,scheduled_at,editorial_posts(item_id,editorial_items(deadline))&status=in.(held,scheduled)", limit=2000):
        item = ((d.get("editorial_posts") or {}).get("editorial_items") or {})
        dl = parse_day(item.get("deadline"))
        if dl and (dl - parse_dt(d["scheduled_at"]).date()).days < 2:
            db.update("editorial_deliveries", f"id=eq.{d['id']}", {"status": "cancelled", "error": "Annulé : la date limite est trop proche"})
            cancelled += 1
    stats = {"weights": changed, "suggested_hours": {k: [h for _, h in sorted(v, reverse=True)[:3]] for k, v in best.items()}, "cancelled": cancelled}
    journal("engine", "Apprentissage : pondérations et créneaux suggérés mis à jour", data=stats)
    return stats


def gallery() -> dict:
    """Renders every template with the most recent real subjects, for the 'Modèles' page of the admin."""
    from .render import Renderer, slides, upload

    rows = db.select("editorial_items", "select=*&status=in.(candidate,used,selected)&order=created_at.desc", limit=400)
    by_family: dict[str, dict] = {}
    for it in rows:
        try:
            post = writer.compose(it)
        except Exception:  # noqa: BLE001
            continue
        by_family.setdefault(post["family"], (it, post))
    out = []
    with Renderer() as r:
        for fam, (it, post) in sorted(by_family.items()):
            for fmt in ("square", "portrait"):
                frame = slides(post, it, fmt)[0]
                url = upload(f"gallery/{fam}-{fmt}.jpg", r.shot(frame, fmt))
                out.append({"family": fam, "format": fmt, "url": url, "subject": it["title"]})
    db.update("editorial_settings", "id=eq.true", {"gallery": out})
    journal("render", f"Galerie des modèles régénérée ({len(out)} images)")
    return {"gallery": len(out)}


def newsletter() -> dict:
    """Weekly letter (Resend): the subjects actually published during the week, to confirmed subscribers who asked for it."""
    import uuid

    from ..config import settings as cfg
    from .common import SITE, fr_date, RUBRIC_NAMES

    ch = (db.select("editorial_channels", "select=*&id=eq.newsletter") or [{}])[0]
    if not ch.get("enabled"):
        return {"skipped": "channel disabled"}
    if not cfg.resend_key:
        db.update("editorial_channels", "id=eq.newsletter", {"status": "not_configured", "status_note": "Clé RESEND_API_KEY absente des secrets GitHub."})
        return {"skipped": "no resend key"}
    week = now().isocalendar()
    letter_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"onnka-letter-{week.year}-{week.week}"))
    posts = db.select("editorial_posts", f"select=rubric,headline,link,sources&status=in.(published,partial)&updated_at=gte.{qt(now() - timedelta(days=7))}"
                                         "&order=rubric,updated_at.desc", limit=60)
    if len(posts) < 3:
        journal("publish:newsletter", "Lettre non envoyée : moins de 3 sujets publiés cette semaine", "warn")
        return {"skipped": "not enough content"}
    sections = ""
    for rid in ("actualites", "analyses", "opportunites", "observatoire", "ecosysteme"):
        mine = [p for p in posts if p["rubric"] == rid][:6]
        if mine:
            items = "".join(f'<li style="margin:0 0 12px"><a href="{p["link"]}" style="color:#0D4A26;font-weight:600">{writer_escape(p["headline"])}</a></li>' for p in mine)
            sections += f'<h3 style="font-family:Arial;color:#0D4A26;margin:24px 0 8px">{RUBRIC_NAMES[rid]}</h3><ul style="padding-left:18px">{items}</ul>'
    subs = db.select("subscribers", "select=id,email,unsubscribe_token,topics&confirmed_at=not.is.null&unsubscribed_at=is.null&channel=eq.email", limit=50000)
    subs = [s for s in subs if "newsletter" in (s.get("topics") or [])]
    done = {d["subscriber_id"] for d in db.select("alert_deliveries", f"select=subscriber_id&item_type=eq.digest&item_id=eq.{letter_id}", limit=50000)}
    todo = [s for s in subs if s["id"] not in done]
    sent = 0
    for i in range(0, len(todo), 100):
        batch = todo[i:i + 100]
        payload = [{"from": cfg.email_from, "to": [s["email"]], "subject": f"La lettre Onnka du {fr_date(now().date(), long=True)}",
                    "html": f'<div style="max-width:600px;margin:auto;font-family:Arial;color:#14201A"><p style="color:#4A514D">La Data et l\'IA en Afrique, décryptées.</p>{sections}'
                            f'<p style="font-size:12px;color:#4A514D;margin-top:28px"><a href="{SITE}/api/unsubscribe?token={s["unsubscribe_token"]}">Se désabonner</a></p></div>'}
                   for s in batch]
        r = client.post("https://api.resend.com/emails/batch", json=payload, headers={"Authorization": f"Bearer {cfg.resend_key}"}, timeout=60)
        if r.status_code >= 400:
            db.update("editorial_channels", "id=eq.newsletter", {"status": "error", "last_error": r.text[:300], "last_error_at": now().isoformat()})
            journal("publish:newsletter", f"Échec Resend {r.status_code}: {r.text[:200]}", "error")
            break
        db.insert("alert_deliveries", [{"subscriber_id": s["id"], "item_type": "digest", "item_id": letter_id} for s in batch], upsert_on="subscriber_id,item_type,item_id", ignore_duplicates=True)
        sent += len(batch)
    if sent:
        db.update("editorial_channels", "id=eq.newsletter", {"status": "ready", "last_ok_at": now().isoformat()})
    journal("publish:newsletter", f"Lettre hebdomadaire envoyée à {sent} abonné(s)", data={"posts": len(posts)})
    return {"sent": sent, "subscribers": len(subs)}


def writer_escape(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
