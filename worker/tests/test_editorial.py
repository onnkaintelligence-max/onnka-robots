"""Editorial engine: writing, adaptation per network, checks against invented figures, duplicates, scheduling, rendering."""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("ONNKA_DRY_RUN", "1")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest

from editorial_fixtures import ALL, JOB, NEWS, OBS, OPP, WEEKLY
from onnka.editorial import candidates, writer
from onnka.editorial.common import invented_numbers, key_figure, numbers_in, fingerprint
from onnka.editorial.planner import _slots

CHANNELS = {c: {"id": c, "hashtags": ["#Data", "#IA"]} for c in ("x", "telegram", "linkedin", "facebook", "instagram", "tiktok")}


@pytest.mark.parametrize("item", ALL, ids=lambda i: f"{i['rubric']}-{i['data']['kind']}")
def test_compose_every_kind(item):
    post = writer.compose(item)
    assert post["headline"] and len(post["headline"]) < 200
    assert post["source_line"].startswith("Source")
    assert post["link"].startswith("https://")


@pytest.mark.parametrize("item", ALL, ids=lambda i: f"{i['rubric']}-{i['data']['kind']}")
def test_adapt_respects_network_limits(item):
    post = writer.compose(item)
    for cid, ch in CHANNELS.items():
        text = writer.adapt(post, item, ch)
        assert text.strip()
        if cid == "x":
            # links count as 23 characters on X
            import re
            counted = len(re.sub(r"https?://\S+", "x" * 23, text))
            assert counted <= 280, (counted, text)
        else:
            assert len(text) <= writer.LIMITS[cid]


def test_texts_differ_between_networks():
    post = writer.compose(NEWS)
    texts = {writer.adapt(post, NEWS, ch) for ch in CHANNELS.values()}
    assert len(texts) == len(CHANNELS)


def test_no_invented_numbers_in_job_post():
    post = writer.compose(JOB)
    facts = " ".join(str(v) for v in JOB["data"].values())
    from onnka.editorial.common import fr_date, parse_day
    facts += " " + fr_date(parse_day(JOB["data"]["deadline"])) + " " + str((parse_day(JOB["data"]["deadline"]) - datetime.now(timezone.utc).date()).days)
    text = " ".join([post["headline"], *post["body"], *post["points"]])
    assert not invented_numbers(text, facts)


def test_invented_numbers_are_detected():
    assert invented_numbers("Le marché pèse 45 millions", "Le marché pèse 40 millions") == {"45"}
    assert not invented_numbers("10 000 jeunes", "former 10 000 jeunes")
    assert numbers_in("1 200,5 %") == {"12005"}


def test_key_figure_takes_the_sentence_verbatim():
    fig = key_figure("Le plan prévoit de former 10 000 jeunes. Autre phrase.")
    assert fig == ("10 000 jeunes", "Le plan prévoit de former 10 000 jeunes.")


def test_observatoire_says_it_is_onnka_data():
    post = writer.compose(OBS)
    assert "Onnka" in " ".join(post["body"]) and "(n" not in post["headline"]
    assert any("%" in p for p in post["points"])


def test_duplicates_and_contradictions():
    a = dict(NEWS, status="candidate", reasons={"base": 0.5})
    dup = candidates.adjust([dict(a)], [{"title": NEWS["title"], "rubric": "actualites", "country": "Sénégal", "topic": "x", "created_at": None}])
    assert dup[0]["status"] == "rejected"
    b = dict(a, title=a["title"] + " ce lundi", data=dict(a["data"], key_figure="12 000 jeunes", cluster_id="c1"), source_table="articles")
    a2 = dict(a, data=dict(a["data"], cluster_id="c1"), source_table="articles")
    out = candidates.adjust([a2, b], [])
    assert all(c["status"] == "rejected" and "contradictoires" in c["reject_reason"] for c in out)


def test_fingerprint_ignores_case_and_accents():
    assert fingerprint("Le Sénégal adopte") == fingerprint("le senegal ADOPTE !")


def test_slots_respect_quiet_hours_and_days():
    settings = {"timezone": "Africa/Abidjan", "active_days": [1, 2, 3, 4, 5], "quiet_from": "21:30", "quiet_to": "07:00"}
    ch = {"slots": ["06:30", "08:00", "22:00", "18:00"]}
    start = datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc)  # a Friday
    slots = _slots(ch, settings, start, start + timedelta(days=4))
    assert all(s.isoweekday() <= 5 for s in slots)
    assert {s.strftime("%H:%M") for s in slots} == {"08:00", "18:00"}


def test_weekly_roundup_lists_real_jobs_only():
    post = writer.compose(WEEKLY)
    for p in post["points"]:
        assert any(j["title"] in p for j in WEEKLY["data"]["jobs"])


def test_opportunity_mentions_deadline():
    post = writer.compose(OPP)
    assert any(b.startswith("Date limite") for b in post["body"])


def _browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _browser_available(), reason="no headless browser installed")
def test_render_sizes_and_clean_metadata():
    from PIL import Image
    import io
    from onnka.editorial.render import Renderer, slides, SIZES

    with Renderer() as r:
        for item in (JOB, OBS):
            post = writer.compose(item)
            for fmt in ("square", "portrait"):
                data = r.shot(slides(post, item, fmt)[0], fmt)
                im = Image.open(io.BytesIO(data))
                assert im.format == "JPEG" and im.size == SIZES[fmt]
                assert not im.info.get("exif") and not im.getexif()


def test_schedule_one_delivery_per_enabled_network(tmp_path, monkeypatch):
    from onnka.editorial import planner

    inserted = []
    monkeypatch.setattr(planner.db, "insert", lambda table, rows, **kw: inserted.extend(rows) or rows)
    channels = [
        {"id": "telegram", "provider": "telegram", "enabled": True, "slots": ["08:00", "12:00", "18:00"], "daily_limit": 1, "formats": ["square"], "hashtags": []},
        {"id": "instagram", "provider": "meta", "enabled": True, "slots": ["11:30"], "daily_limit": 2, "formats": ["portrait"], "hashtags": ["#data"]},
        {"id": "linkedin", "provider": "buffer", "enabled": False, "slots": ["08:00"], "daily_limit": 2, "formats": ["portrait"], "hashtags": []},
        {"id": "whatsapp", "provider": "none", "enabled": True, "slots": [], "daily_limit": 0, "formats": [], "hashtags": []},
    ]
    settings = {"timezone": "Africa/Abidjan", "active_days": [1, 2, 3, 4, 5, 6, 7], "quiet_from": "21:30", "quiet_to": "07:00"}
    post = writer.compose(JOB)
    row = {"id": "p1", "visuals": [{"format": "square", "slide": 1, "url": "u1", "alt": "a"}, {"format": "portrait", "slide": 1, "url": "u2", "alt": "a"}]}
    taken = {c["id"]: set() for c in channels}
    n = planner.schedule(row, JOB, post, channels, settings, taken, "auto")
    assert n == 2 and {d["channel_id"] for d in inserted} == {"telegram", "instagram"}
    ig = next(d for d in inserted if d["channel_id"] == "instagram")
    assert ig["media"][0]["url"] == "u2" and ig["status"] == "scheduled"
    # second post the same day on Telegram: daily limit 1 means it goes to another day, never the same slot
    inserted.clear()
    planner.schedule(dict(row, id="p2"), JOB, post, channels, settings, taken, "manual")
    tg = [d for d in inserted if d["channel_id"] == "telegram"]
    assert all(d["status"] == "held" for d in inserted)
    if tg:
        first = min(taken["telegram"])
        assert tg[0]["scheduled_at"] != first.isoformat()
