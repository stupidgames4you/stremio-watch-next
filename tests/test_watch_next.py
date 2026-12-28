import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import neighbours
import watch_next as w

FEED = b"""<?xml version='1.0' encoding='utf-8'?>
<rss version="2.0" xmlns:letterboxd="https://letterboxd.com" xmlns:tmdb="https://themoviedb.org"><channel>
<item><title>Heat, 1995 - 4.5</title><link>https://letterboxd.com/x/film/heat/</link>
<letterboxd:watchedDate>2026-01-02</letterboxd:watchedDate><letterboxd:filmTitle>Heat</letterboxd:filmTitle>
<letterboxd:filmYear>1995</letterboxd:filmYear><letterboxd:memberRating>4.5</letterboxd:memberRating>
<letterboxd:memberLike>Yes</letterboxd:memberLike><tmdb:movieId>1</tmdb:movieId></item>
<item><title>Fun</title><link>https://letterboxd.com/x/list/fun/</link><description><![CDATA[<ul>
<li> <a href="https://letterboxd.com/film/clue/">Clue</a> </li></ul>]]></description></item></channel></rss>"""


def entry(title, movie_id, rating):
    return (f"<item><link>https://letterboxd.com/friend/film/f/</link><letterboxd:filmTitle>{title}"
            f"</letterboxd:filmTitle><letterboxd:memberRating>{rating}</letterboxd:memberRating>"
            f"<tmdb:movieId>{movie_id}</tmdb:movieId></item>").encode()


FRIEND = FEED.split(b"<item>")[0] + entry("Loved", 8, 5) + entry("Hated", 9, 1) + entry("Heat", 1, 5) \
    + b"</channel></rss>"
FILMS = {1: ("Heat", 1995, ["Crime"]), 2: ("Old Seed", 1990, ["Drama"]), 3: ("Clue", 1985, ["Comedy"]),
         4: ("Ronin", 1998, ["Crime", "Action"]), 5: ("Airplane", 1980, ["Comedy"]), 6: ("Dull", 2000, ["Crime"]),
         7: ("Obscure", 2001, ["Crime"]),
         8: ("Loved", 2010, ["Crime"]), 9: ("Hated", 2011, ["Crime"])}
RELATED = {1: [4, 5, 2, 7], 2: [6]}


def fake_fetch(url, headers=None):
    parts = urllib.parse.urlparse(url)
    if parts.path == "/friend/rss/":
        return FRIEND
    if parts.netloc == "letterboxd.com":
        return FEED
    path, q = parts.path.removeprefix("/3"), urllib.parse.parse_qs(parts.query)

    def film(i):
        t, y, g = FILMS[i]
        return {"id": i, "title": t, "release_date": f"{y}-01-01", "vote_count": 5 if i == 7 else 1000,
                "vote_average": 8, "genres": [{"name": n} for n in g], "runtime": 100, "status": "Released",
                "original_language": "en", "external_ids": {"imdb_id": f"tt{i}"}, "poster_path": "/p.jpg"}
    if path == "/search/movie":
        body = {"results": [film(i) for i in FILMS if FILMS[i][0].lower() in q["query"][0].lower()]}
    elif path.startswith("/search/"):
        body = {"results": []}
    elif path.endswith(("/recommendations", "/similar")):
        body = {"results": [film(i) for i in RELATED.get(int(path.split("/")[2]), [])] if q["page"] == ["1"] else []}
    elif int(path.split("/")[2]) not in FILMS:
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    else:
        body = film(int(path.split("/")[2]))
    return json.dumps(body).encode()


