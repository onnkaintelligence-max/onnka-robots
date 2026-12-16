"""Writes a post from the facts of a subject, then adapts it to each network (length, link, hashtags, tone).

Deterministic templates first: they work without any AI and only reuse facts from the subject. An AI model
(free Gemini/Groq tiers, when keys are set) may rephrase the opening line; its output is thrown away if it contains
a number absent from the facts, if it is too long, or if it sounds like clickbait.
"""
from __future__ import annotations

import logging
import re

from ..geo import fold
from .common import (RUBRIC_NAMES, fr_date, invented_numbers, parse_day, parse_dt, pick, SITE_LABEL, first_sentences)

log = logging.getLogger("onnka.editorial.writer")

LIMITS = {"telegram": 1024, "x": 280, "linkedin": 3000, "facebook": 2000, "instagram": 2200, "tiktok": 2200, "newsletter": 4000}
TAG_LIMIT = {"x": 2, "instagram": 6, "linkedin": 3, "tiktok": 4, "facebook": 0, "telegram": 0, "newsletter": 0}
CLICKBAIT = re.compile(r"\b(incroyable|choc|choquant|vous ne croirez|hallucinant|révolutionnaire|ce que personne|secret|urgent !|à tout prix|exclusif)\b", re.I)
X_URL_LEN = 23  # X counts every link as 23 characters


def _src_line(sources: list[dict]) -> str:
    names = []
    for s in sources:
        n = (s.get("name") or "").strip()
        if n and n not in names:
            names.append(n)
    return "Source : " + ", ".join(names[:3]) if names else ""


def _deadline_text(deadline, short: bool = False) -> str:
    d = parse_day(deadline)
    if not d:
        return ""
    from .common import now
    days = (d - now().date()).days
    if short:
        return f"Clôture le {fr_date(d)}"
    return f"Date limite : {fr_date(d)} (dans {days} jours)" if days > 1 else f"Date limite : {fr_date(d)}"


def compose(item: dict) -> dict:
    """The reference post (French): headline, body paragraphs, bullet points, sources, link, template family."""
    d, kind, rubric = item["data"], item["data"].get("kind"), item["rubric"]
    seed = item["fingerprint"]
    points: list[str] = []
    if rubric == "analyses":
        headline = d["headline"]
        lead = d.get("key_figure_sentence") or d.get("dek")
        body = [lead] + ([d["dek"]] if d.get("dek") and d["dek"] != lead else [])
        points = d.get("key_points", [])[:4]
        family = "analysis"
    elif rubric == "actualites" and kind == "event":
        when = parse_dt(d.get("starts_at"))
        place = ", ".join(p for p in (d.get("city"), d.get("country")) if p) or d.get("format") or ""
        headline = f"{d['title']}" + (f", le {fr_date(when, long=True)}" if when else "")
        body = [" · ".join(p for p in (d.get("type"), d.get("format"), place, d.get("price")) if p),
                f"Organisé par {d['organizer']}." if d.get("organizer") else ""]
        family = "event"
    elif rubric == "actualites":
        headline = d["headline"]
        body = [d.get("dek") or ""]
        points = d.get("key_points", [])[:3]
        family = "news"
    elif kind == "opportunity":
        headline = f"{d['type']} : {d['title']}" if d.get("type") and d["type"].lower() not in d["title"].lower() else d["title"]
        # the deadline comes first: it is what a reader needs, and short formats keep only the first lines
        body = [_deadline_text(d.get("deadline")),
                f"Proposé par {d['organizer']}." if d.get("organizer") else "",
                f"Ce qui est offert : {d['value']}" if d.get("value") else "",
                f"Pour qui : {d['eligibility']}" if d.get("eligibility") else ""]
        family = "opportunity"
    elif kind == "job":
        lead = pick(["{c} recrute", "Offre chez {c}", "{c} cherche un profil data"], seed).format(c=d["company"]) if d.get("company") else "Offre d'emploi"
        headline = f"{lead} : {d['title']}"
        facts = [d.get("place"), d.get("contract"), d.get("mode"), d.get("experience")]
        body = [" · ".join(f for f in facts if f),
                _deadline_text(d.get("deadline")) if d.get("deadline") else f"Publiée le {fr_date(parse_dt(d.get('posted_at')))}" if d.get("posted_at") else "",
                ("Compétences citées : " + ", ".join(d["skills"]) + ".") if d.get("skills") else ""]
        family = "job"
    elif kind == "jobs_weekly":
        headline = item["title"]
        body = [pick(["Une sélection des offres de la semaine, en priorité en Afrique francophone.",
                      "Les offres data et IA repérées cette semaine, à consulter avant leur clôture."], seed)]
        points = [f"{j['title']}" + (f" ({j['company']})" if j.get("company") else "") + (f", {j['place']}" if j.get("place") else "") for j in d["jobs"][:5]]
        family = "jobs_weekly"
    elif rubric == "observatoire":
        headline = d["title"]
        total = d["n"]
        points = [f"{name} : {count} offre{'s' if count > 1 else ''} ({round(100 * count / total)} %)" for name, count in d["series"][:5]]
        body = [f"Sur {total} offres data et IA collectées par Onnka du {fr_date(parse_day(d['period_from']))} au {fr_date(parse_day(d['period_to']))}.",
                d["method"].split(". ", 1)[1] if ". " in d["method"] else ""]
        family = f"obs_{d['kind']}"
    elif rubric == "ecosysteme":
        place = ", ".join(p for p in (d.get("city"), d.get("country")) if p)
        headline = f"{d['name']}" + (f", {d['category'].lower()}" if d.get("category") else "") + (f" ({place})" if place else "")
        body = [d.get("description") or ""]
        points = []
        family = "org"
    else:
        raise ValueError(f"unknown subject kind: {rubric}/{kind}")
    return {
        "rubric": rubric, "family": family, "headline": headline.strip(), "body": [b.strip() for b in body if b and b.strip()],
        "points": [p.strip() for p in points if p and p.strip()], "sources": d.get("sources", []), "link": d.get("link") or item.get("url"),
        "source_line": _src_line(d.get("sources", [])), "facts_text": d.get("facts_text", ""), "seed": seed,
    }


