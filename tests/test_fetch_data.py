"""
Tests für fetch_data.py mit echten Seitenausschnitten vom 12.12.2026.
Erwartete Werte wurden im Browser direkt von den Seiten abgelesen.

Ausführen (im Projektordner):   python -m pytest tests -q
                     oder:      python tests/test_fetch_data.py
"""
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import fetch_data as fd  # noqa: E402

FIX = HERE / "fixtures"
REF = date(2026, 12, 12)


def shows(movies, title, cinema):
    out = []
    for m in movies:
        if fd.norm_key(m["title"]) == fd.norm_key(title):
            for c in m["cinemas"]:
                if c["name"] == cinema:
                    out += [f'{s["date"][5:]} {s["time"]}' for s in c["showtimes"]]
    return sorted(out)


def titles(movies):
    return sorted({m["title"] for m in movies})


# ── allekinos.de ─────────────────────────────────────────────────────────────

def test_allekinos_wiesbaden():
    mv = fd.parse_allekinos((FIX / "allekinos_wiesbaden.html").read_text(encoding="utf-8"), "Wiesbaden", REF)
    # nur OmU – kein OV (Avengers), keine deutsche Fassung (Regenbogenfisch, Glaube)
    assert titles(mv) == ["2 Aile Arasında", "Chopin - Eine Sonate in Paris", "Perfect Days", "You Can See Everything"]
    apollo = "Cineplex Apollo-Center Wiesbaden"
    assert shows(mv, "You Can See Everything", apollo) == ["12-12 19:00", "12-14 19:00", "12-15 19:00", "12-16 19:00"]
    assert shows(mv, "2 Aile Arasında", apollo) == ["12-12 22:45", "12-13 17:30", "12-15 17:30"]
    assert shows(mv, "Perfect Days", "Caligari FilmBühne Wiesbaden") == ["12-16 17:00"]
    assert shows(mv, "Chopin - Eine Sonate in Paris", "Caligari FilmBühne Wiesbaden") == ["12-17 17:30"]
    pd = next(m for m in mv if m["title"] == "Perfect Days")
    assert pd["poster"] == "https://allekinos.de/posters/314885.jpg"
    assert pd["year"] == "2023" and pd["runtime"] == 125 and pd["fsk"] == "0"
    assert pd["genres"] == ["Drama", "Komödie"]


def test_allekinos_frankfurt():
    mv = fd.parse_allekinos((FIX / "allekinos_frankfurt.html").read_text(encoding="utf-8"), "Frankfurt am Main", REF)
    assert titles(mv) == ["Avengers 5: Doomsday", "Dune: Part Three", "La Bola Negra",
                          "Wild Horse Nine", "You Can See Everything"]
    assert shows(mv, "Wild Horse Nine", "Cinema am Rossmarkt") == ["12-13 20:15", "12-14 15:45"]
    assert shows(mv, "Wild Horse Nine", "Eldorado Frankfurt am Main") == ["12-12 18:15", "12-12 20:45", "12-15 18:15"]
    # OmU + OmeU zusammen
    assert shows(mv, "La Bola Negra", "Harmonie in Sachsenhausen") == [
        "12-12 15:15", "12-12 20:30", "12-13 20:30", "12-14 17:30", "12-15 20:45"]
    assert shows(mv, "La Bola Negra", "Cinema am Rossmarkt") == []          # nur deutsche Fassung
    assert len(shows(mv, "Avengers 5: Doomsday", "Eldorado Frankfurt am Main")) == 9
    assert shows(mv, "You Can See Everything", "Harmonie in Sachsenhausen") == [
        "12-12 17:00", "12-12 20:15", "12-13 10:00", "12-13 17:00", "12-13 20:15",
        "12-14 17:00", "12-15 17:00", "12-16 17:30"]
    assert shows(mv, "Dune: Part Three", "Harmonie in Sachsenhausen") == ["12-16 20:45", "12-17 20:30", "12-18 20:30"]
    assert shows(mv, "Dune: Part Three", "Eldorado Frankfurt am Main") == ["12-15 20:45"]


def test_allekinos_jahreswechsel_und_vergangene_zeiten():
    html = (FIX / "allekinos_wiesbaden.html").read_text(encoding="utf-8")
    for old, new in [("Sa. 12. Dez.", "Di. 29. Dez."), ("So. 13. Dez.", "Mi. 30. Dez."),
                     ("Mo. 14. Dez.", "Do. 31. Dez."), ("Di. 15. Dez.", "Fr. 1. Jan."),
                     ("Mi. 16. Dez.", "Sa. 2. Jan."), ("Do. 17. Dez.", "So. 3. Jan."),
                     ("Fr. 18. Dez.", "Mo. 4. Jan.")]:
        html = html.replace(old, new)
    # eine heute schon gelaufene Vorstellung einbauen
    html = html.replace('<p><a href="https://tickets.cineplex.de/checkout/344/9D2A3000023DPIEDDD" target="_blank">22:45</a></p>',
                        '<p><span class="past">14:00</span><a href="https://x" target="_blank">22:45</a></p>')
    mv = fd.parse_allekinos(html, "Wiesbaden", date(2026, 12, 29))
    assert shows(mv, "2 Aile Arasında", "Cineplex Apollo-Center Wiesbaden") == [
        "01-01 17:30", "12-29 22:45", "12-30 17:30"]   # (Text-Sortierung)
    ycse = next(m for m in mv if m["title"] == "You Can See Everything")
    dates = sorted(s["date"] for s in ycse["cinemas"][0]["showtimes"])
    assert dates == ["2026-12-29", "2026-12-31", "2027-01-01", "2027-01-02"]


