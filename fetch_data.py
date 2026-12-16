#!/usr/bin/env python3
"""
OmU-Kino-Scraper (Version 2, Dezember 2026)

Quellen (alle am 12.12.2026 gegen die echten Seiten geprüft):
  1. allekinos.de        – Programm der laufenden Woche für alle Städte.
                           Struktur: pro Film ein <div class="row">, pro Kino ein
                           <div class="c"> gefolgt von genau 7 <p>-Feldern (eins je Tag).
                           Die Fassung steht im Link <a data-k="version">OmU</a>.
  2. Caligari FilmBühne  – offizielle Programm-Schnittstelle der Stadt Wiesbaden
                           (GraphQL, 30 Tage im Voraus, Fassung "OmU"/"DF" im Text).
  3. Murnau-Filmtheater  – eigene Programmseite (allekinos.de kennzeichnet dort
                           OmU-Vorstellungen nicht).
  3b. CinéMayence Mainz  – eigene Programmseite (fehlt bei allekinos.de ganz).
  4. Kinopolis           – Wochenübersicht "woche-2" (nächste Woche).

Nur OmU und OmeU werden übernommen, OV nicht.

Absicherung: Liefert eine Quelle einen Fehler oder plötzlich deutlich weniger
Filme als beim letzten Lauf, wird das letzte gute Ergebnis dieser Quelle aus
cache/<quelle>.json weiterverwendet und eine Warnung in data.json geschrieben.
Der GitHub-Workflow schlägt dann rot fehl (Mail von GitHub), die App zeigt aber
weiterhin die letzten guten Daten.
"""

import html as htmllib
import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

# ── Konfiguration ─────────────────────────────────────────────────────────────

TZ = ZoneInfo("Europe/Berlin")

CITIES = [
    {"name": "Wiesbaden",         "slug": "Wiesbaden",         "optional": False},
    {"name": "Mainz",             "slug": "Mainz",             "optional": False},
    {"name": "Frankfurt am Main", "slug": "Frankfurt am Main", "optional": True},
    {"name": "Darmstadt",         "slug": "Darmstadt",         "optional": True},
    {"name": "Sulzbach (Taunus)", "slug": "Sulzbach (Taunus)", "optional": True},
    # Umland mit gelegentlichen OmU-Vorstellungen (in der App standardmäßig ausgeblendet)
    {"name": "Hofheim am Taunus",   "slug": "Hofheim am Taunus",   "optional": True},
]
CITY_OPTIONAL = {c["name"]: c["optional"] for c in CITIES}

ALLEKINOS_URL = "https://allekinos.de/programm"
ALLEKINOS_BASE = "https://allekinos.de"

CALIGARI_URL = "https://caligari.wiesbaden.de/api/graphql/"
CALIGARI_BASE = "https://caligari.wiesbaden.de"
CALIGARI_CINEMA = "Caligari FilmBühne Wiesbaden"   # gleicher Name wie bei allekinos.de
CALIGARI_ADDRESS = "Marktplatz 9"
CALIGARI_DAYS = 30

MURNAU_URL = "https://www.murnau-stiftung.de/index.php/filmtheater/kinoprogramm"
MURNAU_BASE = "https://www.murnau-stiftung.de"
MURNAU_CINEMA = "Murnau-Filmtheater"               # gleicher Name wie bei allekinos.de
MURNAU_ADDRESS = "Murnaustraße 6"
MURNAU_DAYS = 60

KP_BASE = "https://www.kinopolis.de"
# Kinonamen exakt wie bei allekinos.de, damit die App sie zusammenführt
KINOPOLIS_VENUES = [
    {"code": "su", "cinema": "Kinopolis Main-Taunus", "city": "Sulzbach (Taunus)"},
    {"code": "kp", "cinema": "Kinopolis Darmstadt",   "city": "Darmstadt"},
    {"code": "cd", "cinema": "Citydome Darmstadt",    "city": "Darmstadt"},
    {"code": "rx", "cinema": "programmkino rex",      "city": "Darmstadt"},
]

OMDB_KEY = os.environ.get("OMDB_API_KEY", "")
TMDB_KEY = os.environ.get("TMDB_API_KEY", "")
TMDB_IMG = "https://image.tmdb.org/t/p/w500"
HEADERS = {"User-Agent": (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)}

CACHE_DIR = Path("cache")
MAX_URL_LEN = 400
MAX_JSON_MB = 8
# Liefert eine Quelle weniger als diesen Anteil der Filme des letzten guten
# Laufs (und der letzte Lauf hatte mindestens MIN_FOR_DROP_CHECK), gilt sie als verdächtig.
DROP_RATIO = 0.3
MIN_FOR_DROP_CHECK = 4

omdb_cache: dict = {}
tmdb_cache: dict = {}

TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
# OmU, OmeU, OmdU, "OmU, 3D" … – aber nicht OV
OMU_RE = re.compile(r"\bOm[a-z]{0,2}U\b", re.IGNORECASE)
MONTHS = {
    "jan": 1, "feb": 2, "mär": 3, "mrz": 3, "mar": 3, "apr": 4, "mai": 5,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "okt": 10, "oct": 10,
    "nov": 11, "dez": 12, "dec": 12,
}

# ── Manual poster overrides for films absent from TMDb/OMDb/allekinos.de ─────
# Keys are lowercased substrings of the film title.
MANUAL_POSTERS: dict[str, str] = {
    "be hippie": "https://www.archenoah-film.de/wp-content/uploads/2025/04/Be_Hippie_niemiecki_do_druku-scaled.jpg",
}

