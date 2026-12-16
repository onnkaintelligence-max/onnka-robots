"""The 54 African countries, with French and English names and the regions used on the site."""
from __future__ import annotations

import re
import unicodedata

WEST, CENTRAL, NORTH, EAST, SOUTH, OCEAN = (
    "Afrique de l'Ouest", "Afrique centrale", "Afrique du Nord", "Afrique de l'Est", "Afrique australe", "Océan Indien",
)

# iso2: (name used on the site [French], English name, region, extra aliases)
COUNTRIES: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "BJ": ("Bénin", "Benin", WEST, ()),
    "BF": ("Burkina Faso", "Burkina Faso", WEST, ()),
    "CV": ("Cap-Vert", "Cabo Verde", WEST, ("cape verde",)),
    "CI": ("Côte d'Ivoire", "Côte d'Ivoire", WEST, ("ivory coast", "cote divoire", "cote d ivoire")),
    "GM": ("Gambie", "Gambia", WEST, ("the gambia",)),
    "GH": ("Ghana", "Ghana", WEST, ()),
    "GN": ("Guinée", "Guinea", WEST, ("guinee conakry", "guinea conakry")),
    "GW": ("Guinée-Bissau", "Guinea-Bissau", WEST, ("guinea bissau",)),
    "LR": ("Liberia", "Liberia", WEST, ()),
    "ML": ("Mali", "Mali", WEST, ()),
    "MR": ("Mauritanie", "Mauritania", WEST, ()),
    "NE": ("Niger", "Niger", WEST, ()),
    "NG": ("Nigeria", "Nigeria", WEST, ()),
    "SN": ("Sénégal", "Senegal", WEST, ()),
    "SL": ("Sierra Leone", "Sierra Leone", WEST, ()),
    "TG": ("Togo", "Togo", WEST, ()),
    "AO": ("Angola", "Angola", CENTRAL, ()),
    "CM": ("Cameroun", "Cameroon", CENTRAL, ()),
    "CF": ("Centrafrique", "Central African Republic", CENTRAL, ("republique centrafricaine",)),
    "TD": ("Tchad", "Chad", CENTRAL, ()),
    "CG": ("Congo", "Republic of the Congo", CENTRAL, ("congo brazzaville", "congo-brazzaville")),
    "CD": ("RD Congo", "DR Congo", CENTRAL, ("rdc", "drc", "democratic republic of the congo", "republique democratique du congo", "congo kinshasa")),
    "GQ": ("Guinée équatoriale", "Equatorial Guinea", CENTRAL, ()),
    "GA": ("Gabon", "Gabon", CENTRAL, ()),
    "ST": ("Sao Tomé-et-Principe", "Sao Tome and Principe", CENTRAL, ()),
    "BI": ("Burundi", "Burundi", CENTRAL, ()),
    "DZ": ("Algérie", "Algeria", NORTH, ()),
    "EG": ("Égypte", "Egypt", NORTH, ()),
    "LY": ("Libye", "Libya", NORTH, ()),
    "MA": ("Maroc", "Morocco", NORTH, ()),
    "TN": ("Tunisie", "Tunisia", NORTH, ()),
    "SD": ("Soudan", "Sudan", NORTH, ()),
    "DJ": ("Djibouti", "Djibouti", EAST, ()),
    "ER": ("Érythrée", "Eritrea", EAST, ()),
    "ET": ("Éthiopie", "Ethiopia", EAST, ()),
    "KE": ("Kenya", "Kenya", EAST, ()),
    "RW": ("Rwanda", "Rwanda", EAST, ()),
    "SO": ("Somalie", "Somalia", EAST, ()),
    "SS": ("Soudan du Sud", "South Sudan", EAST, ()),
    "TZ": ("Tanzanie", "Tanzania", EAST, ()),
    "UG": ("Ouganda", "Uganda", EAST, ()),
    "BW": ("Botswana", "Botswana", SOUTH, ()),
    "LS": ("Lesotho", "Lesotho", SOUTH, ()),
    "MW": ("Malawi", "Malawi", SOUTH, ()),
    "MZ": ("Mozambique", "Mozambique", SOUTH, ()),
    "NA": ("Namibie", "Namibia", SOUTH, ()),
    "ZA": ("Afrique du Sud", "South Africa", SOUTH, ("rsa",)),
    "SZ": ("Eswatini", "Eswatini", SOUTH, ("swaziland",)),
    "ZM": ("Zambie", "Zambia", SOUTH, ()),
    "ZW": ("Zimbabwe", "Zimbabwe", SOUTH, ()),
    "KM": ("Comores", "Comoros", OCEAN, ()),
    "MG": ("Madagascar", "Madagascar", OCEAN, ()),
    "MU": ("Maurice", "Mauritius", OCEAN, ("ile maurice",)),
    "SC": ("Seychelles", "Seychelles", OCEAN, ()),
}
assert len(COUNTRIES) == 54

