"""Letterboxd -> recommendations -> static Stremio add-on. Python standard library only.

Reads   data/ratings.csv and data/profiles/<username>.csv (Letterboxd exports),
        data/feed.json (films collected from the RSS feeds)
Fetches the RSS feed of each Letterboxd profile in config.json, and TMDB
Writes  site/ (the add-on, published by GitHub Pages)
"""
import csv
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import neighbours

ROOT = Path(__file__).resolve().parent
LB, TM = "{https://letterboxd.com}", "{https://themoviedb.org}"
LISTED = 4.0  # rating assumed for a film on another person's list
NEUTRAL = 3.0  # ratings above this pull similar films in, ratings below push them out


def http_get(url, headers=None, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "watch-next/1.0", **(headers or {})})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                raise
            if attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == tries - 1:
                raise
        time.sleep(2 ** attempt)


def norm(title):
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class Tmdb:
    def __init__(self, key, fetch=http_get):
        self.key, self.fetch, self.cache = key, fetch, {}

    def get(self, path, **params):
        headers = {}
        if len(self.key) > 40:  # long "read access token" rather than the short API key
            headers["Authorization"] = "Bearer " + self.key
        else:
            params["api_key"] = self.key
        url = f"https://api.themoviedb.org/3{path}?{urllib.parse.urlencode(sorted(params.items()))}"
        if url not in self.cache:
            self.cache[url] = json.loads(self.fetch(url, headers))
        return self.cache[url]

    def find(self, title, year=None):
        """(kind, id) of the best title match. Letterboxd also lists some series, so TV is tried second."""
        loose = None
        for kind, name_key, date_key in (("movie", "title", "release_date"), ("tv", "name", "first_air_date")):
            hits = self.get(f"/search/{kind}", query=title).get("results", [])
            if year:
                hits = [h for h in hits if (h.get(date_key) or "")[:4].isdigit()
                        and abs(int(h[date_key][:4]) - int(year)) <= 1]
            exact = [h for h in hits if norm(h.get(name_key, "")) == norm(title)
                     or norm(h.get("original_" + name_key, "")) == norm(title)]
            if exact:
                return kind, max(exact, key=lambda h: h.get("vote_count", 0))["id"]
            if hits and year and not loose:
                loose = kind, max(hits, key=lambda h: h.get("vote_count", 0))["id"]
        return loose  # a different title from the right year, used only when nothing has the same title


def parse_feed(xml_bytes):
    """Diary entries (what you watched) and lists (your hand-picked films) from a Letterboxd RSS feed."""
    films, lists = {}, {}
    for item in ET.fromstring(xml_bytes).iter("item"):
        link = item.findtext("link") or ""
        m = re.search(r"/list/([^/]+)/", link)
        if m:
            found = re.findall(r'href="https://letterboxd\.com/film/([^/"]+)/"[^>]*>(.*?)</a>',
                               item.findtext("description") or "")
            lists[m[1]] = [{"slug": s, "title": html.unescape(t)} for s, t in found]
            continue
        title = item.findtext(LB + "filmTitle")
        if not title:
            continue
        movie, tv = item.findtext(TM + "movieId"), item.findtext(TM + "tvId")
        rating = item.findtext(LB + "memberRating")
        key = f"{norm(title)}|{item.findtext(LB + 'filmYear') or ''}"
        if key in films:  # the feed is newest first, so keep the latest entry
            continue
        films[key] = {"title": title, "year": item.findtext(LB + "filmYear"),
                      "rating": float(rating) if rating else None,
                      "liked": item.findtext(LB + "memberLike") == "Yes",
                      "tmdb": ["movie", int(movie)] if movie else ["tv", int(tv)] if tv else None}
    return films, lists


def load_ratings(path):
    films = {}
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                films[f"{norm(row['Name'])}|{row['Year']}"] = {
                    "title": row["Name"], "year": row["Year"],
                    "rating": float(row["Rating"]) if row.get("Rating") else None, "liked": False, "tmdb": None}
    return films


def slug_year(cfg, slug):
    """Lists in the feed carry no year, but Letterboxd addresses often end in one (little-women-2019)."""
    m = re.search(r"-((?:19|20)\d\d)$", slug)
    return cfg["slug_years"].get(slug) or (m[1] if m else None)


def taste_weight(film):
    if film["rating"] is None:
        return 1.0 if film["liked"] else 0.0
    return film["rating"] - NEUTRAL + (0.5 if film["liked"] else 0.0)


