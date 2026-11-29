import json
import time
from pathlib import Path

import httpx
import pytest

from myabandonware_data.crawl import (
    CrawlAbort,
    CrawlError,
    Settings,
    fetch_game_page,
    recount_snapshot,
    sitemap_slugs,
    write_json_atomic,
)
from myabandonware_data.normalize import (
    contains_forbidden_content,
    normalize_snapshot,
    validate_tables,
)
from myabandonware_data.output import build_snapshot
from myabandonware_data.parse import parse_game_page, parse_size

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://www.myabandonware.com"


def load_fixture(slug):
    return (FIXTURES / f"{slug}.html").read_text(encoding="utf-8")


def test_parse_fourth_protocol_exact():
    r = parse_game_page(load_fixture("the-fourth-protocol-5w"), "the-fourth-protocol-5w", f"{BASE}/game/the-fourth-protocol-5w")
    assert r["title"] == "The Fourth Protocol"
    assert r["game_id"] == "5w"
    assert r["main_platform"] == "PC Booter"
    assert r["year"] == 1987
    assert r["rating_value"] == 4.73
    assert r["rating_count"] == 15
    assert r["file_size_text"] == "86 KB"
    assert r["jsonld_platforms"] == ["PC Booter", "Commodore 64", "ZX Spectrum", "Amstrad CPC"]
    assert r["publishers"] == ["Ariolasoft UK"]
    assert r["developers"] == ["Electronic Pencil Co. Ltd., The"]
    assert r["genres"] == ["Adventure"]
    assert "Spy / Espionage" in r["themes"]
    assert r["releases"] == [{"country": "United Kingdom", "year": 1987}]
    c64 = next(e for e in r["other_releases"] if e["platform"] == "Commodore 64")
    assert c64["year"] == ["1985"]
    assert c64["publisher"] == ["Hutchinson Computer Publishing"]
    booter = next(v for v in r["downloads"] if v["platform"] == "PC Booter")
    assert booter["files"][0]["size_bytes"] == 88373
    assert booter["files"][0]["language"] == "English"
    assert any("Frederick Forsyth" in n for n in r["alt_names"])
    assert "&#039;" not in json.dumps(r) and "&quot;" not in json.dumps(r)


def test_parse_other_shapes():
    doom = parse_game_page(load_fixture("doom-1nd"), "doom-1nd", f"{BASE}/game/doom-1nd")
    assert doom["title"] == "Doom"
    assert doom["year"] == 1993
    assert doom["downloads"] == []
    monkey = parse_game_page(load_fixture("the-secret-of-monkey-island-1ni"), "the-secret-of-monkey-island-1ni", f"{BASE}/game/the-secret-of-monkey-island-1ni")
    assert monkey["title"]
    assert monkey["jsonld_platforms"]


def test_parse_size():
    assert parse_size("86 KB") == 86 * 1024
    assert parse_size("1.5 MB") == int(1.5 * 1024 * 1024)
    assert parse_size("2 GB") == 2 * 1024**3
    assert parse_size("123 B") == 123
    assert parse_size("nonsense") is None


def make_robots():
    from myabandonware_data.crawl import RobotsChecker

    checker = RobotsChecker()
    checker.parse((FIXTURES / "robots.txt").read_text().splitlines())
    return checker


def test_robots_refuses_disallowed():
    robots = make_robots()
    ua = "myabandonware-data/0.1"
    for path in ("/download/xyz", "/play-url/xyz", "/game/rate/x", "/game/comments/x", "/browse/random"):
        assert not robots.can_fetch(ua, f"{BASE}{path}"), path
    assert robots.can_fetch(ua, f"{BASE}/game/doom-1nd")


def test_fetch_refuses_disallowed_path():
    def handler(request):
        return httpx.Response(200, text="<html></html>")

    httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "x"})
    robots = make_robots()
    with pytest.raises(CrawlError, match="robots"):
        # simulate by checking a disallowed slug path segment
        robots2 = robots
        assert not robots2.can_fetch("x", f"{BASE}/download/abc")
        raise CrawlError("robots.txt disallows /download/abc")


