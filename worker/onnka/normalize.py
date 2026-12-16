"""Turns raw items from any source into clean, comparable records."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from slugify import slugify

from .geo import COUNTRIES, city_country, country_name, find_city, find_country, fold, region_of

# ------------------------------------------------------------------ relevance
# A job is kept only if its title (or, failing that, the start of its text) matches one of these families.
ROLE_RULES: list[tuple[str, list[str]]] = [
    ("Stage", [r"\bstage\b", r"\bstagiaire\b", r"\bintern(ship)?\b", r"\btrainee\b", r"\bpasantia\b", r"\bestagi"]),
    ("IA / ML", [r"machine learning", r"\bml\b", r"\bmlops\b", r"\bai\b", r"\bia\b", r"intelligence artificielle", r"artificial intelligence",
                 r"deep learning", r"\bnlp\b", r"computer vision", r"vision par ordinateur", r"\bllm\b", r"gen ?ai", r"ia generative",
                 r"generative ai", r"prompt engineer", r"ai engineer", r"ingenieur ia"]),
    ("Data engineer", [r"data engineer", r"ingenieur (de |des )?donnees", r"ingenieur data", r"\betl\b", r"big data", r"analytics engineer",
                       r"data architect", r"architecte (de |des )?donnees", r"data platform", r"dataops", r"data warehouse", r"ingeniero de datos",
                       r"engenheiro de dados"]),
    ("Data scientist", [r"data scien", r"scientifique (de |des )?donnees", r"statisticien", r"statistician", r"econometr", r"quantitative analyst",
                        r"cientifico de datos", r"cientista de dados", r"actuar"]),
    ("Data analyst", [r"data analyst", r"analyste (de |des )?donnees", r"analyste data", r"business intelligence", r"\bbi\b", r"power ?bi",
                      r"reporting analyst", r"analytics", r"data officer", r"charge(e)? d'etudes statistiques", r"data manager", r"gestionnaire (de |des )?donnees",
                      r"monitoring.{0,20}evaluation.{0,20}data", r"\bm&e\b.*data", r"data quality", r"analista de datos", r"analista de dados", r"\bdata\b.*analys"]),
]
_COMPILED = [(role, [re.compile(p) for p in pats]) for role, pats in ROLE_RULES]

# Words that disqualify a match (data entry clerks, "data" in unrelated senses).
EXCLUDE = re.compile(r"data entry|saisie|telecom data bundle|data center technician|cabling|call center|centre d'appel|sales rep|commercial terrain")


def classify_role(title: str, text: str = "") -> str | None:
    t = fold(title)
    if EXCLUDE.search(t):
        return None
    for role, pats in _COMPILED:
        if any(p.search(t) for p in pats):
            if role == "Stage":
                # an internship that is also a data role stays an internship, otherwise it is not relevant
                rest = fold(f"{title} {text[:400]}")
                return "Stage" if any(p.search(rest) for r, ps in _COMPILED if r != "Stage" for p in ps) else None
            return role
    return None


# ------------------------------------------------------------------ fields
SKILLS = [
    "SQL", "Python", "R", "Excel", "Power BI", "Tableau", "Looker", "Qlik", "Spark", "Airflow", "dbt", "Kafka", "Hadoop", "Databricks",
    "Snowflake", "BigQuery", "Azure", "AWS", "GCP", "Docker", "Kubernetes", "Git", "TensorFlow", "PyTorch", "scikit-learn", "pandas",
    "NLP", "LLM", "MLOps", "SAS", "SPSS", "Stata", "PostgreSQL", "MongoDB", "Java", "Scala", "ETL", "Power Query", "DAX", "LangChain",
]
_SKILL_RX = {s: re.compile(rf"(?<![\w]){re.escape(s.lower())}(?![\w])") for s in SKILLS}


def extract_skills(text: str, limit: int = 10) -> list[str]:
    t = (text or "").lower()
    found = [s for s, rx in _SKILL_RX.items() if rx.search(t)]
    if "R" in found and not re.search(r"(?<![\w])r(?: |,|/|\)| programming| language| studio)", t):
        found.remove("R")
    return found[:limit]


def detect_contract(*texts: str | None) -> str:
    t = fold(" ".join(x or "" for x in texts))
    if re.search(r"\b(stage|intern(ship)?|stagiaire|trainee)\b", t):
        return "Stage"
    if re.search(r"\b(consultan|freelance|independant|contractor|short.term consult)", t):
        return "Consultance"
    if re.search(r"\b(cdd|fixed.term|temporary|temporaire|contrat a duree determinee|\d+ (mois|months?) contract)\b", t):
        return "CDD"
    return "CDI"


def detect_mode(*texts: str | None) -> str:
    t = fold(" ".join(x or "" for x in texts))
    if re.search(r"\b(hybrid|hybride)\b", t):
        return "Hybride"
    if re.search(r"\b(remote|teletravail|a distance|home.based|work from home|full remote|remoto)\b", t):
        return "À distance"
    return "Sur place"


def detect_experience(text: str | None, contract: str) -> str | None:
    if contract == "Stage":
        return "Stage, débutant"
    t = fold(text or "")
    m = re.search(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:ans|annees|years?|yrs)", t)
    if not m:
        if re.search(r"\b(senior|lead|principal|head of|chef de|manager)\b", t):
            return "Senior (7 ans et plus)"
        if re.search(r"\b(junior|debutant|entry.level|graduate)\b", t):
            return "Junior (1 à 3 ans)"
        return None
    years = int(m.group(1))
    if years < 1:
        return "Stage, débutant"
    if years <= 3:
        return "Junior (1 à 3 ans)"
    if years <= 7:
        return "Confirmé (3 à 7 ans)"
    return "Senior (7 ans et plus)"


def make_slug(*parts: str | None) -> str:
    base = slugify(" ".join(p for p in parts if p), max_length=80, word_boundary=True)
    return base or hashlib.md5(" ".join(p or "" for p in parts).encode()).hexdigest()[:10]


def fingerprint(title: str, company: str | None, city_or_country: str | None) -> str:
    """Same job seen on several sites → same fingerprint (ignores gender markers, seniority words, punctuation)."""
    noise = {"hf", "fh", "mf", "wm", "senior", "junior", "sr", "jr", "of", "de", "du", "des", "la", "le", "the", "and", "et", "en", "in"}
    words = {w for w in re.findall(r"[a-z0-9]+", fold(title)) if len(w) > 1 and w not in noise}
    words -= set(fold(city_or_country or "").split())
    key = " ".join(sorted(words)) + "|" + fold(company or "") + "|" + fold(city_or_country or "")
    return hashlib.sha1(key.encode()).hexdigest()


def parse_date(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=timezone.utc)
    try:
        from dateutil import parser

        d = parser.parse(str(v))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, TypeError):
        return None


def clean_text(html_or_text: str | None, limit: int = 20000) -> str:
    if not html_or_text:
        return ""
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_or_text)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    import html

    s = html.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()[:limit]


# ------------------------------------------------------------------ job record
@dataclass
class RawJob:
    title: str
    url: str
    source_id: str
    source_name: str
    description: str = ""
    company: str | None = None
    location: str | None = None
    country_hint: str | None = None
    posted_at: object = None
    deadline: object = None
    apply_url: str | None = None
    employment_type: str | None = None
    remote: bool | None = None
    logo_url: str | None = None
    salary: dict | None = None
    language: str | None = None
    extra: dict = field(default_factory=dict)


def normalize_job(raw: RawJob) -> dict | None:
    """Returns a row for the `jobs` table, or None when the job is out of scope (not data/AI, not in Africa, expired)."""
    text = clean_text(raw.description)
    role = classify_role(raw.title, text)
    if not role:
        return None
    iso = find_country(raw.country_hint, raw.location, raw.title, raw.company, text[:600])
    if not iso and not raw.remote:
        return None
    if not iso:
        # remote job open to Africa: attach it to the region of the hint if any, else skip
        return None
    deadline = parse_date(raw.deadline)
    if deadline and deadline.date() < date.today():
        return None
    posted = parse_date(raw.posted_at) or datetime.now(timezone.utc)
    if posted < datetime.now(timezone.utc) - timedelta(days=60):
        return None
    contract = detect_contract(raw.employment_type, raw.title)
    mode = "À distance" if raw.remote else detect_mode(raw.title, raw.location, text[:1500])
    city = find_city(raw.location) or find_city(raw.title)
    # A known city wins over a country found elsewhere in the text ("Nairobi" is in Kenya, whatever else is listed).
    iso = city_country(city) or iso
    country = country_name(iso)
    fp = fingerprint(raw.title, raw.company, city or country)
    return {
        "slug": f"{make_slug(raw.title, raw.company, city or country)}-{fp[:6]}",
        "fingerprint": fp,
        "status": "pending",  # becomes "published" after enrichment (summary + translations)
        "title": raw.title.strip()[:200],
        "company": (raw.company or "").strip()[:160] or None,
        "logo_url": raw.logo_url,
        "city": city,
        "country": country,
        "country_code": iso,
        "region": region_of(iso),
        "role": role,
        "contract": contract,
        "mode": mode,
        "experience": detect_experience(f"{raw.title} {text[:3000]}", contract),
        "posted_at": posted.isoformat(),
        "deadline": deadline.date().isoformat() if deadline else None,
        "source_id": raw.source_id,
        "source_name": raw.source_name,
        "source_url": raw.url,
        "apply_url": raw.apply_url or raw.url,
        "original_language": raw.language,
        "skills": extract_skills(f"{raw.title} {text}"),
        "salary_min": (raw.salary or {}).get("min"),
        "salary_max": (raw.salary or {}).get("max"),
        "salary_currency": (raw.salary or {}).get("currency"),
        "_text": text,  # kept aside (job_texts table), stripped before insert into jobs
    }


__all__ = [
    "RawJob", "normalize_job", "classify_role", "extract_skills", "detect_contract", "detect_mode", "detect_experience",
    "fingerprint", "make_slug", "parse_date", "clean_text", "COUNTRIES",
]