def trust(theirs, mine):
    """How much a profile counts: 1 with no films in common, up to 2 for matching taste, down to 0.25 for opposite.

    theirs: {tmdb id: rating}, mine: {tmdb id: weight around NEUTRAL}.
    """
    shared = [m for m in theirs if m in mine]
    if not shared:
        return 1.0
    gap = sum(abs((theirs[m] - NEUTRAL) - mine[m]) for m in shared) / len(shared)
    agreement = 1 - gap / 1.5  # 1 = same ratings, 0 = one and a half stars apart, negative = further
    confidence = len(shared) / (len(shared) + 3)
    return min(2.0, max(0.25, 1 + agreement * confidence))


def from_profiles(profiles, mine, listed):
    """Score films by what the other profiles thought of them.

    profiles: {name: {tmdb id: rating}}, listed: {name: tmdb ids they put on a list but did not rate}.
    """
    scores = {}
    for name, theirs in profiles.items():
        if not theirs:
            continue
        rated = [r for m, r in theirs.items() if m not in listed[name]]
        weight = trust(theirs, mine)
        # Measured against each person's own average, so generous and harsh raters count the same.
        # It never goes above 3.25, so that 3.5 stars or more is always a recommendation.
        average = min(3.25, (sum(rated) + 3 * NEUTRAL) / (len(rated) + 3))
        for movie_id, rating in theirs.items():
            scores[movie_id] = scores.get(movie_id, 0) + weight * (0.4 if movie_id in listed[name] else rating - average)
    return {k: v for k, v in scores.items() if v > 0}


def scaled(scores, size):
    top = max(scores.values(), default=0)
    return {k: v / top * size for k, v in scores.items()} if top else {}


def related(tmdb, seeds):
    """Score every film TMDB relates to something you rated. seeds: {(kind, id): weight}."""
    scores = {}
    for (kind, tid), weight in seeds.items():
        if kind != "movie" or not weight:
            continue
        for source, share in (("recommendations", 1.0), ("similar", 0.3)):
            for page in (1, 2):
                for rank, hit in enumerate(tmdb.get(f"/movie/{tid}/{source}", page=page).get("results", [])):
                    place = (page - 1) * 20 + rank
                    scores[hit["id"]] = scores.get(hit["id"], 0) + weight * share * 10 / (10 + place)
    return {k: v for k, v in scores.items() if v > 0}


def details(tmdb, movie_id):
    d = tmdb.get(f"/movie/{movie_id}", append_to_response="external_ids")
    return {"tmdb": movie_id, "imdb": d.get("external_ids", {}).get("imdb_id") or d.get("imdb_id"),
            "title": d["title"], "year": (d.get("release_date") or "")[:4], "poster": d.get("poster_path"),
            "genres": [g["name"] for g in d.get("genres", [])], "minutes": d.get("runtime") or 0,
            "votes": d.get("vote_count", 0), "score": d.get("vote_average", 0),
            "language": d.get("original_language"), "released": d.get("status") == "Released",
            "about": d.get("overview", "")}


def fit(film, row):
    """How well a film suits a row; 0 means it does not belong there."""
    genres = set(film["genres"])
    if genres & set(row.get("avoid", [])) or film["score"] < row.get("min_score", 0):
        return 0
    if row.get("max_minutes") and film["minutes"] > row["max_minutes"]:
        return 0
    value = 1.0
    if row.get("like"):
        value = len(genres & set(row["like"])) / (len(genres) ** 0.5 or 1)
    if row.get("prefer_non_english") and film["language"] != "en":
        value *= 1.5
    return value


def fill_rows(cfg, ranked, pinned, seen, chosen=()):
    """Hand-picked films first, then films from the chosen profiles, then the rest. Each film appears in one row only.

    The chosen profiles fill at most `from_profiles_per_row` places, so there is always room for similar taste.
    """
    rows, used = {}, set(seen)
    for row in cfg["rows"]:
        rows[row["id"]] = []
        for film in pinned.get(row["id"], []):
            if film["tmdb"] not in used and film["imdb"]:
                rows[row["id"]].append(film)
                used.add(film["tmdb"])
    options = sorted(((rec * fit(film, row), row["id"], film) for rec, film in ranked for row in cfg["rows"]
                      if fit(film, row)), key=lambda o: (o[2]["tmdb"] not in chosen, -o[0]))
    from_chosen = dict.fromkeys(rows, 0)
    for _, row_id, film in options:
        if film["tmdb"] in used or len(rows[row_id]) >= cfg["films_per_row"]:
            continue
        if film["tmdb"] in chosen:
            if from_chosen[row_id] >= cfg["from_profiles_per_row"]:
                continue
            from_chosen[row_id] += 1
        rows[row_id].append(film)
        used.add(film["tmdb"])
    return rows


