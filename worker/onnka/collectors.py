"""Readers for each kind of source. They only read public, authorised data (APIs, RSS feeds, structured
data published by sites for search engines) and always link back to the original page."""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Iterator
from urllib.parse import urljoin

import feedparser
import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .config import settings
from .net import client, get
from .normalize import RawJob, clean_text

log = logging.getLogger("onnka.collect")

DATA_QUERY = (
    '"data analyst" OR "data scientist" OR "data engineer" OR "machine learning" OR "artificial intelligence" OR statistician '
    'OR "business intelligence" OR "power bi" OR "analyste de données" OR "intelligence artificielle" OR statisticien OR "data officer" OR "data manager"'
)

# ------------------------------------------------------------------ RSS / Atom


_TRACKING = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid")


def clean_url(u: str | None) -> str | None:
    """Removes tracking parameters (utm_…) so the same story always has the same address."""
    if not u:
        return u
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    p = urlsplit(u.strip())
    qs = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith(_TRACKING)]
    return urlunsplit((p.scheme, p.netloc, p.path, urlencode(qs), ""))


def rss_entries(url: str, max_items: int = 100) -> list[dict]:
    r = get(url)
    if not r:
        return []
    feed = feedparser.parse(r.content)
    out = []
    for e in feed.entries[:max_items]:
        image = None
        for key in ("media_content", "media_thumbnail"):
            if e.get(key):
                image = e[key][0].get("url")
                break
        if not image:
            m = re.search(r'<img[^>]+src="([^"]+)"', e.get("summary", "") or "")
            image = m.group(1) if m else None
        out.append({
            "title": clean_text(e.get("title", "")),
            "url": clean_url(e.get("link")),
            "excerpt": clean_text(e.get("summary", ""))[:1500],
            "content": clean_text((e.get("content") or [{}])[0].get("value", "")) if e.get("content") else "",
            "published": e.get("published") or e.get("updated"),
            "image": image,
        })
    return [x for x in out if x["url"] and x["title"]]


def rss_jobs(src: dict) -> Iterator[RawJob]:
    for e in rss_entries(src["url"], src.get("max", 100)):
        yield RawJob(
            title=e["title"], url=e["url"], source_id=src["id"], source_name=src["name"], company=src.get("company"),
            description=e["content"] or e["excerpt"], location=src.get("country_hint"), country_hint=src.get("country_hint"),
            posted_at=e["published"], language=src.get("language"),
        )


# ------------------------------------------------------------------ JSON-LD (schema.org JobPosting / Event)


def jsonld_blocks(html: str) -> list[dict]:
    out: list[dict] = []
    for node in HTMLParser(html).css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(strip=False) or "null")
        except json.JSONDecodeError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                if "@graph" in d:
                    stack.extend(d["@graph"] if isinstance(d["@graph"], list) else [d["@graph"]])
                out.append(d)
            elif isinstance(d, list):
                stack.extend(d)
    return out


def _type_is(d: dict, name: str) -> bool:
    t = d.get("@type")
    return t == name or (isinstance(t, list) and name in t)


def _text(v) -> str:
    if isinstance(v, dict):
        return v.get("name") or v.get("@value") or ""
    if isinstance(v, list):
        return ", ".join(_text(x) for x in v)
    return str(v or "")


def jobposting_to_raw(d: dict, url: str, src: dict) -> RawJob:
    locs = d.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    parts = []
    for loc in locs:
        addr = (loc or {}).get("address") or {}
        if isinstance(addr, dict):
            parts += [addr.get("addressLocality"), addr.get("addressRegion"), _text(addr.get("addressCountry"))]
        elif isinstance(addr, str):
            parts.append(addr)
    org = d.get("hiringOrganization") or {}
    salary = None
    bs = d.get("baseSalary")
    if isinstance(bs, dict) and isinstance(bs.get("value"), dict):
        v = bs["value"]
        salary = {"min": v.get("minValue") or v.get("value"), "max": v.get("maxValue"), "currency": bs.get("currency")}
    title = clean_text(d.get("title") or d.get("name") or "")
    # Some boards append " — Company — City" to the title; the company and place are shown separately.
    title = re.split(r"\s+[—–]\s+", title)[0] if re.search(r"\s[—–]\s", title) else title
    return RawJob(
        title=title,
        url=d.get("url") or url,
        source_id=src["id"], source_name=src["name"],
        description="" if src.get("link_only") else d.get("description") or "",  # link-only sources: title and link, no copied text
        company=_text(org) if org else None,
        logo_url=org.get("logo") if isinstance(org, dict) and isinstance(org.get("logo"), str) else None,
        location=", ".join(p for p in parts if p),
        country_hint=src.get("country_hint"),
        posted_at=d.get("datePosted"),
        deadline=d.get("validThrough"),
        employment_type=_text(d.get("employmentType")),
        remote=str(d.get("jobLocationType", "")).upper() == "TELECOMMUTE",
        salary=salary,
        language=src.get("language"),
    )


