# MyAbandonware data snapshot

This directory contains one dated snapshot of game metadata from MyAbandonware.

`games` contains one row per game, keyed by slug. Child tables use the slug as their key: `game_platforms`, `game_alt_names`, `game_genres`, `game_themes`, `game_perspectives`, `game_publishers`, `game_developers`, and `game_releases`. `companies` is a reference table built from the companies sitemap.

Every table is present as CSV and Parquet. Both formats contain the same rows. Years are integers, file sizes are bytes plus the original text.

Start with these files:

- `manifest.json` for snapshot scope and row counts
- `validation.json` for validation results
- `DATA_DICTIONARY.md` for table and column definitions
- `DATA_NOTICE.md` for redistribution notes
- `DATA_LICENSE.md` for dataset compilation rights
- `DISCLAIMER.md` for the project disclaimer
- `checksums.sha256` for file checksums

The dataset contains no downloads, no links to files, no descriptions, and no comments.