def write_site(cfg, rows, out):
    catalogs = [{"type": "movie", "id": r["id"], "name": r["name"]} for r in cfg["rows"] if rows[r["id"]]]
    manifest = {"id": "community.watch-next." + cfg["letterboxd_user"], "version": "1.0.0",
                "name": cfg["addon_name"], "description": "Films to watch next, from friends on Letterboxd and people with similar taste.",
                "resources": ["catalog"], "types": ["movie"], "idPrefixes": ["tt"], "catalogs": catalogs}
    (out / "catalog" / "movie").mkdir(parents=True, exist_ok=True)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    for r in cfg["rows"]:
        metas = [{"id": f["imdb"], "type": "movie", "name": f["title"], "releaseInfo": f["year"],
                  "description": f"{f['why']}.\n\n{f['about']}", "genres": f["genres"],
                  **({"poster": "https://image.tmdb.org/t/p/w500" + f["poster"]} if f["poster"] else {})}
                 for f in rows[r["id"]]]
        (out / "catalog" / "movie" / f"{r['id']}.json").write_text(
            json.dumps({"metas": metas}, ensure_ascii=False), encoding="utf-8")
    lines = "".join(f"<h2>{html.escape(r['name'])}</h2><ol>" + "".join(
        f"<li>{html.escape(f['title'])} ({f['year']}) <small>{html.escape(f['why'])}</small></li>" for f in rows[r["id"]]) + "</ol>" for r in cfg["rows"])
    (out / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<title>{html.escape(cfg['addon_name'])}</title><h1>{html.escape(cfg['addon_name'])}</h1>"
        "<p><a id=i>Install in Stremio</a></p><script>i.href='stremio://'+location.host+"
        "location.pathname.replace(/[^/]*$/,'')+'manifest.json'</script>" + lines +
        "<p>This product uses the TMDB API but is not endorsed or certified by TMDB.</p>", encoding="utf-8")


