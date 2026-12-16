"""Integration test of the editorial engine (selection, writing, visuals, scheduling) on a real PostgreSQL with the
real migrations, through the PostgREST test double (web/tests/editorial_mock_server.py).
Run from worker/ after the e2e database exists:  python3 tests/editorial_integration.py
Content seeded here is test data in a throwaway database, never published."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PG = "host=/tmp port=5433 user=postgres dbname=onnka_plan"
MOCK = "http://127.0.0.1:54322"
os.environ.update({"SUPABASE_URL": MOCK, "SUPABASE_SERVICE_ROLE_KEY": "test", "EDITORIAL_SITE_URL": "https://onnka-site.vercel.app"})
for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY", "ONNKA_DRY_RUN"):
    os.environ.pop(k, None)
sys.path.insert(0, str(HERE.parent))
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


def sql(q, *a):
    with psycopg.connect(PG, autocommit=True) as c:
        cur = c.execute(q, a or None)
        return cur.fetchall() if cur.description else None


def setup():
    with psycopg.connect("host=/tmp port=5433 user=postgres dbname=postgres", autocommit=True) as c:
        c.execute("drop database if exists onnka_plan with (force)")
        c.execute("create database onnka_plan")
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute("do $$ begin create role anon nologin; exception when duplicate_object then null; end $$")
        c.execute("do $$ begin create role authenticated nologin; exception when duplicate_object then null; end $$")
        c.execute("do $$ begin create role service_role nologin bypassrls; exception when duplicate_object then null; end $$")
        c.execute("create schema storage; create table storage.buckets (id text primary key, name text, public boolean)")
        for f in ("0001_init.sql", "0002_news_wire.sql", "0003_real_directory.sql", "0004_editorial.sql"):
            c.execute((ROOT / "supabase" / "migrations" / f).read_text())
    now = datetime.now(timezone.utc)
    ok = f"{MOCK}/source-ok"
    sql("insert into sources (id, name, kind, method, url) values ('test', 'Test', 'jobs', 'api', 'x') on conflict do nothing")
    sql("""insert into articles (slug, title, dek, body, key_points, category, country, reliability, sources, published_at) values
      ('a1', 'Le Sénégal adopte sa stratégie nationale d''intelligence artificielle', 'Le plan prévoit de former 10 000 jeunes aux métiers de la donnée d''ici 2030.',
       '{"Paragraphe un.","Paragraphe deux.","Paragraphe trois."}', '{"Un plan sur cinq ans","10 000 jeunes formés","Un comité rattaché à la Primature"}',
       'Politiques publiques', 'Sénégal', 'A', %s, %s),
      ('a2', 'Une banque kényane lance un laboratoire d''IA', 'Le laboratoire recrutera des data scientists.', '{"P1."}', '{}', 'Entreprises', 'Kenya', 'B', %s, %s),
      ('a3', 'Article trop ancien', 'Ancien.', '{"P."}', '{}', 'Entreprises', 'Maroc', 'B', %s, %s)""",
        json.dumps([{"name": "APS", "url": ok}, {"name": "Le Soleil", "url": ok}]), now - timedelta(hours=3),
        json.dumps([{"name": "Business Daily", "url": ok}]), now - timedelta(hours=10),
        json.dumps([{"name": "X", "url": ok}]), now - timedelta(days=9))
    for i, (country, city) in enumerate([("Côte d'Ivoire", "Abidjan"), ("Sénégal", "Dakar"), ("Kenya", "Nairobi"), ("Maroc", "Casablanca"),
                                         ("Cameroun", "Douala"), ("Bénin", "Cotonou"), ("Ghana", "Accra"), ("Côte d'Ivoire", "Abidjan")]):
        sql("""insert into jobs (slug, fingerprint, title, company, city, country, region, role, contract, mode, posted_at, deadline, source_id, source_name,
               source_url, apply_url, skills) values (%s, %s, %s, %s, %s, %s, 'Afrique', 'Data analyst', 'CDI', 'Hybride', %s, %s, 'test', 'Test', %s, %s, %s)""",
            f"job-{i}", f"fp-{i}", f"Data Analyst {i}", f"Entreprise {i}", city, country, now - timedelta(days=1), (now + timedelta(days=20)).date(), ok, ok, ["SQL", "Python", "Power BI"])
    sql("""insert into jobs (slug, fingerprint, title, company, city, country, region, role, contract, mode, posted_at, deadline, source_name, source_url, apply_url)
           values ('closing', 'fp-close', 'Offre qui ferme demain', 'X', 'Abidjan', 'Côte d''Ivoire', 'Afrique', 'Data analyst', 'CDI', 'Hybride', %s, %s, 'T', 'x', 'x')""",
        now, (now + timedelta(days=1)).date())
    sql("""insert into opportunities (slug, fingerprint, type, title, organizer, eligibility, value, location, deadline, url, description) values
      ('o1', 'ofp1', 'Bourse', 'Bourse de master en data science', 'Fondation Test', 'Étudiants africains', 'Frais de scolarité', 'Afrique', %s, %s, 'Une bourse.')""",
        (now + timedelta(days=15)).date(), ok)
    sql("""insert into orgs (slug, status, name, kind, category, city, country, description, website) values
      ('zindi', 'published', 'Zindi', 'Communautés', 'Communauté de data scientists', 'Le Cap', 'Afrique du Sud',
       'Zindi organise des compétitions de data science pour résoudre des problèmes africains, avec une large communauté de participants.', %s)""", ok)
    sql("update editorial_settings set mode='auto'")
    sql("update editorial_channels set enabled=true where id in ('telegram','instagram','linkedin')")
    sql("update editorial_rubrics set per_week=14 where id in ('actualites','opportunites')")


def main():
    setup()
    mock = subprocess.Popen([sys.executable, str(ROOT / "web" / "tests" / "editorial_mock_server.py"), PG, "54322"])
    time.sleep(1.5)
    try:
        from onnka.editorial import planner

        stats = planner.plan()
        print("plan:", stats)
        items = dict(sql("select status, count(*) from editorial_items group by status"))
        check("subjects recorded from articles, jobs, opportunities, directory", sum(items.values()) >= 10, str(items))
        titles = [r[0] for r in sql("select title from editorial_items")]
        check("old article and job closing tomorrow are never subjects", "Article trop ancien" not in titles and "Offre qui ferme demain" not in titles, str(titles))
        posts = sql("select rubric, template, status, jsonb_array_length(visuals) from editorial_posts")
        check("posts created in auto mode are approved, with visuals", posts and all(p[2] == "approved" and p[3] >= 2 for p in posts), str(posts))
        stored = json.loads(urllib.request.urlopen(urllib.request.Request(f"{MOCK}/control", data=b"{}", headers={"Content-Type": "application/json"})).read())["stored"]
        check("every visual uploaded to storage as a JPEG", stored and all(k.endswith(".jpg") and v > 20000 for k, v in stored.items()), str(list(stored.items())[:3]))
        dels = sql("select channel_id, status, scheduled_at, length(text), jsonb_array_length(media) from editorial_deliveries")
        check("deliveries scheduled only on enabled channels", dels and {d[0] for d in dels} <= {"telegram", "instagram", "linkedin"}, str({d[0] for d in dels}))
        tz_ok = all(d[2] > datetime.now(timezone.utc) for d in dels)
        check("all deliveries in the future, in a time slot", tz_ok)
        per_day = sql("select channel_id, (scheduled_at at time zone 'Africa/Abidjan')::date, count(*) from editorial_deliveries group by 1, 2")
        limits = dict(sql("select id, daily_limit from editorial_channels"))
        check("daily limits respected", all(n <= limits[c] for c, _, n in per_day), str(per_day))
        tg = sql("select max(length(text)) from editorial_deliveries where channel_id='telegram'")[0][0]
        check("Telegram captions within 1024 characters", tg is None or tg <= 1024, str(tg))
        before = (sql("select count(*) from editorial_posts")[0][0], sql("select count(*) from editorial_items")[0][0])
        planner.plan()
        after = (sql("select count(*) from editorial_posts")[0][0], sql("select count(*) from editorial_items")[0][0])
        check("second run creates no duplicate subject", after[1] == before[1], f"{before} -> {after}")
        dup = sql("select count(*) from (select item_id from editorial_posts group by item_id having count(*) > 1) x")[0][0]
        check("never two posts for the same subject", dup == 0)
        log = sql("select message from editorial_log order by id desc limit 1")[0][0]
        check("run written to the editorial log", "Passage terminé" in log, log)
    finally:
        mock.terminate()
    print(f"\n{sum(ok for _, ok in results)}/{len(results)} checks passed")
    (HERE / "editorial-integration-results.json").write_text(json.dumps([{"check": n, "ok": o} for n, o in results], ensure_ascii=False, indent=1))
    sys.exit(0 if all(ok for _, ok in results) else 1)


if __name__ == "__main__":
    main()
