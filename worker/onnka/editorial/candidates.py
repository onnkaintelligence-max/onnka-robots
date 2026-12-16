"""Finds subjects worth publishing in what the robots already collected, scores them and explains each score.

Nothing is invented here: every field of `data` is copied from a database row (or counted from rows, for the
Observatoire), with the page and the source it comes from.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta

from rapidfuzz import fuzz

from ..db import db
from .common import (SITE, qt, fingerprint, first_sentences, iso_of, is_africa, is_francophone, key_figure, now, parse_day,
                     parse_dt)

# ------------------------------------------------------------------ helpers

def _score(parts: dict[str, float]) -> tuple[float, dict]:
    total = max(0.0, min(1.0, sum(parts.values())))
    return round(total, 3), {k: round(v, 3) for k, v in parts.items() if v}


def _sources(rows) -> list[dict]:
    out = []
    for s in rows or []:
        if isinstance(s, dict) and s.get("url"):
            out.append({"name": s.get("name") or s.get("url"), "url": s["url"]})
    return out


# ------------------------------------------------------------------ Actualités and Analyses (from published articles)

def from_articles(rules_news: dict, rules_analysis: dict, analyses_enabled: bool = True) -> list[dict]:
    max_age = max(rules_news.get("max_age_hours", 72), rules_analysis.get("max_age_hours", 240))
    since = qt(now() - timedelta(hours=max_age))
    rows = db.select("articles", "select=id,slug,title,dek,body,key_points,category,country,region,reliability,sources,cluster_id,"
                     f"published_at&status=eq.published&published_at=gte.{since}&order=published_at.desc", limit=200)
    out = []
    for a in rows:
        published = parse_dt(a.get("published_at"))
        age_h = (now() - published).total_seconds() / 3600 if published else 999
        sources = _sources(a.get("sources"))
        text = " ".join([a.get("dek") or "", *(a.get("key_points") or []), *(a.get("body") or [])])
        fig = key_figure(a.get("title"), a.get("dek"), *(a.get("key_points") or []))
        base = {
            "source_table": "articles", "source_id": a["id"], "title": a["title"], "summary": a.get("dek"),
            "url": f"{SITE}/fr/actualite/{a['slug']}", "country": a.get("country"), "topic": a.get("category"),
            "published_at": a.get("published_at"),
        }
        data = {
            "headline": a["title"], "dek": a.get("dek") or "", "key_points": (a.get("key_points") or [])[:4],
            "category": a.get("category"), "country": a.get("country"), "reliability": a.get("reliability"),
            "sources": sources, "published_at": a.get("published_at"), "link": base["url"],
            "key_figure": fig[0] if fig else None, "key_figure_sentence": fig[1] if fig else None,
            "facts_text": f"{a['title']} {text}", "cluster_id": a.get("cluster_id"),
        }
        common = {
            "fresh": 0.25 * max(0.0, 1 - age_h / rules_news.get("max_age_hours", 72)),
            "reliability": {"A": 0.15, "B": 0.08}.get(a.get("reliability") or "", 0.0),
            # African subjects first, French-speaking Africa before the rest (priority market)
            "africa": 0.20 if is_africa(a.get("country")) else 0.0,
            "francophone": 0.07 if is_francophone(a.get("country")) else 0.0,
            "several_sources": 0.05 if len(sources) >= 2 else 0.0,
        }
        if not sources:
            continue  # never publish a claim without a source
        # An analysis needs a key figure and enough material (several key points and paragraphs) to say something.
        # The same article is then treated as an analysis only, never twice.
        is_analysis = bool(fig and len(a.get("key_points") or []) >= 3 and len(a.get("body") or []) >= 3 and a.get("category") in (
            "Politiques publiques", "Recherche", "Régulation", "Entreprises", "Formation")) and analyses_enabled
        if age_h <= rules_news.get("max_age_hours", 72) and not is_analysis:
            s, why = _score({"base": 0.40, **common, "key_points": 0.03 if a.get("key_points") else 0.0})
            out.append({**base, "rubric": "actualites", "fingerprint": fingerprint("news", a["title"]), "score": s, "reasons": why, "data": data})
        if is_analysis:
            common_a = {**common, "fresh": 0.15 * max(0.0, 1 - age_h / rules_analysis.get("max_age_hours", 240))}
            s, why = _score({"base": 0.45, **common_a, "figure": 0.08})
            out.append({**base, "rubric": "analyses", "source_id": f"{a['id']}:analysis",
                        "fingerprint": fingerprint("analysis", a["title"]), "score": s, "reasons": why, "data": data})
    return out


# ------------------------------------------------------------------ Opportunités (opportunities, jobs, events)

def from_opportunities(rules: dict) -> list[dict]:
    today = now().date()
    min_days = rules.get("min_days_before_deadline", 3)
    rows = db.select("opportunities", "select=id,slug,type,title,organizer,eligibility,value,location,deadline,url,description,created_at"
                     f"&status=eq.published&deadline=gte.{(today + timedelta(days=min_days)).isoformat()}&order=deadline.asc", limit=200)
    out = []
    for o in rows:
        deadline = parse_day(o.get("deadline"))
        if not deadline or not o.get("url"):
            continue
        days = (deadline - today).days
        loc = o.get("location") or ""
        s, why = _score({
            "base": 0.45,
            "deadline_window": 0.20 if 7 <= days <= 30 else 0.12 if days <= 45 else 0.05,
            "africa": 0.10 if is_africa(loc) or "afrique" in (o.get("eligibility") or "").lower() or "africa" in (o.get("eligibility") or "").lower() else 0.0,
            "francophone": 0.05 if is_francophone(loc) else 0.0,
            "value": 0.05 if o.get("value") else 0.0,
            "type": 0.05 if o.get("type") in ("Bourse", "Concours", "Hackathon", "Programme") else 0.0,
        })
        link = f"{SITE}/fr/opportunites/{o['slug']}"
        out.append({
            "rubric": "opportunites", "source_table": "opportunities", "source_id": o["id"],
            "fingerprint": fingerprint("opp", o["title"], o.get("organizer")), "title": o["title"],
            "summary": first_sentences(o.get("description"), 220), "url": link, "country": loc, "topic": o.get("type"),
            "published_at": o.get("created_at"), "deadline": o["deadline"], "score": s, "reasons": why,
            "data": {"kind": "opportunity", "title": o["title"], "type": o.get("type"), "organizer": o.get("organizer"),
                     "eligibility": first_sentences(o.get("eligibility"), 160), "value": o.get("value"), "location": loc,
                     "deadline": o["deadline"], "days_left": days, "link": link,
                     "sources": [{"name": o.get("organizer") or "Organisateur", "url": o["url"]}],
                     "facts_text": " ".join(str(o.get(k) or "") for k in ("title", "organizer", "eligibility", "value", "location", "description", "deadline"))},
        })
    return out


def _job_line(j: dict) -> dict:
    place = ", ".join(p for p in (j.get("city"), j.get("country")) if p)
    return {"title": j["title"], "company": j.get("company") or "", "place": place, "contract": j.get("contract"),
            "mode": j.get("mode"), "deadline": j.get("deadline"), "link": f"{SITE}/fr/offres/{j['slug']}", "country": j.get("country")}


def from_jobs(rules: dict) -> list[dict]:
    today = now().date()
    min_days = rules.get("min_days_before_deadline", 3)
    since = qt(now() - timedelta(days=7))
    rows = db.select("jobs", "select=id,slug,title,company,city,country,role,contract,mode,experience,deadline,skills,source_name,"
                     f"apply_url,posted_at,collected_at&status=eq.published&posted_at=gte.{since}&order=posted_at.desc", limit=300)
    valid = []
    for j in rows:
        dl = parse_day(j.get("deadline"))
        if dl and (dl - today).days < min_days:
            continue  # closes too soon: a reader could not apply in time
        valid.append(j)
    out = []
    for j in valid:
        posted = parse_dt(j.get("posted_at"))
        age_d = (now() - posted).days if posted else 99
        s, why = _score({
            "base": 0.38, "fresh": 0.15 if age_d <= 3 else 0.08 if age_d <= 5 else 0.0,
            "deadline_known": 0.08 if j.get("deadline") else 0.0,
            "francophone": 0.12 if is_francophone(j.get("country")) else 0.0,
            "company": 0.05 if j.get("company") else 0.0,
            "skills": 0.04 if len(j.get("skills") or []) >= 3 else 0.0,
        })
        line = _job_line(j)
        out.append({
            "rubric": "opportunites", "source_table": "jobs", "source_id": j["id"],
            "fingerprint": fingerprint("job", j["title"], j.get("company"), j.get("country")), "title": j["title"],
            "summary": None, "url": line["link"], "country": j.get("country"), "topic": j.get("role"),
            "published_at": j.get("posted_at"), "deadline": j.get("deadline"), "score": s, "reasons": why,
            "data": {"kind": "job", **line, "role": j.get("role"), "experience": j.get("experience"),
                     "skills": (j.get("skills") or [])[:5], "source_name": j.get("source_name"),
                     "sources": [{"name": j.get("source_name") or "Annonce d'origine", "url": j.get("apply_url")}],
                     "posted_at": j.get("posted_at"),
                     "facts_text": " ".join(str(v) for v in (j.get("title"), j.get("company"), j.get("city"), j.get("country"),
                                                            j.get("contract"), j.get("mode"), j.get("experience"), j.get("deadline"),
                                                            " ".join(j.get("skills") or [])))},
        })
    # Weekly round-up: one per ISO week, only with enough real jobs to be useful.
    if len(valid) >= 5:
        week = today.isocalendar()
        ranked = sorted(valid, key=lambda j: (not is_francophone(j.get("country")), j.get("deadline") is None, j.get("posted_at") or ""), reverse=False)
        top = [_job_line(j) for j in ranked[:9]]
        countries = Counter(j.get("country") for j in valid if j.get("country"))
        s, why = _score({"base": 0.55, "volume": min(0.2, len(valid) / 100), "francophone_share": 0.05 if sum(is_francophone(c) for c in countries.elements()) >= len(valid) / 2 else 0.0})
        out.append({
            "rubric": "opportunites", "source_table": "jobs_weekly", "source_id": f"{week.year}-W{week.week:02d}",
            "fingerprint": fingerprint("jobs-weekly", str(week.year), str(week.week)),
            "title": f"{len(valid)} offres data et IA publiées cette semaine", "summary": None, "url": f"{SITE}/fr/offres",
            "country": None, "topic": "Sélection", "published_at": now().isoformat(), "deadline": None, "score": s, "reasons": why,
            "data": {"kind": "jobs_weekly", "count": len(valid), "jobs": top, "countries": countries.most_common(5),
                     "period_from": (now() - timedelta(days=7)).date().isoformat(), "period_to": today.isoformat(),
                     "link": f"{SITE}/fr/offres", "sources": [{"name": "Offres collectées par Onnka", "url": f"{SITE}/fr/offres"}],
                     "facts_text": " ".join([str(len(valid)), *(f"{t['title']} {t['company']} {t['place']} {t.get('deadline') or ''}" for t in top),
                                             *(f"{c} {n}" for c, n in countries.most_common(5)), str(week.year), str(week.week)])},
        })
    return out


def from_events() -> list[dict]:
    start, end = now() + timedelta(days=3), now() + timedelta(days=30)
    rows = db.select("events", "select=id,slug,title,organizer,type,format,city,country,starts_at,price,url,description"
                     f"&status=eq.published&starts_at=gte.{qt(start)}&starts_at=lte.{qt(end)}&order=starts_at.asc", limit=100)
    out = []
    for e in rows:
        s, why = _score({"base": 0.45, "africa": 0.12 if is_africa(e.get("country")) else 0.0,
                         "francophone": 0.05 if is_francophone(e.get("country")) else 0.0,
                         "free": 0.05 if (e.get("price") or "").lower().startswith("gratuit") else 0.0,
                         "online": 0.03 if e.get("format") == "En ligne" else 0.0})
        link = f"{SITE}/fr/agenda/{e['slug']}"
        out.append({
            "rubric": "actualites", "source_table": "events", "source_id": e["id"],
            "fingerprint": fingerprint("event", e["title"], e.get("organizer")), "title": e["title"],
            "summary": first_sentences(e.get("description"), 200), "url": link, "country": e.get("country"), "topic": "Agenda",
            "published_at": None, "deadline": parse_dt(e.get("starts_at")).date().isoformat() if e.get("starts_at") else None,
            "score": s, "reasons": why,
            "data": {"kind": "event", "title": e["title"], "organizer": e.get("organizer"), "type": e.get("type"),
                     "format": e.get("format"), "city": e.get("city"), "country": e.get("country"), "starts_at": e.get("starts_at"),
                     "price": e.get("price"), "link": link, "sources": [{"name": e.get("organizer") or "Organisateur", "url": e.get("url")}],
                     "facts_text": " ".join(str(e.get(k) or "") for k in ("title", "organizer", "type", "format", "city", "country", "starts_at", "price", "description"))},
        })
    return out


# ------------------------------------------------------------------ Observatoire (Onnka's own figures)

def observatoire(rules: dict) -> list[dict]:
    days = rules.get("period_days", 30)
    to = now().date()
    frm = to - timedelta(days=days)
    rows = db.select("jobs", f"select=country,role,mode,skills,posted_at&status=in.(published,expired)&posted_at=gte.{frm.isoformat()}", limit=5000)
    n = len(rows)
    if n < rules.get("min_sample", 30):
        return []
    by_country = Counter(r["country"] for r in rows if r.get("country")).most_common(8)
    by_role = Counter(r["role"] for r in rows if r.get("role")).most_common(6)
    skills = Counter(s for r in rows for s in (r.get("skills") or [])).most_common(8)
    remote = sum(1 for r in rows if r.get("mode") in ("À distance", "Hybride"))
    fr = sum(1 for r in rows if is_francophone(r.get("country")))
    # One edition every two weeks at most: the key is the period end rounded to the fortnight.
    edition = f"{to.year}-{to.timetuple().tm_yday // 14:02d}"
    method = (f"Offres d'emploi data et IA collectées par Onnka entre le {frm.strftime('%d/%m/%Y')} et le {to.strftime('%d/%m/%Y')} "
              f"(n = {n}). Données propres à Onnka : elles reflètent les sources suivies, pas l'ensemble du marché.")
    base = {"period_from": frm.isoformat(), "period_to": to.isoformat(), "n": n, "method": method, "link": f"{SITE}/fr/barometre",
            "sources": [{"name": "Données Onnka (offres collectées)", "url": f"{SITE}/fr/barometre"}]}
    facts = " ".join([str(n), *(f"{k} {v}" for k, v in by_country + by_role + skills), str(remote), str(fr), frm.isoformat(), to.isoformat(),
                      frm.strftime('%d/%m/%Y'), to.strftime('%d/%m/%Y'), str(days)])
    out = []
    variants = [
        ("countries", "Où recrutent les profils data et IA ?", by_country, "pays"),
        ("roles", "Les métiers data les plus demandés", by_role, "métier"),
        ("skills", "Les compétences les plus citées dans les offres", skills, "compétence"),
    ]
    for key, title, series, unit in variants:
        if len(series) < 3:
            continue
        s, why = _score({"base": 0.55, "sample": min(0.2, n / 500), "own_data": 0.05})
        out.append({
            "rubric": "observatoire", "source_table": "observatoire", "source_id": f"{edition}:{key}",
            "fingerprint": fingerprint("obs", edition, key), "title": title, "summary": method, "url": base["link"],
            "country": None, "topic": key, "published_at": now().isoformat(), "deadline": None, "score": s, "reasons": why,
            "data": {**base, "kind": key, "title": title, "series": [[k, v] for k, v in series], "unit": unit,
                     "remote_share": round(100 * remote / n), "francophone_share": round(100 * fr / n),
                     "facts_text": facts + f" {round(100 * remote / n)} {round(100 * fr / n)}"},
        })
    return out


# ------------------------------------------------------------------ Écosystème (directory)

def ecosysteme(rules: dict) -> list[dict]:
    rows = db.select("orgs", "select=id,slug,name,kind,category,city,country,description,tags,website,verified,featured,logo_url"
                     "&status=eq.published", limit=500)
    out = []
    for o in rows:
        desc = o.get("description") or ""
        if rules.get("needs_description", True) and len(desc) < 80:
            continue
        s, why = _score({"base": 0.48, "verified": 0.08 if o.get("verified") else 0.0, "featured": 0.08 if o.get("featured") else 0.0,
                         "francophone": 0.06 if is_francophone(o.get("country")) else 0.0, "rich": 0.05 if len(desc) >= 160 else 0.0,
                         "website": 0.03 if o.get("website") else 0.0})
        link = f"{SITE}/fr/annuaire/{o['slug']}"
        out.append({
            "rubric": "ecosysteme", "source_table": "orgs", "source_id": o["id"], "fingerprint": fingerprint("org", o["name"]),
            "title": o["name"], "summary": first_sentences(desc, 220), "url": link, "country": o.get("country"), "topic": o.get("category"),
            "published_at": None, "deadline": None, "score": s, "reasons": why,
            "data": {"kind": "org", "name": o["name"], "org_kind": o.get("kind"), "category": o.get("category"), "city": o.get("city"),
                     "country": o.get("country"), "description": first_sentences(desc, 260), "tags": (o.get("tags") or [])[:4],
                     "logo_url": o.get("logo_url"), "website": o.get("website"), "link": link,
                     "sources": [{"name": "Annuaire Onnka", "url": link}] + ([{"name": o["name"], "url": o["website"]}] if o.get("website") else []),
                     "facts_text": " ".join(str(o.get(k) or "") for k in ("name", "kind", "category", "city", "country", "description", "website"))},
        })
    return out


# ------------------------------------------------------------------ diversity, duplicates and contradictions

def adjust(cands: list[dict], recent: list[dict]) -> list[dict]:
    """Penalises countries and topics published in the last 48 hours, rejects near-duplicates of recent subjects,
    and flags news whose key figures disagree with another recent article on the same story."""
    recent_titles = [r["title"] for r in recent]
    cutoff = now() - timedelta(hours=48)
    recent_48 = [r for r in recent if (parse_dt(r.get("created_at")) or now()) >= cutoff]
    for c in cands:
        reasons = dict(c["reasons"])
        if any(fuzz.token_set_ratio(c["title"], t) >= 90 for t in recent_titles):
            c["status"], c["reject_reason"] = "rejected", "Doublon d'un sujet déjà traité"
            continue
        if c.get("country") and any(r.get("country") == c["country"] and r["rubric"] == c["rubric"] for r in recent_48):
            reasons["same_country_48h"] = -0.08
        if c.get("topic") and sum(1 for r in recent_48 if r.get("topic") == c["topic"] and r["rubric"] == c["rubric"]) >= 2:
            reasons["same_topic_48h"] = -0.05
        c["reasons"] = reasons
        c["score"] = round(max(0.0, min(1.0, sum(reasons.values()))), 3)
    news = [c for c in cands if c["rubric"] == "actualites" and c["source_table"] == "articles" and c.get("status") != "rejected"]
    for i, a in enumerate(news):
        for b in news[i + 1:]:
            same_story = (a["data"].get("cluster_id") and a["data"].get("cluster_id") == b["data"].get("cluster_id")) or \
                fuzz.token_set_ratio(a["title"], b["title"]) >= 80
            fa, fb = a["data"].get("key_figure"), b["data"].get("key_figure")
            if same_story and fa and fb and fa.split()[-1] == fb.split()[-1] and fa != fb:
                for c in (a, b):
                    c["status"], c["reject_reason"] = "rejected", f"Chiffres contradictoires entre deux sources ({fa} / {fb}) : à vérifier"
    return cands


def collect(rubric_rules: dict[str, dict]) -> list[dict]:
    """All candidate subjects of the enabled rubrics, scored."""
    out: list[dict] = []
    if "actualites" in rubric_rules or "analyses" in rubric_rules:
        out += [c for c in from_articles(rubric_rules.get("actualites", {}), rubric_rules.get("analyses", {}), "analyses" in rubric_rules) if c["rubric"] in rubric_rules]
    if "actualites" in rubric_rules:
        out += from_events()
    if "opportunites" in rubric_rules:
        out += from_opportunities(rubric_rules["opportunites"]) + from_jobs(rubric_rules["opportunites"])
    if "observatoire" in rubric_rules:
        out += observatoire(rubric_rules["observatoire"])
    if "ecosysteme" in rubric_rules:
        out += ecosysteme(rubric_rules["ecosysteme"])
    for c in out:
        c.setdefault("status", "candidate")
        c["country_iso"] = iso_of(c.get("country"))
    return out
