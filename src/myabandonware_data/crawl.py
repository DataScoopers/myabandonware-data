import gzip
import json
import random
import sys
import tempfile
import time
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from .parse import parse_game_page

BASE_URL = "https://www.myabandonware.com"
GAMES_SITEMAP = f"{BASE_URL}/games.xml.gz"
COMPANIES_SITEMAP = f"{BASE_URL}/companies.xml.gz"
DEFAULT_UA = "myabandonware-data/0.1 (+https://github.com/DataScoopers/myabandonware-data; team@quad4.io)"
MAX_CONSECUTIVE_BLOCKS = 3


class CrawlError(RuntimeError):
    pass


class CrawlAbort(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    snapshot_date: str
    delay: float = 2.0
    limit: int | None = None
    max_runtime_minutes: float | None = None
    refresh_older_than: float | None = None
    slugs_file: Path | None = None
    env_file: Path = Path(".env")
    user_agent: str = DEFAULT_UA


def write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
        tmp_path = Path(tmp.name)
    tmp_path.replace(path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class RobotsChecker:
    """Tolerant robots.txt checker.

    The live robots.txt has blank lines between the User-agent line and its
    rules, which detaches them in strict robotparser parsing. Rule lines with
    no user agent are treated as applying to everyone, matching the site's
    clear intent.
    """

    def __init__(self) -> None:
        self.disallows: list[str] = []
        self.allows: list[str] = []

    def parse(self, lines: list[str]) -> None:
        active = False
        seen_agent = False
        for raw in lines:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower()
            value = value.strip()
            if key == "user-agent":
                active = value == "*"
                seen_agent = True
            elif key == "disallow" and value:
                if True:
                    self.disallows.append(value)
            elif key == "allow" and value and (active or not seen_agent):
                self.allows.append(value)

    def can_fetch(self, user_agent: str, url: str) -> bool:
        path = urlparse(url).path
        best_disallow = 0
        best_allow = 0
        for rule in self.disallows:
            if path.startswith(rule):
                best_disallow = max(best_disallow, len(rule))
        for rule in self.allows:
            if path.startswith(rule):
                best_allow = max(best_allow, len(rule))
        if best_allow >= best_disallow and best_allow > 0:
            return True
        return best_disallow == 0


def load_robots(user_agent: str, fetcher: Callable[[str], str] | None = None) -> RobotsChecker:
    checker = RobotsChecker()
    if fetcher is not None:
        checker.parse(fetcher(f"{BASE_URL}/robots.txt").splitlines())
    else:
        with urllib.request.urlopen(
            urllib.request.Request(f"{BASE_URL}/robots.txt", headers={"User-Agent": user_agent}),
            timeout=30,
        ) as response:
            checker.parse(response.read().decode("utf-8", errors="replace").splitlines())
    return checker


def sitemap_slugs(data: bytes) -> list[str]:
    root = ET.fromstring(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)
    slugs = []
    for loc in root.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc"):
        url = (loc.text or "").strip()
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        if slug:
            slugs.append(slug)
    return slugs


def fetch_bytes(client: httpx.Client, url: str) -> bytes:
    response = client.get(url, timeout=60.0, follow_redirects=True)
    response.raise_for_status()
    return response.content


def is_challenge_or_block(response: httpx.Response) -> bool:
    if response.status_code in (429, 403, 503):
        return True
    if response.status_code == 200:
        head = response.text[:2000].lower()
        if "cloudflare" in head and ("challenge" in head or "just a moment" in head):
            return True
    return False


def fetch_game_page(
    client: httpx.Client,
    slug: str,
    robots: RobotsChecker,
    state: dict[str, int],
    delay: float,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> tuple[str, str, int]:
    path = f"/game/{slug}"
    if not robots.can_fetch(client.headers.get("User-Agent", "*"), f"{BASE_URL}{path}"):
        raise CrawlError(f"robots.txt disallows {path}")
    url = f"{BASE_URL}{path}"
    backoff = 60.0
    attempts = 0
    while True:
        if state.get("next_at") and monotonic() < state["next_at"]:
            sleep(state["next_at"] - monotonic())
        state["next_at"] = monotonic() + delay
        attempts += 1
        try:
            response = client.get(url, timeout=60.0, follow_redirects=True)
        except httpx.HTTPError as exc:
            if attempts >= 4:
                raise CrawlError(f"network error for {slug}: {type(exc).__name__}") from None
            sleep(min(30.0, 2.0**attempts) + random.uniform(0.0, 1.0))
            continue
        if is_challenge_or_block(response):
            state["consecutive_blocks"] = state.get("consecutive_blocks", 0) + 1
            if state["consecutive_blocks"] >= MAX_CONSECUTIVE_BLOCKS:
                raise CrawlAbort("aborting after 3 consecutive 429/403/503 or challenge responses")
            retry_after = response.headers.get("Retry-After")
            wait = backoff
            if retry_after and retry_after.isdigit():
                wait = max(wait, float(retry_after))
            sleep(wait)
            backoff = min(backoff * 2, 900.0)
            if attempts >= 8:
                raise CrawlError(f"blocked repeatedly for {slug}")
            continue
        if response.status_code >= 500:
            if attempts >= 4:
                raise CrawlError(f"server error {response.status_code} for {slug}")
            sleep(min(30.0, 2.0**attempts) + random.uniform(0.0, 1.0))
            continue
        if response.status_code == 404:
            raise CrawlError(f"not found: {slug}")
        if response.status_code >= 400:
            raise CrawlError(f"HTTP {response.status_code} for {slug}")
        state["consecutive_blocks"] = 0
        return response.text, str(response.url), response.status_code


def existing_slugs(games_dir: Path) -> dict[str, float]:
    result = {}
    if games_dir.exists():
        for path in games_dir.glob("*.json"):
            result[path.stem] = path.stat().st_mtime
    return result


def crawl(
    settings: Settings,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    snapshot_dir = settings.data_dir / "raw"
    games_dir = snapshot_dir / "games"
    games_dir.mkdir(parents=True, exist_ok=True)
    started_at = datetime.now(UTC).isoformat()
    start_time = monotonic()

    headers = {"User-Agent": settings.user_agent, "Accept-Encoding": "gzip"}
    with httpx.Client(headers=headers) as client:
        robots = load_robots(settings.user_agent)

        if settings.slugs_file is not None:
            slugs = [line.strip() for line in settings.slugs_file.read_text().splitlines() if line.strip()]
        else:
            sitemap_path = snapshot_dir / "games.xml.gz"
            if not sitemap_path.exists():
                data = fetch_bytes(client, GAMES_SITEMAP)
                sitemap_path.write_bytes(data)
            slugs = sitemap_slugs(sitemap_path.read_bytes())

        companies_path = snapshot_dir / "companies.xml.gz"
        if not companies_path.exists():
            try:
                companies_path.write_bytes(fetch_bytes(client, COMPANIES_SITEMAP))
            except (httpx.HTTPError, OSError):
                pass

        if settings.limit is not None:
            slugs = slugs[: settings.limit]

        done = existing_slugs(games_dir)
        if settings.refresh_older_than is not None:
            cutoff = time.time() - settings.refresh_older_than * 86400
            todo = [s for s in slugs if s not in done or done[s] < cutoff]
        else:
            todo = [s for s in slugs if s not in done]

        fetched = 0
        failed: dict[str, str] = {}
        state: dict[str, Any] = {"next_at": 0.0, "consecutive_blocks": 0}
        stopped_early = False
        total = len(todo)
        for index, slug in enumerate(todo, start=1):
            if settings.max_runtime_minutes is not None and (monotonic() - start_time) / 60.0 >= settings.max_runtime_minutes:
                stopped_early = True
                break
            try:
                html_text, final_url, _status = fetch_game_page(
                    client, slug, robots, state, settings.delay, sleep, monotonic
                )
                record = parse_game_page(html_text, slug, final_url)
                write_json_atomic(games_dir / f"{slug}.json", record)
                fetched += 1
            except CrawlAbort:
                raise
            except CrawlError as exc:
                failed[slug] = str(exc)
            if index % 100 == 0 or index == total:
                elapsed = monotonic() - start_time
                rate = index / elapsed if elapsed else 0
                remaining = (total - index) / rate if rate else 0
                print(
                    f"{index}/{total} pages, {len(failed)} failed, ETA {remaining / 60:.0f} min",
                    file=sys.stderr,
                )

    ended_at = datetime.now(UTC).isoformat()
    disk_done = existing_slugs(games_dir)
    missing = [s for s in slugs if s not in disk_done]
    manifest = {
        "snapshot_date": settings.snapshot_date,
        "crawl_started": started_at,
        "crawl_ended": ended_at,
        "partial": bool(missing) or stopped_early or settings.limit is not None,
        "limit": settings.limit,
        "stopped_early": stopped_early,
        "sitemap_count": len(slugs),
        "fetched_this_run": fetched,
        "on_disk": len([s for s in slugs if s in disk_done]),
        "missing_count": len(missing),
        "missing_sample": missing[:20],
        "failed": failed,
    }
    write_json_atomic(snapshot_dir / "crawl_manifest.json", manifest)
    return manifest


def recount_snapshot(raw_dir: Path) -> dict[str, Any]:
    manifest_path = raw_dir / "crawl_manifest.json"
    manifest = read_json(manifest_path)
    games_dir = raw_dir / "games"
    done = existing_slugs(games_dir)
    manifest["on_disk"] = len(done)
    missing_count = manifest.get("sitemap_count", 0) - len(done)
    if manifest.get("limit") is not None:
        missing_count = max(0, min(manifest["limit"], manifest.get("sitemap_count", 0)) - len(done))
    manifest["missing_count"] = missing_count
    write_json_atomic(manifest_path, manifest)
    return manifest
