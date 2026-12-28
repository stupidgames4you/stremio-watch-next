# Pico's recommendations

Turns what other people love on Letterboxd into one list of films to watch in Stremio. It runs every day on GitHub, for free, with no server.

1. **Get:** reads the public Letterboxd RSS feed of every profile listed under `profiles` in `config.json`.
2. **Transform:** ranks the films those people rated above their own average or put on a list. It then adds films loved by people with similar taste, found among 200,948 anonymous raters in the [MovieLens 32M](https://grouplens.org/datasets/movielens/32m/) data set (ratings up to October 2023). Letterboxd does not let programs search its members, so similar people cannot come from there. It drops what you've seen and puts the rest in one list: films from the profiles first, ordered by their ratings (up to `from_profiles_per_row`), then similar taste. If the MovieLens data can't be read, films similar to your favourites fill the gaps. Each film says where it came from, in Stremio's description and on the web page.
3. **Serve:** publishes a Stremio add-on on GitHub Pages.

## Use it
- **Add people:** put their Letterboxd usernames in `profiles`, for example `["name1", "name2"]`. A feed only holds a person's last few films, so the add-on remembers them and improves over time.
- **Give it a friend's full history:** ask them for the `ratings.csv` from Letterboxd > Settings > Data > Export, and save it as `data/profiles/<username>.csv` (columns `Name`, `Year`, `Rating`). Anyone can see it there while this repository is public.
- To ignore your own taste, set `similar_films_weight` and `similar_people_weight` to 0 and empty `data/ratings.csv` below its first line. Films you've seen may then show up.
- **To hide films you watch, log them on Letterboxd with the green "+ Log" button and a date.** Your own feed only carries logged films, not ratings given on their own.
- To put one of your own Letterboxd lists at the front of a row, add `"letterboxd_list": "list-name"` to that row in `config.json`.
- To bring in many ratings at once: Letterboxd > Settings > Data > Export, then replace `data/ratings.csv` with the one in the zip.
- The list is one entry under `rows` in `config.json`. To split it, add more entries, each with an `id`, a `name` and optional `like` and `avoid` genres or `max_minutes`. After adding or renaming a row, reinstall the add-on in Stremio.

## Set up
1. Add a free TMDB API key as the repository secret `TMDB_API_KEY`.
2. Settings > Pages > Source: GitHub Actions.
3. Actions > Refresh add-on > Run workflow.
4. Open the Pages address and press "Install in Stremio".

This product uses the TMDB API but is not endorsed or certified by TMDB.

MovieLens: F. Maxwell Harper and Joseph A. Konstan. 2015. The MovieLens Datasets: History and Context. ACM TiiS 5, 4. https://doi.org/10.1145/2827872
