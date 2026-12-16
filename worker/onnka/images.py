"""Photos for news articles: a real, openly licensed photo that matches the story, or none.

Openverse (WordPress.org) indexes images under Creative Commons licences from Flickr, Wikimedia Commons and other
collections. Only licences that allow commercial use are requested, and the author, licence and source page are
kept so the site can credit them. An AI model writes the search terms from the story, then picks the best match
among the results, or none: a story without a fitting photo gets no photo rather than an unrelated one.
"""
from __future__ import annotations

import json
import logging
import re

from . import ai
from .config import settings
from .db import db
from .net import get

log = logging.getLogger("onnka.images")

OPENVERSE = "https://api.openverse.org/v1/images/"
NO_FIT = "none"
# Generic technology pictures say nothing about a story: the site shows its own designed cover instead.
GENERIC = re.compile(r"serveur|server|data ?cent|centre de donn|circuit|chip|puce|processeur|processor|composant|component|motherboard|"
                     r"code informatique|lignes de code|source code|logo|siège|headquarters|capitole|capitol|militaire|military|soldier|"
                     r"illustration|conceptu|abstract|abstrait|render|3d|jouet|toy|nasdaq|stock exchange sign", re.I)
SYSTEM = "You are a photo editor for a news site about data and AI in Africa. Reply with JSON only."


def _search(query: str) -> list[dict]:
    r = get(OPENVERSE, params={"q": query, "license_type": "commercial", "page_size": "20", "mature": "false", "aspect_ratio": "wide",
                                 "category": "photograph"},
            check_robots=False, delay=3, retries=2, timeout=30)
    if not r:
        return []
    try:
        results = r.json().get("results", [])
    except ValueError:
        return []
    out = []
    for it in results:
        if (it.get("width") or 0) < 900 or not it.get("url") or it.get("mature"):
            continue
        out.append({
            "url": it["url"], "title": (it.get("title") or "")[:120], "tags": [t.get("name") for t in (it.get("tags") or [])][:12],
            "creator": it.get("creator") or "", "license": f"CC {str(it.get('license', '')).upper()} {it.get('license_version') or ''}".strip(),
            "license_url": it.get("license_url") or "", "provider": it.get("provider") or it.get("source") or "", "page": it.get("foreign_landing_url") or "",
        })
    return out


def find_photo(title: str, dek: str, country: str | None, category: str | None) -> dict | None:
    """Returns {"url", "alt", "credit"} or None."""
    if not settings.ai_ready:
        return None
    try:
        q = ai.ask(
            f"""Story: {title}\n{dek}\nCountry: {country or 'not African-specific'} · Topic: {category or ''}\n
Give up to 3 short English search queries (2-4 words each) for a real photograph that illustrates this story concretely:
the place, the object, the infrastructure or the activity it is about (e.g. "Nairobi skyline", "mobile money agent", "data center servers",
"Lagos traffic", "solar panels village"). Most specific first. Never a person's name: no portraits of identifiable people.
JSON: {{"queries": [..]}}""",
            system=SYSTEM, max_tokens=300,
        )
        queries = [s for s in (q.get("queries") if isinstance(q, dict) else q or []) if isinstance(s, str)][:3]
    except Exception as e:  # noqa: BLE001
        log.info("photo queries failed: %s", e)
        return None
    cands: list[dict] = []
    for query in queries:
        for c in _search(query):
            if c["url"] not in {x["url"] for x in cands}:
                cands.append(c)
        if len(cands) >= 15:
            break
    if not cands:
        log.info("no photo candidates for %r", title[:60])
        return None
    cands = cands[:15]
    listing = "\n".join(f"{i}. {c['title']} — tags: {', '.join(t for t in c['tags'] if t)}" for i, c in enumerate(cands))
    try:
        p = ai.ask(
            f"""Story: {title}\n{dek}\nCountry: {country or ''}\n\nCandidate photos (title and tags from the photo library):\n{listing}\n
Pick the real photograph (not a diagram, chart, map, logo, screenshot or drawing) that best illustrates the story concretely and accurately (right country or place when one is named, right subject).
Prefer people doing the activity of the story, in the story's country. Reject generic technology pictures (servers, data centres,
circuit boards, chips, code on a screen, conceptual or abstract images), company headquarters signs, soldiers, and landmarks of a
country other than the story's. If none fits well, answer -1: no photo is better than a generic or misleading one. Also write a short French alt text describing what the photo shows.
JSON: {{"index": n, "alt": "..."}}""",
            system=SYSTEM, max_tokens=300,
        )
        idx = int(p.get("index", -1)) if isinstance(p, dict) else -1
    except Exception as e:  # noqa: BLE001
        log.info("photo pick failed: %s", e)
        return None
    if not 0 <= idx < len(cands):
        return None
    c = cands[idx]
    if GENERIC.search(f"{c['title']} {' '.join(t for t in c['tags'] if t)} {p.get('alt') or ''}"):
        log.info("generic photo refused for %r", title[:60])
        return None
    credit = ", ".join(x for x in [c["creator"], c["license"], f"via {c['provider'].capitalize()}" if c["provider"] else ""] if x)
    return {"url": c["url"], "alt": (p.get("alt") or c["title"])[:200], "credit": json.dumps({"text": credit, "page": c["page"], "license_url": c["license_url"]}, ensure_ascii=False)}


def backfill(limit: int = 25) -> dict:
    """Gives a matching photo to recent articles that have none, or only an old stock photo."""
    rows = db.select("articles", "select=id,slug,title,dek,country,category,image_url,image_credit&status=eq.published&order=published_at.desc", limit=200)
    # NO_FIT marks a story already searched without a fitting photo, so each run moves on to other stories.
    todo = [r for r in rows if r.get("image_credit") != NO_FIT and (not r.get("image_url") or "pexels" in (r.get("image_url") or "")
            or "Pexels" in (r.get("image_credit") or ""))][:limit]
    done = 0
    for r in todo:
        photo = find_photo(r["title"], r.get("dek") or "", r.get("country"), r.get("category"))
        db.update("articles", f"id=eq.{r['id']}", {"image_url": photo["url"] if photo else None, "image_alt": photo["alt"] if photo else None,
                                                   "image_credit": photo["credit"] if photo else NO_FIT})
        done += bool(photo)
    return {"checked": len(todo), "with_photo": done}