# Main cities → country, to locate jobs that only give a city.
CITIES: dict[str, str] = {
    "abidjan": "CI", "yamoussoukro": "CI", "bouake": "CI", "dakar": "SN", "thies": "SN", "lagos": "NG", "abuja": "NG", "ibadan": "NG",
    "port harcourt": "NG", "accra": "GH", "kumasi": "GH", "lome": "TG", "cotonou": "BJ", "porto-novo": "BJ", "ouagadougou": "BF",
    "bamako": "ML", "niamey": "NE", "conakry": "GN", "freetown": "SL", "monrovia": "LR", "banjul": "GM", "bissau": "GW", "praia": "CV",
    "nouakchott": "MR", "douala": "CM", "yaounde": "CM", "libreville": "GA", "brazzaville": "CG", "pointe-noire": "CG",
    "kinshasa": "CD", "lubumbashi": "CD", "goma": "CD", "bangui": "CF", "ndjamena": "TD", "n'djamena": "TD", "malabo": "GQ",
    "luanda": "AO", "bujumbura": "BI", "sao tome": "ST", "casablanca": "MA", "rabat": "MA", "marrakech": "MA", "tanger": "MA",
    "tangier": "MA", "fes": "MA", "tunis": "TN", "sfax": "TN", "sousse": "TN", "alger": "DZ", "algiers": "DZ", "oran": "DZ",
    "cairo": "EG", "le caire": "EG", "alexandria": "EG", "giza": "EG", "tripoli": "LY", "khartoum": "SD", "nairobi": "KE",
    "mombasa": "KE", "kisumu": "KE", "kigali": "RW", "kampala": "UG", "dar es salaam": "TZ", "dodoma": "TZ", "arusha": "TZ",
    "zanzibar": "TZ", "addis ababa": "ET", "addis-abeba": "ET", "addis abeba": "ET", "djibouti": "DJ", "asmara": "ER",
    "mogadishu": "SO", "juba": "SS", "johannesburg": "ZA", "cape town": "ZA", "pretoria": "ZA", "durban": "ZA", "le cap": "ZA",
    "gaborone": "BW", "windhoek": "NA", "lusaka": "ZM", "harare": "ZW", "bulawayo": "ZW", "lilongwe": "MW", "blantyre": "MW",
    "maputo": "MZ", "maseru": "LS", "mbabane": "SZ", "antananarivo": "MG", "port louis": "MU", "ebene": "MU", "moroni": "KM",
}


def fold(s: str) -> str:
    """Lowercase, no accents, simple spaces — for matching."""
    s = unicodedata.normalize("NFKD", (s or "").replace("’", "'")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9'&]+", " ", s).split())


_INDEX: dict[str, str] = {}
for iso, (fr, en, _r, aliases) in COUNTRIES.items():
    for name in (fr, en, iso.lower(), *aliases):
        _INDEX[fold(name)] = iso


def find_country(*texts: str | None) -> str | None:
    """Returns the ISO2 code of the first African country (or main city) found in the texts."""
    for text in texts:
        if not text:
            continue
        t = f" {fold(text)} "
        for name, iso in sorted(_INDEX.items(), key=lambda kv: -len(kv[0])):
            if len(name) > 2 and f" {name} " in t:
                return iso
        for city, iso in CITIES.items():
            if f" {fold(city)} " in t:
                return iso
        stripped = fold(text).strip()
        if stripped.upper() in COUNTRIES:
            return stripped.upper()
    return None


def find_city(text: str | None) -> str | None:
    if not text:
        return None
    t = f" {fold(text)} "
    for city in sorted(CITIES, key=len, reverse=True):
        if f" {fold(city)} " in t:
            return " ".join(w.capitalize() for w in city.split())
    return None


def city_country(city: str | None) -> str | None:
    """ISO2 code of the country of a known city ("Nairobi" -> "KE")."""
    if not city:
        return None
    key = fold(city)
    for name, iso in CITIES.items():
        if fold(name) == key:
            return iso
    return None


def country_name(iso: str) -> str:
    return COUNTRIES[iso][0]


def region_of(iso: str) -> str:
    return COUNTRIES[iso][2]
