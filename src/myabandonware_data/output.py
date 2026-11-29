import csv
import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from . import __version__
from .normalize import normalize_snapshot, validate_tables, validation_json

INT_COLUMNS = {"year", "rating_count", "file_size_bytes", "position"}
FLOAT_COLUMNS = {"rating_value"}


def schema_for(rows: list[dict[str, Any]]) -> pa.Schema:
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    ordered: list[str] = []
    for first in ("slug", "game_id", "title", "platform", "position"):
        if first in seen:
            ordered.append(first)
    ordered.extend(sorted(name for name in columns if name not in ordered))
    fields = []
    for name in ordered:
        if name in INT_COLUMNS:
            arrow_type = pa.int64()
        elif name in FLOAT_COLUMNS:
            arrow_type = pa.float64()
        else:
            arrow_type = pa.string()
        fields.append(pa.field(name, arrow_type))
    return pa.schema(fields)


def csv_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def coerce(row: dict[str, Any], schema: pa.Schema) -> dict[str, Any]:
    out = {}
    for name in schema.names:
        value = row.get(name)
        if value is not None and name in INT_COLUMNS and not isinstance(value, int):
            try:
                value = int(value)
            except (TypeError, ValueError):
                value = None
        elif value is not None and name in FLOAT_COLUMNS and not isinstance(value, float):
            try:
                value = float(value)
            except (TypeError, ValueError):
                value = None
        out[name] = value
    return out


def write_csv(path: Path, rows: list[dict[str, Any]], schema: pa.Schema) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=schema.names, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: csv_value(row.get(name)) for name in schema.names})


def write_parquet(path: Path, rows: list[dict[str, Any]], schema: pa.Schema) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist([coerce(row, schema) for row in rows], schema=schema)
    pq.write_table(table, path, compression="zstd")


def write_table_files(directory: Path, name: str, rows: list[dict[str, Any]], schema: pa.Schema) -> None:
    write_parquet(directory / f"{name}.parquet", rows, schema)
    write_csv(directory / f"{name}.csv", rows, schema)


def sha256sum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksums(directory: Path) -> None:
    files = sorted(
        path for path in directory.iterdir() if path.is_file() and path.name != "checksums.sha256"
    )
    lines = [f"{sha256sum(path)}  {path.name}" for path in files]
    (directory / "checksums.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")


def copy_public_docs(project_root: Path, dist_dir: Path) -> list[str]:
    copied = []
    for name in ["DATASET_README.md", "DATA_NOTICE.md", "DISCLAIMER.md", "DATA_LICENSE.md", "LICENSE"]:
        source = project_root / name
        if source.exists():
            shutil.copyfile(source, dist_dir / name)
            copied.append(name)
    return copied


def write_data_dictionary(dist_dir: Path, counts: dict[str, int]) -> None:
    lines = [
        "# Data dictionary",
        "",
        "Every game is keyed by slug. Child tables carry one row per value with a position.",
        "Years are integers. File sizes are bytes plus the original text shown on the site.",
        "rating_value is the site average out of 5, rating_count the number of votes.",
        "redirected_from holds the requested slug when it redirected to a different slug.",
        "",
        "## Output tables",
        "",
    ]
    for name in sorted(counts):
        lines.append(f"- `{name}`: {counts[name]} rows")
    lines.append("")
    (dist_dir / "DATA_DICTIONARY.md").write_text("\n".join(lines), encoding="utf-8")


def build_snapshot(
    data_dir: Path, snapshot_date: str, project_root: Path, allow_partial: bool = False
) -> dict[str, Any]:
    raw_dir = data_dir / "raw"
    dist_dir = data_dir / "dist" / snapshot_date
    crawl_manifest: dict[str, Any] = {}
    manifest_path = raw_dir / "crawl_manifest.json"
    if manifest_path.exists():
        crawl_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if crawl_manifest.get("partial") and not allow_partial:
        raise ValueError("snapshot is partial; finish the crawl or pass --allow-partial")

    tables, metadata = normalize_snapshot(raw_dir, snapshot_date)
    validation = validate_tables(tables, metadata, crawl_manifest.get("sitemap_count"))
    validation["partial"] = bool(crawl_manifest.get("partial"))
    validation["failed_fetches"] = crawl_manifest.get("failed", {})
    if validation["errors"]:
        raise ValueError(validation_json(validation))

    dist_dir.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.csv", "*.parquet"):
        for stale in dist_dir.glob(pattern):
            stale.unlink()
    for name in sorted(tables):
        write_table_files(dist_dir, name, tables[name], schema_for(tables[name]))

    (dist_dir / "validation.json").write_text(validation_json(validation) + "\n", encoding="utf-8")
    copied_docs = copy_public_docs(project_root, dist_dir)
    write_data_dictionary(dist_dir, validation["counts"])
    manifest = {
        "dataset": "myabandonware-data",
        "schema_version": 1,
        "tool_version": __version__,
        "snapshot_date": snapshot_date,
        "built_at": datetime.now(UTC).isoformat(),
        "partial": bool(crawl_manifest.get("partial")),
        "source": {"site": "https://www.myabandonware.com", "sitemap": "https://www.myabandonware.com/games.xml.gz"},
        "crawl_started": crawl_manifest.get("crawl_started"),
        "crawl_ended": crawl_manifest.get("crawl_ended"),
        "sitemap_count": crawl_manifest.get("sitemap_count"),
        "counts": validation["counts"],
        "warnings": validation["warnings"],
        "copied_docs": copied_docs,
    }
    (dist_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_checksums(dist_dir)
    return {"dist_dir": str(dist_dir), "manifest": manifest, "validation": validation}


def validate_snapshot(data_dir: Path, snapshot_date: str) -> dict[str, Any]:
    raw_dir = data_dir / "raw"
    crawl_manifest: dict[str, Any] = {}
    manifest_path = raw_dir / "crawl_manifest.json"
    if manifest_path.exists():
        crawl_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    tables, metadata = normalize_snapshot(raw_dir, snapshot_date)
    validation = validate_tables(tables, metadata, crawl_manifest.get("sitemap_count"))
    validation["partial"] = bool(crawl_manifest.get("partial"))
    validation["failed_fetches"] = crawl_manifest.get("failed", {})
    return validation
