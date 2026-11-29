import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from .crawl import DEFAULT_UA, Settings, crawl, recount_snapshot
from .output import build_snapshot, validate_snapshot


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        value = raw.strip().strip('"')
        values[key.strip()] = value
    return values


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--snapshot-date", default=None)
    parser.add_argument("--env-file", type=Path, default=Path(".env"))


def add_crawl_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--delay", type=float, default=2.0)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--max-runtime-minutes", type=float, default=None)
    parser.add_argument("--refresh-older-than", type=float, default=None)
    parser.add_argument("--slugs-file", type=Path, default=None)


def settings_from_args(args: argparse.Namespace) -> Settings:
    import os

    env_file_values = read_env(args.env_file)
    user_agent = os.environ.get("MABW_USER_AGENT") or env_file_values.get("MABW_USER_AGENT") or DEFAULT_UA
    return Settings(
        data_dir=args.data_dir,
        snapshot_date=args.snapshot_date or today(),
        delay=args.delay,
        limit=args.limit,
        max_runtime_minutes=args.max_runtime_minutes,
        refresh_older_than=args.refresh_older_than,
        slugs_file=args.slugs_file,
        env_file=args.env_file,
        user_agent=user_agent,
    )


def print_result(result: dict) -> None:
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))


def main() -> None:
    parser = argparse.ArgumentParser(prog="mabw-data")
    subparsers = parser.add_subparsers(dest="command", required=True)

    crawl_parser = subparsers.add_parser("crawl", help="download game pages")
    add_common_args(crawl_parser)
    add_crawl_args(crawl_parser)

    build_parser = subparsers.add_parser("build", help="build CSV and Parquet tables")
    add_common_args(build_parser)
    build_parser.add_argument("--allow-partial", action="store_true")

    validate_parser = subparsers.add_parser("validate", help="validate raw snapshot")
    add_common_args(validate_parser)

    recount_parser = subparsers.add_parser("recount", help="rewrite crawl manifest counts from disk")
    add_common_args(recount_parser)

    all_parser = subparsers.add_parser("all", help="crawl, then build")
    add_common_args(all_parser)
    add_crawl_args(all_parser)
    all_parser.add_argument("--allow-partial", action="store_true")

    args = parser.parse_args()
    try:
        if args.command == "crawl":
            print_result(crawl(settings_from_args(args)))
        elif args.command == "build":
            print_result(build_snapshot(args.data_dir, args.snapshot_date or today(), Path.cwd(), allow_partial=args.allow_partial))
        elif args.command == "validate":
            print_result(validate_snapshot(args.data_dir, args.snapshot_date or today()))
        elif args.command == "recount":
            print_result(recount_snapshot(args.data_dir / "raw"))
        elif args.command == "all":
            crawl_result = crawl(settings_from_args(args))
            build_result = build_snapshot(args.data_dir, args.snapshot_date or today(), Path.cwd(), allow_partial=args.allow_partial)
            print_result({"crawl": crawl_result, "build": build_result})
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