def _tags(channel: dict, post: dict, item: dict) -> list[str]:
    tags = list(channel.get("hashtags") or [])
    extra = {"opportunites": ["#Emploi"], "observatoire": ["#Données"], "analyses": ["#Analyse"], "ecosysteme": ["#Startups"]}.get(post["rubric"], [])
    country = item.get("country")
    if country and len(country) < 30:
        extra.append("#" + re.sub(r"[^A-Za-z0-9]", "", fold(country).title().replace("'", "")))
    for t in extra:
        if t.lower() not in [x.lower() for x in tags]:
            tags.append(t)
    return tags[: TAG_LIMIT.get(channel["id"], 3)]


def _fit(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:·") + "…"


def adapt(post: dict, item: dict, channel: dict) -> str:
    """The text for one network. Never the same text everywhere: structure, length and link handling differ."""
    cid = channel["id"]
    h, body, points, link = post["headline"], post["body"], post["points"], post["link"]
    src = post["source_line"]
    tags = " ".join(_tags(channel, post, item))
    rubric = RUBRIC_NAMES[post["rubric"]]
    if cid == "x":
        room = 280 - X_URL_LEN - 2 - (len(tags) + 1 if tags else 0)
        lead = h if len(h) <= room else _fit(h, room)
        extra = body[0] if body and len(lead) + len(body[0]) + 2 <= room and post["family"] in ("job", "opportunity") else ""
        return "\n".join(p for p in (lead, extra, link, tags) if p)
    if cid == "telegram":
        esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        parts = [f"<b>{esc(h)}</b>", *(esc(b) for b in body[:2]), "\n".join(f"• {esc(p)}" for p in points[:4]) if points else "",
                 f'<a href="{link}">Lire sur Onnka</a>', f"<i>{esc(src)}</i>" if src else ""]
        text = "\n\n".join(p for p in parts if p)
        while len(text) > LIMITS["telegram"] and len(parts) > 3:
            parts.pop(2 if len(parts) > 4 else 1)
            text = "\n\n".join(p for p in parts if p)
        return text
    if cid == "linkedin":
        hook = post.get("hook") or h
        bullet = "\n".join(f"▪ {p}" for p in points[:5])
        parts = [hook, *(b for b in body if b != hook), bullet, src, f"Tous les détails sur Onnka : {link}", tags]
        return _fit("\n\n".join(p for p in parts if p), LIMITS["linkedin"])
    if cid == "facebook":
        parts = [h, *body[:2], "\n".join(f"• {p}" for p in points[:4]), src, link]
        return _fit("\n\n".join(p for p in parts if p), LIMITS["facebook"])
    if cid == "instagram":
        hook = post.get("hook") or h
        bullet = "\n".join(f"• {p}" for p in points[:5])
        where = f"À retrouver sur {SITE_LABEL} ({rubric})."
        parts = [hook, *(b for b in body[:2] if b != hook), bullet, src, where, tags]
        return _fit("\n\n".join(p for p in parts if p), LIMITS["instagram"])
    if cid == "tiktok":
        parts = [_fit(h, 150), first_sentences(" ".join(body), 300), src, f"Plus d'infos : {SITE_LABEL}", tags]
        return _fit("\n\n".join(p for p in parts if p), LIMITS["tiktok"])
    if cid == "newsletter":
        return "\n\n".join(p for p in (h, *body, "\n".join(f"- {p}" for p in points), src, link) if p)
    return _fit("\n\n".join(p for p in (h, *body, link) if p), 1500)


def polish(post: dict, budget: list[int]) -> str | None:
    """Optional AI rewrite of the opening line (LinkedIn, Instagram). Returns None when not possible or not safe."""
    from .. import ai

    if budget[0] <= 0 or not ai.providers() or post["family"] in ("job", "jobs_weekly", "opportunity") or post["rubric"] == "observatoire":
        return None
    budget[0] -= 1
    facts = "\n".join([post["headline"], *post["body"], *post["points"]])
    try:
        out = ai.ask(
            "Écris UNE phrase d'accroche en français (au plus 200 caractères) pour présenter ce sujet sur LinkedIn à des "
            "professionnels africains de la data et de l'IA. Ton journalistique, précis, sans exagération, sans emoji, sans "
            "question rhétorique. N'utilise QUE les faits ci-dessous, aucun chiffre ni nom absent du texte.\n\n"
            f"FAITS :\n{facts}\n\nRéponds en JSON : {{\"hook\": \"...\"}}",
            system="Tu es secrétaire de rédaction pour Onnka Intelligence. Tu n'inventes jamais rien. Réponds en JSON uniquement.",
            max_tokens=300,
            timeout=25,
        )
        hook = (out or {}).get("hook", "").strip().strip('"')
    except Exception as e:  # noqa: BLE001 — optional step: after one failure, no more attempts in this run
        log.info("polish skipped: %s", e)
        budget[0] = 0
        return None
    if not hook or len(hook) > 220 or CLICKBAIT.search(hook) or invented_numbers(hook, facts) or hook.endswith("?"):
        return None
    return hook