def manual_poster(title: str) -> str:
    """Return a hardcoded poster URL for films not found in any database."""
    tl = title.lower()
    for key, url in MANUAL_POSTERS.items():
        if key in tl:
            return url
    return ""


def get_omdb(title: str, year: str | None = None) -> dict:
    if not OMDB_KEY:
        return {}
    key = f"{title}|{year}"
    if key in omdb_cache:
        return omdb_cache[key]

    def _query(params: dict) -> dict:
        try:
            r = requests.get("https://www.omdbapi.com/", params=params, timeout=6)
            d = r.json()
            if d.get("Response") == "True":
                return {
                    "imdb_rating": d.get("imdbRating", ""),
                    "imdb_id":     d.get("imdbID", ""),
                    "poster_omdb": d.get("Poster", ""),
                    "plot":        d.get("Plot", ""),
                    "director":    d.get("Director", ""),
                    "actors":      d.get("Actors", ""),
                }
        except Exception:
            pass
        return {}

    def _query_by_id(imdb_id: str) -> dict:
        return _query({"apikey": OMDB_KEY, "i": imdb_id, "type": "movie", "plot": "full"})

    base = {"apikey": OMDB_KEY, "t": title, "type": "movie", "plot": "full"}

    # 1) Exact title + year
    params = {**base}
    if year:
        params["y"] = year
    result = _query(params)

    # 2) Exact title without year
    if not result and year:
        result = _query(base)

    # 3) Simplified title (strip subtitle after " – " / " - " / ": ")
    short_title = re.split(r'\s+[–—-]\s+|\s*:\s+', title, maxsplit=1)[0].strip()
    if not result and short_title != title:
        p3 = {**base, "t": short_title}
        if year:
            p3["y"] = year
        result = _query(p3)
        if not result and year:
            result = _query({**base, "t": short_title})

    # NOTE: OMDb search mode (s=) was tried but removed – it returns false positives
    # for German-titled films (e.g. "Das Drama" matches random English films).
    # TMDb integration (see TMDB_API_KEY) is the correct long-term fix.

    omdb_cache[key] = result
    return result

def get_tmdb(title: str, year: str | None = None) -> dict:
    """
    Query TMDb for movie metadata.  Returns the same keys as get_omdb() so the
    two enrichment functions are interchangeable.  TMDb covers German-titled and
    international films far better than OMDb.
    Requires TMDB_API_KEY env variable (free account at themoviedb.org).
    """
    if not TMDB_KEY:
        return {}
    key = f"{title}|{year}"
    if key in tmdb_cache:
        return tmdb_cache[key]

    now_year = datetime.now().year

    def _search_all(query: str) -> list[dict]:
        """Return all TMDb results for a query (no year filter – we do that ourselves)."""
        params: dict = {"api_key": TMDB_KEY, "query": query}
        try:
            r = requests.get(
                "https://api.themoviedb.org/3/search/movie",
                params=params, timeout=8,
            )
            return r.json().get("results", [])
        except Exception:
            return []

    def _year_score(hit: dict) -> int:
        """
        Score a TMDb result by year plausibility.
        Films currently in German cinemas are almost always ≤ 3 years old.
        If the caller supplied a known year (from the scraped page), use that;
        otherwise apply a recency window.

        Returns:
          3  – strong match (within ±1 of known year, or released ≤ 2 years ago)
          1  – acceptable  (within ±3, or released 3–4 years ago)
         -1  – weak        (older but plausible)
        -99  – implausible (e.g. a 2005 film when we know year=2025)
        """
        release = (hit.get("release_date") or "")[:4]
        if not release or not release.isdigit():
            return 0  # no date → neutral
        hy = int(release)
        if year:
            ky = int(year)
            diff = abs(hy - ky)
            if diff <= 1: return 3
            if diff <= 3: return 1
            return -99           # year mismatch → almost certainly wrong film
        else:
            # No known year: cinema programmes show mostly recent releases
            age = now_year - hy
            if age <= 2:  return 3
            if age <= 4:  return 1
            if age <= 10: return -1
            return -99           # very old film unlikely without year confirmation

    def _best(results: list[dict]) -> dict:
        """Pick the highest-scoring result; return {} if best score is implausible."""
        if not results:
            return {}
        scored = sorted(results, key=_year_score, reverse=True)
        best = scored[0]
        if _year_score(best) <= -99:
            return {}   # refuse to return an implausible match
        return best

    def _title_variants(t: str) -> list[str]:
        """
        Return title search candidates in priority order:
        1. Exact title as given
        2. Content in parentheses  ← "VERFLUCHT NORMAL (I swear)" → "I swear"
        3. Title without parenthetical content
        4. Title without subtitle after " – " / " - " / ": "
        Duplicates are silently skipped.
        """
        seen: set[str] = set()
        out: list[str] = []
        def add(s: str) -> None:
            s = s.strip()
            if s and s not in seen:
                seen.add(s); out.append(s)
        add(t)
        for m in re.finditer(r'\(([^)]{2,})\)', t):
            add(m.group(1))
        no_paren = re.sub(r'\s*\([^)]*\)', '', t).strip()
        add(no_paren)
        add(re.split(r'\s+[–—-]\s+|\s*:\s+', no_paren, maxsplit=1)[0])
        return out

    hit: dict = {}
    newest_fallback: dict = {}   # most recent result seen across all variants

    for variant in _title_variants(title):
        candidates = _search_all(variant)
        if candidates and not newest_fallback:
            # Keep the most recently released result as a last-resort fallback
            newest_fallback = max(
                candidates,
                key=lambda h: h.get("release_date") or "",
            )
        hit = _best(candidates)
        if hit:
            break

    # If no plausible hit found after all variants, use the most recent result
    if not hit:
        hit = newest_fallback

    if not hit:
        tmdb_cache[key] = {}
        return {}

    movie_id = hit.get("id")
    poster_path = hit.get("poster_path") or ""
    overview = hit.get("overview") or ""
    release_year = (hit.get("release_date") or "")[:4]

    # Fetch external IDs (incl. imdb_id) + credits from detail endpoint
    imdb_id = ""
    director = ""
    actors = ""
    try:
        detail = requests.get(
            f"https://api.themoviedb.org/3/movie/{movie_id}",
            params={"api_key": TMDB_KEY, "append_to_response": "external_ids,credits", "language": "de"},
            timeout=8,
        ).json()
        imdb_id = detail.get("external_ids", {}).get("imdb_id") or ""
        credits = detail.get("credits", {})
        director = ", ".join(
            p["name"] for p in credits.get("crew", []) if p.get("job") == "Director"
        )[:100]
        actors = ", ".join(
            p["name"] for p in credits.get("cast", [])[:4]
        )
        # Always prefer German overview from detail endpoint; keep English as fallback
        if detail.get("overview"):
            overview = detail["overview"]
    except Exception:
        pass

    result = {
        "imdb_rating": "",           # TMDb doesn't expose IMDb rating; OMDb used for this
        "tmdb_rating": str(round(hit.get("vote_average", 0), 1)) if hit.get("vote_average") else "",
        "tmdb_id":     str(movie_id) if movie_id else "",
        "imdb_id":     imdb_id,
        "poster_omdb": f"{TMDB_IMG}{poster_path}" if poster_path else "",
        "plot":        overview,
        "director":    director,
        "actors":      actors,
    }
    tmdb_cache[key] = result
    return result


