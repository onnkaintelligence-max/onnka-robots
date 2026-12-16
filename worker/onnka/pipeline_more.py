"""Opportunities, events, videos, alerts, barometer, housekeeping."""
from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from rapidfuzz import fuzz

from . import ai
from .collectors import devpost_hackathons, jsonld_events, kaggle_competitions, page_excerpt, rss_entries, youtube_uploads, zindi_competitions
from .config import settings
from .db import db
from .geo import country_name, find_city, find_country, fold
from .normalize import fingerprint, make_slug, parse_date
from .publish import html_escape, revalidate, telegram

log = logging.getLogger("onnka.more")

TOPIC = re.compile(r"data|donnees|machine learning|artificial intelligence|intelligence artificielle|\bai\b|\bia\b|statistic|digital|numerique|tech|computer|informatique|stem|science")
TYPE_RULES = [("Hackathon", r"hackathon"), ("Concours", r"competition|challenge|prize|award|concours|prix"),
              ("Bourse", r"scholarship|bourse|fellowship for (master|phd)|master|phd|doctoral"),
              ("Financement", r"grant|funding|fund|financement|subvention|call for proposals|appel a projets"),
              ("Programme", r"fellowship|accelerator|incubator|program|programme|bootcamp|mentorship")]
DEADLINE_RX = re.compile(r"(?:deadline|date limite|closing date|apply by|due date)[^:\n]{0,20}[:\-–]?\s*([A-Za-zéû0-9 ,/.-]{6,40})", re.I)


def _type(text: str) -> str | None:
    t = fold(text)
    for name, rx in TYPE_RULES:
        if re.search(rx, t):
            return name
    return None


def _deadline(text: str) -> date | None:
    m = DEADLINE_RX.search(text or "")
    if not m:
        return None
    from dateutil import parser

    try:
        d = parser.parse(m.group(1), fuzzy=True, dayfirst=True, default=datetime(date.today().year, 1, 1)).date()
    except (ValueError, OverflowError):
        return None
    return d if date.today() <= d <= date.today() + timedelta(days=400) else None


def _valid_deadline(v) -> date | None:
    d = parse_date(v) if v else None
    d = d.date() if isinstance(d, datetime) else d
    return d if d and date.today() <= d <= date.today() + timedelta(days=400) else None


def opportunity_candidates(sources: list[dict]) -> list[dict]:
    rows = []
    for src in sources:
        if not src.get("active", True) or src["method"] != "rss":
            continue
        for e in rss_entries(src["url"], 50):
            text = f"{e['title']} {e['excerpt']} {e['content']}"
            if not TOPIC.search(fold(text)):
                continue
            rows.append({"src": src, "title": e["title"], "url": e["url"], "type": _type(e["title"] + " " + e["excerpt"]), "deadline": _deadline(text),
                         "text": text[:2500], "image": e["image"]})
    for c in zindi_competitions():
        rows.append({"src": {"id": "zindi", "name": "Zindi"}, "title": c["title"], "url": c["url"], "type": "Concours", "deadline": _valid_deadline(c["deadline"]),
                     "text": f"Data science competition on Zindi (Africa). {c['description']} Prize: {c['reward']}", "organizer": c["organizer"],
                     "location": "En ligne", "trusted": True})
    for h in devpost_hackathons():
        rows.append({"src": {"id": "devpost", "name": "Devpost"}, "title": h["title"], "url": h["url"], "type": "Hackathon", "deadline": _valid_deadline(h["deadline"]),
                     "text": f"Hackathon. Themes: {h['description']}. Prizes: {h['reward']}. Location: {h['location']}", "organizer": h["organizer"], "needs_page": True})
    for c in kaggle_competitions():
        rows.append({"src": {"id": "kaggle", "name": "Kaggle"}, "title": c["title"], "url": c["url"], "type": "Concours", "deadline": _valid_deadline(c["deadline"]),
                     "text": f"{c.get('description') or ''} Reward: {c.get('reward') or ''}", "organizer": c["organizer"], "location": "En ligne"})
    return rows