def test_allekinos_strukturaenderung_wird_erkannt():
    html = (FIX / "allekinos_wiesbaden.html").read_text(encoding="utf-8")
    html = html.replace('<p></p><p></p></div>\n<div class="mp"><img loading="lazy" src="/posters/1000039856.jpg">',
                        '<p></p></div>\n<div class="mp"><img loading="lazy" src="/posters/1000039856.jpg">', 1)
    try:
        fd.parse_allekinos(html, "Wiesbaden", REF)
    except fd.StructureError:
        return
    raise AssertionError("fehlendes Tagesfeld wurde nicht erkannt")


# ── Caligari ─────────────────────────────────────────────────────────────────

def test_caligari():
    data = json.loads((FIX / "caligari.json").read_text(encoding="utf-8"))
    mv = fd.parse_caligari(data["data"]["searchEvents"]["results"], REF)
    assert titles(mv) == ["Chopin – Eine Sonate in Paris", "Deutscher Kurzfilmpreis unterwegs",
                          "La bola negra", "Perfect Days", "We Are All Strangers"]
    cal = "Caligari FilmBühne Wiesbaden"
    assert shows(mv, "La bola negra", cal) == ["12-23 20:00"]               # 12.12. war DF
    assert shows(mv, "Chopin – Eine Sonate in Paris", cal) == ["12-17 17:30"]  # 27.12. ist DF
    wa = next(m for m in mv if m["title"] == "We Are All Strangers")
    assert wa["cinemas"][0]["showtimes"][0]["date"] == "2027-01-01"
    assert wa["cinemas"][0]["showtimes"][0]["url"].startswith("https://caligari.wiesbaden.de/info-networking-event?id=169614")
    assert wa["runtime"] == 160 and wa["year"] == "2026" and wa["fsk"] == "12"


# ── Murnau ───────────────────────────────────────────────────────────────────

def test_murnau():
    mv = fd.parse_murnau((FIX / "murnau.html").read_text(encoding="utf-8"), REF)
    assert titles(mv) == ["Glaube (Los Domingos)", "Tampopo"]
    assert shows(mv, "Glaube", "Murnau-Filmtheater") == ["12-12 20:15"]     # 13.12. ist DF
    assert shows(mv, "Tampopo", "Murnau-Filmtheater") == ["12-20 11:00"]


# ── CinéMayence ──────────────────────────────────────────────────────────────

def test_cinemayence():
    raw = (FIX / "cinemayence.html").read_bytes()        # iso-8859-1, wie die echte Seite
    mv = fd.parse_cinemayence(raw, date(2026, 11, 28))
    # OmU + "mit engl. UT"; nicht DF (Hero) und nicht ohne Angabe (Power of Nightmares)
    assert titles(mv) == ["Diamanti", "Future Council – Komm an Bord", "Rwanda and Juliet"]
    cm = "CinéMayence"
    assert shows(mv, "Diamanti", cm) == ["11-29 20:00", "11-30 20:00", "12-01 20:00", "12-02 20:00"]
    assert shows(mv, "Rwanda and Juliet", cm) == ["12-03 20:00"]
    assert shows(mv, "Future Council – Komm an Bord", cm) == [
        "12-05 20:00", "12-06 20:00", "12-07 20:00", "12-08 20:00", "12-09 20:00"]
    d = next(m for m in mv if m["title"] == "Diamanti")
    assert d["poster"] == "https://www.cinemayence.de/image/261129DIAMANTI_95A0473_400.jpg"
    assert d["runtime"] == 135 and d["year"] == "2024" and d["fsk"] == "12"
    # Am 12.12. ist alles vorbei → nichts
    assert fd.parse_cinemayence(raw, REF) == []


# ── Kinopolis ────────────────────────────────────────────────────────────────

def test_kinopolis():
    mv = fd.parse_kinopolis((FIX / "kinopolis_su_woche2.html").read_text(encoding="utf-8"),
                            "Kinopolis Main-Taunus", "Sulzbach (Taunus)", REF)
    assert titles(mv) == ["Dune: Part Three", "Rafadan Tayfa: Gordion"]
    assert shows(mv, "Rafadan Tayfa: Gordion", "Kinopolis Main-Taunus") == ["12-24 14:45"]
    assert shows(mv, "Dune: Part Three", "Kinopolis Main-Taunus") == ["12-20 19:40"]  # nicht OV, nicht 3D
    r = next(m for m in mv if m["title"].startswith("Rafadan"))
    assert r["poster"] == "https://www.kinopolis.de/media/plakate_rafadan.jpg"
    assert r["runtime"] == 98