def get_enrichment(title: str, year: str | None = None) -> dict:
    """
    Merge TMDb (posters, plot, cast, imdb_id) with OMDb (imdb_rating).
    TMDb is tried first for everything; OMDb fills in the rating gap.
    """
    tmdb = get_tmdb(title, year)
    omdb = get_omdb(title, year)

    # Prefer TMDb for everything except IMDb rating
    return {
        "imdb_rating": omdb.get("imdb_rating", ""),
        "tmdb_rating": tmdb.get("tmdb_rating", ""),
        "tmdb_id":     tmdb.get("tmdb_id", ""),
        "imdb_id":     tmdb.get("imdb_id") or omdb.get("imdb_id", ""),
        "poster_omdb": tmdb.get("poster_omdb") or omdb.get("poster_omdb", ""),
        "plot":        tmdb.get("plot") or omdb.get("plot", ""),
        "director":    tmdb.get("director") or omdb.get("director", ""),
        "actors":      tmdb.get("actors") or omdb.get("actors", ""),
    }



# ── Allgemeine Hilfsfunktionen ────────────────────────────────────────────────

class StructureError(Exception):
    """Die Seite sieht anders aus als erwartet – lieber alte Daten behalten."""


def today_local() -> date:
    return datetime.now(TZ).date()


