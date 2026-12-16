"""AI (Claude, or the free Gemini / Groq tiers): summaries, translations into the 6 site languages, relevance checks and news write-ups.

Every prompt forbids adding facts that are not in the source text, and every output is JSON
validated here before anything reaches the database.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from .config import LANG_NAMES, LOCALES, settings

log = logging.getLogger("onnka.ai")
_client = None

ROLES = ["Data analyst", "Data engineer", "Data scientist", "IA / ML", "Stage"]
SECTORS = ["Banque", "Assurance", "Télécoms", "Fintech", "Santé", "ONG", "Organisation internationale", "Mines", "Énergie", "Agriculture",
           "Conseil", "E-commerce", "Administration publique", "Éducation", "Industrie", "Médias", "Logistique", "Technologie", "Autre"]
NEWS_CATEGORIES = ["Politiques publiques", "Entreprises", "Recherche", "Régulation", "Formation", "Événements"]


def client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(api_key=settings.anthropic_key, max_retries=3)
    return _client


def _json(text: str) -> Any:
    m = re.search(r"\{.*\}|\[.*\]", text, re.S)
    if not m:
        raise ValueError("no JSON in model output")
    return json.loads(m.group(0))


# ---- free providers (OpenAI-compatible chat endpoints) ----
_OPENAI_COMPAT = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "groq": "https://api.groq.com/openai/v1",
}
_models: dict[str, list[str]] = {}
_exhausted: set[str] = set()  # providers that returned a daily-quota error during this run


def _models_for(name: str, key: str) -> list[str]:
    """Usable models, best first, unless one is set in the environment. Cached for the run."""
    forced = settings.gemini_model if name == "gemini" else settings.groq_model
    if forced:
        return [forced]
    if name in _models:
        return _models[name]
    import httpx

    ids: list[str] = []
    try:
        r = httpx.get(f"{_OPENAI_COMPAT[name]}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
        r.raise_for_status()
        ids = [m["id"].removeprefix("models/") for m in r.json().get("data", [])]
    except Exception as e:  # noqa: BLE001
        log.warning("could not list %s models: %s", name, e)

    def ver(i: str) -> tuple:
        return tuple(int(x) for x in re.findall(r"\d+", i))

    if name == "gemini":
        flash = sorted((i for i in ids if re.fullmatch(r"gemini-[\d.]+-flash", i)), key=ver, reverse=True)
        lite = sorted((i for i in ids if re.fullmatch(r"gemini-[\d.]+-flash-lite", i)), key=ver, reverse=True)
        choice = (flash[:2] + lite[:1]) or ["gemini-flash-latest"]
    else:
        prefs = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "openai/gpt-oss-20b"]
        choice = [p for p in prefs if p in ids] or (ids[:1] if ids else prefs[:1])
    _models[name] = choice
    log.info("%s models: %s", name, ", ".join(choice))
    return choice


def _ask_compat(name: str, key: str, prompt: str, system: str, max_tokens: int, timeout: float = 180) -> str:
    """Tries each model of the provider in turn: an overloaded model (HTTP 5xx) hands over to the next one."""
    import time

    import httpx

    last = ""
    for model in _models_for(name, key):
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        if name == "gemini":
            body["reasoning_effort"] = "low"
        for attempt in range(3):
            r = httpx.post(f"{_OPENAI_COMPAT[name]}/chat/completions", json=body,
                           headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
            if r.status_code == 429:
                text = r.text.lower()
                if any(k in text for k in ("per day", "perday", "per_day", "daily", "(rpd)", "(tpd)")):
                    last = "daily quota reached"
                    break  # this model is done for today; try the next one
                time.sleep(min(60, 15 * (attempt + 1)))  # per-minute limit: wait and retry
                continue
            if r.status_code >= 500:
                last = f"{model} unavailable ({r.status_code})"
                if attempt == 0:
                    time.sleep(4)
                    continue
                break  # still overloaded: next model
            if r.status_code == 400 and "response_format" in r.text:
                body.pop("response_format", None)
                continue
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"] or ""
    if last == "daily quota reached":
        _exhausted.add(name)
    raise RuntimeError(f"{name}: {last or 'no answer'}")


def providers() -> list[str]:
    out = []
    if settings.anthropic_key:
        out.append("claude")
    if settings.gemini_key:
        out.append("gemini")
    if settings.groq_key:
        out.append("groq")
    return [p for p in out if p not in _exhausted]


def ask(prompt: str, *, system: str, model: str | None = None, max_tokens: int = 4000, timeout: float = 180) -> Any:
    """Tries Claude, then Gemini, then Groq — whichever keys are set — until one returns valid JSON."""
    errors = []
    for name in providers():
        try:
            if name == "claude":
                resp = client().messages.create(
                    model=model or settings.model_fast,
                    max_tokens=max_tokens,
                    system=system,
                    messages=[{"role": "user", "content": prompt}],
                )
                text = "".join(getattr(b, "text", "") for b in resp.content)
            else:
                key = settings.gemini_key if name == "gemini" else settings.groq_key
                text = _ask_compat(name, key, prompt, system, max_tokens, timeout)
            return _json(text)
        except Exception as e:  # noqa: BLE001 — try the next provider
            errors.append(f"{name}: {e}")
            log.warning("AI provider %s failed: %s", name, e)
    raise RuntimeError("no AI provider available — " + "; ".join(errors) if errors else "no AI key configured")


OTHER_LANGS = [l for l in LOCALES if l != "fr"]
LANG_LIST = ", ".join(f'"{l}" ({LANG_NAMES[l]})' for l in OTHER_LANGS)

SYSTEM_EDITOR = (
    "You are an editor for Onnka Intelligence, a pan-African site about data and AI jobs and news. "
    "Rules: use ONLY facts present in the source text; never invent salaries, dates, names, numbers or requirements; "
    "if something is not stated, leave the field empty. Write plainly, without jargon. "
    "French is the reference language. Translations must be complete and natural, in the target script "
    "(Arabic in Arabic script). Keep product and tool names (Power BI, Python, SQL) as they are. Reply with JSON only."
)


def enrich_job(job: dict, text: str) -> dict | None:
    """Summary, missions, profile, sector, plus translations of all of them into the 5 other languages."""
    prompt = f"""Job ad (source: {job['source_name']}):
