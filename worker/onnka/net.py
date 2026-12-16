"""Polite HTTP: identifies itself, respects robots.txt, waits between requests to the same site."""
from __future__ import annotations

import logging
import time
import urllib.robotparser
from urllib.parse import urlparse

import httpx

from .config import settings

log = logging.getLogger("onnka.net")

USER_AGENT = f"OnnkaBot/1.0 (+{settings.site_url}/fr/a-propos#methode)"
_robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
_last_hit: dict[str, float] = {}

client = httpx.Client(
    headers={"User-Agent": USER_AGENT, "Accept-Language": "fr,en;q=0.8"},
    timeout=httpx.Timeout(20.0, connect=10.0),
    follow_redirects=True,
    http2=False,
)


def allowed(url: str) -> bool:
    """robots.txt check (cached per host). If robots.txt cannot be read, only GET of the exact URL is allowed."""
    host = urlparse(url)
    base = f"{host.scheme}://{host.netloc}"
    if base not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = client.get(f"{base}/robots.txt")
            if r.status_code >= 400:
                rp = None  # no robots.txt: everything allowed
            else:
                rp.parse(r.text.splitlines())
        except httpx.HTTPError:
            rp = None
        _robots[base] = rp
    rp = _robots[base]
    return True if rp is None else rp.can_fetch(USER_AGENT, url)


def get(url: str, *, params: dict | None = None, headers: dict | None = None, check_robots: bool = True, delay: float = 1.5, retries: int = 3, timeout: float | None = None, backoff: float = 5) -> httpx.Response | None:
    """GET with robots.txt check and a minimum delay per host. Returns None when blocked or failing."""
    if check_robots and not allowed(url):
        log.info("robots.txt disallows %s", url)
        return None
    host = urlparse(url).netloc
    wait = delay - (time.monotonic() - _last_hit.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _last_hit[host] = time.monotonic()
    for attempt in range(retries):
        try:
            r = client.get(url, params=params, headers=headers, **({"timeout": timeout} if timeout else {}))
            _last_hit[host] = time.monotonic()  # the polite delay counts from the end of the previous answer
            if r.status_code in (429, 503):
                time.sleep(backoff * (attempt + 1))
                continue
            if r.status_code == 404:
                log.info("not found: %s", url)
                return None
            if r.status_code >= 400:
                log.warning("HTTP %s on %s", r.status_code, url)
                return None
            return r
        except httpx.HTTPError as e:
            _last_hit[host] = time.monotonic()
            log.warning("network error on %s: %s", url, e)
            if "Name or service not known" in str(e):
                return None
            time.sleep(2 * (attempt + 1))
    return None