def resolve_year(day: int, month: int, ref: date) -> date | None:
    """Datum ohne Jahr → das Jahr wählen, das am nächsten an ref liegt
    (löst den Jahreswechsel Dez/Jan korrekt)."""
    best = None
    for y in (ref.year - 1, ref.year, ref.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if best is None or abs((d - ref).days) < abs((best - ref).days):
            best = d
    return best


def parse_day_label(text: str, ref: date) -> date | None:
    """'Sa. 12. Dez.' · 'Sa.  19.12.' · 'Heute' · 'Morgen' → date"""
    t = " ".join(text.split()).lower()
    if t.startswith("heute"):
        return ref
    if t.startswith("morgen"):
        return ref + timedelta(days=1)
    m = re.search(r"(\d{1,2})\.\s*(\d{1,2})\.", t)
    if m:
        return resolve_year(int(m.group(1)), int(m.group(2)), ref)
    m = re.search(r"(\d{1,2})\.\s*([a-zäöü]{3,})", t)
    if m:
        month = MONTHS.get(m.group(2)[:3])
        if month:
            return resolve_year(int(m.group(1)), month, ref)
    return None


def norm_key(title: str) -> str:
    """Vergleichsschlüssel für Filmtitel aus verschiedenen Quellen:
    'Chopin – Eine Sonate in Paris' == 'Chopin - Eine Sonate in Paris',
    '2 Aile Arasinda (türk.) / 2 Aile Arasında' == '2 Aile Arasında' usw."""
    t = title.split(" / ")[0]
    t = re.sub(r"\([^)]*\)", " ", t)
    t = t.replace("ı", "i").replace("ß", "ss")
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def clean_url(url: str, base: str = "") -> str:
    if not url or url.startswith("data:") or url.startswith("#"):
        return ""
    if base and not url.startswith("http"):
        url = base + ("" if url.startswith("/") else "/") + url
    return url[:MAX_URL_LEN]


def norm_time(t: str) -> str | None:
    m = TIME_RE.search(t or "")
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def prettify_caps(title: str) -> str:
    """'GLAUBE (Los Domingos)' → 'Glaube (Los Domingos)'"""
    def fix(w: str) -> str:
        letters = [c for c in w if c.isalpha()]
        if len(letters) > 1 and all(c.isupper() for c in letters):
            return w[0] + w[1:].lower()
        return w
    return " ".join(fix(w) for w in title.split())


def parse_runtime(text: str) -> int | None:
    m = re.search(r"(\d+)\s*Std\.\s*(\d+)\s*Min", text)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    m = re.search(r"(\d+)\s*Std\.", text)
    if m:
        return int(m.group(1)) * 60
    m = re.search(r"(\d+)\s*Min", text)
    return int(m.group(1)) if m else None


def new_movie(title, city, cinema, address, showtimes, **meta) -> dict:
    return {
        "city": city,
        "title": title.strip(),
        "genres": meta.get("genres") or [],
        "year": meta.get("year"),
        "runtime": meta.get("runtime"),
        "fsk": meta.get("fsk"),
        "poster": meta.get("poster") or "",
        "plot": meta.get("plot") or "",
        "cinemas": [{
            "name": cinema,
            "address": address or "",
            "city": city,
            "showtimes": showtimes,
        }],
    }


# ── HTTP mit Wiederholung ─────────────────────────────────────────────────────
# Kurze Aussetzer (Zeitüberschreitung, SSL-Fehler, 5xx) sind bei kleinen Kinoseiten
# häufig. Darum jeden Abruf bis zu 3-mal versuchen, mit Pause dazwischen.

RETRY_WAITS = (5, 20)


def http(method: str, url: str, **kw) -> requests.Response:
    kw.setdefault("timeout", 30)
    kw.setdefault("headers", HEADERS)
    last = None
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            r = requests.request(method, url, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as exc:
            last = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status is not None and 400 <= status < 500 and status != 429:
                raise           # 404 & Co.: Wiederholen bringt nichts
            if attempt < len(RETRY_WAITS):
                print(f"    … {url[:60]}: {type(exc).__name__}, neuer Versuch in {RETRY_WAITS[attempt]} s")
                time.sleep(RETRY_WAITS[attempt])
    raise last


# ── Quelle 1: allekinos.de ────────────────────────────────────────────────────

def parse_allekinos(html: str, city: str, ref: date) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    day_divs = soup.select("div.day")
    dates = [parse_day_label(d.get_text(" ", strip=True), ref) for d in day_divs]
    if not dates or any(d is None for d in dates):
        raise StructureError(f"allekinos {city}: Tageszeile nicht lesbar: "
                             f"{[d.get_text(' ', strip=True) for d in day_divs][:8]}")
    # Die Tageszeile ist lesbar → Seite hat die erwartete Struktur. Keine Filmzeilen
    # sind dann ein echtes "heute nichts" (ein plötzlicher Einbruch fängt run_source ab).
    rows = soup.select("div.row")

    movies = []
    for row in rows:
        h2 = row.find("h2")
        if not h2:
            continue
        versions = [a.get_text(strip=True) for a in h2.select('a[data-k="version"]')]
        if not versions:
            # Fallback, falls die Fassung irgendwann wieder als Text im Titel steht
            m = re.search(r"\(([^)]*)\)\s*$", h2.get_text(" ", strip=True))
            versions = [m.group(1)] if m else []
        if not any(OMU_RE.search(v) for v in versions):
            continue

        film_a = h2.select_one('a[data-k="film"]')
        title = film_a.get_text(" ", strip=True) if film_a else \
            re.sub(r"\s*\([^)]*\)\s*$", "", h2.get_text(" ", strip=True))

        poster = ""
        prev = row.find_previous_sibling()
        if prev is not None and "mp" in (prev.get("class") or []):
            img = prev.find("img")
            if img:
                poster = clean_url(img.get("src") or img.get("data-src") or "", ALLEKINOS_BASE)

        mi = row.select_one("div.mi")
        mi_text = mi.get_text(" ", strip=True) if mi else ""
        genres = [a.get_text(strip=True) for a in (mi.select('a[data-k="genre"]') if mi else [])]
        year_m = re.search(r"\b(19\d{2}|20\d{2})\b", mi_text)
        fsk_m = re.search(r"FSK\s*(\d+)", mi_text)
        md = row.select_one("div.md")
        plot = htmllib.unescape(md.get("title") or md.get_text(" ", strip=True)) if md else ""

        # Kinos und Spielzeiten: <div class="c"> + 7 <p> (ein Feld je Tag)
        current = None
        cell_idx = 0
        cinema_blocks = []
        for child in row.find_all(recursive=False):
            classes = child.get("class") or []
            if child.name == "div" and "c" in classes:
                if current is not None and cell_idx != len(dates):
                    raise StructureError(f"allekinos {city} / {title}: {cell_idx} statt {len(dates)} Tagesfelder")
                kino_a = child.select_one('a[data-k="kino"]')
                name = (kino_a.get("data-v") or kino_a.get_text(strip=True)) if kino_a else child.get_text(" ", strip=True)
                addr_div = child.find("div")
                current = {"name": name.strip(), "address": addr_div.get_text(" ", strip=True) if addr_div else "",
                           "showtimes": []}
                cinema_blocks.append(current)
                cell_idx = 0
            elif child.name == "p" and "e" not in classes and current is not None:
                if cell_idx >= len(dates):
                    raise StructureError(f"allekinos {city} / {title}: mehr Tagesfelder als Tage")
                d = dates[cell_idx]
                for el in child.find_all(["a", "span"]):
                    if "past" in (el.get("class") or []):
                        continue  # heute schon gelaufen
                    t = norm_time(el.get_text(strip=True))
                    if t:
                        current["showtimes"].append({
                            "date": d.isoformat(), "time": t,
                            "url": clean_url(el.get("href") or "") if el.name == "a" else "",
                        })
                cell_idx += 1
        if current is not None and cell_idx != len(dates):
            raise StructureError(f"allekinos {city} / {title}: {cell_idx} statt {len(dates)} Tagesfelder")

        for cb in cinema_blocks:
            if not cb["showtimes"]:
                continue
            movies.append(new_movie(
                title, city, cb["name"], cb["address"], cb["showtimes"],
                genres=genres, year=year_m.group(1) if year_m else None,
                runtime=parse_runtime(mi_text), fsk=fsk_m.group(1) if fsk_m else None,
                poster=poster, plot=plot))
    return movies


def fetch_allekinos(city_cfg: dict, ref: date) -> list[dict]:
    r = http("GET", ALLEKINOS_URL, params={"stadt": city_cfg["slug"]})
    return parse_allekinos(r.text, city_cfg["name"], ref)


# ── Quelle 2: Caligari (offizielle Schnittstelle der Stadt Wiesbaden) ────────

CALIGARI_QUERY = """query SearchEvents($searchInput: SearchInput!) {
  searchEvents(input: $searchInput) {
    total
    results { id teaser { __typename ... on EventTeaser {
      headline text venue link { url }
      asset(variant: "teaser") { ... on Image { original { url } } }
      schedulings { start }
    } } }
  }
}"""


def caligari_payload(offset: int) -> dict:
    return {
        "operationName": "SearchEvents",
        "query": CALIGARI_QUERY,
        "variables": {"searchInput": {
            "archive": False,
            "context": {
                "options": {"sameNavigation": True},
                "resourceLocation": "/microsite/caligari-filmbuehne/programmuebersicht/aktuelles-programm.php",
                "urlBasePath": "/programmuebersicht/aktuelles-programm",
            },
            "filter": [
                {"groups": ["160418"], "key": "fil-1"},
                {"categories": ["323863"], "key": "fil-2"},
                {"key": "fil-3", "relativeDateRange": {"after": f"P{CALIGARI_DAYS}D"}},
            ],
            "offset": offset, "limit": 100,
            "sort": [{"date": "ASC"}],
        }},
    }


def parse_caligari(results: list[dict], ref: date) -> list[dict]:
    movies = []
    for res in results:
        t = res.get("teaser") or {}
        headline = htmllib.unescape(t.get("headline") or "").replace("\xa0", " ").strip()
        text = htmllib.unescape(t.get("text") or "").replace("\xa0", " ")
        parts = [p.strip() for p in text.split("|")]
        info = parts[0] if parts else ""
        if not (OMU_RE.search(info) or OMU_RE.search(headline)):
            continue
        title = re.sub(r"\s*\*{2,}.*$", "", headline)              # "***Tickets ab …***"
        title = re.sub(r"\s*\((?:Om[a-z]{0,2}U)\)\s*$", "", title, flags=re.I).strip()
        showtimes = []
        for s in t.get("schedulings") or []:
            try:
                dt = datetime.fromisoformat(s["start"]).astimezone(TZ)
            except (KeyError, ValueError):
                continue
            showtimes.append({
                "date": dt.date().isoformat(), "time": dt.strftime("%H:%M"),
                "url": clean_url((t.get("link") or {}).get("url") or "", CALIGARI_BASE),
            })
        if not showtimes:
            continue
        year_m = re.search(r"\b(19\d{2}|20\d{2})\b", info)
        fsk_m = re.search(r"FSK:\s*ab\s*(\d+)", info)
        poster = ((t.get("asset") or {}).get("original") or {}).get("url") or ""
        plot = " | ".join(parts[1:]).strip().rstrip("…").strip()
        movies.append(new_movie(
            title, "Wiesbaden", CALIGARI_CINEMA, CALIGARI_ADDRESS, showtimes,
            year=year_m.group(1) if year_m else None, runtime=parse_runtime(info),
            fsk=fsk_m.group(1) if fsk_m else None, poster=clean_url(poster), plot=plot))
    return movies


def fetch_caligari(ref: date) -> list[dict]:
    results, offset, total = [], 0, None
    while total is None or offset < total:
        r = http("POST", CALIGARI_URL, json=caligari_payload(offset),
                          headers={**HEADERS, "Origin": CALIGARI_BASE,
                                   "Referer": CALIGARI_BASE + "/programmuebersicht/aktuelles-programm"},
                          timeout=30)
        r.raise_for_status()
        j = r.json()
        if j.get("errors"):
            raise StructureError(f"Caligari-Schnittstelle meldet Fehler: {j['errors']}")
        se = j["data"]["searchEvents"]
        total = se["total"]
        batch = se["results"]
        if not batch:
            break
        results += batch
        offset += len(batch)
        if offset > 1000:
            break
    if total and not results:
        raise StructureError("Caligari: total > 0, aber keine Ergebnisse")
    return parse_caligari(results, ref)


# ── Quelle 3: Murnau-Filmtheater ──────────────────────────────────────────────

def parse_murnau(html: str, ref: date) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.select(".views-row")
    if not rows:
        raise StructureError("Murnau: keine Programmzeilen gefunden")
    cutoff = ref + timedelta(days=MURNAU_DAYS)
    by_title: dict[str, dict] = {}
    for row in rows:
        date_el = row.select_one(".views-field-field-cinema-show-date")
        time_el = row.select_one(".views-field-field-cinema-show-date-1")
        title_el = row.select_one(".views-field-field-cinema-show-movie")
        if not (date_el and time_el and title_el):
            continue
        raw_title = " ".join(title_el.get_text(" ", strip=True).split())
        vm = re.search(r"\(([^)]*)\)\s*$", raw_title)
        if not vm or not OMU_RE.search(vm.group(1)):
            continue
        dm = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", date_el.get_text(strip=True))
        t = norm_time(time_el.get_text(" ", strip=True))
        if not dm or not t:
            continue
        d = date(int(dm.group(3)), int(dm.group(2)), int(dm.group(1)))
        if d < ref or d > cutoff:
            continue
        title = prettify_caps(raw_title[:vm.start()].strip())
        ticket = row.select_one(".views-field-field-dd-cinema-show-ticket a")
        url = clean_url(ticket.get("href") or "", MURNAU_BASE) if ticket else ""
        poster = ""
        img = row.find("img")
        if img:
            poster = clean_url(img.get("src") or img.get("data-src") or "", MURNAU_BASE)
        entry = by_title.setdefault(title, {"showtimes": [], "poster": poster})
        entry["poster"] = entry["poster"] or poster
        entry["showtimes"].append({"date": d.isoformat(), "time": t, "url": url})
    return [new_movie(title, "Wiesbaden", MURNAU_CINEMA, MURNAU_ADDRESS, e["showtimes"], poster=e["poster"])
            for title, e in by_title.items()]


def fetch_murnau(ref: date) -> list[dict]:
    r = http("GET", MURNAU_URL)
    return parse_murnau(r.text, ref)


# ── Quelle 3b: CinéMayence Mainz (kommunales Kino, nicht bei allekinos.de) ───

CINEMAYENCE_URL = "https://www.cinemayence.de/programm.html"
CINEMAYENCE_BASE = "https://www.cinemayence.de/"
CINEMAYENCE_CINEMA = "CinéMayence"
CINEMAYENCE_ADDRESS = "Schillerstraße 11"
CINEMAYENCE_BOOKING = "https://cinemayence.online/reservierung-online/"
# "OmU", "OmeU" … oder ausgeschrieben "mit engl. UT" / "mit deutschen Untertiteln"
SUBTITLE_RE = re.compile(r"mit\s+(?:dt\.|deutschen|engl\.|englischen)\s+(?:UT|Untertitel)", re.IGNORECASE)


def parse_cinemayence(html, ref: date) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")   # bytes → Zeichensatz aus <meta> (iso-8859-1)
    blocks = soup.select("span.Filmdatum")
    if not blocks:
        # Kommt in Programmpausen vor (z. B. Weihnachten) – kein Fehler
        print("    (CinéMayence: derzeit keine Termine auf der Programmseite)")
        return []
    movies = []
    for dspan in blocks:
        zspan = dspan.find_next("span", class_="Filmzeit")
        title_el = dspan.find_next("div", class_="Filmtitel")
        stab_el = dspan.find_next("div", class_="Stabtext")
        nxt = dspan.find_next("span", class_="Filmdatum")
        # Titel/Stabtext müssen zu diesem Termin gehören (vor dem nächsten Datum stehen)
        if not title_el or (nxt is not None and title_el not in nxt.find_all_previous("div", class_="Filmtitel")):
            continue
        stab = stab_el.get_text(" ", strip=True) if stab_el else ""
        if not (OMU_RE.search(stab) or SUBTITLE_RE.search(stab)):
            continue
        date_text = dspan.get_text(" ", strip=True)
        nums = [(int(d), int(m)) for d, m in re.findall(r"(\d{1,2})\.(\d{1,2})\.", date_text)]
        days = [resolve_year(d, m, ref) for d, m in nums]
        days = [d for d in days if d]
        if " bis " in date_text and len(days) == 2 and 0 <= (days[1] - days[0]).days <= 31:
            days = [days[0] + timedelta(days=i) for i in range((days[1] - days[0]).days + 1)]
        time_text = (zspan.get_text(" ", strip=True) if zspan else "") or \
            re.sub(r"(\d{1,2})\.(\d{1,2})\.", " ", date_text)
        times = [norm_time(t.replace(".", ":")) for t in re.findall(r"\d{1,2}[:.]\d{2}", time_text)]
        times = [t for t in times if t]
        if not days or not times:
            continue
        showtimes = [{"date": d.isoformat(), "time": t, "url": CINEMAYENCE_BOOKING}
                     for d in days for t in times if d >= ref]
        if not showtimes:
            continue
        poster = ""
        pic = dspan.find_previous("span", class_="rightfloatBild")
        if pic and pic.find_next("span", class_="Filmdatum") is dspan and pic.find("img"):
            poster = clean_url(pic.find("img").get("src") or "", CINEMAYENCE_BASE.rstrip("/"))
        year_m = re.search(r"\b(19\d{2}|20\d{2})\b", stab)
        fsk_m = re.search(r"FSK:?\s*(?:ab\s*)?(\d+)", stab)
        movies.append(new_movie(
            title_el.get_text(" ", strip=True), "Mainz", CINEMAYENCE_CINEMA, CINEMAYENCE_ADDRESS, showtimes,
            year=year_m.group(1) if year_m else None, runtime=parse_runtime(stab),
            fsk=fsk_m.group(1) if fsk_m else None, poster=poster))
    return movies


def fetch_cinemayence(ref: date) -> list[dict]:
    r = http("GET", CINEMAYENCE_URL)
    return parse_cinemayence(r.content, ref)


# ── Quelle 4: Kinopolis, nächste Woche ────────────────────────────────────────

KP_SECTION_COUNTS: dict[str, int] = {}


def parse_kinopolis(html: str, cinema: str, city: str, ref: date) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    sections = soup.select("section.movie")
    KP_SECTION_COUNTS[cinema] = len(sections)
    movies = []
    for sec in sections:
        h2 = sec.find("h2")
        if not h2:
            continue
        if not sec.select(".tech__omu"):
            continue
        raw = " ".join((h2.find("a") or h2).get_text(" ", strip=True).split())
        title = raw.split(" / ")[0].strip()
        title = re.sub(r"\s*\([a-zäöü]+\.\)", "", title).strip()   # "(türk.)", "(engl.)"

        # Tages-Navigation: nur Einträge mit Datum (der letzte ist "» Weitere Spielzeiten")
        navs = []
        for n in sec.select(".prog-nav__link"):
            d = parse_day_label(n.get_text(" ", strip=True), ref)
            if d:
                navs.append(d)
        wrappers = sec.select(".prog-day__wrapper")
        if len(navs) != len(wrappers):
            raise StructureError(f"Kinopolis {cinema} / {title}: {len(navs)} Tage, {len(wrappers)} Spalten")

        showtimes = []
        for d, wr in zip(navs, wrappers):
            for cont in wr.select(".prog2__cont"):
                if not cont.select(".tech__omu"):
                    continue
                a = cont.select_one("a.prog2__time") or cont.find("a", href=re.compile(r"/vorstellung/"))
                t = norm_time(a.get_text(strip=True)) if a else None
                if t:
                    showtimes.append({"date": d.isoformat(), "time": t,
                                      "url": clean_url(a.get("href") or "", KP_BASE)})
        if not showtimes:
            continue
        poster = ""
        for img in sec.find_all("img"):
            src = img.get("data-src") or img.get("src") or ""
            if "plakate_" in src:
                poster = clean_url(src, KP_BASE)
                break
        text = sec.get_text(" ", strip=True)
        year_m = re.search(r"Produktionsjahr:\s*(\d{4})", text)
        rt_m = re.search(r"Dauer:\s*(\d+)\s*Minuten", text)
        fsk_m = re.search(r"FSK:\s*(?:ab\s*)?(\d+)", text)
        movies.append(new_movie(
            title, city, cinema, "", showtimes, year=year_m.group(1) if year_m else None,
            runtime=int(rt_m.group(1)) if rt_m else None, fsk=fsk_m.group(1) if fsk_m else None,
            poster=poster))
    return movies


def fetch_kinopolis(venue: dict, ref: date) -> list[dict]:
    r = http("GET", f"{KP_BASE}/{venue['code']}/programm/woche-2")
    return parse_kinopolis(r.text, venue["cinema"], venue["city"], ref)


# ── Absicherung: Cache je Quelle ──────────────────────────────────────────────

def cache_path(name: str) -> Path:
    return CACHE_DIR / (re.sub(r"[^A-Za-z0-9_-]+", "_", name) + ".json")


def load_cache(name: str) -> list[dict] | None:
    p = cache_path(name)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))["movies"]
    except Exception:
        return None