# ── Zusammenführen ───────────────────────────────────────────────────────────

def test_merge_quellen():
    ak = fd.parse_allekinos((FIX / "allekinos_wiesbaden.html").read_text(encoding="utf-8"), "Wiesbaden", REF)
    cal = fd.parse_caligari(json.loads((FIX / "caligari.json").read_text(encoding="utf-8"))
                            ["data"]["searchEvents"]["results"], REF)
    mu = fd.parse_murnau((FIX / "murnau.html").read_text(encoding="utf-8"), REF)
    merged = fd.merge_all(ak + cal + mu, REF)["Wiesbaden"]
    names = [m["title"] for m in merged]
    # Chopin nur einmal, mit dem Titel von allekinos.de, Termin nicht doppelt
    assert names.count("Chopin - Eine Sonate in Paris") == 1 and "Chopin – Eine Sonate in Paris" not in names
    chopin = next(m for m in merged if m["title"] == "Chopin - Eine Sonate in Paris")
    assert len(chopin["cinemas"]) == 1 and len(chopin["cinemas"][0]["showtimes"]) == 1
    assert "La bola negra" in names and "Tampopo" in names and "We Are All Strangers" in names
    assert len(merged) == 9


def test_merge_titelvarianten():
    assert fd.norm_key("2 Aile Arasinda (türk.) / 2 Aile Arasında") == fd.norm_key("2 Aile Arasında")
    assert fd.norm_key("Tatsächlich ... Liebe") == fd.norm_key("Tatsächlich... Liebe")
    assert fd.norm_key("You Can See Everything (engl.)") == fd.norm_key("You Can See Everything")
    assert fd.norm_key("La bola negra") == fd.norm_key("La Bola Negra")


def test_vergangene_tage_fallen_raus():
    ak = fd.parse_allekinos((FIX / "allekinos_wiesbaden.html").read_text(encoding="utf-8"), "Wiesbaden", REF)
    merged = fd.merge_all(ak, date(2026, 12, 15))["Wiesbaden"]
    for m in merged:
        for c in m["cinemas"]:
            assert all(s["date"] >= "2026-12-15" for s in c["showtimes"])


# ── Absicherung ──────────────────────────────────────────────────────────────

def test_fehler_nutzt_cache(tmp_path=None):
    import tempfile, os
    d = tempfile.mkdtemp()
    old = os.getcwd()
    os.chdir(d)
    try:
        good = [fd.new_movie(f"Film {i}", "Mainz", "Capitol", "", [{"date": "2026-12-20", "time": "20:00", "url": ""}])
                for i in range(6)]
        w, st = [], {}
        assert len(fd.run_source("x", lambda: good, w, st)) == 6 and not w
        def boom():
            raise RuntimeError("Seite nicht erreichbar")
        # 1. Fehler → Cache, aber noch keine Warnung (kein roter Lauf)
        assert len(fd.run_source("x", boom, w, st)) == 6 and w == []
        # 2. Fehler in Folge → Warnung
        assert len(fd.run_source("x", boom, w, st)) == 6 and len(w) == 1
        # Erfolg setzt den Zähler zurück
        fd.run_source("x", lambda: good, w, st)
        w.clear()
        assert len(fd.run_source("x", boom, w, st)) == 6 and w == []
        # plötzlich 0 Filme zählt auch als Fehlschlag
        assert len(fd.run_source("x", lambda: [], w, st)) == 6 and len(w) == 1
        # Kinopolis/CinéMayence (ohne Mengen-Check): 0 Filme ist ok
        w.clear()
        assert fd.run_source("y", lambda: [], w, st, check_drop=False) == [] and not w
    finally:
        os.chdir(old)


def test_http_wiederholt_bei_aussetzer():
    import requests
    calls = []
    class Resp:
        status_code = 200
        def raise_for_status(self): pass
    def fake(method, url, **kw):
        calls.append(url)
        if len(calls) < 3:
            raise requests.exceptions.SSLError("tlsv1 alert internal error")
        return Resp()
    orig, waits = fd.requests.request, fd.RETRY_WAITS
    fd.requests.request, fd.RETRY_WAITS = fake, (0, 0)
    try:
        assert isinstance(fd.http("GET", "https://www.cinemayence.de/programm.html"), Resp)
        assert len(calls) == 3
    finally:
        fd.requests.request, fd.RETRY_WAITS = orig, waits


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("✓", name)
            except Exception as e:
                fails += 1
                print("✗", name, "→", type(e).__name__, e)
    sys.exit(1 if fails else 0)