def _skip(r: dict, reason: str) -> None:
    """Remembers a link that was read and set aside, so the AI does not read it again at every run."""
    fp = "seen-" + fingerprint(r["url"], "", "")
    db.insert("opportunities", {"slug": fp, "fingerprint": fp, "status": "rejected", "type": r.get("type") or "Programme", "title": (r["title"] or "?")[:200],
                                "organizer": r["src"]["name"], "deadline": date.today().isoformat(), "url": r["url"], "description": reason,
                                "source_id": r["src"]["id"] if r["src"]["id"] not in ("kaggle",) else None},
              upsert_on="fingerprint", ignore_duplicates=True)


def opportunities(sources: list[dict], max_ai: int = 30) -> dict:
    rows = opportunity_candidates(sources)
    seen_urls = db.existing("opportunities", "url", [r["url"] for r in rows])
    rows = [r for r in rows if r["url"] not in seen_urls]
    rows = list({r["url"]: r for r in rows}.values())
    # Competitions with a known deadline first, then the rest.
    rows.sort(key=lambda r: (not r.get("trusted"), r["deadline"] is None))
    known_titles = [o["title"] for o in db.select("opportunities", f"select=title&status=eq.published&deadline=gte.{date.today().isoformat()}", limit=1000)]
    added = checked = 0
    for r in rows:
        if checked >= max_ai:
            break
        if not settings.ai_ready:  # without AI, only what the feed states clearly
            if not (r["type"] and r["deadline"]):
                continue
            data = {"title": r["title"], "description": r["text"][:900], "type": r["type"]}
        else:
            checked += 1
            text = r["text"]
            if r["deadline"] is None or r.get("needs_page"):
                text = f"{text}\nPage: {page_excerpt(r['url'], 3500)}"
            try:
                data = ai.ask(
                    f"""Opportunity (from {r['src']['name']}): {r['title']}\nURL: {r['url']}\nText: {text[:5000]}\n
Return JSON in French, facts from the text only: {{"title": short French title, "organizer": organisation name or "",
"type": one of "Bourse", "Financement", "Concours", "Hackathon", "Programme" (fellowship, training, accelerator),
"deadline": application deadline as YYYY-MM-DD if the text states one, else "",
"eligibility": who can apply (1 sentence), "value": what is offered (amount or benefit, short) or "", "location": country/city or "En ligne",
"description": 2-3 French sentences, "how_to_apply": [up to 3 short French steps],
"africa_ok": true if people living in Africa are eligible (false if restricted to other countries),
"data_ai": true only if data, AI, computing or statistics is the MAIN subject (false for e.g. humanities, arts, design, general MBA,
a PhD open to any discipline, or a job vacancy / internship list)}}""",
                    system=ai.SYSTEM_EDITOR,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("opportunity AI step failed: %s", e)
                continue
        if not isinstance(data, dict) or not data.get("title"):
            continue
        deadline = r["deadline"] or _valid_deadline(data.get("deadline"))
        if data.get("africa_ok") is False or data.get("data_ai") is False or not deadline:
            _skip(r, "hors sujet, pas ouvert à l'Afrique ou sans date limite")
            continue
        # The same call is often relayed by several sites: keep the first one only.
        if any(fuzz.token_set_ratio(data["title"], t) >= 88 for t in known_titles):
            _skip(r, "doublon")
            continue
        known_titles.append(data["title"])
        fr = {k: data.get(k) or "" for k in ("title", "eligibility", "value", "description")}
        how = [s for s in data.get("how_to_apply", []) if isinstance(s, str)][:3]
        kind = data.get("type") if data.get("type") in ("Bourse", "Financement", "Concours", "Hackathon", "Programme") else (r.get("type") or "Programme")
        i18n = ai.translate({**fr, "how_to_apply": how}, "scholarship / competition listing") if settings.ai_ready else {}
        fp = fingerprint(r["title"], r["src"]["name"], deadline.isoformat())
        db.insert("opportunities", {
            "slug": f"{make_slug(fr['title'])}-{fp[:6]}", "fingerprint": fp, "status": "published", "type": kind, "title": fr["title"][:200],
            "organizer": (data.get("organizer") or r.get("organizer") or r["src"]["name"])[:160], "eligibility": fr["eligibility"], "value": fr["value"],
            "location": data.get("location") or r.get("location") or "En ligne", "deadline": deadline.isoformat(), "url": r["url"], "image_url": None,
            "description": fr["description"], "how_to_apply": how, "source_id": r["src"]["id"] if r["src"]["id"] != "kaggle" else None, "i18n": i18n,
        }, upsert_on="fingerprint", ignore_duplicates=True)
        added += 1
    if added:
        revalidate(["content", "opportunities"])
    return {"found": len(rows) + len(seen_urls), "new": len(rows), "checked": checked, "added": added}


EVENT_TOPIC = re.compile(r"\bdata\b|donnees|machine learning|artificial intelligence|intelligence artificielle|\bai\b|\bia\b|analytics|statisti|deep learning|\bllms?\b|gen ?ai|python|hackathon|\bml\b")


def events(sources: list[dict]) -> dict:
    added = 0
    for src in sources:
        if not src.get("active", True):
            continue
        for ev in jsonld_events(src):
            text = f"{ev['title']} {ev['description']}"
            if not EVENT_TOPIC.search(fold(text)):  # city calendars list everything: keep data and AI events only
                continue
            ev["organizer"] = ", ".join(dict.fromkeys(x.strip() for x in (ev["organizer"] or "").split(",") if x.strip())) or src["name"]
            start = parse_date(ev["starts_at"])
            if not start or start < datetime.now(timezone.utc):
                continue
            iso = find_country(ev.get("address"), ev.get("city"))
            if not ev["online"] and not iso:
                continue  # in-person events outside Africa are skipped
            fp = fingerprint(ev["title"], ev["organizer"], start.date().isoformat())
            if db.existing("events", "fingerprint", [fp]):
                continue
            # Same event listed twice (organizer written differently): same title on the same day.
            day = start.date().isoformat()
            same_day = db.select("events", f"select=title&starts_at=gte.{day}T00:00:00Z&starts_at=lte.{day}T23:59:59Z&status=eq.published", limit=50)
            if any(fold(x.get("title") or "") == fold(ev["title"]) for x in same_day):
                continue
            title, desc, i18n = ev["title"], ev["description"][:900], {}
            if settings.ai_ready:
                fr = ai.to_french({"title": title, "description": desc}, "event listing")
                title, desc = fr.get("title", title), fr.get("description", desc)
                i18n = ai.translate({"title": title, "description": desc}, "event listing")
            kind = "Webinaire" if ev["online"] and re.search(r"webinar|webinaire", fold(text)) else "Atelier" if re.search(r"workshop|atelier|bootcamp", fold(text)) else "Meetup" if re.search(r"meetup|community", fold(text)) else "Conférence"
            db.insert("events", {
                "slug": f"{make_slug(title)}-{fp[:6]}", "fingerprint": fp, "status": "published", "title": title[:200], "organizer": ev["organizer"][:160],
                "type": kind, "format": "En ligne" if ev["online"] else "Présentiel", "city": find_city(ev.get("address")) or ev.get("city"),
                "country": country_name(iso) if iso else None, "starts_at": start.isoformat(), "price": "Gratuit" if ev["free"] else "Payant",
                "url": ev["url"], "image_url": None, "description": desc, "source_id": src["id"], "i18n": i18n,
            }, upsert_on="fingerprint", ignore_duplicates=True)
            added += 1
    if added:
        revalidate(["content", "events"])
    return {"added": added, "from_news": events_from_news()}


EVENT_WORDS = re.compile(r"sommet|summit|conference|forum|salon|hackathon|webinaire|webinar|atelier|workshop|meetup|festival|expo|indabax|devfest|bootcamp|journees|days\b|semaine|week\b|edition")
EVENT_TYPES = ("Conférence", "Atelier", "Meetup", "Webinaire")


def events_from_news(days: int = 30, max_ai: int = 25) -> dict:
    """Upcoming events announced in the news the site has already published (conferences, hackathons, workshops).
    Each article is read once; the event links to its official page when the article gives it, otherwise to the source article."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")  # no "+00:00": a "+" in a URL reads as a space
    arts = db.select("articles", f"select=id,slug,title,dek,body,category,country,sources&status=eq.published&published_at=gte.{since}&order=published_at.desc", limit=400)
    arts = [a for a in arts if a.get("category") == "Événements" or EVENT_WORDS.search(fold(f"{a['title']} {a.get('dek') or ''}"))]
    seen = db.existing("events", "fingerprint", [f"news-{a['id']}" for a in arts])
    arts = [a for a in arts if f"news-{a['id']}" not in seen]
    added = checked = 0
    for a in arts:
        if not settings.ai_ready or checked >= max_ai:
            break
        checked += 1
        srcs = a.get("sources") or []
        src_url = next((s.get("url") for s in srcs if isinstance(s, dict) and s.get("url")), None)
        marker = {"slug": f"news-{a['id']}", "fingerprint": f"news-{a['id']}", "status": "rejected", "title": a["title"][:200], "organizer": "Onnka",
                  "url": src_url or f"https://onnka-site.vercel.app/fr/actualite/{a['slug']}"}
        text = f"{a['title']}\n{a.get('dek') or ''}\n" + "\n".join(a.get("body") or [])
        try:
            d = ai.ask(
                f"""News article (published recently):\n{text[:5000]}\nSource: {src_url or ''}\nToday: {date.today().isoformat()}\n
Does it announce a FUTURE event about data, AI or digital technology (conference, summit, forum, trade show, hackathon, workshop, training camp, webinar)
whose start date is stated? Facts from the text only, no guessing. JSON: {{"is_upcoming_event": true/false, "name": official event name,
"start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD" or "", "city": "", "country": country name in French or "", "online": true/false,
"organizer": "", "official_url": the event's own website if written in the text, else "", "kind": "Conférence" | "Atelier" | "Meetup" | "Webinaire",
"free": true/false/null, "description": 2 French sentences: what it is, who it is for, dates and place}}""",
                system=ai.SYSTEM_EDITOR, max_tokens=700,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("event extraction failed: %s", e)
            continue
        start = parse_date(d.get("start_date")) if isinstance(d, dict) and d.get("is_upcoming_event") else None
        iso = find_country(d.get("country"), d.get("city")) if start else None
        if not start or start < datetime.now(timezone.utc) or start > datetime.now(timezone.utc) + timedelta(days=400) or not (iso or d.get("online")):
            db.insert("events", marker, upsert_on="fingerprint", ignore_duplicates=True)
            continue
        fp = fingerprint(d.get("name") or a["title"], "", start.date().isoformat())
        if db.existing("events", "fingerprint", [fp]) or any(fuzz.token_set_ratio(d.get("name") or "", e["title"]) >= 90 for e in db.select(
                "events", f"select=title&status=eq.published&starts_at=gte.{(start - timedelta(days=3)).strftime('%Y-%m-%dT%H:%M:%SZ')}&starts_at=lte.{(start + timedelta(days=3)).strftime('%Y-%m-%dT%H:%M:%SZ')}", limit=50)):
            db.insert("events", marker, upsert_on="fingerprint", ignore_duplicates=True)
            continue
        url = d.get("official_url") if (d.get("official_url") or "").startswith("http") and d["official_url"] in text else (src_url or marker["url"])
        title, desc = (d.get("name") or a["title"])[:200], d.get("description") or a.get("dek") or ""
        i18n = ai.translate({"title": title, "description": desc}, "event listing")
        db.insert("events", {
            "slug": f"{make_slug(title)}-{fp[:6]}", "fingerprint": fp, "status": "published", "title": title, "organizer": (d.get("organizer") or "")[:160] or "Non précisé",
            "type": d.get("kind") if d.get("kind") in EVENT_TYPES else "Conférence", "format": "En ligne" if d.get("online") and not iso else "Présentiel",
            "city": d.get("city") or None, "country": country_name(iso) if iso else None, "starts_at": start.isoformat(),
            "price": "Gratuit" if d.get("free") is True else "Payant" if d.get("free") is False else "Prix non communiqué",
            "url": url, "image_url": None, "description": desc, "source_id": None, "i18n": i18n,
        }, upsert_on="fingerprint", ignore_duplicates=True)
        db.insert("events", marker, upsert_on="fingerprint", ignore_duplicates=True)
        added += 1
    if added:
        revalidate(["content", "events"])
    return {"articles": len(arts), "checked": checked, "added": added}


def videos(channels: list[dict]) -> dict:
    rows = []
    for ch in channels:
        rows += [{**v, "topic": ch.get("topic"), "status": "published"} for v in youtube_uploads(ch["channel_id"], 3)]
    if rows:
        db.insert("videos", rows, upsert_on="youtube_id", ignore_duplicates=True)
        revalidate(["content", "videos"])
    return {"videos": len(rows)}


# ------------------------------------------------------------------ alerts

EMAIL_TEXT = {
    "fr": ("Vos nouvelles offres Data & IA", "{n} nouvelle(s) offre(s) correspondent à vos alertes.", "Voir l'offre", "Se désinscrire"),
    "en": ("Your new Data & AI jobs", "{n} new job(s) match your alerts.", "See the job", "Unsubscribe"),
    "ar": ("وظائفك الجديدة في البيانات والذكاء الاصطناعي", "{n} وظيفة جديدة تطابق تنبيهاتك.", "عرض الوظيفة", "إلغاء الاشتراك"),
    "pt": ("As suas novas ofertas de Dados e IA", "{n} nova(s) oferta(s) correspondem aos seus alertas.", "Ver a oferta", "Cancelar subscrição"),
    "es": ("Tus nuevas ofertas de datos e IA", "{n} nueva(s) oferta(s) coinciden con tus alertas.", "Ver la oferta", "Darse de baja"),
    "sw": ("Nafasi zako mpya za Data na AI", "Nafasi {n} mpya zinalingana na arifa zako.", "Tazama nafasi", "Jiondoe"),
}
SLUG = {"fr": "offres", "en": "jobs", "ar": "jobs", "pt": "empregos", "es": "empleos", "sw": "kazi"}


def alerts() -> dict:
    """Daily digest by e-mail (Resend) or Telegram, in each subscriber's language, only for new matching jobs."""
    subs = db.select("subscribers", "select=*&confirmed_at=not.is.null&unsubscribed_at=is.null", limit=50000)
    since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")  # no '+' in URLs
    jobs = db.select("jobs", f"select=id,slug,title,company,city,country,region,role,contract,mode,i18n&status=eq.published&collected_at=gte.{since}", limit=2000)
    sent = 0
    from .net import client

    for s in subs:
        if "Offres d'emploi" not in (s.get("topics") or []) and "newsletter" not in (s.get("topics") or []):
            continue
        area = s.get("area") or ""
        mine = [j for j in jobs if (not s.get("roles") or j["role"] in s["roles"] or ("BI" in s["roles"] and j["role"] == "Data analyst"))
                and (not area or area == "Toute l'Afrique" or area in (j["region"], j["country"]))]
        if not mine:
            continue
        done = {d["item_id"] for d in db.select("alert_deliveries", f"select=item_id&subscriber_id=eq.{s['id']}&item_type=eq.job&sent_at=gte.{since}")}
        mine = [j for j in mine if j["id"] not in done][:15]
        if not mine:
            continue
        loc = s.get("locale") if s.get("locale") in EMAIL_TEXT else "fr"
        subject, intro, cta, unsub = EMAIL_TEXT[loc]
        title = lambda j: (j.get("i18n") or {}).get(loc, {}).get("title") or j["title"]  # noqa: E731
        url = lambda j: f"{settings.site_url}/{loc}/{SLUG[loc]}/{j['slug']}"  # noqa: E731
        ok = False
        if s.get("channel") == "telegram" and s.get("telegram_chat_id"):
            ok = telegram("\n\n".join(f"💼 <b>{html_escape(title(j))}</b> · {html_escape(j.get('city') or j['country'])}\n{url(j)}" for j in mine), s["telegram_chat_id"], preview=False)
        elif settings.resend_key and not settings.dry_run:
            items = "".join(f'<li style="margin:0 0 14px"><a href="{url(j)}" style="color:#014218;font-weight:bold">{html_escape(title(j))}</a><br><span style="color:#5a6b5f">{html_escape(j.get("company") or "")} · {html_escape(j.get("city") or "")} {html_escape(j["country"])}</span></li>' for j in mine)
            unsub_url = f"{settings.site_url}/api/unsubscribe?token={s['unsubscribe_token']}"
            html = f'<div style="font-family:Arial;max-width:560px;margin:auto;color:#0e1a12" dir="{"rtl" if loc == "ar" else "ltr"}"><h2 style="color:#014218">{subject}</h2><p>{intro.format(n=len(mine))}</p><ul style="padding-left:18px">{items}</ul><p style="font-size:12px;color:#5a6b5f"><a href="{unsub_url}">{unsub}</a></p></div>'
            r = client.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {settings.resend_key}"}, json={
                "from": settings.email_from, "to": [s["email"]], "subject": f"{subject} ({len(mine)})", "html": html,
                "headers": {"List-Unsubscribe": f"<{unsub_url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
            })
            ok = r.status_code < 400
        if ok:
            db.insert("alert_deliveries", [{"subscriber_id": s["id"], "item_type": "job", "item_id": j["id"]} for j in mine], upsert_on="subscriber_id,item_type,item_id", ignore_duplicates=True)
            db.update("subscribers", f"id=eq.{s['id']}", {"last_sent_at": datetime.now(timezone.utc)})
            sent += 1
    return {"subscribers": len(subs), "sent": sent}