def save_cache(name: str, movies: list[dict]) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    cache_path(name).write_text(json.dumps(
        {"saved_at": datetime.now(timezone.utc).isoformat(), "movies": movies},
        ensure_ascii=False), encoding="utf-8")


FAIL_FILE = "_fehlschlaege.json"
WARN_AFTER_FAILS = 2   # erst beim 2. Fehlschlag in Folge warnen (rot + Mail)


def _load_fails() -> dict:
    try:
        return json.loads((CACHE_DIR / FAIL_FILE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_fails(fails: dict) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    (CACHE_DIR / FAIL_FILE).write_text(json.dumps(fails, ensure_ascii=False, indent=1), encoding="utf-8")


def run_source(name: str, fn, warnings: list[str], status: dict, check_drop: bool = True) -> list[dict]:
    """Quelle abrufen. Bei Fehler oder verdächtig wenigen Filmen: letztes gutes Ergebnis.
    Eine Warnung (→ roter Lauf, Mail) gibt es erst, wenn die Quelle mehrmals hintereinander
    Probleme hat – ein einzelner Aussetzer wird still mit dem Cache überbrückt."""
    cached = load_cache(name)
    fails = _load_fails()

    def failed(msg: str, result: list[dict]) -> list[dict]:
        n = fails.get(name, 0) + 1
        fails[name] = n
        _save_fails(fails)
        if n >= WARN_AFTER_FAILS:
            print("  ✗", msg, f"({n}. Mal in Folge)")
            warnings.append(f"{msg} ({n}. Mal in Folge)")
        else:
            print("  ·", msg, "(1. Mal – noch keine Warnung, letzte gute Daten werden genutzt)")
        status[name] = {"ok": False, "count": len({norm_key(m['title']) for m in result}),
                        "from_cache": cached is not None, "fails_in_row": n}
        return result

    try:
        movies = fn()
    except Exception as exc:
        return failed(f"{name}: Fehler – {type(exc).__name__}: {str(exc)[:200]}", cached or [])

    n_new = len({norm_key(m["title"]) for m in movies})
    n_old = len({norm_key(m["title"]) for m in (cached or [])})
    if check_drop and cached and n_old >= MIN_FOR_DROP_CHECK and n_new < n_old * DROP_RATIO:
        return failed(f"{name}: nur {n_new} Filme statt bisher {n_old} – verwende letzte gute Daten", cached)

    print(f"  ✓ {name}: {n_new} OmU-Filme")
    save_cache(name, movies)
    if fails.pop(name, None) is not None:
        _save_fails(fails)
    status[name] = {"ok": True, "count": n_new, "from_cache": False}
    return movies


# ── Zusammenführen ────────────────────────────────────────────────────────────

def merge_all(entries: list[dict], ref: date) -> dict[str, list[dict]]:
    """Gleiche Filme (auch mit leicht anderem Titel) je Stadt zusammenführen,
    Kinos nach Namen zusammenführen, doppelte Zeiten entfernen, Vergangenes weglassen."""
    canonical: dict[str, str] = {}
    cities: dict[str, dict[str, dict]] = {}
    today = ref.isoformat()

    for m in entries:
        key = norm_key(m["title"])
        if not key:
            continue
        canonical.setdefault(key, m["title"])
        city_movies = cities.setdefault(m["city"], {})
        if key not in city_movies:
            city_movies[key] = {k: v for k, v in m.items() if k not in ("city", "cinemas")}
            city_movies[key]["title"] = canonical[key]
            city_movies[key]["cinemas"] = []
        target = city_movies[key]
        for field in ("year", "runtime", "fsk", "poster", "plot"):
            if not target.get(field) and m.get(field):
                target[field] = m[field]
        for g in m.get("genres") or []:
            if g not in target["genres"]:
                target["genres"].append(g)
        for cin in m["cinemas"]:
            tc = next((c for c in target["cinemas"] if c["name"].lower() == cin["name"].lower()), None)
            if tc is None:
                tc = {"name": cin["name"], "address": cin.get("address", ""), "city": cin["city"], "showtimes": []}
                target["cinemas"].append(tc)
            if not tc["address"] and cin.get("address"):
                tc["address"] = cin["address"]
            idx = {(s["date"], s["time"]): s for s in tc["showtimes"]}
            for s in cin["showtimes"]:
                if s["date"] < today:
                    continue
                k = (s["date"], s["time"])
                if k not in idx:
                    idx[k] = dict(s)
                    tc["showtimes"].append(idx[k])
                elif s.get("url") and not idx[k].get("url"):
                    idx[k]["url"] = s["url"]

    out = {}
    for city, movies in cities.items():
        lst = []
        for mv in movies.values():
            mv["cinemas"] = [c for c in mv["cinemas"] if c["showtimes"]]
            for c in mv["cinemas"]:
                c["showtimes"].sort(key=lambda s: (s["date"], s["time"]))
            if mv["cinemas"]:
                lst.append(mv)
        lst.sort(key=lambda mv: min(s["date"] + s["time"] for c in mv["cinemas"] for s in c["showtimes"]))
        out[city] = lst
    return out


def enrich(movies_by_city: dict[str, list[dict]]) -> None:
    done: dict[str, dict] = {}
    for movies in movies_by_city.values():
        for mv in movies:
            key = norm_key(mv["title"])
            if key not in done:
                try:
                    done[key] = get_enrichment(mv["title"], mv.get("year"))
                except Exception as exc:
                    print(f"  (Anreicherung {mv['title']} fehlgeschlagen: {exc})")
                    done[key] = {}
            e = done[key]
            mv["version"] = "OmU"
            mv["poster"] = mv.get("poster") or e.get("poster_omdb", "") or manual_poster(mv["title"])
            mv["plot"] = e.get("plot") or mv.get("plot", "")
            for f in ("imdb_rating", "tmdb_rating", "tmdb_id", "imdb_id", "director", "actors"):
                mv[f] = e.get(f, "")


# ── Hauptprogramm ─────────────────────────────────────────────────────────────

def main() -> int:
    ref = today_local()
    warnings: list[str] = []
    status: dict = {}
    entries: list[dict] = []

    print("=== allekinos.de ===")
    for cfg in CITIES:
        entries += run_source(f"allekinos-{cfg['name']}", lambda cfg=cfg: fetch_allekinos(cfg, ref),
                              warnings, status)

    print("=== Caligari FilmBühne ===")
    entries += run_source("caligari", lambda: fetch_caligari(ref), warnings, status)

    print("=== Murnau-Filmtheater ===")
    entries += run_source("murnau", lambda: fetch_murnau(ref), warnings, status)

    print("=== CinéMayence Mainz ===")
    # Programm hat Pausen → kein Mengen-Check
    entries += run_source("cinemayence", lambda: fetch_cinemayence(ref), warnings, status, check_drop=False)

    print("=== Kinopolis (nächste Woche) ===")
    for v in KINOPOLIS_VENUES:
        # Nächste Woche ist anfangs oft leer → kein Mengen-Check, nur bei Fehlern Cache
        entries += run_source(f"kinopolis-{v['code']}", lambda v=v: fetch_kinopolis(v, ref),
                              warnings, status, check_drop=False)
    if KP_SECTION_COUNTS and not any(KP_SECTION_COUNTS.values()):
        warnings.append("Kinopolis: auf keiner der 4 Seiten wurden Filme gefunden – Seitenaufbau geändert?")

    merged = merge_all(entries, ref)
    print("=== Anreicherung (TMDb/OMDb) ===")
    enrich(merged)

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "warnings": warnings,
        "sources": status,
        "cities": {},
    }
    for cfg in CITIES:
        output["cities"][cfg["name"]] = {"optional": cfg["optional"], "movies": merged.get(cfg["name"], [])}

    raw = json.dumps(output, ensure_ascii=False, indent=1)
    if len(raw) / 1e6 > MAX_JSON_MB:
        print("FEHLER: Output zu groß, data.json wird nicht überschrieben.")
        return 1
    Path("data.json").write_text(raw, encoding="utf-8")

    total = sum(len(c["movies"]) for c in output["cities"].values())
    print(f"\n✓ data.json gespeichert: {total} Film-Einträge")
    for city, c in output["cities"].items():
        print(f"   {city}: {len(c['movies'])}")
    if warnings:
        print("\n⚠ Warnungen:")
        for w in warnings:
            print("   -", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