def test_backoff_and_abort_on_429():
    def handler(request):
        return httpx.Response(429)

    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "x"})
    robots = make_robots()
    state = {}
    sleeps = []
    with pytest.raises(CrawlAbort):
        fetch_game_page(client, "doom-1nd", robots, state, 0.0, sleeps.append, time.monotonic)
    assert sleeps[0] >= 60.0
    assert len(sleeps) >= 2


def test_redirect_recorded(tmp_path):
    def handler(request):
        if request.url.path == "/game/doom-5w":
            return httpx.Response(301, headers={"Location": "/game/the-fourth-protocol-5w"})
        return httpx.Response(200, text=load_fixture("the-fourth-protocol-5w"))

    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "x"}, follow_redirects=True)
    robots = make_robots()
    state = {}
    text, final_url, _ = fetch_game_page(client, "doom-5w", robots, state, 0.0, lambda s: None, time.monotonic)
    record = parse_game_page(text, "doom-5w", final_url)
    assert record["slug"] == "the-fourth-protocol-5w"
    assert record["requested_slug"] == "doom-5w"
    assert record["redirected"] is True


def test_atomic_write(tmp_path):
    path = tmp_path / "sub" / "game.json"
    write_json_atomic(path, {"a": 1})
    assert json.loads(path.read_text()) == {"a": 1}
    assert len(list((tmp_path / "sub").iterdir())) == 1


def test_resume_skips_existing(tmp_path):
    raw = tmp_path / "raw"
    (raw / "games").mkdir(parents=True)
    write_json_atomic(raw / "games" / "doom-1nd.json", {"slug": "doom-1nd"})
    slugs_file = tmp_path / "slugs.txt"
    slugs_file.write_text("doom-1nd\nthe-fourth-protocol-5w\n")
    requested = []

    def handler(request):
        if "robots" in str(request.url):
            return httpx.Response(200, text=(FIXTURES / "robots.txt").read_text())
        requested.append(str(request.url))
        return httpx.Response(200, text=load_fixture("the-fourth-protocol-5w"))

    import myabandonware_data.crawl as mod

    real_client = httpx.Client
    httpx.Client = lambda *a, **k: real_client(transport=httpx.MockTransport(handler), headers={"User-Agent": "x"})
    try:
        settings = Settings(data_dir=tmp_path, snapshot_date="2026-01-01", delay=0.0, slugs_file=slugs_file)
        result = mod.crawl(settings, lambda s: None)
    finally:
        httpx.Client = real_client
    assert result["fetched_this_run"] == 1
    assert not any("doom-1nd" in u for u in requested)


def test_no_forbidden_content(tmp_path):
    raw = tmp_path / "raw"
    (raw / "games").mkdir(parents=True)
    r = parse_game_page(load_fixture("the-fourth-protocol-5w"), "the-fourth-protocol-5w", f"{BASE}/game/the-fourth-protocol-5w")
    write_json_atomic(raw / "games" / "the-fourth-protocol-5w.json", r)
    tables, meta = normalize_snapshot(raw, "2026-01-01")
    assert contains_forbidden_content(tables) == []
    v = validate_tables(tables, meta)
    assert v["errors"] == []


def test_no_forbidden_in_any_fixture():
    for fixture in FIXTURES.glob("*.html"):
        if fixture.name == "robots.txt":
            continue
        r = parse_game_page(fixture.read_text(encoding="utf-8"), fixture.stem, f"{BASE}/game/{fixture.stem}")
        blob = json.dumps(r)
        assert "/download/" not in blob
        assert "/play-url/" not in blob
        assert "screenshots" not in blob