def sitemap_urls(url: str, pattern: str | None = None, max_urls: int = 200, max_age_days: int = 30, max_children: int = 5) -> list[str]:
    """Reads a sitemap (or sitemap index) and returns recent page URLs, newest first."""
    r = get(url)
    if not r:
        return []
    root = HTMLParser(r.text)
    if root.css("sitemap loc"):
        urls: list[str] = []
        for loc in root.css("sitemap loc")[:max_children]:
            urls += sitemap_urls(loc.text(strip=True), pattern, max_urls - len(urls), max_age_days, max_children)
            if len(urls) >= max_urls:
                break
        return urls
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    found = []
    for u in root.css("url"):
        loc = u.css_first("loc")
        if not loc:
            continue
        link = loc.text(strip=True)
        if pattern and not re.search(pattern, link):
            continue
        lm = u.css_first("lastmod")
        if lm:
            try:
                if datetime.fromisoformat(lm.text(strip=True).replace("Z", "+00:00")) < cutoff:
                    continue
            except ValueError:
                pass
        found.append(link)
    return found[:max_urls]


def listing_urls(url: str, link_pattern: str, max_urls: int = 60) -> list[str]:
    r = get(url)
    if not r:
        return []
    seen, out = set(), []
    for a in HTMLParser(r.text).css("a[href]"):
        href = urljoin(url, a.attributes.get("href") or "")
        if re.search(link_pattern, href) and href not in seen:
            seen.add(href)
            out.append(href)
    return out[:max_urls]


def jsonld_jobs(src: dict, known_urls: set[str]) -> Iterator[RawJob]:
    """Job sites that publish schema.org JobPosting for Google for Jobs: read only the structured data."""
    urls = sitemap_urls(src["sitemap"], src.get("pattern"), max_urls=src.get("max", 200), max_children=src.get("max_children", 5)) if src.get("sitemap") else listing_urls(src["listing"], src["pattern"])
    for u in urls:
        if u in known_urls:
            continue
        r = get(u, delay=src.get("delay", 2.0))
        if not r:
            continue
        for d in jsonld_blocks(r.text):
            if _type_is(d, "JobPosting"):
                yield jobposting_to_raw(d, u, src)


# ------------------------------------------------------------------ ReliefWeb (UN OCHA) API v2


AFRICA_ISO3 = ["BEN", "BFA", "CPV", "CIV", "GMB", "GHA", "GIN", "GNB", "LBR", "MLI", "MRT", "NER", "NGA", "SEN", "SLE", "TGO", "AGO", "CMR", "CAF",
               "TCD", "COG", "COD", "GNQ", "GAB", "STP", "BDI", "DZA", "EGY", "LBY", "MAR", "TUN", "SDN", "DJI", "ERI", "ETH", "KEN", "RWA", "SOM",
               "SSD", "TZA", "UGA", "BWA", "LSO", "MWI", "MOZ", "NAM", "ZAF", "SWZ", "ZMB", "ZWE", "COM", "MDG", "MUS", "SYC"]


