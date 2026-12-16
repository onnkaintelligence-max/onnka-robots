from datetime import date, datetime, timedelta, timezone

import pytest

from onnka import collectors
from onnka.geo import COUNTRIES, find_city, find_country, region_of
from onnka.normalize import (RawJob, classify_role, detect_contract, detect_experience, detect_mode, extract_skills, fingerprint,
                             normalize_job)
from onnka.pipeline_news import reliability


def test_54_countries_and_regions():
    assert len(COUNTRIES) == 54
    assert region_of("CI") == "Afrique de l'Ouest"
    assert region_of("MG") == "Océan Indien"


@pytest.mark.parametrize("text,iso", [
    ("Abidjan, Côte d'Ivoire", "CI"), ("Lagos", "NG"), ("Niamey, Niger", "NE"), ("Nairobi, Kenya", "KE"), ("Remote - South Africa", "ZA"),
    ("Kinshasa, RDC", "CD"), ("Guinea-Bissau", "GW"), ("Juba, South Sudan", "SS"), ("Paris, France", None),
])
def test_find_country(text, iso):
    assert find_country(text) == iso


def test_find_city():
    assert find_city("Addis Ababa, Ethiopia") == "Addis Ababa"


@pytest.mark.parametrize("title,role", [
    ("Data Analyst Junior", "Data analyst"), ("Analyste de données (H/F)", "Data analyst"), ("Ingénieur Data", "Data engineer"),
    ("Senior Data Scientist", "Data scientist"), ("Machine Learning Engineer", "IA / ML"), ("Stage - Analyste Power BI", "Stage"),
    ("Consultant BI", "Data analyst"), ("Statisticien", "Data scientist"), ("Comptable", None), ("Data entry clerk", None),
    ("Stage commercial", None),
])
def test_classify_role(title, role):
    assert classify_role(title) == role


def test_fields():
    assert detect_contract("Full-time, permanent") == "CDI"
    assert detect_contract("Fixed-term contract") == "CDD"
    assert detect_contract("Internship") == "Stage"
    assert detect_mode("Hybrid - Dakar") == "Hybride"
    assert detect_mode("Fully remote") == "À distance"
    assert detect_experience("3 years of experience", "CDI") == "Junior (1 à 3 ans)"
    assert detect_experience("minimum 5 ans d'expérience", "CDI") == "Confirmé (3 à 7 ans)"
    assert set(extract_skills("We use Python, SQL and Power BI; Azure is a plus")) >= {"Python", "SQL", "Power BI", "Azure"}
    assert "R" not in extract_skills("Rigorous reporting")


def test_fingerprint_dedupes_variants():
    a = fingerprint("Data Analyst (H/F)", "Orange", "Abidjan")
    b = fingerprint("data analyst h/f", "ORANGE", "abidjan")
    assert a == b
    assert a != fingerprint("Data Engineer", "Orange", "Abidjan")


def test_normalize_job_keeps_african_data_jobs_only():
    now = datetime.now(timezone.utc)
    ok = normalize_job(RawJob(title="Data Engineer", url="https://x/1", source_id="t", source_name="T", location="Dakar, Senegal",
                              description="<p>Build pipelines with Airflow and SQL. 4 years experience.</p>", posted_at=now, deadline=date.today() + timedelta(days=10)))
    assert ok and ok["country"] == "Sénégal" and ok["role"] == "Data engineer" and ok["experience"] == "Confirmé (3 à 7 ans)"
    assert "Airflow" in ok["skills"] and ok["status"] == "pending"
    assert normalize_job(RawJob(title="Data Engineer", url="u", source_id="t", source_name="T", location="Berlin, Germany")) is None
    assert normalize_job(RawJob(title="Accountant", url="u", source_id="t", source_name="T", location="Accra, Ghana")) is None
    expired = normalize_job(RawJob(title="Data Analyst", url="u", source_id="t", source_name="T", location="Accra", deadline=date.today() - timedelta(days=1)))
    assert expired is None


HTML = """<html><head><script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"JobPosting","title":"Data Scientist",
"description":"<p>Modèles de scoring en Python</p>","datePosted":"2026-11-28","validThrough":"2026-12-31",
"employmentType":"FULL_TIME","hiringOrganization":{"@type":"Organization","name":"Banque X","logo":"https://x/logo.png"},
"jobLocation":{"@type":"Place","address":{"@type":"PostalAddress","addressLocality":"Casablanca","addressCountry":"MA"}}}]}</script></head></html>"""


def test_jsonld_jobposting():
    blocks = [b for b in collectors.jsonld_blocks(HTML) if collectors._type_is(b, "JobPosting")]
    assert len(blocks) == 1
    raw = collectors.jobposting_to_raw(blocks[0], "https://site/job/1", {"id": "s", "name": "Site"})
    assert raw.company == "Banque X" and "Casablanca" in raw.location
    job = normalize_job(raw)
    assert job is None or job["country"] == "Maroc"  # None only if the test runs after the deadline


def test_reliability_levels():
    off = {"source_reliability": "A", "source_name": "Ministère"}
    media1 = {"source_reliability": "B", "source_name": "TechCabal"}
    media2 = {"source_reliability": "B", "source_name": "Techpoint"}
    other = {"source_reliability": "C", "source_name": "blog"}
    assert reliability([off]) == "A"
    assert reliability([media1, media2]) == "B"
    assert reliability([media1]) == "C"
    assert reliability([other, {"source_reliability": "C", "source_name": "b2"}]) == "D"