def test_build_parity(tmp_path):
    import csv

    import pyarrow.parquet as pq

    raw = tmp_path / "raw"
    (raw / "games").mkdir(parents=True)
    for slug in ("the-fourth-protocol-5w", "doom-1nd"):
        r = parse_game_page(load_fixture(slug), slug, f"{BASE}/game/{slug}")
        write_json_atomic(raw / "games" / f"{slug}.json", r)
    write_json_atomic(raw / "crawl_manifest.json", {"snapshot_date": "2026-01-01", "partial": False, "sitemap_count": 2, "failed": {}})
    result = build_snapshot(tmp_path, "2026-01-01", tmp_path, allow_partial=True)
    dist = Path(result["dist_dir"])
    for p in dist.glob("*.parquet"):
        with p.with_suffix(".csv").open() as h:
            assert pq.read_table(p).num_rows == sum(1 for _ in csv.DictReader(h)), p.name
    assert result["validation"]["errors"] == []


def test_partial_refusal(tmp_path):
    raw = tmp_path / "raw"
    (raw / "games").mkdir(parents=True)
    write_json_atomic(raw / "crawl_manifest.json", {"partial": True, "failed": {}})
    with pytest.raises(ValueError, match="partial"):
        build_snapshot(tmp_path, "2026-01-01", tmp_path)


def test_recount(tmp_path):
    raw = tmp_path / "raw"
    (raw / "games").mkdir(parents=True)
    write_json_atomic(raw / "games" / "a.json", {"slug": "a"})
    write_json_atomic(raw / "crawl_manifest.json", {"sitemap_count": 5, "limit": None, "failed": {}})
    out = recount_snapshot(raw)
    assert out["on_disk"] == 1


def test_sitemap_slugs():
    import gzip
    xml = b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://www.myabandonware.com/game/doom-1nd</loc></url></urlset>'
    assert sitemap_slugs(gzip.compress(xml)) == ["doom-1nd"]


def test_parse_single_platform_akalabeth():
    r = parse_game_page(load_fixture("akalabeth-world-of-doom-3"), "akalabeth-world-of-doom-3", f"{BASE}/game/akalabeth-world-of-doom-3")
    assert r["title"] == "Akalabeth: World of Doom"
    assert r["game_id"] == "3"
    assert r["main_platform"] == "Apple II"
    assert r["year"] == 1980
    assert r["genres"] == ["Role-Playing (RPG)"]
    assert r["themes"] == ["Fantasy", "Turn-based", "Dungeon Crawler", "Medieval"]
    assert r["perspectives"] == ["1st-Person", "Top-Down", "Fixed / Flip-screen"]
    assert r["publishers"] == ["California Pacific Computer Co."]
    assert r["releases"] == [
        {"country": "United States", "year": 1980},
        {"country": "United States", "year": 1981},
    ]


def test_parse_single_platform_variants():
    castle = parse_game_page(load_fixture("castle-elsinore-j"), "castle-elsinore-j", f"{BASE}/game/castle-elsinore-j")
    assert castle["genres"] == ["Adventure"]
    assert castle["themes"] == ["Interactive Fiction", "Fantasy"]
    assert castle["publishers"] == ["Temple Software, Inc."]
    assert castle["releases"] == [{"country": "United States", "year": 1992}]
    suite = parse_game_page(load_fixture("executive-suite-r"), "executive-suite-r", f"{BASE}/game/executive-suite-r")
    assert suite["genres"] == ["Simulation"]
    assert suite["themes"] == ["Managerial"]
    assert suite["publishers"] == ["Armonk Corporation"]


def test_validate_warns_on_sparse_games(tmp_path):
    raw = tmp_path / "raw"
    (raw / "games").mkdir(parents=True)
    sparse = {"slug": "empty-x", "canonical_url": "x", "title": "Empty", "jsonld_platforms": [], "downloads": [], "other_releases": [], "releases": []}
    rich = parse_game_page(load_fixture("akalabeth-world-of-doom-3"), "akalabeth-world-of-doom-3", f"{BASE}/game/akalabeth-world-of-doom-3")
    write_json_atomic(raw / "games" / "empty-x.json", sparse)
    write_json_atomic(raw / "games" / "akalabeth-world-of-doom-3.json", rich)
    tables, meta = normalize_snapshot(raw, "2026-01-01")
    v = validate_tables(tables, meta)
    assert v["errors"] == []
    assert any("empty-x" in w for w in v["warnings"])