def no_people(*_):
    return {}


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()
        (self.root / "data/ratings.csv").write_text("Date,Name,Year,Letterboxd URI,Rating\n,Old Seed,1990,,1\n")
        (self.root / "config.json").write_text(json.dumps({
            "letterboxd_user": "x", "profiles": ["friend"], "similar_films_weight": 0.2, "similar_people_weight": 0.7, "addon_name": "T", "films_per_row": 5, "from_profiles_per_row": 2, "min_votes": 300, "min_score": 6,
            "slug_years": {}, "rows": [
                {"id": "fun", "name": "Fun", "letterboxd_list": "fun", "like": ["Comedy"]},
                {"id": "dark", "name": "Dark", "like": ["Crime"]}]}))

    def tearDown(self):
        self.tmp.cleanup()

    def names(self, rows):
        return {k: [f["title"] for f in v] for k, v in rows.items()}

    def test_rows(self):
        rows = self.names(w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, no_people))
        # pinned film first; the friend's favourite ahead of similar films; seen, disliked-only and little-voted films left out
        self.assertEqual(rows, {"fun": ["Clue", "Airplane"], "dark": ["Loved", "Ronin"]})

    def test_friend_first_then_similar_people(self):
        built = w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, lambda *_: {4: 9.0, 6: 1.0})
        self.assertEqual([(f["title"], f["why"]) for f in built["dark"]], [
            ("Loved", "friend rated it 5/5"), ("Ronin", "Loved by people with similar taste"),
            ("Dull", "Loved by people with similar taste")])
        self.assertEqual(self.names(built)["fun"], ["Clue"])  # no films similar to your own once people are found

    def test_listed_films_count(self):
        scores = w.from_profiles({"a": {1: 5, 2: 4, 3: w.LISTED, 4: 1}}, {}, {"a": {3}})
        self.assertEqual(sorted(scores, key=scores.get, reverse=True), [1, 2, 3])

    def test_ordered_by_the_friends_rating(self):
        (self.root / "data/profiles").mkdir()
        (self.root / "data/profiles/friend.csv").write_text("Name,Year,Rating\nDull,2000,4\nObscure,2001,4.5\n")
        rows = self.names(w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, lambda *_: {6: 9.0, 4: 1.0}))
        # his own rating decides, however well a film matches; a little-voted film counts because he rated it
        self.assertEqual(rows["dark"][:2], ["Loved", "Obscure"])

    def test_disliked_by_the_friend_stays_out(self):
        rows = self.names(w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, lambda *_: {9: 9.0, 4: 1.0}))
        self.assertEqual(rows["dark"], ["Loved", "Ronin"])

    def test_series_is_not_mistaken_for_a_film(self):
        def fetch(url, headers=None):
            hit = {"id": 5, "name": "Watchmen", "first_air_date": "2019-01-01"} if "/tv" in url else \
                {"id": 6, "title": "Behind Watchmen", "release_date": "2019-01-01"}
            return json.dumps({"results": [hit]}).encode()
        self.assertEqual(w.Tmdb("k", fetch).find("Watchmen", 2019), ("tv", 5))
        self.assertEqual(w.Tmdb("k", fetch).find("Watchmen: Part One", 2019), ("movie", 6))

    def test_single_list(self):
        cfg = json.loads((self.root / "config.json").read_text())
        cfg["rows"] = [{"id": "all", "name": "All"}]
        (self.root / "config.json").write_text(json.dumps(cfg))
        rows = self.names(w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, lambda *_: {99: 10.0, 5: 9.0, 4: 1.0}))
        self.assertEqual(rows, {"all": ["Loved", "Airplane", "Ronin"]})

    def test_similar_taste_counts_more(self):
        mine = {1: 2.0, 2: -2.0}
        self.assertGreater(w.trust({1: 5, 2: 1}, mine), w.trust({5: 4}, mine))
        self.assertLess(w.trust({1: 1, 2: 5}, mine), w.trust({5: 4}, mine))

    def test_profile_export_is_used(self):
        (self.root / "data/profiles").mkdir()
        (self.root / "data/profiles/friend.csv").write_text(
            "Date,Name,Year,Letterboxd URI,Rating\n,Hated,2011,,5\n,Dull,2000,,5\n")
        rows = self.names(w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, no_people))
        self.assertIn("Dull", rows["dark"])
        self.assertNotIn("Hated", rows["dark"])  # the newer rating in the feed wins

    def test_similar_people(self):
        # People 1-3 share the taste and love film 100; people 4-6 have the opposite taste and love film 200.
        lines = ["userId,movieId,rating,timestamp"]
        for user in range(1, 7):
            same = user <= 3
            for film in range(10, 16):
                lines.append(f"{user},{film},{5 if (film < 13) == same else 1},0")
            lines += [f"{user},100,{5 if same else 1},0", f"{user},200,{1 if same else 5},0"]
        zip_path = self.root / "ml.zip"
        with zipfile.ZipFile(zip_path, "w") as z:
            z.writestr("ml-32m/ratings.csv", "\n".join(lines) + "\n")
            z.writestr("ml-32m/links.csv", "movieId,imdbId,tmdbId\n" + "".join(
                f"{m},1,{m + 1000}\n" for m in [*range(10, 16), 100, 200]))
        taste = {1000 + f: 2.0 if f < 13 else -2.0 for f in range(10, 16)}
        cache = self.root / "alike.json"
        scores = neighbours.find([taste], cache, zip_path, lambda p: p)
        self.assertIn(1100, scores)
        self.assertNotIn(1200, scores)
        self.assertEqual(neighbours.find([taste], cache, zip_path, None), scores)  # second time: no download

    def test_stremio_files(self):
        w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, no_people)
        manifest = json.loads((self.root / "site/manifest.json").read_text())
        for c in manifest["catalogs"]:
            metas = json.loads((self.root / f"site/catalog/{c['type']}/{c['id']}.json").read_text())["metas"]
            self.assertTrue(metas and all(m["id"].startswith("tt") and m["type"] == "movie" for m in metas))

    def test_feed_down_uses_collected_films(self):
        first = self.names(w.build(self.root, w.Tmdb("k", fake_fetch), fake_fetch, no_people))

        def blocked(url, headers=None):
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        self.assertEqual(self.names(w.build(self.root, w.Tmdb("k", fake_fetch), blocked, no_people)), first)

    def test_real_config_is_valid(self):
        root = Path(__file__).resolve().parents[1]
        cfg = json.loads((root / "config.json").read_text())
        self.assertEqual(len({r["id"] for r in cfg["rows"]}), len(cfg["rows"]))
        self.assertTrue(w.load_ratings(root / "data/ratings.csv"))


if __name__ == "__main__":
    unittest.main()
