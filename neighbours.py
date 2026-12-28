"""Find people with similar taste in the public MovieLens data set (200,948 anonymous people, 32 million ratings).

Letterboxd does not allow its profiles to be searched by a program, so similar people come from here instead.
"""
import csv
import hashlib
import heapq
import io
import json
import shutil
import urllib.request
import zipfile

URL = "https://files.grouplens.org/datasets/movielens/ml-32m.zip"
PEOPLE = 300      # how many similar people to listen to, for each person we match
MIN_SHARED = 5    # films in common needed before two people can be compared
KEEP = 1500       # how many scored films to remember


def download(path):
    if not path.exists():
        part = path.with_suffix(".part")
        with urllib.request.urlopen(URL, timeout=60) as r, part.open("wb") as f:
            shutil.copyfileobj(r, f)
        part.rename(path)
    return path


def people(ratings_file):
    """Yield {film: rating} for each person. The file is ordered by person."""
    next(ratings_file)
    current, films = None, {}
    for line in ratings_file:
        user, film, rating, _ = line.split(b",", 3)
        if user != current:
            if films:
                yield films
            current, films = user, {}
        films[film] = float(rating)
    if films:
        yield films


def closest(ratings_file, tastes):
    """The most similar people for each taste. tastes: [{film: weight, above 0 = liked}]."""
    heaps = [[] for _ in tastes]
    sizes = [sum(w * w for w in t.values()) ** 0.5 for t in tastes]
    for order, films in enumerate(people(ratings_file)):
        average = sum(films.values()) / len(films)
        for heap, taste, size in zip(heaps, tastes, sizes):
            shared = taste.keys() & films.keys()
            if len(shared) < MIN_SHARED:
                continue
            theirs = {f: films[f] - average for f in shared}
            length = sum(v * v for v in theirs.values()) ** 0.5
            if not length:
                continue
            match = sum(taste[f] * theirs[f] for f in shared) / (size * length) * len(shared) / (len(shared) + 5)
            if match > 0 and (len(heap) < PEOPLE or match > heap[0][0]):
                item = (match, order, {f: r - average for f, r in films.items()})
                (heapq.heappush if len(heap) < PEOPLE else heapq.heapreplace)(heap, item)
    return heaps


def score(heaps):
    """Films the similar people rated above their own average; ones only a few of them saw are held back."""
    totals = {}
    for heap in heaps:
        if not heap:
            continue
        hold_back = 0.05 * sum(match for match, _, _ in heap)
        value, seen_by = {}, {}
        for match, _, films in heap:
            for film, liked in films.items():
                value[film] = value.get(film, 0) + match * liked
                seen_by[film] = seen_by.get(film, 0) + match
        for film in value:
            totals[film] = totals.get(film, 0) + value[film] / (seen_by[film] + hold_back)
    return {f: v for f, v in totals.items() if v > 0}


def find(tastes, cache_path, zip_path, get=download):
    """{tmdb id: score}. tastes: [{tmdb id: weight}]. The big download only happens when the tastes change."""
    tastes = [t for t in tastes if len(t) >= MIN_SHARED]
    if not tastes:
        return {}
    key = hashlib.sha256(json.dumps([sorted(t.items()) for t in tastes]).encode()).hexdigest()
    if cache_path.exists():
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        if cache["key"] == key:
            return {int(k): v for k, v in cache["scores"].items()}
    with zipfile.ZipFile(get(zip_path)) as z:
        folder = next(n for n in z.namelist() if n.endswith("ratings.csv")).removesuffix("ratings.csv")
        with z.open(folder + "links.csv") as f:
            to_tmdb = {r["movieId"].encode(): int(r["tmdbId"])
                       for r in csv.DictReader(io.TextIOWrapper(f, "utf-8")) if r["tmdbId"]}
        by_tmdb = {t: m for m, t in to_tmdb.items()}
        local = [{by_tmdb[t]: w for t, w in taste.items() if t in by_tmdb} for taste in tastes]
        with z.open(folder + "ratings.csv") as f:
            heaps = closest(io.BufferedReader(f, 1 << 20), local)
    print("Similar people found: " + ", ".join(str(len(h)) for h in heaps))
    best = heapq.nlargest(KEEP, ((v, to_tmdb[f]) for f, v in score(heaps).items() if f in to_tmdb))
    scores = {t: round(v, 4) for v, t in best}
    cache_path.write_text(json.dumps({"key": key, "scores": scores}), encoding="utf-8")
    return scores
