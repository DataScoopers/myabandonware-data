import json
import re
from pathlib import Path
from typing import Any

from .parse import parse_size


def read_records(raw_dir: Path) -> list[dict[str, Any]]:
    games_dir = raw_dir / "games"
    records = []
    for path in sorted(games_dir.glob("*.json")):
        records.append(json.loads(path.read_text(encoding="utf-8")))
    return records


def clean_year(value: Any) -> int | None:
    try:
        year = int(str(value)[:4])
        if 1900 < year < 2100:
            return year
    except (TypeError, ValueError):
        pass
    return None


def normalize_snapshot(raw_dir: Path, snapshot_date: str) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    records = read_records(raw_dir)
    metadata: dict[str, Any] = {}

    companies: list[dict[str, Any]] = []
    companies_path = raw_dir / "companies.xml.gz"
    if companies_path.exists():
        from .crawl import sitemap_slugs

        for slug in sitemap_slugs(companies_path.read_bytes()):
            name = slug.rsplit("-", 1)[0].replace("-", " ")
            companies.append({"slug": slug, "name": name})

    tables: dict[str, list[dict[str, Any]]] = {
        "games": [],
        "game_platforms": [],
        "game_alt_names": [],
        "game_genres": [],
        "game_themes": [],
        "game_perspectives": [],
        "game_publishers": [],
        "game_developers": [],
        "game_releases": [],
        "companies": companies,
    }

    for record in records:
        slug = record["slug"]
        platforms = record.get("jsonld_platforms") or []
        main_platform = record.get("main_platform") or (platforms[0] if platforms else None)
        size_bytes = parse_size(record["file_size_text"]) if record.get("file_size_text") else None
        tables["games"].append({
            "slug": slug,
            "game_id": record.get("game_id"),
            "canonical_url": record.get("canonical_url"),
            "title": record.get("title"),
            "main_platform": main_platform,
            "year": clean_year(record.get("year")),
            "rating_value": record.get("rating_value"),
            "rating_count": int(record["rating_count"]) if str(record.get("rating_count") or "").isdigit() else None,
            "file_size_text": record.get("file_size_text"),
            "file_size_bytes": size_bytes,
            "redirected_from": record.get("requested_slug") if record.get("redirected") else None,
        })

        other = {entry.get("platform"): entry for entry in record.get("other_releases") or []}
        downloads = {v.get("platform"): v for v in record.get("downloads") or []}
        seen_platforms: list[str] = []
        for platform in platforms or [main_platform]:
            if platform and platform not in seen_platforms:
                seen_platforms.append(platform)
        for platform in seen_platforms:
            entry = other.get(platform, {})
            version = downloads.get(platform, {})
            files = version.get("files") or []
            first_file = files[0] if files else {}
            languages = sorted({f["language"] for f in files if f.get("language")})
            years = entry.get("year") or []
            tables["game_platforms"].append({
                "slug": slug,
                "platform": platform,
                "year": clean_year(years[0]) if years else (clean_year(record.get("year")) if platform == main_platform else None),
                "publisher": (entry.get("publisher") or [None])[0] if entry.get("publisher") else None,
                "developer": (entry.get("developer") or [None])[0] if entry.get("developer") else None,
                "languages": ", ".join(languages) if languages else None,
                "file_size_bytes": first_file.get("size_bytes"),
                "file_size_text": first_file.get("size_text"),
                "is_main": "true" if platform == main_platform else "false",
            })

        jsonld_alt = record.get("jsonld_alt_names") or []
        for position, name in enumerate(record.get("alt_names") or jsonld_alt, start=1):
            tables["game_alt_names"].append({"slug": slug, "position": position, "name": name})
        for table, key in (("game_genres", "genres"), ("game_themes", "themes"), ("game_perspectives", "perspectives")):
            values = record.get(key) or (record.get(f"jsonld_{key}") if key == "genres" else []) or []
            for position, value in enumerate(values, start=1):
                tables[table].append({"slug": slug, "position": position, "value": value})
        for table, key, jsonld_key in (
            ("game_publishers", "publishers", "jsonld_publishers"),
            ("game_developers", "developers", "jsonld_developers"),
        ):
            values = record.get(key) or record.get(jsonld_key) or []
            for position, value in enumerate(values, start=1):
                tables[table].append({"slug": slug, "position": position, "name": value})
        for release in record.get("releases") or []:
            tables["game_releases"].append({
                "slug": slug,
                "country": release.get("country"),
                "year": clean_year(release.get("year")),
            })

    metadata["record_count"] = len(records)
    return tables, metadata


def validate_tables(
    tables: dict[str, list[dict[str, Any]]], metadata: dict[str, Any], sitemap_count: int | None = None
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    counts: dict[str, int] = {name: len(rows) for name, rows in sorted(tables.items())}

    slugs = [row["slug"] for row in tables["games"]]
    dupes = len(slugs) - len(set(slugs))
    if dupes:
        errors.append(f"games: {dupes} duplicate slugs")
    empty_titles = sum(1 for row in tables["games"] if not row.get("title"))
    if empty_titles:
        warnings.append(f"games: {empty_titles} rows with empty title")

    slug_set = set(slugs)
    orphans: dict[str, int] = {}
    for name, rows in tables.items():
        if not name.startswith("game_"):
            continue
        missing = sum(1 for row in rows if row["slug"] not in slug_set)
        if missing:
            orphans[name] = missing
            errors.append(f"{name}: {missing} rows reference slugs not present in games")

    genre_slugs = {row["slug"] for row in tables["game_genres"]}
    publisher_slugs = {row["slug"] for row in tables["game_publishers"]}
    platform_slugs = {row["slug"] for row in tables["game_platforms"]}
    sparse = [
        slug for slug in slug_set
        if slug not in genre_slugs and slug not in publisher_slugs and slug not in platform_slugs
    ]
    if sparse:
        warnings.append(
            f"{len(sparse)} games parsed with no genre, no publisher and no platform detail: "
            + ", ".join(sorted(sparse)[:10])
        )

    if sitemap_count is not None:
        counts["sitemap_expected"] = sitemap_count
        if len(slugs) != sitemap_count:
            warnings.append(f"games: {len(slugs)} rows on disk vs {sitemap_count} in sitemap")

    return {"errors": errors, "warnings": warnings, "counts": counts, "orphan_slugs": orphans}


def validation_json(validation: dict[str, Any]) -> str:
    return json.dumps(validation, ensure_ascii=False, indent=2)


FORBIDDEN_PATTERNS = [
    re.compile(r"/download/", re.IGNORECASE),
    re.compile(r"/play-url/", re.IGNORECASE),
    re.compile(r"\.png|\.jpg|\.jpeg|\.gif|\.webp", re.IGNORECASE),
]


def contains_forbidden_content(tables: dict[str, list[dict[str, Any]]]) -> list[str]:
    findings = []
    for name, rows in tables.items():
        for row in rows:
            for key, value in row.items():
                if value is None:
                    continue
                text = str(value)
                for pattern in FORBIDDEN_PATTERNS:
                    if pattern.search(text):
                        findings.append(f"{name}.{key}: {text[:60]}")
    return findings
