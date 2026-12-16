"""News: watch sources → keep data/AI news that matters to Africa → group the same story → reliability level → write → publish.

Reliability (shown on every article):
  A  official source (government, regulator, company press release, research paper)
  B  recognised media, confirmed by a second independent source
  C  one recognised media only — published with the mention "à confirmer"
  D  anything else — never published
"""
from __future__ import annotations

import logging
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote
from datetime import datetime, timedelta, timezone

from rapidfuzz import fuzz

from . import ai
from .collectors import gdelt_articles, page_excerpt, pexels_photo, rss_entries
from .config import settings
from .db import db
from .geo import find_country, region_of
from .images import find_photo
from .normalize import make_slug, parse_date
from .publish import html_escape, revalidate, telegram

log = logging.getLogger("onnka.news")

WAIT_SINGLE_SOURCE = timedelta(minutes=20)  # give a story time to be confirmed by a second source
MAX_ARTICLES_PER_RUN = 10  # full articles for the most important stories; the wire lists all the others
WIRE_MIN_SCORE = 0.5

# For general news outlets (topic_filter: true in sources.yaml): only items that mention data, AI or digital are kept,
# so the AI scoring is not spent on football results.
TOPIC_WORDS = re.compile(
    r"intelligence artificielle|artificial intelligence|intelig[êe]ncia artificial|\bIA\b|\bAI\b|\bdata\b|donn[ée]es|\bdados\b|"
    r"num[ée]rique|digital|cyber|fintech|start-?up|t[ée]l[ée]com|internet|cloud|logiciel|software|mobile money|\b5G\b|fibre optique|"
    r"algorithm|chatgpt|openai|datacenter|data center|informatique|tecnolog|technolog|e-gov|gouvernement [ée]lectronique|"
    r"intelligent|automatisation|automation|drone|satellite",
    re.IGNORECASE)


def _rss_rows(src: dict) -> list[dict]:
    rows = []
    for e in rss_entries(src["url"], 40):
        # general outlets: the title must be about data, AI or digital (an excerpt mention is too loose)
        if src.get("topic_filter") and not TOPIC_WORDS.search(e["title"]):
            continue
        rows.append({"url": e["url"], "title": e["title"][:300], "excerpt": (e["content"] or e["excerpt"])[:3000], "image_url": e["image"],
                     "source_id": src["id"], "source_name": src["name"], "source_reliability": src.get("reliability", "B"),
                     "language": src.get("language"), "published_at": parse_date(e["published"])})
    return rows


def collect_candidates(sources: list[dict]) -> int:
    rows = []
    active = [s for s in sources if s.get("active", True)]
    # The media feeds are on different sites: read 8 at a time (each site still gets its polite delay).
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_rss_rows, s): s for s in active if s["method"] == "rss"}
        for f in as_completed(futures):
            try:
                rows.extend(f.result())
            except Exception:  # noqa: BLE001
                log.exception("news source %s failed", futures[f]["id"])
    for src in active:
        if src["method"] != "gdelt":
            continue
        try:
            for a in gdelt_articles(src):
                rows.append({"url": a["url"], "title": a["title"][:300], "excerpt": "", "image_url": a["image"], "source_id": src["id"],
                             "source_name": a["source_name"] or "GDELT", "source_reliability": "C", "language": a["language"],
                             "published_at": parse_date(a["published"])})
        except Exception:  # noqa: BLE001
            log.exception("news source %s failed", src["id"])
    fresh = [r for r in rows if not r["published_at"] or r["published_at"] > datetime.now(timezone.utc) - timedelta(days=2)]
    if not fresh:
        return 0
    known = db.existing("news_candidates", "url", [r["url"] for r in fresh])
    new = [r for r in fresh if r["url"] not in known]
    if new:
        db.insert("news_candidates", new, upsert_on="url", ignore_duplicates=True)
    return len(new)


def score_new() -> int:
    """Scores new headlines; every relevant one goes to the public news wire (headline, source, link)."""
    if not settings.ai_ready:
        return 0
    items = db.select("news_candidates", "select=id,title,excerpt,url,source_name,language,published_at,created_at&status=eq.new&relevance=is.null&order=created_at.desc", limit=300)
    wired = 0
    for i in range(0, len(items), 20):
        batch = items[i : i + 20]
        wire = []
        for s in ai.score_news(batch):
            try:
                it = batch[int(s["i"])]
                score = float(s.get("score", 0))
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            country = s.get("country") or None
            db.update("news_candidates", f"id=eq.{it['id']}", {
                "relevance": score, "country": country,
                "status": "new" if score >= 0.6 else "discarded",
            })
            titles = {k: str(v)[:160] for k, v in (s.get("titles") or {}).items() if k in ("fr", "en", "ar", "pt", "es", "sw") and v}
            if score >= WIRE_MIN_SCORE and titles.get("fr"):
                iso = find_country(country) if country and country != "Monde" else None
                wire.append({
                    "url": it["url"], "title": it["title"][:300], "i18n": titles, "source_name": it["source_name"],
                    "language": it.get("language"), "country": country, "category": s.get("category") if s.get("category") in ai.NEWS_CATEGORIES else None,
                    "region": region_of(iso) if iso else ("Monde" if country == "Monde" else None),
                    "relevance": score, "published_at": it.get("published_at") or it.get("created_at"),
                })
        if wire:
            db.insert("news_wire", wire, upsert_on="url", ignore_duplicates=True)
            wired += len(wire)
    if wired:
        revalidate(["content", "news_wire"])
    return wired


