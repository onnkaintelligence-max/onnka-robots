"""End-to-end run of the jobs and opportunities pipelines on local fixtures, without database or AI."""
from datetime import date, timedelta
from email.utils import format_datetime
from datetime import datetime, timezone

import httpx

from onnka import collectors, pipeline_jobs, pipeline_more
from onnka.db import db

NOW = format_datetime(datetime.now(timezone.utc))
DEADLINE = (date.today() + timedelta(days=20)).strftime("%B %d, %Y")

JOBS_RSS = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Data Analyst - Abidjan</title><link>https://example.org/jobs/1</link><pubDate>{NOW}</pubDate>
<description>&lt;p&gt;Banque basée à Abidjan, Côte d'Ivoire. SQL, Power BI. 2 ans d'expérience.&lt;/p&gt;</description></item>
<item><title>Comptable senior</title><link>https://example.org/jobs/2</link><pubDate>{NOW}</pubDate><description>Dakar</description></item>
<item><title>Data Analyst (H/F) - Abidjan</title><link>https://other.org/jobs/9</link><pubDate>{NOW}</pubDate>
<description>Banque à Abidjan, Côte d'Ivoire. SQL.</description></item>
</channel></rss>"""

OPP_RSS = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>o</title>
<item><title>Data Science Scholarship for African Students 2027</title><link>https://example.org/opp/1</link><pubDate>{NOW}</pubDate>
<description>Fully funded master in data science. Deadline: {DEADLINE}.</description></item>
<item><title>Cooking contest</title><link>https://example.org/opp/2</link><pubDate>{NOW}</pubDate><description>Deadline: {DEADLINE}</description></item>
</channel></rss>"""


def fake_get(url, **kw):
    body = JOBS_RSS if "jobs" in url else OPP_RSS
    return httpx.Response(200, text=body, request=httpx.Request("GET", url))


def test_jobs_pipeline_dry(monkeypatch, tmp_path):
    monkeypatch.setattr(collectors, "get", fake_get)
    monkeypatch.setattr(db, "enabled", False)
    monkeypatch.setattr("onnka.db._DRY", tmp_path)
    stats = pipeline_jobs.collect([{"id": "rss:test", "name": "Test", "method": "rss", "url": "https://example.org/jobs.rss"}])
    assert stats["seen"] == 3
    assert stats["kept"] == 1  # the accountant is dropped, the duplicate merged
    assert stats["published"] == 1
    lines = (tmp_path / "jobs.jsonl").read_text().splitlines()
    assert 'published' in (tmp_path / 'jobs.updates.jsonl').read_text()
    assert any('"country": "Côte d\'Ivoire"' in line for line in lines)


def test_opportunities_pipeline_dry(monkeypatch, tmp_path):
    monkeypatch.setattr(collectors, "get", fake_get)
    monkeypatch.setattr(db, "enabled", False)
    monkeypatch.setattr("onnka.db._DRY", tmp_path)
    monkeypatch.setattr(pipeline_more, "kaggle_competitions", lambda: [])
    monkeypatch.setattr(pipeline_more, "zindi_competitions", lambda: [])
    monkeypatch.setattr(pipeline_more, "devpost_hackathons", lambda: [])
    stats = pipeline_more.opportunities([{"id": "rss:o", "name": "Opp", "method": "rss", "url": "https://example.org/opp.rss"}])
    assert stats["found"] == 1 and stats["added"] == 1
    assert "Bourse" in (tmp_path / "opportunities.jsonl").read_text()