def reliefweb_jobs(src: dict) -> Iterator[RawJob]:
    if not settings.reliefweb_appname:
        log.info("ReliefWeb skipped: set RELIEFWEB_APPNAME (pre-approved appname)")
        return
    from .net import client

    body = {
        "limit": 200,
        "query": {"value": DATA_QUERY, "operator": "OR"},
        "filter": {"operator": "AND", "conditions": [
            {"field": "country.iso3", "value": AFRICA_ISO3, "operator": "OR"},
            {"field": "date.created", "value": {"from": (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT00:00:00+00:00")}},
        ]},
        "fields": {"include": ["title", "body", "url", "source.name", "country.name", "city.name", "date.created", "date.closing", "type.name", "how_to_apply"]},
        "sort": ["date.created:desc"],
    }
    r = client.post(f"https://api.reliefweb.int/v2/jobs?appname={settings.reliefweb_appname}", json=body)
    if r.status_code >= 400:
        log.warning("ReliefWeb HTTP %s: %s", r.status_code, r.text[:300])
        return
    for item in r.json().get("data", []):
        f = item.get("fields", {})
        yield RawJob(
            title=f.get("title", ""), url=f.get("url", ""), source_id=src["id"], source_name="ReliefWeb",
            description=f.get("body", ""),
            company=", ".join(s["name"] for s in f.get("source", [])) or None,
            location=", ".join([*(c["name"] for c in f.get("city", []) or []), *(c["name"] for c in f.get("country", []) or [])]),
            posted_at=(f.get("date") or {}).get("created"), deadline=(f.get("date") or {}).get("closing"),
            employment_type=", ".join(t["name"] for t in f.get("type", []) or []),
            language="en",
        )


# ------------------------------------------------------------------ ATS public job boards (company career pages)


def ats_jobs(src: dict) -> Iterator[RawJob]:
    kind, board = src["method"], src["board"]
    if kind == "greenhouse":
        r = get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true", check_robots=False, retries=1)
        for j in (r.json().get("jobs", []) if r else []):
            yield RawJob(title=j["title"], url=j["absolute_url"], source_id=src["id"], source_name=src["name"], company=src["name"],
                         description=j.get("content", ""), location=(j.get("location") or {}).get("name"), posted_at=j.get("updated_at"))
    elif kind == "lever":
        r = get(f"https://api.lever.co/v0/postings/{board}?mode=json", check_robots=False)
        for j in (r.json() if r else []):
            cat = j.get("categories") or {}
            yield RawJob(title=j["text"], url=j["hostedUrl"], source_id=src["id"], source_name=src["name"], company=src["name"],
                         description=j.get("descriptionPlain", "") + "\n" + " ".join(clean_text(x.get("content", "")) for x in j.get("lists", [])),
                         location=cat.get("location"), employment_type=cat.get("commitment"), remote=j.get("workplaceType") == "remote",
                         posted_at=datetime.fromtimestamp(j["createdAt"] / 1000, tz=timezone.utc) if j.get("createdAt") else None)
    elif kind == "ashby":
        r = get(f"https://api.ashbyhq.com/posting-api/job-board/{board}", check_robots=False)
        for j in (r.json().get("jobs", []) if r else []):
            yield RawJob(title=j["title"], url=j["jobUrl"], source_id=src["id"], source_name=src["name"], company=src["name"],
                         description=j.get("descriptionPlain") or j.get("descriptionHtml", ""), location=j.get("location"),
                         employment_type=j.get("employmentType"), remote=bool(j.get("isRemote")), posted_at=j.get("publishedAt"))
    elif kind == "workable":
        r = get(f"https://apply.workable.com/api/v1/widget/accounts/{board}?details=true", check_robots=False)
        for j in (r.json().get("jobs", []) if r else []):
            loc = ", ".join(filter(None, [j.get("city"), j.get("state"), j.get("country")]))
            yield RawJob(title=j.get("title", ""), url=j.get("url") or j.get("application_url") or f"https://apply.workable.com/{board}/j/{j.get('shortcode')}/",
                         source_id=src["id"], source_name=src["name"], company=src["name"], description=j.get("description", ""),
                         location=loc, employment_type=j.get("employment_type"), remote=bool(j.get("telecommuting")),
                         posted_at=j.get("published_on") or j.get("created_at"))
    elif kind == "smartrecruiters":
        r = get(f"https://api.smartrecruiters.com/v1/companies/{board}/postings?limit=100", check_robots=False)
        for j in (r.json().get("content", []) if r else []):
            loc = j.get("location") or {}
            yield RawJob(title=j["name"], url=f"https://jobs.smartrecruiters.com/{board}/{j['id']}", source_id=src["id"], source_name=src["name"],
                         company=(j.get("company") or {}).get("name") or src["name"], location=", ".join(filter(None, [loc.get("city"), loc.get("country")])),
                         remote=bool(loc.get("remote")), posted_at=j.get("releasedDate"))


# ------------------------------------------------------------------ Himalayas: remote jobs open to residents of African countries


def himalayas_jobs(src: dict) -> Iterator[RawJob]:
    """Himalayas public search API. Keeps remote jobs reserved to a few countries that include an African one (a long
    list of countries, e.g. "all of EMEA", says nothing about Africa). The apply link is kept unchanged, as their terms ask."""
    from .geo import find_country

    seen: set[str] = set()
    for country in src.get("countries", []):
        for q in src.get("queries", ["data"]):
            for page in (1, 2):
                r = get("https://himalayas.app/jobs/api/search", params={"q": q, "country": country, "sort": "recent", "page": page},
                        delay=2.0, timeout=30, check_robots=False)
                if not r:
                    break
                try:
                    jobs = r.json().get("jobs") or []
                except ValueError:
                    break
                for j in jobs:
                    guid, link = j.get("guid") or j.get("applicationLink"), j.get("applicationLink")
                    places = [p for p in (j.get("locationRestrictions") or []) if isinstance(p, str)]
                    if not link or guid in seen or not places or len(places) > 8:
                        continue
                    iso = next((c for c in (find_country(p) for p in places) if c), None)
                    if not iso:
                        continue
                    seen.add(guid)
                    yield RawJob(title=j.get("title") or "", url=link, apply_url=link, source_id=src["id"], source_name="Himalayas",
                                 company=j.get("companyName"), description=clean_text(j.get("description") or j.get("excerpt") or ""),
                                 location=", ".join(places), country_hint=_country_from_code(iso), remote=True,
                                 employment_type=j.get("employmentType"), logo_url=j.get("companyLogo"),
                                 posted_at=datetime.fromtimestamp(j["pubDate"], tz=timezone.utc) if j.get("pubDate") else None,
                                 deadline=datetime.fromtimestamp(j["expiryDate"], tz=timezone.utc) if j.get("expiryDate") else None,
                                 language="en")
                if len(jobs) < 20:
                    break


# ------------------------------------------------------------------ Job search engines with an official API (free keys)

_public_ip: str | None = None


def _country_from_code(code: str) -> str | None:
    from .geo import COUNTRIES

    c = COUNTRIES.get(code.upper())
    return c[1] if c else None


def _robot_ip() -> str:
    """Careerjet asks for the IP of whoever triggers the search: for a robot, its own public address."""
    global _public_ip
    if _public_ip is None:
        r = get("https://api.ipify.org", params={"format": "json"}, check_robots=False, retries=1)
        _public_ip = (r.json().get("ip") if r else None) or "127.0.0.1"
    return _public_ip


def careerjet_jobs(src: dict) -> Iterator[RawJob]:
    """Careerjet public search API v4. Each locale (fr_CI, en_NG, …) is one country site; unsupported ones answer 400."""
    from .config import settings

    if not settings.careerjet_key:
        log.info("careerjet: no CAREERJET_API_KEY, skipped")
        return
    seen: set[str] = set()
    for locale in src.get("locales", []):
        for kw in src.get("keywords", ["data"]):
            try:
                r = client.get("https://search.api.careerjet.net/v4/query",
                               params={"locale_code": locale, "keywords": kw, "sort": "date", "page_size": 50,
                                       "user_ip": _robot_ip(), "user_agent": client.headers.get("user-agent", "OnnkaBot")},
                               auth=(settings.careerjet_key, ""), timeout=30)
            except httpx.HTTPError as e:
                log.warning("careerjet %s %s: %s", locale, kw, e)
                continue
            if r.status_code == 400:
                log.info("careerjet: locale %s not supported", locale)
                break
            if r.status_code != 200:
                log.warning("careerjet %s %s: HTTP %s", locale, kw, r.status_code)
                continue
            for j in r.json().get("jobs", []):
                url = j.get("url")
                if not url or url in seen:
                    continue
                seen.add(url)
                locs = j.get("locations")
                yield RawJob(title=j.get("title", ""), url=url, source_id=src["id"], source_name=j.get("site") or src["name"],
                             company=j.get("company"), description=clean_text(j.get("description", "")),
                             location=", ".join(locs) if isinstance(locs, list) else locs, country_hint=_country_from_code(locale.split("_")[-1]),
                             posted_at=j.get("date"))
            time.sleep(1)


def _first(d: dict, *keys: str):
    for k in keys:
        v = d.get(k)
        if v:
            return v
    return None


def talent_jobs(src: dict) -> Iterator[RawJob]:
    """Talent.com publisher job API. One search per city and keyword; the click link Talent.com gives is kept as the apply
    link (it is how the publisher programme credits the visit), and only the short snippet is kept as text."""
    from .config import settings

    if not settings.talent_publisher:
        log.info("talent: no TALENT_PUBLISHER_ID, skipped")
        return
    seen: set[str] = set()
    for place in src.get("places", []):
        country, city = place.split(":", 1)
        for kw in src.get("keywords", ["data"]):
            try:
                r = client.get("https://www.talent.com/services/api-new/search",
                               params={"publisher": settings.talent_publisher, "k": kw, "l": city, "country": country, "format": "json",
                                       "limit": 15, "language": src.get("language", "fr"), "backfill": 1, "ip": _robot_ip(),
                                       "useragent": client.headers.get("user-agent", "OnnkaBot"), "chnl1": "onnka"}, timeout=30)
            except httpx.HTTPError as e:
                log.warning("talent %s %s: %s", place, kw, e)
                continue
            if r.status_code != 200:
                log.warning("talent %s %s: HTTP %s", place, kw, r.status_code)
                continue
            try:
                data = r.json()
            except ValueError:
                log.warning("talent %s %s: not JSON", place, kw)
                continue
            jobs = data.get("jobs") or data.get("results") or (data if isinstance(data, list) else [])
            for j in jobs:
                if not isinstance(j, dict):
                    continue
                url = _first(j, "url", "link", "click_url")
                title = _first(j, "title", "jobtitle") or ""
                if not url or not title or url in seen:
                    continue
                seen.add(url)
                yield RawJob(title=title, url=url, apply_url=url, source_id=src["id"], source_name="Talent.com",
                             company=_first(j, "company", "employer", "company_name"),
                             description=clean_text(_first(j, "snippet", "description", "summary") or ""),
                             location=_first(j, "location", "city", "formatted_location") or city,
                             country_hint=_country_from_code(country.upper()),
                             posted_at=_first(j, "date", "pubdate", "posted", "date_posted"), language=src.get("language", "fr"))
            time.sleep(1)


def jooble_jobs(src: dict) -> Iterator[RawJob]:
    """Jooble REST API: one key per country site (100 requests a day each), given as JOOBLE_KEYS="ng:KEY,gh:KEY"."""
    from .config import settings

    keys = dict(part.split(":", 1) for part in settings.jooble_keys.replace(" ", "").split(",") if ":" in part)
    if not keys:
        log.info("jooble: no JOOBLE_KEYS, skipped")
        return
    seen: set[str] = set()
    for country, key in keys.items():
        for kw in src.get("keywords", ["data"]):
            try:
                r = client.post(f"https://jooble.org/api/{key}", json={"keywords": kw, "location": src.get("locations", {}).get(country, ""), "page": 1}, timeout=30)
            except httpx.HTTPError as e:
                log.warning("jooble %s %s: %s", country, kw, e)
                continue
            if r.status_code == 429:
                log.info("jooble %s: daily limit reached", country)
                break
            if r.status_code != 200:
                log.warning("jooble %s %s: HTTP %s", country, kw, r.status_code)
                continue
            for j in r.json().get("jobs", []):
                url = j.get("link")
                if not url or url in seen:
                    continue
                seen.add(url)
                yield RawJob(title=j.get("title", ""), url=url, source_id=src["id"], source_name=j.get("source") or src["name"],
                             company=j.get("company"), description=clean_text(j.get("snippet", "")), location=j.get("location"),
                             country_hint=_country_from_code(country), employment_type=j.get("type"), posted_at=j.get("updated"))
            time.sleep(1)


# ------------------------------------------------------------------ News: GDELT (worldwide, every 15 minutes)


GDELT_REGIONS = {  # FIPS country codes used by GDELT's sourcecountry filter — the 54 African countries
    "Afrique de l'Ouest": ["BN", "UV", "CV", "IV", "GA", "GH", "GV", "PU", "LI", "ML", "MR", "NG", "NI", "SG", "SL", "TO"],
    "Afrique centrale": ["AO", "CM", "CT", "CD", "CF", "CG", "EK", "GB", "TP"],
    "Afrique du Nord": ["AG", "EG", "LY", "MO", "TS", "SU"],
    "Afrique de l'Est": ["BY", "DJ", "ER", "ET", "KE", "RW", "SO", "OD", "TZ", "UG"],
    "Afrique australe": ["BC", "WZ", "LT", "MI", "MZ", "WA", "SF", "ZA", "ZI"],
    "Océan Indien": ["CN", "MA", "MP", "SE"],
}


GDELT_CHUNK = 5  # countries per query: GDELT refuses queries that are too long ("too short or too long")


def gdelt_country_chunks() -> list[list[str]]:
    chunks = []
    for codes in GDELT_REGIONS.values():
        n = -(-len(codes) // GDELT_CHUNK)  # as few queries as possible, of even size (no lone country)
        size = -(-len(codes) // n)
        for i in range(0, len(codes), size):
            chunks.append(codes[i:i + size])
    return chunks


def gdelt_queries(src: dict, hour: int | None = None) -> list[str]:
    """Explicit queries, plus country queries built from the short keyword list (press located in those countries).
    The country queries are split in two halves that alternate from one run to the next (runs every 3 h, window 6 h),
    so every African country is looked at every 6 hours without hitting GDELT's rate limit."""
    queries = list(src.get("queries", []))
    kw = src.get("region_keywords") or src.get("keywords")
    if kw:
        chunks = gdelt_country_chunks()
        if hour is None:
            hour = datetime.now(timezone.utc).hour
        half = (hour // 3) % 2
        for i, codes in enumerate(chunks):
            if i % 2 == half:
                where = " OR ".join("sourcecountry:" + c for c in codes)
                queries.append(f"{kw} ({where})" if len(codes) > 1 else f"{kw} {where}")  # GDELT refuses ( ) around one term
    return queries


def _gdelt_via_site(q: str, timespan: str) -> list | None:
    """Ask the Onnka site to run the GDELT search (GDELT throttles GitHub's shared machines). None when it fails."""
    if not (settings.gdelt_proxy and settings.supabase_key):
        return None
    for attempt in range(1):
        try:
            r = client.post(settings.gdelt_proxy, json={"query": q, "timespan": timespan}, headers={"authorization": f"Bearer {settings.supabase_key}"}, timeout=70)
        except httpx.HTTPError as e:
            log.info("gdelt via site: network error %s", e)
            time.sleep(5)
            continue
        if r.status_code != 200:
            log.info("gdelt via site: HTTP %s", r.status_code)
            return None
        data = r.json()
        if data.get("ok"):
            return data.get("articles", [])
        log.info("gdelt via site: refused (%s %s)", data.get("status"), str(data.get("error", "")).strip()[:100])
    return None


def gdelt_articles(src: dict) -> list[dict]:
    """GDELT DOC 2.0 API: recent articles about data/AI/digital from the press of every African country, in any
    language. GDELT asks for one request every 5 seconds at most."""
    out = []
    queries = gdelt_queries(src)
    timespan = src.get("timespan", "6h")
    ok = failures = 0
    for q in queries:
        if failures >= 3:  # GDELT is refusing us right now: don't let it eat the run, the media feeds come next
            log.info("gdelt: refused 3 times in a row, skipping the remaining queries this time")
            break
        arts = _gdelt_via_site(q, timespan)
        if arts is None and not (settings.gdelt_proxy and settings.supabase_key):
            # no relay configured: ask GDELT directly (it often refuses GitHub's shared machines)
            r = get("https://api.gdeltproject.org/api/v2/doc/doc", params={"query": q, "mode": "ArtList", "format": "json", "maxrecords": "75", "timespan": timespan, "sort": "DateDesc"},
                    check_robots=False, delay=8, retries=2, timeout=40, backoff=10)
            try:
                arts = r.json().get("articles", []) if r else None
            except ValueError:
                arts = None
        time.sleep(6)  # GDELT asks for at most one request every 5 seconds
        if arts is None:
            failures += 1
            continue
        ok += 1
        failures = 0
        for a in arts:
            out.append({"title": a.get("title", ""), "url": clean_url(a.get("url")), "excerpt": "", "image": a.get("socialimage") or None,
                        "published": a.get("seendate"), "language": a.get("language"), "source_name": a.get("domain"), "country": a.get("sourcecountry")})
    log.info("gdelt: %d articles from %d/%d queries answered", len(out), ok, len(queries))
    return [x for x in out if x["url"] and x["title"]]


def page_excerpt(url: str, max_chars: int = 3000) -> str:
    """Main text of an article page (for the writer), only where robots.txt allows it."""
    r = get(url, delay=2.0)
    if not r:
        return ""
    tree = HTMLParser(r.text)
    for sel in ("article", "main", "[itemprop=articleBody]", ".entry-content", ".post-content"):
        node = tree.css_first(sel)
        if node:
            return " ".join(p.text(strip=True) for p in node.css("p"))[:max_chars]
    return " ".join(p.text(strip=True) for p in tree.css("p"))[:max_chars]


# ------------------------------------------------------------------ Events (Luma and sites with schema.org Event)


def jsonld_events(src: dict) -> list[dict]:
    urls = listing_urls(src["listing"], src["pattern"], src.get("max", 40)) if src.get("listing") else [src["url"]]
    events = []
    for u in urls:
        r = get(u, delay=2.0)
        if not r:
            continue
        for d in jsonld_blocks(r.text):
            if not _type_is(d, "Event"):
                continue
            loc = d.get("location") or {}
            loc = loc[0] if isinstance(loc, list) and loc else loc
            online = _type_is(loc, "VirtualLocation") or "Online" in str(d.get("eventAttendanceMode", ""))
            addr = loc.get("address") if isinstance(loc, dict) else None
            img = d.get("image")
            events.append({
                "title": clean_text(d.get("name", "")), "url": d.get("url") or u, "starts_at": d.get("startDate"),
                "organizer": _text(d.get("organizer")) or src["name"], "description": clean_text(d.get("description", ""))[:1500],
                "online": online, "city": (addr or {}).get("addressLocality") if isinstance(addr, dict) else None,
                "address": _text(addr) if addr else _text(loc), "image": img[0] if isinstance(img, list) and img else img if isinstance(img, str) else None,
                "free": any(str(o.get("price", "")) in ("0", "0.0") for o in (d.get("offers") if isinstance(d.get("offers"), list) else [d.get("offers") or {}]) if isinstance(o, dict)),
            })
    return events


# ------------------------------------------------------------------ Competitions: Kaggle API


def kaggle_competitions() -> list[dict]:
    if not (settings.kaggle_user and settings.kaggle_key):
        return []
    from .net import client

    r = client.get("https://www.kaggle.com/api/v1/competitions/list", params={"sortBy": "latestDeadline", "page": 1}, auth=(settings.kaggle_user, settings.kaggle_key))
    if r.status_code >= 400:
        return []
    return [{"title": c.get("title"), "url": c.get("url") or f"https://www.kaggle.com/competitions/{c.get('ref')}", "deadline": c.get("deadline"),
             "reward": c.get("reward"), "description": c.get("description"), "organizer": c.get("organizationName") or "Kaggle"} for c in r.json()]


# ------------------------------------------------------------------ Competitions: Zindi (African data science platform) and Devpost


def zindi_competitions() -> list[dict]:
    """Open competitions on Zindi, through the public JSON the site itself uses."""
    out = []
    for page in range(3):
        r = get("https://api.zindi.world/v1/competitions", params={"page": page, "per_page": 20}, delay=2.0, timeout=30)
        if not r:
            break
        try:
            data = r.json().get("data") or []
        except ValueError:
            break
        for c in data:
            if c.get("open") and c.get("end_time") and not c.get("is_access_restricted") and not c.get("secret_code_required"):
                org = c.get("organization") or {}
                out.append({"title": c.get("title") or "", "url": f"https://zindi.africa/competitions/{c['id']}", "deadline": c["end_time"],
                            "reward": c.get("reward") or "", "organizer": (org.get("name") if isinstance(org, dict) else str(org)) or "Zindi",
                            "description": c.get("subtitle") or c.get("description") or ""})
        if not data or not any(c.get("open") for c in data):
            break
    return out


_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def devpost_end(dates: str) -> str | None:
    """'Nov 11, 2026 - Jan 11, 2027' or 'Oct 30 - Dec 04, 2026' -> '2027-01-11'."""
    m = re.search(r"-\s*(?:([A-Z][a-z]{2})\s+)?(\d{1,2}),\s*(\d{4})\s*$", dates or "")
    if not m:
        return None
    month = m.group(1) or (re.match(r"([A-Z][a-z]{2})", dates) or [None, None])[1]
    if month not in _MONTHS:
        return None
    return f"{m.group(3)}-{_MONTHS.index(month) + 1:02d}-{int(m.group(2)):02d}"


def devpost_hackathons() -> list[dict]:
    """Open hackathons on Devpost: data/AI themes or about Africa. Eligibility is checked later from the page."""
    out, seen = [], set()
    # Devpost lists many small hackathons: outside those about Africa, keep only AI ones with at least 5,000 dollars of prizes.
    for params in ({"status[]": "open", "themes[]": "Machine Learning/AI"}, {"status[]": "open", "search": "africa"}):
        about_africa = "search" in params
        for page in (1, 2, 3):
            r = get("https://devpost.com/api/hackathons", params={**params, "page": page}, delay=2.0, timeout=30)
            if not r:
                break
            try:
                items = r.json().get("hackathons") or []
            except ValueError:
                break
            for h in items:
                end = devpost_end(h.get("submission_period_dates") or "")
                if h.get("open_state") != "open" or h.get("invite_only") or not end or h.get("url") in seen:
                    continue
                prize = re.sub(r"<[^>]+>", "", h.get("prize_amount") or "").strip()
                dollars = int(re.sub(r"\D", "", prize) or 0) if prize.startswith("$") else 0
                themes = {t.get("name", "") for t in h.get("themes") or []}
                if not about_africa and (dollars < 5000 or "Machine Learning/AI" not in themes):
                    continue
                seen.add(h["url"])
                out.append({"title": h.get("title") or "", "url": h["url"], "deadline": end, "reward": prize,
                            "organizer": h.get("organization_name") or "Devpost", "location": (h.get("displayed_location") or {}).get("location") or "",
                            "description": ", ".join(t.get("name", "") for t in h.get("themes") or [])})
            if len(items) < 9:
                break
    return out


# ------------------------------------------------------------------ Videos: YouTube Data API (official channels you choose)


def youtube_uploads(channel_id: str, max_results: int = 5) -> list[dict]:
    if not settings.youtube_key:
        return []
    from .net import client

    r = client.get("https://www.googleapis.com/youtube/v3/search", params={"key": settings.youtube_key, "channelId": channel_id, "part": "snippet", "order": "date", "type": "video", "maxResults": max_results})
    if r.status_code >= 400:
        return []
    return [{"youtube_id": it["id"]["videoId"], "title": it["snippet"]["title"], "channel": it["snippet"]["channelTitle"], "published_at": it["snippet"]["publishedAt"]}
            for it in r.json().get("items", [])]


# ------------------------------------------------------------------ Images for articles: Pexels API (free licence)


def pexels_photo(query: str) -> dict | None:
    if not settings.pexels_key:
        return None
    from .net import client

    r = client.get("https://api.pexels.com/v1/search", params={"query": query, "per_page": 5, "orientation": "landscape"}, headers={"Authorization": settings.pexels_key})
    if r.status_code >= 400 or not r.json().get("photos"):
        return None
    p = r.json()["photos"][0]
    return {"url": p["src"]["large2x"], "alt": p.get("alt") or query, "credit": f"{p['photographer']} / Pexels"}

