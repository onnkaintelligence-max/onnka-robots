"""Shared helpers for the editorial engine: settings, text checks, dates in French, logging to the database."""
from __future__ import annotations

import hashlib
import logging
import os
import re
from datetime import date, datetime, timezone

from ..db import db
from ..geo import COUNTRIES, fold

log = logging.getLogger("onnka.editorial")

# Where posts link to. The onnka.africa domain is not live yet: links go to the Vercel address until it is.
SITE = os.getenv("EDITORIAL_SITE_URL", "https://onnka-site.vercel.app").rstrip("/")
SITE_LABEL = re.sub(r"^https?://", "", SITE)
SLOGAN = "La Data et l'IA en Afrique, décryptées."

RUBRICS = ("actualites", "analyses", "opportunites", "observatoire", "ecosysteme")
RUBRIC_NAMES = {
    "actualites": "Onnka Actualités",
    "analyses": "Onnka Analyses",
    "opportunites": "Onnka Opportunités",
    "observatoire": "Observatoire Onnka",
    "ecosysteme": "Onnka Écosystème",
}

# French-speaking African countries (official or widely used language), the priority market.
FRANCOPHONE = {"BJ", "BF", "CI", "GN", "ML", "NE", "SN", "TG", "CM", "CF", "TD", "CG", "CD", "GA", "GQ", "BI", "DJ", "KM",
               "MG", "MA", "TN", "DZ", "MR", "RW", "SC", "MU"}
_NAME_TO_ISO = {fold(v[0]): k for k, v in COUNTRIES.items()} | {fold(v[1]): k for k, v in COUNTRIES.items()}

MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
MONTHS_LONG = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


def iso_of(country: str | None) -> str | None:
    if not country:
        return None
    return _NAME_TO_ISO.get(fold(country))


def is_africa(country: str | None) -> bool:
    return iso_of(country) is not None


def is_francophone(country: str | None) -> bool:
    return iso_of(country) in FRANCOPHONE


def now() -> datetime:
    return datetime.now(timezone.utc)


def qt(d: datetime) -> str:
    """A timestamp safe in a PostgREST query string ('+00:00' would be read as a space)."""
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_day(v) -> date | None:
    if not v:
        return None
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    d = parse_dt(v)
    return d.date() if d else None


def fr_date(d: date | datetime | None, long: bool = False) -> str:
    if not d:
        return ""
    months = MONTHS_LONG if long else MONTHS
    return f"{d.day} {months[d.month - 1]} {d.year}"


def fingerprint(*parts: str | None) -> str:
    """Normalised key: the same story (same words, any accents/case/punctuation) gets the same key."""
    words = [w for w in fold(" ".join(p or "" for p in parts)).split() if len(w) > 2]
    return hashlib.sha1(" ".join(sorted(set(words))).encode()).hexdigest()[:20]


def pick(options: list[str], *seed: str) -> str:
    """Deterministic variety: the same post always gets the same wording, different posts get different wordings."""
    h = int(hashlib.md5("|".join(seed).encode()).hexdigest(), 16)
    return options[h % len(options)]


_NUM = re.compile(r"\d+(?:[\s .,]\d+)*")


def numbers_in(text: str) -> set[str]:
    """Numbers as written (spaces and separators removed), used to check that no figure was invented."""
    return {re.sub(r"[\s .,]", "", m) for m in _NUM.findall(text or "")}


def invented_numbers(output: str, *sources: str) -> set[str]:
    """Numbers present in `output` that appear in none of the source texts (years and day numbers included)."""
    allowed: set[str] = set()
    for s in sources:
        allowed |= numbers_in(s)
    return {n for n in numbers_in(output) if n not in allowed}


KEY_FIGURE = re.compile(
    r"(?<![\w.])(\d{1,3}(?:[\s .]\d{3})*(?:,\d+)?|\d+(?:[.,]\d+)?)\s?"
    r"(%|pour\s?cent|millions?|milliards?|Mds?|M\s?\$|\$|€|euros?|dollars?|FCFA|F\s?CFA|USD|EUR|emplois|startups|pays|entreprises|personnes|jeunes|femmes)",
    re.I,
)


def key_figure(*texts: str | None) -> tuple[str, str] | None:
    """The first striking figure with its unit, and the sentence it comes from (verbatim)."""
    for t in texts:
        if not t:
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", t):
            m = KEY_FIGURE.search(sentence)
            if m:
                value = f"{m.group(1)} {m.group(2)}".replace(" %", " %")
                if m.group(2) == "%":
                    value = f"{m.group(1)} %"
                return value.strip(), sentence.strip()
    return None


def first_sentences(text: str | None, max_chars: int) -> str:
    """Whole sentences up to max_chars (never cut a sentence in the middle)."""
    out = ""
    for s in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        if not s:
            continue
        if len(out) + len(s) + 1 > max_chars:
            break
        out = f"{out} {s}".strip()
    if not out and text:
        cut = text[:max_chars].rsplit(" ", 1)[0]
        out = cut.rstrip(",;:") + "…"
    return out


def journal(scope: str, message: str, level: str = "info", **data) -> None:
    getattr(log, "warning" if level == "warn" else level)("%s: %s", scope, message)
    try:
        db.insert("editorial_log", {"scope": scope, "message": message[:1000], "level": level, "data": data or None})
    except Exception as e:  # noqa: BLE001 — logging must never stop the engine
        log.warning("could not write editorial_log: %s", e)