def build(root, tmdb, fetch=http_get, find_alike=neighbours.find):
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    store_path = root / "data" / "feed.json"
    store = json.loads(store_path.read_text(encoding="utf-8")) if store_path.exists() else {}
    for part in ("films", "lists", "profiles"):
        store.setdefault(part, {})
    # Each feed only holds recent entries, so everything seen so far is kept in data/feed.json.
    me = cfg["letterboxd_user"]
    store["profiles"] = {u: store["profiles"].get(u, {"ratings": {}, "lists": {}}) for u in cfg["profiles"] if u != me}
    for user in [me, *store["profiles"]]:
        try:
            films, lists = parse_feed(fetch(f"https://letterboxd.com/{user}/rss/"))
        except (urllib.error.URLError, TimeoutError, ET.ParseError) as e:
            print(f"::warning::Feed of {user} not read ({e}); using the films collected so far")
            continue
        if user == me:
            store["films"].update(films)
            store["lists"].update(lists)
        else:
            store["profiles"][user]["lists"].update(lists)
            store["profiles"][user]["ratings"].update({
                str(f["tmdb"][1]): f["rating"] for f in films.values()
                if f["tmdb"] and f["tmdb"][0] == "movie" and f["rating"]})
    store_path.write_text(json.dumps(store, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")

    history = {**load_ratings(root / "data" / "ratings.csv"), **store["films"]}
    seeds, unmatched = {}, []
    for film in history.values():
        found = tuple(film["tmdb"]) if film["tmdb"] else tmdb.find(film["title"], film["year"])
        if found:
            seeds[found] = taste_weight(film)
        else:
            unmatched.append(film["title"])
    if unmatched:
        print("::warning::Not found on TMDB: " + ", ".join(unmatched))
    seen = {tid for kind, tid in seeds if kind == "movie"}

    pinned = {}
    for row in cfg["rows"]:
        for entry in store["lists"].get(row.get("letterboxd_list"), []):
            found = tmdb.find(entry["title"], slug_year(cfg, entry["slug"]))
            if found and found[0] == "movie":
                pinned.setdefault(row["id"], []).append(details(tmdb, found[1]))

    mine = {tid: weight for (kind, tid), weight in seeds.items() if kind == "movie"}
    others, why, listed = {}, {}, {}
    names = cfg.get("profile_names", {})
    for user, saved in store["profiles"].items():
        theirs = others[user] = {}
        name = names.get(user, user)
        rated = {}
        for list_slug, entries in saved["lists"].items():  # being on one of their lists counts as a mild recommendation
            for entry in entries:
                found = tmdb.find(entry["title"], slug_year(cfg, entry["slug"]))
                if found and found[0] == "movie":
                    theirs[found[1]] = LISTED
                    why.setdefault(found[1], {})[user] = f"On {name}'s list \"{list_slug.replace('-', ' ')}\""
        for film in load_ratings(root / "data" / "profiles" / f"{user}.csv").values():
            found = tmdb.find(film["title"], film["year"]) if film["rating"] else None
            if found and found[0] == "movie":
                rated[found[1]] = film["rating"]
        rated.update({int(k): v for k, v in saved["ratings"].items()})
        listed[user] = theirs.keys() - rated.keys()
        theirs.update(rated)
        for movie_id, rating in rated.items():
            why.setdefault(movie_id, {})[user] = f"{name} rated it {rating:g}/5"
    for user, theirs in others.items():
        print(f"{user}: {len(theirs)} films, {len(theirs.keys() & mine.keys())} in common, "
              f"counts x{trust(theirs, mine):.2f}")
    tastes = [mine] + [{k: v - NEUTRAL for k, v in t.items()} for t in others.values()]
    alike = {}
    if cfg["similar_people_weight"]:
        try:
            alike = find_alike(tastes, root / "data" / "similar_people.json", root / "ml-32m.zip")
        except (OSError, zipfile.BadZipFile) as e:
            print(f"::warning::Similar people skipped today ({e})")
    # Films similar to your own favourites only step in when similar people could not be read.
    chosen = scaled(from_profiles(others, mine, listed), 1.0)
    sources = [chosen, scaled(alike, cfg["similar_people_weight"])]
    if not alike:
        sources.append(scaled(related(tmdb, seeds), cfg["similar_films_weight"]))
    scores = {}
    for source in sources:
        for movie_id, value in source.items():
            scores[movie_id] = scores.get(movie_id, 0) + value

    def reason(movie_id):
        reasons = list(why.get(movie_id, {}).values()) if movie_id in chosen else []
        if movie_id in alike:
            reasons.append("Loved by people with similar taste")
        return "; ".join(reasons) or "Similar to films you rated highly"

    def place(movie_id):
        """Films from the chosen profiles are ordered by their rating; ties go to the better match. Listed ones follow."""
        if movie_id not in chosen:
            return scores[movie_id]
        ratings = [t[movie_id] for u, t in others.items() if movie_id in t and movie_id not in listed[u]]
        return (sum(ratings) / len(ratings) if ratings else 3.4) + scores[movie_id] / 100

    ranked = []
    disliked = {m for u, t in others.items() for m in t if m not in listed[u]} - chosen.keys()
    top = [t for t in sorted(scores.items(), key=lambda s: -s[1]) if t[0] not in seen and t[0] not in disliked]
    for movie_id, _ in [t for t in top if t[0] in chosen] + [t for t in top if t[0] not in chosen][:400]:
        try:
            film = details(tmdb, movie_id)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            continue  # MovieLens still points to some films that TMDB has since removed
        rated = any(movie_id in t and movie_id not in listed[u] for u, t in others.items()) and movie_id in chosen
        known = film["votes"] >= cfg["min_votes"] and film["score"] >= cfg["min_score"]
        if film["imdb"] and film["released"] and (rated or known):
            film["why"] = reason(movie_id)
            ranked.append((place(movie_id), film))
    for films in pinned.values():
        for film in films:
            film["why"] = "On your own list"
    rows = fill_rows(cfg, ranked, pinned, seen, chosen)
    if not any(rows.values()):
        raise SystemExit("No films found, so the published add-on is left as it was.")
    write_site(cfg, rows, root / "site")
    for r in cfg["rows"]:
        print(f"{r['name']}: " + ", ".join(f"{f['title']} [{f['why']}]" for f in rows[r["id"]][:20]))
    return rows


if __name__ == "__main__":
    api_key = os.environ.get("TMDB_API_KEY", "").strip()
    if not api_key:
        sys.exit("Set TMDB_API_KEY (free, from themoviedb.org > Settings > API).")
    build(ROOT, Tmdb(api_key))
