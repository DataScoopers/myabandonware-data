# myabandonware-data

Dated CSV and Parquet snapshots of game metadata from MyAbandonware. Built for research, launchers, and self-hosted services.

The crawler uses plain HTTP against www.myabandonware.com. It reads the sitemaps listed in robots.txt, fetches game pages one at a time, and obeys robots.txt on every request. It never touches download URLs, play URLs, rating or comment endpoints, or any other disallowed path.

## What is in the data

One row per game with title, main platform, year, rating, and file size. Child tables cover platform versions, alternative names, genres, themes, perspectives, publishers, developers, release countries, and companies.

## What is not in the data, and why

The dataset contains no game files and no links to game files. It contains no descriptions, no review or comment text, no reviewer names, and no screenshot or image URLs. Only factual metadata is collected.

## Run the crawl

Install dependencies:

```sh
uv sync
```

A full snapshot covers about 38,000 game pages. At the default delay of 2 seconds between requests that is roughly 21 to 24 hours of crawling. Run it locally:

```sh
uv run mabw-data crawl
```

Then build the tables:

```sh
uv run mabw-data build
```

Or both in one go:

```sh
uv run mabw-data all
```

The crawl is resumable. Each game page is stored as one small JSON file under data/raw/games, and progress is derived from the files on disk. Interrupting with Ctrl-C is safe. Finished games are skipped on the next run.

Useful options:

```sh
uv run mabw-data crawl --limit 30
uv run mabw-data crawl --max-runtime-minutes 600
uv run mabw-data crawl --refresh-older-than 30
uv run mabw-data crawl --delay 2.5
uv run mabw-data validate
```

Output is written to `data/dist/YYYY-MM-DD` with a manifest, validation report, checksums, and a data dictionary.

## Release a snapshot

Builds stay local. To publish one, create a dated GitHub release and upload the dist files:

```sh
gh release create "snapshot-$(date +%F)" data/dist/"$(date +%F)"/* --title "MyAbandonware data snapshot $(date +%F)"
```

## Legal

This is an independent project, not affiliated with MyAbandonware or any rights holder. The code is 0BSD. The maintainer waives compilation rights in the output under CC0 1.0. No rights are granted over MyAbandonware content or game content. The source site's terms of use were read before crawling. They contain no clause forbidding automated access, and robots.txt is obeyed on every request. See [DATA_NOTICE.md](DATA_NOTICE.md) and [DISCLAIMER.md](DISCLAIMER.md).

## Development

```sh
uv run pytest -q
uv run ruff check .
```

Tests are offline and use saved page fixtures.