TITLE: {job['title']}
COMPANY: {job.get('company') or ''}
LOCATION: {job.get('city') or ''}, {job['country']}
TEXT:
\"\"\"{text[:9000]}\"\"\"

Return this JSON:
{{
  "relevant": true if this is a real job/internship whose core is data, statistics, BI, data engineering or AI/ML; false otherwise,
  "suspicious": true if it asks candidates for money or looks like a scam,
  "role": one of {json.dumps(ROLES)},
  "sector": one of {json.dumps(SECTORS)},
  "title_fr": job title in French (keep it short),
  "summary_fr": [3 short bullet sentences in French: what the job is, main tasks, key tools],
  "missions_fr": "a French paragraph (max 90 words) on the responsibilities, from the text only",
  "profile_fr": "a French paragraph (max 70 words) on the required profile, from the text only, or empty",
  "i18n": {{ for each of {LANG_LIST}: {{"title": ..., "summary": [3 items], "missions": ..., "profile": ...}} }}
}}"""
    try:
        data = ask(prompt, system=SYSTEM_EDITOR, max_tokens=5000)
    except Exception as e:  # noqa: BLE001 — network/JSON errors: the job stays pending and is retried
        log.warning("enrich_job failed for %s: %s", job.get("slug"), e)
        return None
    if not isinstance(data, dict) or not data.get("summary_fr"):
        return None
    i18n = {l: v for l, v in (data.get("i18n") or {}).items() if l in OTHER_LANGS and isinstance(v, dict) and v.get("title")}
    return {
        "relevant": bool(data.get("relevant", True)),
        "suspicious": bool(data.get("suspicious", False)),
        "role": data.get("role") if data.get("role") in ROLES else None,
        "sector": data.get("sector") if data.get("sector") in SECTORS else None,
        "title": (data.get("title_fr") or job["title"])[:200],
        "summary": [s for s in data["summary_fr"] if isinstance(s, str)][:4],
        "missions": data.get("missions_fr") or None,
        "profile": data.get("profile_fr") or None,
        "i18n": i18n,
    }


def score_news(items: list[dict]) -> list[dict]:
    """Relevance (0-1) of headlines for data/AI professionals in Africa, with category, country and the headline
    rewritten in the six site languages (for the news wire: headline + source + link, never the source's text)."""
    lines = "\n".join(f"{i}. {it['title']} — {it.get('excerpt', '')[:200]}" for i, it in enumerate(items))
    prompt = f"""For each headline, score how useful it is as NEWS for data and AI professionals in Africa.
Topics that count: AI (models, products, research, regulation), data science, data engineering, analytics and BI tools,
statistics, data protection and digital policy, data centres and cloud, data/AI jobs and skills, data/AI startups and funding.
Scoring guide: 0.8-1 = data/AI news about Africa, or a major world data/AI event (big model or product launch, major
regulation, landmark research, big acquisition); 0.6-0.7 = notable world data/AI news; 0.3-0.5 = general tech or business
news with only a loose data/AI link (fintech, telecoms, e-commerce); 0-0.2 = unrelated, tutorials, opinion pieces, adverts.
Headlines:
{lines}

For every headline with score >= 0.5, also give a short factual headline (max 110 characters, no clickbait, same facts as
the original, nothing added) in each language: "fr", "en", "ar", "pt", "es", "sw".
Return JSON: {{"items": [{{"i": index, "score": 0..1, "category": one of {json.dumps(NEWS_CATEGORIES)},
"country": French country name or "Monde" or "", "titles": {{"fr": "...", "en": "...", "ar": "...", "pt": "...", "es": "...", "sw": "..."}} }}]}}"""
    try:
        data = ask(prompt, system="You classify and translate news headlines. Reply with JSON only.", max_tokens=9000)
        if isinstance(data, list):  # some models answer with the bare list instead of {"items": [...]}
            return [x for x in data if isinstance(x, dict)]
        return [x for x in (data.get("items") or []) if isinstance(x, dict)]
    except Exception as e:  # noqa: BLE001
        log.warning("score_news failed: %s", e)
        return []


def write_article(sources: list[dict], reliability: str) -> dict | None:
    """Short news article in French from 1-3 source excerpts, plus translations. Facts only from the sources."""
    blocks = "\n\n".join(f"SOURCE {i + 1} — {s['source_name']} ({s['url']}):\nTITLE: {s['title']}\nTEXT: {s.get('excerpt', '')[:3000]}" for i, s in enumerate(sources))
    prompt = f"""Write a short news brief for Onnka from these sources only.
{blocks}

Constraints: neutral tone; no opinion; no facts beyond the sources; attribute claims ("selon …"); if sources disagree, say so.
{"Only one source: the text must say the information still needs confirmation." if reliability == "C" else ""}

Return JSON:
{{
  "title": "French headline, max 90 characters",
  "dek": "French standfirst, 1-2 sentences",
  "body": ["3 or 4 French paragraphs, 40-80 words each"],
  "key_points": ["3 short French points"],
  "category": one of {json.dumps(NEWS_CATEGORIES)},
  "country": "French country name, or 'Monde'",
  "i18n": {{ for each of {LANG_LIST}: {{"title": ..., "dek": ..., "body": [...], "key_points": [...]}} }}
}}"""
    try:
        data = ask(prompt, system=SYSTEM_EDITOR, model=settings.model_writer, max_tokens=8000)
    except Exception as e:  # noqa: BLE001
        log.warning("write_article failed: %s", e)
        return None
    if not isinstance(data, dict) or not data.get("title") or not data.get("body"):
        return None
    data["i18n"] = {l: v for l, v in (data.get("i18n") or {}).items() if l in OTHER_LANGS and isinstance(v, dict) and v.get("title")}
    return data


def translate(fields: dict[str, str | list[str]], context: str = "") -> dict[str, dict]:
    """Translates French fields into the 5 other site languages: {"en": {...}, "ar": {...}, ...}."""
    prompt = f"""Translate these French fields ({context}) into {LANG_LIST}.
Fields (JSON): {json.dumps(fields, ensure_ascii=False)}
Return JSON: {{ "<lang code>": {{ same keys, translated }} }} for every language."""
    try:
        data = ask(prompt, system=SYSTEM_EDITOR, max_tokens=4000)
    except Exception as e:  # noqa: BLE001
        log.warning("translate failed: %s", e)
        return {}
    return {l: v for l, v in data.items() if l in OTHER_LANGS and isinstance(v, dict)}


def to_french(fields: dict[str, str], context: str = "") -> dict[str, str]:
    """Source in English/Portuguese/Arabic → French reference text."""
    prompt = f"""Translate into French ({context}). Keep names and tool names. Fields: {json.dumps(fields, ensure_ascii=False)}
Return JSON with the same keys."""
    try:
        return ask(prompt, system=SYSTEM_EDITOR, max_tokens=2000)
    except Exception as e:  # noqa: BLE001
        log.warning("to_french failed: %s", e)
        return fields
