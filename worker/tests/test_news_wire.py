"""Relevant headlines go to the news wire with their six-language titles; weak ones do not."""
import dataclasses

import onnka.pipeline_news as pn


def test_score_new_fills_the_wire(monkeypatch):
    from onnka import config
    monkeypatch.setattr(pn, "settings", dataclasses.replace(config.settings, gemini_key="x"))
    items = [
        {"id": "1", "title": "Benin launches AI strategy", "excerpt": "", "url": "https://a/1", "source_name": "TechCabal", "language": "en", "published_at": "2026-12-01T10:00:00Z", "created_at": "2026-12-01T10:05:00Z"},
        {"id": "2", "title": "Bank opens new branch", "excerpt": "", "url": "https://a/2", "source_name": "X", "language": "en", "published_at": None, "created_at": "2026-12-01T10:05:00Z"},
    ]
    titles = {"fr": "Le Bénin lance sa stratégie IA", "en": "Benin launches AI strategy", "ar": "…", "pt": "…", "es": "…", "sw": "…"}
    monkeypatch.setattr(pn.ai, "score_news", lambda batch: [
        {"i": 0, "score": 0.9, "category": "Politiques publiques", "country": "Bénin", "titles": titles},
        {"i": 1, "score": 0.2, "category": "Entreprises", "country": ""},
    ])
    updates, inserts = [], []
    monkeypatch.setattr(pn.db, "select", lambda *a, **k: items)
    monkeypatch.setattr(pn.db, "update", lambda t, m, v: updates.append((t, m, v)))
    monkeypatch.setattr(pn.db, "insert", lambda t, rows, **k: inserts.append((t, rows)))
    monkeypatch.setattr(pn, "revalidate", lambda tags: None)

    assert pn.score_new() == 1
    (table, rows), = inserts
    assert table == "news_wire" and len(rows) == 1
    row = rows[0]
    assert row["url"] == "https://a/1" and row["i18n"]["fr"] == titles["fr"]
    assert row["region"] == "Afrique de l'Ouest" and row["published_at"] == "2026-12-01T10:00:00Z"
    assert [v["status"] for _, _, v in updates] == ["new", "discarded"]
