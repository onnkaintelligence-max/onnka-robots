"""Fixture subjects for tests and previews (shapes match candidates.py; values are test data, never published)."""
from datetime import timedelta
from onnka.editorial.common import now, fingerprint

T = now()
def item(rubric, kind, title, data, country=None, **kw):
    return {"rubric": rubric, "source_table": kind, "source_id": fingerprint(title), "fingerprint": fingerprint(kind, title),
            "title": title, "url": data.get("link"), "country": country, "topic": kw.get("topic"), "published_at": T.isoformat(),
            "deadline": data.get("deadline"), "score": 0.7, "reasons": {}, "data": {"kind": kind, **data}}

NEWS = item("actualites", "article", "Le Sénégal adopte sa stratégie nationale d'intelligence artificielle", {
    "headline": "Le Sénégal adopte sa stratégie nationale d'intelligence artificielle",
    "dek": "Le gouvernement a validé un plan sur cinq ans qui prévoit la formation de 10 000 jeunes aux métiers de la donnée.",
    "key_points": ["Un plan sur cinq ans", "10 000 jeunes formés aux métiers de la donnée", "Un comité de pilotage rattaché à la Primature"],
    "category": "Politiques publiques", "country": "Sénégal", "sources": [{"name": "APS", "url": "https://aps.sn"}],
    "key_figure": "10 000 jeunes", "key_figure_sentence": "Le plan prévoit la formation de 10 000 jeunes aux métiers de la donnée.",
    "link": "https://onnka-site.vercel.app/fr/actualite/test", "facts_text": "cinq ans 10 000 jeunes"}, country="Sénégal", topic="Politiques publiques")
JOB = item("opportunites", "job", "Data Analyst confirmé", {
    "title": "Data Analyst confirmé", "company": "Banque Atlantique", "place": "Abidjan, Côte d'Ivoire", "contract": "CDI", "mode": "Hybride",
    "experience": "3 à 5 ans", "deadline": (T + timedelta(days=12)).date().isoformat(), "skills": ["SQL", "Power BI", "Python"],
    "source_name": "Simoon CV", "sources": [{"name": "Simoon CV", "url": "https://simoon-cv.com"}], "posted_at": T.isoformat(),
    "link": "https://onnka-site.vercel.app/fr/offres/test", "facts_text": ""}, country="Côte d'Ivoire", topic="Data analyst")
OPP = item("opportunites", "opportunity", "Bourse Mastercard Foundation 2027", {
    "title": "Bourse Mastercard Foundation 2027", "type": "Bourse", "organizer": "Mastercard Foundation", "value": "Frais de scolarité et allocation mensuelle",
    "eligibility": "Jeunes Africains admis en master", "location": "Afrique", "deadline": (T + timedelta(days=21)).date().isoformat(),
    "days_left": 21, "sources": [{"name": "Mastercard Foundation", "url": "https://mastercardfdn.org"}], "link": "https://onnka-site.vercel.app/fr/opportunites/test", "facts_text": ""})
WEEKLY = item("opportunites", "jobs_weekly", "14 offres data et IA publiées cette semaine", {
    "count": 14, "jobs": [{"title": t, "company": c, "place": p, "deadline": None} for t, c, p in [
        ("Data Engineer", "Orange Côte d'Ivoire", "Abidjan"), ("Data Scientist", "Wave", "Dakar"), ("Analyste BI", "Ecobank", "Lomé"),
        ("Ingénieur IA", "MTN", "Douala"), ("Stage data", "Société Générale", "Abidjan"), ("Data Analyst", "Moov Africa", "Cotonou")]],
    "countries": [["Côte d'Ivoire", 5], ["Sénégal", 3], ["Cameroun", 2]], "period_from": (T - timedelta(days=7)).date().isoformat(),
    "period_to": T.date().isoformat(), "sources": [{"name": "Offres collectées par Onnka", "url": "x"}], "link": "https://onnka-site.vercel.app/fr/offres", "facts_text": ""})
OBS = item("observatoire", "countries", "Où recrutent les profils data et IA ?", {
    "title": "Où recrutent les profils data et IA ?", "series": [["Maroc", 8], ["Kenya", 8], ["Sénégal", 7], ["Afrique du Sud", 6], ["Côte d'Ivoire", 5], ["Guinée", 5]],
    "n": 72, "unit": "pays", "period_from": (T - timedelta(days=30)).date().isoformat(), "period_to": T.date().isoformat(),
    "method": "Offres collectées. Données propres à Onnka : elles reflètent les sources suivies, pas l'ensemble du marché.",
    "sources": [{"name": "Données Onnka (offres collectées)", "url": "x"}], "link": "https://onnka-site.vercel.app/fr/barometre", "facts_text": ""})
ORG = item("ecosysteme", "org", "Zindi", {
    "name": "Zindi", "org_kind": "Communautés", "category": "Communauté de data scientists", "city": "Le Cap", "country": "Afrique du Sud",
    "description": "Zindi organise des compétitions de data science pour résoudre des problèmes africains et réunit une communauté de plus de 50 000 data scientists.",
    "tags": ["Compétitions", "Data science"], "logo_url": None, "website": "https://zindi.africa", "sources": [{"name": "Annuaire Onnka", "url": "x"}],
    "link": "https://onnka-site.vercel.app/fr/annuaire/zindi", "facts_text": ""}, country="Afrique du Sud")
EVENT = item("actualites", "event", "Deep Learning Indaba 2027", {
    "title": "Deep Learning Indaba 2027", "organizer": "Deep Learning Indaba", "type": "Conférence", "format": "Présentiel",
    "city": "Kigali", "country": "Rwanda", "starts_at": (T + timedelta(days=18)).isoformat(), "price": "Gratuit",
    "sources": [{"name": "Deep Learning Indaba", "url": "x"}], "link": "https://onnka-site.vercel.app/fr/agenda/test", "facts_text": ""}, country="Rwanda")
ANALYSIS = dict(NEWS, rubric="analyses", fingerprint=fingerprint("analysis", NEWS["title"]))
ALL = [NEWS, ANALYSIS, JOB, OPP, WEEKLY, OBS, ORG, EVENT]