def cluster() -> list[list[dict]]:
    """Groups candidates telling the same story (title similarity), last 48 hours."""
    since = (datetime.now(timezone.utc) - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")  # no '+' in URLs
    items = db.select("news_candidates", f"select=*&status=in.(new,clustered)&relevance=gte.0.6&created_at=gte.{since}&order=created_at.asc", limit=800)
    groups: list[list[dict]] = []
    for it in items:
        for g in groups:
            if fuzz.token_set_ratio(it["title"].lower(), g[0]["title"].lower()) >= 72:
                g.append(it)
                break
        else:
            groups.append([it])
    for g in groups:
        cid = next((x["cluster_id"] for x in g if x.get("cluster_id")), None) or str(uuid.uuid4())
        for x in g:
            if x.get("cluster_id") != cid:
                db.update("news_candidates", f"id=eq.{x['id']}", {"cluster_id": cid, "status": "clustered"})
                x["cluster_id"] = cid
    return groups


def reliability(group: list[dict]) -> str:
    if any(x["source_reliability"] == "A" for x in group):
        return "A"
    distinct = {x["source_name"] for x in group}
    if len(distinct) >= 2 and any(x["source_reliability"] == "B" for x in group):
        return "B"
    if any(x["source_reliability"] == "B" for x in group):
        return "C"
    return "D"


def publish_clusters(groups: list[list[dict]]) -> int:
    done = {a["cluster_id"] for a in db.select("articles", "select=cluster_id&cluster_id=not.is.null&order=published_at.desc", limit=2000)}
    now = datetime.now(timezone.utc)
    published = 0
    def priority(g: list[dict]) -> tuple:
        african = any((x.get("country") or "") not in ("", "Monde") for x in g)
        return (-max(x.get("relevance") or 0 for x in g), not african, -len({x["source_name"] for x in g}))

    for g in sorted(groups, key=priority):
        if published >= MAX_ARTICLES_PER_RUN:
            break
        cid = g[0]["cluster_id"]
        if cid in done:
            continue
        level = reliability(g)
        if level == "D":
            continue
        oldest = min(parse_date(x["created_at"]) or now for x in g)
        if level == "C" and now - oldest < WAIT_SINGLE_SOURCE:
            continue  # wait for confirmation
        sources = []
        for x in sorted(g, key=lambda x: "ABC".index(x["source_reliability"]))[:3]:
            excerpt = x.get("excerpt") or page_excerpt(x["url"])
            sources.append({**x, "excerpt": excerpt})
        if not settings.ai_ready:
            log.info("AI not configured: cluster %s waits", cid)
            continue
        art = ai.write_article(sources, level)
        if not art:
            continue
        country = art.get("country") or g[0].get("country") or ""
        iso = find_country(country)
        photo = find_photo(art["title"], art.get("dek", ""), country or None, art.get("category"))  # real, openly licensed, or none
        row = {
            "slug": f"{make_slug(art['title'])}-{cid[:6]}",
            "status": "published",
            "title": art["title"][:200], "dek": art.get("dek", ""), "body": art["body"], "key_points": art.get("key_points", []),
            "category": art.get("category") if art.get("category") in ai.NEWS_CATEGORIES else "Entreprises",
            "country": country or None, "region": region_of(iso) if iso else ("Monde" if country == "Monde" else None),
            "image_url": photo["url"] if photo else None, "image_alt": photo["alt"] if photo else None, "image_credit": photo["credit"] if photo else None,
            "reliability": level, "cluster_id": cid, "ai_assisted": True,
            "sources": [{"name": s["source_name"], "url": s["url"], "accessed_at": now.date().isoformat()} for s in sources],
            "reading_minutes": max(2, round(sum(len(p.split()) for p in art["body"]) / 200)),
            "i18n": art.get("i18n", {}),
            "published_at": now.isoformat(),
        }
        db.insert("articles", row, upsert_on="slug", ignore_duplicates=True)
        for x in g:
            db.update("news_candidates", f"id=eq.{x['id']}", {"status": "used"})
            try:
                db.update("news_wire", f"url=eq.{quote(x['url'], safe='')}", {"article_slug": row["slug"]})
            except Exception:  # noqa: BLE001 — the link to the full article is a nice-to-have
                pass
        telegram(f"📰 <b>{html_escape(row['title'])}</b>\n{html_escape(row['dek'])}\n{settings.site_url}/fr/actualite/{row['slug']}")
        published += 1
    if published:
        revalidate(["content", "articles"])
    return published


def run(sources: list[dict]) -> dict:
    new = collect_candidates(sources)
    wired = score_new()
    groups = cluster()
    published = publish_clusters(groups)
    return {"candidates": new, "wire": wired, "clusters": len(groups), "published": published}