# ------------------------------------------------------------------ barometer

THRESHOLD = 30


def barometer(period: str | None = None) -> dict:
    """Monthly barometer (previous month by default). Countries below 30 jobs are not shown."""
    today = date.today()
    first = date(today.year, today.month, 1)
    start = (first - timedelta(days=1)).replace(day=1) if not period else date.fromisoformat(f"{period}-01")
    end = (start + timedelta(days=32)).replace(day=1)
    period = start.strftime("%Y-%m")
    jobs = db.select("jobs", f"select=country,role,mode,skills,posted_at,deadline&status=in.(published,expired)&posted_at=gte.{start}&posted_at=lt.{end}", limit=100000)
    if not jobs:
        return {"period": period, "jobs": 0}
    total = len(jobs)
    countries = Counter(j["country"] for j in jobs)
    shown = {c: n for c, n in countries.items() if n >= THRESHOLD}
    roles = Counter(j["role"] for j in jobs)
    skills = Counter(s for j in jobs for s in (j.get("skills") or []))
    windows = [(date.fromisoformat(j["deadline"]) - date.fromisoformat(j["posted_at"][:10])).days for j in jobs if j.get("deadline")]
    prev = db.select("barometer", "select=total_jobs&order=period.desc", limit=1)
    history = db.select("barometer", f"select=period,total_jobs&period=neq.{period}&order=period.desc", limit=11)
    row = {
        "period": period, "published": True, "published_at": datetime.now(timezone.utc).isoformat(), "total_jobs": total,
        "change_pct": round((total - prev[0]["total_jobs"]) / prev[0]["total_jobs"] * 100, 1) if prev and prev[0]["total_jobs"] else None,
        "countries_over_threshold": len(shown),
        "remote_share": round(sum(1 for j in jobs if j["mode"] == "À distance") / total, 3),
        "avg_window_days": round(sum(windows) / len(windows), 1) if windows else 0,
        "by_month": sorted([{"month": h["period"], "jobs": h["total_jobs"]} for h in history] + [{"month": period, "jobs": total}], key=lambda x: x["month"]),
        "by_country": [{"country": c, "share": round(n / total, 4)} for c, n in sorted(shown.items(), key=lambda kv: -kv[1])],
        "by_role": [{"role": r, "share": round(n / total, 4)} for r, n in roles.most_common()],
        "top_skills": [{"skill": s, "count": n} for s, n in skills.most_common(20)],
    }
    db.insert("barometer", row, upsert_on="period")
    revalidate(["content", "barometer"])
    return {"period": period, "jobs": total, "countries": len(shown)}


def housekeeping() -> dict:
    db.rpc("expire_old_items")
    old = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        db.delete("news_wire", f"published_at=lt.{old}")  # the wire keeps 45 days of headlines
    except Exception as e:  # noqa: BLE001
        log.warning("news_wire cleanup failed: %s", e)
    revalidate(["content"])
    return {"ok": True}
