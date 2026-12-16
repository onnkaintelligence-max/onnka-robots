"""Careerjet and Jooble readers, with the HTTP client mocked."""
import onnka.collectors as col


class Resp:
    def __init__(self, code, data):
        self.status_code, self._d = code, data

    def json(self):
        return self._d


def test_careerjet_reads_jobs_and_skips_unsupported_locale(monkeypatch):
    monkeypatch.setattr(col, "_robot_ip", lambda: "1.2.3.4")
    monkeypatch.setattr(col.time, "sleep", lambda s: None)
    from onnka import config
    import dataclasses
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, careerjet_key="k"))
    calls = []

    def fake_get(url, params=None, auth=None, timeout=None):
        calls.append(params["locale_code"])
        if params["locale_code"] == "fr_XX":
            return Resp(400, {})
        return Resp(200, {"jobs": [{"title": "Data Analyst", "company": "Banque X", "url": "https://x/1",
                                    "locations": "Abidjan", "description": "<p>SQL</p>", "date": "2026-12-01"}]})

    monkeypatch.setattr(col.client, "get", fake_get)
    jobs = list(col.careerjet_jobs({"id": "careerjet", "name": "Careerjet", "locales": ["fr_XX", "fr_CI"], "keywords": ["data", "bi"]}))
    assert calls == ["fr_XX", "fr_CI", "fr_CI"]          # unsupported locale tried once, then skipped
    assert len(jobs) == 1                                 # same URL from two keywords kept once
    assert jobs[0].country_hint == "Côte d'Ivoire" and jobs[0].company == "Banque X"


def test_jooble_reads_each_country_key(monkeypatch):
    monkeypatch.setattr(col.time, "sleep", lambda s: None)
    from onnka import config
    import dataclasses
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, jooble_keys="ng:AAA, gh:BBB"))
    seen = []

    def fake_post(url, json=None, timeout=None):
        seen.append(url.rsplit("/", 1)[-1])
        return Resp(200, {"jobs": [{"title": "Data Engineer", "link": url + "/j", "company": "C", "location": "Lagos", "snippet": "Python"}]})

    monkeypatch.setattr(col.client, "post", fake_post)
    jobs = list(col.jooble_jobs({"id": "jooble", "name": "Jooble", "keywords": ["data"]}))
    assert seen == ["AAA", "BBB"] and len(jobs) == 2
    assert {j.country_hint for j in jobs} == {"Nigeria", "Ghana"}
